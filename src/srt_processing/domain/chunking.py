"""Deterministic source grouping with punctuation pause and residual short-cue checks."""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import pairwise
from math import log1p
from statistics import median
from typing import Mapping, Protocol

from archive_core.domain import is_adjacent_number_magnitude, is_split_domain
from archive_core.interfaces.transcription import (
    BoundarySource, SourceAlignmentDTO, SpeakerLabelSource, TimedWordDTO, reconstruct_sentence_text,
)
from archive_core.interfaces.bilingual import (
    MediaBoundaryDTO, ProtectedSpanDTO, ReadingBudgetDTO, SourceChunkDTO, SourceChunkPlanDTO,
)

from archive_core.interfaces.bilingual_timing import empty_frame_count, maximum_extension_ms

from . import pause_lead
from .chunking_policy import (
    CHINESE_CPS_LIMIT, CHINESE_LINE_TARGET_UNITS, CROSS_SENTENCE_MERGE_GAP_LIMIT_MS,
    COMPLETE_SENTENCE_MAX_EMPTY_FRAMES, SHORT_MERGE_OVERSPEED_MAX_EMPTY_FRAMES, SHORT_RESPLIT_GAP_LIMIT_MS,
    ENGLISH_CPS_LIMIT, ENGLISH_MAX_CHARACTERS, MAX_CHUNK_DURATION_MS,
    MAX_EXTENSION_MS, MIN_CHUNK_DURATION_MS, MIN_CHUNK_GAP_FRAMES, FLASH_DURATION_MS,
    FINAL_PAUSE_MIN_GAP_MS, FINAL_PAUSE_MIN_SIDE_DURATION_MS,
    SWALLOWED_CLAUSE_PAUSE_MIN_GAP_MS, SWALLOWED_CLAUSE_PAUSE_MIN_SIDE_DURATION_MS,
    FINAL_RESCUE_GAP_LIMIT_MS, FINAL_RESCUE_MAX_EMPTY_FRAMES, FINAL_RESCUE_VERY_SHORT_LIMIT_MS,
    FINAL_RESCUE_OVERLONG_GAP_LIMIT_MS, FINAL_RESCUE_OVERLONG_MAX_EMPTY_FRAMES,
    GAP_NEUTRAL_MAX_FRAMES, GAP_WEAK_MAX_FRAMES, GAP_RELATIVE_MIN_SAMPLES,
    GAP_RELATIVE_WEAK_Z, GAP_RELATIVE_STRONG_Z, SCORE_FIELDS, chunking_policy,
)


@dataclass(frozen=True)
class SyntaxBoundary:
    """All observed relations at one canonical word-boundary offset."""

    offset: int
    relations: tuple[str, ...]


@dataclass(frozen=True)
class SyntaxSpan:
    """A typed half-open canonical word range, relative to the complete sentence."""

    first: int
    last: int
    kind: str


@dataclass(frozen=True)
class SyntaxAnalysis:
    """Typed structure, never a parser confidence or a pre-summed boundary cost."""

    boundaries: tuple[SyntaxBoundary, ...]
    protected_spans: tuple[ProtectedSpanDTO, ...]
    spans: tuple[SyntaxSpan, ...] = ()
    lca_depth: tuple[int, ...] = ()  # Entry n-1 describes the cut before word n.


class ConstituencyAnalyzer(Protocol):
    @property
    def identity(self) -> Mapping[str, object]: ...

    def analyze(self, words: tuple[TimedWordDTO, ...]) -> SyntaxAnalysis: ...


def chunk_issues(text: str, duration: int) -> tuple[str, ...]:
    issues = []
    if len(text) > ENGLISH_MAX_CHARACTERS:
        issues.append("english.capacity")
    if duration > MAX_CHUNK_DURATION_MS:
        issues.append("timing.maximum_duration")
    if duration < MIN_CHUNK_DURATION_MS:
        issues.append("timing.minimum_duration")
    if len(text) * 1000 > ENGLISH_CPS_LIMIT * duration:
        issues.append("reading.english_cps")
    return tuple(issues)


def reading_budget(media, start_ms, base_end_ms, next_start_ms):
    duration = base_end_ms - start_ms
    extension = maximum_extension_ms(media, start_ms, base_end_ms, next_start_ms)
    budget = ReadingBudgetDTO(
        base_units=CHINESE_CPS_LIMIT * duration // 1000,
        maximum_units=CHINESE_CPS_LIMIT * (duration + extension) // 1000,
        extension_ms=extension, chinese_line_target_units=CHINESE_LINE_TARGET_UNITS,
    )
    issues = ()
    if next_start_ms is not None:
        count = empty_frame_count(media, base_end_ms, next_start_ms)
        if count is None:
            issues = ("timing.frame_gap_unverified",)
        elif count < MIN_CHUNK_GAP_FRAMES:
            issues = ("timing.short_frame_gap",)
    return budget, issues


_STRONG_RELATIONS = frozenset({
    "subject.predicate", "noun.infinitive", "connector.after",
})
_GOOD_RELATIONS = frozenset({"clause.independent", "clause.coordinate", "clause.adverbial", "clause.interrogative"})
_DEPENDENT_SPANS = frozenset({"relative", "adverbial", "infinitive", "complement"})
_SCORE_FIELDS = len(SCORE_FIELDS)
_CPS_SCORE = SCORE_FIELDS.index("cps_exceed_cue_count")
_PAUSE_SCORE = SCORE_FIELDS.index("negative_pause_reward")


def _structural_level(relations):
    if (_STRONG_RELATIONS.intersection(relations)
            or ("predicate.complement" in relations and "clause.adverbial" not in relations)):
        return 2
    if {"attachment.quantity", "attachment.nominal-of", "attachment.coordination",
            "attachment.adjectival", "noun.clause", "evidence.relative.subject-embedded"}.intersection(relations):
        return 1
    if "attachment.adverbial" in relations and "punctuation" not in relations:
        return 1
    return 0


