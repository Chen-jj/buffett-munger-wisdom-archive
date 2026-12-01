"""Evidence and policy for correcting word boundaries at VAD pauses."""

from bisect import bisect_left, bisect_right
from dataclasses import asdict, dataclass
from typing import Mapping

from .alignment import AlignedAsrWord, AlignmentTimingSource
from .audio_asr import VadRegion


@dataclass(frozen=True)
class WordBoundaryPolicy:
    version: str = "word-boundary.tail-and-relocation.v2"
    min_pause_ms: int = 400
    min_blank_probability: float = 0.90
    min_blank_fraction: float = 0.95
    max_lexical_tail_ms: int = 400
    max_anchor_distance_ms: int = 100
    min_character_probability: float = 0.05
    min_mean_character_probability: float = 0.50
    confirmation_model: str = "Systran/faster-whisper-large-v3"
    confirmation_revision: str = "edaa852ec7e145841d8ffdb056a99866b5f0a478"

    def __post_init__(self) -> None:
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("word-boundary version must be a non-empty string")
        for value in (self.min_pause_ms, self.max_lexical_tail_ms, self.max_anchor_distance_ms):
            if type(value) is not int or value <= 0:
                raise ValueError("word-boundary duration thresholds must be positive integer milliseconds")
        for value in (
            self.min_blank_probability,
            self.min_blank_fraction,
            self.min_character_probability,
            self.min_mean_character_probability,
        ):
            if isinstance(value, bool) or not isinstance(value, (float, int)) or not 0 < value <= 1:
                raise ValueError("word-boundary probability thresholds must be in (0, 1]")

    def to_dict(self) -> dict[str, str | int | float]:
        return asdict(self)


@dataclass(frozen=True)
class VadPause:
    left: VadRegion
    right: VadRegion


@dataclass(frozen=True)
class WordCharacterEvidence:
    start_ms: int
    end_ms: int
    probabilities: tuple[float, ...]


@dataclass(frozen=True)
class SegmentFrameEvidence:
    frame_starts_ms: tuple[int, ...]
    blank_probabilities: tuple[float, ...]
    words: Mapping[str, WordCharacterEvidence]


@dataclass(frozen=True)
class WordBoundaryDecision:
    word_id: str
    pause: VadPause
    reason: str
    accepted: bool = False
    frame_count: int = 0
    blank_frame_count: int = 0
    candidate_start_ms: int | None = None
    candidate_end_ms: int | None = None


def overlapping_word_pauses(
    words: tuple[AlignedAsrWord, ...],
    regions: tuple[VadRegion, ...],
    policy: WordBoundaryPolicy,
) -> tuple[tuple[int, VadPause], ...]:
    pauses = tuple(
        VadPause(left, right)
        for left, right in zip(regions, regions[1:])
        if right.start_ms - left.end_ms >= policy.min_pause_ms
    )
    pause_ends = tuple(pause.right.start_ms for pause in pauses)
    matches = []
    for index, word in enumerate(words):
        if word.timing_source is not AlignmentTimingSource.ACOUSTIC_ALIGNMENT:
            continue
        position = bisect_right(pause_ends, word.start_ms)
        while position < len(pauses) and pauses[position].left.end_ms < word.end_ms:
            pause = pauses[position]
            overlap_ms = min(word.end_ms, pause.right.start_ms) - max(word.start_ms, pause.left.end_ms)
            if overlap_ms >= policy.min_pause_ms:
                matches.append((index, pause))
            position += 1
    return tuple(matches)


def evaluate_trailing_pause(
    word: AlignedAsrWord,
    following: AlignedAsrWord | None,
    pause: VadPause,
    evidence: SegmentFrameEvidence,
    policy: WordBoundaryPolicy,
) -> WordBoundaryDecision:
    pause_start_ms, pause_end_ms = pause.left.end_ms, pause.right.start_ms
    start = bisect_left(evidence.frame_starts_ms, max(pause_start_ms, word.start_ms))
    end = bisect_left(evidence.frame_starts_ms, min(pause_end_ms, word.end_ms))
    frame_count = end - start
    blank_count = sum(
        probability >= policy.min_blank_probability
        for probability in evidence.blank_probabilities[start:end]
    )
    lexical = evidence.words.get(word.id)
    anchor = evidence.words.get(following.id) if following is not None else None
    reason = "ctc_and_vad_support_trailing_pause"
    if not word.start_ms < pause_start_ms < word.end_ms <= pause_end_ms:
        reason = "word_boundary_is_outside_pause"
    elif lexical is None or anchor is None:
        reason = "missing_word_or_anchor_character_evidence"
    elif not (
        lexical.probabilities[-1] >= policy.min_character_probability
        and anchor.probabilities[0] >= policy.min_character_probability
        and sum(lexical.probabilities) / len(lexical.probabilities) >= policy.min_mean_character_probability
        and sum(anchor.probabilities) / len(anchor.probabilities) >= policy.min_mean_character_probability
    ):
        reason = "weak_word_or_anchor_character_evidence"
    elif not (
        pause.left.start_ms <= lexical.start_ms < lexical.end_ms <= pause_start_ms
        and pause_start_ms - lexical.end_ms <= policy.max_lexical_tail_ms
        and abs(anchor.start_ms - pause_end_ms) <= policy.max_anchor_distance_ms
    ):
        reason = "character_evidence_does_not_support_pause_edges"
    elif frame_count == 0 or blank_count / frame_count < policy.min_blank_fraction:
        reason = "non_blank_frames_in_pause"
    return WordBoundaryDecision(
        word_id=word.id,
        pause=pause,
        reason=reason,
        accepted=reason == "ctc_and_vad_support_trailing_pause",
        frame_count=frame_count,
        blank_frame_count=blank_count,
    )
