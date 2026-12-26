"""Read-only sentence features and deterministic limits on index-only decisions."""

from itertools import pairwise

from archive_core.interfaces.transcription import TimedWordDTO

LEAD_GAP_MS = 2500
MARK_GAP_MS = 1500
MAX_PREFIX = 2
MAX_FRAGMENT = 3
MIN_REMAINDER = 3
MAX_TRIM_SPEECH_MS = 1000

# Closed classes are hints only. No lexical category gates candidate eligibility.
_PRONOUNS = frozenset("i me we us you he him she her it they them who whom someone anyone everyone".split())
_CONNECTORS = frozenset("and but or nor so yet for if because when while although though well oh uh um".split())
_FUNCTION = frozenset((
    "a an the this that these those my your our their his its which whose what to of in on at by "
    "from with as about into over under through after before between without is are am was were be "
    "being been have has had do does did will would shall should can could may might must not"
).split())


def _prefix_class(text):
    token = text.casefold().strip(".,:;!?—“”\"")
    if token in _CONNECTORS:
        return "DISC/CONJ"
    if token in _PRONOUNS:
        return "PRON"
    return "FUNC" if token in _FUNCTION else "CONTENT"


def candidate(sentence_id, words: tuple[TimedWordDTO, ...], syntax, previous, following):
    gaps = {i: right.start_ms - left.end_ms for i, (left, right) in enumerate(pairwise(words), 1)
            if right.start_ms - left.end_ms >= MARK_GAP_MS}
    if not any(gap >= LEAD_GAP_MS and (i <= MAX_PREFIX or len(words) <= MAX_FRAGMENT)
               for i, gap in gaps.items()):
        return None
    indexed, pauses = [], []
    spoken = 0
    for i, word in enumerate(words, 1):
        indexed.append(f"[{i - 1}] {word.text}")
        spoken += word.end_ms - word.start_ms
        if i not in gaps:
            continue
        indexed.append(f"[PAUSE {gaps[i] / 1000:.2f}s]")
        pause = {"prefix_word_count": i, "gap_ms": gaps[i], "prefix_spoken_duration_ms": spoken}
        if syntax is not None:
            reasons = [span.reason for span in syntax.protected_spans
                       if int(span.first_word_id[1:]) <= int(word.id[1:]) < int(span.last_word_id[1:])]
            relations = next((b.relations for b in syntax.boundaries if b.offset == i), ())
            pause.update(relations_at_pause=list(relations), inside_protected_span=bool(reasons),
                         protected_span_reasons=reasons)
        pauses.append(pause)
    return {"id": sentence_id, "indexed_sentence": " ".join(indexed), "total_words": len(words),
            "prev_sentence": previous, "next_sentence": following,
            "syntax_hints": {"prefix_classes": [_prefix_class(w.text) for w in words[:MAX_PREFIX]],
                             "pauses": pauses}}


def guard_decision(row, decision):
    action, count = decision["action"], decision["prefix_word_count"]
    total = row["total_words"]
    pauses = {item["prefix_word_count"]: item for item in row["syntax_hints"]["pauses"]}
    if action in {"keep", "omit_sentence"}:
        valid = count == 0 and (action == "keep" or total <= MAX_FRAGMENT)
    else:
        # The second marker may end a chained false start following the first long pause.
        valid = (1 <= count <= MAX_PREFIX and total - count >= MIN_REMAINDER and count in pauses
                 and any(i <= count and p["gap_ms"] >= LEAD_GAP_MS for i, p in pauses.items()))
        if valid and action == "trim_start":
            valid = (pauses[count]["gap_ms"] >= LEAD_GAP_MS
                     and pauses[count]["prefix_spoken_duration_ms"] < MAX_TRIM_SPEECH_MS)
    if not valid:
        return {**decision, "action": "keep", "prefix_word_count": 0, "warning": "pause_lead.guard"}
    return {**decision, "warning": None}