def _ordinary_grade(relations):
    if _structural_level(relations):
        return 0  # This event is already charged once at its highest structural level.
    if _GOOD_RELATIONS.intersection(relations):
        return 0
    if "clause.relative" in relations:
        return 0 if "evidence.relative.comma" in relations else 1
    if "punctuation" in relations or "subject.predicate.long-np" in relations:
        return 1
    if "phrase.preposition" in relations:
        return 2
    return 3


def _canonical_punctuation(words):
    boundaries, protected = [], []
    for offset, (left, right) in enumerate(zip(words, words[1:]), 1):
        if left.text.endswith(",") and left.text[-2:-1].isdecimal() and right.text[0].isdecimal():
            protected.append(ProtectedSpanDTO(left.id, right.id, "canonical.numeric-comma.v1"))
        elif is_split_domain(left.text, right.text):
            protected.append(ProtectedSpanDTO(left.id, right.id, "canonical.split-domain.v1"))
        elif is_adjacent_number_magnitude(left.text, right.text):
            protected.append(ProtectedSpanDTO(left.id, right.id, "canonical.number-magnitude.v1"))
        elif (left.text.endswith(",") and left.text[:-1].isalpha()
              and left.text[:-1].casefold() == right.text.rstrip(",;:.?!").casefold()):
            protected.append(ProtectedSpanDTO(left.id, right.id, "stanza.reduplication.v1"))
        elif left.text.endswith((",", ";", ":", ".", "?", "!")):
            boundaries.append(SyntaxBoundary(offset, ("punctuation",)))
    return SyntaxAnalysis(tuple(boundaries), tuple(protected))


class _PartitionScorer:
    """Additive cue/boundary cost with an explicit previous-cue rhythm state."""

    def __init__(self, words, analysis, media, confirmed=(), *, use_gap=True,
                 use_relative_gap=True, use_reading=True, use_rhythm=True, sentence_ranges=None):
        self.words, self.media = words, media
        self._metrics = {}
        self._partition_costs = {}
        self.use_gap, self.use_relative_gap = use_gap, use_relative_gap
        self.use_reading, self.use_rhythm = use_reading, use_rhythm
        self.positions = {word.id: n for n, word in enumerate(words)}
        self.forbidden = set()
        for span in analysis.protected_spans + confirmed:
            if span.first_word_id in self.positions and span.last_word_id in self.positions:
                first, last = self.positions[span.first_word_id], self.positions[span.last_word_id]
                if last < first:
                    raise ValueError("reversed syntax protection")
                self.forbidden.update(range(first + 1, last + 1))
        self.relations = {n: {"ordinary"} for n in range(1, len(words))}
        seen = set()
        for boundary in analysis.boundaries:
            if (not isinstance(boundary, SyntaxBoundary) or type(boundary.offset) is not int
                    or not 0 < boundary.offset < len(words) or boundary.offset in seen
                    or not isinstance(boundary.relations, tuple) or not boundary.relations
                    or any(not isinstance(item, str) or not item for item in boundary.relations)):
                raise ValueError("syntax must contain unique typed canonical word boundaries")
            seen.add(boundary.offset)
            self.relations[boundary.offset].update(boundary.relations)
        for span in analysis.spans:
            if (not isinstance(span, SyntaxSpan) or type(span.first) is not int or type(span.last) is not int
                    or not 0 <= span.first < span.last <= len(words)
                    or span.kind not in {"statement", *_DEPENDENT_SPANS}):
                raise ValueError("syntax span must identify a typed canonical word range")
        depths = analysis.lca_depth
        if (not isinstance(depths, tuple) or (depths and len(depths) != len(words) - 1)
                or any(type(value) is not int or value < 0 for value in depths)):
            raise ValueError("lca_depth must cover every canonical word boundary with nonnegative integers")
        self.depths = (0, *depths) if depths else (0,) * len(words)
        # Depths are additive. A connector must not win by saving depth on other cuts.
        self.connector_depth = sum(self.depths) + 1
        self.spans = analysis.spans
        statements = tuple(span for span in analysis.spans if span.kind == "statement")
        # Coordinated child statements, rather than their umbrella S, are the units.
        self.statements = tuple(span for span in statements if not any(
            span.first <= child.first and child.last <= span.last and child != span
            for child in statements
        ))
        self.frames = {}
        if media is not None:
            # Words sharing a single protected display anchor have no intervening frame gap.
            self.frames = {n: (0 if n in self.forbidden and left.end_ms > right.start_ms
                               else empty_frame_count(media, left.end_ms, right.start_ms))
                           for n, (left, right) in enumerate(pairwise(words), 1)}
        ranges = sentence_ranges if sentence_ranges is not None else ((0, len(words)),)
        self.relative_stats = {}
        self.relative_center, self.relative_mad = None, 0
        for first, last in ranges:
            samples = [log1p(self.frames[n]) for n in range(first + 1, last)
                       if self.frames.get(n) is not None]
            center = median(samples) if len(samples) >= GAP_RELATIVE_MIN_SAMPLES else None
            mad = median(abs(sample - center) for sample in samples) if center is not None else 0
            self.relative_stats.update((n, (center, mad)) for n in range(first + 1, last))
            if len(ranges) == 1:
                self.relative_center, self.relative_mad = center, mad

    def metrics(self, first, last):
        if (first, last) not in self._metrics:
            part = self.words[first:last]
            self._metrics[first, last] = len(reconstruct_sentence_text(part)), part[-1].end_ms - part[0].start_ms
        return self._metrics[first, last]

    def legal(self, first, last):
        characters, duration = self.metrics(first, last)
        return (first not in self.forbidden and last not in self.forbidden
                and characters <= ENGLISH_MAX_CHARACTERS and 0 < duration <= MAX_CHUNK_DURATION_MS)

    def cue_level(self, first, last, previous_first=None):
        if not first:
            return 0  # The source start is not a cut introduced by this partition.
        # All manifestations of the cut at `first` are charged on its right cue.
        return 2 if self.mixes_statements(first, last, previous_first) else _structural_level(self.relations[first])

    def mixes_statements(self, first, last, previous_first):
        left_head = previous_first is not None and any(
            previous_first < span.first < first < span.last for span in self.statements
        )
        later_statement = any(first < span.first < last for span in self.statements)
        starts_in_tail = any(span.first < first < span.last for span in self.statements)
        dependent_tail = any(span.kind in _DEPENDENT_SPANS and span.first <= first < span.last
                             for span in self.spans)
        return left_head or (later_statement and (starts_in_tail or dependent_tail))

    def pause_reward(self, first, level):
        if not self.use_gap or not first or level:
            return 0
        relations = self.relations[first]
        if _ordinary_grade(relations) == 3:
            return 0
        frames = self.frames.get(first)
        if frames is None or frames <= GAP_NEUTRAL_MAX_FRAMES:
            return 0
        fixed = 1 if frames <= GAP_WEAK_MAX_FRAMES else 2
        relative = 0
        center, mad = self.relative_stats.get(first, (None, 0))
        if self.use_relative_gap and mad:
            z = (log1p(frames) - center) / mad
            relative = 2 if z >= GAP_RELATIVE_STRONG_Z else (1 if z >= GAP_RELATIVE_WEAK_Z else 0)
        return min(2, fixed + relative)

    def _can_split_pause(self, first, cut, last):
        if (not self.use_gap or cut in self.forbidden
                or self.words[cut].start_ms - self.words[cut - 1].end_ms < SWALLOWED_CLAUSE_PAUSE_MIN_GAP_MS
                or (self.media is not None and (self.frames.get(cut) or 0) < MIN_CHUNK_GAP_FRAMES)
                or _structural_level(self.relations[cut]) or _ordinary_grade(self.relations[cut]) > 1
                or self.mixes_statements(cut, last, first)):
            return False
        for start, end in ((first, cut), (cut, last)):
            characters, duration = self.metrics(start, end)
            if (not self.legal(start, end) or duration < SWALLOWED_CLAUSE_PAUSE_MIN_SIDE_DURATION_MS
                    or (self.use_reading and characters * 1000 > ENGLISH_CPS_LIMIT * duration)):
                return False
        return True

    def swallowed_clause_pauses(self, first, last):
        if not self.use_gap:
            return 0
        return sum(self._can_split_pause(first, cut, last) for cut in range(first + 1, last))

    def cost(self, first, last, previous_first=None, *, ignore_statement_mixing=False):
        characters, duration = self.metrics(first, last)
        level = (_structural_level(self.relations[first]) if ignore_statement_mixing
                 else self.cue_level(first, last, previous_first))
        grade = _ordinary_grade(self.relations[first]) if first and not level else 0
        # Neutralize the earlier grade-1 fee only against a legal single-cue alternative
        # that would swallow this pause. Mandatory capacity splits retain their grade.
        if (grade == 1 and previous_first is not None and self.legal(previous_first, last)
                and self._can_split_pause(previous_first, first, last)):
            grade = 0
        cps_excess = max(0, characters * 1000 - ENGLISH_CPS_LIMIT * duration) if self.use_reading else 0
        previous_characters = self.metrics(previous_first, first)[0] if previous_first is not None else None
        rhythm = abs(characters - previous_characters) if self.use_rhythm and previous_characters is not None else 0
        depth = self.connector_depth if first and "connector.after" in self.relations[first] else self.depths[first]
        return (int(level == 2) + int(duration < FLASH_DURATION_MS), int(level == 1),
                int(duration < MIN_CHUNK_DURATION_MS), max(0, MIN_CHUNK_DURATION_MS - duration),
                int(grade == 3), int(grade == 2), int(grade == 1), int(cps_excess > 0), cps_excess,
                self.swallowed_clause_pauses(first, last), 1, -self.pause_reward(first, level),
                depth, rhythm, characters * characters)

    def score(self, parts):
        total, cuts, first, previous_first = [0] * _SCORE_FIELDS, [], 0, None
        for part in parts:
            last = first + len(part)
            if not part or tuple(word.id for word in part) != tuple(word.id for word in self.words[first:last]):
                raise ValueError("partition must preserve continuous canonical source coverage")
            # Rescue compares many whole-document partitions differing in just a few cues.
            key = first, last, previous_first
            if key not in self._partition_costs:
                self._partition_costs[key] = self.cost(*key)
            total = [a + b for a, b in zip(total, self._partition_costs[key])]
            previous_first = first
            cuts.append(last)
            first = last
        if first != len(self.words):
            raise ValueError("partition must cover all canonical words")
        return (*total, tuple(cuts))


