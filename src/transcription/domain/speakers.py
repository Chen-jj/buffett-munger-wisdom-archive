"""Asset-local speaker evidence on the canonical source time axis."""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
import re
from typing import Sequence

from archive_core.interfaces import (
    BoundarySource, BoundaryStatus, SourceSentenceDTO, SpeakerLabelSource,
    TextSource, TimedWordDTO, TimingSource, reconstruct_sentence_text,
)

SPEAKER_EVIDENCE_SCHEMA = "transcription.speaker-diarization.v1"
SPEAKER_PROJECTION_VERSION = "speaker-exclusive-duration.v1"
_GROUP_ID = re.compile(r"spk[1-9][0-9]*")
_TIMED_SPEECH = {TimingSource.ACOUSTIC_ALIGNMENT, TimingSource.MERGED_ACOUSTIC_ALIGNMENT}


@dataclass(frozen=True, order=True)
class SpeakerSegment:
    start_ms: int
    end_ms: int
    group: str

    def __post_init__(self) -> None:
        if (type(self.start_ms) is not int or type(self.end_ms) is not int
                or not 0 <= self.start_ms < self.end_ms):
            raise ValueError("speaker segment requires a positive integer time range")
        if not isinstance(self.group, str) or _GROUP_ID.fullmatch(self.group) is None:
            raise ValueError("speaker segment requires an asset-local group ID")


def validate_segments(segments: Sequence[SpeakerSegment], duration_ms: int) -> tuple[SpeakerSegment, ...]:
    result = tuple(segments)
    if type(duration_ms) is not int or duration_ms <= 0:
        raise ValueError("speaker evidence requires a positive audio duration")
    if any(not isinstance(row, SpeakerSegment) or row.end_ms > duration_ms for row in result):
        raise ValueError("speaker segment extends beyond canonical audio")
    if tuple(sorted(set(result))) != result:
        raise ValueError("speaker segments must be unique and sorted")
    return result


def sentence_text_source(words: Sequence[TimedWordDTO]) -> TextSource:
    sources = {word.text_source for word in words}
    return next(iter(sources)) if len(sources) == 1 else TextSource.MIXED


@dataclass(frozen=True)
class _WordSpeaker:
    group: str | None = None
    covered_ms: int = 0
    overlapping: bool = False


def _project_words(
    words: Sequence[TimedWordDTO], segments: Sequence[SpeakerSegment],
) -> tuple[_WordSpeaker, ...]:
    position = 0
    active: list[SpeakerSegment] = []
    result = []
    for word in words:
        active = [segment for segment in active if segment.end_ms > word.start_ms]
        while position < len(segments) and segments[position].start_ms < word.end_ms:
            segment = segments[position]
            if segment.end_ms > word.start_ms:
                active.append(segment)
            position += 1
        groups = {segment.group for segment in active}
        if len(groups) > 1:
            result.append(_WordSpeaker(overlapping=True))
        elif not active or word.timing_source not in _TIMED_SPEECH:
            result.append(_WordSpeaker())
        else:
            covered = max(
                min(word.end_ms, segment.end_ms) - max(word.start_ms, segment.start_ms)
                for segment in active
            )
            duration = word.end_ms - word.start_ms
            result.append(_WordSpeaker(active[0].group, covered) if 5 * covered >= 4 * duration else _WordSpeaker())
    return tuple(result)


def _group_for_sentence(
    words: Sequence[TimedWordDTO], evidence: Sequence[_WordSpeaker],
) -> str | None:
    groups = {row.group for row in evidence if row.group is not None}
    if len(groups) != 1 or any(row.overlapping for row in evidence):
        return None
    covered = sum(row.covered_ms for row in evidence)
    duration = sum(word.end_ms - word.start_ms for word in words)
    return next(iter(groups)) if covered >= 200 and 5 * covered >= 4 * duration else None


