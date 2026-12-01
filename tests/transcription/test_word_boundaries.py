from dataclasses import replace

import pytest

from transcription.domain import (
    AlignedAsrWord, AlignmentTimingSource, ForcedAlignmentConfig, InterpolationPolicy,
    RawAsrSegment, VadRegion,
)
from transcription.domain.fusion_acoustics import AcousticCandidateEvidence, AcousticWordEvidence
from transcription.domain.word_boundaries import (
    SegmentFrameEvidence,
    VadPause,
    WordBoundaryDecision,
    WordBoundaryPolicy,
    WordCharacterEvidence,
    evaluate_trailing_pause,
    overlapping_word_pauses,
)
from transcription.infrastructure.audio_asr import WhisperXForcedAligner, _has_unique_local_reading


def test_tail_refinement_requires_agreeing_pause_and_lexical_evidence():
    pause = VadPause(VadRegion("vr1", 100, 800), VadRegion("vr2", 2000, 2600))
    target = AlignedAsrWord("aw1", "rw1", "seg1", "years.", 500, 1980, 0.98,
                            AlignmentTimingSource.ACOUSTIC_ALIGNMENT)
    anchor = AlignedAsrWord("aw2", "rw2", "seg1", "Mr.", 2000, 2160, 0.8,
                            AlignmentTimingSource.ACOUSTIC_ALIGNMENT)
    frame_starts = tuple(range(800, 1980, 20))
    evidence = SegmentFrameEvidence(
        frame_starts,
        (0.99,) * len(frame_starts),
        {"aw1": WordCharacterEvidence(500, 630, (0.96,) * 5),
         "aw2": WordCharacterEvidence(2010, 2110, (0.88, 0.91))},
    )
    policy = WordBoundaryPolicy()

    assert overlapping_word_pauses((target, anchor), (pause.left, pause.right), policy) == ((0, pause),)
    decision = evaluate_trailing_pause(target, anchor, pause, evidence, policy)
    assert decision.accepted
    assert (decision.frame_count, decision.blank_frame_count) == (59, 59)
    assert not evaluate_trailing_pause(replace(target, end_ms=2050), anchor, pause, evidence, policy).accepted
    assert not evaluate_trailing_pause(
        target, anchor, pause, replace(evidence, blank_probabilities=(0.01,) * len(frame_starts)), policy
    ).accepted


@pytest.mark.parametrize(
    "lexical",
    [
        WordCharacterEvidence(580, 720, (0.0001,) * 5),
        WordCharacterEvidence(580, 940, (0.98,) * 5),
        WordCharacterEvidence(250, 300, (0.98,) * 5),
    ],
    ids=("forced-unspoken-letters", "speech-through-gap", "stale-boundary"),
)
def test_uncertain_or_continued_speech_retains_original_boundary(lexical):
    pause = VadPause(VadRegion("vr1", 100, 800), VadRegion("vr2", 2000, 2600))
    target = AlignedAsrWord("aw1", "rw1", "seg1", "right.", 250, 1980, 0.98,
                            AlignmentTimingSource.ACOUSTIC_ALIGNMENT)
    anchor = AlignedAsrWord("aw2", "rw2", "seg1", "this", 2000, 2160, 0.8,
                            AlignmentTimingSource.ACOUSTIC_ALIGNMENT)
    evidence = SegmentFrameEvidence(
        tuple(range(800, 1980, 20)), (0.99,) * 59,
        {"aw1": lexical, "aw2": WordCharacterEvidence(2010, 2110, (0.88, 0.91))},
    )
    assert not evaluate_trailing_pause(target, anchor, pause, evidence, WordBoundaryPolicy()).accepted


@pytest.mark.parametrize("confirmation", [True, False])
def test_local_relocation_moves_the_group_without_changing_its_anchor(monkeypatch, confirmation):
    words = tuple(
        AlignedAsrWord(f"aw{i}", f"rw{i}", "seg1", text, start, end, 0.5,
                       AlignmentTimingSource.ACOUSTIC_ALIGNMENT)
        for i, (text, start, end) in enumerate([
            ("Zoom.", 0, 160), ("All", 180, 240), ("right.", 260, 2000),
            ("This", 2280, 2440), ("next", 2460, 2660), ("question", 2680, 2900),
        ], 1)
    )
    evidence = SegmentFrameEvidence((), (), {
        word.id: WordCharacterEvidence(
            word.start_ms, min(word.end_ms, word.start_ms + 100),
            (0.001,) if word.id in {"aw2", "aw3"} else (0.9,),
        )
        for word in words
    })
    pause = VadPause(VadRegion("vr1", 0, 700), VadRegion("vr2", 2000, 3000))
    adapter = WhisperXForcedAligner(whisperx_version="3.8.5")
    scored_words = (
        AcousticWordEvidence("all", 2040, 2120, 0.35),
        AcousticWordEvidence("right", 2140, 2260, 0.42),
        *(AcousticWordEvidence(word.text.lower(), word.start_ms, word.end_ms, 0.9) for word in words[3:]),
    )
    monkeypatch.setattr(adapter, "_score_boundary_window", lambda *_: AcousticCandidateEvidence(-10, word_evidence=scored_words))
    monkeypatch.setattr(adapter, "_confirm_local_order", lambda *_: confirmation)
    config = ForcedAlignmentConfig("model", "revision", "cpu", InterpolationPolicy(version="v1"))
    segment = RawAsrSegment("seg1", "Zoom. All right. This next question", 0, 3200)
    changes = adapter._relocate_after_pause("audio.wav", segment, words, 2, pause, evidence, config)
    if confirmation:
        assert changes == (
            (1, replace(words[1], start_ms=2040, end_ms=2120)),
            (2, replace(words[2], start_ms=2140, end_ms=2260)),
        )
    else:
        assert changes == ()