def evaluate_partition(words, parts, analysis, media=None, *, use_gap=True, use_relative_gap=True,
                       use_reading=True, use_rhythm=True):
    """Pure diagnostic score; options isolate requested ablations, not legacy algorithms."""
    return _PartitionScorer(words, analysis, media, use_gap=use_gap, use_relative_gap=use_relative_gap,
                            use_reading=use_reading, use_rhythm=use_rhythm).score(parts)


def _split_sentence(words, analysis, confirmed, *, stanza_media=None, use_gap=True,
                    use_relative_gap=True, use_reading=True, use_rhythm=True):
    scorer = _PartitionScorer(words, analysis, stanza_media, confirmed, use_gap=use_gap,
                              use_relative_gap=use_relative_gap, use_reading=use_reading,
                              use_rhythm=use_rhythm)
    return _best_sentence_partition(scorer)


def _best_sentence_partition(scorer, *, minimum_ms=1, overlong_core=None):
    words = scorer.words
    core_duration = scorer.metrics(*overlong_core)[1] if overlong_core else 0
    score_fields = _SCORE_FIELDS + int(overlong_core is not None)

    @lru_cache(maxsize=None)
    def best(first, previous_first):
        if first == len(words):
            return (0,) * score_fields + ((),), ()
        choices = []
        for last in range(first + 1, len(words) + 1):
            characters, duration = scorer.metrics(first, last)
            if characters > ENGLISH_MAX_CHARACTERS:
                break  # Capacity is monotone along canonical source words.
            added_ms = 0
            if duration > MAX_CHUNK_DURATION_MS:
                if overlong_core is None or first > overlong_core[0]:
                    break
                if last < overlong_core[1] or (first == 0 and last == len(words)):
                    continue
                added_ms = duration - core_duration
            if duration < minimum_ms or first in scorer.forbidden or last in scorer.forbidden:
                continue
            suffix = best(last, first)
            if suffix is None:
                continue
            suffix_score, suffix_parts = suffix
            local = scorer.cost(first, last, previous_first)
            if overlong_core is not None:
                local = (*local[:4], added_ms, *local[4:])
            score = tuple(a + b for a, b in zip(local, suffix_score[:-1])) + ((last,) + suffix_score[-1],)
            choices.append((score, (words[first:last],) + suffix_parts))
        return min(choices, key=lambda item: item[0]) if choices else None

    result = best(0, None)
    return result[1] if result else None


