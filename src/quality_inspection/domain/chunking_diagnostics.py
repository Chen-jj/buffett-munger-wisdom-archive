"""Non-blocking chunk diagnostics and the shared C3/R11 pause policy (ADR-0041)."""

from __future__ import annotations

from collections.abc import Mapping
from itertools import pairwise
from statistics import median
from string import punctuation

from .models import CueRecord


_CATEGORIES = (
    "dangling_determiner", "dangling_preposition", "pronoun_subject_verb", "infinitive_to_verb",
    "phrasal_verb_particle", "proper_name_split", "reduplication_split", "bare_conjunction_after",
)
_DEMONSTRATIVES = {"this", "that", "these", "those"}
_DETERMINERS = set(
    "a an the my your his her its our their some any every each no such another either neither".split()
) | _DEMONSTRATIVES
_PREPOSITIONS = set(
    "of in on at for with from by about into onto upon through during before after above below between "
    "among under over against without within across behind beyond toward towards around per via to".split()
)
_CONJUNCTIONS = set(
    "and but or nor so yet because although though while whereas unless until since whether if when "
    "whenever where wherever that which".split()
)
_NOMINATIVES = {"i", "he", "she", "we", "they"}
_SUBJECTS = _NOMINATIVES | _DEMONSTRATIVES | {"you", "it", "there", "who"}
_OBJECTS = set("me you him her it us them myself yourself himself herself itself ourselves yourselves themselves".split())
_AUXILIARIES = set(
    "is are was were am be have has had do does did will would can could should shall may might must".split()
)
_PARTICLES = set("out up down off back away apart aside forth".split())
_AMBIGUOUS_PARTICLES = set("over in on through along around".split())
_PARTICLE_VERBS = set(
    "bring brought buy bought call carry come came cut do did fall fell figure find found get got give gave "
    "go went hand hold held keep kept let look make made move pick point pull put run ran set show stand stood "
    "take took throw threw turn work".split()
)
_ADVERBS = set("not never always often also just still already ever even only very too then now here again".split())
_FUNCTION_WORDS = _DETERMINERS | _PREPOSITIONS | _CONJUNCTIONS | _SUBJECTS | _OBJECTS | set(
    "as what why how whose whom mine yours hers ours theirs all many most both few several much more less".split()
)
_INITIAL_COMMON = _FUNCTION_WORDS | _AUXILIARIES | _ADVERBS | set(
    "well yes okay ok right look one two three four five six seven eight nine ten".split()
)
_EDGE_PUNCTUATION = punctuation + "“”‘’…—–"


def _token(text: str) -> str:
    return text.strip().strip(_EDGE_PUNCTUATION)


def _terminal(text: str) -> bool:
    return text.rstrip().rstrip("\"'”’)]}").endswith((".", "?", "!"))


def _verb_candidate(token: str) -> bool:
    return (token.isalpha() and token.islower() and token not in _FUNCTION_WORDS
            and token not in _ADVERBS and (token not in _AUXILIARIES or token in {"be", "have", "do"}))


def _subject_verb(subject: str, text: str) -> bool:
    token = text.lower().replace("’", "'").strip('",.?!;:“”()')
    if token in _AUXILIARIES or token in {"'m", "'re", "'s", "'ve", "'d", "'ll", "cannot"}:
        return True
    if token.endswith("n't") and token[:-3] in _AUXILIARIES | {"wo", "ca", "sha", "ai"}:
        return True
    if not _verb_candidate(_token(text)):
        return False
    if subject in _NOMINATIVES:
        return not token.endswith(("ly", "ing"))
    return subject in {"it", "who", "this", "that"} and token.endswith("s") and not token.endswith(("ss", "ous"))


def _verb_before_particle(left: list[str]) -> bool:
    index = -2 if _token(left[-1]).lower() in _OBJECTS else -1
    if len(left) < -index:
        return False
    verb = _token(left[index]).lower()
    previous = _token(left[index - 1]).lower() if len(left) > -index else ""
    if previous in _DETERMINERS - _DEMONSTRATIVES:
        return False
    # Participles, a verbal slot after a subject/auxiliary, or standalone particle verbs.
    return verb in _PARTICLE_VERBS or (_verb_candidate(verb) and (
        verb.endswith(("ed", "ing", "en")) or previous in _SUBJECTS | _AUXILIARIES | {"to"}
        or (verb.endswith("s") and verb[:-1] in _PARTICLE_VERBS)
    ))