def _split_unknown_sentences(words, sentences, evidence, offsets):
    revised = []
    for sentence in sentences:
        first, last = offsets[sentence.first_word_id], offsets[sentence.last_word_id] + 1
        cuts = []
        if sentence.speaker_label is None:
            for cut in range(first + 2, last - 1):
                left_a, left_b, right_a, right_b = evidence[cut - 2:cut + 2]
                if (left_a.group == left_b.group and right_a.group == right_b.group
                        and left_b.group and right_a.group and left_b.group != right_a.group
                        and left_a.covered_ms + left_b.covered_ms >= 200
                        and right_a.covered_ms + right_b.covered_ms >= 200):
                    cuts.append(cut)
        begin = first
        for stop in (*cuts, last):
            selected = words[begin:stop]
            change = stop != last
            revised.append(replace(
                sentence,
                id=f"s{len(revised) + 1}",
                first_word_id=selected[0].id,
                last_word_id=selected[-1].id,
                start_ms=selected[0].start_ms,
                end_ms=selected[-1].end_ms,
                text=reconstruct_sentence_text(selected),
                text_source=sentence_text_source(selected),
                speaker_group=_group_for_sentence(selected, evidence[begin:stop]),
                boundary_source=BoundarySource.SPEAKER_CHANGE if change else sentence.boundary_source,
                boundary_status=BoundaryStatus.VERIFIED if change else sentence.boundary_status,
            ))
            begin = stop
    return revised


def _is_named(label: str | None) -> bool:
    if label is None:
        return False
    normalized = label.strip().casefold()
    return not normalized.startswith("unidentified") and normalized not in {"unknown", "unknown speaker", "unknown voice"}


def _trusted_names(words, sentences, evidence, offsets, explicit_names):
    names_seen: dict[str, set[str]] = defaultdict(set)
    support_ms: Counter[str] = Counter()
    explicit_sentences: Counter[str] = Counter()
    for sentence in sentences:
        label = sentence.speaker_label
        if not _is_named(label):
            continue
        first, last = offsets[sentence.first_word_id], offsets[sentence.last_word_id] + 1
        group = _group_for_sentence(words[first:last], evidence[first:last])
        if group is None:
            continue
        names_seen[group].add(label)
        supported = sum(evidence[i].covered_ms for i in range(first, last) if explicit_names[i] == label)
        if supported >= 500:
            support_ms[group] += supported
            explicit_sentences[group] += 1
    return {
        group: next(iter(labels))
        for group, labels in names_seen.items()
        if len(labels) == 1 and support_ms[group] >= 3000 and explicit_sentences[group] >= 2
    }, {group for group, labels in names_seen.items() if len(labels) > 1}


def apply_speaker_evidence(
    words: Sequence[TimedWordDTO],
    sentences: Sequence[SourceSentenceDTO],
    segments: Sequence[SpeakerSegment],
    explicit_names: Sequence[str | None],
) -> tuple[SourceSentenceDTO, ...]:
    """Use exclusive acoustic coverage on unknown speech and retain official provenance."""
    if not segments:
        return tuple(sentences)
    evidence = _project_words(words, segments)
    offsets = {word.id: i for i, word in enumerate(words)}
    names, conflicting = _trusted_names(words, sentences, evidence, offsets, explicit_names)
    reliable = tuple(_WordSpeaker() if row.group in conflicting else row for row in evidence)
    revised = _split_unknown_sentences(words, sentences, reliable, offsets)
    for i, sentence in enumerate(revised):
        group = sentence.speaker_group
        if group is None:
            continue
        if sentence.speaker_label is None and group in names:
            revised[i] = replace(
                sentence, speaker_label=names[group], speaker_label_source=SpeakerLabelSource.ACOUSTIC,
            )
    for index, (left, right) in enumerate(zip(revised, revised[1:])):
        originally_unknown = any(s.speaker_label is None or s.speaker_label_source is SpeakerLabelSource.ACOUSTIC
                                 for s in (left, right))
        same_name = left.speaker_label is not None and left.speaker_label == right.speaker_label
        if (originally_unknown and not same_name and left.speaker_group and right.speaker_group
                and left.speaker_group != right.speaker_group
                and left.boundary_source is BoundarySource.FUSED_PUNCTUATION):
            revised[index] = replace(left, boundary_source=BoundarySource.SPEAKER_CHANGE)
    return tuple(revised)