def _apply_overlong_rescue(groups, scorer, failed_sentences, confirmed):
    replacements = []
    for part in groups:
        analysis = failed_sentences.get(part[0].id)
        if analysis is None:
            replacements.append(part)
            continue
        # A failed sentence exceeds the short-merge limits and retains its full word range.
        local = _PartitionScorer(part, analysis, scorer.media, confirmed)
        cuts = (cut for cut in range(len(part) + 1) if cut not in local.forbidden)
        overlong = tuple((first, last) for first, last in pairwise(cuts)
                         if local.metrics(first, last)[1] > MAX_CHUNK_DURATION_MS)
        if len(overlong) == 1 and overlong[0][1] - overlong[0][0] > 1:
            core = overlong[0]
            if local.metrics(*core)[0] <= ENGLISH_MAX_CHARACTERS:
                split = (_best_sentence_partition(local, minimum_ms=MIN_CHUNK_DURATION_MS, overlong_core=core)
                         or _best_sentence_partition(local, overlong_core=core))
                if split:
                    replacements.extend(split)
                    continue
        replacements.append(part)
    groups[:] = replacements


def _duration(part):
    return part[-1].end_ms - part[0].start_ms


def _complete(part, sentence):
    return part[0].id == sentence.first_word_id and part[-1].id == sentence.last_word_id


_OFFICIAL_SPEAKER_SOURCES = frozenset({SpeakerLabelSource.EXPLICIT, SpeakerLabelSource.INHERITED})


def _same_official_speaker(left, right):
    return (left.speaker_label is not None and left.speaker_label == right.speaker_label
            and left.speaker_label_source in _OFFICIAL_SPEAKER_SOURCES
            and right.speaker_label_source in _OFFICIAL_SPEAKER_SOURCES)


def _cross_sentence_allowed(sentence_ids, source_sentences, section_for_sentence):
    if len({section_for_sentence.get(sid) for sid in sentence_ids}) > 1:
        return False
    original = tuple(source_sentences[sid] for sid in sentence_ids)
    if len({sentence.speaker_label for sentence in original if sentence.speaker_label is not None}) > 1:
        return False
    grouped = (sentence for sentence in original if sentence.speaker_group is not None)
    if any(left.speaker_group != right.speaker_group and not _same_official_speaker(left, right)
           for left, right in pairwise(grouped)):
        return False
    return all(left.boundary_source != BoundarySource.SPEAKER_CHANGE
               and 0 <= right.start_ms - left.end_ms < CROSS_SENTENCE_MERGE_GAP_LIMIT_MS
               for left, right in pairwise(original))


def _same_speaker_and_section(left, right, section_for_sentence):
    section = section_for_sentence.get(left.id)
    if not section or section != section_for_sentence.get(right.id):
        return False
    if left.speaker_group is not None and left.speaker_group == right.speaker_group:
        return True
    label = left.speaker_label
    if not label or label != right.speaker_label:
        return False
    normalized = label.strip().casefold()
    return bool(normalized and normalized not in {"unknown", "unknown speaker"}
                and not normalized.startswith("unidentified"))


def _allow_short_pair(left, right, left_ids, right_ids, source_sentences):
    return (len(left_ids) == len(right_ids) == 1 and left_ids != right_ids
            and _duration(left) < MIN_CHUNK_DURATION_MS and _duration(right) < MIN_CHUNK_DURATION_MS
            and _complete(left, source_sentences[left_ids[0]])
            and _complete(right, source_sentences[right_ids[0]]))


def _allow_short_lead(left, right, left_ids, right_ids, source_sentences, section_for_sentence):
    if len(left_ids) != 1 or len(right_ids) != 1 or left_ids == right_ids:
        return False
    a, b = source_sentences[left_ids[0]], source_sentences[right_ids[0]]
    return (_duration(left) < MIN_CHUNK_DURATION_MS and _complete(left, a)
            and right[0].id == b.first_word_id and _same_speaker_and_section(a, b, section_for_sentence)
            and reconstruct_sentence_text(left).casefold() in {"yeah.", "well", "and", "so"})


def _short_merge_fits(combined, allow_short, empty_frames):
    allowed_issues = set()
    if allow_short:
        allowed_issues.add("timing.minimum_duration")
    if empty_frames is not None and empty_frames <= SHORT_MERGE_OVERSPEED_MAX_EMPTY_FRAMES:
        allowed_issues.add("reading.english_cps")
    return set(chunk_issues(reconstruct_sentence_text(combined), _duration(combined))) <= allowed_issues


def _short_merge_score(score, removed_frames=0, removed_ms=0):
    # Preserve the DP objective elsewhere; for rescue, losing a larger pause
    # costs more even within the neutral PTS band of the original scorer.
    return (score[:_CPS_SCORE] + (removed_frames, removed_ms, score[_PAUSE_SCORE])
            + score[_CPS_SCORE:_PAUSE_SCORE] + score[_PAUSE_SCORE + 1:])