def _categories(left: list[str], right: list[str], sentence_initial: bool) -> list[str]:
    last, first = _token(left[-1]), _token(right[0])
    a, b = last.lower(), first.lower()
    if a.isalpha() and a == b:
        return ["reduplication_split"]
    clean = bool(last) and left[-1].rstrip().endswith(last)
    subject_verb = clean and a in _SUBJECTS and _subject_verb(a, right[0])
    result = []
    if clean and a in _DETERMINERS and not subject_verb and first[:1].isalnum():
        result.append("dangling_determiner")
    if clean and a in _PREPOSITIONS and b not in {"and", "but", "or"}:
        result.append("infinitive_to_verb" if a == "to" and _verb_candidate(first) else "dangling_preposition")
    if subject_verb:
        result.append("pronoun_subject_verb")
    if clean and b in _PARTICLES | _AMBIGUOUS_PARTICLES and _verb_before_particle(left):
        following = _token(right[1]).lower() if len(right) > 1 else ""
        if b in _PARTICLES or not following or following in (_CONJUNCTIONS - _DETERMINERS) | _ADVERBS | _PREPOSITIONS:
            result.append("phrasal_verb_particle")
    if (clean and last.isalpha() and last.istitle() and first.isalpha() and first.istitle()
            and not (sentence_initial and a in _INITIAL_COMMON)):
        result.append("proper_name_split")
    if clean and a in _CONJUNCTIONS and not subject_verb:
        result.append("bare_conjunction_after")
    return result


def _rows(value: object) -> list:
    return [row for row in value if isinstance(row, Mapping)] if isinstance(value, (list, tuple)) else []


def timed_words_by_id(alignment_data: Mapping | None) -> dict[str, Mapping]:
    if not isinstance(alignment_data, Mapping):
        return {}
    return {
        row["id"]: row for row in _rows(alignment_data.get("words"))
        if isinstance(row.get("id"), str) and type(row.get("start_ms")) is int and type(row.get("end_ms")) is int
    }


def longest_pause(words: list[Mapping], start_ms: int | None = None) -> tuple[int, int, str | None]:
    """Return displayed gap, left word index and review severity. The first maximum wins ties."""
    gaps = [
        max(0, b["start_ms"] - (a["end_ms"] if start_ms is None else max(a["end_ms"], start_ms)))
        for a, b in pairwise(words)
    ]
    if not gaps:
        return 0, -1, None
    gap = max(gaps)
    index = gaps.index(gap)
    if gap >= 3500 or (index == 0 and gap >= 2500):
        return gap, index, "s0"
    return gap, index, "s1" if gap >= 2500 else None


def _pause_distribution(words_by_id: dict, cues: tuple[CueRecord, ...]) -> dict:
    gaps = []
    s0 = s1 = 0
    for cue in cues:
        gap, _, severity = longest_pause(
            [words_by_id[wid] for wid in cue.word_ids if wid in words_by_id],
            cue.start_ms,
        )
        gaps.append(gap)
        s0 += severity == "s0"
        s1 += severity == "s1"
    stats_only = sum(2000 < gap < 2500 for gap in gaps)
    return {
        "id": "C3", "key": "residual_internal_pause_distribution", "label": "残余句内异常长静音分布",
        "total_cue_count": len(cues),
        "gt_2000ms_cue_count": sum(gap > 2000 for gap in gaps),
        "gt_2500ms_cue_count": sum(gap > 2500 for gap in gaps),
        "band_2000_2500_count": stats_only,
        "r11_s0_cue_count": s0,
        "s1_mid_pause_cue_count": s1,
        "max_internal_pause_ms": max(gaps, default=0),
        "review_tiering": {
            "r11_s0_mandatory_full_clip": s0,
            "s1_cat_a_priority_2500_3500": s1,
            "stats_only_2000_2500": stats_only,
        },
    }


def _rate(count: int, total: int) -> float:
    return round(100 * count / total, 2) if total else 0.0


