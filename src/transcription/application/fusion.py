"""Monotonic local official-transcript fusion, persistence, and caching."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import product
import math
from pathlib import Path
from typing import Mapping, Sequence

from archive_core.application import build_asset_workspace
from archive_core.domain import AssetId, ArtifactType, canonical_filename
from archive_core.interfaces import (
    FusionReviewItemDTO,
    FusionReviewPacketDTO,
    MatchType,
    SpeakerLabelSource,
    StructuredTranscriptDTO,
    TextSource,
    TimedWordDTO,
    TimingSource,
)
from transcription.domain import (
    AlignedAsrArtifact,
    AlignedAsrWord,
    AlignmentTimingSource,
    ExcludedOfficialTokens,
    FusionMode,
    IgnoredContentKind,
    IgnoredOfficialContent,
    LocalAlignmentValidation,
    LocalValidationStatus,
    MatchingPolicy,
    NormalizationPolicy,
    OfficialAlignmentCandidate,
    OfficialAlignmentConfig,
    OfficialTranscriptToken,
    TranscriptFusionArtifact,
    VadArtifact,
    aligned_timing_source,
    build_official_tokens,
    normalize_token,
)
from transcription.domain.arbiter import (
    ArbiterStatus,
    ArbiterToken,
    FusionArbiterConfig,
    count_content_words,
    detect_no_transcript_anomalies,
    detect_no_transcript_divergences,
    expand_inflated_neighbors,
    extract_anchored_conflict_substring,
    has_segment_tail_repetition_echo,
    is_high_risk_fact_flip,
    is_spoken_equivalent,
    is_trivial_filler_or_function_diff,
    resolve_three_tier_word_timing,
)
from transcription.domain.fusion import (
    ExcludedAsrWord,
    MoneyAmount,
    OfficialSentenceSpan,
    asr_sentence_tail_edits,
    equivalent_fusion_text,
    fusion_candidate_readings,
    fusion_candidate_text,
    is_explicit_fusion_quantity,
    money_spans,
    numeric_clock_equivalent,
    official_surface_text,
    same_official_person,
    spoken_equivalence_units,
)
from transcription.domain.fusion_acoustics import AcousticCandidateEvidence
from transcription.domain.phonemes import (
    evaluate_proper_noun_phoneme_guardrail,
    is_oov_in_dictionary,
    is_proper_noun_candidate,
    normalized_span_phoneme_distance,
)
from transcription.domain.sentences import SentenceBoundaryPolicy, is_sentence_terminal

from .alignment import ForcedAlignmentResult
from .audio_asr import (
    AudioVadAsrCacheManifest,
    CacheRecord,
    ExistingTranscriptionArtifactConflict,
    SUCCESSFUL_CACHE_STATUS,
    _cache_key,
)
from .fusion_context import ContextualComparison, contextual_comparison
from .fusion_review import build_span_key
from .observability import (
    EventCode,
    EventSeverity,
    TranscriptionEvent,
    TranscriptionEventSink,
)
from .ports import (
    ChecksumService,
    OfficialTranscriptAligner,
    SecondaryAsrArbiter,
    TranscriptionArtifactStore,
)


FUSION_STAGE_NAME = "official_transcript_fusion"


@dataclass(frozen=True)
class OfficialTranscriptInput:
    path: str
    sha256: str
    transcript: StructuredTranscriptDTO

    def __post_init__(self) -> None:
        if not isinstance(self.path, str) or not self.path.strip():
            raise ValueError("path must be a non-empty string")
        if not isinstance(self.sha256, str) or not self.sha256.strip():
            raise ValueError("sha256 must be a non-empty string")
        if not isinstance(self.transcript, StructuredTranscriptDTO):
            raise ValueError("transcript must be a StructuredTranscriptDTO")


@dataclass(frozen=True)
class TranscriptFusionPolicy:
    overwrite: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.overwrite, bool):
            raise ValueError("overwrite must be a bool")


@dataclass(frozen=True)
class TranscriptFusionResult:
    path: str | None
    manifest_path: str
    words: tuple[TimedWordDTO, ...]
    artifact: TranscriptFusionArtifact | None
    used_official: bool
    cache_hit: bool
    review_packet_path: str | None = None
    review_packet: FusionReviewPacketDTO | None = None


class FusionInputValidationError(RuntimeError):
    pass


class FusionFailure(RuntimeError):
    def __init__(
        self,
        reason: str,
        *,
        asr_word_ids: tuple[str, ...] = (),
        official_token_ids: tuple[str, ...] = (),
    ) -> None:
        self.reason = reason
        self.asr_word_ids = asr_word_ids
        self.official_token_ids = official_token_ids
        super().__init__(f"official transcript fusion failed: {reason}")


@dataclass(frozen=True)
class _Anchor:
    asr_start: int
    official_start: int
    length: int


@dataclass(frozen=True)
class _MappingPlan:
    match_type: MatchType
    asr_indices: tuple[int, ...]
    official_indices: tuple[int, ...]
    anchor: bool = False
    anchor_asr_indices: tuple[int, ...] = ()
    money_text: str | None = None


@dataclass(frozen=True)
class _FusionBuild:
    words: tuple[TimedWordDTO, ...]
    exclusions: tuple[ExcludedOfficialTokens, ...]
    validations: tuple[LocalAlignmentValidation, ...]
    excluded_asr: tuple[ExcludedAsrWord, ...]
    review_items: tuple[FusionReviewItemDTO, ...] = ()
    retired_asides: tuple[IgnoredOfficialContent, ...] = ()
    retired_aside_token_ids: frozenset[str] = frozenset()


@dataclass(frozen=True)
class _DifferenceWindow:
    start_ms: int
    end_ms: int
    left_id: str | None
    right_id: str | None
    can_extend_left: bool
    can_extend_right: bool


@dataclass(frozen=True)
class _ScoredDifference:
    asr: AcousticCandidateEvidence
    official: AcousticCandidateEvidence
    readings: tuple[str, str]


@dataclass(frozen=True)
class _DifferenceContext:
    left: tuple[AlignedAsrWord, ...]
    right: tuple[AlignedAsrWord, ...]
    start_ms: int
    end_ms: int


def identity_fusion_words(
    aligned_asr: AlignedAsrArtifact,
) -> tuple[TimedWordDTO, ...]:
    """Project aligned words unchanged when no official transcript exists."""

    return tuple(
        TimedWordDTO(
            id=f"w{position}",
            text=word.text,
            start_ms=word.start_ms,
            end_ms=word.end_ms,
            asr_word_ids=(word.id,),
            official_token_ids=(),
            match_type=MatchType.ASR_ONLY,
            text_source=TextSource.ASR,
            timing_source=aligned_timing_source(word.timing_source),
        )
        for position, word in enumerate(aligned_asr.words, start=1)
    )


def plan_transcript_fusion(
    aligned_words: Sequence[AlignedAsrWord],
    official_tokens: Sequence[OfficialTranscriptToken],
    *,
    normalization: NormalizationPolicy,
    matching: MatchingPolicy,
) -> tuple[_MappingPlan, ...]:
    """Find monotonic n-gram anchors, then align only bounded local windows."""

    asr = tuple(aligned_words)
    official = tuple(official_tokens)
    asr_amounts = money_spans(tuple(word.text for word in asr))
    official_amounts = money_spans(tuple(token.text for token in official))
    anchors = _find_monotonic_anchors(asr, official, normalization, matching)
    plans: list[_MappingPlan] = []
    asr_cursor = 0
    official_cursor = 0
    for anchor_index, anchor in enumerate(anchors):
        plans.extend(
            _align_local_region(
                asr,
                official,
                asr_cursor,
                anchor.asr_start,
                official_cursor,
                anchor.official_start,
                normalization,
                matching,
                left_anchored=anchor_index > 0,
                right_anchored=True,
            )
        )
        for offset in range(anchor.length):
            asr_index = anchor.asr_start + offset
            official_index = anchor.official_start + offset
            anchor_asr_indices = tuple(
                range(anchor.asr_start, anchor.asr_start + anchor.length)
            )
            match_type = (
                MatchType.EXACT
                if asr[asr_index].text == official[official_index].text
                else MatchType.NORMALIZED_EXACT
            )
            plans.append(
                _MappingPlan(
                    match_type,
                    (asr_index,),
                    (official_index,),
                    anchor=True,
                    anchor_asr_indices=anchor_asr_indices,
                )
            )
        asr_cursor = anchor.asr_start + anchor.length
        official_cursor = anchor.official_start + anchor.length
    plans.extend(
        _align_local_region(
            asr,
            official,
            asr_cursor,
            len(asr),
            official_cursor,
            len(official),
            normalization,
            matching,
            left_anchored=bool(anchors),
            right_anchored=False,
        )
    )
    return _group_equivalent_money(asr, official, plans, asr_amounts, official_amounts)


def _group_equivalent_money(
    asr: tuple[AlignedAsrWord, ...],
    official: tuple[OfficialTranscriptToken, ...],
    plans: list[_MappingPlan],
    asr_amounts: Sequence[tuple[int, int, MoneyAmount]],
    official_amounts: Sequence[tuple[int, int, MoneyAmount]],
) -> tuple[_MappingPlan, ...]:
    """Use the local plan to locate complete amounts before comparing differences."""
    if not asr_amounts or not official_amounts:
        return tuple(plans)
    asr_positions = {index: position for position, plan in enumerate(plans) for index in plan.asr_indices}
    official_positions = {index: position for position, plan in enumerate(plans) for index in plan.official_indices}
    replacements: dict[int, tuple[int, _MappingPlan]] = {}
    taken_through = 0
    for first_official, last_official, official_amount in official_amounts:
        official_indices = tuple(range(first_official, last_official))
        if not _same_official_context(official, official_indices):
            continue
        match = None
        for first_asr, last_asr, asr_amount in asr_amounts:
            if (asr_amount.currency, asr_amount.value) != (official_amount.currency, official_amount.value):
                continue
            asr_surfaces = tuple(word.text for word in asr[first_asr:last_asr])
            official_surfaces = tuple(token.text for token in official[first_official:last_official])
            if official_amount.currency == "£" and not any("£" in text for text in (*asr_surfaces, *official_surfaces)):
                continue
            # Only an adjacent weak ASR article can supply a numeral article.
            candidate_asr_starts = (first_asr,)
            if (first_asr > 0 and official_amount.numeral_article and asr_surfaces[0].lstrip("-−").startswith(official_amount.currency)
                    and asr[first_asr - 1].text.casefold() == "a"
                    and asr[first_asr - 1].alignment_score is not None
                    and asr[first_asr - 1].alignment_score < 0.20
                    and asr[first_asr - 1].end_ms - asr[first_asr - 1].start_ms <= 120
                    and asr[first_asr].start_ms - asr[first_asr - 1].end_ms <= 1_250):
                candidate_asr_starts = (first_asr - 1, first_asr)
            for candidate_first in candidate_asr_starts:
                asr_indices = tuple(range(candidate_first, last_asr))
                if any(asr[index].timing_source is not AlignmentTimingSource.ACOUSTIC_ALIGNMENT for index in asr_indices):
                    continue
                start = min(asr_positions[candidate_first], official_positions[first_official])
                end = max(asr_positions[last_asr - 1], official_positions[last_official - 1]) + 1
                if start < taken_through:
                    continue
                region = plans[start:end]
                if (tuple(index for plan in region for index in plan.asr_indices) != asr_indices
                        or tuple(index for plan in region for index in plan.official_indices) != official_indices):
                    continue
                shared_neighbor = any(
                    plans[position].match_type in {MatchType.EXACT, MatchType.NORMALIZED_EXACT}
                    and _same_official_context(official, (first_official, *plans[position].official_indices))
                    for position in (start - 1, end) if 0 <= position < len(plans)
                )
                if not shared_neighbor and len(region) != 1:
                    continue
                match = start, end, asr_indices
                break
            if match is not None:
                break
        if match is None:
            continue
        start, end, asr_indices = match
        if len(asr_indices) == len(official_indices) == 1:
            plan = (
                replace(plans[start], money_text=official_amount.text) if end == start + 1 else
                _MappingPlan(MatchType.NORMALIZED_EXACT, asr_indices, official_indices, money_text=official_amount.text)
            )
        else:
            match_type = (
                MatchType.ONE_TO_MANY if len(asr_indices) == 1 else
                MatchType.MANY_TO_ONE if len(official_indices) == 1 else MatchType.MANY_TO_MANY
            )
            plan = _MappingPlan(match_type, asr_indices, official_indices, money_text=official_amount.text)
        replacements[start] = end, plan
        taken_through = end

    merged = []
    position = 0
    while position < len(plans):
        position, plan = replacements.get(position, (position + 1, plans[position]))
        merged.append(plan)
    return tuple(merged)


def _find_monotonic_anchors(
    asr: tuple[AlignedAsrWord, ...],
    official: tuple[OfficialTranscriptToken, ...],
    normalization: NormalizationPolicy,
    matching: MatchingPolicy,
) -> tuple[_Anchor, ...]:
    size = matching.anchor_ngram_size
    if len(asr) < size or len(official) < size:
        return ()
    asr_norm = tuple(normalize_token(word.text, normalization) for word in asr)
    official_norm = tuple(token.normalized for token in official)
    asr_grams: dict[tuple[tuple[str, ...], ...], list[int]] = {}
    official_grams: dict[tuple[tuple[str, ...], ...], list[int]] = {}
    for position in range(len(asr_norm) - size + 1):
        asr_grams.setdefault(asr_norm[position : position + size], []).append(position)
    for position in range(len(official_norm) - size + 1):
        official_grams.setdefault(
            official_norm[position : position + size], []
        ).append(position)
    candidates = [
        (asr_positions[0], official_grams[gram][0])
        for gram, asr_positions in asr_grams.items()
        if len(asr_positions) == 1
        and gram in official_grams
        and len(official_grams[gram]) == 1
    ]
    # Select the maximum-cardinality non-overlapping chain.
    candidates.sort()
    if not candidates:
        return ()
    scores = [1] * len(candidates)
    parents = [-1] * len(candidates)
    coordinates = sorted({position + size for _, position in candidates})
    tree = [-1] * (len(coordinates) + 1)

    def better(left: int, right: int) -> int:
        if left < 0:
            return right
        if right < 0:
            return left
        # Stable earliest candidate wins equal-length ties.
        return min((left, right), key=lambda index: (-scores[index], index))

    active = 0
    for index, (asr_start, official_start) in enumerate(candidates):
        while active < index and candidates[active][0] + size <= asr_start:
            position = bisect_right(coordinates, candidates[active][1] + size)
            while position < len(tree):
                tree[position] = better(tree[position], active)
                position += position & -position
            active += 1
        position = bisect_right(coordinates, official_start)
        parent = -1
        while position:
            parent = better(parent, tree[position])
            position -= position & -position
        parents[index] = parent
        if parent >= 0:
            scores[index] = scores[parent] + 1
    index = min(range(len(candidates)), key=lambda item: (-scores[item], item))
    anchors = []
    while index >= 0:
        anchors.append(_Anchor(*candidates[index], size))
        index = parents[index]
    return tuple(reversed(anchors))


def _align_local_region(
    asr: tuple[AlignedAsrWord, ...],
    official: tuple[OfficialTranscriptToken, ...],
    asr_start: int,
    asr_end: int,
    official_start: int,
    official_end: int,
    normalization: NormalizationPolicy,
    matching: MatchingPolicy,
    *,
    left_anchored: bool,
    right_anchored: bool,
) -> tuple[_MappingPlan, ...]:
    asr_count = asr_end - asr_start
    official_count = official_end - official_start
    # Equal edge words are not part of the mismatch search budget. Their
    # existing acoustic times remain untouched; they are not n-gram anchors
    # and cannot authorize official-only recovery on their own.
    if asr_count and official_count and asr_count + official_count > matching.max_local_window_words:
        prefix = []
        while asr_start < asr_end and official_start < official_end and (
            normalize_token(asr[asr_start].text, normalization) == official[official_start].normalized
        ):
            kind = MatchType.EXACT if asr[asr_start].text == official[official_start].text else MatchType.NORMALIZED_EXACT
            prefix.append(_MappingPlan(kind, (asr_start,), (official_start,)))
            asr_start += 1
            official_start += 1
        suffix = []
        while asr_start < asr_end and official_start < official_end and (
            normalize_token(asr[asr_end - 1].text, normalization) == official[official_end - 1].normalized
        ):
            asr_end -= 1
            official_end -= 1
            kind = MatchType.EXACT if asr[asr_end].text == official[official_end].text else MatchType.NORMALIZED_EXACT
            suffix.append(_MappingPlan(kind, (asr_end,), (official_end,)))
        if prefix or suffix:
            middle = _align_local_region(asr, official, asr_start, asr_end, official_start, official_end,
                                         normalization, matching, left_anchored=left_anchored,
                                         right_anchored=right_anchored)
            return tuple(prefix) + middle + tuple(reversed(suffix))
    if (
        asr_count
        and official_count
        and asr_count + official_count > matching.max_local_window_words
    ):
        # Refine this region with locally unique n-grams. Each recursive call
        # consumes at least one anchor without allocating a full-transcript matrix.
        local_anchors = _find_monotonic_anchors(
            asr[asr_start:asr_end], official[official_start:official_end],
            normalization, matching,
        )
        if local_anchors:
            refined = []
            asr_cursor, official_cursor = asr_start, official_start
            for index, anchor in enumerate(local_anchors):
                a = asr_start + anchor.asr_start
                o = official_start + anchor.official_start
                refined.extend(_align_local_region(
                    asr, official, asr_cursor, a, official_cursor, o,
                    normalization, matching,
                    left_anchored=left_anchored or index > 0, right_anchored=True,
                ))
                anchor_indices = tuple(range(a, a + anchor.length))
                for offset in range(anchor.length):
                    match_type = (MatchType.EXACT if asr[a + offset].text == official[o + offset].text
                                  else MatchType.NORMALIZED_EXACT)
                    refined.append(_MappingPlan(
                        match_type, (a + offset,), (o + offset,),
                        anchor=True, anchor_asr_indices=anchor_indices,
                    ))
                asr_cursor, official_cursor = a + anchor.length, o + anchor.length
            refined.extend(_align_local_region(
                asr, official, asr_cursor, asr_end, official_cursor, official_end,
                normalization, matching, left_anchored=True, right_anchored=right_anchored,
            ))
            return tuple(refined)
        raise FusionFailure(
            "local mismatch window exceeds configured bound",
            asr_word_ids=tuple(word.id for word in asr[asr_start:asr_end]),
            official_token_ids=tuple(
                token.id for token in official[official_start:official_end]
            ),
        )
    bilateral = left_anchored and right_anchored

    # Preserve all ASR words in one-sided regions without running DP.
    if not official_count:
        return tuple(_MappingPlan(MatchType.ASR_ONLY, (index,), ())
                     for index in range(asr_start, asr_end))
    if not asr_count:
        non_aside_count = sum(
            1 for idx in range(official_start, official_end)
            if not official[idx].candidate_aside
        )
        if not bilateral and non_aside_count > matching.max_official_only_words:
            raise FusionFailure(
                "large unmatched region lacks reliable monotonic bilateral anchors",
                official_token_ids=tuple(token.id for token in official[official_start:official_end]),
            )
        return tuple(_MappingPlan(MatchType.OFFICIAL_ONLY, (), (index,))
                     for index in range(official_start, official_end))

    @lru_cache(maxsize=None)
    def solve(
        relative_asr: int, relative_official: int
    ) -> tuple[int, tuple[_MappingPlan, ...]]:
        if relative_asr == asr_count and relative_official == official_count:
            return 0, ()
        choices: list[tuple[int, int, tuple[_MappingPlan, ...]]] = []

        def add_choice(
            cost: int,
            priority: int,
            plan: _MappingPlan,
            next_asr: int,
            next_official: int,
        ) -> None:
            remaining_cost, remaining = solve(next_asr, next_official)
            choices.append((cost + remaining_cost, priority, (plan,) + remaining))

        if relative_asr < asr_count and relative_official < official_count:
            asr_index = asr_start + relative_asr
            official_index = official_start + relative_official
            asr_units = normalize_token(asr[asr_index].text, normalization)
            official_units = official[official_index].normalized
            if asr_units == official_units:
                match_type = (
                    MatchType.EXACT
                    if asr[asr_index].text == official[official_index].text
                    else MatchType.NORMALIZED_EXACT
                )
                add_choice(
                    0 if match_type is MatchType.EXACT else 1,
                    0,
                    _MappingPlan(match_type, (asr_index,), (official_index,)),
                    relative_asr + 1,
                    relative_official + 1,
                )
            elif bilateral and _substitution_is_explicitly_allowed(
                asr[asr_index],
                official[official_index],
                normalization,
                matching,
            ):
                add_choice(
                    20,
                    3,
                    _MappingPlan(
                        MatchType.SUBSTITUTION,
                        (asr_index,),
                        (official_index,),
                    ),
                    relative_asr + 1,
                    relative_official + 1,
                )

            for official_length in range(
                2,
                min(matching.max_group_size, official_count - relative_official) + 1,
            ):
                official_indices = tuple(
                    range(official_index, official_index + official_length)
                )
                if not _same_official_context(official, official_indices):
                    continue
                flattened = tuple(
                    unit
                    for index in official_indices
                    for unit in official[index].normalized
                )
                if (
                    asr_units == flattened
                    or numeric_clock_equivalent(asr[asr_index].text, official, official_indices)
                    or equivalent_fusion_text(
                        (asr[asr_index].text,),
                        tuple(official[index].text for index in official_indices),
                    )
                ):
                    add_choice(
                        2,
                        1,
                        _MappingPlan(
                            MatchType.ONE_TO_MANY,
                            (asr_index,),
                            official_indices,
                        ),
                        relative_asr + 1,
                        relative_official + official_length,
                    )

            quantity_limit = 8 if is_explicit_fusion_quantity(official[official_index].text) else 0
            for asr_length in range(2, min(max(quantity_limit, matching.max_group_size),
                                           asr_count - relative_asr) + 1):
                asr_indices = tuple(range(asr_index, asr_index + asr_length))
                if any(
                    asr[index].timing_source
                    is not AlignmentTimingSource.ACOUSTIC_ALIGNMENT
                    for index in asr_indices
                ):
                    continue
                flattened = tuple(
                    unit
                    for index in asr_indices
                    for unit in normalize_token(asr[index].text, normalization)
                )
                if flattened == official_units or equivalent_fusion_text(
                    tuple(asr[index].text for index in asr_indices),
                    (official[official_index].text,),
                ):
                    add_choice(
                        2,
                        2,
                        _MappingPlan(
                            MatchType.MANY_TO_ONE,
                            asr_indices,
                            (official_index,),
                        ),
                        relative_asr + asr_length,
                        relative_official + 1,
                    )

        if relative_asr < asr_count:
            asr_index = asr_start + relative_asr
            add_choice(
                30,
                4,
                _MappingPlan(MatchType.ASR_ONLY, (asr_index,), ()),
                relative_asr + 1,
                relative_official,
            )
        if relative_official < official_count:
            official_index = official_start + relative_official
            # Stage-2 aside policy: zero DP drop penalty on candidate_aside tokens so unspoken
            # parentheticals never distort adjacent spoken word alignments.
            aside_cost = 0 if official[official_index].candidate_aside else 30
            add_choice(
                aside_cost,
                5,
                _MappingPlan(MatchType.OFFICIAL_ONLY, (), (official_index,)),
                relative_asr,
                relative_official + 1,
            )
        best = min(
            choices, key=lambda choice: (choice[0], choice[1], len(choice[2]))
        )
        return best[0], best[2]

    _, plans = solve(0, 0)
    unmatched = sum(
        len(plan.asr_indices) + sum(1 for i in plan.official_indices if not official[i].candidate_aside)
        for plan in plans
        if plan.match_type in {MatchType.ASR_ONLY, MatchType.OFFICIAL_ONLY}
    )
    has_official_gap = any(
        plan.match_type is MatchType.OFFICIAL_ONLY
        and any(not official[i].candidate_aside for i in plan.official_indices)
        for plan in plans
    )
    has_asr_gap = any(plan.match_type is MatchType.ASR_ONLY for plan in plans)
    if not bilateral and has_official_gap and (
        sum(
            sum(1 for i in plan.official_indices if not official[i].candidate_aside)
            for plan in plans
            if plan.match_type is MatchType.OFFICIAL_ONLY
        ) > matching.max_official_only_words
        or (
            has_asr_gap
            and unmatched > matching.max_unanchored_conflict_words
        )
    ):
        raise FusionFailure(
            "large unmatched region lacks reliable monotonic bilateral anchors",
            asr_word_ids=tuple(word.id for word in asr[asr_start:asr_end]),
            official_token_ids=tuple(
                token.id for token in official[official_start:official_end]
            ),
        )
    return plans


def _substitution_is_explicitly_allowed(
    asr_word: AlignedAsrWord,
    official_token: OfficialTranscriptToken,
    normalization: NormalizationPolicy,
    matching: MatchingPolicy,
) -> bool:
    candidate = (
        " ".join(normalize_token(asr_word.text, normalization)),
        " ".join(official_token.normalized),
    )
    if candidate in matching.allowed_substitutions:
        return True
    official_spelling = official_token.text.casefold().replace("’", "'").strip(".,!?;:—")
    return (
        "'" in official_spelling
        and (candidate[0], official_spelling) in matching.allowed_substitutions
    )


def _same_official_context(
    official: tuple[OfficialTranscriptToken, ...], indices: tuple[int, ...]
) -> bool:
    contexts = {
        (
            official[index].chapter_index,
            official[index].chapter_number,
            official[index].paragraph_index,
            official[index].speaker_label,
        )
        for index in indices
    }
    return len(contexts) == 1


def _official_sentence_spans(
    asr: tuple[AlignedAsrWord, ...],
    official: tuple[OfficialTranscriptToken, ...],
    plans: tuple[_MappingPlan, ...],
    excluded_asr: tuple[ExcludedAsrWord, ...],
    matching: MatchingPolicy,
) -> tuple[OfficialSentenceSpan, ...]:
    """Preserve the source associations used by sentence-boundary evidence."""

    policy = SentenceBoundaryPolicy()
    official_surfaces = tuple(token.text for token in official)
    asr_surfaces = tuple(word.text for word in asr)
    provenance = {
        index: plan
        for plan in plans if plan.asr_indices
        for index in plan.official_indices
    }
    mapped_asr = {index for plan in provenance.values() for index in plan.asr_indices}
    excluded_ids = {word.asr_word_id for word in excluded_asr}
    rows: list[OfficialSentenceSpan] = []
    asr_cursor = 0
    official_cursor = 0

    for current in range(len(official)):
        if (
            current + 1 < len(official)
            and _same_official_context(official, (current, current + 1))
            and not is_sentence_terminal(official_surfaces, current, policy)
        ):
            continue
        first, end = official_cursor, current + 1
        official_cursor = end
        evidence = {
            index: provenance[index]
            for index in range(first, end)
            if index in provenance and any(
                asr[source].timing_source is AlignmentTimingSource.ACOUSTIC_ALIGNMENT
                for source in provenance[index].asr_indices
            )
        }
        if not evidence:
            continue
        fully_matched = len(evidence) == end - first
        anchored = any(plan.anchor for plan in evidence.values())
        if not fully_matched and (len(evidence) < 2 or not anchored):
            continue
        first_asr = min(plan.asr_indices[0] for plan in evidence.values())
        last_asr = max(plan.asr_indices[-1] for plan in evidence.values()) + 1
        # Include unmapped ASR wording from the same partial sentence, stopping
        # at other lexical matches and at observed ASR sentence ends.
        if min(evidence) > first:
            floor = max(asr_cursor, first_asr - matching.max_local_window_words)
            while (
                first_asr > floor
                and first_asr - 1 not in mapped_asr
                and not is_sentence_terminal(asr_surfaces, first_asr - 1, policy)
            ):
                first_asr -= 1
        if max(evidence) < end - 1:
            ceiling = min(len(asr), last_asr + matching.max_local_window_words)
            while (
                last_asr < ceiling
                and last_asr not in mapped_asr
                and not is_sentence_terminal(asr_surfaces, last_asr - 1, policy)
            ):
                last_asr += 1
        if first_asr < asr_cursor:
            continue
        asr_ids = tuple(word.id for word in asr[first_asr:last_asr] if word.id not in excluded_ids)
        if asr_ids:
            rows.append(OfficialSentenceSpan(asr_ids, tuple(token.id for token in official[first:end])))
        asr_cursor = last_asr
    return tuple(rows)


class TranscriptFusionService:
    def __init__(
        self,
        *,
        checksum: ChecksumService,
        artifacts: TranscriptionArtifactStore,
        events: TranscriptionEventSink,
        official_aligner: OfficialTranscriptAligner | None = None,
        arbiter: SecondaryAsrArbiter | None = None,
        arbiter_config: FusionArbiterConfig | None = None,
        output_root: str = "output",
    ) -> None:
        self.checksum = checksum
        self.artifacts = artifacts
        self.events = events
        self.official_aligner = official_aligner
        self.arbiter = arbiter
        self.arbiter_config = arbiter_config or FusionArbiterConfig(enabled=arbiter is not None)
        self.output_root = output_root

    @property
    def _arbiter_active(self) -> bool:
        return self.arbiter is not None and self.arbiter_config.enabled

    @staticmethod
    def _is_hex_sha256(value: str | None) -> bool:
        return isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)

    def _load_vad_regions(self, workspace: Path) -> tuple:
        vad_path = str(workspace / canonical_filename(ArtifactType.VAD))
        if not self.artifacts.exists(vad_path):
            return ()
        try:
            return VadArtifact.from_dict(self.artifacts.read_json(vad_path)).regions
        except Exception:
            return ()

    def _persist_review_packet(
        self,
        *,
        workspace: Path,
        manifest: AudioVadAsrCacheManifest,
        manifest_path: str,
        asset_id: AssetId,
        audio_sha256: str,
        aligned_asr_sha256: str,
        transcript_fusion_sha256: str | None,
        mode: str,
        audio_duration_ms: int,
        items: Sequence[FusionReviewItemDTO],
        cache_key: str,
        overwrite: bool,
    ) -> tuple[str | None, FusionReviewPacketDTO | None]:
        if not (
            self._is_hex_sha256(audio_sha256)
            and self._is_hex_sha256(aligned_asr_sha256)
            and (transcript_fusion_sha256 is None or self._is_hex_sha256(transcript_fusion_sha256))
        ):
            return None, None
        packet = FusionReviewPacketDTO(
            asset_id=asset_id.value,
            audio_sha256=audio_sha256,
            aligned_asr_sha256=aligned_asr_sha256,
            transcript_fusion_sha256=transcript_fusion_sha256,
            mode=mode,
            arbiter_enabled=self._arbiter_active,
            audio_duration_ms=audio_duration_ms,
            items=tuple(items),
            summary={
                "total_items": len(items),
                "s0_items": sum(1 for i in items if i.severity == "s0"),
                "s1_items": sum(1 for i in items if i.severity == "s1"),
                "trigger_counts": {
                    code: sum(1 for i in items if code in i.trigger_codes)
                    for code in ("F1", "F2", "F3", "F4", "F5")
                },
            },
        )
        packet_path = str(workspace / canonical_filename(ArtifactType.FUSION_REVIEW_PACKET))
        self.artifacts.write_json(packet_path, packet.to_dict(), overwrite=True)
        manifest.records["fusion_review_packet"] = CacheRecord(
            path=packet_path,
            size_bytes=self.artifacts.size(packet_path),
            sha256=self.checksum.sha256(packet_path),
            cache_key=cache_key,
            provenance={
                "mode": mode,
                "arbiter_enabled": self._arbiter_active,
                "item_count": len(items),
            },
        )
        self.artifacts.write_json(manifest_path, manifest.to_dict(), overwrite=True)
        return packet_path, packet

    def execute(
        self,
        aligned: ForcedAlignmentResult,
        *,
        official: OfficialTranscriptInput | None,
        normalization: NormalizationPolicy | None = None,
        matching: MatchingPolicy | None = None,
        official_alignment_config: OfficialAlignmentConfig | None = None,
        policy: TranscriptFusionPolicy | None = None,
    ) -> TranscriptFusionResult:
        selected_normalization = normalization or NormalizationPolicy()
        selected_matching = matching or MatchingPolicy()
        selected_policy = policy or TranscriptFusionPolicy()
        asset_id, manifest, aligned_record, audio_path = self._validate_alignment(
            aligned
        )
        audio_record = manifest.records["audio"]
        workspace = build_asset_workspace(asset_id, self.output_root)
        chapters_path = str(
            workspace / canonical_filename(ArtifactType.CHAPTERS)
        )
        if official is None:
            if self.artifacts.exists(chapters_path):
                raise FusionInputValidationError(
                    "canonical chapters.json exists but no official input was supplied"
                )
            words = identity_fusion_words(aligned.artifact)
            vad_regions = self._load_vad_regions(workspace)
            review_items = self._build_no_official_review_items(
                asset_id=asset_id,
                audio_path=audio_path,
                audio_sha256=audio_record.sha256,
                aligned=aligned.artifact,
                vad_regions=vad_regions,
            )
            packet_cache_key = _cache_key(
                "fusion_review_packet.no_official.v1",
                {
                    "aligned_asr_sha256": aligned_record.sha256,
                    "arbiter_enabled": self._arbiter_active,
                    "arbiter": self.arbiter.identity.to_dict() if self._arbiter_active else None,
                },
            )
            packet_path, packet = self._persist_review_packet(
                workspace=workspace,
                manifest=manifest,
                manifest_path=aligned.manifest_path,
                asset_id=asset_id,
                audio_sha256=audio_record.sha256,
                aligned_asr_sha256=aligned_record.sha256,
                transcript_fusion_sha256=None,
                mode="no_official",
                audio_duration_ms=aligned.artifact.audio_duration_ms,
                items=review_items,
                cache_key=packet_cache_key,
                overwrite=selected_policy.overwrite,
            )
            self._emit(
                asset_id,
                EventCode.FUSION_NO_OFFICIAL,
                EventSeverity.INFO,
                action="use_aligned_asr_identity",
                reason="no canonical official transcript exists",
                details={
                    "word_count": len(words),
                    "arbiter_enabled": self._arbiter_active,
                    "review_item_count": len(review_items),
                },
            )
            return TranscriptFusionResult(
                path=None,
                manifest_path=aligned.manifest_path,
                words=words,
                artifact=None,
                used_official=False,
                cache_hit=False,
                review_packet_path=packet_path,
                review_packet=packet,
            )

        if (self.official_aligner is None) != (official_alignment_config is None):
            raise ValueError(
                "official aligner and official alignment config must appear together"
            )

        chapters_sha256 = self._validate_official(
            official, chapters_path
        )
        transcript = official.transcript
        speaker_policy = {}
        if asset_id.source == "cnbc":
            transcript = transcript.with_chapter_speaker_labels()
            speaker_policy = {"speaker_label_policy": "cnbc-chapter-speaker-labels.v1"}
        fusion_path = str(
            workspace / canonical_filename(ArtifactType.TRANSCRIPT_FUSION)
        )
        arbiter_cache_fields = (
            {
                "arbiter": self.arbiter.identity.to_dict(),
                "arbiter_config": self.arbiter_config.to_dict(),
            }
            if self._arbiter_active
            else {"arbiter": None, "arbiter_enabled": False}
        )
        cache_key = _cache_key(
            "transcript_fusion.v4",
            {
                "aligned_asr_sha256": aligned_record.sha256,
                "chapters_sha256": chapters_sha256,
                "normalization": selected_normalization.to_dict(),
                "matching": selected_matching.to_dict(),
                **speaker_policy,
                **arbiter_cache_fields,
                "sentence_tail_punctuation": "asr-sentence-tail.v3",
                "official_aligner": (
                    self.official_aligner.identity.to_dict()
                    if self.official_aligner is not None
                    else None
                ),
                "official_alignment_config": (
                    official_alignment_config.to_dict()
                    if official_alignment_config is not None
                    else None
                ),
            },
        )
        cached = self._validated_cache(
            manifest,
            fusion_path,
            cache_key,
            aligned_record.sha256,
            chapters_sha256,
            aligned.artifact.words,
        )
        if cached is not None:
            self._emit_cached_summary(asset_id, aligned.artifact, cached)
            self._emit(
                asset_id,
                EventCode.FUSION_CACHE_HIT,
                EventSeverity.INFO,
                action="reuse_artifact",
                reason="fusion manifest, cache key, size, and checksum verified",
                details={"cache_key": cache_key},
            )
            cached_packet_path = str(workspace / canonical_filename(ArtifactType.FUSION_REVIEW_PACKET))
            cached_packet: FusionReviewPacketDTO | None = None
            if self.artifacts.exists(cached_packet_path):
                try:
                    cached_packet = FusionReviewPacketDTO.from_dict(self.artifacts.read_json(cached_packet_path))
                except Exception:
                    cached_packet = None
            return TranscriptFusionResult(
                path=fusion_path,
                manifest_path=aligned.manifest_path,
                words=cached.words,
                artifact=cached,
                used_official=True,
                cache_hit=True,
                review_packet_path=cached_packet_path if cached_packet is not None else None,
                review_packet=cached_packet,
            )
        if self.artifacts.exists(fusion_path) and not selected_policy.overwrite:
            raise ExistingTranscriptionArtifactConflict(
                "transcript_fusion", "explicit overwrite required"
            )

        official_tokens, ignored_content = build_official_tokens(
            transcript, selected_normalization
        )
        try:
            plans = plan_transcript_fusion(
                aligned.artifact.words,
                official_tokens,
                normalization=selected_normalization,
                matching=selected_matching,
            )
            build = self._build_fusion(
                asset_id,
                audio_path,
                aligned.artifact.words,
                official_tokens,
                plans,
                selected_normalization,
                selected_matching,
                official_alignment_config,
                aligned.artifact.audio_duration_ms,
                warn_asr_only=bool(official_tokens),
                audio_sha256=audio_record.sha256,
            )
        except FusionFailure as error:
            self._emit(
                asset_id,
                EventCode.FUSION_REGION_UNMATCHED,
                EventSeverity.ERROR,
                action="reject_fusion",
                reason=error.reason,
                related_ids={
                    "asr_word_ids": ",".join(error.asr_word_ids) or "none",
                    "official_word_ids": ",".join(error.official_token_ids)
                    or "none",
                },
            )
            raise

        # Stage-2 aside retirement: remove unspoken candidate_aside tokens from official_tokens
        # into ignored_content and cleanly reindex remaining ot1..otN so R10 never false-alarms.
        final_official_tokens = official_tokens
        final_ignored_content = ignored_content + build.retired_asides
        final_words = list(build.words)
        final_exclusions = build.exclusions
        final_validations = build.validations
        final_review_items = build.review_items
        final_sentence_spans = _official_sentence_spans(
            aligned.artifact.words, official_tokens, plans, build.excluded_asr, selected_matching,
        )
        if build.retired_aside_token_ids:
            (
                final_official_tokens,
                final_words_tuple,
                final_exclusions,
                final_validations,
                final_sentence_spans,
                final_review_items,
            ) = self._compact_retired_asides(
                official_tokens=official_tokens,
                retired_ids=build.retired_aside_token_ids,
                words=tuple(final_words),
                exclusions=final_exclusions,
                validations=final_validations,
                sentence_spans=final_sentence_spans,
                review_items=final_review_items,
            )
            final_words = list(final_words_tuple)

        words = final_words
        for edit in asr_sentence_tail_edits(
            tuple(words), aligned.artifact.words, final_official_tokens, final_exclusions
        ):
            left_index, right_index = edit.left_index, edit.right_index
            left, right = words[left_index], words[right_index]
            tail = words[right_index - 1]
            words[left_index] = replace(left, text=edit.left_text)
            details = None
            if tail.text != edit.tail_text:
                words[right_index - 1] = replace(tail, text=edit.tail_text)
                details = {"tail_source_text": tail.text, "tail_result_text": edit.tail_text}
            related_ids = {
                "tail_word_ids": ",".join(word.id for word in words[left_index + 1:right_index]),
                "right_timed_word_id": right.id,
                "right_asr_word_id": right.asr_word_ids[0],
                "right_official_word_id": right.official_token_ids[0],
            }
            if edit.excluded_official_word_ids:
                related_ids["excluded_official_word_ids"] = ",".join(edit.excluded_official_word_ids)
            self._emit_mapping(
                asset_id,
                EventCode.FUSION_SENTENCE_TAIL_PUNCTUATION,
                EventSeverity.INFO,
                words[left_index],
                source_text=left.text,
                result_text=words[left_index].text,
                action=(
                    "remove_early_official_period" if left.text.endswith(".")
                    else "remove_early_official_question_mark"
                ),
                reason=(
                    "recorded exclusion links the question tail to the next shared answer word"
                    if edit.excluded_official_word_ids
                    else "retained ASR sentence tail and both sources share the next sentence start"
                ),
                additional_related_ids=related_ids,
                details=details,
            )

        artifact = TranscriptFusionArtifact(
            audio_duration_ms=aligned.artifact.audio_duration_ms,
            aligned_asr_sha256=aligned_record.sha256,
            chapters_sha256=chapters_sha256,
            mode=FusionMode.OFFICIAL,
            normalization=selected_normalization,
            matching=selected_matching,
            official_aligner=(
                self.official_aligner.identity
                if self.official_aligner is not None
                else None
            ),
            official_alignment_config=official_alignment_config,
            official_tokens=final_official_tokens,
            ignored_content=final_ignored_content,
            words=tuple(words),
            excluded_official=final_exclusions,
            local_validations=final_validations,
            cache_key=cache_key,
            official_sentence_spans=final_sentence_spans,
            excluded_asr=build.excluded_asr,
        )
        artifact.validate_asr_coverage(aligned.artifact.words)
        self.artifacts.write_json(
            fusion_path,
            artifact.to_dict(),
            overwrite=selected_policy.overwrite,
        )
        fusion_sha256 = self.checksum.sha256(fusion_path)
        record = CacheRecord(
            path=fusion_path,
            size_bytes=self.artifacts.size(fusion_path),
            sha256=fusion_sha256,
            cache_key=cache_key,
            provenance={
                "aligned_asr_sha256": aligned_record.sha256,
                "chapters_sha256": chapters_sha256,
                **speaker_policy,
                **arbiter_cache_fields,
                "normalization": selected_normalization.to_dict(),
                "matching": selected_matching.to_dict(),
                "official_aligner": (
                    self.official_aligner.identity.to_dict()
                    if self.official_aligner is not None
                    else None
                ),
                "official_alignment_config": (
                    official_alignment_config.to_dict()
                    if official_alignment_config is not None
                    else None
                ),
            },
        )
        manifest.records["transcript_fusion"] = record
        self.artifacts.write_json(
            aligned.manifest_path, manifest.to_dict(), overwrite=True
        )
        packet_path, packet = self._persist_review_packet(
            workspace=workspace,
            manifest=manifest,
            manifest_path=aligned.manifest_path,
            asset_id=asset_id,
            audio_sha256=audio_record.sha256,
            aligned_asr_sha256=aligned_record.sha256,
            transcript_fusion_sha256=fusion_sha256,
            mode="official",
            audio_duration_ms=aligned.artifact.audio_duration_ms,
            items=final_review_items,
            cache_key=cache_key,
            overwrite=selected_policy.overwrite,
        )
        self._emit(
            asset_id,
            EventCode.FUSION_COMPLETED,
            EventSeverity.INFO,
            action="persist_transcript_fusion",
            reason="official transcript mappings and exclusions were validated",
            details={
                "word_count": len(artifact.words),
                "official_word_count": len(final_official_tokens),
                "excluded_official_count": sum(
                    len(item.official_token_ids)
                    for item in artifact.excluded_official
                ),
                "arbiter_enabled": self._arbiter_active,
                "review_item_count": len(final_review_items),
                "cache_key": cache_key,
            },
        )
        return TranscriptFusionResult(
            path=fusion_path,
            manifest_path=aligned.manifest_path,
            words=artifact.words,
            artifact=artifact,
            used_official=True,
            cache_hit=False,
            review_packet_path=packet_path,
            review_packet=packet,
        )

    @staticmethod
    def _compact_retired_asides(
        *,
        official_tokens: tuple[OfficialTranscriptToken, ...],
        retired_ids: frozenset[str],
        words: tuple[TimedWordDTO, ...],
        exclusions: tuple[ExcludedOfficialTokens, ...],
        validations: tuple[LocalAlignmentValidation, ...],
        sentence_spans: tuple[OfficialSentenceSpan, ...],
        review_items: tuple[FusionReviewItemDTO, ...],
    ):
        kept_tokens: list[OfficialTranscriptToken] = []
        id_map: dict[str, str] = {}
        for token in official_tokens:
            if token.id in retired_ids:
                continue
            new_id = f"ot{len(kept_tokens) + 1}"
            id_map[token.id] = new_id
            kept_tokens.append(replace(token, id=new_id))

        new_words = tuple(
            replace(word, official_token_ids=tuple(id_map[t] for t in word.official_token_ids if t in id_map))
            for word in words
        )
        new_exclusions = tuple(
            replace(excl, official_token_ids=remapped)
            for excl in exclusions
            if (remapped := tuple(id_map[t] for t in excl.official_token_ids if t in id_map))
        )
        new_validations = []
        for val in validations:
            remapped_ids = tuple(id_map[t] for t in val.official_token_ids if t in id_map)
            if not remapped_ids:
                continue
            remapped_cands = tuple(
                replace(c, official_token_id=id_map[c.official_token_id])
                for c in val.candidates
                if c.official_token_id in id_map
            )
            new_validations.append(replace(val, official_token_ids=remapped_ids, candidates=remapped_cands))
        new_spans = tuple(
            OfficialSentenceSpan(span.asr_word_ids, remapped)
            for span in sentence_spans
            if (remapped := tuple(id_map[t] for t in span.official_token_ids if t in id_map))
        )
        new_review_items = tuple(
            replace(item, official_token_ids=tuple(id_map[t] for t in item.official_token_ids if t in id_map))
            for item in review_items
        )
        return (
            tuple(kept_tokens),
            new_words,
            new_exclusions,
            tuple(new_validations),
            new_spans,
            new_review_items,
        )

    def _build_no_official_review_items(
        self,
        *,
        asset_id: AssetId,
        audio_path: str,
        audio_sha256: str,
        aligned: AlignedAsrArtifact,
        vad_regions: tuple,
    ) -> tuple[FusionReviewItemDTO, ...]:
        words = aligned.words
        if not words:
            return ()
        parakeet_tokens: tuple[ArbiterToken, ...] = ()
        if self._arbiter_active and self.arbiter is not None:
            parakeet_tokens = self.arbiter.transcribe_full(
                audio_path,
                audio_sha256=audio_sha256,
                duration_ms=aligned.audio_duration_ms,
                vad_regions=vad_regions,
            )
        divergences = detect_no_transcript_divergences(
            words,
            parakeet_tokens,
            vad_regions=vad_regions,
        )
        items: list[FusionReviewItemDTO] = []
        for idx, div in enumerate(divergences, start=1):
            ctx_before = " ".join(w.text for w in words[max(0, div.start_idx - 10) : div.start_idx])
            ctx_after = " ".join(w.text for w in words[div.end_idx : min(len(words), div.end_idx + 10)])
            span_key = build_span_key(div.asr_word_ids, (), div.start_ms, div.end_ms)
            items.append(
                FusionReviewItemDTO(
                    item_id=f"fr{idx:03d}",
                    span_key=span_key,
                    trigger_codes=div.trigger_codes,
                    severity=div.severity,
                    start_ms=div.start_ms,
                    end_ms=div.end_ms,
                    asr_word_ids=div.asr_word_ids,
                    official_token_ids=(),
                    whisper_text=div.whisper_text,
                    parakeet_text=div.parakeet_text if self._arbiter_active else None,
                    official_text="",
                    recommended_action="keep_default",
                    recommended_text=div.whisper_text,
                    arbiter_status="ok" if self._arbiter_active else "disabled",
                    context_before=ctx_before,
                    context_after=ctx_after,
                    reason=div.reason,
                )
            )
            self._emit(
                asset_id,
                EventCode.FUSION_ANOMALY_DETECTED if "F5" in div.trigger_codes or "F4" in div.trigger_codes else EventCode.FUSION_REVIEW_QUEUED,
                EventSeverity.INFO,
                action="queue_no_official_review",
                reason=div.reason,
                related_ids={"asr_word_ids": ",".join(div.asr_word_ids)},
                source_text=div.whisper_text or None,
                result_text=div.parakeet_text or None,
                start_ms=div.start_ms,
                end_ms=div.end_ms,
            )
        return tuple(items)

    def _build_fusion(
        self,
        asset_id: AssetId,
        audio_path: str,
        asr: tuple[AlignedAsrWord, ...],
        official: tuple[OfficialTranscriptToken, ...],
        plans: tuple[_MappingPlan, ...],
        normalization: NormalizationPolicy,
        matching: MatchingPolicy,
        official_alignment_config: OfficialAlignmentConfig | None,
        audio_duration_ms: int,
        *,
        warn_asr_only: bool,
        audio_sha256: str = "",
    ) -> _FusionBuild:
        words: list[TimedWordDTO] = []
        exclusions: list[ExcludedOfficialTokens] = []
        validations: list[LocalAlignmentValidation] = []
        excluded_asr: list[ExcludedAsrWord] = []
        review_items: list[FusionReviewItemDTO] = []
        retired_asides: list[IgnoredOfficialContent] = []
        retired_aside_ids: set[str] = set()
        adjusted: dict[str, AlignedAsrWord] = {}
        speaker_labels = frozenset(
            token.speaker_label for token in official
            if token.speaker_label and token.speaker_label_source is not SpeakerLabelSource.INHERITED
        )
        gap_types = {MatchType.ASR_ONLY, MatchType.OFFICIAL_ONLY}
        plan_index = 0
        while plan_index < len(plans):
            plan = plans[plan_index]
            if plan.match_type not in gap_types:
                word = self._timed_word_from_plan(words, plan, asr, official)
                if word.asr_word_ids:
                    first_adj = adjusted.get(word.asr_word_ids[0])
                    last_adj = adjusted.get(word.asr_word_ids[-1])
                    if first_adj is not None or last_adj is not None:
                        new_start = first_adj.start_ms if first_adj is not None else word.start_ms
                        new_end = last_adj.end_ms if last_adj is not None else word.end_ms
                        if words and new_start < words[-1].end_ms:
                            new_start = words[-1].end_ms
                        if new_end <= new_start:
                            new_end = min(audio_duration_ms, new_start + 1)
                        word = replace(word, start_ms=new_start, end_ms=new_end)
                words.append(word)
                self._emit_plan_event(asset_id, word, plan, asr, official, warn_asr_only=warn_asr_only)
                plan_index += 1
                continue

            run_end = plan_index + 1
            while run_end < len(plans) and plans[run_end].match_type in gap_types:
                run_end += 1
            run = plans[plan_index:run_end]
            asr_indices = tuple(index for part in run for index in part.asr_indices)
            official_indices = tuple(index for part in run for index in part.official_indices)
            all_tokens = tuple(official[index] for index in official_indices)
            original = tuple(asr[index] for index in asr_indices)

            # Separate Stage-1 candidate_aside tokens from spoken official tokens in this gap run.
            aside_tokens = tuple(t for t in all_tokens if t.candidate_aside)
            tokens = tuple(t for t in all_tokens if not t.candidate_aside)
            non_aside_official_indices = tuple(
                index for index in official_indices if not official[index].candidate_aside
            )

            # Branch A (ADR-0044 B4): arbiter=ON completely bypasses Wav2Vec2 CTC multi-window text scoring.
            if self._arbiter_active and self.arbiter is not None:
                self._resolve_run_with_arbiter(
                    asset_id=asset_id,
                    audio_path=audio_path,
                    audio_sha256=audio_sha256,
                    asr=asr,
                    official=official,
                    plans=plans,
                    plan_index=plan_index,
                    run_end=run_end,
                    run=run,
                    asr_indices=asr_indices,
                    official_indices=non_aside_official_indices,
                    original=original,
                    tokens=tokens,
                    aside_tokens=aside_tokens,
                    speaker_labels=speaker_labels,
                    normalization=normalization,
                    official_alignment_config=official_alignment_config,
                    audio_duration_ms=audio_duration_ms,
                    warn_asr_only=warn_asr_only,
                    words=words,
                    exclusions=exclusions,
                    validations=validations,
                    excluded_asr=excluded_asr,
                    adjusted=adjusted,
                    review_items=review_items,
                    retired_asides=retired_asides,
                    retired_aside_ids=retired_aside_ids,
                )
                plan_index = run_end
                continue

            # Branch B (Degraded arbiter=OFF): retire candidate_aside tokens not spoken, then run patched CTC path.
            if aside_tokens:
                self._retire_aside_tokens(asset_id, aside_tokens, retired_asides, retired_aside_ids)
                if not tokens and not original:
                    plan_index = run_end
                    continue

            config = official_alignment_config
            window = None
            has_tail_asr_only = (
                bool(original)
                and not tokens
                and len(original) <= 3
                and (
                    asr_indices[-1] + 1 == len(asr)
                    or asr[asr_indices[-1] + 1].segment_id != original[-1].segment_id
                )
            )
            if self.official_aligner is not None and config is not None and (
                tokens
                or has_tail_asr_only
                or all(word.alignment_score is None or word.alignment_score < config.min_anchor_alignment_score
                       for word in original)
            ):
                window = self._difference_window(
                    asr, official, plans, plan_index, run_end, asr_indices, non_aside_official_indices,
                    audio_duration_ms, normalization, matching, config,
                )
                if window is not None and (window.left_id in adjusted or window.right_id in adjusted):
                    left = adjusted.get(window.left_id)
                    right = adjusted.get(window.right_id)
                    window = replace(window, start_ms=left.end_ms if left else window.start_ms,
                                     end_ms=right.start_ms if right else window.end_ms)
            reason = "no bounded same-utterance acoustic window with unique reliable matches"
            context = self._difference_context(
                asr, official, plans, plan_index, run_end, audio_duration_ms, adjusted, words,
            ) if window is not None else None
            if original and tokens:
                replacement = None
                retiming = None
                if is_spoken_equivalent(tuple(w.text for w in original), tuple(t.text for t in tokens)):
                    replacement = AcousticCandidateEvidence(None, original[0].start_ms, original[-1].end_ms)
                    reason = "spoken-form equivalence unifies ASR and official readings"
                elif window is not None and config is not None and len(original) == len(tokens) == 1 and (
                    plan_index and plans[plan_index - 1].asr_indices == (asr_indices[0] - 1,)
                    and plans[plan_index - 1].official_indices == (non_aside_official_indices[0] - 1,)
                    and same_official_person(
                        asr[max(0, asr_indices[0] - 5):asr_indices[0] + 1], tokens[0],
                        official[max(0, non_aside_official_indices[0] - 5):non_aside_official_indices[0]], speaker_labels,
                    )
                ):
                    replacement = AcousticCandidateEvidence(None, original[0].start_ms, original[0].end_ms)
                    reason = "mapped given name, introduction and official speaker identity establish the same person"
                elif window is not None and config is not None:
                    replacement, reason, retiming = self._compare_difference(
                        asset_id, audio_path, original, tokens, window, context, config,
                    )
                if replacement is not None:
                    if retiming is not None:
                        self._apply_shared_times(asset_id, words, adjusted, context, retiming, asr)
                    split = self._split_sentence_replacement(
                        replacement, original, tokens, len(words) + 1, normalization, config,
                    ) if config is not None else None
                    if split == ():
                        self._emit(
                            asset_id, EventCode.FUSION_ACOUSTIC_COMPARISON, EventSeverity.WARNING,
                            action="retain_unsplit_sentence_replacement",
                            reason="cross-sentence replacement lacks complete independent token timing",
                            related_ids={"asr_word_ids": ",".join(item.id for item in original),
                                         "official_word_ids": ",".join(item.id for item in tokens)},
                            result_text=official_surface_text(tokens),
                        )
                    replacement_words = split or (TimedWordDTO(
                        id=f"w{len(words) + 1}", text=official_surface_text(tokens),
                        start_ms=replacement.start_ms, end_ms=replacement.end_ms,
                        asr_word_ids=tuple(item.id for item in original),
                        official_token_ids=tuple(item.id for item in tokens),
                        match_type=MatchType.SUBSTITUTION,
                        text_source=TextSource.OFFICIAL_TRANSCRIPT,
                        timing_source=TimingSource.ACOUSTIC_ALIGNMENT,
                    ),)
                    for word in replacement_words:
                        words.append(word)
                        self._emit_mapping(
                            asset_id,
                            (EventCode.FUSION_TEXT_REPLACED if word.asr_word_ids
                             else EventCode.FUSION_OFFICIAL_ONLY_RECOVERED),
                            EventSeverity.INFO, word,
                            source_text=" ".join(item.text for item in original), result_text=word.text,
                            action="replace_in_fixed_acoustic_window", reason=reason,
                        )
                    # Even when adopted in arbiter=OFF, queue F2 high-risk fact flips for human check
                    self._maybe_queue_off_branch_review(
                        review_items, asr, asr_indices, original, tokens,
                        adopted_official=True, reason=reason,
                    )
                    plan_index = run_end
                    continue
                # Official was NOT adopted -> queue F2/F3 in arbiter=OFF
                self._maybe_queue_off_branch_review(
                    review_items, asr, asr_indices, original, tokens,
                    adopted_official=False, reason=reason,
                )
            elif tokens:
                recovered = ()
                retiming = None
                if window is not None and config is not None and len(tokens) <= matching.max_official_only_words:
                    recovered, reason, retiming = self._recover_official_only(
                        asset_id, audio_path, tokens, window, context, normalization, config,
                    )
                elif window is not None and config is not None and len(tokens) > matching.max_official_only_words:
                    # Rank 1: long official-only drop with acoustic space -> attempt expanded local recovery
                    recovered, reason = self._recover_long_official_only_off(
                        asset_id, audio_path, asr, plans, plan_index, run_end, tokens,
                        window, normalization, config, audio_duration_ms, words, adjusted,
                    )
                if retiming is not None:
                    self._apply_shared_times(asset_id, words, adjusted, context, retiming, asr)
                token_ids = tuple(token.id for token in tokens)
                status = LocalValidationStatus.RECOVERED if recovered else LocalValidationStatus.EXCLUDED
                validations.append(LocalAlignmentValidation(
                    token_ids, window.left_id if window else None,
                    window.right_id if window else None, status, reason, recovered,
                ))
                for candidate in recovered:
                    token = official[int(candidate.official_token_id[2:]) - 1]
                    word = TimedWordDTO(
                        id=f"w{len(words) + 1}", text=token.text,
                        start_ms=candidate.start_ms, end_ms=candidate.end_ms,
                        asr_word_ids=(), official_token_ids=(token.id,),
                        match_type=MatchType.OFFICIAL_ONLY,
                        text_source=TextSource.OFFICIAL_TRANSCRIPT,
                        timing_source=TimingSource.ACOUSTIC_ALIGNMENT,
                    )
                    words.append(word)
                    self._emit_mapping(
                        asset_id, EventCode.FUSION_OFFICIAL_ONLY_RECOVERED, EventSeverity.WARNING, word,
                        source_text=None, result_text=word.text, action="recover_official_only_word",
                        reason="local alignment gave this word an independent acoustic span",
                    )
                if not recovered:
                    excl = self._exclude_official(asset_id, tokens, window, reason)
                    exclusions.append(excl)
                    self._maybe_queue_f1_drop(
                        review_items, asr, plans, plan_index, run_end, tokens,
                        audio_duration_ms, arbiter_status="disabled", parakeet_text=None, reason=reason,
                    )
                plan_index = run_end
                continue

            if tokens:
                exclusions.append(self._exclude_official(asset_id, tokens, window, reason))
            elif context is not None and config is not None:
                omitted = self._omit_asr_only(asset_id, audio_path, original, window, context, config)
                if omitted is not None:
                    self._apply_shared_times(asset_id, words, adjusted, context, omitted, asr)
                    excluded_asr.extend(ExcludedAsrWord(
                        item.id, item.start_ms, item.end_ms,
                        "complete contextual reading supports omission without losing independent speech",
                    ) for item in original)
                    plan_index = run_end
                    continue
            for part in run:
                if part.match_type is not MatchType.ASR_ONLY:
                    continue
                word = self._timed_word_from_plan(words, part, asr, official)
                words.append(word)
                self._emit_plan_event(asset_id, word, part, asr, official, warn_asr_only=warn_asr_only)
            if original and not tokens and asr_indices:
                if has_segment_tail_repetition_echo(asr, asr_indices[0], asr_indices[-1] + 1):
                    self._append_review_item(
                        review_items,
                        trigger_codes=("F4",),
                        severity="s1",
                        start_ms=original[0].start_ms,
                        end_ms=original[-1].end_ms,
                        asr_word_ids=tuple(w.id for w in original),
                        official_token_ids=(),
                        whisper_text=" ".join(w.text for w in original),
                        parakeet_text=None,
                        official_text="",
                        recommended_action="delete_asr",
                        recommended_text="",
                        arbiter_status="disabled",
                        asr=asr,
                        ctx_start=asr_indices[0],
                        ctx_end=asr_indices[-1] + 1,
                        reason="segment_tail_repetition_echo",
                    )
            plan_index = run_end

        # Final pass: F5 swallowed-word inflated candidate adjacent to excluded official clause.
        self._scan_f5_inflated_neighbors(review_items, asr, exclusions, official)

        previous_end = 0
        for word in words:
            if word.start_ms < previous_end or word.end_ms > audio_duration_ms:
                raise FusionFailure(
                    "recovered official word overlaps existing spoken timeline or exceeds audio",
                    asr_word_ids=word.asr_word_ids, official_token_ids=word.official_token_ids,
                )
            previous_end = word.end_ms
        return _FusionBuild(
            tuple(words),
            tuple(exclusions),
            tuple(validations),
            tuple(excluded_asr),
            tuple(review_items),
            tuple(retired_asides),
            frozenset(retired_aside_ids),
        )

    def _retire_aside_tokens(
        self,
        asset_id: AssetId,
        aside_tokens: tuple[OfficialTranscriptToken, ...],
        retired_asides: list[IgnoredOfficialContent],
        retired_aside_ids: set[str],
    ) -> None:
        if not aside_tokens:
            return
        grouped: dict[tuple[int, int, str | None], list[OfficialTranscriptToken]] = {}
        for tok in aside_tokens:
            retired_aside_ids.add(tok.id)
            grouped.setdefault((tok.chapter_number, tok.paragraph_index, tok.aside_group_id), []).append(tok)
        for (ch_num, p_idx, _), group_toks in grouped.items():
            text = " ".join(t.text for t in group_toks)
            retired_asides.append(
                IgnoredOfficialContent(
                    IgnoredContentKind.EDITORIAL_ASIDE,
                    text,
                    ch_num,
                    p_idx,
                )
            )
            self._emit(
                asset_id,
                EventCode.FUSION_ASIDE_RETIRED,
                EventSeverity.INFO,
                action="retire_unspoken_editorial_aside",
                reason="parenthetical editorial aside had no spoken match",
                related_ids={"official_word_ids": ",".join(t.id for t in group_toks)},
                source_text=text,
            )

    @staticmethod
    def _collect_confirmed_anchors(
        asr: tuple[AlignedAsrWord, ...],
        plans: tuple[_MappingPlan, ...],
        plan_index: int,
        run_end: int,
        *,
        limit: int = 4,
    ) -> tuple[tuple[AlignedAsrWord, ...], tuple[AlignedAsrWord, ...]]:
        agreed = {MatchType.EXACT, MatchType.NORMALIZED_EXACT, MatchType.ONE_TO_MANY, MatchType.MANY_TO_ONE}
        left: list[AlignedAsrWord] = []
        pos = plan_index - 1
        while pos >= 0 and len(left) < limit:
            p = plans[pos]
            if p.match_type in agreed and p.asr_indices:
                for idx in reversed(p.asr_indices):
                    left.append(asr[idx])
                    if len(left) >= limit:
                        break
            else:
                break
            pos -= 1
        left.reverse()

        right: list[AlignedAsrWord] = []
        pos = run_end
        while pos < len(plans) and len(right) < limit:
            p = plans[pos]
            if p.match_type in agreed and p.asr_indices:
                for idx in p.asr_indices:
                    right.append(asr[idx])
                    if len(right) >= limit:
                        break
            else:
                break
            pos += 1
        return tuple(left), tuple(right)

    @staticmethod
    def _append_review_item(
        review_items: list[FusionReviewItemDTO],
        *,
        trigger_codes: tuple[str, ...],
        severity: str,
        start_ms: int,
        end_ms: int,
        asr_word_ids: tuple[str, ...],
        official_token_ids: tuple[str, ...],
        whisper_text: str,
        parakeet_text: str | None,
        official_text: str,
        recommended_action: str,
        recommended_text: str,
        arbiter_status: str,
        asr: tuple[AlignedAsrWord, ...],
        ctx_start: int,
        ctx_end: int,
        reason: str,
    ) -> None:
        if not asr_word_ids and not official_token_ids:
            return
        safe_end = max(start_ms + 1, end_ms)
        ctx_before = " ".join(w.text for w in asr[max(0, ctx_start - 10) : ctx_start])
        ctx_after = " ".join(w.text for w in asr[ctx_end : min(len(asr), ctx_end + 10)])
        span_key = build_span_key(asr_word_ids, official_token_ids, start_ms, safe_end)
        if any(existing.span_key == span_key for existing in review_items):
            return
        review_items.append(
            FusionReviewItemDTO(
                item_id=f"fr{len(review_items) + 1:03d}",
                span_key=span_key,
                trigger_codes=trigger_codes,
                severity=severity,
                start_ms=start_ms,
                end_ms=safe_end,
                asr_word_ids=asr_word_ids,
                official_token_ids=official_token_ids,
                whisper_text=whisper_text,
                parakeet_text=parakeet_text,
                official_text=official_text,
                recommended_action=recommended_action,
                recommended_text=recommended_text,
                arbiter_status=arbiter_status,
                context_before=ctx_before,
                context_after=ctx_after,
                reason=reason,
            )
        )

    def _maybe_queue_f1_drop(
        self,
        review_items: list[FusionReviewItemDTO],
        asr: tuple[AlignedAsrWord, ...],
        plans: tuple[_MappingPlan, ...],
        plan_index: int,
        run_end: int,
        tokens: tuple[OfficialTranscriptToken, ...],
        audio_duration_ms: int,
        *,
        arbiter_status: str,
        parakeet_text: str | None,
        reason: str,
    ) -> None:
        non_aside = tuple(t for t in tokens if not t.candidate_aside)
        if len(non_aside) < 4 or count_content_words(tuple(t.text for t in non_aside)) < 3:
            return
        left_plan = plans[plan_index - 1] if plan_index > 0 else None
        right_plan = plans[run_end] if run_end < len(plans) else None
        left_aw = asr[left_plan.asr_indices[-1]] if (left_plan and left_plan.asr_indices) else None
        right_aw = asr[right_plan.asr_indices[0]] if (right_plan and right_plan.asr_indices) else None
        start_ms = left_aw.end_ms if left_aw else 0
        end_ms = right_aw.start_ms if right_aw else audio_duration_ms
        gap_ms = max(0, end_ms - start_ms)
        inflated = any(
            w is not None and (w.end_ms - w.start_ms) >= 2_000
            for w in (left_aw, right_aw)
        )
        if gap_ms < 800 and not inflated:
            return
        ctx_start = (left_plan.asr_indices[-1] + 1) if (left_plan and left_plan.asr_indices) else 0
        ctx_end = right_plan.asr_indices[0] if (right_plan and right_plan.asr_indices) else len(asr)
        win_start = left_aw.start_ms if (inflated and left_aw and left_aw.end_ms - left_aw.start_ms >= 2_000) else start_ms
        win_end = right_aw.end_ms if (inflated and right_aw and right_aw.end_ms - right_aw.start_ms >= 2_000) else max(start_ms + 1, end_ms)
        self._append_review_item(
            review_items,
            trigger_codes=("F1",),
            severity="s0",
            start_ms=win_start,
            end_ms=win_end,
            asr_word_ids=(),
            official_token_ids=tuple(t.id for t in non_aside),
            whisper_text="",
            parakeet_text=parakeet_text,
            official_text=" ".join(t.text for t in non_aside),
            recommended_action="confirm_drop",
            recommended_text="",
            arbiter_status=arbiter_status,
            asr=asr,
            ctx_start=ctx_start,
            ctx_end=ctx_end,
            reason=f"F1_large_official_drop({len(non_aside)}w): {reason}",
        )

    def _maybe_queue_off_branch_review(
        self,
        review_items: list[FusionReviewItemDTO],
        asr: tuple[AlignedAsrWord, ...],
        asr_indices: tuple[int, ...],
        original: tuple[AlignedAsrWord, ...],
        tokens: tuple[OfficialTranscriptToken, ...],
        *,
        adopted_official: bool,
        reason: str,
    ) -> None:
        asr_surfaces = tuple(w.text for w in original)
        off_surfaces = tuple(t.text for t in tokens)
        if is_trivial_filler_or_function_diff(asr_surfaces, off_surfaces):
            return
        is_flip, flip_reason = is_high_risk_fact_flip(asr_surfaces, off_surfaces)
        triggers: list[str] = []
        severity = "s1"
        if is_flip:
            triggers.append("F2")
            severity = "s0"
        if not adopted_official and (count_content_words(asr_surfaces) >= 1 or count_content_words(off_surfaces) >= 1):
            triggers.append("F3")
        if not triggers:
            return
        self._append_review_item(
            review_items,
            trigger_codes=tuple(dict.fromkeys(triggers)),
            severity=severity,
            start_ms=original[0].start_ms,
            end_ms=original[-1].end_ms,
            asr_word_ids=tuple(w.id for w in original),
            official_token_ids=tuple(t.id for t in tokens),
            whisper_text=" ".join(asr_surfaces),
            parakeet_text=None,
            official_text=official_surface_text(tokens),
            recommended_action="adopt_official" if adopted_official else "adopt_whisper",
            recommended_text=official_surface_text(tokens) if adopted_official else " ".join(asr_surfaces),
            arbiter_status="disabled",
            asr=asr,
            ctx_start=asr_indices[0],
            ctx_end=asr_indices[-1] + 1,
            reason=flip_reason or reason,
        )

    def _scan_f5_inflated_neighbors(
        self,
        review_items: list[FusionReviewItemDTO],
        asr: tuple[AlignedAsrWord, ...],
        exclusions: Sequence[ExcludedOfficialTokens],
        official: tuple[OfficialTranscriptToken, ...],
    ) -> None:
        asr_by_id = {w.id: (i, w) for i, w in enumerate(asr)}
        off_by_id = {t.id: t for t in official}
        for excl in exclusions:
            if len(excl.official_token_ids) < 2:
                continue
            off_tokens = tuple(off_by_id[tid].text for tid in excl.official_token_ids if tid in off_by_id)
            if count_content_words(off_tokens) < 2:
                continue
            for anchor_id in (excl.left_anchor_id, excl.right_anchor_id):
                if not anchor_id or anchor_id not in asr_by_id:
                    continue
                idx, word = asr_by_id[anchor_id]
                if word.end_ms - word.start_ms >= 1_500:
                    off_text = " ".join(off_tokens)
                    self._append_review_item(
                        review_items,
                        trigger_codes=("F5",),
                        severity="s0",
                        start_ms=word.start_ms,
                        end_ms=word.end_ms,
                        asr_word_ids=(word.id,),
                        official_token_ids=excl.official_token_ids,
                        whisper_text=word.text,
                        parakeet_text=None,
                        official_text=off_text,
                        recommended_action="keep_default",
                        recommended_text=word.text,
                        arbiter_status="ok" if self._arbiter_active else "disabled",
                        asr=asr,
                        ctx_start=idx,
                        ctx_end=idx + 1,
                        reason=f"F5_inflated_word_{word.end_ms - word.start_ms}ms_adjacent_to_excluded_official",
                    )

    def _allocate_recovered_official_words(
        self,
        *,
        audio_path: str,
        tokens: tuple[OfficialTranscriptToken, ...],
        bound_start: int,
        bound_end: int,
        audio_duration_ms: int,
        config: OfficialAlignmentConfig | None,
        parakeet_tokens: tuple[ArbiterToken, ...] | None = None,
    ) -> tuple[tuple[int, int, TimingSource], ...]:
        """Run deterministic 3-tier timing allocation: Wav2Vec2 -> Parakeet TDT -> char-proportional INTERPOLATED."""
        wav2vec_spans: tuple[tuple[int, int], ...] | None = None
        if self.official_aligner is not None and config is not None and bound_end > bound_start:
            try:
                cands = self.official_aligner.align_official_window(
                    audio_path, tokens, bound_start, bound_end, config
                )
                if len(cands) == len(tokens):
                    wav2vec_spans = tuple((c.start_ms, c.end_ms) for c in cands)
            except Exception:
                wav2vec_spans = None
        allocated = resolve_three_tier_word_timing(
            tuple(t.text for t in tokens),
            bound_start_ms=bound_start,
            bound_end_ms=bound_end,
            audio_duration_ms=audio_duration_ms,
            wav2vec_spans=wav2vec_spans,
            parakeet_tokens=parakeet_tokens,
        )
        return tuple((item.start_ms, item.end_ms, item.timing_source) for item in allocated)

    def _recover_long_official_only_off(
        self,
        asset_id: AssetId,
        audio_path: str,
        asr: tuple[AlignedAsrWord, ...],
        plans: tuple[_MappingPlan, ...],
        plan_index: int,
        run_end: int,
        tokens: tuple[OfficialTranscriptToken, ...],
        window: _DifferenceWindow,
        normalization: NormalizationPolicy,
        config: OfficialAlignmentConfig,
        audio_duration_ms: int,
        words: list[TimedWordDTO],
        adjusted: dict[str, AlignedAsrWord],
    ) -> tuple[tuple[OfficialAlignmentCandidate, ...], str]:
        """Rank 1 (arbiter=OFF): try local Wav2Vec2 alignment for >=4 official-only words with acoustic space."""
        left_aw_idx = plans[plan_index - 1].asr_indices[-1] if (plan_index > 0 and plans[plan_index - 1].asr_indices) else None
        right_aw_idx = plans[run_end].asr_indices[0] if (run_end < len(plans) and plans[run_end].asr_indices) else None
        expanded = expand_inflated_neighbors(
            asr, left_aw_idx, right_aw_idx, audio_duration_ms=audio_duration_ms
        )
        bound_start = window.start_ms
        bound_end = window.end_ms
        if bound_end - bound_start < 400 and (expanded.left_absorbed_indices or expanded.right_absorbed_indices):
            # Only attempt if there is real acoustic space from an inflated neighbor
            bound_start = expanded.outer_start_ms
            bound_end = expanded.outer_end_ms
        if bound_end - bound_start < 800:
            return (), "insufficient acoustic space for unverified long official fragment"
        try:
            cands = self.official_aligner.align_official_window(
                audio_path, tokens, bound_start, bound_end, config
            )
        except (RuntimeError, ValueError) as error:
            return (), f"long official fragment local alignment failed: {error}"
        if len(cands) != len(tokens):
            return (), "long official fragment did not preserve token coverage"
        prev = window.start_ms
        if any(not (prev <= c.start_ms < c.end_ms <= window.end_ms) or c.alignment_score < config.min_alignment_score for c in cands):
            return (), "long official fragment failed acoustic score or monotonic bounds"
        return tuple(cands), "long official fragment passed local acoustic alignment"

    def _resolve_run_with_arbiter(
        self,
        *,
        asset_id: AssetId,
        audio_path: str,
        audio_sha256: str,
        asr: tuple[AlignedAsrWord, ...],
        official: tuple[OfficialTranscriptToken, ...],
        plans: tuple[_MappingPlan, ...],
        plan_index: int,
        run_end: int,
        run: tuple[_MappingPlan, ...],
        asr_indices: tuple[int, ...],
        official_indices: tuple[int, ...],
        original: tuple[AlignedAsrWord, ...],
        tokens: tuple[OfficialTranscriptToken, ...],
        aside_tokens: tuple[OfficialTranscriptToken, ...],
        speaker_labels: frozenset[str],
        normalization: NormalizationPolicy,
        official_alignment_config: OfficialAlignmentConfig | None,
        audio_duration_ms: int,
        warn_asr_only: bool,
        words: list[TimedWordDTO],
        exclusions: list[ExcludedOfficialTokens],
        validations: list[LocalAlignmentValidation],
        excluded_asr: list[ExcludedAsrWord],
        adjusted: dict[str, AlignedAsrWord],
        review_items: list[FusionReviewItemDTO],
        retired_asides: list[IgnoredOfficialContent],
        retired_aside_ids: set[str],
    ) -> None:
        """ADR-0044 arbiter=ON conflict resolution: bypasses Wav2Vec2 CTC multi-window text scoring completely."""
        assert self.arbiter is not None
        left_anchors, right_anchors = self._collect_confirmed_anchors(asr, plans, plan_index, run_end, limit=4)
        left_anchor_id = left_anchors[-1].id if left_anchors else None
        right_anchor_id = right_anchors[0].id if right_anchors else None
        bound_start = words[-1].end_ms if words else 0
        bound_end = right_anchors[0].start_ms if right_anchors else audio_duration_ms

        def _append_whisper_original() -> None:
            for part in run:
                if part.match_type is not MatchType.ASR_ONLY:
                    continue
                w = self._timed_word_from_plan(words, part, asr, official)
                words.append(w)
                self._emit_plan_event(asset_id, w, part, asr, official, warn_asr_only=warn_asr_only)

        def _adopt_official_substitution(reason: str, parakeet_toks: tuple[ArbiterToken, ...] | None = None) -> None:
            s_ms = max(bound_start, original[0].start_ms)
            e_ms = min(bound_end, max(s_ms + 1, original[-1].end_ms))
            multi_sentence = len(tokens) > 1 and any(
                is_sentence_terminal(tuple(t.text for t in tokens), i, SentenceBoundaryPolicy())
                for i in range(len(tokens) - 1)
            )
            crosses_context = len(tokens) > 1 and not _same_official_context(
                tokens, tuple(range(len(tokens)))
            )
            if (not multi_sentence and not crosses_context) or (e_ms - s_ms < len(tokens)):
                if crosses_context and e_ms - s_ms < len(tokens):
                    _append_whisper_original()
                    exclusions.append(
                        ExcludedOfficialTokens(
                            tuple(t.id for t in tokens),
                            "cross_context_insufficient_timing_span",
                            left_anchor_id,
                            right_anchor_id,
                        )
                    )
                    return
                if s_ms >= bound_end:
                    s_ms = max(bound_start, bound_end - 1)
                    e_ms = max(s_ms + 1, bound_end)
                w = TimedWordDTO(
                    id=f"w{len(words) + 1}",
                    text=official_surface_text(tokens),
                    start_ms=s_ms,
                    end_ms=e_ms,
                    asr_word_ids=tuple(item.id for item in original),
                    official_token_ids=tuple(item.id for item in tokens),
                    match_type=MatchType.SUBSTITUTION,
                    text_source=TextSource.OFFICIAL_TRANSCRIPT,
                    timing_source=TimingSource.ACOUSTIC_ALIGNMENT,
                )
                words.append(w)
                self._emit_mapping(
                    asset_id, EventCode.FUSION_TEXT_REPLACED, EventSeverity.INFO, w,
                    source_text=" ".join(item.text for item in original), result_text=w.text,
                    action="arbiter_adopt_official", reason=reason,
                )
            else:
                # Multi-sentence official replacement: allocate per-token timings via 3-tier fallback.
                allocs = self._allocate_recovered_official_words(
                    audio_path=audio_path,
                    tokens=tokens,
                    bound_start=s_ms,
                    bound_end=e_ms,
                    audio_duration_ms=audio_duration_ms,
                    config=official_alignment_config,
                    parakeet_tokens=parakeet_toks,
                )
                for idx_t, (tok, (ts, te, tsrc)) in enumerate(zip(tokens, allocs, strict=True)):
                    w_asr = tuple(item.id for item in original) if idx_t == 0 else ()
                    w = TimedWordDTO(
                        id=f"w{len(words) + 1}",
                        text=tok.text,
                        start_ms=ts,
                        end_ms=te,
                        asr_word_ids=w_asr,
                        official_token_ids=(tok.id,),
                        match_type=MatchType.SUBSTITUTION if w_asr else MatchType.OFFICIAL_ONLY,
                        text_source=TextSource.OFFICIAL_TRANSCRIPT,
                        timing_source=tsrc,
                    )
                    words.append(w)
                    self._emit_mapping(
                        asset_id,
                        EventCode.FUSION_TEXT_REPLACED if w_asr else EventCode.FUSION_OFFICIAL_ONLY_RECOVERED,
                        EventSeverity.INFO, w,
                        source_text=" ".join(item.text for item in original) if w_asr else None,
                        result_text=w.text,
                        action="arbiter_adopt_official", reason=reason,
                    )

        def _query_arbiter() -> tuple[ArbiterStatus, str, tuple[ArbiterToken, ...], str]:
            pad = self.arbiter_config.window_padding_ms
            ref_start = (
                left_anchors[0].start_ms
                if left_anchors
                else (original[0].start_ms if original else bound_start)
            )
            ref_end = (
                right_anchors[-1].end_ms
                if right_anchors
                else (original[-1].end_ms if original else bound_end)
            )
            win_start = max(0, ref_start - pad)
            win_end = min(audio_duration_ms, max(win_start + 500, ref_end + pad))
            decode = self.arbiter.transcribe_window(
                audio_path, win_start, win_end, audio_sha256=audio_sha256
            )
            extraction = extract_anchored_conflict_substring(
                decode, left_anchors=left_anchors, right_anchors=right_anchors
            )
            return extraction.status, extraction.extracted_text, extraction.extracted_tokens, extraction.reason

        # Stage-2 acoustic check for candidate_aside tokens
        if aside_tokens:
            if not tokens and not original:
                status, p_text, p_toks, ext_reason = _query_arbiter()
                aside_surfaces = tuple(t.text for t in aside_tokens)
                p_surfaces = tuple(t.text for t in p_toks)
                if status is ArbiterStatus.OK and p_surfaces and is_spoken_equivalent(p_surfaces, aside_surfaces):
                    # Speaker actually spoke the parenthetical -> treat as normal official_only tokens!
                    tokens = aside_tokens
                    aside_tokens = ()
                else:
                    self._retire_aside_tokens(asset_id, aside_tokens, retired_asides, retired_aside_ids)
                    return
            else:
                # Mixed run (e.g. "(economist John Maynard) Keynes" vs "Cain"): retire unspoken aside prefix/suffix
                self._retire_aside_tokens(asset_id, aside_tokens, retired_asides, retired_aside_ids)

        # Fast-path 1: spoken-form equivalent or pure filler difference -> zero arbiter calls!
        if original and tokens:
            asr_surfaces = tuple(w.text for w in original)
            off_surfaces = tuple(t.text for t in tokens)
            if is_spoken_equivalent(asr_surfaces, off_surfaces):
                _adopt_official_substitution("spoken_form_equivalence_no_arbiter_needed")
                return
            if (
                len(original) == len(tokens) == 1
                and plan_index > 0
                and plans[plan_index - 1].asr_indices == (asr_indices[0] - 1,)
                and plans[plan_index - 1].official_indices == (official_indices[0] - 1,)
                and same_official_person(
                    asr[max(0, asr_indices[0] - 5):asr_indices[0] + 1], tokens[0],
                    official[max(0, official_indices[0] - 5):official_indices[0]], speaker_labels,
                )
            ):
                _adopt_official_substitution("speaker_introduction_identity_match")
                return

        # Fast-path 2 (ADR-0044 §3.1): filter out pure filler/function-word diffs (no content words,
        # no F2 fact flip, not segment-tail asr_only, not >=4-word official_only) before calling Parakeet!
        if original and tokens:
            asr_surfaces = tuple(w.text for w in original)
            off_surfaces = tuple(t.text for t in tokens)
            is_flip_pre, _ = is_high_risk_fact_flip(asr_surfaces, off_surfaces)
            if not is_flip_pre and (
                is_trivial_filler_or_function_diff(asr_surfaces, off_surfaces)
                or (count_content_words(asr_surfaces) == 0 and count_content_words(off_surfaces) == 0)
            ):
                _adopt_official_substitution("trivial_function_or_filler_diff_pre_arbiter")
                return

        if not original and tokens:
            # Pure filler/function official_only (<4 words) -> exclude without arbiter call
            off_surfaces = tuple(t.text for t in tokens)
            is_flip_pre, _ = is_high_risk_fact_flip((), off_surfaces)
            if len(tokens) < 4 and not is_flip_pre and count_content_words(off_surfaces) == 0:
                exclusions.append(
                    ExcludedOfficialTokens(tuple(t.id for t in tokens), "unspoken_function_or_filler_official_only", left_anchor_id, right_anchor_id)
                )
                return

        if original and not tokens:
            asr_surfaces = tuple(w.text for w in original)
            is_tail_asr = (
                len(original) <= 3
                and (
                    asr_indices[-1] + 1 == len(asr)
                    or asr[asr_indices[-1] + 1].segment_id != original[-1].segment_id
                )
            )
            is_echo_pre = has_segment_tail_repetition_echo(asr, asr_indices[0], asr_indices[-1] + 1)
            if not is_tail_asr and not is_echo_pre and count_content_words(asr_surfaces) == 0:
                _append_whisper_original()
                return

        def _evaluate_guardrail_for_stream(
            cand_surfaces: Sequence[str],
            *,
            first_sentence_initial: bool,
            asr_sentence_initials: Sequence[bool] | None = None,
        ) -> tuple[str, str]:
            if not (tokens and cand_surfaces):
                return "none", ""
            off_surfaces = tuple(t.text for t in tokens)
            is_flip, _ = is_high_risk_fact_flip(cand_surfaces, off_surfaces)
            if is_flip:
                return "none", ""

            if len(tokens) == len(cand_surfaces):
                word_decisions = []
                unmatched_off: list[str] = []
                unmatched_asr: list[str] = []
                for k, (off_tok, asr_s) in enumerate(zip(tokens, cand_surfaces, strict=True)):
                    if is_spoken_equivalent((off_tok.text,), (asr_s,)):
                        continue
                    sent_initial = (
                        asr_sentence_initials[k]
                        if (asr_sentence_initials is not None and k < len(asr_sentence_initials))
                        else (k == 0 and first_sentence_initial)
                    )
                    dec = evaluate_proper_noun_phoneme_guardrail(
                        off_tok.text, asr_s, sentence_initial=sent_initial
                    )
                    word_decisions.append(dec)
                    unmatched_off.append(off_tok.text)
                    unmatched_asr.append(asr_s)
                if not word_decisions:
                    return "none", ""
                if any(d.action == "preserve_official" for d in word_decisions) and not any(
                    d.action == "escalate_review" for d in word_decisions
                ):
                    first_pres = next(d for d in word_decisions if d.action == "preserve_official")
                    return "preserve_official", first_pres.reason
                if (
                    len(unmatched_off) >= 2
                    and all(d.eligible for d in word_decisions)
                    and any(d.action == "preserve_official" for d in word_decisions)
                ):
                    span_dist = normalized_span_phoneme_distance(unmatched_off, unmatched_asr)
                    if span_dist is not None and span_dist <= 0.65:
                        return "preserve_official", "multi_word_proper_noun_span_adopt_official"
                if any(d.action == "escalate_review" for d in word_decisions):
                    first_esc = next(d for d in word_decisions if d.action == "escalate_review")
                    return "escalate_review", first_esc.reason
                return "none", ""

            if len(tokens) == 1 and len(cand_surfaces) <= 3:
                dec = evaluate_proper_noun_phoneme_guardrail(
                    tokens[0].text, "".join(cand_surfaces), sentence_initial=first_sentence_initial
                )
                if dec.action == "preserve_official":
                    return dec.action, dec.reason
                if is_proper_noun_candidate(tokens[0].text, sentence_initial=first_sentence_initial):
                    span_dist = normalized_span_phoneme_distance((tokens[0].text,), cand_surfaces)
                    limit = 0.65 if is_oov_in_dictionary(tokens[0].text) else 0.35
                    if span_dist is not None and span_dist <= limit:
                        return "preserve_official", "multi_token_asr_proper_noun_span_adopt_official"
                if dec.action != "none":
                    return dec.action, dec.reason
                return "none", ""

            # Multi-word unequal-length conflict containing proper noun(s) (e.g. "Kenneth Galbraith"
            # vs "Calverth", "Ajit Jain," vs "A G Jane,", or "the Occidental" vs "accidental").
            cand_unit_set = set(spoken_equivalence_units(cand_surfaces))
            off_unit_set = set(spoken_equivalence_units(off_surfaces))
            unmatched_off_pairs = [
                (k_off, off_tok)
                for k_off, off_tok in enumerate(tokens)
                if not (
                    (tok_units := spoken_equivalence_units((off_tok.text,)))
                    and all(u in cand_unit_set for u in tok_units)
                )
            ]
            unmatched_asr = [
                s for s in cand_surfaces
                if not any(u in off_unit_set for u in spoken_equivalence_units((s,)))
            ] or list(cand_surfaces)
            if not unmatched_off_pairs:
                return "none", ""

            per_off_best: list[tuple[bool, str, str]] = []
            for k_off, off_tok in unmatched_off_pairs:
                sent_initial = k_off == 0 and first_sentence_initial
                eligible = False
                best_action = "none"
                best_reason = ""
                for asr_cand in unmatched_asr:
                    dec = evaluate_proper_noun_phoneme_guardrail(
                        off_tok.text, asr_cand, sentence_initial=sent_initial
                    )
                    if dec.eligible:
                        eligible = True
                    if dec.action == "preserve_official":
                        best_action = "preserve_official"
                        best_reason = dec.reason
                        break
                    if dec.action == "escalate_review" and best_action == "none":
                        best_action = "escalate_review"
                        best_reason = dec.reason
                per_off_best.append((eligible, best_action, best_reason))

            if all(elig for elig, _, _ in per_off_best) and len(unmatched_off_pairs) <= 3:
                span_dist = normalized_span_phoneme_distance(
                    tuple(tok.text for _, tok in unmatched_off_pairs),
                    unmatched_asr,
                )
                if span_dist is not None and span_dist <= 0.65:
                    return "preserve_official", "multi_word_proper_noun_span_adopt_official"
                if (
                    abs(len(unmatched_off_pairs) - len(unmatched_asr)) <= 1
                    and any(act == "preserve_official" for _, act, _ in per_off_best)
                ):
                    reason = next(r for _, act, r in per_off_best if act == "preserve_official")
                    return "preserve_official", f"multi_word_proper_noun_core_match:{reason}"

            if any(act == "escalate_review" for _, act, _ in per_off_best):
                reason = next(r for _, act, r in per_off_best if act == "escalate_review")
                return "escalate_review", reason
            if any(act == "preserve_official" for _, act, _ in per_off_best):
                reason = next(r for _, act, r in per_off_best if act == "preserve_official")
                return "preserve_official", reason
            return "none", ""

        def _evaluate_guardrail(extra_p_surfaces: Sequence[str] = ()) -> tuple[str, str]:
            if not (original and tokens):
                return "none", ""
            asr_surfaces = tuple(w.text for w in original)
            first_si = (asr_indices[0] == 0) or asr[asr_indices[0] - 1].text.endswith((".", "?", "!"))
            asr_sis = tuple(
                (asr_indices[k] == 0) or asr[asr_indices[k] - 1].text.endswith((".", "?", "!"))
                for k in range(len(original))
            )
            w_action, w_reason = _evaluate_guardrail_for_stream(
                asr_surfaces, first_sentence_initial=first_si, asr_sentence_initials=asr_sis
            )
            if w_action == "preserve_official":
                return w_action, w_reason
            if extra_p_surfaces:
                p_action, p_reason = _evaluate_guardrail_for_stream(
                    extra_p_surfaces, first_sentence_initial=first_si, asr_sentence_initials=None
                )
                if p_action == "preserve_official":
                    return p_action, f"parakeet_stream:{p_reason}"
                if w_action == "escalate_review":
                    return w_action, w_reason
                if p_action == "escalate_review":
                    return p_action, f"parakeet_stream:{p_reason}"
            return w_action, w_reason

        # Query local Parakeet-TDT arbiter with word-anchor extraction
        status, p_text, p_toks, ext_reason = _query_arbiter()
        p_surfaces = tuple(t.text for t in p_toks)

        if status is not ArbiterStatus.OK:
            self._emit(
                asset_id, EventCode.FUSION_ARBITER_ABSTAINED, EventSeverity.WARNING,
                action="arbiter_abstain", reason=ext_reason,
                related_ids={
                    "asr_word_ids": ",".join(w.id for w in original) or "none",
                    "official_word_ids": ",".join(t.id for t in tokens) or "none",
                },
                source_text=" ".join(w.text for w in original) or None,
                result_text=" ".join(t.text for t in tokens) or None,
            )
            abstain_guardrail, abstain_guard_reason = _evaluate_guardrail()
            if original and tokens and abstain_guardrail == "preserve_official":
                _adopt_official_substitution(f"abstain_phoneme_guardrail:{abstain_guard_reason}")
                return
            if original and tokens and abstain_guardrail == "escalate_review":
                _adopt_official_substitution(f"abstain_phoneme_guardrail_provisional:{abstain_guard_reason}")
                self._append_review_item(
                    review_items,
                    trigger_codes=("F3",),
                    severity="s0",
                    start_ms=original[0].start_ms,
                    end_ms=original[-1].end_ms,
                    asr_word_ids=tuple(w.id for w in original),
                    official_token_ids=tuple(t.id for t in tokens),
                    whisper_text=" ".join(w.text for w in original),
                    parakeet_text=p_text,
                    official_text=official_surface_text(tokens),
                    recommended_action="adopt_official",
                    recommended_text=official_surface_text(tokens),
                    arbiter_status=status.value,
                    asr=asr,
                    ctx_start=asr_indices[0],
                    ctx_end=asr_indices[-1] + 1,
                    reason=f"arbiter_abstained_proper_noun:{abstain_guard_reason}",
                )
                return
            if tokens:
                exclusions.append(
                    ExcludedOfficialTokens(tuple(t.id for t in tokens), f"arbiter_abstained:{ext_reason}", left_anchor_id, right_anchor_id)
                )
            _append_whisper_original()
            has_content = count_content_words(tuple(w.text for w in original)) > 0 or count_content_words(tuple(t.text for t in tokens)) > 0
            if has_content:
                if not original and tokens:
                    self._maybe_queue_f1_drop(
                        review_items, asr, plans, plan_index, run_end, tokens,
                        audio_duration_ms, arbiter_status=status.value, parakeet_text=p_text, reason=ext_reason,
                    )
                else:
                    s_ms = original[0].start_ms if original else bound_start
                    e_ms = original[-1].end_ms if original else max(bound_start + 1, bound_end)
                    self._append_review_item(
                        review_items,
                        trigger_codes=("F3",),
                        severity="s1",
                        start_ms=s_ms,
                        end_ms=e_ms,
                        asr_word_ids=tuple(w.id for w in original),
                        official_token_ids=tuple(t.id for t in tokens),
                        whisper_text=" ".join(w.text for w in original),
                        parakeet_text=p_text,
                        official_text=" ".join(t.text for t in tokens),
                        recommended_action="adopt_whisper" if original else "confirm_drop",
                        recommended_text=" ".join(w.text for w in original),
                        arbiter_status=status.value,
                        asr=asr,
                        ctx_start=asr_indices[0] if asr_indices else (plans[plan_index - 1].asr_indices[-1] + 1 if plan_index > 0 and plans[plan_index - 1].asr_indices else 0),
                        ctx_end=(asr_indices[-1] + 1) if asr_indices else (plans[run_end].asr_indices[0] if run_end < len(plans) and plans[run_end].asr_indices else len(asr)),
                        reason=f"arbiter_abstained:{ext_reason}",
                    )
            return

        # --- Case 1: Both ASR and Official present (Substitution / multi-word conflict) ---
        if original and tokens:
            asr_surfaces = tuple(w.text for w in original)
            off_surfaces = tuple(t.text for t in tokens)
            p_eq_off = is_spoken_equivalent(p_surfaces, off_surfaces)
            p_eq_asr = is_spoken_equivalent(p_surfaces, asr_surfaces)
            is_flip, flip_reason = is_high_risk_fact_flip(asr_surfaces, off_surfaces)

            if p_eq_off:
                # Safety guard: if official introduces a negation flip across a much longer span than ASR
                # (e.g. "treated" 400ms vs "didn't— we treat it"), do NOT blindly flip polarity without review!
                asr_span_ms = original[-1].end_ms - original[0].start_ms
                suspicious_neg_expansion = (
                    is_flip
                    and flip_reason == "negation_flip"
                    and len(tokens) >= len(original) + 2
                    and asr_span_ms < len(tokens) * 150
                )
                if suspicious_neg_expansion:
                    _append_whisper_original()
                    exclusions.append(
                        ExcludedOfficialTokens(
                            tuple(t.id for t in tokens),
                            "suspicious_negation_expansion_escalated",
                            left_anchor_id,
                            right_anchor_id,
                        )
                    )
                    self._append_review_item(
                        review_items,
                        trigger_codes=("F2",),
                        severity="s0",
                        start_ms=original[0].start_ms,
                        end_ms=original[-1].end_ms,
                        asr_word_ids=tuple(w.id for w in original),
                        official_token_ids=tuple(t.id for t in tokens),
                        whisper_text=" ".join(asr_surfaces),
                        parakeet_text=p_text,
                        official_text=official_surface_text(tokens),
                        recommended_action="adopt_whisper",
                        recommended_text=" ".join(asr_surfaces),
                        arbiter_status="ok",
                        asr=asr,
                        ctx_start=asr_indices[0],
                        ctx_end=asr_indices[-1] + 1,
                        reason="F2_suspicious_negation_expansion",
                    )
                    return
                _adopt_official_substitution("parakeet_arbiter_confirms_official", p_toks)
                self._emit(
                    asset_id, EventCode.FUSION_ARBITER_DECIDED, EventSeverity.INFO,
                    action="adopt_official", reason="parakeet_agrees_with_official",
                    related_ids={"asr_word_ids": ",".join(w.id for w in original),
                                 "official_word_ids": ",".join(t.id for t in tokens)},
                    source_text=" ".join(asr_surfaces), result_text=official_surface_text(tokens),
                )
                return

            # Evaluate normalized phoneme proper-noun / acronym guardrail (NEVER protects lowercase words or F2 fact flips!)
            guardrail_action, guardrail_reason = _evaluate_guardrail(p_surfaces)

            if p_eq_asr:
                # Dual ASR (Whisper + Parakeet) agrees against Official!
                if is_flip:
                    # F2 fact flip unconditionally penetrates guardrail -> escalate to human review
                    _append_whisper_original()
                    exclusions.append(
                        ExcludedOfficialTokens(tuple(t.id for t in tokens), f"dual_asr_refutes_official_f2:{flip_reason}", left_anchor_id, right_anchor_id)
                    )
                    self._append_review_item(
                        review_items,
                        trigger_codes=("F2",),
                        severity="s0",
                        start_ms=original[0].start_ms,
                        end_ms=original[-1].end_ms,
                        asr_word_ids=tuple(w.id for w in original),
                        official_token_ids=tuple(t.id for t in tokens),
                        whisper_text=" ".join(asr_surfaces),
                        parakeet_text=p_text,
                        official_text=official_surface_text(tokens),
                        recommended_action="adopt_whisper",
                        recommended_text=" ".join(asr_surfaces),
                        arbiter_status="ok",
                        asr=asr,
                        ctx_start=asr_indices[0],
                        ctx_end=asr_indices[-1] + 1,
                        reason=f"F2_dual_asr_refutes_official:{flip_reason}",
                    )
                    return
                if guardrail_action == "preserve_official":
                    _adopt_official_substitution(f"phoneme_guardrail:{guardrail_reason}", p_toks)
                    self._emit(
                        asset_id, EventCode.FUSION_ARBITER_DECIDED, EventSeverity.INFO,
                        action="preserve_official_homophone", reason=guardrail_reason,
                        related_ids={"asr_word_ids": ",".join(w.id for w in original),
                                     "official_word_ids": ",".join(t.id for t in tokens)},
                        source_text=" ".join(asr_surfaces), result_text=official_surface_text(tokens),
                    )
                    return
                if guardrail_action == "escalate_review":
                    # OOV or near-homophone proper noun: NEVER auto-overturn official! Provisionally preserve official & escalate.
                    _adopt_official_substitution(f"phoneme_guardrail_provisional:{guardrail_reason}", p_toks)
                    self._append_review_item(
                        review_items,
                        trigger_codes=("F3",),
                        severity="s0",
                        start_ms=original[0].start_ms,
                        end_ms=original[-1].end_ms,
                        asr_word_ids=tuple(w.id for w in original),
                        official_token_ids=tuple(t.id for t in tokens),
                        whisper_text=" ".join(asr_surfaces),
                        parakeet_text=p_text,
                        official_text=official_surface_text(tokens),
                        recommended_action="adopt_official",
                        recommended_text=official_surface_text(tokens),
                        arbiter_status="ok",
                        asr=asr,
                        ctx_start=asr_indices[0],
                        ctx_end=asr_indices[-1] + 1,
                        reason=f"F3_{guardrail_reason}",
                    )
                    return

                # Clear non-F2, non-proper-noun dual-ASR consensus -> auto-adopt Whisper consensus!
                _append_whisper_original()
                exclusions.append(
                    ExcludedOfficialTokens(tuple(t.id for t in tokens), "dual_asr_consensus_refutes_official", left_anchor_id, right_anchor_id)
                )
                self._emit(
                    asset_id, EventCode.FUSION_ARBITER_DECIDED, EventSeverity.INFO,
                    action="adopt_dual_asr_consensus", reason="whisper_and_parakeet_agree_against_official",
                    related_ids={"asr_word_ids": ",".join(w.id for w in original),
                                 "official_word_ids": ",".join(t.id for t in tokens)},
                    source_text=official_surface_text(tokens), result_text=" ".join(asr_surfaces),
                )
                # Escalate only multi-word (>=3 content words) strong contradictions
                if count_content_words(off_surfaces) >= 3:
                    self._append_review_item(
                        review_items,
                        trigger_codes=("F3",),
                        severity="s1",
                        start_ms=original[0].start_ms,
                        end_ms=original[-1].end_ms,
                        asr_word_ids=tuple(w.id for w in original),
                        official_token_ids=tuple(t.id for t in tokens),
                        whisper_text=" ".join(asr_surfaces),
                        parakeet_text=p_text,
                        official_text=official_surface_text(tokens),
                        recommended_action="adopt_whisper",
                        recommended_text=" ".join(asr_surfaces),
                        arbiter_status="ok",
                        asr=asr,
                        ctx_start=asr_indices[0],
                        ctx_end=asr_indices[-1] + 1,
                        reason="F3_multi_word_dual_asr_contradiction",
                    )
                return

            # 3-way disagreement (Whisper != Parakeet != Official)
            p_units = set(spoken_equivalence_units(p_surfaces))
            off_units = spoken_equivalence_units(off_surfaces)
            off_recall = (
                sum(1 for u in off_units if u in p_units) / len(off_units)
                if off_units else 0.0
            )
            p_alpha = "".join(ch for ch in "".join(p_surfaces).casefold() if ch.isalnum())
            off_alpha = "".join(ch for ch in "".join(off_surfaces).casefold() if ch.isalnum())
            asr_alpha = "".join(ch for ch in "".join(asr_surfaces).casefold() if ch.isalnum())
            sim_off = SequenceMatcher(None, p_alpha, off_alpha).ratio() if (p_alpha and off_alpha) else 0.0
            sim_asr = SequenceMatcher(None, p_alpha, asr_alpha).ratio() if (p_alpha and asr_alpha) else 0.0

            # Proper-noun default-to-official (when not an F2 fact flip) -> auto-adopt without spamming human review.
            if not is_flip and guardrail_action == "preserve_official":
                _adopt_official_substitution(f"three_way_proper_noun_adopt_official:{guardrail_reason}", p_toks)
                return

            # Overwhelming Parakeet confirmation of official (non-F2) -> auto-adopt cleanly without review noise.
            strong_parakeet_official = (
                not is_flip
                and bool(p_alpha)
                and (
                    (sim_off >= 0.72 and sim_off >= sim_asr + 0.15)
                    or (off_recall >= 0.75 and sim_off >= sim_asr + 0.08)
                )
            )
            if strong_parakeet_official:
                _adopt_official_substitution("three_way_strong_parakeet_confirms_official", p_toks)
                return

            # On F2 fact flip (e.g. negation would/wouldn't), never let loose char similarity overturn Whisper!
            prefer_official = (
                (not is_flip and guardrail_action in {"preserve_official", "escalate_review"})
                or (not is_flip and off_recall >= 0.50)
                or (not is_flip and bool(p_alpha) and sim_off >= 0.55 and sim_off > sim_asr + 0.05)
                or (is_flip and off_recall >= 0.80 and sim_off >= sim_asr + 0.20)
            )
            if prefer_official:
                _adopt_official_substitution("three_way_disagreement_provisional_official", p_toks)
            else:
                _append_whisper_original()
                exclusions.append(
                    ExcludedOfficialTokens(tuple(t.id for t in tokens), "three_way_disagreement_retained_whisper", left_anchor_id, right_anchor_id)
                )
            if count_content_words(asr_surfaces) > 0 or count_content_words(off_surfaces) > 0 or is_flip:
                triggers = ("F2", "F3") if is_flip else ("F3",)
                self._append_review_item(
                    review_items,
                    trigger_codes=triggers,
                    severity="s0" if is_flip else "s1",
                    start_ms=original[0].start_ms,
                    end_ms=original[-1].end_ms,
                    asr_word_ids=tuple(w.id for w in original),
                    official_token_ids=tuple(t.id for t in tokens),
                    whisper_text=" ".join(asr_surfaces),
                    parakeet_text=p_text,
                    official_text=official_surface_text(tokens),
                    recommended_action="adopt_official" if prefer_official else "adopt_whisper",
                    recommended_text=official_surface_text(tokens) if prefer_official else " ".join(asr_surfaces),
                    arbiter_status="ok",
                    asr=asr,
                    ctx_start=asr_indices[0],
                    ctx_end=asr_indices[-1] + 1,
                    reason=flip_reason or "three_way_disagreement",
                )
            return

        # --- Case 2: Official-only (dropped words including >=4 words like c2033 / c1851) ---
        if tokens and not original:
            off_surfaces = tuple(t.text for t in tokens)
            off_units = spoken_equivalence_units(off_surfaces)
            p_units = spoken_equivalence_units(p_surfaces)
            p_set = set(p_units)
            recall = (sum(1 for u in off_units if u in p_set) / len(off_units)) if off_units else 0.0
            p_alpha = "".join(ch for ch in "".join(p_surfaces).casefold() if ch.isalnum())
            off_alpha = "".join(ch for ch in "".join(off_surfaces).casefold() if ch.isalnum())
            char_sim = SequenceMatcher(None, p_alpha, off_alpha).ratio() if (p_alpha and off_alpha) else 0.0
            parakeet_heard = bool(p_units) and (
                is_spoken_equivalent(p_surfaces, off_surfaces)
                or (len(off_units) >= 2 and recall >= 0.55)
                or (len(p_alpha) >= 8 and char_sim >= 0.72)
            )

            # Guard against false-start duplicate clauses (e.g. "when we sell something— when we" right before "sell something")
            # and acoustically impossible ultra-short gaps (< max(120, len(tokens) * 80) ms after expansion).
            def _is_adjacent_duplicate_clause() -> bool:
                if len(off_units) < 2:
                    return False
                left_tail = spoken_equivalence_units([w.text for w in words[-min(len(words), len(off_units) + 4):]])
                right_head = spoken_equivalence_units([w.text for w in right_anchors[:min(len(right_anchors), len(off_units) + 4)]])
                combined_ctx = left_tail + right_head
                # Check if >=2 consecutive content/word units from off_units already appear verbatim in left_tail or right_head
                if len(off_units) <= len(left_tail) and left_tail[-len(off_units):] == off_units:
                    return True
                if len(off_units) <= len(right_head) and right_head[:len(off_units)] == off_units:
                    return True
                # Split em-dash stutter like "when we [sell something— when we] sell something"
                if any("—" in t.text for t in tokens):
                    for span_k in range(2, min(len(off_units), 5) + 1):
                        if (
                            (len(right_head) >= span_k and off_units[:span_k] == right_head[:span_k])
                            or (len(left_tail) >= span_k and off_units[-span_k:] == left_tail[-span_k:])
                        ):
                            return True
                return False

            if parakeet_heard and not _is_adjacent_duplicate_clause():
                # Inflated-neighbor expansion (solves c2033 0ms-gap trap where neighbor swallowed the time!)
                left_aw_idx = plans[plan_index - 1].asr_indices[-1] if (plan_index > 0 and plans[plan_index - 1].asr_indices) else None
                right_aw_idx = plans[run_end].asr_indices[0] if (run_end < len(plans) and plans[run_end].asr_indices) else None
                eff_start = bound_start
                eff_end = bound_end
                absorbed_left_words: list[TimedWordDTO] = []
                absorbed_right_words: list[AlignedAsrWord] = []
                min_plausible_ms = max(120, len(tokens) * 80)
                if eff_end - eff_start < min_plausible_ms:
                    expanded = expand_inflated_neighbors(
                        asr, left_aw_idx, right_aw_idx, audio_duration_ms=audio_duration_ms
                    )
                    # Pop all contiguous trailing words matching expanded.left_absorbed_indices (right-to-left)
                    for li in reversed(expanded.left_absorbed_indices):
                        if words and words[-1].asr_word_ids == (asr[li].id,):
                            absorbed_left_words.append(words.pop())
                        else:
                            break
                    absorbed_left_words.reverse()
                    if absorbed_left_words:
                        eff_start = words[-1].end_ms if words else 0
                    if expanded.right_absorbed_indices:
                        absorbed_right_words = [asr[ri] for ri in expanded.right_absorbed_indices]
                        eff_end = expanded.outer_end_ms

                # Require genuine acoustic duration (>= 80ms/word, min 120ms) so 4 words are never crammed into a 40ms gap!
                needed_ms = max(
                    min_plausible_ms,
                    (len(absorbed_left_words) + len(tokens) + len(absorbed_right_words)) * 60,
                )
                if eff_end - eff_start < needed_ms:
                    # Restore any popped left words and exclude safely rather than cramming words into impossible gaps
                    for lw in absorbed_left_words:
                        words.append(lw)
                    excl = ExcludedOfficialTokens(
                        tuple(t.id for t in tokens), "no_plausible_acoustic_space", left_anchor_id, right_anchor_id
                    )
                    exclusions.append(excl)
                    self._maybe_queue_f1_drop(
                        review_items, asr, plans, plan_index, run_end, tokens,
                        audio_duration_ms, arbiter_status="ok", parakeet_text=p_text,
                        reason="no_plausible_acoustic_space",
                    )
                    return

                if absorbed_left_words or absorbed_right_words:
                    joint_texts = (
                        *(lw.text for lw in absorbed_left_words),
                        *(t.text for t in tokens),
                        *(rw.text for rw in absorbed_right_words),
                    )
                    joint_alloc = resolve_three_tier_word_timing(
                        joint_texts,
                        bound_start_ms=eff_start,
                        bound_end_ms=eff_end,
                        audio_duration_ms=audio_duration_ms,
                    )
                    n_left = len(absorbed_left_words)
                    n_tok = len(tokens)
                    for lw, alloc in zip(absorbed_left_words, joint_alloc[:n_left], strict=True):
                        words.append(replace(lw, start_ms=alloc.start_ms, end_ms=alloc.end_ms, timing_source=alloc.timing_source))
                    allocs = tuple((a.start_ms, a.end_ms, a.timing_source) for a in joint_alloc[n_left : n_left + n_tok])
                    for rw, alloc in zip(absorbed_right_words, joint_alloc[n_left + n_tok :], strict=True):
                        adjusted[rw.id] = replace(rw, start_ms=alloc.start_ms, end_ms=alloc.end_ms)
                else:
                    allocs = self._allocate_recovered_official_words(
                        audio_path=audio_path,
                        tokens=tokens,
                        bound_start=eff_start,
                        bound_end=eff_end,
                        audio_duration_ms=audio_duration_ms,
                        config=official_alignment_config,
                        parakeet_tokens=p_toks,
                    )

                rec_cands = []
                for tok, (ts, te, tsrc) in zip(tokens, allocs, strict=True):
                    w = TimedWordDTO(
                        id=f"w{len(words) + 1}",
                        text=tok.text,
                        start_ms=ts,
                        end_ms=te,
                        asr_word_ids=(),
                        official_token_ids=(tok.id,),
                        match_type=MatchType.OFFICIAL_ONLY,
                        text_source=TextSource.OFFICIAL_TRANSCRIPT,
                        timing_source=tsrc,
                    )
                    words.append(w)
                    rec_cands.append(OfficialAlignmentCandidate(tok.id, tok.text, ts, te, 0.5))
                    self._emit_mapping(
                        asset_id, EventCode.FUSION_OFFICIAL_ONLY_RECOVERED, EventSeverity.INFO, w,
                        source_text=None, result_text=w.text, action="arbiter_recover_official_only",
                        reason="parakeet_confirmed_official_only_words",
                    )
                validations.append(
                    LocalAlignmentValidation(
                        tuple(t.id for t in tokens), left_anchor_id, right_anchor_id,
                        LocalValidationStatus.RECOVERED, "parakeet_confirmed_official_only_words",
                        tuple(rec_cands),
                    )
                )
                return

            # Parakeet also did NOT hear the official-only tokens -> exclude + check F1!
            excl = ExcludedOfficialTokens(
                tuple(t.id for t in tokens), "arbiter_confirms_official_unspoken", left_anchor_id, right_anchor_id
            )
            exclusions.append(excl)
            validations.append(
                LocalAlignmentValidation(
                    tuple(t.id for t in tokens), left_anchor_id, right_anchor_id,
                    LocalValidationStatus.EXCLUDED, "arbiter_confirms_official_unspoken", (),
                )
            )
            self._maybe_queue_f1_drop(
                review_items, asr, plans, plan_index, run_end, tokens,
                audio_duration_ms, arbiter_status="ok", parakeet_text=p_text,
                reason="arbiter_confirms_official_unspoken",
            )
            # Also escalate unrecovered official-only negation inside a real silence gap (>= 400ms) to F2!
            is_off_neg, neg_reason = is_high_risk_fact_flip((), off_surfaces)
            if is_off_neg and neg_reason == "negation_flip" and (bound_end - bound_start) >= 400:
                self._append_review_item(
                    review_items,
                    trigger_codes=("F2",),
                    severity="s0",
                    start_ms=bound_start,
                    end_ms=bound_end,
                    asr_word_ids=(),
                    official_token_ids=tuple(t.id for t in tokens),
                    whisper_text="",
                    parakeet_text=p_text,
                    official_text=official_surface_text(tokens),
                    recommended_action="adopt_official",
                    recommended_text=official_surface_text(tokens),
                    arbiter_status="ok",
                    asr=asr,
                    ctx_start=(plans[plan_index - 1].asr_indices[-1] + 1) if (plan_index > 0 and plans[plan_index - 1].asr_indices) else 0,
                    ctx_end=plans[run_end].asr_indices[0] if (run_end < len(plans) and plans[run_end].asr_indices) else len(asr),
                    reason="F2_unrecovered_official_negation_in_silence",
                )
            return

        # --- Case 3: ASR-only (possible segment-tail hallucination like "about him.") ---
        if original and not tokens:
            asr_surfaces = tuple(w.text for w in original)
            is_tail_asr = (
                len(original) <= 3
                and (
                    asr_indices[-1] + 1 == len(asr)
                    or asr[asr_indices[-1] + 1].segment_id != original[-1].segment_id
                )
            )
            is_echo = has_segment_tail_repetition_echo(asr, asr_indices[0], asr_indices[-1] + 1)
            is_fact_flip_asr, flip_asr_reason = is_high_risk_fact_flip(asr_surfaces, ())
            low_score_short = len(original) <= 3 and all(
                w.alignment_score is None or w.alignment_score < 0.50 for w in original
            )
            parakeet_silent = (not p_surfaces) or is_trivial_filler_or_function_diff(p_surfaces, ())
            if parakeet_silent and not is_fact_flip_asr and (is_tail_asr or is_echo or low_score_short):
                # Parakeet did NOT hear these segment-tail / echo / weak extra ASR words -> auto-omit!
                for item in original:
                    excluded_asr.append(
                        ExcludedAsrWord(item.id, item.start_ms, item.end_ms, "arbiter_confirms_asr_hallucination_unspoken")
                    )
                self._emit(
                    asset_id, EventCode.FUSION_ASR_ONLY_EXCLUDED, EventSeverity.INFO,
                    action="arbiter_omit_asr_only",
                    reason="parakeet_heard_no_matching_speech_in_anchored_window",
                    related_ids={"asr_word_ids": ",".join(w.id for w in original)},
                    source_text=" ".join(asr_surfaces),
                    start_ms=original[0].start_ms,
                    end_ms=original[-1].end_ms,
                )
                return

            # Retain ASR words; flag F2 if Parakeet did not hear a high-risk negation/number, or F4 if repetition echo.
            _append_whisper_original()
            if parakeet_silent and is_fact_flip_asr:
                self._append_review_item(
                    review_items,
                    trigger_codes=("F2",),
                    severity="s0",
                    start_ms=original[0].start_ms,
                    end_ms=original[-1].end_ms,
                    asr_word_ids=tuple(w.id for w in original),
                    official_token_ids=(),
                    whisper_text=" ".join(asr_surfaces),
                    parakeet_text=p_text,
                    official_text="",
                    recommended_action="adopt_whisper",
                    recommended_text=" ".join(asr_surfaces),
                    arbiter_status="ok",
                    asr=asr,
                    ctx_start=asr_indices[0],
                    ctx_end=asr_indices[-1] + 1,
                    reason=f"F2_parakeet_silent_on_asr_only:{flip_asr_reason}",
                )
                return
            if is_echo:
                self._append_review_item(
                    review_items,
                    trigger_codes=("F4",),
                    severity="s1",
                    start_ms=original[0].start_ms,
                    end_ms=original[-1].end_ms,
                    asr_word_ids=tuple(w.id for w in original),
                    official_token_ids=(),
                    whisper_text=" ".join(asr_surfaces),
                    parakeet_text=p_text,
                    official_text="",
                    recommended_action="delete_asr",
                    recommended_text="",
                    arbiter_status="ok",
                    asr=asr,
                    ctx_start=asr_indices[0],
                    ctx_end=asr_indices[-1] + 1,
                    reason="F4_segment_tail_repetition_echo",
                )

    @staticmethod
    def _difference_window(
        asr: tuple[AlignedAsrWord, ...],
        official: tuple[OfficialTranscriptToken, ...],
        plans: tuple[_MappingPlan, ...],
        run_start: int,
        run_end: int,
        asr_indices: tuple[int, ...],
        official_indices: tuple[int, ...],
        audio_duration_ms: int,
        normalization: NormalizationPolicy,
        matching: MatchingPolicy,
        config: OfficialAlignmentConfig,
    ) -> _DifferenceWindow | None:
        if len(asr_indices) > matching.max_group_size:
            return None
        if official_indices and not _same_official_context(official, official_indices):
            return None
        before = plans[run_start - 1] if run_start else None
        after = plans[run_end] if run_end < len(plans) else None
        left = asr[before.asr_indices[-1]] if before else None
        right = asr[after.asr_indices[0]] if after else None
        if not official_indices and (
            before is None or after is None
            or not _same_official_context(official, (before.official_indices[-1], after.official_indices[0]))
        ):
            return None
        if any(word is not None and word.timing_source is not AlignmentTimingSource.ACOUSTIC_ALIGNMENT
               for word in (left, right)):
            return None
        start_ms = left.end_ms if left else 0
        end_ms = right.start_ms if right else audio_duration_ms
        # Unlock >=4 official-only words when acoustic space (gap >= 800ms or inflated neighbor >= 1500ms) exists.
        long_official = len(official_indices) > matching.max_official_only_words
        if long_official:
            has_space = (end_ms - start_ms >= 800) or any(
                w is not None and (w.end_ms - w.start_ms) >= 1_500 for w in (left, right)
            )
            if not has_space or not 0 <= end_ms - start_ms <= 30_000:
                return None
        elif not 0 <= end_ms - start_ms <= 5_000:
            return None

        context = official_indices[0] if official_indices else before.official_indices[-1]
        evidence: set[int] = set()
        adjacent_context: list[bool] = []
        for position, step in ((run_start - 1, -1), (run_end, 1)):
            adjacent_context.append(
                0 <= position < len(plans) and _same_official_context(
                    official, (context, *plans[position].official_indices)
                )
            )
            for _ in range(matching.max_local_window_words):
                if not 0 <= position < len(plans):
                    break
                plan = plans[position]
                if plan.official_indices and not _same_official_context(
                    official, (context, *plan.official_indices)
                ):
                    break
                for index in plan.asr_indices if plan.official_indices else ():
                    word = asr[index]
                    if word.timing_source is AlignmentTimingSource.ACOUSTIC_ALIGNMENT and (
                        word.alignment_score is not None and word.alignment_score >= config.min_anchor_alignment_score
                    ):
                        evidence.add(index)
                position += step
        if not any(adjacent_context) or len(evidence) < 2:
            return None

        # Use the position of several ordered matches to disambiguate the local
        # repeat, independently of whether each acoustic endpoint scores well.
        ordered = sorted(evidence)
        first, last = ordered[0], ordered[-1]
        offsets = tuple(index - first for index in ordered)
        expected = tuple(normalize_token(asr[index].text, normalization) for index in ordered)
        starts = range(max(0, first - matching.max_local_window_words), min(
            first + matching.max_local_window_words + 1, len(asr) - (last - first)
        ))
        occurrences = sum(
            all(normalize_token(asr[candidate + offset].text, normalization) == target
                for offset, target in zip(offsets, expected, strict=True))
            for candidate in starts
        )
        if occurrences != 1:
            return None
        return _DifferenceWindow(
            start_ms, end_ms, left.id if left else None, right.id if right else None,
            adjacent_context[0], adjacent_context[1],
        )

    @staticmethod
    def _difference_context(
        asr: tuple[AlignedAsrWord, ...],
        official: tuple[OfficialTranscriptToken, ...],
        plans: tuple[_MappingPlan, ...],
        start: int,
        end: int,
        duration_ms: int,
        adjusted: Mapping[str, AlignedAsrWord],
        published: Sequence[TimedWordDTO],
    ) -> _DifferenceContext | None:
        if start == 0 or end == len(plans):
            return None
        left_plan, right_plan = plans[start - 1], plans[end]
        if not left_plan.official_indices or not right_plan.official_indices:
            return None
        context = left_plan.official_indices[-1]
        if not _same_official_context(official, (context, right_plan.official_indices[0])):
            return None

        def shared(position: int, step: int, limit: int) -> list[AlignedAsrWord]:
            result = []
            for _ in range(limit + 2):
                if not 0 <= position < len(plans) or len(result) == limit:
                    break
                plan = plans[position]
                position += step
                if step < 0 and plan.match_type is MatchType.OFFICIAL_ONLY:
                    continue
                if (
                    plan.match_type not in {MatchType.EXACT, MatchType.NORMALIZED_EXACT}
                    or not _same_official_context(official, (context, *plan.official_indices))
                ):
                    break
                word = asr[plan.asr_indices[0]]
                if (
                    word.id in adjusted
                    or word.timing_source is not AlignmentTimingSource.ACOUSTIC_ALIGNMENT
                    or len(fusion_candidate_text(word.text).split()) != 1
                ):
                    break
                if step < 0 and (
                    len(result) >= len(published)
                    or published[-1 - len(result)].asr_word_ids != (word.id,)
                ):
                    break
                result.append(word)
            return result

        left = shared(start - 1, -1, 5)
        right = shared(end, 1, 4)
        if len(right) == 1 and end + 2 < len(plans) and (
            right[0].end_ms - right[0].start_ms > 1_000
            and plans[end + 1].match_type is MatchType.OFFICIAL_ONLY
            and plans[end + 2].match_type is MatchType.OFFICIAL_ONLY
        ):
            # Reserve the unreliable shared cut for the larger adjacent gap.
            return None
        while left and right:
            first_index = int(left[-1].id[2:]) - 1
            last_index = int(right[-1].id[2:]) - 1
            floor = published[-len(left) - 1].end_ms if len(published) > len(left) else 0
            first = max(floor, asr[first_index - 1].end_ms if first_index else 0)
            last = asr[last_index + 1].start_ms if last_index + 1 < len(asr) else duration_ms
            if 0 < last - first <= 5_000:
                return _DifferenceContext(tuple(reversed(left)), tuple(right), first, last)
            if len(left) > 1 and (len(right) <= 2 or len(left) > 2 and (
                left[0].end_ms - first >= last - right[0].start_ms
            )):
                left.pop()
            elif len(right) > 1:
                right.pop()
            else:
                return None
        return None

    def _compare_context(
        self,
        asset_id: AssetId,
        audio_path: str,
        words: tuple[AlignedAsrWord, ...],
        tokens: tuple[OfficialTranscriptToken, ...],
        window: _DifferenceWindow,
        context: _DifferenceContext,
        pairs: tuple[tuple[str, str], ...],
        config: OfficialAlignmentConfig,
    ) -> ContextualComparison | None:
        left, right = context.left, context.right
        bounds = (left, right, context.start_ms, context.end_ms)
        if not words and len(tokens) == 1:
            trials = ((left, right, left[0].start_ms, right[-1].end_ms), bounds)
        elif not words:
            compact_left, compact_right = left[-2:], right[:2]
            trials = ((compact_left, compact_right, compact_left[0].start_ms, compact_right[-1].end_ms), bounds)
        elif not tokens:
            compact_left, compact_right = left[-3:], right[:2]
            trials = ((compact_left, compact_right, compact_left[0].start_ms, compact_right[-1].end_ms), bounds)
        else:
            trials = (bounds,)
        result = None
        for trial_left, trial_right, first, last in dict.fromkeys(trials):
            scored = contextual_comparison(
                self.official_aligner, audio_path, trial_left, trial_right, pairs, first, last, config,
            )
            if scored is not None:
                result = replace(scored, shared=(
                    *left[:-len(trial_left)], *scored.shared, *right[len(trial_right):],
                ))
                break
        self._emit(
            asset_id, EventCode.FUSION_ACOUSTIC_COMPARISON, EventSeverity.INFO,
            action="compare_complete_context", reason=(
                "bounded complete readings agree on contextual word ownership" if result else
                "no independently anchored common cuts from complete contextual readings"
            ),
            related_ids=self._difference_ids(words, tokens, window),
            source_text=result.readings[0] or None if result else pairs[0][0] or None,
            result_text=result.readings[1] or None if result else pairs[0][1] or None,
            start_ms=result.outer_start_ms if result else context.start_ms,
            end_ms=result.outer_end_ms if result else context.end_ms,
            details={
                "original_start_ms": window.start_ms, "original_end_ms": window.end_ms,
                "common_start_ms": result.start_ms if result else None,
                "common_end_ms": result.end_ms if result else None,
                "asr_context_log_likelihood": result.asr_context.ctc_log_likelihood if result else None,
                "official_context_log_likelihood": result.official_context.ctc_log_likelihood if result else None,
            },
        )
        return result

    def _apply_shared_times(
        self,
        asset_id: AssetId,
        published: list[TimedWordDTO],
        adjusted: dict[str, AlignedAsrWord],
        context: _DifferenceContext,
        result: ContextualComparison,
        asr: tuple[AlignedAsrWord, ...],
    ) -> None:
        original_context = (*context.left, *context.right)
        if tuple(item.id for item in result.shared) != tuple(item.id for item in original_context):
            raise FusionFailure("local retiming changed shared word identity")
        previous = context.start_ms
        for position, shared in enumerate(result.shared):
            if position == len(context.left):
                previous = max(previous, result.end_ms)
            if not previous <= shared.start_ms < shared.end_ms <= context.end_ms:
                raise FusionFailure("local retiming overlaps or exceeds shared context")
            if position < len(context.left) and shared.end_ms > result.start_ms:
                raise FusionFailure("local retiming enters the fixed difference window")
            previous = shared.end_ms
        for position, shared in enumerate(result.shared):
            prior = asr[int(shared.id[2:]) - 1]
            if (shared.start_ms, shared.end_ms) == (prior.start_ms, prior.end_ms):
                continue
            adjusted[shared.id] = shared
            if position < len(context.left):
                index = len(published) - len(context.left) + position
                published[index] = replace(published[index], start_ms=shared.start_ms, end_ms=shared.end_ms)
            self._emit(
                asset_id, EventCode.FUSION_ACOUSTIC_COMPARISON, EventSeverity.INFO,
                action="retime_shared_word", reason="shared word independently supported by the bounded context",
                related_ids={"asr_word_id": shared.id}, source_text=shared.text,
                start_ms=shared.start_ms, end_ms=shared.end_ms,
                details={"original_start_ms": prior.start_ms, "original_end_ms": prior.end_ms,
                         "common_start_ms": result.start_ms, "common_end_ms": result.end_ms},
            )

    @staticmethod
    def _split_sentence_replacement(
        replacement: AcousticCandidateEvidence,
        original: tuple[AlignedAsrWord, ...],
        tokens: tuple[OfficialTranscriptToken, ...],
        first_word_number: int,
        normalization: NormalizationPolicy,
        config: OfficialAlignmentConfig,
    ) -> tuple[TimedWordDTO, ...] | None:
        surfaces = tuple(token.text for token in tokens)
        if not any(is_sentence_terminal(surfaces, index, SentenceBoundaryPolicy())
                   for index in range(len(tokens) - 1)):
            return None
        evidence = replacement.word_evidence
        if (len(evidence) != len(tokens) or replacement.start_ms is None
                or replacement.end_ms is None):
            return ()
        previous_end = replacement.start_ms
        for token, word in zip(tokens, evidence, strict=True):
            if (token.normalized != normalize_token(word.text, normalization)
                    or not previous_end <= word.start_ms < word.end_ms <= replacement.end_ms
                    or not math.isfinite(word.score) or not config.min_alignment_score <= word.score <= 1):
                return ()
            previous_end = word.end_ms

        provenance: list[list[str]] = [[] for _ in tokens]
        previous_index = 0
        for source in original:
            def affinity(index: int) -> tuple[int, int, int]:
                word = evidence[index]
                overlap = max(0, min(source.end_ms, word.end_ms) - max(source.start_ms, word.start_ms))
                gap = max(word.start_ms - source.end_ms, source.start_ms - word.end_ms, 0)
                return overlap, -gap, -index

            index = max(range(len(evidence)), key=affinity)
            if index < previous_index:
                return ()
            provenance[index].append(source.id)
            previous_index = index
        # Provenance is accounted once by temporal contribution; word cuts come
        # solely from the chosen candidate, never from the source-token cuts.
        return tuple(TimedWordDTO(
            id=f"w{first_word_number + index}", text=token.text,
            start_ms=word.start_ms, end_ms=word.end_ms,
            asr_word_ids=tuple(source_ids), official_token_ids=(token.id,),
            match_type=MatchType.SUBSTITUTION if source_ids else MatchType.OFFICIAL_ONLY,
            text_source=TextSource.OFFICIAL_TRANSCRIPT,
            timing_source=TimingSource.ACOUSTIC_ALIGNMENT,
        ) for index, (token, word, source_ids) in enumerate(zip(tokens, evidence, provenance, strict=True)))

    def _recover_official_only(
        self,
        asset_id: AssetId,
        audio_path: str,
        tokens: tuple[OfficialTranscriptToken, ...],
        window: _DifferenceWindow,
        context: _DifferenceContext | None,
        normalization: NormalizationPolicy,
        config: OfficialAlignmentConfig,
    ) -> tuple[tuple[OfficialAlignmentCandidate, ...], str, ContextualComparison | None]:
        candidates = ()
        try:
            if window.start_ms < window.end_ms:
                candidates = self.official_aligner.align_official_window(
                    audio_path, tokens, window.start_ms, window.end_ms, config,
                )
        except (RuntimeError, ValueError) as error:
            reason = f"local forced alignment failed: {error}"
        else:
            reason = "local model did not produce evidence for the whole official fragment"

        valid = len(candidates) == len(tokens)
        previous_end = window.start_ms
        for token, candidate in zip(tokens, candidates):
            accepted = (
                candidate.official_token_id == token.id
                and normalize_token(candidate.text, normalization) == token.normalized
                and previous_end <= candidate.start_ms < candidate.end_ms <= window.end_ms
                and candidate.alignment_score >= config.min_alignment_score
            )
            if not accepted:
                if not previous_end <= candidate.start_ms < candidate.end_ms <= window.end_ms:
                    reason = "local alignment is outside anchors or overlaps"
                elif candidate.alignment_score < config.min_alignment_score:
                    reason = "local alignment score is below configured minimum"
                else:
                    reason = "local alignment changed official word identity or text"
            valid = valid and accepted
            previous_end = candidate.end_ms
            self._emit(
                asset_id, EventCode.FUSION_ACOUSTIC_COMPARISON, EventSeverity.INFO,
                action="validate_official_only_word", reason=(
                    "local word passed score and time checks" if accepted else reason
                ),
                related_ids={"official_word_id": token.id}, source_text=token.text,
                start_ms=candidate.start_ms, end_ms=candidate.end_ms,
                details={"word_score": candidate.alignment_score,
                         "window_start_ms": window.start_ms, "window_end_ms": window.end_ms},
            )
        if valid:
            return tuple(candidates), "all words passed independent score and timing checks", None
        if context is None:
            return (), reason, None

        readings = tuple(fusion_candidate_text(token.text) for token in tokens)
        result = self._compare_context(asset_id, audio_path, (), tokens, window, context,
                                       (("", " ".join(readings)),), config)
        if result is None:
            return (), reason, None
        with_fragment = result.official_context.ctc_log_likelihood
        without_fragment = result.asr_context.ctc_log_likelihood
        if with_fragment is None or without_fragment is None:
            return (), "missing comparable likelihoods for the complete official fragment", None
        offset = 0
        projected = []
        previous_end = result.start_ms
        for token, reading in zip(tokens, readings, strict=True):
            count = len(reading.split())
            evidence = result.official_context_difference[offset:offset + count]
            score_floor = config.min_alignment_score if len(tokens) == 1 else 0.08
            if (
                not evidence or len(evidence) != count
                or not previous_end <= evidence[0].start_ms < evidence[-1].end_ms <= result.end_ms
                or min(word.score for word in evidence) < score_floor
            ):
                return (), reason, None
            projected.append(OfficialAlignmentCandidate(
                token.id, token.text, evidence[0].start_ms, evidence[-1].end_ms,
                min(word.score for word in evidence),
            ))
            previous_end = evidence[-1].end_ms
            offset += count
        margin = with_fragment - without_fragment
        if margin < 0 and (len(tokens) > 1 or margin < -0.5) or (
            margin < 4.0 and any(item.alignment_score < config.min_alignment_score for item in projected)
        ):
            return (), "complete contextual comparison did not support the whole official fragment", None
        return tuple(projected), "complete official fragment is independently supported in shared context", result

    def _exclude_official(
        self,
        asset_id: AssetId,
        tokens: tuple[OfficialTranscriptToken, ...],
        window: _DifferenceWindow | None,
        reason: str,
    ) -> ExcludedOfficialTokens:
        left_id = window.left_id if window else None
        right_id = window.right_id if window else None
        for token in tokens:
            self._emit(
                asset_id, EventCode.FUSION_OFFICIAL_ONLY_EXCLUDED, EventSeverity.WARNING,
                action="exclude_unverified_official_word", reason=reason,
                related_ids={"official_word_id": token.id, "left_anchor_id": left_id or "none",
                             "right_anchor_id": right_id or "none"},
                source_text=token.text,
            )
        return ExcludedOfficialTokens(tuple(token.id for token in tokens), reason, left_id, right_id)

    def _compare_difference(
        self,
        asset_id: AssetId,
        audio_path: str,
        words: tuple[AlignedAsrWord, ...],
        tokens: tuple[OfficialTranscriptToken, ...],
        window: _DifferenceWindow,
        context: _DifferenceContext | None,
        config: OfficialAlignmentConfig,
    ) -> tuple[AcousticCandidateEvidence | None, str, ContextualComparison | None]:
        asr_text = " ".join(word.text for word in words)
        official_text = official_surface_text(tokens)
        shared_currency = set(asr_text) & set(official_text) & {"$", "£", "€"}
        original = fusion_candidate_readings(asr_text, implicit_currency=bool(shared_currency))
        incoming = fusion_candidate_readings(official_text, implicit_currency=bool(shared_currency))
        pairs = tuple(product(original, incoming))
        quantity = any(is_explicit_fusion_quantity(text) for text in (asr_text, official_text))
        results = self._score_windows(asset_id, audio_path, words, tokens, pairs, window, config)
        if results and self._asr_refutes_official(results, window, quantity):
            return None, "stable same-window likelihood and distinct ASR words refute the official reading", None
        if results and self._publication_evidence(
            results[0].official, window, results[0].readings, quantity,
            competitor=results[0].asr,
            is_one_to_one=(len(words) == len(tokens) == 1),
        ):
            winner = results[0].official
            # 1-to-1 micro-window (<300ms): inherit anchor word timing if CTC micro-window collapsed timestamps
            if (
                len(words) == len(tokens) == 1
                and (winner.start_ms is None or winner.end_ms is None)
                and (words[0].end_ms - words[0].start_ms) <= 300
            ):
                winner = replace(winner, start_ms=words[0].start_ms, end_ms=words[0].end_ms)
            return winner, "located official reading has valid time and lacks strong ASR refutation", None

        if context is not None and (quantity or (results and results[0].official.start_ms is not None)):
            result = self._compare_context(asset_id, audio_path, words, tokens, window, context, pairs, config)
            if result is not None:
                revised = replace(window, start_ms=result.start_ms, end_ms=result.end_ms,
                                  can_extend_left=False, can_extend_right=False)
                checks = self._score_windows(
                    asset_id, audio_path, words, tokens, (result.readings,), revised, config,
                )
                if checks and self._asr_refutes_official(checks, revised, quantity):
                    return None, "stable likelihood and independent ASR evidence refute the official reading after retiming", None
                if self._publication_evidence(
                    result.official, revised, result.readings, quantity,
                    competitor=result.asr,
                    is_one_to_one=(len(words) == len(tokens) == 1),
                ):
                    reason = "official reading is supported between jointly verified shared word cuts"
                    if quantity and any(item.score < 0.20 for item in result.official.word_evidence):
                        reason += "; the weakest amount components leave precision ambiguity"
                    return result.official, reason, result
        return None, "official reading selected by default but reliable independent timing is unavailable", None

    @staticmethod
    def _publication_evidence(
        reading: AcousticCandidateEvidence,
        window: _DifferenceWindow,
        readings: tuple[str, str],
        quantity: bool,
        *,
        competitor: AcousticCandidateEvidence | None = None,
        is_one_to_one: bool = False,
    ) -> bool:
        """Degraded arbiter=OFF publication check (ADR-0044 Rank 1 fix: never invert winning official reading)."""
        if reading.ctc_log_likelihood is None:
            return False
        has_valid_span = (
            reading.start_ms is not None
            and reading.end_ms is not None
            and window.start_ms <= reading.start_ms < reading.end_ms <= window.end_ms
        )
        # Rank 1 fix: never discard a winning official reading solely because a short slice (<300ms)
        # depressed mean_character_score or laughter depressed energy_coverage.
        official_beat_competitor = (
            competitor is not None
            and competitor.ctc_log_likelihood is not None
            and reading.ctc_log_likelihood >= competitor.ctc_log_likelihood
        )
        strong_win = (
            competitor is not None
            and competitor.ctc_log_likelihood is not None
            and (reading.ctc_log_likelihood - competitor.ctc_log_likelihood) >= 2.0
        )
        if not has_valid_span:
            # Allow 1-to-1 micro-window timing inheritance only when non-quantity and official beat ASR
            if is_one_to_one and not quantity and official_beat_competitor and (window.end_ms - window.start_ms) <= 300:
                return True
            return False
        if not quantity:
            if strong_win:
                return True
            if official_beat_competitor and (reading.mean_character_score >= 0.05 or (window.end_ms - window.start_ms) <= 300):
                return True
            if reading.mean_character_score >= 0.15 and reading.energy_coverage >= 0.25:
                return True
            return False
        if not (reading.mean_character_score >= 0.15 and reading.energy_coverage >= 0.25):
            return False
        indices = TranscriptFusionService._different_word_indices(readings[0], readings[1])
        evidence = reading.word_evidence
        if len(evidence) != len(readings[1].split()):
            return False
        magnitudes = [index for index in indices if evidence[index].text in {
            "thousand", "million", "billion", "trillion",
        }]
        if magnitudes:
            return max(evidence[index].score for index in magnitudes) >= 0.30
        return bool(indices) and all(evidence[index].score >= 0.30 for index in indices)

    @staticmethod
    def _different_word_indices(other: str, selected: str) -> tuple[int, ...]:
        return tuple(index for kind, _, _, start, end in SequenceMatcher(
            None, other.casefold().split(), selected.casefold().split(), autojunk=False,
        ).get_opcodes() if kind != "equal" for index in range(start, end))

    @staticmethod
    def _asr_refutes_official(
        results: tuple[_ScoredDifference, ...], window: _DifferenceWindow, quantity: bool,
    ) -> bool:
        asr = results[0].asr
        readings = results[0].readings
        selected = TranscriptFusionService._different_word_indices(readings[1], readings[0])
        evidence = asr.word_evidence
        floor = 3.0 if quantity else 1.5
        return (
            bool(selected) and len(evidence) == len(readings[0].split())
            and TranscriptFusionService._publication_evidence(asr, window, readings[::-1], quantity)
            and all(evidence[index].score >= 0.28 for index in selected)
            and asr.energy_coverage + 0.10 >= results[0].official.energy_coverage
            and all(item.asr.ctc_log_likelihood is not None and item.official.ctc_log_likelihood is not None
                    and item.asr.ctc_log_likelihood - item.official.ctc_log_likelihood >= floor for item in results)
        )

    def _omit_asr_only(
        self,
        asset_id: AssetId,
        audio_path: str,
        words: tuple[AlignedAsrWord, ...],
        window: _DifferenceWindow,
        context: _DifferenceContext,
        config: OfficialAlignmentConfig,
    ) -> ContextualComparison | None:
        retained = " ".join(fusion_candidate_text(word.text) for word in words)
        result = self._compare_context(asset_id, audio_path, words, (), window, context, ((retained, ""),), config)
        if result is None:
            return None
        with_extra = result.asr_context.ctc_log_likelihood
        without_extra = result.official_context.ctc_log_likelihood
        evidence = result.asr_context_difference
        ctx_margin = (without_extra - with_extra) if (with_extra is not None and without_extra is not None) else None
        local_margin = (
            (result.official.ctc_log_likelihood - result.asr.ctc_log_likelihood)
            if (result.asr.ctc_log_likelihood is not None and result.official.ctc_log_likelihood is not None)
            else None
        )
        # Rank 1 (arbiter=OFF) fix: unlock 6-lock deadlock when contextual omission evidence is overwhelming
        strict_omit = (
            ctx_margin is not None and ctx_margin >= 6.0
            and not result.context_refined_for_official
            and local_margin is not None and local_margin >= 4.0
            and bool(evidence) and all(word.score < 0.12 for word in evidence)
            and result.official_context.mean_character_score >= 0.45
        )
        overwhelming_omit = (
            ctx_margin is not None and ctx_margin >= 12.0
            and local_margin is not None and local_margin >= 2.0
            and bool(evidence) and all(word.score < 0.50 for word in evidence)
            and result.official_context.mean_character_score >= 0.35
        )
        omit = strict_omit or overwhelming_omit
        reason = (
            "complete context supports omission and extra words lack independent speech evidence" if omit
            else "complete context does not justify removing the timed ASR words"
        )
        self._emit(
            asset_id, EventCode.FUSION_ASR_ONLY_EXCLUDED if omit else EventCode.FUSION_ACOUSTIC_COMPARISON,
            EventSeverity.INFO, action="omit_asr_only_words" if omit else "retain_weak_asr_words",
            reason=reason, related_ids=self._difference_ids(words, (), window), source_text=retained,
            start_ms=context.start_ms, end_ms=context.end_ms,
        )
        return result if omit else None

    @staticmethod
    def _difference_ids(
        words: tuple[AlignedAsrWord, ...], tokens: tuple[OfficialTranscriptToken, ...], window: _DifferenceWindow,
    ) -> dict[str, str]:
        return {"asr_word_ids": ",".join(word.id for word in words) or "none",
                "official_word_ids": ",".join(token.id for token in tokens) or "none",
                "left_anchor_id": window.left_id or "none", "right_anchor_id": window.right_id or "none"}

    def _score_windows(
        self,
        asset_id: AssetId,
        audio_path: str,
        words: tuple[AlignedAsrWord, ...],
        tokens: tuple[OfficialTranscriptToken, ...],
        pairs: tuple[tuple[str, str], ...],
        window: _DifferenceWindow,
        config: OfficialAlignmentConfig,
    ) -> tuple[_ScoredDifference, ...]:
        start, end = window.start_ms, window.end_ms
        if start >= end:
            return ()
        windows = [(start, end)]
        if end - start > 120:
            windows.extend(((start + 40, end), (start, end - 40)))
            if window.can_extend_left and start >= 40:
                windows.append((start - 40, end))
            if window.can_extend_right:
                windows.append((start, end + 40))
        originals = tuple(dict.fromkeys(left for left, _ in pairs))
        candidates = tuple(dict.fromkeys(right for _, right in pairs))
        readings = (*originals, *candidates)
        ids = self._difference_ids(words, tokens, window)
        results = []

        def strongest(texts, evidence):
            return max(zip(texts, evidence, strict=True), key=lambda item: (
                item[1].ctc_log_likelihood if item[1].ctc_log_likelihood is not None else float("-inf")
            ))

        for first, last in windows:
            try:
                evidence = self.official_aligner.score_candidates(audio_path, first, last, readings, config)
                asr_text, baseline = strongest(originals, evidence[:len(originals)])
                official_text, official = strongest(candidates, evidence[len(originals):])
            except (RuntimeError, ValueError) as error:
                self._emit(
                    asset_id, EventCode.FUSION_ACOUSTIC_COMPARISON, EventSeverity.INFO,
                    action="score_fixed_window", reason=str(error), related_ids=ids,
                    start_ms=first, end_ms=last, source_text=readings[0] or None, result_text=readings[-1] or None,
                )
                return ()
            results.append(_ScoredDifference(baseline, official, (asr_text, official_text)))
            for action, text, evidence in (
                ("score_asr_reading", asr_text, baseline), ("score_official_reading", official_text, official),
            ):
                self._emit(
                    asset_id, EventCode.FUSION_ACOUSTIC_COMPARISON, EventSeverity.INFO,
                    action=action, reason="CTC likelihood and local path evidence", related_ids=ids,
                    start_ms=first, end_ms=last, source_text=text or None,
                    details={
                        "ctc_log_likelihood": evidence.ctc_log_likelihood,
                        "candidate_start_ms": evidence.start_ms, "candidate_end_ms": evidence.end_ms,
                        "candidate_mean_character_score": evidence.mean_character_score,
                        "candidate_weakest_two_mean": evidence.weakest_two_mean,
                        "candidate_energy_coverage": evidence.energy_coverage,
                        "candidate_longest_weak_character_run": evidence.longest_weak_character_run,
                        "candidate_word_scores": "; ".join(
                            f"{word.text} {word.start_ms}-{word.end_ms} {word.score:.3f}" for word in evidence.word_evidence
                        ),
                    },
                )
        return tuple(results)

    @staticmethod
    def _timed_word_from_plan(
        words: list[TimedWordDTO],
        plan: _MappingPlan,
        asr: tuple[AlignedAsrWord, ...],
        official: tuple[OfficialTranscriptToken, ...],
    ) -> TimedWordDTO:
        asr_words = tuple(asr[index] for index in plan.asr_indices)
        official_words = tuple(official[index] for index in plan.official_indices)
        if plan.match_type is MatchType.ASR_ONLY:
            text = asr_words[0].text
            text_source = TextSource.ASR
        else:
            text = plan.money_text or official_surface_text(official_words)
            text_source = TextSource.OFFICIAL_TRANSCRIPT
        timing_source = (
            TimingSource.MERGED_ACOUSTIC_ALIGNMENT
            if plan.match_type in {MatchType.MANY_TO_ONE, MatchType.MANY_TO_MANY}
            else aligned_timing_source(asr_words[0].timing_source)
        )
        return TimedWordDTO(
            id=f"w{len(words) + 1}",
            text=text,
            start_ms=asr_words[0].start_ms,
            end_ms=asr_words[-1].end_ms,
            asr_word_ids=tuple(word.id for word in asr_words),
            official_token_ids=tuple(token.id for token in official_words),
            match_type=plan.match_type,
            text_source=text_source,
            timing_source=timing_source,
        )

    def _emit_plan_event(
        self,
        asset_id: AssetId,
        word: TimedWordDTO,
        plan: _MappingPlan,
        asr: tuple[AlignedAsrWord, ...],
        official: tuple[OfficialTranscriptToken, ...],
        *,
        warn_asr_only: bool,
    ) -> None:
        source_text = " ".join(asr[index].text for index in plan.asr_indices)
        result_text = word.text
        event = {
            MatchType.EXACT: (
                EventCode.FUSION_EXACT_MATCHED,
                EventSeverity.DEBUG,
                "keep_exact_official_surface",
                "ASR and official surfaces match exactly",
            ),
            MatchType.NORMALIZED_EXACT: (
                EventCode.FUSION_SURFACE_ADJUSTED,
                EventSeverity.INFO,
                "apply_official_surface",
                "ASR and official text match after versioned normalization",
            ),
            MatchType.SUBSTITUTION: (
                EventCode.FUSION_TEXT_REPLACED,
                EventSeverity.INFO,
                "replace_asr_surface",
                "bounded bilateral anchors support official spelling",
            ),
            MatchType.ONE_TO_MANY: (
                EventCode.FUSION_ONE_TO_MANY_COLLAPSED,
                EventSeverity.INFO,
                "collapse_official_words",
                "normalized lexical units prove one-to-many equivalence",
            ),
            MatchType.MANY_TO_ONE: (
                EventCode.FUSION_MANY_TO_ONE_COLLAPSED,
                EventSeverity.INFO,
                "merge_asr_words",
                "normalized lexical units prove many-to-one equivalence",
            ),
            MatchType.MANY_TO_MANY: (
                EventCode.FUSION_MANY_TO_MANY_COLLAPSED,
                EventSeverity.INFO,
                "merge_equivalent_money_spans",
                "complete amounts share the same value and currency",
            ),
            MatchType.ASR_ONLY: (
                EventCode.FUSION_ASR_ONLY_RETAINED,
                EventSeverity.WARNING if warn_asr_only else EventSeverity.DEBUG,
                "retain_acoustically_aligned_asr_word",
                "official transcript has no mapped spoken token",
            ),
        }[plan.match_type]
        self._emit_mapping(
            asset_id,
            event[0],
            event[1],
            word,
            source_text=source_text,
            result_text=result_text,
            action=event[2],
            reason=event[3],
        )

    def _emit_cached_summary(
        self,
        asset_id: AssetId,
        aligned: AlignedAsrArtifact,
        artifact: TranscriptFusionArtifact,
    ) -> None:
        asr_by_id = {word.id: word for word in aligned.words}
        official_by_id = {token.id: token for token in artifact.official_tokens}
        warn_asr_only = bool(artifact.official_tokens)
        event_by_match = {
            MatchType.EXACT: (
                EventCode.FUSION_EXACT_MATCHED,
                EventSeverity.DEBUG,
            ),
            MatchType.NORMALIZED_EXACT: (
                EventCode.FUSION_SURFACE_ADJUSTED,
                EventSeverity.INFO,
            ),
            MatchType.SUBSTITUTION: (
                EventCode.FUSION_TEXT_REPLACED,
                EventSeverity.INFO,
            ),
            MatchType.ONE_TO_MANY: (
                EventCode.FUSION_ONE_TO_MANY_COLLAPSED,
                EventSeverity.INFO,
            ),
            MatchType.MANY_TO_ONE: (
                EventCode.FUSION_MANY_TO_ONE_COLLAPSED,
                EventSeverity.INFO,
            ),
            MatchType.MANY_TO_MANY: (
                EventCode.FUSION_MANY_TO_MANY_COLLAPSED,
                EventSeverity.INFO,
            ),
            MatchType.ASR_ONLY: (
                EventCode.FUSION_ASR_ONLY_RETAINED,
                EventSeverity.WARNING if warn_asr_only else EventSeverity.DEBUG,
            ),
            MatchType.OFFICIAL_ONLY: (
                EventCode.FUSION_OFFICIAL_ONLY_RECOVERED,
                EventSeverity.WARNING,
            ),
        }
        for word in artifact.words:
            code, severity = event_by_match[word.match_type]
            source_text = " ".join(
                asr_by_id[word_id].text for word_id in word.asr_word_ids
            ) or None
            self._emit_mapping(
                asset_id,
                code,
                severity,
                word,
                source_text=source_text,
                result_text=word.text,
                action="summarize_cached_mapping",
                reason="validated cached fusion mapping",
            )
        for exclusion in artifact.excluded_official:
            for token_id in exclusion.official_token_ids:
                token = official_by_id[token_id]
                self._emit(
                    asset_id,
                    EventCode.FUSION_OFFICIAL_ONLY_EXCLUDED,
                    EventSeverity.WARNING,
                    action="summarize_cached_exclusion",
                    reason=exclusion.reason,
                    related_ids={
                        "official_word_id": token.id,
                        "left_anchor_id": exclusion.left_anchor_id or "none",
                        "right_anchor_id": exclusion.right_anchor_id or "none",
                    },
                    source_text=token.text,
                )

    def _emit_mapping(
        self,
        asset_id: AssetId,
        code: EventCode,
        severity: EventSeverity,
        word: TimedWordDTO,
        *,
        source_text: str | None,
        result_text: str,
        action: str,
        reason: str,
        additional_related_ids: Mapping[str, str] | None = None,
        details: Mapping[str, str] | None = None,
    ) -> None:
        related = {"timed_word_id": word.id}
        if word.asr_word_ids:
            related["asr_word_ids"] = ",".join(word.asr_word_ids)
        if word.official_token_ids:
            related["official_word_ids"] = ",".join(word.official_token_ids)
        related.update(additional_related_ids or {})
        self._emit(
            asset_id,
            code,
            severity,
            action=action,
            reason=reason,
            related_ids=related,
            source_text=source_text,
            result_text=result_text,
            start_ms=word.start_ms,
            end_ms=word.end_ms,
            details=details,
        )

    def _validate_alignment(
        self, aligned: ForcedAlignmentResult
    ) -> tuple[AssetId, AudioVadAsrCacheManifest, CacheRecord, str]:
        try:
            manifest = AudioVadAsrCacheManifest.from_dict(
                self.artifacts.read_json(aligned.manifest_path)
            )
        except Exception as error:
            raise FusionInputValidationError(
                "transcription manifest is missing or invalid"
            ) from error
        asset_id = manifest.asset_id
        workspace = build_asset_workspace(asset_id, self.output_root)
        expected_aligned = str(
            workspace / canonical_filename(ArtifactType.ALIGNED_ASR)
        )
        expected_manifest = str(
            workspace / canonical_filename(ArtifactType.TRANSCRIPTION_MANIFEST)
        )
        audio_path = str(workspace / canonical_filename(ArtifactType.SOURCE_AUDIO))
        if (
            Path(aligned.path) != Path(expected_aligned)
            or Path(aligned.manifest_path) != Path(expected_manifest)
        ):
            raise FusionInputValidationError("alignment paths are not canonical")
        aligned_record = manifest.records.get("aligned_asr")
        audio_record = manifest.records.get("audio")
        for name, record, path in (
            ("aligned_asr", aligned_record, aligned.path),
            ("audio", audio_record, audio_path),
        ):
            if record is None or record.status != SUCCESSFUL_CACHE_STATUS:
                raise FusionInputValidationError(
                    f"successful {name} manifest record is missing"
                )
            if (
                Path(record.path) != Path(path)
                or not self.artifacts.exists(path)
                or self.artifacts.size(path) != record.size_bytes
                or self.checksum.sha256(path) != record.sha256
            ):
                raise FusionInputValidationError(
                    f"{name} manifest metadata or checksum is invalid"
                )
        try:
            persisted = AlignedAsrArtifact.from_dict(
                self.artifacts.read_json(aligned.path)
            )
        except Exception as error:
            raise FusionInputValidationError(
                "aligned ASR artifact is invalid"
            ) from error
        if persisted != aligned.artifact:
            raise FusionInputValidationError(
                "aligned ASR input does not match persisted artifact"
            )
        if (
            aligned_record.cache_key != persisted.cache_key
            or persisted.audio_sha256 != audio_record.sha256
        ):
            raise FusionInputValidationError("aligned ASR checksum chain is invalid")
        return asset_id, manifest, aligned_record, audio_path

    def _validate_official(
        self,
        official: OfficialTranscriptInput,
        expected_path: str,
    ) -> str:
        if Path(official.path) != Path(expected_path):
            raise FusionInputValidationError("chapters path is not canonical")
        if (
            not self.artifacts.exists(official.path)
            or self.checksum.sha256(official.path) != official.sha256
        ):
            raise FusionInputValidationError("chapters checksum is invalid")
        try:
            persisted = StructuredTranscriptDTO.from_dict(
                self.artifacts.read_json(official.path)
            )
        except Exception as error:
            raise FusionInputValidationError("chapters artifact is invalid") from error
        if persisted != official.transcript:
            raise FusionInputValidationError(
                "official transcript input does not match chapters artifact"
            )
        return official.sha256

    def _validated_cache(
        self,
        manifest: AudioVadAsrCacheManifest,
        path: str,
        cache_key: str,
        aligned_sha256: str,
        chapters_sha256: str,
        aligned_words: tuple[AlignedAsrWord, ...],
    ) -> TranscriptFusionArtifact | None:
        record = manifest.records.get("transcript_fusion")
        if record is None:
            return None
        if (
            record.status != SUCCESSFUL_CACHE_STATUS
            or Path(record.path) != Path(path)
            or record.cache_key != cache_key
            or not self.artifacts.exists(path)
            or self.artifacts.size(path) != record.size_bytes
            or self.checksum.sha256(path) != record.sha256
        ):
            return None
        try:
            artifact = TranscriptFusionArtifact.from_dict(
                self.artifacts.read_json(path)
            )
            artifact.validate_asr_coverage(aligned_words)
        except Exception:
            return None
        if (
            artifact.cache_key != cache_key
            or artifact.aligned_asr_sha256 != aligned_sha256
            or artifact.chapters_sha256 != chapters_sha256
        ):
            return None
        return artifact

    def _emit(
        self,
        asset_id: AssetId,
        code: EventCode,
        severity: EventSeverity,
        *,
        action: str,
        reason: str,
        related_ids: Mapping[str, str] | None = None,
        source_text: str | None = None,
        result_text: str | None = None,
        start_ms: int | None = None,
        end_ms: int | None = None,
        details: Mapping[str, str | int | float | bool | None] | None = None,
    ) -> None:
        self.events.emit(
            TranscriptionEvent(
                asset_id=asset_id.value,
                stage=FUSION_STAGE_NAME,
                code=code,
                severity=severity,
                action=action,
                reason=reason,
                related_ids=related_ids or {},
                source_text=source_text,
                result_text=result_text,
                start_ms=start_ms,
                end_ms=end_ms,
                details=details or {},
            )
        )