def _merge_short_chunks(groups, scorer, sentences, source_sentences, section_for_sentence):
    current = 0
    while current < len(groups):
        part = groups[current]
        if _duration(part) < MIN_CHUNK_DURATION_MS:
            options = []
            baseline = None
            for neighbor in (current - 1, current + 1):
                if not 0 <= neighbor < len(groups):
                    continue
                first, last = sorted((current, neighbor))
                left, right = groups[first], groups[last]
                combined = left + right
                ids = sentences(combined)
                if not _cross_sentence_allowed(ids, source_sentences, section_for_sentence):
                    continue
                left_ids, right_ids = sentences(left), sentences(right)
                if len(left_ids) > 1 and _duration(left) < MIN_CHUNK_DURATION_MS:
                    continue  # A still-short merged pair has completed its rescue.
                if (len(ids) > 1 and not (
                        combined[0].id == source_sentences[ids[0]].first_word_id
                        and combined[-1].id == source_sentences[ids[-1]].last_word_id)
                        and not _allow_short_lead(
                            left, right, left_ids, right_ids, source_sentences, section_for_sentence)):
                    continue
                allow_short = _allow_short_pair(left, right, left_ids, right_ids, source_sentences)
                empty_frames = scorer.frames.get(scorer.positions[right[0].id])
                if not _short_merge_fits(combined, allow_short, empty_frames):
                    continue
                candidate = groups[:first] + [combined] + groups[last + 1:]
                if baseline is None:
                    baseline = _short_merge_score(scorer.score(groups))
                gap_ms = right[0].start_ms - left[-1].end_ms
                score = _short_merge_score(scorer.score(candidate), empty_frames or 0, gap_ms)
                if score < baseline:
                    options.append((score, first, last, combined))
            if options:
                _, first, last, combined = min(options, key=lambda option: option[0])
                groups[first:last + 1] = [combined]
                current = first + 1
                continue
        current += 1


_TRAILING_CONNECTORS = frozenset({"and", "but", "or", "nor", "because", "if", "whether"})


def _resplit_grade(scorer, first, cut, last):
    if scorer.words[cut - 1].text.casefold() in _TRAILING_CONNECTORS:
        return None
    relations = scorer.relations[cut]
    if relations.intersection({"connector.after", "subject.predicate", "noun.infinitive"}):
        return None
    grade = _structural_level(relations)
    if (relations - {"ordinary"} == {"predicate.complement"}
            and scorer.words[cut].text.casefold() == "whether"
            and any(span.first == cut and span.kind == "complement" for span in scorer.spans)
            and any("subject.predicate" in scorer.relations[offset] for offset in range(first + 1, cut))
            and not scorer.mixes_statements(cut, last, None)):
        # The clause's left predicate is complete, even after a lead-in in this window.
        return grade
    if scorer.mixes_statements(cut, last, first):
        return None
    if not grade:
        return 0 if relations.intersection(_GOOD_RELATIONS | {"punctuation", "phrase.preposition"}) else None
    if "clause.relative" in relations and "predicate.complement" not in relations and any(
            span.first == cut and span.last <= last and span.kind == "relative" for span in scorer.spans):
        return grade
    if relations - {"ordinary"} != {"predicate.complement"}:
        return None
    complement = any(span.first == cut and span.kind == "complement" for span in scorer.spans)
    if not complement:
        return None
    right_start = scorer.words[cut].text.casefold()
    if (right_start.endswith("ing") and cut - 1 > first and cut - 1 in scorer.forbidden
            and any(span.last == cut and span.first >= first and span.kind == "complement"
                    for span in scorer.spans)):
        return grade
    return None


def _estimated_peak_cps(scorer, first, cut, last):
    rates = []
    for start, end in ((first, cut), (cut, last)):
        characters, duration = scorer.metrics(start, end)
        next_start = scorer.words[end].start_ms if end < len(scorer.words) else None
        extension = maximum_extension_ms(
            scorer.media, scorer.words[start].start_ms, scorer.words[end - 1].end_ms, next_start)
        rates.append(characters * 1000 / (duration + extension))
    return max(rates)


def _resplit_short_chunks(groups, scorer, sentences, source_sentences):
    used = set()
    for current, part in enumerate(groups):
        if current in used or _duration(part) >= MIN_CHUNK_DURATION_MS:
            continue
        ids = sentences(part)
        if len(ids) != 1 or _complete(part, source_sentences[ids[0]]):
            continue
        baseline = None
        options = []
        for neighbor in (current - 1, current + 1):
            if not 0 <= neighbor < len(groups) or neighbor in used or sentences(groups[neighbor]) != ids:
                continue
            position = min(current, neighbor)
            left, right = groups[position:position + 2]
            first = scorer.positions[left[0].id]
            old_cut = scorer.positions[right[0].id]
            last = scorer.positions[right[-1].id] + 1
            old_gap = right[0].start_ms - left[-1].end_ms
            peak_limit = max(ENGLISH_CPS_LIMIT, _estimated_peak_cps(scorer, first, old_cut, last))
            for cut in range(first + 1, last):
                gap = scorer.words[cut].start_ms - scorer.words[cut - 1].end_ms
                if gap <= max(old_gap, SHORT_RESPLIT_GAP_LIMIT_MS):
                    continue
                if not (scorer.legal(first, cut) and scorer.legal(cut, last)
                        and min(scorer.metrics(first, cut)[1], scorer.metrics(cut, last)[1]) >= MIN_CHUNK_DURATION_MS):
                    continue
                grade = _resplit_grade(scorer, first, cut, last)
                if grade is None:
                    continue
                peak = _estimated_peak_cps(scorer, first, cut, last)
                if peak > peak_limit:
                    continue
                split = [scorer.words[first:cut], scorer.words[cut:last]]
                if baseline is None:
                    baseline = scorer.score(groups)
                score = scorer.score(groups[:position] + split + groups[position + 2:])
                # A documented exception can absorb only its own relation charge.
                if (score[0] - int(grade == 2), score[1] - int(grade == 1)) > baseline[:2]:
                    continue
                options.append((-gap, peak, score, cut, position, split))
        if options:
            _, _, _, _, position, split = min(options, key=lambda option: option[:4])
            groups[position:position + 2] = split
            used.update((position, position + 1))