def _acoustic_alignment(gaps: list[int]) -> dict:
    total = len(gaps)
    result = {
        "id": "C2", "key": "acoustic_pause_alignment", "label": "声学停顿贴合度",
        "intra_sentence_cut_count": total,
        "median_cut_pause_ms": float(median(gaps)) if gaps else 0.0,
    }
    for key, count in (
        ("pause_ge_200ms", sum(gap >= 200 for gap in gaps)),
        ("pause_ge_400ms", sum(gap >= 400 for gap in gaps)),
        ("hard_cut_lt_50ms", sum(gap < 50 for gap in gaps)),
    ):
        result[f"{key}_count"] = count
        result[f"{key}_rate_pct"] = _rate(count, total)
    return result


def _sentence_map(alignment: Mapping, words: dict) -> tuple[dict, set]:
    ids = list(words)
    positions = {wid: i for i, wid in enumerate(ids)}
    sentences = {}
    starts = set()
    for index, row in enumerate(_rows(alignment.get("sentences"))):
        first = positions.get(row.get("first_word_id"))
        last = positions.get(row.get("last_word_id"))
        if first is not None and last is not None:
            starts.add(ids[first])
            for wid in ids[first:last + 1]:
                sentences[wid] = row.get("id") or index
    return sentences, starts


def compute_chunking_diagnostics(
    alignment_data: Mapping, chunks_data: Mapping | None, cues: tuple[CueRecord, ...],
) -> dict:
    """Measure source chunk cuts (C1/C2) separately from final cue interiors (C3)."""
    words = timed_words_by_id(alignment_data)
    sentences, starts = _sentence_map(alignment_data, words)
    cue_by_word = {wid: cue.cue_id for cue in cues for wid in cue.word_ids}
    chunks = _rows((chunks_data or {}).get("chunks")) or [
        {"id": cue.initial_chunk_ids[-1] if cue.initial_chunk_ids else cue.cue_id, "word_ids": cue.word_ids,
         "sentence_ids": cue.sentence_ids, "english_text": cue.english_text, "start_ms": cue.start_ms}
        for cue in cues
    ]
    gaps = []
    breakdown = dict.fromkeys(_CATEGORIES, 0)
    violating_cuts = 0
    samples = []
    for prev, nxt in pairwise(chunks):
        left_ids, right_ids = prev.get("word_ids"), nxt.get("word_ids")
        if not all(isinstance(ids, (tuple, list)) and ids for ids in (left_ids, right_ids)):
            continue
        if not all(isinstance(wid, str) and wid in words for wid in (*left_ids, *right_ids)):
            continue
        a, b = left_ids[-1], right_ids[0]
        left = [str(words[wid].get("text") or "") for wid in left_ids]
        if a in sentences and b in sentences:
            if sentences[a] != sentences[b]:
                continue
            initial = a in starts
        else:
            if _terminal(left[-1]) or not set(prev.get("sentence_ids") or ()).intersection(nxt.get("sentence_ids") or ()):
                continue
            initial = len(left) == 1
        right = [str(words[wid].get("text") or "") for wid in right_ids]
        gap = max(0, words[b]["start_ms"] - words[a]["end_ms"])
        gaps.append(gap)
        categories = _categories(left, right, initial)
        violating_cuts += bool(categories)
        for category in categories:
            breakdown[category] += 1
            samples.append({
                "category": category, "chunk_id": prev.get("id"), "cue_id": cue_by_word.get(a),
                "left_text": prev.get("english_text") or " ".join(left),
                "right_text": nxt.get("english_text") or " ".join(right),
                "gap_ms": gap, "start_ms": prev.get("start_ms", words[left_ids[0]]["start_ms"]),
            })
    return {
        "C1": {
            "id": "C1", "key": "forbidden_split_breakdown", "label": "八大禁拆违规明细",
            "intra_sentence_cut_count": len(gaps),
            "violating_cut_count": violating_cuts,
            "total_violations": sum(breakdown.values()),
            "tear_rate_pct": _rate(violating_cuts, len(gaps)),
            "breakdown": breakdown,
            "samples": sorted(samples, key=lambda row: row["start_ms"])[:20],
        },
        "C2": _acoustic_alignment(gaps),
        "C3": _pause_distribution(words, cues),
    }
