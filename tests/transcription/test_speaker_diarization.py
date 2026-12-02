from dataclasses import replace

import pytest

from archive_core.interfaces import (
    BoundarySource, BoundaryStatus, MatchType, SourceSentenceDTO, SpeakerLabelSource,
    TextSource, TimedWordDTO, TimingSource, TranscriptParagraphDTO, reconstruct_sentence_text,
)
from transcription.domain.speakers import SpeakerSegment, apply_speaker_evidence, validate_segments


def words(count):
    return tuple(
        TimedWordDTO(f"w{i + 1}", f"word{i + 1}", i * 600, i * 600 + 500,
                     (f"aw{i + 1}",), (), MatchType.ASR_ONLY, TextSource.ASR, TimingSource.ACOUSTIC_ALIGNMENT)
        for i in range(count)
    )


def sentence(i, items, *, label=None, source=None, boundary=BoundarySource.FUSED_PUNCTUATION):
    return SourceSentenceDTO(
        f"s{i}", items[0].id, items[-1].id, items[0].start_ms, items[-1].end_ms,
        reconstruct_sentence_text(items), label, TextSource.ASR, boundary, BoundaryStatus.VERIFIED, source,
    )


def test_anonymous_turn_splits_unknown_text_and_preserves_exact_word_anchors():
    timeline = words(6)
    recovered = apply_speaker_evidence(
        timeline, (sentence(1, timeline, boundary=BoundarySource.DOCUMENT_END),),
        (SpeakerSegment(0, 1700, "spk1"), SpeakerSegment(1800, 3500, "spk2")),
        (None,) * len(timeline),
    )
    assert [(s.id, s.first_word_id, s.last_word_id) for s in recovered] == [
        ("s1", "w1", "w3"), ("s2", "w4", "w6"),
    ]
    assert [s.speaker_group for s in recovered] == ["spk1", "spk2"]
    assert all(s.speaker_label is None and s.speaker_label_source is None for s in recovered)
    assert recovered[0].boundary_source is BoundarySource.SPEAKER_CHANGE
    assert recovered[1].boundary_source is BoundarySource.DOCUMENT_END
    assert [(s.start_ms, s.end_ms) for s in recovered] == [(0, 1700), (1800, 3500)]


def test_audio_does_not_split_or_demote_equal_official_speaker():
    timeline = words(8)
    original = (sentence(1, timeline[:4], label="Pat", source=SpeakerLabelSource.EXPLICIT),
                sentence(2, timeline[4:], label="Pat", source=SpeakerLabelSource.INHERITED))
    segments = (SpeakerSegment(0, 1100, "spk1"), SpeakerSegment(1200, 2300, "spk2"),
                SpeakerSegment(2400, 4700, "spk3"))
    observed = apply_speaker_evidence(timeline, original, segments, ("Pat",) * 4 + (None,) * 4)
    assert observed == (original[0], replace(original[1], speaker_group="spk3"))


@pytest.mark.parametrize("label", ["Pat", "UNIDENTIFIED VOICE", "UNKNOWN SPEAKER"])
def test_name_assignment_requires_two_unambiguous_explicit_anchor_sentences(label):
    timeline = words(8)
    source = SpeakerLabelSource.EXPLICIT
    original = (sentence(1, timeline[:3], label=label, source=source),
                sentence(2, timeline[3:6], label=label, source=source),
                sentence(3, timeline[6:]))
    segments = (SpeakerSegment(0, 4700, "spk1"),)
    observed = apply_speaker_evidence(timeline, original, segments, (label,) * 6 + (None,) * 2)
    assert observed[:2] == tuple(replace(s, speaker_group="spk1") for s in original[:2])
    assert observed[2].speaker_group == "spk1"
    assert observed[2].speaker_label == (label if label == "Pat" else None)
    assert observed[2].speaker_label_source is (SpeakerLabelSource.ACOUSTIC if label == "Pat" else None)
    only_one = apply_speaker_evidence(timeline, original, segments, (label,) * 3 + (None,) * 5)
    assert only_one[-1].speaker_label is None


def test_conflicting_acoustic_cluster_cannot_preemptively_split_unknown_sentence():
    timeline = words(10)
    source = SpeakerLabelSource.EXPLICIT
    original = (sentence(1, timeline[:3], label="Pat", source=source),
                sentence(2, timeline[3:6], label="Sam", source=source),
                sentence(3, timeline[6:]))
    segments = (SpeakerSegment(0, 4700, "spk1"), SpeakerSegment(4800, 5900, "spk2"))
    observed = apply_speaker_evidence(timeline, original, segments, ("Pat",) * 3 + ("Sam",) * 3 + (None,) * 4)
    assert observed == original


def test_overlap_and_single_short_interjection_remain_unknown():
    timeline = words(5)
    brief = replace(timeline[4], end_ms=2500)
    timeline = timeline[:4] + (brief,)
    original = (sentence(1, timeline[:4]), sentence(2, timeline[4:]))
    segments = (SpeakerSegment(0, 2300, "spk1"), SpeakerSegment(550, 700, "spk2"),
                SpeakerSegment(2400, 2500, "spk3"))
    assert apply_speaker_evidence(timeline, original, segments, (None,) * 5) == original


def test_sentence_group_round_trip_and_bad_provenance():
    source = sentence(1, words(1))
    named = replace(source, speaker_group="spk1", speaker_label="Pat", speaker_label_source=SpeakerLabelSource.ACOUSTIC)
    assert SourceSentenceDTO.from_dict(named.to_dict()) == named
    assert "speaker_group" not in source.to_dict()
    with pytest.raises(ValueError, match="requires a speaker group"):
        replace(named, speaker_group=None)
    with pytest.raises(ValueError, match="asset-local"):
        replace(source, speaker_group="spk0")
    with pytest.raises(ValueError, match="official speaker evidence"):
        TranscriptParagraphDTO("word", "Pat", speaker_label_source=SpeakerLabelSource.ACOUSTIC)


def test_local_segments_reject_invalid_extent_duplicate_or_unordered_evidence():
    first = SpeakerSegment(0, 10, "spk1")
    second = SpeakerSegment(5, 15, "spk2")
    assert validate_segments((first, second), 15) == (first, second)
    with pytest.raises(ValueError, match="beyond canonical audio"):
        validate_segments((first, second), 12)
    with pytest.raises(ValueError, match="unique and sorted"):
        validate_segments((second, first), 15)
    with pytest.raises(ValueError, match="unique and sorted"):
        validate_segments((first, first), 15)