def _merge_complete_sentences(groups, scorer, sentences, source_sentences, section_for_sentence):
    current = 0
    while current + 1 < len(groups):
        left, right = groups[current:current + 2]
        ids = sentences(left + right)
        if (len(ids) == 2 and sentences(left) == ids[:1] and sentences(right) == ids[1:]
                and _duration(left) >= MIN_CHUNK_DURATION_MS and _duration(right) >= MIN_CHUNK_DURATION_MS):
            a, b = (source_sentences[sid] for sid in ids)
            combined = left + right
            first, last = scorer.positions[combined[0].id], scorer.positions[combined[-1].id] + 1
            if (_complete(left, a) and _complete(right, b)
                    and _same_speaker_and_section(a, b, section_for_sentence)
                    and _cross_sentence_allowed(ids, source_sentences, section_for_sentence)
                    and (frames := scorer.frames.get(scorer.positions[right[0].id])) is not None
                    and frames <= COMPLETE_SENTENCE_MAX_EMPTY_FRAMES
                    and scorer.legal(first, last)
                    and not chunk_issues(reconstruct_sentence_text(combined), _duration(combined))):
                candidate = groups[:current] + [combined] + groups[current + 2:]
                if scorer.score(candidate) < scorer.score(groups):
                    groups[current:current + 2] = [combined]
        current += 1


def _split_final_punctuation_pauses(groups, scorer, sentences, punctuation_offsets):
    result = []
    for part in groups:
        if len(sentences(part)) != 1:
            result.append(part)
            continue
        first = scorer.positions[part[0].id]
        last = scorer.positions[part[-1].id] + 1
        options = []
        for cut in range(first + 1, last):
            if cut not in punctuation_offsets:
                continue
            gap = scorer.words[cut].start_ms - scorer.words[cut - 1].end_ms
            if gap < FINAL_PAUSE_MIN_GAP_MS or (scorer.frames.get(cut) or 0) < MIN_CHUNK_GAP_FRAMES:
                continue
            if not scorer.legal(first, cut) or not scorer.legal(cut, last):
                continue
            if scorer.cue_level(cut, last, first) == 2:
                continue
            sides = (scorer.metrics(first, cut), scorer.metrics(cut, last))
            if any(duration < FINAL_PAUSE_MIN_SIDE_DURATION_MS or characters * 1000 > ENGLISH_CPS_LIMIT * duration
                   for characters, duration in sides):
                continue
            options.append((-gap, cut))
        if options:
            _, cut = min(options)
            result.extend((scorer.words[first:cut], scorer.words[cut:last]))
        else:
            result.append(part)
    groups[:] = result


def _final_rescue_gap(left, right, scorer, gap_limit, frame_limit):
    gap = right[0].start_ms - left[-1].end_ms
    frames = scorer.frames.get(scorer.positions[right[0].id])
    if 0 <= gap <= gap_limit and frames is not None and 0 <= frames <= frame_limit:
        return gap, frames
    return None


def _final_same_sentence_merge_score(groups, position, combined, scorer, gap, frames):
    # Reprice only newly mixed statements at the two cuts that keep their word anchors.
    first = scorer.positions[combined[0].id]
    removed = scorer.positions[groups[position + 1][0].id]
    last = first + len(combined)
    previous = scorer.positions[groups[position - 1][0].id] if position else None
    edges = [(first, removed, previous, last, previous)]
    if position + 2 < len(groups):
        following = last + len(groups[position + 2])
        edges.append((last, following, removed, following, first))
    adjustments = [
        (scorer.cost(cut, new_end, new_previous),
         scorer.cost(cut, new_end, new_previous, ignore_statement_mixing=True))
        for cut, old_end, old_previous, new_end, new_previous in edges
        if cut and not scorer.mixes_statements(cut, old_end, old_previous)
        and scorer.mixes_statements(cut, new_end, new_previous)
    ]
    if adjustments:
        original = scorer.score(groups)
        merged = scorer.score(groups[:position] + [combined] + groups[position + 2:])
        adjusted = tuple(value + sum(after[field] - before[field] for before, after in adjustments)
                         for field, value in enumerate(merged[:-1])) + merged[-1:]
        baseline = _short_merge_score(original)
        score = _short_merge_score(adjusted, frames, gap)
        if score < baseline <= _short_merge_score(merged, frames, gap):
            return score
    return None


def _rescue_final_short_chunks(groups, scorer, sentences, source_sentences, section_for_sentence):
    used = set()
    current = 0
    while current < len(groups):
        part = groups[current]
        options = []
        if part[0].id not in used and _duration(part) < MIN_CHUNK_DURATION_MS:
            for position in (current - 1, current):
                if not 0 <= position < len(groups) - 1:
                    continue
                left, right = groups[position:position + 2]
                combined = left + right
                if left[0].id in used or right[0].id in used or len(sentences(combined)) != 1:
                    continue
                gap = _final_rescue_gap(left, right, scorer, FINAL_RESCUE_GAP_LIMIT_MS,
                                        FINAL_RESCUE_MAX_EMPTY_FRAMES)
                first, last = scorer.positions[left[0].id], scorer.positions[right[-1].id] + 1
                if (gap is None or not scorer.legal(first, last)
                        or chunk_issues(reconstruct_sentence_text(combined), _duration(combined))):
                    continue
                score = _final_same_sentence_merge_score(groups, position, combined, scorer, *gap)
                if score is not None:
                    options.append((score, position, combined))
        if options:
            _, position, combined = min(options, key=lambda option: option[:2])
            groups[position:position + 2] = [combined]
            used.add(combined[0].id)
            current = position + 1
        else:
            current += 1

    for overlong in (False, True):
        current = 0
        while current + 1 < len(groups):
            left, right = groups[current:current + 2]
            left_ms = _duration(left)
            if ((FINAL_RESCUE_VERY_SHORT_LIMIT_MS <= left_ms < MIN_CHUNK_DURATION_MS if overlong
                    else left_ms < FINAL_RESCUE_VERY_SHORT_LIMIT_MS)
                    and _can_rescue_final_short_lead(left, right, scorer, sentences, source_sentences,
                                                     section_for_sentence, overlong=overlong)):
                groups[current:current + 2] = [left + right]
            current += 1


