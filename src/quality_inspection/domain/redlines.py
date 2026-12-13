"""Pure redline evaluation over decoded QC inputs."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable, Iterator
from heapq import merge
from itertools import pairwise

from archive_core.interfaces.bilingual import chinese_display_groups
from archive_core.interfaces.transcription import BoundarySource, SpeakerLabelSource, normalize_spoken_text

from .models import PreflightCueMetric, RedlineFinding, SrtCueRecord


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

    chunks = tuple(_r1_rows("source_chunks", chunks_data, "chunks", findings))
    chunk_ranges = _r1_ranges(chunks, source_words, findings, cue=False)
    entries = ((word_id, location, row) for ids, location, row in chunk_ranges for word_id in ids)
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
    positions = {identifier: index for index, identifier in enumerate(source_words)}
    # Merge the two sequences without sorting either one. Reordering either
    # original sequence would hide corrupt word order within that sequence.
    combined = merge(rendered, omitted, key=lambda entry: positions.get(entry[0][0], len(positions)))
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
        # R4 reports the group contract violation. Keep decoding the other redlines.
        return cues
    return tuple({**group[0], "final_end_ms": _time(group[-1])[1]} for group in groups)


def evaluate_r2_timeline(
    draft_data: dict, duration_ms: int | None, srt_tracks: dict[str, tuple[SrtCueRecord, ...]],
) -> tuple[RedlineFinding, ...]:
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


def build_redline_summary(
    r1_findings: tuple[RedlineFinding, ...],
    r2_findings: tuple[RedlineFinding, ...],
    r3_findings: tuple[RedlineFinding, ...],
    r4_findings: tuple[RedlineFinding, ...],
    r5_findings: tuple[RedlineFinding, ...],
    r6_findings: tuple[RedlineFinding, ...],
    r7_status: str = "NOT_RUN",
    r7_findings: tuple[RedlineFinding, ...] = (),
) -> dict:
    if r7_status not in ("NOT_RUN", "PASS", "FAIL"):
        raise ValueError("R7 status must be NOT_RUN, PASS, or FAIL")
    groups = (r1_findings, r2_findings, r3_findings, r4_findings, r5_findings, r6_findings)
    redlines = {f"R{index}": "FAIL" if group else "PASS" for index, group in enumerate(groups, 1)}
    redlines["R7"] = r7_status
    return {
        "redlines": redlines,
        "hard_redline_passed": "FAIL" not in redlines.values(),
        "findings": [finding.to_dict() for group in (*groups, r7_findings) for finding in group],
    }
