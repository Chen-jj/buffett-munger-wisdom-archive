"""Pure redline evaluation (R1-R13 + S1 Lint) over decoded QC inputs (ADR-0041)."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable, Iterator, Mapping
from decimal import Decimal
from heapq import merge
from itertools import pairwise
import re
from unicodedata import normalize

from archive_core.interfaces.bilingual import chinese_display_groups, validate_lead_omissions
from archive_core.interfaces.review import ReviewDecisionsDTO
from archive_core.interfaces.subtitle_text import (
    V6_STYLE_CODES,
    v6_style_violation_codes,
    verified_chinese_numbers,
)
from archive_core.interfaces.transcription import (
    BoundarySource,
    SpeakerLabelSource,
    normalize_spoken_text,
)

from .chunking_diagnostics import longest_pause, timed_words_by_id
from .models import (
    CueRecord,
    InternalPauseSignal,
    NumberAdditionSignal,
    PreflightCueMetric,
    RedlineFinding,
    SrtCueRecord,
)


ENGINEERING_REDLINE_IDS = ("R1", "R2", "R3", "R4", "R5", "R6")
CONTENT_REDLINE_IDS = ("R8", "R9", "R10", "R11", "R12", "R13")
ALL_REDLINE_IDS = (*ENGINEERING_REDLINE_IDS, "R7", *CONTENT_REDLINE_IDS)


def _array(value: object) -> tuple | list:
    return value if isinstance(value, (tuple, list)) else ()


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _integer(value: object) -> int | None:
    return value if type(value) is int else None


def _time(row: dict) -> tuple[int | None, int | None]:
    return _integer(row.get("start_ms")), _integer(row.get("final_end_ms", row.get("end_ms")))


def _at_row(rule_id: str, code: str, reason: str, row: dict, *, cue: bool) -> RedlineFinding:
    start, end = _time(row)
    if end is None and not cue:
        end = _integer(row.get("base_end_ms"))
    return RedlineFinding(rule_id, code, "error", _text(row.get("id")) if cue else None,
                          start, end, reason)


def _r1_rows(
    artifact: str, data: dict, key: str, findings: list[RedlineFinding], *, optional: bool = False,
) -> Iterator[tuple[str, dict]]:
    rows = data.get(key, () if optional else None)
    if not isinstance(rows, (list, tuple)):
        findings.append(_at_row("R1", "invalid_sequence", f"{artifact}.{key} must be an array.", {}, cue=False))
        return
    for index, row in enumerate(rows, 1):
        location = f"{artifact}.{key} entry {index}"
        if not isinstance(row, dict):
            findings.append(_at_row("R1", "invalid_entry", f"{location} must be an object.", {}, cue=False))
            continue
        yield location, row


def _r1_ranges(
    rows: Iterable[tuple[str, dict]], source_words: dict[str, dict],
    findings: list[RedlineFinding], *, cue: bool,
) -> Iterator[tuple[tuple[str, ...], str, dict]]:
    for location, row in rows:
        raw_ids = _array(row.get("word_ids"))
        ids = tuple(word_id for value in raw_ids if (word_id := _text(value)) is not None)
        if not ids or len(ids) != len(raw_ids):
            findings.append(_at_row("R1", "invalid_word_ids", f"{location} has invalid or empty word_ids.",
                                    row, cue=cue))
        else:
            texts = tuple(_text(source_words.get(word_id, {}).get("text")) for word_id in ids)
            if all(text is not None for text in texts):
                expected = normalize_spoken_text(" ".join(text for text in texts if text is not None))
                if row.get("english_text") != expected:
                    findings.append(_at_row(
                        "R1", "english_text_mismatch",
                        f"{location} English differs from its source words. Expected {expected!r}.",
                        row, cue=cue,
                    ))
        if ids:
            yield ids, location, row


def _r1_sequence(
    entries: Iterable[tuple[str, str, dict]], expected: dict[str, dict], artifact: str,
    noun: str, *, cue: bool = False,
) -> Iterator[RedlineFinding]:
    positions = {identifier: index for index, identifier in enumerate(expected)}
    seen = set()
    latest_position = -1
    latest_id = None
    for identifier, location, row in entries:
        if identifier in seen:
            yield _at_row("R1", f"duplicate_{noun}", f"{location} repeats {noun} {identifier}.", row, cue=cue)
        elif identifier not in positions:
            yield _at_row("R1", f"unexpected_{noun}", f"{location} references unknown {noun} {identifier}.",
                          row, cue=cue)
        elif positions[identifier] < latest_position:
            yield _at_row("R1", f"out_of_order_{noun}",
                          f"{location} has {noun} {identifier} after {latest_id}.", row, cue=cue)
        else:
            latest_position = positions[identifier]
            latest_id = identifier
        seen.add(identifier)
    for identifier, row in expected.items():
        if identifier not in seen:
            yield _at_row("R1", f"missing_{noun}", f"{artifact} is missing {noun} {identifier}.", row, cue=False)


def evaluate_r1_source_integrity(
    alignment_data: dict, chunks_data: dict, translation_data: dict, draft_data: dict,
) -> tuple[RedlineFinding, ...]:
    findings: list[RedlineFinding] = []
    source_words = {f"w{index}": {} for index in range(1, len(_array(alignment_data.get("words"))) + 1)}
    aligned_entries = []
    for location, row in _r1_rows("alignment", alignment_data, "words", findings):
        identifier = _text(row.get("id"))
        if identifier is None:
            findings.append(_at_row("R1", "invalid_word_id", f"{location} has an invalid word ID.", row, cue=False))
        else:
            aligned_entries.append((identifier, location, row))
            if identifier in source_words and not source_words[identifier]:
                source_words[identifier] = row
        if _text(row.get("text")) is None:
            findings.append(_at_row("R1", "invalid_word_text", f"{location} has empty or invalid word text.",
                                    row, cue=False))
    findings.extend(_r1_sequence(aligned_entries, source_words, "alignment.words", "word"))

    positions = {identifier: index for index, identifier in enumerate(source_words)}
    leading = ()
    if "omitted_word_ranges" in chunks_data:
        try:
            omissions = validate_lead_omissions(
                chunks_data["omitted_word_ranges"],
                {_text(s.get("first_word_id")): s.get("last_word_id")
                 for s in _array(alignment_data.get("sentences")) if isinstance(s, dict)},
                {identifier: _time(row) for identifier, row in source_words.items()},
            )
            leading = tuple((ids, "source_chunks.omitted_word_ranges", source_words.get(ids[0], {}))
                            for ids in omissions)
        except ValueError as error:
            findings.append(_at_row("R1", "invalid_omission", str(error), {}, cue=False))
    chunks = tuple(_r1_rows("source_chunks", chunks_data, "chunks", findings))
    chunk_ranges = _r1_ranges(chunks, source_words, findings, cue=False)
    covered = merge(chunk_ranges, leading, key=lambda entry: positions.get(entry[0][0], len(positions)))
    entries = ((word_id, location, row) for ids, location, row in covered for word_id in ids)
    findings.extend(_r1_sequence(entries, source_words, "source_chunks.chunks", "word"))

    source_chunks = {}
    for location, row in chunks:
        identifier = _text(row.get("id"))
        if identifier is None:
            findings.append(_at_row("R1", "invalid_chunk_id", f"{location} has an invalid chunk ID.", row, cue=False))
        elif identifier in source_chunks:
            findings.append(_at_row("R1", "duplicate_chunk", f"{location} repeats chunk {identifier}.", row, cue=False))
        else:
            source_chunks[identifier] = row
    translated_entries = []
    for location, row in _r1_rows("translation_result", translation_data, "chunks", findings):
        identifier = _text(row.get("id"))
        if identifier is None:
            findings.append(_at_row("R1", "invalid_chunk_id", f"{location} has an invalid chunk ID.", row, cue=False))
        else:
            translated_entries.append((identifier, location, source_chunks.get(identifier, row)))
    findings.extend(_r1_sequence(translated_entries, source_chunks, "translation_result.chunks", "chunk"))

    rendered = _r1_ranges(_r1_rows("final_bilingual_draft", draft_data, "cues", findings),
                          source_words, findings, cue=True)
    omitted = _r1_ranges(_r1_rows("final_bilingual_draft", draft_data, "omitted_cues", findings, optional=True),
                         source_words, findings, cue=False)
    combined = merge(rendered, omitted, leading, key=lambda entry: positions.get(entry[0][0], len(positions)))
    entries = ((word_id, location, row) for ids, location, row in combined for word_id in ids)
    findings.extend(_r1_sequence(entries, source_words, "final_bilingual_draft", "word", cue=True))
    return tuple(findings)


def _check_timeline(
    entries: Iterable[tuple[str, str | None, int | None, int | None]], duration_ms: int | None,
) -> Iterator[RedlineFinding]:
    previous_start = previous_end = None
    previous_label = None
    for label, cue_id, start, end in entries:
        issues = []
        if start is None or end is None:
            issues.append(("invalid_timestamp", f"{label} must have integer start and end timestamps."))
        else:
            if min(start, end) < 0:
                issues.append(("negative_timestamp", f"{label} has a negative timestamp."))
            if end <= start:
                issues.append(("nonpositive_duration", f"{label} end must be after start."))
            if duration_ms is not None and max(start, end) > duration_ms:
                issues.append(("exceeds_media_duration", f"{label} exceeds media duration of {duration_ms} ms."))
            if previous_start is not None and start < previous_start:
                issues.append(("time_reversal", f"{label} starts before {previous_label} starts."))
            elif previous_end is not None and start < previous_end:
                issues.append(("overlap", f"{label} starts before {previous_label} ends at {previous_end} ms."))
        for code, reason in issues:
            yield RedlineFinding("R2", code, "error", cue_id, start, end, reason)
        previous_start, previous_end, previous_label = start, end, label


def _display_groups(cues: tuple[dict, ...]) -> tuple[tuple[dict, ...], ...]:
    return chinese_display_groups(cues, get_group_id=lambda row: row.get("chinese_display_group_id"))


def _display_rows(cues: tuple[dict, ...]) -> tuple[dict, ...]:
    try:
        groups = _display_groups(cues)
    except ValueError:
        return cues
    return tuple({**group[0], "final_end_ms": _time(group[-1])[1]} for group in groups)


def evaluate_r2_timeline(
    draft_data: dict, duration_ms: int | None, srt_tracks: dict[str, tuple[SrtCueRecord, ...]],
) -> tuple[RedlineFinding, ...]:
    if not srt_tracks and "cues" not in draft_data and draft_data.get("schema_version") == "subtitle.source-chunks.v2":
        rows = draft_data.get("chunks")
        if not isinstance(rows, (list, tuple)):
            return (_at_row("R2", "invalid_sequence", "Source chunks must be an array.", {}, cue=False),)
        return tuple(_check_timeline(
            ((f"Source chunk {index}", _text(row.get("id")), _integer(row.get("start_ms")),
              _integer(row.get("base_end_ms"))) if isinstance(row, dict)
             else (f"Source chunk {index}", None, None, None) for index, row in enumerate(rows, 1)),
            duration_ms,
        ))
    rows = draft_data.get("cues")
    if not isinstance(rows, (list, tuple)):
        findings = [_at_row("R2", "invalid_sequence", "Draft cues must be an array.", {}, cue=False)]
        rows = ()
    else:
        findings = []
    cues = tuple(row if isinstance(row, dict) else {} for row in rows)
    findings.extend(_check_timeline(
        ((f"Draft cue {index}", _text(row.get("id")), *_time(row)) for index, row in enumerate(cues, 1)),
        duration_ms,
    ))
    display = _display_rows(cues)
    for track, srt_cues in srt_tracks.items():
        expected = display if track == "chinese" else cues
        findings.extend(_check_timeline(
            ((f"{track} SRT entry {cue.index}", _text(expected[position].get("id")) if position < len(expected) else None,
              cue.start_ms, cue.end_ms) for position, cue in enumerate(srt_cues)),
            duration_ms,
        ))
        if track == "chinese":
            for cue, row in zip(srt_cues, expected):
                if (cue.start_ms, cue.end_ms) != _time(row):
                    findings.append(RedlineFinding("R2", "timing_mismatch", "error", _text(row.get("id")),
                                                   cue.start_ms, cue.end_ms,
                                                   "Chinese SRT entry does not match its display window."))
    return tuple(findings)


def _identified_rows(rows: object) -> list[tuple[str, dict]]:
    result = []
    for row in _array(rows):
        if isinstance(row, dict) and (identifier := _text(row.get("id"))) is not None:
            result.append((identifier, row))
    return result


def _range_positions(row: dict, positions: dict[str, int], start: str, end: str) -> range:
    first = positions.get(_text(row.get(start)) or "")
    last = positions.get(_text(row.get(end)) or "")
    return range(first, last + 1) if first is not None and last is not None else range(0)


def evaluate_r3_speaker_chapter_isolation(
    alignment_data: dict, draft_data: dict,
) -> tuple[RedlineFinding, ...]:
    word_positions = {identifier: index for index, (identifier, _) in
                      enumerate(_identified_rows(alignment_data.get("words")))}
    sentences = _identified_rows(alignment_data.get("sentences"))
    sentence_positions = {identifier: index for index, (identifier, _) in enumerate(sentences)}
    section_by_sentence = {}
    for section_id, section in _identified_rows(alignment_data.get("sections")):
        for index in _range_positions(section, sentence_positions, "first_sentence_id", "last_sentence_id"):
            section_by_sentence[index] = section_id

    sentence_by_word = {}
    speaker_boundaries = []
    for index, (_, sentence) in enumerate(sentences):
        positions = _range_positions(sentence, word_positions, "first_word_id", "last_word_id")
        for position in positions:
            sentence_by_word[position] = index
        if positions and sentence.get("boundary_source") == BoundarySource.SPEAKER_CHANGE:
            speaker_boundaries.append(positions[-1])
    speaker_boundaries.sort()

    findings = []
    cues = tuple(row for row in _array(draft_data.get("cues")) if isinstance(row, dict))
    try:
        groups = _display_groups(cues)
    except ValueError:
        groups = ()
    merged = tuple(
        {**group[0], "word_ids": tuple(word for cue in group for word in _array(cue.get("word_ids"))),
         "final_end_ms": _time(group[-1])[1]}
        for group in groups if len(group) > 1
    )
    official = {SpeakerLabelSource.EXPLICIT, SpeakerLabelSource.INHERITED}
    for row, is_group in (*((row, False) for row in cues), *((row, True) for row in merged)):
        positions = [word_positions[word_id] for word_id in _array(row.get("word_ids"))
                     if _text(word_id) in word_positions]
        if not positions:
            continue
        matched = {sentence_by_word[position] for position in positions if position in sentence_by_word}
        sections = {section_by_sentence.get(index) for index in matched}
        if not is_group:
            sections.discard(None)
        section_labels = sorted(section or "(unassigned)" for section in sections)
        speakers = sorted({label for index in matched
                           if (label := _text(sentences[index][1].get("speaker_label"))) is not None})
        if len(sections) > 1:
            findings.append(_at_row("R3", "cross_section", f"Cue crosses sections {', '.join(section_labels)}.", row, cue=True))
        if is_group:
            grouped = [(index, sentences[index][1]) for index in sorted(matched)
                       if _text(sentences[index][1].get("speaker_group")) is not None]
            for (i, left), (j, right) in pairwise(grouped):
                if left["speaker_group"] == right["speaker_group"]:
                    continue
                if (_text(left.get("speaker_label")) is not None
                        and left.get("speaker_label") == right.get("speaker_label")
                        and left.get("speaker_label_source") in official and right.get("speaker_label_source") in official
                        and all(_text(sentences[index][1].get("speaker_label")) is not None
                                for index in matched if i < index < j)):
                    continue
                findings.append(_at_row("R3", "mixed_speaker_groups",
                                        "Chinese display group mixes acoustic speakers.", row, cue=True))
                break
        if len(speakers) > 1:
            findings.append(_at_row("R3", "mixed_speakers", f"Cue mixes speakers {', '.join(speakers)}.", row, cue=True))
        boundary = bisect_left(speaker_boundaries, min(positions))
        if boundary < len(speaker_boundaries) and speaker_boundaries[boundary] < max(positions):
            findings.append(_at_row("R3", "speaker_transition", "An explicit speaker transition falls within the cue.",
                                    row, cue=True))
    return tuple(findings)


def evaluate_r4_bilingual_contract(
    draft_data: dict, srt_tracks: dict[str, tuple[SrtCueRecord, ...]],
) -> tuple[RedlineFinding, ...]:
    findings = []
    rows = draft_data.get("cues")
    if not isinstance(rows, (list, tuple)):
        findings.append(_at_row("R4", "invalid_sequence", "Draft cues must be an array.", {}, cue=False))
        rows = ()
    cues = tuple(row if isinstance(row, dict) else {} for row in rows)
    for index, row in enumerate(cues, 1):
        if row.get("id") != f"c{index}":
            findings.append(_at_row("R4", "draft_cue_id_mismatch", f"Draft cue at position {index} must use ID c{index}.",
                                    row, cue=True))
        for language in ("english", "chinese"):
            if _text(row.get(f"{language}_text")) is None:
                findings.append(_at_row("R4", "empty_draft_text", f"Draft cue {index} has empty {language} text.",
                                        row, cue=True))

    try:
        groups = _display_groups(cues)
    except ValueError as error:
        findings.append(_at_row("R4", "invalid_display_group", str(error), {}, cue=False))
        groups = ()
    for group in groups:
        if len(group) > 1 and any(row.get("chinese_text") != group[0].get("chinese_text") for row in group[1:]):
            findings.append(RedlineFinding(
                "R4", "display_group_text_mismatch", "error", _text(group[0].get("id")),
                _time(group[0])[0], _time(group[-1])[1], "Chinese display group members must have identical text.",
            ))

    for track in ("english", "chinese", "bilingual"):
        if track not in srt_tracks:
            findings.append(_at_row("R4", "missing_srt_track", f"The {track} SRT track is missing.", {}, cue=False))
            continue
        srt_cues = srt_tracks[track]
        expected_rows = _display_rows(cues) if track == "chinese" else cues
        if len(expected_rows) != len(srt_cues):
            findings.append(_at_row("R4", "cue_count_mismatch",
                                    f"The {track} SRT track contains {len(srt_cues)} cues, expected {len(expected_rows)}.",
                                    {}, cue=False))
        for index, cue in enumerate(srt_cues, 1):
            row = expected_rows[index - 1] if index <= len(expected_rows) else None
            cue_id = _text(row.get("id")) if row is not None else None
            label = f"The {track} SRT entry at position {index}"
            issues = []
            if cue.index != index:
                issues.append(("srt_index_mismatch", f"{label} has index {cue.index}, expected {index}."))
            if _text(cue.text) is None:
                issues.append(("empty_srt_text", f"{label} has empty text."))
            if track == "bilingual":
                lines = cue.text.split("\n") if isinstance(cue.text, str) else []
                if len(lines) != 2 or not all(line.strip() for line in lines):
                    issues.append(("bilingual_line_format", f"{label} must have two nonempty lines, Chinese then English."))
            if row is not None:
                if (cue.start_ms, cue.end_ms) != _time(row):
                    issues.append(("timing_mismatch", f"{label} does not match the draft timing."))
                if track == "bilingual":
                    zh = _text(row.get("chinese_text"))
                    en = _text(row.get("english_text"))
                    expected = f"{zh}\n{en}" if zh is not None and en is not None else None
                    if expected is not None and cue.text != expected and lines == [en, zh]:
                        issues.append(("bilingual_line_format", f"{label} lists English before Chinese."))
                else:
                    expected = row.get(f"{track}_text")
                if cue.text != expected:
                    issues.append(("text_mismatch", f"{label} does not match the draft text."))
            for code, reason in issues:
                findings.append(RedlineFinding("R4", code, "error", cue_id, cue.start_ms, cue.end_ms, reason))
    return tuple(findings)


def evaluate_r6_from_preflight(
    cue_metrics: tuple[PreflightCueMetric, ...], preflight_r6_findings: tuple[dict, ...],
    *, merged_cue_ids: frozenset[str] = frozenset(),
) -> tuple[RedlineFinding, ...]:
    findings: dict[tuple[str | None, str], RedlineFinding] = {}
    metrics = {metric.cue_id: metric for metric in cue_metrics}
    for row in preflight_r6_findings:
        cue_id = _text(row.get("cue_id"))
        metric = metrics.get(cue_id)
        code = _text(row.get("code")) or "preflight_violation"
        reason = _text(row.get("reason")) or _text(row.get("diagnostic")) or code
        start, end = _time(row)
        if metric is not None:
            start = metric.start_ms if start is None else start
            end = metric.end_ms if end is None else end
        details = {key: row[key] for key in ("observed_width", "observed_height", "bounds")
                   if row.get(key) is not None}
        supplied_details = row.get("details")
        if isinstance(supplied_details, dict):
            details.update(supplied_details)
        findings.setdefault((cue_id, code), RedlineFinding(
            "R6", code, "error", cue_id, start, end, reason,
            details if details or isinstance(supplied_details, dict) else None,
        ))
    for metric in cue_metrics:
        chinese = metric.chinese_line_count
        english = metric.english_line_count
        for failed, code, reason in (
            (metric.cue_id in merged_cue_ids and chinese != 1, "display_group_chinese_line_count",
             f"Shared Chinese subtitle uses {chinese} lines and requires exactly one."),
            (chinese > 2, "chinese_line_limit", f"Chinese subtitle uses {chinese} lines, with a limit of 2."),
            (english > 2, "english_line_limit", f"English subtitle uses {english} lines, with a limit of 2."),
            (chinese + english > 4, "total_line_limit", f"Bilingual subtitle uses {chinese + english} lines, with a limit of 4."),
            (metric.within_safe_area is not True, "outside_safe_area", "Subtitle layout exceeds the safe area."),
        ):
            if failed:
                findings.setdefault((metric.cue_id, code), RedlineFinding(
                    "R6", code, "error", metric.cue_id, metric.start_ms, metric.end_ms, reason,
                ))
    return tuple(findings.values())


# ---------------------------------------------------------------------------
# ADR-0041 R8-R13 deterministic content & timing S0 redlines + S1 Lint
# ---------------------------------------------------------------------------

_R8_URL_OR_DOMAIN_RE = re.compile(
    r"(?i)https?://\S+|(?<![A-Za-z0-9])[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net|gov|edu|io|cn|co|uk|tv|ai)(?![A-Za-z0-9])"
)
_R8_LOWERCASE_WORD_RE = re.compile(r"(?<![A-Za-z0-9])[a-z]{2,}(?![A-Za-z0-9])")
_R8_WHITELIST = frozenset({
    "vs", "etc", "eg", "ie", "am", "pm", "ok", "no", "dr", "mr", "ms", "jr", "sr",
    "kg", "km", "mm", "cm", "ml", "mg", "hz", "khz", "mhz", "ghz", "kb", "mb", "gb", "tb",
    "mph", "bps", "pdf", "csv", "url", "app", "api", "covid", "inc", "ltd", "corp", "llc",
    "st", "nd", "rd", "th", "et", "al", "per",
})


def evaluate_r8_zh_untranslated_ascii(cues: tuple[CueRecord, ...]) -> tuple[RedlineFinding, ...]:
    """R8: detect non-whitelisted lowercase ASCII words leaked into Chinese subtitles."""
    findings: list[RedlineFinding] = []
    for group in chinese_display_groups(cues):
        text = group[0].chinese_text
        cleaned = _R8_URL_OR_DOMAIN_RE.sub(" ", text)
        tokens = [
            tok for tok in _R8_LOWERCASE_WORD_RE.findall(cleaned)
            if tok not in _R8_WHITELIST
        ]
        if tokens:
            unique_tokens = list(dict.fromkeys(tokens))
            findings.append(RedlineFinding(
                "R8",
                "zh_untranslated_ascii",
                "error",
                group[0].cue_id,
                group[0].start_ms,
                group[-1].final_end_ms,
                f"中文字幕残留未译小写英文词: {', '.join(unique_tokens)}",
                details={
                    "tokens": unique_tokens,
                    "cue_ids": [cue.cue_id for cue in group],
                    "chinese_text": text,
                    "english_text": " ".join(cue.english_text for cue in group),
                },
            ))
    return tuple(findings)


_R9_ANGLE_OR_EMPTY_QUOTE_RE = re.compile(r"[<>]|\"\"|''")
_R9_EDITORIAL_PARENS_RE = re.compile(r"\(\s*[A-Za-z][A-Za-z0-9\s.,'/-]*\s*\)")


def evaluate_r9_dirty_source_artifact(cues: tuple[CueRecord, ...]) -> tuple[RedlineFinding, ...]:
    """R9: detect uncleaned source markup or editorial notes (`>`, `<`, `\"\"`, `(CEO)`, `(an)`)."""
    findings: list[RedlineFinding] = []
    for cue in cues:
        artifacts: list[str] = []
        for lang, text in (("en", cue.english_text), ("zh", cue.chinese_text)):
            for m in _R9_ANGLE_OR_EMPTY_QUOTE_RE.finditer(text):
                artifacts.append(f"{lang}:{m.group(0)}")
            if lang == "en":
                for m in _R9_EDITORIAL_PARENS_RE.finditer(text):
                    artifacts.append(f"{lang}:{m.group(0)}")
        if artifacts:
            unique = list(dict.fromkeys(artifacts))
            findings.append(RedlineFinding(
                "R9",
                "dirty_source_artifact",
                "error",
                cue.cue_id,
                cue.start_ms,
                cue.final_end_ms,
                f"字幕残留未清理源码脏符号或编辑旁注: {', '.join(unique)}",
                details={
                    "artifacts": unique,
                    "english_text": cue.english_text,
                    "chinese_text": cue.chinese_text,
                },
            ))
    return tuple(findings)


_R10_STOPWORDS = frozenset("""
a an the and or but if nor so yet as at by for from in into of off on onto out over per than to up upon via with
i me my mine myself we us our ours ourselves you your yours yourself he him his she her hers it its they them their theirs
this that these those who whom whose which what
am is are was were be been being have has had having do does did doing
will would shall should can could may might must
not no don't doesn't didn't won't wouldn't can't couldn't isn't aren't wasn't weren't haven't hasn't hadn't
there here when where why how all any both each few more most other some such only own same too very just
uh um ah oh well okay ok yeah yes right now then really actually kind sort know mean think like going got get
""".split())


def _official_token_num(token_id: str) -> int | None:
    if isinstance(token_id, str) and token_id.startswith("ot") and token_id[2:].isdecimal():
        return int(token_id[2:])
    return None


def _count_content_tokens(tokens: list[dict]) -> list[str]:
    """Count content words (1 per official token), skipping stopwords and editorial parentheticals."""
    content: list[str] = []
    paren_depth = 0
    for token in tokens:
        raw = str(token.get("text") or "").strip()
        opens = raw.count("(")
        closes = raw.count(")")
        if opens > 0 and paren_depth == 0:
            paren_depth += opens
            if closes > 0:
                paren_depth = max(0, paren_depth - closes)
            continue
        if paren_depth > 0:
            paren_depth = max(0, paren_depth + opens - closes)
            continue
        bare = re.sub(r"^[^A-Za-z0-9']+|[^A-Za-z0-9']+$", "", raw).lower()
        if not bare:
            continue
        # Strip trailing em-dash / punctuation fragments like "find—"
        bare = re.sub(r"[—–\-]+$", "", bare)
        if not bare or bare in _R10_STOPWORDS:
            continue
        content.append(bare)
    return content


def evaluate_r10_large_official_drop(
    fusion_data: Mapping | None,
    cues: tuple[CueRecord, ...],
    *,
    confirmed_drop_keys: frozenset[str] = frozenset(),
) -> tuple[RedlineFinding, ...]:
    """R10: detect unconfirmed excluded_official spans dropping >= 4 content words."""
    if not isinstance(fusion_data, Mapping):
        return ()
    excluded = _array(fusion_data.get("excluded_official"))
    if not excluded:
        return ()
    ot_by_id = {
        str(tok["id"]): tok
        for tok in _array(fusion_data.get("official_tokens"))
        if isinstance(tok, Mapping) and tok.get("id")
    }
    ot_to_fw: dict[str, Mapping] = {}
    for fw in _array(fusion_data.get("words")):
        if not isinstance(fw, Mapping):
            continue
        for otid in _array(fw.get("official_token_ids")):
            ot_to_fw[str(otid)] = fw

    word_to_cue: dict[str, CueRecord] = {}
    for cue in cues:
        for wid in cue.word_ids:
            word_to_cue[wid] = cue

    findings: list[RedlineFinding] = []
    for entry in excluded:
        if not isinstance(entry, Mapping):
            continue
        token_ids = [str(tid) for tid in _array(entry.get("official_token_ids")) if isinstance(tid, str)]
        if len(token_ids) < 4:
            continue
        tokens = [ot_by_id[tid] for tid in token_ids if tid in ot_by_id]
        if not tokens:
            continue
        raw_text = " ".join(str(t.get("text") or "") for t in tokens).strip()
        if raw_text.startswith("(") and raw_text.endswith(")") and raw_text.count("(") == 1:
            continue
        content_words = _count_content_tokens(tokens)
        if len(content_words) < 4:
            continue
        span_key = f"{token_ids[0]}..{token_ids[-1]}"
        if span_key in confirmed_drop_keys or token_ids[0] in confirmed_drop_keys:
            continue

        # Map official_token_ids to surrounding fusion words & cues.
        first_num = _official_token_num(token_ids[0])
        last_num = _official_token_num(token_ids[-1])
        prev_fw = next(
            (ot_to_fw[f"ot{k}"] for k in range((first_num or 1) - 1, max(0, (first_num or 1) - 80), -1)
             if f"ot{k}" in ot_to_fw),
            None,
        ) if first_num is not None else None
        next_fw = next(
            (ot_to_fw[f"ot{k}"] for k in range((last_num or 0) + 1, (last_num or 0) + 80)
             if f"ot{k}" in ot_to_fw),
            None,
        ) if last_num is not None else None

        anchor_cue = None
        if prev_fw is not None and str(prev_fw.get("id")) in word_to_cue:
            anchor_cue = word_to_cue[str(prev_fw["id"])]
        elif next_fw is not None and str(next_fw.get("id")) in word_to_cue:
            anchor_cue = word_to_cue[str(next_fw["id"])]

        start_ms = (
            _integer(prev_fw.get("end_ms")) if prev_fw is not None else None
        )
        end_ms = (
            _integer(next_fw.get("start_ms")) if next_fw is not None else None
        )
        if anchor_cue is not None:
            start_ms = anchor_cue.start_ms if start_ms is None else min(anchor_cue.start_ms, start_ms)
            end_ms = anchor_cue.final_end_ms if end_ms is None else max(anchor_cue.final_end_ms, end_ms)
        if start_ms is not None and end_ms is not None and end_ms < start_ms:
            end_ms = start_ms

        findings.append(RedlineFinding(
            "R10",
            "large_official_drop",
            "error",
            anchor_cue.cue_id if anchor_cue is not None else None,
            start_ms,
            end_ms,
            f"官网稿连续丢弃 {len(tokens)} 词（{len(content_words)} 实词）: {raw_text[:80]}",
            details={
                "span_key": span_key,
                "official_token_ids": token_ids,
                "token_count": len(tokens),
                "content_word_count": len(content_words),
                "content_words": content_words,
                "dropped_text": raw_text,
                "reason": str(entry.get("reason") or ""),
                "prev_word_id": prev_fw.get("id") if prev_fw else None,
                "next_word_id": next_fw.get("id") if next_fw else None,
            },
        ))
    return tuple(findings)


def evaluate_r11_severe_internal_pause(
    alignment_data: Mapping | None,
    cues: tuple[CueRecord, ...],
) -> tuple[tuple[RedlineFinding, ...], tuple[InternalPauseSignal, ...]]:
    """R11: flag internal pause >= 3.5s or lead-word pause >= 2.5s as S0; [2.5s, 3.5s) mid-cue as S1."""
    words_by_id = timed_words_by_id(alignment_data)
    s0_findings: list[RedlineFinding] = []
    s1_signals: list[InternalPauseSignal] = []

    for cue in cues:
        words = [words_by_id[wid] for wid in cue.word_ids if wid in words_by_id]
        max_gap, max_idx, severity = longest_pause(words, cue.start_ms)
        if severity is None:
            continue

        is_lead = max_idx == 0
        left, right = words[max_idx], words[max_idx + 1]
        signal = InternalPauseSignal(
            cue_id=cue.cue_id,
            start_ms=cue.start_ms,
            end_ms=cue.final_end_ms,
            pause_word_index=max_idx,
            left_word=str(left.get("text") or ""),
            right_word=str(right.get("text") or ""),
            pause_start_ms=max(left["end_ms"], cue.start_ms),
            pause_end_ms=right["start_ms"],
            gap_ms=max_gap,
            is_lead_word_trap=is_lead,
            word_count=len(words),
            severity=severity,
        )
        if severity == "s0":
            trap_desc = "句首单词锚点长静音" if is_lead else "句内极端长静音"
            s0_findings.append(RedlineFinding(
                "R11",
                "lead_word_pause_trap" if is_lead else "severe_internal_pause",
                "error",
                cue.cue_id,
                cue.start_ms,
                cue.final_end_ms,
                f"{trap_desc} {max_gap / 1000:.2f}s（{signal.left_word!r} → {signal.right_word!r}）",
                details=signal.to_dict(),
            ))
        else:
            s1_signals.append(signal)

    return tuple(s0_findings), tuple(s1_signals)


# --- R12 verified number mismatch (general bilingual normalizer) ---

_ARABIC_MAGNITUDE = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|\.[0-9]+"
_UNITS_EN = "zero one two three four five six seven eight nine".split()
_TEENS_EN = "ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_SMALL_EN = dict(zip(_UNITS_EN + _TEENS_EN, range(20)))
_TENS_EN = dict(zip("twenty thirty forty fifty sixty seventy eighty ninety".split(), range(20, 100, 10)))
_SCALE_EN = {"thousand": 10**3, "million": 10**6, "billion": 10**9, "trillion": 10**12}
_SEPARATOR_EN = r"[-\s]+"
_TWO_DIGIT_EN = rf"(?:{'|'.join(_TENS_EN)})(?:{_SEPARATOR_EN}(?:{'|'.join(_UNITS_EN[1:])}))?"
_INTEGER_WORDS_EN = rf"(?:{_TWO_DIGIT_EN}|{'|'.join(_SMALL_EN)})"
_FRACTION_EN = rf"{_SEPARATOR_EN}point(?:{_SEPARATOR_EN}(?:{'|'.join(_UNITS_EN)}))+"
_CARDINAL_EN = rf"(?:{_INTEGER_WORDS_EN}(?:{_FRACTION_EN})?|{_ARABIC_MAGNITUDE})"
_ATOM_EN = rf"(?:{_CARDINAL_EN}{_SEPARATOR_EN}and{_SEPARATOR_EN}a{_SEPARATOR_EN}half|{_CARDINAL_EN}|half)"
_JOIN_EN = rf"{_SEPARATOR_EN}(?:and{_SEPARATOR_EN})?"
_GROUP_EN = rf"(?:(?:(?:{_ATOM_EN}|a){_SEPARATOR_EN})?hundred(?:{_JOIN_EN}{_ATOM_EN})?|{_ATOM_EN})"
_MAJOR_EN = rf"(?:(?:{_GROUP_EN}|half{_SEPARATOR_EN}a|a){_SEPARATOR_EN})?(?:{'|'.join(_SCALE_EN)})"
_NUMBER_EN = re.compile(
    rf"(?<![a-z0-9])(?P<negative>-|(?:minus|negative)\s+[$€£¥]?)?\+?"
    rf"(?P<value>{_MAJOR_EN}(?:{_JOIN_EN}{_MAJOR_EN})*(?:{_JOIN_EN}{_GROUP_EN})?|{_GROUP_EN})"
    r"(?![a-z0-9]|['’][a-z])(?P<percent>\s*(?:%|percent\b|per\s+cent\b))?",
    re.IGNORECASE,
)
_NUMBER_EN_TOKEN = re.compile(rf"{_ARABIC_MAGNITUDE}|[a-z]+")

_R12_ELLIPSIS = re.compile(r"\.{2,}")
_R12_ZH_MONTH_DATE = re.compile(r"(?<![0-9.])(?:1[0-2]|[1-9])月(?:3[01]|[12][0-9]|[1-9])?[日号]?")
_R12_ZH_DECADE = re.compile(r"(?:[0-9一二三四五六七八九十]+世纪)?(?:[12][0-9]{2}0|[2-9]0)年代")
_R12_ZH_ORDINAL_PREFIX = re.compile(r"第(?=[0-9一二两三四五六七八九十])")

_R12_EN_COVID = re.compile(r"(?i)\bCOVID-19\b")
_R12_EN_MONTH_DATE = re.compile(
    r"(?i)\b(?:january|february|march|april|may|june|july|august|september|october|november|december"
    r"|jan\.?|feb\.?|mar\.?|apr\.?|jun\.?|jul\.?|aug\.?|sep\.?|sept\.?|oct\.?|nov\.?|dec\.?)"
    r"(?:\s+(?:3[01]|[12][0-9]|[1-9])(?:st|nd|rd|th)?)?\b"
)
_R12_EN_DECADE = re.compile(r"(?i)(?:['’][0-9]0s|\b(?:19|20)?[0-9]0s)\b")
_R12_EN_CLOCK_TIME = re.compile(r"(?<![0-9:])(?P<h>2[0-4]|1[0-9]|0?[0-9]):(?P<m>[0-5][0-9])(?![0-9:])")
_R12_EN_ABBREV_YEAR = re.compile(r"\b(19|20)([0-9]{2})\s*(?:and|or|to|-|–)\s*['’]\s*([0-9]{2})\b")
_R12_EN_PREP_ABBREV_YEAR = re.compile(
    r"(?i)\b(?:in|since|by|from|after|before|during)\s*['’]\s*([0-9]{2})\b"
)
_R12_EN_COUPLE_SCALE = re.compile(
    r"(?i)\b(?:(?:a|the|last|next|past|these|those)\s+)?couple\s+(?:of\s+)?(hundred|thousand|million|billion|trillion)\b"
)
_R12_EN_COUPLE_BARE = re.compile(r"(?i)\bcouple\b")
_R12_EN_OPT_TWO = re.compile(
    r"(?i)\b(?:both|twice|double|pair|biennial(?:ly)?|secondly|"
    r"(?:the\s+)?(?:next|following)\s+(?:day|week|month|year|morning|night|time|quarter))\b"
)
_R12_EN_OPT_THREE = re.compile(r"(?i)\b(?:triennial(?:ly)?|triple|thirdly)\b")
_R12_EN_OPT_FOUR = re.compile(r"(?i)\bfourthly\b")
_R12_EN_OPT_FIVE = re.compile(r"(?i)\bfifthly\b")
_R12_EN_OPT_QUARTER = re.compile(r"(?i)\b(?:a|one)[-\s]+quarter\b|\bquarter\s+of\b")
_R12_EN_OPT_HALF = re.compile(r"(?i)\b(?:a|one)[-\s]+half\b|\bhalf\s+of\b")
_R12_EN_SCALE_OR_TWO = re.compile(
    r"(?i)\b(?:a|one)\s+(hundred|thousand|million|billion|trillion)\s+or\s+two\b"
)
_R12_EN_APPROX_ONE_TWO = re.compile(
    r"(?i)\b(?:one|(?:a|the)\s+(?!(?:hundred|thousand|million|billion|trillion)\b)\w+)\s+or\s+two\b"
)
_R12_EN_SPOKEN_SCALE_TENTH = re.compile(
    r"(?i)\b(a|one|two|three|four|five|six|seven|eight|nine|[1-9][0-9]*)"
    r"\s+(thousand|million|billion|trillion)\s*-\s*([1-9]|one|two|three|four|five|six|seven|eight|nine)\b"
    r"(?!\s*(?:hundred|thousand|million|billion|trillion)\b)"
)
_R12_EN_FOR_ONE = re.compile(rf"(?i)\b(?P<num>{_CARDINAL_EN})[-\s]+for[-\s]+(?:1|one)\b")
_R12_EN_MIXED_FRAC = re.compile(
    r"(?<![0-9./])\b([0-9]+)\s+([0-9]+)\s*/\s*([0-9]+)\b(?![./])(?P<percent>\s*(?:%|percent\b|per\s+cent\b))?"
)
_R12_EN_SLASH_FRAC = re.compile(
    r"(?<![0-9./])([0-9]+)\s*/\s*([0-9]{1,3}(?:,\s*[0-9]{3})+|[0-9]+)(?![0-9./])"
    r"(?P<percent>\s*(?:%|percent\b|per\s+cent\b))?"
)
_R12_EN_N_TO_ONE = re.compile(
    rf"(?i)\b(?P<n>{_MAJOR_EN}(?:{_JOIN_EN}{_MAJOR_EN})*(?:{_JOIN_EN}{_GROUP_EN})?|{_GROUP_EN})"
    r"\s+to\s+(?:one|1)\b(?!\s*(?:hundred|thousand|million|billion|trillion)\b)"
)
_R12_EN_ONE_IN_N = re.compile(
    rf"(?i)\b(?:one|1)\s+in\s+(?:a\s+|an\s+)?"
    rf"(?P<n>{_MAJOR_EN}(?:{_JOIN_EN}{_MAJOR_EN})*(?:{_JOIN_EN}{_GROUP_EN})?|{_GROUP_EN})\b"
)
_R12_EN_RANGE_PREFIX = re.compile(r"(?i)\b(?:from|between)\s+(?:about\s+|roughly\s+|around\s+)?$")

_R12_EN_SIMPLE_ITEM = rf"(?:\$?[0-9]+(?:\.[0-9]+)?|{_INTEGER_WORDS_EN})"
_R12_EN_BETWEEN_SCALE = re.compile(
    rf"(?i)\bbetween\s+({_R12_EN_SIMPLE_ITEM})\s+and\s+({_R12_EN_SIMPLE_ITEM})"
    r"\s*-?\s*(thousand|million|billion|trillion)\b"
)
_R12_EN_SHARED_SCALE_CHAIN = re.compile(
    rf"(?i)\b((?:{_R12_EN_SIMPLE_ITEM}(?:\s*,\s*|\s*-?\s*(?:or|to)\s+|\s*[-–]\s*))*{_R12_EN_SIMPLE_ITEM})"
    r"(?:\s*,\s*(?:or|almost|nearly|about|roughly|around)\s+|\s*-?\s*(?:or|to)\s+|\s*[-–]\s*)"
    rf"({_R12_EN_SIMPLE_ITEM})\s*-?\s*(thousand|million|billion|trillion)\b"
)
_R12_EN_BETWEEN_PCT = re.compile(
    r"(?i)\bbetween\s+([0-9]+(?:\.[0-9]+)?)\s+and\s+([0-9]+(?:\.[0-9]+)?)\s*(%|percent\b|per\s+cent\b)"
)
_R12_EN_SHARED_PCT_CHAIN = re.compile(
    r"(?i)\b((?:[0-9]+(?:\.[0-9]+)?(?:\s*,\s*|\s+(?:or|to)\s+|\s*[-–]\s*))*[0-9]+(?:\.[0-9]+)?)"
    r"(?:\s*,\s*(?:or|almost|nearly|about|roughly|around)\s+|\s+(?:or|to)\s+|\s*[-–]\s*)"
    r"([0-9]+(?:\.[0-9]+)?)\s*(%|percent\b|per\s+cent\b)"
)
_R12_EN_ITEM_EXTRACT = re.compile(rf"(?i){_R12_EN_SIMPLE_ITEM}")
_R12_EN_ARABIC_ITEM_EXTRACT = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_R12_EN_SHARED_COMMA_THOUSAND = re.compile(
    r"(?i)\b([0-9]{1,3})\s*(?:or|to)\s+([0-9]{1,3})\s*(?:or|to)\s+([0-9]{1,3}),000\b"
)
_R12_EN_APPROX_SCALE_FILLER = re.compile(
    r"(?i)\b([0-9]+(?:\.[0-9]+)?)\s*-?\s*(?:some|odd|plus)\s+(thousand|million|billion|trillion)\b"
)
_R12_EN_HALF_PCT = re.compile(r"(?i)\b(?:a\s+|one\s+)?half\s+(?:of\s+)?(?:a\s+|1\s*)?(?:%|percent\b|per\s+cent\b)")
_R12_EN_POINT_WORD = re.compile(r"(?i)\bpoint[\s-]+(zero|one|two|three|four|five|six|seven|eight|nine)\b")
_R12_EN_WORD_DIGITS = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
}
_R12_EN_NON_ORDINAL_SECOND = re.compile(
    r"(?i)\b(?:"
    r"(?:wait|just|for|in|give\s+me)\s+a\s+second(?=\s*(?:[,.;!?]|$|\b(?:and|but|or|to|that|here|now|before|while|when|if|so)\b))"
    r"|(?:per|every|split|half\s+a)\s+second\b"
    r"|(?:i|we|they|he|she|you|will|would|to|can|could)\s+second\b"
    r"|second\s+(?:the|that|this|your|his|her|their)\s+(?:motion|proposal|resolution|nomination|idea|sentiment|suggestion)\b"
    r"|(?:hear|have|is\s+there|need|got)\s+a\s+second\b"
    r"|second\s+thoughts?\b|second[-\s]guess(?:ing|ed)?\b|second\s+to\s+none\b"
    r")"
)
_R12_EN_FRAC_THIRD = re.compile(r"(?i)\b(?:a|one)[-\s]+third\b(?=\s+of\b|\s*(?:[,.;!?]|$))")
_R12_EN_WEAK_FIRST = re.compile(r"(?i)\b(?:1st|first|firstly|secondly|thirdly|fourthly|fifthly)\b")
_R12_EN_ARABIC_ORDINAL = re.compile(r"(?i)\b([0-9]+)(?:st|nd|rd|th)\b")
_R12_EN_ORDINAL_UNITS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9,
}
_R12_EN_ORDINAL_WORDS = {
    "second": "2", "third": "3",
    "fourth": "4", "fifth": "5", "sixth": "6", "seventh": "7",
    "eighth": "8", "ninth": "9", "tenth": "10", "eleventh": "11",
    "twelfth": "12", "thirteenth": "13", "fourteenth": "14", "fifteenth": "15",
    "sixteenth": "16", "seventeenth": "17", "eighteenth": "18", "nineteenth": "19",
    "twentieth": "20", "thirtieth": "30", "fortieth": "40", "fiftieth": "50",
    "sixtieth": "60", "seventieth": "70", "eightieth": "80", "ninetieth": "90",
}
_R12_EN_COMPOUND_ORDINAL = re.compile(
    rf"(?i)\b({'|'.join(_TENS_EN)})[-\s]+({'|'.join(_R12_EN_ORDINAL_UNITS)})\b"
)
_R12_EN_WORD_ORDINAL = re.compile(rf"(?i)\b({'|'.join(_R12_EN_ORDINAL_WORDS)})\b")
_R12_EN_NINETEEN_YEAR = re.compile(
    r"(?i)\b(nineteen|twenty)[-\s]+(twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?:[-\s]+(one|two|three|four|five|six|seven|eight|nine))?\b"
)
_R12_EN_VAGUE_WORDS = re.compile(
    r"(?i)\b(?:once|decade|dozen|dozens|hundreds|thousands|millions|billions|trillions|world\s+war\s+ii|buck)\b"
)
_R12_EN_UNIT_ONE = re.compile(r"(?i)\b(?:one|a|an|every|per|single|annual|annually|first|firstly|1st)\b")


def _english_value(expression: str) -> Decimal:
    total = Decimal(0)
    group = None
    fraction_place = None
    for token in _NUMBER_EN_TOKEN.findall(expression.lower()):
        if token == "point":
            fraction_place = Decimal("0.1")
            continue
        if fraction_place is not None and token in _UNITS_EN:
            group = (group or Decimal(0)) + _SMALL_EN[token] * fraction_place
            fraction_place /= 10
            continue
        fraction_place = None
        if token == "hundred":
            group = (1 if group is None else group) * 100
        elif token in _SCALE_EN:
            total += (1 if group is None else group) * _SCALE_EN[token]
            group = None
        elif token == "half":
            group = (group or 0) + Decimal("0.5")
        elif token in _SMALL_EN or token in _TENS_EN:
            group = (group or 0) + _SMALL_EN.get(token, _TENS_EN.get(token, 0))
        elif token not in {"a", "and"}:
            group = (group or 0) + Decimal(token.replace(",", ""))
    return total + (group or 0)


def _signed_english_value(match: re.Match) -> Decimal:
    value = _english_value(match["value"])
    return -value if match["negative"] else value


def _expand_spoken_year(match: re.Match) -> str:
    century = 1900 if match.group(1).lower() == "nineteen" else 2000
    tens = _TENS_EN[match.group(2).lower()]
    unit = _SMALL_EN[match.group(3).lower()] if match.group(3) else 0
    return str(century + tens + unit)


def _expand_spoken_scale_tenth(match: re.Match) -> str:
    lead_raw = match.group(1).lower()
    lead = "1" if lead_raw == "a" else _R12_EN_WORD_DIGITS.get(lead_raw, lead_raw)
    tenth_raw = match.group(3).lower()
    tenth = _R12_EN_WORD_DIGITS.get(tenth_raw, tenth_raw)
    return f"{lead}.{tenth} {match.group(2)}"


def _expand_shared_scale_chain(match: re.Match) -> str:
    scale = match.group(3)
    items = [tok.lstrip("$") for tok in _R12_EN_ITEM_EXTRACT.findall(match.group(1))]
    items.append(match.group(2).lstrip("$"))
    return " or ".join(f"{item} {scale}" for item in items)


def _expand_shared_pct_chain(match: re.Match) -> str:
    pct = match.group(3)
    items = _R12_EN_ARABIC_ITEM_EXTRACT.findall(match.group(1))
    items.append(match.group(2))
    return " or ".join(f"{item}{pct}" for item in items)


def _preprocess_r12_chinese(text: str) -> str:
    s = _R12_ELLIPSIS.sub(" ", normalize("NFKC", text))
    s = _R12_ZH_MONTH_DATE.sub(" ", s)
    s = _R12_ZH_DECADE.sub(" ", s)
    s = _R12_ZH_ORDINAL_PREFIX.sub("", s)
    return s


def _format_numbers(values: set[tuple[Decimal, bool]]) -> list[str]:
    numbers = []
    for value, percent in sorted(values):
        text = format(value or Decimal(0), "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        numbers.append(text + ("%" if percent else ""))
    return numbers


def _extract_verified_english_numbers(
    text: str,
) -> tuple[set[tuple[Decimal, bool]], set[tuple[Decimal, bool]], list[int], bool]:
    """Extract `(values, optional_values, abbrev_years_00_29, has_explicit)` from English text."""
    s = _R12_ELLIPSIS.sub(" ", normalize("NFKC", text))
    values: set[tuple[Decimal, bool]] = set()
    optional_values: set[tuple[Decimal, bool]] = set()
    abbrev_years: list[int] = []
    has_explicit = False

    # Collect optional implicit quantity candidates before preprocessing strips/rewrites cues.
    if _R12_EN_UNIT_ONE.search(s):
        optional_values.add((Decimal(1), False))
    if _R12_EN_OPT_TWO.search(s):
        optional_values.add((Decimal(2), False))
    if _R12_EN_OPT_THREE.search(s):
        optional_values.add((Decimal(3), False))
    if _R12_EN_OPT_FOUR.search(s):
        optional_values.add((Decimal(4), False))
    if _R12_EN_OPT_FIVE.search(s):
        optional_values.add((Decimal(5), False))
    if _R12_EN_OPT_QUARTER.search(s):
        optional_values.add((Decimal("0.25"), False))
    if _R12_EN_OPT_HALF.search(s):
        optional_values.add((Decimal("0.5"), False))

    s = _R12_EN_COVID.sub(" ", s)
    s = _R12_EN_MONTH_DATE.sub(" ", s)
    s = _R12_EN_DECADE.sub(" ", s)

    def _extract_clock(match: re.Match) -> str:
        nonlocal has_explicit
        hour = int(match["h"])
        minute = int(match["m"])
        values.add((Decimal(hour) + Decimal(minute) / Decimal(100), False))
        has_explicit = True
        return " "

    s = _R12_EN_CLOCK_TIME.sub(_extract_clock, s)
    s = _R12_EN_NINETEEN_YEAR.sub(_expand_spoken_year, s)
    s = _R12_EN_ABBREV_YEAR.sub(lambda m: f"{m.group(1)}{m.group(2)} and {m.group(1)}{m.group(3)}", s)

    def _extract_prep_year(match: re.Match) -> str:
        nonlocal has_explicit
        yy = int(match.group(1))
        has_explicit = True
        if yy >= 30:
            values.add((Decimal(1900 + yy), False))
        else:
            abbrev_years.append(yy)
        return " "

    s = _R12_EN_PREP_ABBREV_YEAR.sub(_extract_prep_year, s)

    def _extract_couple_scale(match: re.Match) -> str:
        scale_word = match.group(1).lower()
        mult = 100 if scale_word == "hundred" else _SCALE_EN[scale_word]
        optional_values.add((Decimal(2) * mult, False))
        return " "

    s = _R12_EN_COUPLE_SCALE.sub(_extract_couple_scale, s)
    if _R12_EN_COUPLE_BARE.search(s):
        optional_values.add((Decimal(2), False))

    s = _R12_EN_SPOKEN_SCALE_TENTH.sub(_expand_spoken_scale_tenth, s)

    def _normalize_for_one(match: re.Match) -> str:
        optional_values.add((Decimal(1), False))
        return match.group("num")

    s = _R12_EN_FOR_ONE.sub(_normalize_for_one, s)
    s = _R12_EN_HALF_PCT.sub("0.5%", s)

    def _extract_mixed_frac(match: re.Match) -> str:
        nonlocal has_explicit
        whole = int(match.group(1))
        num = int(match.group(2))
        denom = int(match.group(3))
        if not (1 <= num < denom <= 16):
            return match.group(0)
        values.add((Decimal(whole) + Decimal(num) / Decimal(denom), bool(match.group("percent"))))
        has_explicit = True
        return " "

    s = _R12_EN_MIXED_FRAC.sub(_extract_mixed_frac, s)

    def _extract_slash_frac(match: re.Match) -> str:
        nonlocal has_explicit
        num = int(match.group(1))
        denom = int(re.sub(r"[,\s]+", "", match.group(2)))
        if denom == 0 or num >= denom:
            return match.group(0)
        # Accept unit fractions (1/N), small-denominator proper fractions (denom <= 10),
        # or power-of-10 denominators; leave calendar dates like 9/11 or 12/25 untouched.
        is_pow10 = denom >= 100 and str(denom).startswith("1") and set(str(denom)[1:]) == {"0"}
        if num != 1 and denom > 10 and not is_pow10:
            return match.group(0)
        values.add((Decimal(num) / Decimal(denom), bool(match.group("percent"))))
        has_explicit = True
        return " "

    s = _R12_EN_SLASH_FRAC.sub(_extract_slash_frac, s)

    s = _R12_EN_SHARED_COMMA_THOUSAND.sub(lambda m: f"{m.group(1)},000 or {m.group(2)},000 or {m.group(3)},000", s)
    s = _R12_EN_APPROX_SCALE_FILLER.sub(lambda m: f"{m.group(1)} {m.group(2)}", s)
    s = _R12_EN_BETWEEN_SCALE.sub(
        lambda m: f"{m.group(1).lstrip('$')} {m.group(3)} or {m.group(2).lstrip('$')} {m.group(3)}", s,
    )
    s = _R12_EN_SHARED_SCALE_CHAIN.sub(_expand_shared_scale_chain, s)
    s = _R12_EN_BETWEEN_PCT.sub(lambda m: f"{m.group(1)}{m.group(3)} or {m.group(2)}{m.group(3)}", s)
    s = _R12_EN_SHARED_PCT_CHAIN.sub(_expand_shared_pct_chain, s)

    s = _R12_EN_SCALE_OR_TWO.sub(lambda m: f"1 {m.group(1)} or 2 {m.group(1)}", s)

    def _extract_approx_one_two(match: re.Match) -> str:
        optional_values.add((Decimal(2), False))
        return " "

    s = _R12_EN_APPROX_ONE_TWO.sub(_extract_approx_one_two, s)

    def _extract_n_to_one(match: re.Match) -> str:
        nonlocal has_explicit
        if _R12_EN_RANGE_PREFIX.search(s[:match.start()]):
            return match.group(0)
        val = _english_value(match.group("n"))
        if val <= 1:
            return match.group(0)
        values.add((Decimal(1) / val, False))
        has_explicit = True
        return " "

    def _extract_one_in_n(match: re.Match) -> str:
        nonlocal has_explicit
        val = _english_value(match.group("n"))
        if val <= 1:
            return match.group(0)
        values.add((Decimal(1) / val, False))
        has_explicit = True
        return " "

    s = _R12_EN_N_TO_ONE.sub(_extract_n_to_one, s)
    s = _R12_EN_ONE_IN_N.sub(_extract_one_in_n, s)
    s = _R12_EN_POINT_WORD.sub(lambda m: f"0.{_R12_EN_WORD_DIGITS[m.group(1).lower()]}", s)

    # Symmetric ordinal normalization (guard non-ordinal time-unit 'second' and fraction 'a/one third').
    s = _R12_EN_NON_ORDINAL_SECOND.sub(" ", s)

    def _extract_frac_third(match: re.Match) -> str:
        nonlocal has_explicit
        values.add((Decimal(1) / Decimal(3), False))
        has_explicit = True
        return " "

    s = _R12_EN_FRAC_THIRD.sub(_extract_frac_third, s)
    s = _R12_EN_WEAK_FIRST.sub(" ", s)
    s = _R12_EN_ARABIC_ORDINAL.sub(r"\1", s)
    s = _R12_EN_COMPOUND_ORDINAL.sub(
        lambda m: str(_TENS_EN[m.group(1).lower()] + _R12_EN_ORDINAL_UNITS[m.group(2).lower()]), s,
    )
    s = _R12_EN_WORD_ORDINAL.sub(lambda m: _R12_EN_ORDINAL_WORDS[m.group(1).lower()], s)

    for match in _NUMBER_EN.finditer(s):
        raw = match["value"].strip().lower()
        is_arabic = any(ch.isdigit() for ch in raw)
        is_percent = bool(match["percent"])
        value = _signed_english_value(match)
        if not is_arabic and not is_percent and raw in {"one", "half", "zero"}:
            continue
        has_explicit = True
        values.add((value, is_percent))
    return values, optional_values, abbrev_years, has_explicit


def _is_zh_small_integer_addition(only_zh: set[tuple[Decimal, bool]]) -> bool:
    """Return True iff every ZH-only extra item is a bare integer in [2, 4] (non-percent)."""
    return bool(only_zh) and all(
        (not is_pct) and value == int(value) and Decimal(2) <= value <= Decimal(4)
        for value, is_pct in only_zh
    )


def evaluate_r12_with_s1_signals(
    cues: tuple[CueRecord, ...],
) -> tuple[tuple[RedlineFinding, ...], tuple[NumberAdditionSignal, ...]]:
    """R12: verified bilingual number mismatch (S0) + ZH-only small-integer addition (S1)."""
    findings: list[RedlineFinding] = []
    s1_signals: list[NumberAdditionSignal] = []
    for group in chinese_display_groups(cues):
        en_raw = " ".join(cue.english_text for cue in group)
        zh_raw = group[0].chinese_text
        en_vals, optional_en_vals, abbrev_years, en_explicit = _extract_verified_english_numbers(en_raw)
        zh_vals, zh_explicit = verified_chinese_numbers(_preprocess_r12_chinese(zh_raw))

        # Resolve abbreviated 2-digit years (00-29) against ZH 19XX / 20XX candidates.
        for yy in abbrev_years:
            cand_19 = (Decimal(1900 + yy), False)
            cand_20 = (Decimal(2000 + yy), False)
            if cand_19 in zh_vals:
                en_vals.add(cand_19)
            elif cand_20 in zh_vals:
                en_vals.add(cand_20)
            else:
                en_vals.add(cand_19 if yy >= 20 else cand_20)

        # Trigger comparison only when either side has explicit numeric signal.
        if not (en_explicit or zh_explicit):
            continue
        if en_vals == zh_vals:
            continue

        only_en = en_vals - zh_vals
        only_zh = zh_vals - en_vals - optional_en_vals
        if not only_en and not only_zh:
            continue

        # Normalize vague English quantity words (twice/decade/billions/couple/buck) when no explicit EN digits exist.
        if not en_vals and _R12_EN_VAGUE_WORDS.search(en_raw):
            continue
        # Normalize stuttered repetition like "20 20%" where bare 20 duplicates 20%.
        if not only_zh and only_en and all((val, True) in zh_vals for val, pct in only_en if not pct):
            if all(not pct for _, pct in only_en):
                continue

        en_fmt = _format_numbers(en_vals)
        zh_fmt = _format_numbers(zh_vals)
        cue_ids = tuple(cue.cue_id for cue in group)

        # Plan A S1 tiering: downgrade ZH-only bare small-integer additions (2..4, non-percent) to S1.
        if not only_en and _is_zh_small_integer_addition(only_zh):
            s1_signals.append(NumberAdditionSignal(
                cue_id=group[0].cue_id,
                cue_ids=cue_ids,
                start_ms=group[0].start_ms,
                end_ms=group[-1].final_end_ms,
                english_numbers=tuple(en_fmt),
                chinese_numbers=tuple(zh_fmt),
                added_chinese_numbers=tuple(_format_numbers(only_zh)),
                english_text=en_raw,
                chinese_text=zh_raw,
            ))
            continue

        findings.append(RedlineFinding(
            "R12",
            "verified_number_mismatch",
            "error",
            group[0].cue_id,
            group[0].start_ms,
            group[-1].final_end_ms,
            f"同屏中英数字/百分比失配: EN={en_fmt} vs ZH={zh_fmt}",
            details={
                "english_numbers": en_fmt,
                "chinese_numbers": zh_fmt,
                "cue_ids": list(cue_ids),
                "english_text": en_raw,
                "chinese_text": zh_raw,
            },
        ))
    return tuple(findings), tuple(s1_signals)


def evaluate_r12_verified_number_mismatch(cues: tuple[CueRecord, ...]) -> tuple[RedlineFinding, ...]:
    """R12: verified bilingual number/year/percentage/amount mismatch with zero '一' idiom FPs."""
    return evaluate_r12_with_s1_signals(cues)[0]


def evaluate_r13_pass1_refiner_fallback(
    postprocessing_report: Mapping | None,
    postprocessing_diffs: list[dict] | None = None,
) -> tuple[RedlineFinding, ...]:
    """R13: Pass 1 Refiner failed and fell back to the unedited initial draft."""
    if not isinstance(postprocessing_report, Mapping):
        return ()
    diff_by_window = {
        str(row.get("window_id")): row
        for row in (postprocessing_diffs or ())
        if isinstance(row, Mapping) and row.get("window_id")
    }
    findings: list[RedlineFinding] = []
    for window in _array(postprocessing_report.get("windows")):
        if not isinstance(window, Mapping) or window.get("retained_initial_draft") is not True:
            continue
        wid = str(window.get("window_id") or "")
        diff = diff_by_window.get(wid, {})
        cue_ids = list(diff.get("cue_ids") or ())
        cue_id = cue_ids[0] if cue_ids else None
        start_ms = _integer(diff.get("start_ms", window.get("start_ms")))
        end_ms = _integer(diff.get("end_ms", window.get("end_ms")))
        triggers = [str(t) for t in _array(window.get("triggers")) if isinstance(t, str)]
        findings.append(RedlineFinding(
            "R13",
            "pass1_refiner_fallback",
            "error",
            cue_id,
            start_ms,
            end_ms,
            f"Pass 1 窗口 {wid or '(unknown)'} 触发已知问题但 Refiner 修复失败回退",
            details={
                "window_id": wid,
                "triggers": triggers,
                "cue_ids": cue_ids,
                "judge_decision": window.get("judge_decision"),
                "failure_reason": window.get("failure_reason") or window.get("fallback_reason"),
            },
        ))
    return tuple(findings)


def evaluate_s1_style_lint(cues: tuple[CueRecord, ...]) -> dict:
    """Deterministic S1 Lint (target = 0, pinned to top of review queue, non-blocking alone)."""
    groups = chinese_display_groups(cues)
    counts = dict.fromkeys(V6_STYLE_CODES, 0)
    hits: list[dict] = []
    findings: list[dict] = []
    for group, codes in zip(groups, v6_style_violation_codes(group[0].chinese_text for group in groups)):
        if codes:
            for code in codes:
                counts[code] += 1
            hit = {
                "cue_id": group[0].cue_id,
                "cue_ids": [cue.cue_id for cue in group],
                "start_ms": group[0].start_ms,
                "end_ms": group[-1].final_end_ms,
                "codes": list(codes),
                "chinese_text": group[0].chinese_text,
            }
            hits.append(hit)
            findings.append({
                "rule_id": "S1_LINT",
                "code": ",".join(codes),
                "codes": list(codes),
                "severity": "warning",
                "cue_id": group[0].cue_id,
                "start_ms": group[0].start_ms,
                "end_ms": group[-1].final_end_ms,
                "reason": f"ADR-0033 v6 样式规范违规: {', '.join(codes)}",
                "details": {"codes": list(codes), "cue_ids": [cue.cue_id for cue in group]},
            })
    return {
        "total": sum(counts.values()),
        "hit_count": len(hits),
        "counts": counts,
        "hits": hits,
        "findings": findings,
    }


def _finding_resolved_by_review(finding: RedlineFinding, review_decisions: ReviewDecisionsDTO | None) -> bool:
    if review_decisions is None:
        return False
    # Engineering redlines R1-R6 can never be waived without fixing the underlying artifacts.
    if finding.rule_id in ENGINEERING_REDLINE_IDS or finding.rule_id == "R7":
        return False
    resolved_targets = review_decisions.resolved_s0_targets()
    if (finding.rule_id, finding.cue_id) in resolved_targets or (finding.rule_id, None) in resolved_targets:
        return True
    # Also match any cue_id listed inside finding details (e.g. display groups).
    if isinstance(finding.details, Mapping):
        for cid in _array(finding.details.get("cue_ids")):
            if isinstance(cid, str) and (finding.rule_id, cid) in resolved_targets:
                return True
    return False


def build_redline_summary(
    r1_findings: tuple[RedlineFinding, ...],
    r2_findings: tuple[RedlineFinding, ...],
    r3_findings: tuple[RedlineFinding, ...],
    r4_findings: tuple[RedlineFinding, ...],
    r5_findings: tuple[RedlineFinding, ...],
    r6_findings: tuple[RedlineFinding, ...],
    r7_status: str = "NOT_RUN",
    r7_findings: tuple[RedlineFinding, ...] = (),
    *,
    r8_findings: tuple[RedlineFinding, ...] = (),
    r9_findings: tuple[RedlineFinding, ...] = (),
    r10_findings: tuple[RedlineFinding, ...] = (),
    r11_findings: tuple[RedlineFinding, ...] = (),
    r12_findings: tuple[RedlineFinding, ...] = (),
    r13_findings: tuple[RedlineFinding, ...] = (),
    review_decisions: ReviewDecisionsDTO | None = None,
    s1_lint_count: int = 0,
) -> dict:
    """Summarize Track-1 hard redlines R1-R13 and reconcile optional bound review decisions."""
    if r7_status not in ("NOT_RUN", "PASS", "FAIL"):
        raise ValueError("R7 status must be NOT_RUN, PASS, or FAIL")
    engineering_groups = (
        ("R1", r1_findings), ("R2", r2_findings), ("R3", r3_findings),
        ("R4", r4_findings), ("R5", r5_findings), ("R6", r6_findings),
    )
    content_groups = (
        ("R8", r8_findings), ("R9", r9_findings), ("R10", r10_findings),
        ("R11", r11_findings), ("R12", r12_findings), ("R13", r13_findings),
    )
    raw_redlines: dict[str, str] = {}
    effective_redlines: dict[str, str] = {}
    unresolved_s0_count = 0

    for rule_id, group in engineering_groups:
        status = "FAIL" if group else "PASS"
        raw_redlines[rule_id] = status
        effective_redlines[rule_id] = status
        unresolved_s0_count += len(group)

    raw_redlines["R7"] = r7_status
    effective_redlines["R7"] = r7_status
    if r7_status == "FAIL":
        unresolved_s0_count += max(1, len(r7_findings))

    for rule_id, group in content_groups:
        raw_redlines[rule_id] = "FAIL" if group else "PASS"
        if not group:
            effective_redlines[rule_id] = "PASS"
        else:
            remaining = [f for f in group if not _finding_resolved_by_review(f, review_decisions)]
            unresolved_s0_count += len(remaining)
            effective_redlines[rule_id] = "FAIL" if remaining else "WAIVED"

    all_findings = [
        finding.to_dict()
        for _, group in (*engineering_groups, ("R7", r7_findings), *content_groups)
        for finding in group
    ]
    hard_redline_passed = "FAIL" not in effective_redlines.values()

    if not hard_redline_passed:
        gate_status = "BLOCKED"
    elif review_decisions is not None and review_decisions.signoff is not None and review_decisions.signoff.decision == "approved":
        gate_status = "READY"
    elif s1_lint_count > 0 or any(v == "WAIVED" for v in effective_redlines.values()):
        gate_status = "REVIEW_NEEDED"
    else:
        gate_status = "READY"

    return {
        "redlines": effective_redlines,
        "raw_redlines": raw_redlines,
        "hard_redline_passed": hard_redline_passed,
        "unresolved_s0_count": unresolved_s0_count,
        "gate_status": gate_status,
        "findings": all_findings,
    }