def _can_rescue_final_short_lead(left, right, scorer, sentences, source_sentences,
                                 section_for_sentence, *, overlong):
    gap_limit = FINAL_RESCUE_OVERLONG_GAP_LIMIT_MS if overlong else FINAL_RESCUE_GAP_LIMIT_MS
    frame_limit = FINAL_RESCUE_OVERLONG_MAX_EMPTY_FRAMES if overlong else FINAL_RESCUE_MAX_EMPTY_FRAMES
    if _duration(right) > MAX_CHUNK_DURATION_MS or _final_rescue_gap(left, right, scorer, gap_limit, frame_limit) is None:
        return False
    first, cut, last = (scorer.positions[left[0].id], scorer.positions[right[0].id],
                        scorer.positions[right[-1].id] + 1)
    if first in scorer.forbidden or last in scorer.forbidden:
        return False
    characters, duration = scorer.metrics(first, last)
    if characters > ENGLISH_MAX_CHARACTERS or duration < MIN_CHUNK_DURATION_MS:
        return False
    ids = sentences(left + right)
    if len(ids) > 1:
        if (overlong or len(ids) != 2 or sentences(left) != ids[:1] or sentences(right) != ids[1:]
                or not _cross_sentence_allowed(ids, source_sentences, section_for_sentence)):
            return False
        a, b = (source_sentences[sid] for sid in ids)
        if (not _complete(left, a) or right[0].id != b.first_word_id
                or not _same_speaker_and_section(a, b, section_for_sentence)):
            return False
    left_characters, left_ms = scorer.metrics(first, cut)
    extension = maximum_extension_ms(scorer.media, left[0].start_ms, left[-1].end_ms, right[0].start_ms)
    if left_ms >= FLASH_DURATION_MS and left_characters * 1000 <= ENGLISH_CPS_LIMIT * (left_ms + extension):
        return False
    if overlong:
        return duration > MAX_CHUNK_DURATION_MS and characters * 1000 <= ENGLISH_CPS_LIMIT * duration
    right_characters, right_ms = scorer.metrics(cut, last)
    return (characters * 1000 <= ENGLISH_CPS_LIMIT * duration
            or characters * left_ms <= left_characters * duration
            or characters * right_ms <= right_characters * duration)


def _needs_analysis(part):
    return (len(reconstruct_sentence_text(part)) > ENGLISH_MAX_CHARACTERS
            or _duration(part) > MAX_CHUNK_DURATION_MS
            or any(right.start_ms - left.end_ms >= SWALLOWED_CLAUSE_PAUSE_MIN_GAP_MS
                   and left.end_ms - part[0].start_ms >= SWALLOWED_CLAUSE_PAUSE_MIN_SIDE_DURATION_MS
                   and part[-1].end_ms - right.start_ms >= SWALLOWED_CLAUSE_PAUSE_MIN_SIDE_DURATION_MS
                   for left, right in pairwise(part)))


def analyze_sentences(alignment, analyzer):
    analyses = {}
    for sentence in alignment.sentences:
        part = alignment.words[int(sentence.first_word_id[1:]) - 1:int(sentence.last_word_id[1:])]
        if _needs_analysis(part):
            raw = analyzer.analyze(part)
            _PartitionScorer(part, raw, None)  # Validate before projecting a sentence view.
            analyses[sentence.id] = raw
    return analyses


def _drop_prefix(raw, count, part):
    if raw is None:
        return None
    retained = {word.id for word in part}
    protections = tuple(replace(span, first_word_id=span.first_word_id if span.first_word_id in retained else part[0].id)
                        for span in raw.protected_spans if span.last_word_id in retained and span.last_word_id != part[0].id)
    return SyntaxAnalysis(
        tuple(replace(b, offset=b.offset - count) for b in raw.boundaries if b.offset > count),
        protections,
        tuple(replace(span, first=max(0, span.first - count), last=span.last - count)
              for span in raw.spans if span.last > count),
        raw.lca_depth[count:],
    )


def _sentence_views(alignment, analyses, records):
    decisions = {record["id"]: record for record in records}
    views, omissions, trims = [], [], {}
    for sentence in alignment.sentences:
        part = alignment.words[int(sentence.first_word_id[1:]) - 1:int(sentence.last_word_id[1:])]
        raw = analyses.get(sentence.id)
        decision = decisions.get(sentence.id, {})
        action = decision.get("action")
        if action == "omit_sentence":
            omissions.append(tuple(word.id for word in part))
            continue
        if action == "omit_prefix":
            count = decision["prefix_word_count"]
            omissions.append(tuple(word.id for word in part[:count]))
            part = part[count:]
            raw = _drop_prefix(raw, count, part)
        if action == "trim_start":
            count = decision["prefix_word_count"]
            trims[part[0].id] = part[0].start_ms
            # In the DP view only, display the prefix with the first post-pause word as one atom.
            anchor = part[count]
            part = tuple(replace(w, start_ms=anchor.start_ms, end_ms=anchor.end_ms)
                         for w in part[:count]) + part[count:]
            span = ProtectedSpanDTO(part[0].id, anchor.id, "pause-lead.trim-start.v1")
            raw = raw or SyntaxAnalysis((), ())
            raw = replace(raw, protected_spans=(*raw.protected_spans, span))
        views.append((sentence, part, raw))
    return views, tuple(omissions), trims


def _non_initial_display_start(part: tuple[TimedWordDTO, ...]) -> int:
    start = part[0].start_ms
    for k in range(1, min(pause_lead.MAX_PREFIX, len(part) - pause_lead.MIN_REMAINDER) + 1):
        if k == 2 and part[1].start_ms - part[0].end_ms >= pause_lead.MARK_GAP_MS:
            break
        if (sum(w.end_ms - w.start_ms for w in part[:k]) < pause_lead.MAX_TRIM_SPEECH_MS
                and part[k].start_ms - part[k - 1].end_ms >= pause_lead.LEAD_GAP_MS
                and part[-1].end_ms - part[k].start_ms >= MIN_CHUNK_DURATION_MS):
            start = part[k].start_ms
    return start


