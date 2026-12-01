"""Transient character and blank evidence from a WhisperX segment window."""

import re
from typing import Any, Mapping

from transcription.domain import AlignedAsrWord, AlignmentTimingSource, RawAsrSegment
from transcription.domain.word_boundaries import SegmentFrameEvidence, WordCharacterEvidence


def replay_word_boundary_evidence(
    segment: RawAsrSegment,
    words: tuple[AlignedAsrWord, ...],
    log_probabilities: Any,
    dictionary: Mapping[str, int],
) -> SegmentFrameEvidence:
    import torch
    from whisperx.alignment import backtrack, get_trellis, merge_repeats

    blank = dictionary.get("<pad>", dictionary.get("[pad]", 0))
    transcript = segment.text.strip().lower().replace(" ", "|")
    frame_count, label_count = log_probabilities.shape
    if frame_count < len(transcript) or "|" not in dictionary:
        return SegmentFrameEvidence((), (), {})

    scores = log_probabilities
    if any(character not in dictionary for character in transcript):
        non_blank = torch.arange(label_count) != blank
        wildcard = scores[:, non_blank].max(dim=1, keepdim=True).values
        scores = torch.cat((scores, wildcard), dim=1)
    labels = [dictionary.get(character, label_count) for character in transcript]
    path = backtrack(get_trellis(scores, labels, blank), scores, labels, blank)
    if path is None:
        return SegmentFrameEvidence((), (), {})

    start_seconds, end_seconds = segment.start_ms / 1000, segment.end_ms / 1000
    ratio = (end_seconds - start_seconds) / frame_count
    frame_starts = tuple(
        round(round(start_seconds + ratio * frame, 3) * 1000)
        for frame in range(frame_count + 1)
    )
    character_spans = merge_repeats(path, transcript)
    word_ids = {
        (word.text.lower(), word.start_ms, word.end_ms): word.id for word in words
        if word.timing_source is AlignmentTimingSource.ACOUSTIC_ALIGNMENT
    }
    evidence = {}
    for match in re.finditer(r"[^|]+", transcript):
        first, end = match.span()
        # Project only directly matched provider words. Neither compound
        # subdivisions nor lexical OOV wildcards carry independent evidence.
        key = (
            match.group(),
            frame_starts[character_spans[first].start],
            frame_starts[character_spans[end - 1].end],
        )
        word_id = word_ids.get(key)
        lexical = tuple(
            index for index in range(first, end) if transcript[index].isalnum()
        )
        if word_id is None or not lexical or any(
            transcript[index] not in dictionary for index in lexical
        ):
            continue
        first_frame = character_spans[lexical[0]].start
        last_frame = character_spans[lexical[-1]].start
        evidence[word_id] = WordCharacterEvidence(
            start_ms=frame_starts[first_frame],
            end_ms=frame_starts[last_frame + 1],
            probabilities=tuple(
                float(log_probabilities[character_spans[index].start, labels[index]].exp())
                for index in lexical
            ),
        )

    return SegmentFrameEvidence(
        frame_starts_ms=frame_starts[:-1],
        blank_probabilities=tuple(log_probabilities[:, blank].exp().tolist()),
        words=evidence,
    )