def test_local_confirmation_requires_a_unique_reading_with_context():
    reading = ("all", "right", "this", "question")
    assert _has_unique_local_reading(("alright", "this", "question"), reading)
    assert not _has_unique_local_reading(("this", "question"), reading)
    assert not _has_unique_local_reading(reading * 2, reading)


def test_tail_that_crosses_vad_edge_requires_local_agreement(monkeypatch):
    pause = VadPause(VadRegion("vr1", 300, 800), VadRegion("vr2", 1900, 2500))
    target = AlignedAsrWord("aw1", "rw1", "seg1", "the", 500, 1980, 0.95,
                            AlignmentTimingSource.ACOUSTIC_ALIGNMENT)
    anchor = AlignedAsrWord("aw2", "rw2", "seg1", "capacity", 2075, 2300, 0.95,
                            AlignmentTimingSource.ACOUSTIC_ALIGNMENT)
    evidence = SegmentFrameEvidence(
        tuple(range(800, 1900, 20)), (0.99,) * 55,
        {"aw1": WordCharacterEvidence(500, 630, (0.96,) * 3),
         "aw2": WordCharacterEvidence(2075, 2180, (0.95,) * 8)},
    )
    adapter = WhisperXForcedAligner(whisperx_version="3.8.5")
    segment = RawAsrSegment("seg1", "the capacity", 460, 2500)
    config = ForcedAlignmentConfig("model", "revision", "cpu", InterpolationPolicy(version="v1"))
    decision = WordBoundaryDecision(target.id, pause, "word_boundary_is_outside_pause")
    attempts = []

    def score(_, start, end, reading, config):
        attempts.append((start, end))
        assert reading == ("the",)
        local = AcousticWordEvidence("the", 504, 618, 0.4)
        return AcousticCandidateEvidence(-10, word_evidence=(local,))

    monkeypatch.setattr(adapter, "_score_boundary_window", score)
    assert adapter._confirm_tail_before_pause("audio.wav", segment, (target, anchor), 0, decision, evidence, config) == replace(target, end_ms=800)
    assert attempts == [(500, 800), (460, 1000)]


@pytest.mark.parametrize(
    ("window_ends", "left_text", "right_text", "expected_end"),
    [
        ((680, 690, 700), "the next slide uh", "1861", 700),
        ((680, 760, 800), "the next slide uh", "1861", None),
        ((680, 690, 700), "the next, uh", "1861", None),
        ((680, 690, 700), "the next slide uh", "slide 1861", None),
        ((680, 690, 700), "the next slide uh", "", None),
    ],
)
def test_word_end_before_a_fully_spanned_pause_needs_evidence_on_both_sides(
    monkeypatch, window_ends, left_text, right_text, expected_end,
):
    words = tuple(
        AlignedAsrWord(f"aw{i}", f"rw{i}", "seg1", text, start, end, 0.9,
                       AlignmentTimingSource.ACOUSTIC_ALIGNMENT)
        for i, (text, start, end) in enumerate([("next", 300, 480), ("slide,", 500, 5000), ("1861,", 5070, 5280)], 1)
    )
    pause = VadPause(VadRegion("vr1", 0, 1000), VadRegion("vr2", 4000, 6000))
    decision = WordBoundaryDecision("aw2", pause, "word_boundary_is_outside_pause", frame_count=150, blank_frame_count=150)
    adapter = WhisperXForcedAligner(whisperx_version="3.8.5")
    segment = RawAsrSegment("seg1", "next slide, 1861,", 0, 6000)
    config = ForcedAlignmentConfig("model", "revision", "cpu", InterpolationPolicy(version="v1"))
    ends = iter(window_ends)

    def score(_, start, end, reading, config):
        assert reading == ("next", "slide")
        return AcousticCandidateEvidence(-10, word_evidence=(
            AcousticWordEvidence("next", 300, 480, 0.9),
            AcousticWordEvidence("slide", 500, next(ends), 0.4),
        ))

    monkeypatch.setattr(adapter, "_score_boundary_window", score)
    monkeypatch.setattr(adapter, "_read_local_transcript", lambda _, start, end: left_text if start < 1000 else right_text)
    result = adapter._recover_word_end_before_pause("audio.wav", segment, words, 1, decision, config)
    assert result == (replace(words[1], end_ms=expected_end) if expected_end is not None else None)