def build_source_chunks(
    *, asset_id: str, alignment: SourceAlignmentDTO, source_alignment_sha256: str,
    media: MediaBoundaryDTO, analyzer: ConstituencyAnalyzer,
    confirmed_protections: tuple[ProtectedSpanDTO, ...] = (),
    analyses: Mapping[str, SyntaxAnalysis] | None = None,
    pause_lead_records: tuple[Mapping, ...] = (),
) -> SourceChunkPlanDTO:
    """Group source words, repair eligible boundaries, and measure the final cues."""
    if not alignment.words:
        raise ValueError("source chunking needs at least one source word")
    if alignment.words[-1].end_ms > media.duration_ms:
        raise ValueError("source word extends beyond usable video")
    if analyses is None:
        analyses = analyze_sentences(alignment, analyzer)
    views, omissions, trims = _sentence_views(alignment, analyses, pause_lead_records)
    words = tuple(word for _, part, _ in views for word in part)
    index = {word.id: position for position, word in enumerate(words)}
    source_sentences = {sentence.id: sentence for sentence in alignment.sentences}
    sentence_for_word = {}
    section_for_sentence = {}
    for section in alignment.sections:
        first, last = int(section.first_sentence_id[1:]), int(section.last_sentence_id[1:])
        for number in range(first, last + 1):
            section_for_sentence[f"s{number}"] = section.id
    spans = list(confirmed_protections)
    for protection in confirmed_protections:
        if (protection.first_word_id not in index or protection.last_word_id not in index
                or index[protection.first_word_id] > index[protection.last_word_id]):
            raise ValueError("confirmed protection must identify ordered source words")
    global_boundaries, global_spans = {}, []
    global_depths = [0] * (len(words) - 1)
    sentence_ranges = []
    punctuation_offsets = set()
    groups = []
    failed_sentences = {}
    for sentence, part, raw in views:
        for word in part:
            sentence_for_word[word.id] = sentence.id
        punctuation = _canonical_punctuation(part)
        spans.extend(punctuation.protected_spans)
        sentence_offset = index[part[0].id]
        sentence_ranges.append((sentence_offset, sentence_offset + len(part)))
        punctuation_offsets.update(sentence_offset + boundary.offset for boundary in punctuation.boundaries)
        if sentence_offset:
            global_boundaries.setdefault(sentence_offset, set()).add("clause.independent")
        if raw is not None:
            combined = {boundary.offset: set(boundary.relations) for boundary in raw.boundaries}
            for boundary in punctuation.boundaries:
                combined.setdefault(boundary.offset, set()).update(boundary.relations)
            analysis = SyntaxAnalysis(tuple(SyntaxBoundary(n, tuple(sorted(relations)))
                                            for n, relations in sorted(combined.items())),
                                      raw.protected_spans + punctuation.protected_spans, raw.spans, raw.lca_depth)
            if raw.lca_depth:
                global_depths[sentence_offset:sentence_offset + len(part) - 1] = raw.lca_depth
            spans.extend(raw.protected_spans)
            split = _split_sentence(part, analysis, confirmed_protections, stanza_media=media)
            if split is None:
                failed_sentences[part[0].id] = analysis
            groups.extend(split or (part,))
            for boundary in analysis.boundaries:
                global_boundaries.setdefault(sentence_offset + boundary.offset, set()).update(boundary.relations)
            global_spans.extend(SyntaxSpan(sentence_offset + span.first, sentence_offset + span.last, span.kind)
                                for span in analysis.spans)
            if not any(span.kind == "statement" for span in analysis.spans):
                global_spans.append(SyntaxSpan(sentence_offset, sentence_offset + len(part), "statement"))
        else:
            groups.append(part)
            global_spans.append(SyntaxSpan(sentence_offset, sentence_offset + len(part), "statement"))

    global_analysis = SyntaxAnalysis(tuple(SyntaxBoundary(n, tuple(sorted(relations)))
                                          for n, relations in sorted(global_boundaries.items())),
                                    tuple(dict.fromkeys(spans)), tuple(global_spans), tuple(global_depths))
    rescue_scorer = _PartitionScorer(words, global_analysis, media, sentence_ranges=sentence_ranges)

    def sentences(group):
        return tuple(dict.fromkeys(sentence_for_word[word.id] for word in group))

    _merge_short_chunks(groups, rescue_scorer, sentences, source_sentences, section_for_sentence)
    _resplit_short_chunks(groups, rescue_scorer, sentences, source_sentences)
    _apply_overlong_rescue(groups, rescue_scorer, failed_sentences, confirmed_protections)
    _merge_complete_sentences(groups, rescue_scorer, sentences, source_sentences, section_for_sentence)
    _split_final_punctuation_pauses(groups, rescue_scorer, sentences, punctuation_offsets)
    _rescue_final_short_chunks(groups, rescue_scorer, sentences, source_sentences, section_for_sentence)

    # A later start also changes the preceding chunk's extension and frame gap.
    display_starts = []
    for part in groups:
        first = part[0]
        start = first.start_ms
        if first.id not in trims and first.id != source_sentences[sentence_for_word[first.id]].first_word_id:
            start = _non_initial_display_start(part)
            if start != first.start_ms:
                trims[first.id] = first.start_ms
        display_starts.append(start)

    chunks = []
    for position, part in enumerate(groups):
        text = reconstruct_sentence_text(part)
        start = display_starts[position]
        duration = part[-1].end_ms - start
        next_start = display_starts[position + 1] if position + 1 < len(groups) else None
        budget, gap_issues = reading_budget(media, start, part[-1].end_ms, next_start)
        issues = chunk_issues(text, duration) + gap_issues
        chunks.append(SourceChunkDTO(
            id=f"k{position + 1}", word_ids=tuple(word.id for word in part),
            sentence_ids=sentences(part), english_text=text,
            start_ms=start, base_end_ms=part[-1].end_ms,
            budget=budget, issues=issues, source_start_ms=trims.get(part[0].id),
        ))
    result = SourceChunkPlanDTO(
        asset_id=asset_id, source_alignment_sha256=source_alignment_sha256,
        media=media, policy=chunking_policy(), analyzer=dict(analyzer.identity),
        chunks=tuple(chunks), protected_spans=tuple(dict.fromkeys(spans)),
        analyzed_sentence_ids=tuple(analyses), omitted_word_ranges=omissions,
        pause_lead_records=pause_lead_records,
    )
    result.validate_against_alignment(alignment)
    return result
