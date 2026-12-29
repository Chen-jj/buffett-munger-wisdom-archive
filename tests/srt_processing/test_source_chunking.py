from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from archive_core.interfaces.transcription import (
    SourceAlignmentDTO, SourceSentenceDTO, SourceSectionDTO, TimedWordDTO,
    MatchType, TextSource, TimingSource, BoundarySource, BoundaryStatus, SpeakerLabelSource,
    reconstruct_sentence_text,
)
from archive_core.interfaces.bilingual import MediaBoundaryDTO, ProtectedSpanDTO
from srt_processing.application.source_chunking import chunking_report
from srt_processing.domain import chunking
from srt_processing.domain.chunking import (
    build_source_chunks, SyntaxAnalysis, SyntaxBoundary, SyntaxSpan,
    evaluate_partition, _split_sentence, _PartitionScorer, _ordinary_grade, _resplit_short_chunks,
    _structural_level,
)
from srt_processing.domain.chunking_policy import SCORE_FIELDS, chunking_policy
from srt_processing.infrastructure.stanza_chunking import analyze_stanza_sentence


class Analyzer:
    identity = {"engine": "fake-syntax"}

    def __init__(self, protections=(), scores=None):
        self.calls = []
        self.protections, self.scores = protections, scores

    def analyze(self, words):
        self.calls.append(words)
        scores = self.scores if self.scores is not None else tuple((n, 3) for n in range(1, len(words)))
        tags = {0: "clause.independent", 1: "punctuation", 2: "phrase.preposition", 3: "ordinary"}
        return SyntaxAnalysis(tuple(SyntaxBoundary(n, (tags[value] if isinstance(value, int) else value,)) for n, value in scores), self.protections)


def alignment(specs, *, sections=(), speakers=None):
    words, sentences = [], []
    for number, (tokens, times) in enumerate(specs, 1):
        first = len(words)
        for token, (start, end) in zip(tokens, times):
            index = len(words) + 1
            words.append(TimedWordDTO(f"w{index}", token, start, end, (f"aw{index}",), (),
                                      MatchType.ASR_ONLY, TextSource.ASR, TimingSource.ACOUSTIC_ALIGNMENT))
        part = words[first:]
        sentences.append(SourceSentenceDTO(f"s{number}", part[0].id, part[-1].id, part[0].start_ms,
                                            part[-1].end_ms, reconstruct_sentence_text(part),
                                            (speakers or [None] * len(specs))[number - 1], TextSource.ASR,
                                            BoundarySource.FUSED_PUNCTUATION, BoundaryStatus.VERIFIED))
    return SourceAlignmentDTO("en", max(word.end_ms for word in words) + 1000, tuple(words), tuple(sentences), sections)


def build(source, analyzer=None, *, frames=tuple(range(0, 30000000, 40000)), protections=()):
    return build_source_chunks(asset_id="synthetic:test:source", alignment=source,
                               source_alignment_sha256="a" * 64,
                               media=MediaBoundaryDTO("b" * 64, source.audio_duration_ms, None if frames is None else tuple(value for value in frames if value < source.audio_duration_ms * 1000)),
                               analyzer=analyzer or Analyzer(), confirmed_protections=protections)


@pytest.mark.parametrize("length", [83, 84, 85])
def test_capacity_boundary_uses_all_codepoints(length):
    analyzer = Analyzer()
    plan = build(alignment([(["a" * length], [(0, 2000)])]), analyzer)
    assert len(analyzer.calls) == (length > 84)
    assert len(plan.chunks) == 1
    assert ("english.capacity" in plan.chunks[0].issues) == (length > 84)


@pytest.mark.parametrize("end", [7000, 7001])
def test_duration_alone_triggers_model(end):
    analyzer = Analyzer()
    plan = build(alignment([(["yes"], [(0, end)])]), analyzer)
    assert len(analyzer.calls) == (end > 7000)
    assert plan.chunks[0].base_end_ms == end


def test_cps_only_never_calls_model_or_splits_and_spaces_count():
    analyzer = Analyzer()
    plan = build(alignment([(["x" * 19, "y" * 20], [(0, 400), (400, 1000)])]), analyzer)
    assert not analyzer.calls and len(plan.chunks) == 1
    assert len(plan.chunks[0].english_text) == 40
    assert plan.chunks[0].issues == ("reading.english_cps",)


def test_split_uses_complete_sentence_and_exact_timing_and_protections():
    source = alignment([(["longword"] * 10, [(n * 500, n * 500 + 450) for n in range(10)])])
    protection = ProtectedSpanDTO("w3", "w5", "confirmed-name")
    analyzer = Analyzer((protection,))
    plan = build(source, analyzer)
    assert len(analyzer.calls) == 1 and analyzer.calls[0] == source.words
    assert all(len(chunk.english_text) <= 84 for chunk in plan.chunks)
    assert tuple(word for chunk in plan.chunks for word in chunk.word_ids) == tuple(word.id for word in source.words)
    assert not {"w3", "w4"} & {chunk.word_ids[-1] for chunk in plan.chunks[:-1]}
    assert all(chunk.start_ms == source.words[int(chunk.word_ids[0][1:])-1].start_ms for chunk in plan.chunks)


def test_protection_too_long_preserves_whole_sentence_with_warning():
    source = alignment([(["longword"] * 10, [(n * 500, n * 500 + 450) for n in range(10)])])
    plan = build(source, Analyzer((ProtectedSpanDTO("w1", "w10", "name"),)))
    assert len(plan.chunks) == 1 and "english.capacity" in plan.chunks[0].issues


def test_sample_s47_considers_canonical_commas_in_complete_sentence_analysis():
    expected = (
        "One of the most interesting things about the stretch is that,",
        "during pretty much the whole period,",
        "the company has owned marketable securities in excess of its net worth.",
    )
    # Relative canonical word anchors from the CNBC sample; no integration fixture needed.
    times = ((0, 60), (100, 140), (160, 240), (280, 420), (480, 920), (960, 1221),
             (1261, 1501), (1541, 1661), (1701, 2101), (2161, 2262), (2302, 2502),
             (2582, 2862), (2922, 3122), (3162, 3342), (3382, 3482), (3523, 3743),
             (3783, 4243), (5084, 5204), (5244, 5684), (5724, 5944), (6085, 6365),
             (7065, 7606), (7686, 8346), (9467, 9567), (9688, 10068), (10128, 10188),
             (10228, 10648), (10908, 11089), (11129, 11509))
    analyzer = Analyzer()
    plan = build(alignment([(" ".join(expected).split(), times)]), analyzer)
    assert len(analyzer.calls) == 1 and plan.analyzed_sentence_ids == ("s1",)
    assert tuple(word_id for chunk in plan.chunks for word_id in chunk.word_ids) == tuple(f"w{n}" for n in range(1, 30))
    assert all(len(chunk.english_text) <= 84 for chunk in plan.chunks)
    source_words = alignment([(" ".join(expected).split(), times)]).words
    positions = {word.id: word for word in source_words}
    assert all(chunk.start_ms == positions[chunk.word_ids[0]].start_ms
               and chunk.base_end_ms == positions[chunk.word_ids[-1]].end_ms for chunk in plan.chunks)


def test_sample_s9_fits_84_and_keeps_complete_sentence_without_artificial_short_cue():
    text = "I hope your question isn't going to be whether we can continue that, but go ahead."
    times = ((0, 40), (60, 180), (220, 340), (360, 720), (780, 960), (980, 1140),
             (1180, 1220), (1260, 1360), (1381, 1541), (1581, 1661), (1681, 1801),
             (1841, 2281), (2301, 2521), (2561, 2681), (2921, 2961), (2981, 3121))
    analyzer = Analyzer()
    plan = build(alignment([(text.split(), times)]), analyzer)
    assert not analyzer.calls
    assert [c.english_text for c in plan.chunks] == [text]
    assert "timing.minimum_duration" not in plan.chunks[0].issues
    assert (plan.chunks[0].start_ms, plan.chunks[0].base_end_ms) == (0, 3121)


@pytest.mark.parametrize("text,duration", [
    ("They will have bad years from time to time.", 2161),
    ("That doesn't bother us as long as the math is in our favor.", 2621),
    ("That doesn't mean we don't do it inadvertently and make mistakes, because we do.", 3282),
], ids=["s43", "s65", "s73-at-capacity"])
def test_sample_sentences_within_capacity_and_duration_do_not_cut(text, duration):
    tokens = text.split()
    times = [(i * duration // len(tokens), (i + 1) * duration // len(tokens)) for i in range(len(tokens))]
    analyzer = Analyzer()
    plan = build(alignment([(tokens, times)]), analyzer)
    assert not analyzer.calls
    assert [chunk.english_text for chunk in plan.chunks] == [text]
    assert plan.chunks[0].issues == (("reading.english_cps",) if len(text) * 1000 > 20 * duration else ())


def test_comma_grouping_skips_a_cut_that_would_create_an_avoidable_short_fragment():
    tokens = ["a" * 24 + ",", "b" * 27 + ",", "c" * 30 + "."]
    analyzer = Analyzer()
    plan = build(alignment([(tokens, [(0, 400), (440, 1550), (1600, 3000)])]), analyzer)
    assert len(analyzer.calls) == 1
    assert [chunk.word_ids for chunk in plan.chunks] == [("w1", "w2"), ("w3",)]


def test_duration_trigger_analyzes_complete_sentence_even_with_comma():
    analyzer = Analyzer()
    plan = build(alignment([(["First,", "second."], [(0, 3900), (4100, 8000)])]), analyzer)
    assert len(analyzer.calls) == 1
    assert [chunk.english_text for chunk in plan.chunks] == ["First,", "second."]


def test_inadequate_comma_plan_is_not_committed_before_complete_syntax_analysis():
    source = alignment([(["head,", "x" * 43, "y" * 43], [(0, 1000), (1100, 2100), (2200, 3200)])])
    analyzer = Analyzer()
    plan = build(source, analyzer)
    assert analyzer.calls == [source.words]
    assert [c.word_ids for c in plan.chunks] == [("w1", "w2"), ("w3",)]


@pytest.mark.parametrize("numeric", [("1,000",), ("1,", "000")])
def test_numeric_comma_is_not_a_cut_in_either_pass(numeric):
    tokens = ["a" * 42, *numeric, "z" * 40]
    source = alignment([(tokens, [(n * 1100, n * 1100 + 1000) for n in range(len(tokens))])])
    # Prefer the numeric-comma boundary if it were allowed by syntax fallback.
    analyzer = Analyzer(scores=((2, 0),) if len(numeric) == 1 else ((2, 0), (len(tokens) - 1, 1)))
    plan = build(source, analyzer)
    assert analyzer.calls == [source.words] and plan.analyzed_sentence_ids == ("s1",)
    assert plan.chunks[0].word_ids == tuple(w.id for w in source.words[:-1])
    if len(numeric) == 2:
        assert plan.protected_spans == (ProtectedSpanDTO("w2", "w3", "canonical.numeric-comma.v1"),)


@pytest.mark.parametrize(("stem", "suffix"), [("river-map.", "org,"), ("northwind.", "net.")])
def test_split_domain_blocks_syntax_cut_but_keeps_suffix_punctuation(stem, suffix):
    tokens = ["a" * 42, stem, suffix, "z" * 40]
    source = alignment([(tokens, [(n * 1100, n * 1100 + 1000) for n in range(len(tokens))])])
    analyzer = Analyzer(scores=((2, 0),))
    plan = build(source, analyzer)

    assert analyzer.calls == [source.words]
    assert plan.protected_spans == (ProtectedSpanDTO("w2", "w3", "canonical.split-domain.v1"),)
    assert [chunk.word_ids for chunk in plan.chunks] == [("w1", "w2", "w3"), ("w4",)]
    assert plan.chunks[0].english_text.endswith(f"{stem} {suffix}")


def test_split_domain_protection_does_not_cross_source_sentences():
    source = alignment([(["Visit", "Example."], [(0, 1000), (1000, 2200)]),
                        (["net", "income."], [(2200, 3200), (3200, 4200)])])
    plan = build(source)

    assert not plan.protected_spans
    assert [chunk.word_ids for chunk in plan.chunks] == [("w1", "w2"), ("w3", "w4")]


@pytest.mark.parametrize(("number", "magnitude"), [
    ("$8", "billion"),
    ("7", "billion"),
    ("3.75", "THOUSAND"),
    ("£−1,234.50", "million,"),
    ("−€1.25", "trillion.”"),
    ("-1,000", "million."),
])
def test_number_magnitude_pair_blocks_a_preferred_syntax_cut(number, magnitude):
    tokens = ["a" * 42, number, magnitude, "z" * 78]
    source = alignment([(tokens, [(n * 1100, n * 1100 + 1000) for n in range(len(tokens))])])
    analyzer = Analyzer(scores=((2, 0),))
    plan = build(source, analyzer)

    assert analyzer.calls == [source.words]
    assert plan.protected_spans == (ProtectedSpanDTO("w2", "w3", "canonical.number-magnitude.v1"),)
    assert [chunk.word_ids for chunk in plan.chunks] == [("w1", "w2", "w3"), ("w4",)]
    assert plan.chunks[0].english_text.endswith(f"{number} {magnitude}")


@pytest.mark.parametrize(("number", "magnitude"), [
    ("8,", "billion"),
    ("8;", "billion"),
    ("12,34", "billion"),
    ("+$8", "billion"),
    ("eight", "billion"),
    ("8", "billions"),
    ("8", "(billion)"),
])
def test_separated_or_invalid_number_magnitude_pair_does_not_block_cut(number, magnitude):
    tokens = ["a" * 42, number, magnitude, "z" * 40]
    source = alignment([(tokens, [(n * 1100, n * 1100 + 1000) for n in range(len(tokens))])])
    plan = build(source, Analyzer(scores=((2, 0),)))

    assert not plan.protected_spans
    assert [chunk.word_ids for chunk in plan.chunks] == [("w1", "w2"), ("w3", "w4")]


@pytest.mark.parametrize(("leading", "connector", "number", "preferred_cut"), [
    ("7", "or", "8", 2),
    ("7", "or", "8", 3),
    ("$7", "and", "$8", 3),
])
def test_number_magnitude_keeps_range_and_coordination_cuts(leading, connector, number, preferred_cut):
    tokens = ["a" * 60, "between", leading, connector, number, "billion", "z" * 40]
    source = alignment([(tokens, [(n * 900, n * 900 + 800) for n in range(len(tokens))])])
    plan = build(source, Analyzer(scores=((preferred_cut, 0), (5, 0))))

    assert plan.protected_spans == (ProtectedSpanDTO("w5", "w6", "canonical.number-magnitude.v1"),)
    assert [chunk.word_ids for chunk in plan.chunks] == [
        tuple(word.id for word in source.words[:preferred_cut]),
        tuple(word.id for word in source.words[preferred_cut:]),
    ]


def test_number_magnitude_protection_does_not_cross_source_sentences():
    source = alignment([(["Up", "to", "7"], [(0, 300), (340, 500), (540, 2000)]),
                        (["billion", "dollars."], [(2100, 2500), (2540, 4200)])])
    plan = build(source)

    assert not plan.protected_spans
    assert [chunk.word_ids for chunk in plan.chunks] == [("w1", "w2", "w3"), ("w4", "w5")]


def test_number_magnitude_keeps_trailing_punctuation_for_final_pause_split():
    tokens = ["Earned", "$8", "billion,", "then", "reinvested."]
    times = [(0, 1000), (1040, 1360), (1400, 2200), (3800, 4500), (4540, 6100)]
    analyzer = Analyzer(scores=((3, "attachment.quantity"),))
    source = alignment([(tokens, times)])
    plan = build(source, analyzer)

    assert analyzer.calls == [source.words]
    assert plan.protected_spans == (ProtectedSpanDTO("w2", "w3", "canonical.number-magnitude.v1"),)
    assert [chunk.english_text for chunk in plan.chunks] == ["Earned $8 billion,", "then reinvested."]


def test_confirmed_span_blocks_a_comma_and_syntax_receives_complete_sentence():
    tokens = ["a" * 42 + ",", "b" * 27, "c" * 27]
    source = alignment([(tokens, [(n * 1100, n * 1100 + 1000) for n in range(len(tokens))])])
    protection = ProtectedSpanDTO("w1", "w2", "confirmed")
    analyzer = Analyzer(scores=((1, 0), (2, 2)))
    plan = build(source, analyzer, protections=(protection,))
    assert analyzer.calls == [source.words]
    assert plan.protected_spans == (protection,)
    assert [chunk.word_ids for chunk in plan.chunks] == [("w1", "w2"), ("w3",)]


def test_syntax_prefers_a_complete_partition_without_an_avoidable_short_chunk():
    tokens = ["if", "a" * 41, "b" * 19, "z" * 21]
    source = alignment([(tokens, [(0, 100), (120, 1520), (1560, 2760), (2800, 3920)])])
    plan = build(source, Analyzer(scores=((1, 0), (2, 2))))
    assert len(plan.chunks) == 2
    assert all(chunk.base_end_ms - chunk.start_ms >= 834 for chunk in plan.chunks)


@pytest.mark.parametrize("scores,first_chunk", [
    (((1, 2), (2, 2)), ("w1", "w2")),
    (((1, 0), (2, 2)), ("w1",)),
])
def test_syntax_prefers_a_larger_source_gap_only_when_other_scores_tie(scores, first_chunk):
    source = alignment([(["a" * 30] * 3, [(0, 2000), (2010, 4010), (4430, 6430)])])
    plan = build(source, Analyzer(scores=scores))
    assert plan.chunks[0].word_ids == first_chunk


@pytest.mark.parametrize("mode", ["repair", "protected", "missing-pts", "not-both-tight", "capacity", "cps"])
def test_typed_dp_never_replaces_better_structural_boundaries_for_framegap_alone(mode):
    tokens = ["a" * (50 if mode == "capacity" else 35), "b" * 35, "c" * 35, "d" * 35]
    start = 200 if mode == "cps" else 0
    second_start = 1880 if mode == "not-both-tight" else 1840
    source = alignment([(tokens, [(start, 1800), (second_start, 3640), (4040, 5840), (5880, 7680)])])
    protected = (ProtectedSpanDTO("w2", "w3", "confirmed-name"),) if mode == "protected" else ()
    analyzer = Analyzer(scores=((1, 0), (2, "subject.predicate"), (3, 0)))
    frames = None if mode == "missing-pts" else tuple(range(0, 9000000, 40000))
    plan = build(source, analyzer, frames=frames, protections=protected)
    assert analyzer.calls == [source.words]
    assert [chunk.word_ids for chunk in plan.chunks] == [("w1",), ("w2", "w3"), ("w4",)]
    assert tuple(word_id for chunk in plan.chunks for word_id in chunk.word_ids) == tuple(w.id for w in source.words)
    assert all(len(chunk.english_text) <= 84 for chunk in plan.chunks)
    if mode == "repair":
        assert any("timing.short_frame_gap" in chunk.issues for chunk in plan.chunks)


@pytest.mark.parametrize("gap,merged", [(499, True), (500, False), (501, False)])
def test_cross_sentence_gap_strict_limit(gap, merged):
    plan = build(alignment([(["Yes."], [(0, 400)]), (["Fine."], [(400 + gap, 1000 + gap)])]))
    assert len(plan.chunks) == (1 if merged else 2)
    if merged:
        assert plan.chunks[0].sentence_ids == ("s1", "s2")


@pytest.mark.parametrize("specs", [
    [(["x" * 78 + ",", "fine."], [(0, 4000), (4200, 5400)]), (["Yes."], [(5420, 5820)])],
    [(["Indeed."], [(0, 1000)]), (["fine,", "x" * 80], [(1020, 1320), (1350, 5450)])],
], ids=["previous-sentence-tail", "next-sentence-prefix"])
def test_short_rescue_does_not_merge_only_part_of_a_different_sentence(specs):
    plan = build(alignment(specs))
    assert len(plan.chunks) == 3
    assert all(len(chunk.sentence_ids) == 1 for chunk in plan.chunks)
    assert sum("timing.minimum_duration" in chunk.issues for chunk in plan.chunks) == 1


@pytest.mark.parametrize("end", [833, 834])
def test_two_complete_short_blocks_merge_and_report_actual_minimum_duration(end):
    plan = build(alignment([(["a"], [(0, 300)]), (["b"], [(300, end)])]))
    assert [chunk.word_ids for chunk in plan.chunks] == [("w1", "w2")]
    assert ("timing.minimum_duration" in plan.chunks[0].issues) == (end < 834)


def test_three_short_blocks_not_searched_as_single_rescue():
    plan = build(alignment([(["a"], [(0, 300)]), (["b"], [(300, 600)]), (["c"], [(600, 900)])]))
    assert [chunk.word_ids for chunk in plan.chunks] == [("w1", "w2"), ("w3",)]


def test_overspeed_rescue_tries_the_other_neighbor_when_one_pause_has_four_frames():
    source = alignment([(["x" * 28], [(0, 1000)]), (["y"], [(1160, 1260)]), (["z"], [(1350, 2350)])])
    plan = build(source)
    assert [chunk.word_ids for chunk in plan.chunks] == [("w1",), ("w2", "w3")]


@pytest.mark.parametrize("frames_in_gap", [None, 0, 1, 2, 3, 4])
def test_overspeed_short_merge_requires_verified_at_most_three_empty_frames(frames_in_gap):
    source = alignment([(["x" * 20], [(0, 400)]), (["y" * 20], [(500, 1200)])])
    pts = (0, *(400000 + n * 20000 for n in range(frames_in_gap or 0)), 500000)
    plan = build(source, frames=None if frames_in_gap is None else pts)
    if frames_in_gap is not None and frames_in_gap <= 3:
        assert [chunk.word_ids for chunk in plan.chunks] == [("w1", "w2")]
        assert plan.chunks[0].issues == ("reading.english_cps",)
    else:
        assert [chunk.word_ids for chunk in plan.chunks] == [("w1",), ("w2",)]


def test_at_twenty_cps_short_merge_can_remove_more_than_three_empty_frames():
    source = alignment([(["x" * 11], [(0, 400)]), (["y" * 12], [(500, 1200)])])
    plan = build(source, frames=(0, 400000, 420000, 440000, 460000, 500000))
    assert [chunk.word_ids for chunk in plan.chunks] == [("w1", "w2")]
    assert plan.chunks[0].issues == ()


@pytest.mark.parametrize("left_frames", [1, 3])
def test_short_merge_picks_the_smaller_pause_before_the_lesser_cps_cost(left_frames):
    source = alignment([(["x" * 17], [(0, 3121)]), (["y" * 5], [(3141, 3241)]),
                        (["z" * 47], [(3521, 5061)])])
    pts = (0, *(3121000 + n * 5000 for n in range(left_frames)), 3141000,
           3241000, 3341000, 3441000, 3521000)
    plan = build(source, frames=pts)
    assert [chunk.word_ids for chunk in plan.chunks] == [("w1", "w2"), ("w3",)]
    assert plan.chunks[0].issues == ()
    assert plan.chunks[1].issues == ("reading.english_cps",)


def test_merge_same_objective_tie_uses_stable_cut_offsets_and_advances():
    source = alignment([(["a"], [(0, 1000)]), (["b"], [(1100, 1200)]), (["c"], [(1300, 2300)])])
    plan = build(source)
    assert [chunk.word_ids for chunk in plan.chunks] == [("w1",), ("w2", "w3")]


def test_known_speakers_cannot_be_bridged_by_unknown():
    source = alignment([(["a"], [(0, 1000)]), (["b"], [(1100, 1200)]), (["c"], [(1300, 2300)])], speakers=["A", None, "B"])
    plan = build(source)
    assert not any(len(chunk.word_ids) == 3 for chunk in plan.chunks)


@pytest.mark.parametrize("speakers", [("Greg", None), (None, "Greg"), (None, None), ("Greg", "Greg")])
def test_explicit_speaker_change_blocks_merge_even_without_a_different_known_name(speakers):
    source = alignment([(["Yes."], [(0, 450)]), (["Fine."], [(470, 1600)])], speakers=speakers)
    first, last = source.sentences
    assert len(build(replace(source, sentences=(first, replace(last, boundary_source=BoundarySource.SPEAKER_CHANGE)))).chunks) == 1
    marked = replace(source, sentences=(replace(first, boundary_source=BoundarySource.SPEAKER_CHANGE), last))
    assert [chunk.sentence_ids for chunk in build(marked).chunks] == [("s1",), ("s2",)]


@pytest.mark.parametrize(("groups", "speakers", "marked", "merged"), [
    (("spk1", "spk2"), (None, None), False, False),
    (("spk1", "spk1"), (None, None), False, True),
    (("spk1", "spk2"), ("A", "A"), False, True),
    (("spk1", "spk1"), ("A", "B"), False, False),
    (("spk1", "spk1"), (None, None), True, False),
])
def test_short_merge_respects_groups_and_prioritizes_official_names(groups, speakers, marked, merged):
    source = alignment([(["Yes."], [(0, 450)]), (["Fine."], [(470, 1600)])], speakers=speakers)
    sentences = tuple(
        replace(sentence, speaker_group=group,
                speaker_label_source=SpeakerLabelSource.EXPLICIT if sentence.speaker_label else None)
        for sentence, group in zip(source.sentences, groups, strict=True)
    )
    if marked:
        sentences = (replace(sentences[0], boundary_source=BoundarySource.SPEAKER_CHANGE), sentences[1])
    plan = build(replace(source, sentences=sentences))
    assert len(plan.chunks) == (1 if merged else 2)


def test_short_merge_cannot_bridge_different_groups_through_unknown_group():
    source = alignment([(["a"], [(0, 300)]), (["b"], [(350, 900)]), (["c"], [(950, 1250)])])
    first, middle, last = source.sentences
    plan = build(replace(source, sentences=(replace(first, speaker_group="spk1"), middle,
                                            replace(last, speaker_group="spk2"))))
    assert [chunk.word_ids for chunk in plan.chunks] == [("w1", "w2"), ("w3",)]


@pytest.mark.parametrize(("second_group", "merged"), [("spk1", True), ("spk2", False), (None, False)])
def test_complete_sentence_merge_accepts_the_same_known_anonymous_group(second_group, merged):
    source = alignment([(["Yes."], [(0, 1000)]), (["Agreed."], [(1020, 1900)])],
                       sections=(SourceSectionDTO("sec1", "one", "s1", "s2"),))
    first, second = source.sentences
    plan = build(replace(source, sentences=(replace(first, speaker_group="spk1"),
                                            replace(second, speaker_group=second_group))))
    assert len(plan.chunks) == (1 if merged else 2)


def test_sections_never_merge():
    sections = (SourceSectionDTO("sec1", "one", "s1", "s1"), SourceSectionDTO("sec2", "two", "s2", "s2"))
    plan = build(alignment([(["Yes."], [(0, 400)]), (["Fine."], [(500, 1200)])], sections=sections))
    assert len(plan.chunks) == 2


@pytest.mark.parametrize(("lead", "speaker", "marked", "merged"), [
    ("YeAh.", "Greg", False, True),
    ("Well", "Greg", False, True),
    ("And", "Greg", False, True),
    ("So", "Greg", False, True),
    ("Well then", "Greg", False, False),
    ("Yeah.", None, False, False),
    ("Yeah.", "Other", False, False),
    ("Yeah.", "Greg", True, False),
])
def test_only_a_complete_same_speaker_lead_can_attach_to_the_next_first_fragment(lead, speaker, marked, merged):
    source = alignment(
        [(lead.split(), [(0, 380)] if " " not in lead else [(0, 180), (200, 380)]),
         (["We", "agreed,", "x" * 81], [(490, 750), (770, 1500), (1520, 6000)])],
        sections=(SourceSectionDTO("sec1", "one", "s1", "s2"),), speakers=["Greg", speaker],
    )
    first, last = source.sentences
    if marked:
        source = replace(source, sentences=(replace(first, boundary_source=BoundarySource.SPEAKER_CHANGE), last))

    class Clauses(Analyzer):
        def analyze(self, words):
            return SyntaxAnalysis(
                (SyntaxBoundary(2, ("clause.coordinate",)),), (),
                (SyntaxSpan(0, 2, "statement"), SyntaxSpan(2, 3, "statement")),
            )

    plan = build(source, Clauses())
    assert len(plan.chunks) == (2 if merged else 3)
    if merged:
        assert plan.chunks[0].sentence_ids == ("s1", "s2")
        assert plan.chunks[0].english_text == f"{lead} We agreed,"
        assert plan.chunks[1].english_text == "x" * 81


@pytest.mark.parametrize(("timestamps", "merged"), [
    (None, False),
    ((0, 1020000), True),
    ((0, 1000000), True),
    ((0, 1000000, 1019999), False),
])
def test_complete_sentence_merges_count_real_empty_pts_without_including_next_start(timestamps, merged):
    source = alignment([(["Yes."], [(0, 1000)]), (["Agreed."], [(1020, 2020)])],
                       sections=(SourceSectionDTO("sec1", "one", "s1", "s2"),), speakers=["A", "A"])
    plan = build(source, frames=timestamps)
    assert len(plan.chunks) == (1 if merged else 2)
    if merged:
        assert plan.chunks[0].english_text == "Yes. Agreed."
        assert plan.chunks[0].issues == ()


@pytest.mark.parametrize(("speakers", "sections", "merged"), [
    (("A", "A"), (("s1", "s2"),), True),
    (("Speaker 1", "Speaker 1"), (("s1", "s2"),), True),
    (("A", "B"), (("s1", "s2"),), False),
    ((None, None), (("s1", "s2"),), False),
    (("UNIDENTIFIED SPEAKER", "UNIDENTIFIED SPEAKER"), (("s1", "s2"),), False),
    (("UNKNOWN SPEAKER", "UNKNOWN SPEAKER"), (("s1", "s2"),), False),
    (("A", "A"), (), False),
    (("A", "A"), (("s1", "s1"), ("s2", "s2")), False),
])
def test_complete_sentence_merge_requires_known_shared_section_and_speaker(speakers, sections, merged):
    specs = [(["Yes."], [(0, 1000)]), (["Good."], [(1000, 2000)])]
    chapter_ranges = tuple(SourceSectionDTO(f"sec{i}", "chapter", first, last)
                           for i, (first, last) in enumerate(sections, 1))
    plan = build(alignment(specs, sections=chapter_ranges, speakers=speakers))
    assert len(plan.chunks) == (1 if merged else 2)


@pytest.mark.parametrize(("gap", "length", "duration", "merged"), [
    (499, 40, 2500, True),
    (500, 40, 2500, False),
    (0, 40, 2000, True),
    (0, 41, 2000, False),
    (0, 84, 7000, True),
    (0, 85, 7000, False),
    (0, 84, 7001, False),
])
def test_complete_sentence_merge_respects_gap_cps_capacity_and_duration(gap, length, duration, merged):
    specs = [(["a" * 19], [(0, 1000)]), (["b" * (length - 20)], [(1000 + gap, duration)])]
    source = alignment(specs, sections=(SourceSectionDTO("sec1", "one", "s1", "s2"),), speakers=["A", "A"])
    assert len(build(source, frames=(0, 1000000)).chunks) == (1 if merged else 2)


def test_complete_sentence_pairs_are_consumed_left_to_right():
    specs = [(["Yes."], [(0, 1000)]), (["Good."], [(1000, 2000)]), (["Fine."], [(2000, 3000)])]
    source = alignment(specs, sections=(SourceSectionDTO("sec1", "one", "s1", "s3"),), speakers=["A"] * 3)
    plan = build(source)
    assert [c.sentence_ids for c in plan.chunks] == [("s1", "s2"), ("s3",)]


@pytest.mark.parametrize("relation", ["clause.coordinate", "punctuation", "subject.predicate.long-np"])
@pytest.mark.parametrize("long_sentence", [False, True])
def test_dp_splits_a_high_boundary_pause_before_counting_cues(relation, long_sentence):
    tokens = ["a" * 31 + ",", "b" * 33]
    times = [(0, 2600), (3500, 6200)]
    if long_sentence:
        tokens.append("c" * 52)
        times.append((6300, 9300))
    source = alignment([(tokens, times)])
    analyzer = Analyzer(scores=((1, relation), (2, 0)) if long_sentence else ((1, relation),))
    plan = build(source, analyzer)
    assert analyzer.calls == [source.words]
    assert [chunk.word_ids for chunk in plan.chunks] == [(word.id,) for word in source.words]
    analysis = typed(source.words[:2], {1: (relation,)})
    scorer = _PartitionScorer(source.words[:2], analysis, plan.media)
    assert scorer.metrics(0, 2) == (66, 6200)
    assert scorer.cost(0, 2)[SCORE_FIELDS.index("swallowed_clause_pause_count")] == 1
    assert scorer.score((source.words[:1], source.words[1:2])) < scorer.score((source.words[:2],))


@pytest.mark.parametrize("relation,forbidden", [
    ("ordinary", False), ("phrase.preposition", False), ("attachment.quantity", False),
    ("predicate.complement", False), ("clause.coordinate", True),
])
def test_dp_does_not_split_hesitations_or_protected_pauses(relation, forbidden):
    words = alignment([(["first", "second"], [(0, 2000), (3200, 5200)])]).words
    protections = (ProtectedSpanDTO("w1", "w2", "confirmed"),) if forbidden else ()
    analysis = typed(words, {1: (relation,)}, protections=protections)
    assert _PartitionScorer(words, analysis, None).swallowed_clause_pauses(0, 2) == 0
    assert _split_sentence(words, analysis, ()) == (words,)


def test_pause_does_not_promote_punctuation_when_the_combined_cue_is_illegal():
    words = alignment([(["first,", "second"], [(0, 3500), (4500, 8000)])]).words
    scorer = _PartitionScorer(words, typed(words, {1: ("punctuation",)}), None)
    assert scorer.cost(1, 2, 0)[SCORE_FIELDS.index("ordinary_grade1_count")] == 1


def test_swallowed_pauses_count_each_eligible_gap_and_exclude_mixed_statements():
    words = alignment([(["first", "second", "third"], [(0, 1500), (2300, 3800), (4600, 6100)])]).words
    assert _PartitionScorer(words, typed(words), None).swallowed_clause_pauses(0, 3) == 2
    mixed = typed(words, spans=(SyntaxSpan(1, 3, "statement"),))
    scorer = _PartitionScorer(words, mixed, None)
    assert scorer.mixes_statements(2, 3, 0)
    assert scorer.swallowed_clause_pauses(0, 3) == 1


@pytest.mark.parametrize("left,right", [(900, 2000), (1499, 2000), (2000, 1499), (1500, 1500)])
def test_short_sentence_dp_entry_and_swallowed_pause_require_both_sides(left, right):
    source = alignment([(["first", "second"], [(0, left), (left + 1000, left + 1000 + right)])])
    analyzer = Analyzer(scores=((1, "clause.coordinate"),))
    split = min(left, right) >= 1500
    plan = build(source, analyzer)
    assert analyzer.calls == ([source.words] if split else [])
    analysis = typed(source.words, {1: ("clause.coordinate",)})
    assert _PartitionScorer(source.words, analysis, plan.media).swallowed_clause_pauses(0, 2) == int(split)
    assert len(plan.chunks) == (2 if split else 1)


@pytest.mark.parametrize("gap,use_gap,frames,split", [
    (300, True, (0, 2000000, 2100000), False),
    (700, True, (0, 2000000, 2100000), False),
    (799, True, (0, 2000000, 2100000), False),
    (800, True, (0, 2000000, 2799999, 2800000), True),
    (800, False, (0, 2000000, 2100000), False),
    (800, True, (0, 2000000, 2800000), False),
    (800, True, None, False),
])
def test_swallowed_pause_threshold_ablation_and_actual_empty_frames(gap, use_gap, frames, split):
    words = alignment([(["first", "second"], [(0, 2000), (2000 + gap, 4000 + gap)])]).words
    media = MediaBoundaryDTO("b" * 64, 5000, frames)
    analysis = typed(words, {1: ("clause.coordinate",)})
    scorer = _PartitionScorer(words, analysis, media, use_gap=use_gap)
    assert scorer.swallowed_clause_pauses(0, 2) == int(split)
    assert len(_split_sentence(words, analysis, (), stanza_media=media, use_gap=use_gap)) == (2 if split else 1)


@pytest.mark.parametrize("left,right", [(40, 40), (41, 40), (40, 41)])
def test_swallowed_pause_cannot_introduce_a_cps_excess_on_either_side(left, right):
    words = alignment([(["a" * left, "b" * right], [(0, 2000), (3000, 5000)])]).words
    analysis = typed(words, {1: ("clause.coordinate",)})
    split = max(left, right) <= 40
    assert _PartitionScorer(words, analysis, None).swallowed_clause_pauses(0, 2) == int(split)
    assert len(_split_sentence(words, analysis, ())) == (2 if split else 1)
    assert len(_split_sentence(words, analysis, (), use_reading=False)) == 2


# A level-one attachment keeps these ADR-0028 checks independent of the DP pause gate.
@pytest.mark.parametrize(("gap", "left_ms", "right_ms", "splits"), [
    (1500, 2000, 2000, True),
    (1499, 2000, 2000, False),
    (1500, 1999, 2000, False),
    (1500, 2000, 1999, False),
])
def test_final_punctuation_pause_uses_inclusive_base_window_limits(gap, left_ms, right_ms, splits):
    right_start = left_ms + gap
    right_end = right_start + right_ms
    source = alignment([(["Opening,", "details."], [(0, left_ms), (right_start, right_end)])])
    analyzer = Analyzer(scores=((1, "attachment.nominal-of"),))
    plan = build(source, analyzer)
    assert analyzer.calls == [source.words]
    expected = [("w1",), ("w2",)] if splits else [("w1", "w2")]
    assert [chunk.word_ids for chunk in plan.chunks] == expected
    if splits:
        assert [(chunk.start_ms, chunk.base_end_ms) for chunk in plan.chunks] == [(0, left_ms), (right_start, right_end)]
        assert plan.chunks[0].budget.extension_ms == 500
        assert all(chunk.sentence_ids == ("s1",) and not chunk.issues for chunk in plan.chunks)


@pytest.mark.parametrize(("frames", "splits"), [
    (None, False),
    ((0, 3500000), False),
    ((0, 2000000, 3500000), False),
    ((0, 2000000, 3499999, 3500000), True),
])
def test_final_punctuation_pause_requires_two_actual_half_open_empty_frames(frames, splits):
    source = alignment([(["Opening,", "details."], [(0, 2000), (3500, 5500)])])
    analyzer = Analyzer(scores=((1, "attachment.nominal-of"),))
    assert len(build(source, analyzer, frames=frames).chunks) == (2 if splits else 1)


@pytest.mark.parametrize(("opening", "relation", "splits"), [
    ("Opening", "clause.independent", False),
    ("Opening", "punctuation", False),
    ("Opening,", "subject.predicate", False),
    ("Opening,", "ordinary", True),
])
def test_final_punctuation_pause_reuses_syntax_only_to_remove_candidates(opening, relation, splits):
    words = alignment([([opening, "details"], [(0, 2000), (3500, 5500)])]).words
    scorer = _PartitionScorer(words, typed(words, {1: (relation,)}),
                              MediaBoundaryDTO("b" * 64, 6000, (0, 2000000, 3000000)))
    groups = [words]
    offsets = {boundary.offset for boundary in chunking._canonical_punctuation(words).boundaries}
    chunking._split_final_punctuation_pauses(groups, scorer, lambda _: ("s1",), offsets)
    assert groups == ([words[:1], words[1:]] if splits else [words])


def test_final_punctuation_pause_cannot_split_a_statement_head_from_its_tail():
    source = alignment([(["Opening", "continues,", "details", "x" * 20],
                         [(0, 700), (700, 2000), (3500, 5500), (6000, 9000)])])

    class Statements(Analyzer):
        def analyze(self, words):
            return SyntaxAnalysis((SyntaxBoundary(3, ("clause.independent",)),), (),
                                  (SyntaxSpan(1, 3, "statement"),))

    plan = build(source, Statements())
    assert [chunk.word_ids for chunk in plan.chunks] == [("w1", "w2", "w3"), ("w4",)]


def test_final_punctuation_pause_preserves_confirmed_protections_after_syntax_analysis():
    source = alignment([(["Opening,", "details."], [(0, 2000), (3500, 5500)])])
    protection = ProtectedSpanDTO("w1", "w2", "confirmed")
    analyzer = Analyzer(scores=((1, "attachment.nominal-of"),))
    plan = build(source, analyzer, protections=(protection,))
    assert analyzer.calls == [source.words]
    assert [chunk.word_ids for chunk in plan.chunks] == [("w1", "w2")]
    assert plan.protected_spans == (protection,)


@pytest.mark.parametrize(("left", "right", "protected"), [
    ("(records.", "gov.)", True),
    ("Ready.", "Next.", False),
    ("Example.", "Com.", False),
    ("Terms:", "org.", False),
    ("Mr.", "Green", False),
    ("etc.", "net", False),
    ("A.", "org.", False),
])
def test_final_punctuation_pause_uses_split_domain_evidence_after_syntax_analysis(left, right, protected):
    source = alignment([([left, right], [(0, 2000), (3500, 5500)])])
    analyzer = Analyzer(scores=((1, "attachment.nominal-of"),))
    plan = build(source, analyzer)

    assert analyzer.calls == [source.words]
    if protected:
        assert [chunk.word_ids for chunk in plan.chunks] == [("w1", "w2")]
        assert plan.protected_spans == (ProtectedSpanDTO("w1", "w2", "canonical.split-domain.v1"),)
    else:
        assert [chunk.word_ids for chunk in plan.chunks] == [("w1",), ("w2",)]
        assert not plan.protected_spans


@pytest.mark.parametrize(("left_length", "right_length", "splits"), [(40, 40, True), (41, 40, False), (40, 41, False)])
def test_final_punctuation_pause_respects_base_reading_speed_on_both_sides(left_length, right_length, splits):
    source = alignment([(["a" * (left_length - 1) + ",", "b" * right_length], [(0, 2000), (3500, 5500)])])
    analyzer = Analyzer(scores=((1, "attachment.nominal-of"),))
    assert len(build(source, analyzer).chunks) == (2 if splits else 1)


@pytest.mark.parametrize(("speaker", "explicit_change", "merges"), [
    ("A", False, True),
    ("B", False, False),
    ("A", True, False),
])
def test_final_punctuation_pause_runs_after_complete_sentence_merging(speaker, explicit_change, merges):
    source = alignment([(["Opening,", "details."], [(0, 2000), (3500, 5500)]),
                        (["Reply."], [(5500, 6500)])],
                       sections=(SourceSectionDTO("sec1", "one", "s1", "s2"),), speakers=["A", speaker])
    if explicit_change:
        first, second = source.sentences
        source = replace(source, sentences=(replace(first, boundary_source=BoundarySource.SPEAKER_CHANGE), second))
    plan = build(source, Analyzer(scores=((1, "attachment.nominal-of"),)))
    assert [chunk.word_ids for chunk in plan.chunks] == (
        [("w1", "w2", "w3")] if merges else [("w1",), ("w2",), ("w3",)]
    )


@pytest.mark.parametrize(("second_gap", "expected"), [
    (1500, [("w1",), ("w2", "w3")]),
    (1800, [("w1", "w2"), ("w3",)]),
])
def test_final_punctuation_pause_uses_the_longest_gap_and_splits_once(monkeypatch, second_gap, expected):
    # Lower the side minimum to fit three eligible fragments in one original cue.
    monkeypatch.setattr(chunking, "FINAL_PAUSE_MIN_SIDE_DURATION_MS", 1000)
    start = 3500 + second_gap
    source = alignment([(["One,", "two,", "three."], [(0, 1000), (2500, 3500), (start, start + 1000)])])
    assert [chunk.word_ids for chunk in build(source).chunks] == expected


def test_final_rescue_runs_once_after_the_existing_repairs_and_before_budget(monkeypatch):
    stages = ("_merge_short_chunks", "_resplit_short_chunks", "_apply_overlong_rescue",
              "_merge_complete_sentences", "_split_final_punctuation_pauses",
              "_rescue_final_short_chunks", "reading_budget")
    called = []

    def record(name, operation):
        def run(*args):
            called.append(name)
            return operation(*args)
        return run

    for stage in stages:
        monkeypatch.setattr(chunking, stage, record(stage, getattr(chunking, stage)))
    build(alignment([(["One."], [(0, 1000)])]))
    assert called == list(stages)


@pytest.mark.parametrize(("gap", "empty_frames", "merged"), [
    (100, 3, True), (101, 3, False), (100, 4, False), (100, None, False),
])
def test_final_same_sentence_rescue_waives_new_outer_mix_at_a_short_measured_gap(
    monkeypatch, gap, empty_frames, merged,
):
    right = 8135 + gap
    source = alignment([(["Before", "indeed", "we", "agree."],
                         [(0, 6000), (7535, 8135), (right, 10000), (10010, 12000)])])

    class Clauses(Analyzer):
        def analyze(self, words):
            return SyntaxAnalysis(
                (SyntaxBoundary(1, ("attachment.nominal-of",)), SyntaxBoundary(2, ("clause.independent",))),
                (), (SyntaxSpan(1, 2, "complement"), SyntaxSpan(2, 4, "statement")),
            )

    frames = None if empty_frames is None else (0, *(8135000 + k * 10000 for k in range(empty_frames)))
    adjusted = []
    cost = _PartitionScorer.cost

    def observe_cost(scorer, *args, ignore_statement_mixing=False):
        result = cost(scorer, *args, ignore_statement_mixing=ignore_statement_mixing)
        if ignore_statement_mixing:
            adjusted.append(result[:2])
        return result

    monkeypatch.setattr(_PartitionScorer, "cost", observe_cost)
    plan = build(source, Clauses(), frames=frames)
    assert [chunk.word_ids for chunk in plan.chunks] == (
        [("w1",), ("w2", "w3", "w4")] if merged else [("w1",), ("w2",), ("w3", "w4")]
    )
    assert (plan.chunks[0].base_end_ms, plan.chunks[1].start_ms) == (6000, 7535)
    assert adjusted == ([(0, 1)] if merged else [])  # The outer nominal attachment still costs a point.


@pytest.mark.parametrize(("lead_ms", "lead_characters", "gap", "empty_frames", "merged"), [
    (249, 4, 20, 0, True), (250, 4, 20, 0, False),
    (425, 9, 100, 3, False), (425, 10, 100, 3, True), (499, 11, 100, 3, True),
    (500, 11, 100, 3, False), (425, 10, 101, 3, False), (425, 10, 100, 4, False),
    (425, 10, 100, None, False),
])
def test_final_very_short_lead_requires_reading_pressure_and_a_short_measured_gap(
    lead_ms, lead_characters, gap, empty_frames, merged,
):
    right = lead_ms + gap
    source = alignment([(["a" * lead_characters], [(0, lead_ms)]),
                        (["b" * 16, "z" * 81], [(right, right + 1200), (right + 1220, right + 6220)])],
                       sections=(SourceSectionDTO("sec1", "chapter", "s1", "s2"),), speakers=["A", "A"])
    frames = None if empty_frames is None else (0, *((lead_ms + 25 * k) * 1000 for k in range(empty_frames)))
    plan = build(source, frames=frames)
    assert [chunk.word_ids for chunk in plan.chunks] == (
        [("w1", "w2"), ("w3",)] if merged else [("w1",), ("w2",), ("w3",)]
    )
    if merged:
        assert plan.chunks[0].sentence_ids == ("s1", "s2")
        assert plan.chunks[0].issues == ("timing.short_frame_gap",)


@pytest.mark.parametrize(("lead_ms", "head_ms", "lead_chars", "head_chars", "merged"), [
    (200, 640, 5, 15, True), (200, 640, 5, 16, False),  # Keep the two-cue peak CPS.
    (200, 634, 4, 8, True), (200, 633, 4, 8, False),  # Require at least 834 ms.
    (200, 4000, 16, 67, True), (200, 4000, 16, 68, False),  # At most 84 characters.
])
def test_final_very_short_lead_preserves_capacity_and_peak_cps(lead_ms, head_ms, lead_chars, head_chars, merged):
    end = lead_ms + head_ms
    source = alignment([(["a" * lead_chars], [(0, lead_ms)]),
                        (["b" * head_chars, "z" * 81], [(lead_ms, end), (end + 20, end + 4020)])],
                       sections=(SourceSectionDTO("sec1", "chapter", "s1", "s2"),), speakers=["A", "A"])
    plan = build(source, frames=(0, end * 1000))
    assert [chunk.word_ids for chunk in plan.chunks] == (
        [("w1", "w2"), ("w3",)] if merged else [("w1",), ("w2",), ("w3",)]
    )
    if merged and head_chars == 15:
        assert plan.chunks[0].issues == ("reading.english_cps", "timing.short_frame_gap")


@pytest.mark.parametrize("barrier", ["speaker", "change", "chapter", "unknown", "long_next"])
def test_final_very_short_lead_checks_cross_sentence_guards(barrier):
    right = (["and details."], [(220, 7221)]) if barrier == "long_next" else (
        ["details", "z" * 81], [(220, 1250), (1270, 4270)],
    )
    sections = ((SourceSectionDTO("sec1", "one", "s1", "s1"), SourceSectionDTO("sec2", "two", "s2", "s2"))
                if barrier == "chapter" else (SourceSectionDTO("sec1", "chapter", "s1", "s2"),))
    speakers = {"speaker": ("A", "B"), "unknown": ("Unknown", "Unknown")}.get(barrier, ("A", "A"))
    source = alignment([(["Thanks."], [(0, 200)]), right], sections=sections, speakers=speakers)
    if barrier == "change":
        first, second = source.sentences
        source = replace(source, sentences=(replace(first, boundary_source=BoundarySource.SPEAKER_CHANGE), second))
    plan = build(source)
    assert plan.chunks[0].word_ids == ("w1",)
    if barrier == "long_next":
        assert "timing.maximum_duration" in plan.chunks[1].issues


@pytest.mark.parametrize(("lead_ms", "length", "gap", "empty_frames", "merged"), [
    (500, 11, 40, 1, True), (833, 17, 40, 1, True),
    (834, 17, 40, 1, False), (500, 10, 40, 1, False),
    (500, 11, 41, 1, False), (500, 11, 40, 2, False),
    (500, 11, 40, None, False),
])
def test_final_overlong_rescue_uses_only_the_same_sentence_and_keeps_actual_warnings(
    lead_ms, length, gap, empty_frames, merged,
):
    end = 7540
    source = alignment([(["a" * length, "b" * (83 - length)], [(0, lead_ms), (lead_ms + gap, end)])])
    frames = None if empty_frames is None else (0, *(lead_ms * 1000 + k * 10000 for k in range(empty_frames)))
    plan = build(source, frames=frames)
    assert [chunk.word_ids for chunk in plan.chunks] == (
        [("w1", "w2")] if merged else [("w1",), ("w2",)]
    )
    if merged:
        assert plan.chunks[0].issues == ("timing.maximum_duration",)
        assert plan.chunks[0].budget.extension_ms == 0
        assert (plan.chunks[0].start_ms, plan.chunks[0].base_end_ms) == (0, end)


def test_final_overlong_rescue_does_not_cross_a_source_sentence_boundary():
    source = alignment([(["a" * 11], [(0, 500)]), (["b" * 72], [(540, 7540)])],
                       sections=(SourceSectionDTO("sec1", "chapter", "s1", "s2"),), speakers=["A", "A"])
    assert [chunk.word_ids for chunk in build(source, frames=(0, 500000)).chunks] == [("w1",), ("w2",)]


@pytest.mark.parametrize("alternative_gap", [300, 301])
def test_local_recut_respects_pause_threshold_and_complete_elliptic_predicate(alternative_gap):
    words = ["We", "can", "but", "let", "Alan", "finish."]
    times = [(0, 450), (550, 1050), (1050 + alternative_gap, 1800), (2600, 3000), (3100, 3400), (3500, 4000)]
    source = alignment([(words, times)])
    evidence = typed(source.words, {2: ("clause.coordinate",), 3: ("connector.after",)})
    scorer = _PartitionScorer(source.words, evidence, MediaBoundaryDTO("b" * 64, 5000, None))
    groups = [source.words[:1], source.words[1:]]
    _resplit_short_chunks(groups, scorer, lambda _: ("s1",), {"s1": source.sentences[0]})
    assert len(groups[0]) == (2 if alternative_gap > 300 else 1)


@pytest.mark.parametrize(("first_end", "final_end", "expected"), [
    (900, 10350, (1, 6, 7)),
    (900, 9950, (1, 7)),
    (400, 9950, (6, 7)),
])
def test_overlong_rescue_keeps_one_connected_core_and_prefers_a_nonshort_solution(first_end, final_end, expected):
    words = "We crossed the old stone bridge together.".split()
    times = [(0, first_end), (1000, 1300), (2200, 2500), (4000, 4500), (6500, 6800), (8900, 9100), (9250, final_end)]
    source = alignment([(words, times)])
    analyzer = Analyzer((ProtectedSpanDTO("w2", "w4", "phrase"), ProtectedSpanDTO("w4", "w6", "phrase")))
    plan = build(source, analyzer)
    assert tuple(int(chunk.word_ids[-1][1:]) for chunk in plan.chunks) == expected
    assert sum("timing.maximum_duration" in chunk.issues for chunk in plan.chunks) == 1
    assert any("timing.minimum_duration" in chunk.issues for chunk in plan.chunks) == (first_end < 834)


def test_budget_is_readonly_caps_extension_and_uses_actual_frames():
    source = alignment([(["One."], [(0, 1000)]), (["Two."], [(1600, 2600)])])
    plan = build(source)
    assert plan.chunks[0].budget.extension_ms == 500
    assert plan.chunks[0].budget.base_units == 9
    assert plan.chunks[0].budget.maximum_units == 13
    assert plan.chunks[0].base_end_ms == 1000
    assert build(source, frames=None).chunks[0].budget.extension_ms == 0
    assert "timing.frame_gap_unverified" in build(source, frames=None).chunks[0].issues


@pytest.mark.parametrize("prefix_times,gap,duration,trim", [
    ([(4000, 4999)], 2500, 834, True),
    ([(4000, 4200), (5699, 6498)], 2500, 834, True),
    ([(4000, 4200), (5700, 6499)], 2500, 834, False),  # 1500 ms inside the prefix
    ([(4000, 4200), (5699, 6499)], 2500, 834, False),  # 1000 ms of speech
    ([(4000, 4999)], 2499, 834, False),
    ([(4000, 4999)], 2500, 833, False),
])
def test_non_initial_lead_trim_measures_both_chunks_from_final_starts(prefix_times, gap, duration, trim):
    prefix = ["to"] if len(prefix_times) == 1 else ["also", "to"]
    anchor = prefix_times[-1][1] + gap
    tokens = ["Remember", *prefix, "check", "these", "figures."]
    times = [(0, 4000), *prefix_times, (anchor, anchor + 200), (anchor + 200, anchor + 400),
             (anchor + 400, anchor + duration)]
    source = alignment([(tokens, times)])
    plan = build(source, Analyzer((ProtectedSpanDTO("w2", source.words[-1].id, "phrase"),)))
    previous, current = plan.chunks
    assert current.word_ids == tuple(word.id for word in source.words[1:])
    assert current.english_text == " ".join(tokens[1:])
    assert (current.source_start_ms, current.start_ms) == ((4000, anchor) if trim else (None, 4000))
    assert current.base_end_ms == anchor + duration
    assert current.budget.base_units == 9 * (current.base_end_ms - current.start_ms) // 1000
    assert current.issues == (("reading.english_cps",) if trim else ())
    assert previous.budget.extension_ms == (500 if trim else 0)
    assert previous.issues == (() if trim else ("timing.short_frame_gap",))
    finding, = chunking_report(plan, {})["findings"]
    assert finding["duration_ms"] == (duration if trim else 4000)


@pytest.mark.parametrize("prefix,body", [
    (["once", "again", "to"], ["check", "these", "figures."]),
    (["to"], ["check", "figures."]),
])
def test_non_initial_lead_trim_requires_short_prefix_and_three_remaining_words(prefix, body):
    tokens = ["Remember", *prefix, *body]
    times = [(0, 4000)] + [(4000 + 200 * i, 4200 + 200 * i) for i in range(len(prefix))]
    times += [(7200 + 500 * i, 7700 + 500 * i) for i in range(len(body))]
    source = alignment([(tokens, times)])
    plan = build(source, Analyzer((ProtectedSpanDTO("w2", source.words[-1].id, "phrase"),)))
    _, current = plan.chunks
    assert current.start_ms == 4000 and current.source_start_ms is None


def test_non_initial_lead_trim_respects_sentence_initial_keep():
    source = alignment([("Please check these figures.".split(),
                         [(0, 200), (2700, 2900), (2900, 3300), (3300, 4100)])])
    plan = build_source_chunks(
        asset_id="synthetic:test:source", alignment=source, source_alignment_sha256="a" * 64,
        media=MediaBoundaryDTO("b" * 64, source.audio_duration_ms, None), analyzer=Analyzer(),
        pause_lead_records=({"id": "s1", "action": "keep", "prefix_word_count": 0, "warning": None},),
    )
    chunk, = plan.chunks
    assert chunk.start_ms == 0 and chunk.source_start_ms is None


def test_syntax_failures_are_not_converted_to_punctuation_fallback():
    class Broken(Analyzer):
        def analyze(self, words):
            raise ValueError("model failed")
    with pytest.raises(ValueError, match="model failed"):
        build(alignment([(["x" * 85], [(0, 2000)])]), Broken())


def tree(label, *children):
    return NS(label=label, children=list(children))


def test_stanza_scores_keep_a_verb_and_pp_together_before_coordinated_vps():
    tagged = [("The", "DT"), ("Earth", "NNP"), ("revolves", "VBZ"), ("around", "IN"),
              ("the", "DT"), ("sun", "NN"), ("and", "CC"), ("circles", "VBZ"), ("stars", "NNS")]
    source = alignment([([text for text, _ in tagged], [(n * 400, n * 400 + 350) for n in range(9)])])
    offset = 0
    tokens = []
    for text, tag in tagged:
        end = offset + len(text)
        tokens.append(NS(text=text, start_char=offset, end_char=end, words=[NS(text=text, xpos=tag)]))
        offset = end + 1
    the, earth, revolves, around, article, sun, and_, circles, stars = (
        tree(tag, tree(text)) for text, tag in tagged
    )
    parse = tree("ROOT", tree("S", tree("NP", the, earth), tree("VP",
        tree("VP", revolves, tree("PP", around, tree("NP", article, sun))), and_,
        tree("VP", circles, tree("NP", stars)),
    )))
    result = analyze_stanza_sentence(source.words, NS(sentences=[NS(tokens=tokens, constituency=parse)]))
    relations = {boundary.offset: boundary.relations for boundary in result.boundaries}
    assert "clause.coordinate" in relations[6]
    assert "subject.predicate" in relations[2]
    assert "phrase.preposition" in relations[3]
    assert "connector.after" in relations[7]
    assert ProtectedSpanDTO("w4", "w6", "stanza.preposition-object-core.v2") in result.protected_spans
    assert not any(span.first_word_id == "w3" for span in result.protected_spans)  # A soft ranking, not a hard span.


def test_exact_token_mapping_handles_contraction_without_word_internal_boundary():
    source = alignment([(["I", "don't", "know."], [(0, 400), (400, 800), (800, 1500)])])
    tokens = [NS(text="I", start_char=0, end_char=1, words=[NS(text="I", xpos="PRP")]),
              NS(text="don't", start_char=2, end_char=7, words=[NS(text="do", xpos="VBP"), NS(text="n't", xpos="RB")]),
              NS(text="know", start_char=8, end_char=12, words=[NS(text="know", xpos="VB")]),
              NS(text=".", start_char=12, end_char=13, words=[NS(text=".", xpos=".")])]
    parse = tree("ROOT", tree("S", *[tree(tag, tree(value)) for value, tag in [("I", "PRP"), ("do", "VBP"), ("n't", "RB"), ("know", "VB"), (".", ".")]]))
    document = NS(sentences=[NS(tokens=tokens, constituency=parse)])
    result = analyze_stanza_sentence(source.words, document)
    assert {boundary.offset for boundary in result.boundaries} == {1, 2}
    assert ProtectedSpanDTO("w2", "w3", "stanza.auxiliary-negation-verb.v2") in result.protected_spans
    tokens[1].end_char = 6
    with pytest.raises(ValueError, match="spans"):
        analyze_stanza_sentence(source.words, document)


def test_asr_provider_ids_do_not_become_cue_or_sentence_boundaries():
    source = alignment([(["If", "prices", "rise."], [(0, 500), (500, 1000), (1000, 2000)])])
    replaced = replace(source, words=tuple(replace(word, asr_word_ids=(f"other{index}",)) for index, word in enumerate(source.words, 1)))
    assert build(source).chunks == build(replaced).chunks


def typed(words, relations=None, spans=(), protections=()):
    return SyntaxAnalysis(tuple(SyntaxBoundary(n, (relations or {}).get(n, ("clause.independent",)))
                                for n in range(1, len(words))), protections, spans)


def test_strong_dependency_cannot_be_redeemed_by_fewer_cues_or_a_larger_gap():
    source = alignment([(["a" * 30] * 4, [(0, 2000), (2020, 4020), (6020, 8020), (8040, 10040)])])
    analysis = typed(source.words, {2: ("predicate.complement", "punctuation")})
    media = MediaBoundaryDTO("b" * 64, source.audio_duration_ms, tuple(range(0, source.audio_duration_ms * 1000, 40000)))
    parts = _split_sentence(source.words, analysis, (), stanza_media=media)
    assert tuple(len(part) for part in parts) == (1, 2, 1)
    assert evaluate_partition(source.words, parts, analysis, media)[0] == 0
    bad = (source.words[:2], source.words[2:])
    assert evaluate_partition(source.words, bad, analysis, media)[0] == 1


def test_one_boundary_with_multiple_structural_labels_is_charged_once():
    source = alignment([(["one", "two"], [(0, 1000), (3000, 4000)])])
    analysis = typed(source.words, {1: ("predicate.complement", "noun.infinitive", "clause.relative",
                                       "evidence.relative.no-comma", "punctuation")})
    score = evaluate_partition(source.words, (source.words[:1], source.words[1:]), analysis)
    assert score[:2] == (1, 0)
    assert score[4:7] == (0, 0, 0)
    assert score[SCORE_FIELDS.index("negative_pause_reward")] == 0  # Neither punctuation nor a long gap buys back the dependency.


def test_cue_mixing_a_dependent_tail_and_new_statement_is_worse_than_three_cues():
    source = alignment([(["word"] * 6, [(n * 1000, (n + 1) * 1000) for n in range(6)])])
    analysis = typed(source.words, spans=(SyntaxSpan(0, 2, "statement"), SyntaxSpan(2, 4, "adverbial"),
                                        SyntaxSpan(4, 6, "statement")))
    mixed = (source.words[:2], source.words[2:])
    complete = (source.words[:2], source.words[2:4], source.words[4:])
    assert evaluate_partition(source.words, complete, analysis) < evaluate_partition(source.words, mixed, analysis)
    assert evaluate_partition(source.words, mixed, analysis)[0] == 1


def test_two_complete_short_statements_in_one_cue_are_not_mixed_fragments():
    source = alignment([(["Yes.", "Fine."], [(0, 1000), (1100, 2100)])])
    analysis = typed(source.words, spans=(SyntaxSpan(0, 1, "statement"), SyntaxSpan(1, 2, "statement")))
    assert evaluate_partition(source.words, (source.words,), analysis)[:2] == (0, 0)


@pytest.mark.parametrize("duration,high,short,deficit", [(100, 1, 1, 734), (249, 1, 1, 585),
                                                        (250, 0, 1, 584), (833, 0, 1, 1), (834, 0, 0, 0)])
def test_flash_shortness_and_deficit_have_explicit_separate_boundaries(duration, high, short, deficit):
    source = alignment([(["Yes."], [(0, duration)])])
    score = evaluate_partition(source.words, (source.words,), typed(source.words))
    assert (score[0], score[2], score[3]) == (high, short, deficit)
    plan = build(source)
    assert len(plan.chunks) == 1 and plan.chunks[0].base_end_ms == duration


def test_micro_gap_differences_in_same_actual_frame_band_do_not_decide():
    scores = []
    for gap in (160, 200):
        source = alignment([(["One.", "Two."], [(0, 1000), (1000 + gap, 2000 + gap)])])
        media = MediaBoundaryDTO("b" * 64, source.audio_duration_ms,
                                 tuple(range(0, source.audio_duration_ms * 1000, 40000)))
        scores.append(evaluate_partition(source.words, (source.words[:1], source.words[1:]), typed(source.words), media))
    assert scores[0] == scores[1]
    assert scores[0][SCORE_FIELDS.index("negative_pause_reward")] == -1


def test_pause_reward_uses_real_frames_not_ms_and_never_rewards_an_unverified_gap():
    source = alignment([(["One.", "Two."], [(0, 1000), (1200, 2200)])])
    analysis = typed(source.words)
    irregular = MediaBoundaryDTO("b" * 64, source.audio_duration_ms, (0, 1000000, 1100000, 1200000))
    parts = (source.words[:1], source.words[1:])
    for media in (irregular, MediaBoundaryDTO("b" * 64, source.audio_duration_ms, None)):
        assert evaluate_partition(source.words, parts, analysis, media)[SCORE_FIELDS.index("negative_pause_reward")] == 0


def test_relative_pause_mad_needs_eight_samples_nonzero_spread_and_is_capped():
    gaps = (0, 0, 1, 1, 2, 2, 3, 8)
    times, start = [], 0
    for gap in (*gaps, 0):
        times.append((start, start + 1000))
        start += 1000 + gap * 40
    source = alignment([(["word"] * len(times), times)])
    media = MediaBoundaryDTO("b" * 64, source.audio_duration_ms,
                             tuple(range(0, source.audio_duration_ms * 1000, 40000)))
    scorer = _PartitionScorer(source.words, typed(source.words), media)
    fixed = _PartitionScorer(source.words, typed(source.words), media, use_relative_gap=False)
    assert scorer.relative_mad > 0
    assert scorer.pause_reward(8, 0) == 2 and fixed.pause_reward(8, 0) == 1
    assert scorer.pause_reward(8, 2) == 0
    short = _PartitionScorer(source.words[:8], typed(source.words[:8]), media)
    assert short.relative_center is None
    equal = alignment([(["word"] * 9, [(n * 1000, (n + 1) * 1000) for n in range(9)])])
    constant = _PartitionScorer(equal.words, typed(equal.words), media)
    assert constant.relative_mad == 0
    assert constant.pause_reward(1, 0) == 0


def test_short_rescue_compares_external_neighbors_in_the_same_global_objective():
    source = alignment([(["aaaaaaa"], [(0, 1000)]), (["b"], [(1020, 1120)]),
                        (["ccc"], [(1140, 2140)])])
    plan = build(source)
    assert [chunk.word_ids for chunk in plan.chunks] == [("w1",), ("w2", "w3")]


def test_malformed_or_duplicate_typed_boundary_fails_instead_of_silently_scoring_it():
    source = alignment([(["longword"] * 11, [(n * 1000, n * 1000 + 900) for n in range(11)])])
    for boundaries in (((1, 0),), (SyntaxBoundary(1, ("ordinary",)), SyntaxBoundary(1, ("punctuation",)))):
        with pytest.raises(ValueError, match="typed canonical"):
            _split_sentence(source.words, SyntaxAnalysis(boundaries, ()), ())


@pytest.mark.parametrize("depths", [(1,), (1, 2, 3), (1, -1), (1, True), (1, 1.5)])
def test_invalid_lca_depth_for_canonical_word_gaps_is_rejected(depths):
    words = alignment([(["we", "can", "run"], [(0, 1000), (1000, 2000), (2000, 3000)])]).words
    with pytest.raises(ValueError):
        _split_sentence(words, replace(typed(words), lca_depth=depths), ())


def test_shallower_lca_breaks_same_grade_ties_before_rhythm_but_after_pause_reward():
    words = alignment([(["x" * n for n in (18, 28, 38)], [(0, 1200), (1200, 3100), (3500, 5800)])]).words
    media = MediaBoundaryDTO("b" * 64, 6000, tuple(range(0, 6000000, 40000)))
    pp = typed(words, {1: ("phrase.preposition",), 2: ("phrase.preposition",)})
    shallow = replace(pp, lca_depth=(1, 5))
    balanced = (words[:2], words[2:])
    assert _split_sentence(words, pp, ()) == balanced
    assert _split_sentence(words, shallow, ()) == (words[:1], words[1:])
    assert _split_sentence(words, shallow, (), stanza_media=media) == balanced
    comma = replace(typed(words, {1: ("phrase.preposition",), 2: ("punctuation",)}), lca_depth=(1, 5))
    assert _split_sentence(words, comma, ()) == balanced


def test_shallow_connector_after_cannot_win_a_tie_against_deeper_strong_dependency():
    words = alignment([(["x" * 30] * 3, [(0, 2000), (2000, 4000), (4000, 6000)])]).words
    analysis = replace(typed(words, {1: ("connector.after",), 2: ("subject.predicate",)}), lca_depth=(1, 6))
    scorer = _PartitionScorer(words, analysis, None)
    depth = SCORE_FIELDS.index("lca_depth")
    assert scorer.cost(1, 3, 0)[depth] > sum(analysis.lca_depth)
    assert scorer.cost(2, 3, 0)[depth] == 6
    assert _split_sentence(words, analysis, ()) == (words[:2], words[2:])


def exhaustive_oracle(words, *, strong=(), forbidden=(), grades=None, depths=(), reading=True, rhythm=True):
    """Independent small-input specification: enumerate every partition, not DP costs."""
    from itertools import product

    choices = []
    for cuts_mask in product((False, True), repeat=len(words) - 1):
        cuts = tuple(n for n, cut in enumerate(cuts_mask, 1) if cut) + (len(words),)
        if any(cut in forbidden for cut in cuts[:-1]):
            continue
        previous, lengths, durations = 0, [], []
        for cut in cuts:
            lengths.append(len(" ".join(word.text for word in words[previous:cut])))
            durations.append(words[cut - 1].end_ms - words[previous].start_ms)
            previous = cut
        if any(length > 84 for length in lengths) or any(duration > 7000 for duration in durations):
            continue
        excess = [max(0, length * 1000 - 20 * duration) if reading else 0
                  for length, duration in zip(lengths, durations)]
        ordinary = [(grades or {}).get(cut, 0) for cut in cuts[:-1] if cut not in strong]
        score = (sum(cut in strong for cut in cuts[:-1]) + sum(duration < 250 for duration in durations),
                 0, sum(duration < 834 for duration in durations),
                 sum(max(0, 834 - duration) for duration in durations),
                 sum(grade == 3 for grade in ordinary), sum(grade == 2 for grade in ordinary),
                 sum(grade == 1 for grade in ordinary), sum(value > 0 for value in excess), sum(excess), 0, len(cuts), 0,
                 sum(depths[cut - 1] for cut in cuts[:-1]) if depths else 0,
                 sum(abs(a - b) for a, b in zip(lengths, lengths[1:])) if rhythm else 0,
                 sum(length * length for length in lengths), cuts)
        choices.append((score, cuts))
    return min(choices)


@pytest.mark.parametrize("reading,rhythm", [(True, True), (True, False), (False, True), (False, False)])
def test_second_order_dp_matches_independent_exhaustive_oracle(reading, rhythm):
    import random

    randomizer = random.Random(1213)
    for _ in range(20):
        lengths = [randomizer.randrange(12, 40) for _ in range(8)]
        source = alignment([(["x" * n for n in lengths], [(n * 1000, n * 1000 + 900) for n in range(8)])])
        analysis = typed(source.words, {1: ("punctuation",), 2: ("predicate.complement",),
                                         4: ("ordinary",), 5: ("clause.interrogative",), 6: ("phrase.preposition",)},
                         protections=(ProtectedSpanDTO("w3", "w4", "confirmed-name"),))
        depths = (4, 1, 6, 3, 2, 1, 3)
        analysis = replace(analysis, lca_depth=depths)
        parts = _split_sentence(source.words, analysis, (), use_gap=False,
                                use_reading=reading, use_rhythm=rhythm)
        oracle, cuts = exhaustive_oracle(source.words, strong=(2,), forbidden=(3,), grades={1: 1, 4: 3, 6: 2},
                                        depths=depths, reading=reading, rhythm=rhythm)
        assert evaluate_partition(source.words, parts, analysis, use_gap=False,
                                  use_reading=reading, use_rhythm=rhythm) == oracle
        assert tuple(sum(len(part) for part in parts[:n]) for n in range(1, len(parts) + 1)) == cuts


def test_rhythm_counterexample_requires_the_previous_cue_in_dp_state():
    lengths = [24, 18, 28, 16, 29, 27, 14, 29]
    source = alignment([(["x" * n for n in lengths], [(n * 1000, n * 1000 + 900) for n in range(8)])])
    analysis = typed(source.words)
    parts = _split_sentence(source.words, analysis, (), use_gap=False, use_reading=False)
    score, cuts = exhaustive_oracle(source.words, reading=False)
    assert cuts == (3, 6, 8) and tuple(len(part) for part in parts) == (3, 3, 2)
    assert evaluate_partition(source.words, parts, analysis, use_gap=False, use_reading=False) == score
    # Collapsing the suffix to a single best(first) path loses this alternative:
    # suffix-internal balance favors (2,3,3), but its incoming transition is worse.
    first_order_trap = (source.words[:2], source.words[2:5], source.words[5:])
    wrong = evaluate_partition(source.words, first_order_trap, analysis, use_gap=False, use_reading=False)
    rhythm = SCORE_FIELDS.index("adjacent_character_rhythm")
    assert score[rhythm] == 32 < wrong[rhythm] == 35


def test_three_frame_gap_is_neutral_even_when_relative_mad_z_is_high():
    gaps = (0, 0, 0, 0, 1, 1, 1, 3)
    times, start = [], 0
    for gap in (*gaps, 0):
        times.append((start, start + 1000))
        start += 1000 + gap * 40
    source = alignment([(["word"] * len(times), times)])
    media = MediaBoundaryDTO("b" * 64, source.audio_duration_ms,
                             tuple(range(0, source.audio_duration_ms * 1000, 40000)))
    scorer = _PartitionScorer(source.words, typed(source.words), media)
    from math import log1p
    assert (log1p(3) - scorer.relative_center) / scorer.relative_mad >= 2
    assert scorer.pause_reward(8, 0) == 0


def test_whole_partition_rescue_retains_each_original_sentences_relative_gap_context():
    specs, start = [], 0
    for gaps in ((0, 0, 1, 1, 2, 2, 3, 8), (30, 40, 50, 60, 70, 80, 90, 100)):
        times = []
        for gap in (*gaps, 5):
            times.append((start, start + 1000))
            start += 1000 + gap * 40
        specs.append((["word"] * 9, times))
    source = alignment(specs)
    media = MediaBoundaryDTO("b" * 64, source.audio_duration_ms,
                             tuple(range(0, source.audio_duration_ms * 1000, 40000)))
    global_scorer = _PartitionScorer(source.words, typed(source.words), media, sentence_ranges=((0, 9), (9, 18)))
    for offset in (0, 9):
        words = source.words[offset:offset + 9]
        local = _PartitionScorer(words, typed(words), media)
        for boundary in range(1, 9):
            assert global_scorer.pause_reward(offset + boundary, 0) == local.pause_reward(boundary, 0)
    assert 9 not in global_scorer.relative_stats  # Cross-sentence gaps only use the fixed frame band.


def test_long_soft_dependency_remains_a_legal_candidate_when_capacity_requires_it():
    source = alignment([(["x" * 50] * 3, [(n * 2000, n * 2000 + 1800) for n in range(3)])])
    analysis = typed(source.words, {1: ("noun.infinitive",),
                                     2: ("clause.relative", "evidence.relative.no-comma")})
    parts = _split_sentence(source.words, analysis, ())
    assert tuple(len(part) for part in parts) == (1, 1, 1)
    score = dict(zip(SCORE_FIELDS, evaluate_partition(source.words, parts, analysis)))
    assert score["high_impact_events"] == 1
    assert score["ordinary_grade1_count"] == 1


def test_new_statement_prefix_and_subject_predicate_at_same_cut_are_one_event():
    source = alignment([(["word"] * 4, [(n * 1000, (n + 1) * 1000) for n in range(4)])])
    analysis = typed(source.words, {3: ("subject.predicate",)},
                         spans=(SyntaxSpan(0, 2, "statement"), SyntaxSpan(2, 4, "statement")))
    parts = (source.words[:3], source.words[3:])
    score = evaluate_partition(source.words, parts, analysis)
    assert score[:2] == (1, 0)
    scorer = _PartitionScorer(source.words, analysis, None)
    assert scorer.cost(0, 3)[0] == 0  # No fee on the left cue's end.
    assert scorer.cost(3, 4, 0)[0] == 1  # Both labels belong to the cut at 3.


def test_mixed_middle_cue_causes_two_independent_cut_events_not_one_cue_maximum():
    source = alignment([(["word"] * 6, [(n * 1000, (n + 1) * 1000) for n in range(6)])])
    analysis = typed(source.words, {1: ("subject.predicate",), 5: ("predicate.complement",)},
                         spans=(SyntaxSpan(0, 2, "statement"), SyntaxSpan(2, 4, "statement"),
                                SyntaxSpan(4, 6, "statement")))
    parts = (source.words[:1], source.words[1:5], source.words[5:])
    assert evaluate_partition(source.words, parts, analysis)[:2] == (2, 0)
    scorer = _PartitionScorer(source.words, analysis, None)
    assert scorer.cost(1, 5, 0)[0] == 1
    assert scorer.cost(5, 6, 1)[0] == 1


def test_flash_and_structural_cut_are_independent_events_even_on_one_cue():
    source = alignment([(["word", "Yes."], [(0, 1000), (1000, 1100)])])
    analysis = typed(source.words, {1: ("subject.predicate",)})
    assert evaluate_partition(source.words, (source.words[:1], source.words[1:]), analysis)[0] == 2


def cut_interaction_oracle(words, statements, strong=(), general=(), *, grades=None, reading=True, rhythm=True):
    """Independent cut-based specification with left/right cue interaction."""
    from itertools import product

    choices = []
    for bits in product((False, True), repeat=len(words) - 1):
        cuts = (0,) + tuple(n for n, bit in enumerate(bits, 1) if bit) + (len(words),)
        lengths = [len(" ".join(word.text for word in words[a:b])) for a, b in zip(cuts, cuts[1:])]
        durations = [words[b - 1].end_ms - words[a].start_ms for a, b in zip(cuts, cuts[1:])]
        if any(length > 84 for length in lengths) or any(duration > 7000 for duration in durations):
            continue
        levels = []
        for previous, cut, following in zip(cuts, cuts[1:], cuts[2:]):
            left_head = any(previous < start < cut < end for start, end in statements)
            right_tail = (any(start < cut < end for start, end in statements)
                          and any(cut < start < following for start, end in statements))
            levels.append(2 if cut in strong or left_head or right_tail else (1 if cut in general else 0))
        excess = [max(0, length * 1000 - 20 * duration) if reading else 0
                  for length, duration in zip(lengths, durations)]
        ordinary = [(grades or {}).get(cut, 0) for cut, level in zip(cuts[1:-1], levels) if not level]
        score = (sum(level == 2 for level in levels) + sum(duration < 250 for duration in durations),
                 sum(level == 1 for level in levels), sum(duration < 834 for duration in durations),
                 sum(max(0, 834 - duration) for duration in durations),
                 sum(grade == 3 for grade in ordinary), sum(grade == 2 for grade in ordinary),
                 sum(grade == 1 for grade in ordinary), sum(value > 0 for value in excess), sum(excess), 0, len(lengths), 0, 0,
                 sum(abs(a - b) for a, b in zip(lengths, lengths[1:])) if rhythm else 0,
                 sum(length * length for length in lengths), cuts[1:])
        choices.append((score, cuts))
    return min(choices)


@pytest.mark.parametrize("reading,rhythm", [(True, True), (True, False), (False, True), (False, False)])
@pytest.mark.parametrize("general_relation", [
    "noun.clause", "attachment.nominal-of", "attachment.coordination", "attachment.adjectival",
])
def test_second_order_dp_matches_cut_interaction_oracle_without_global_dedup_sets(reading, rhythm, general_relation):
    import random

    randomizer = random.Random(1413)
    statements = ((0, 2), (2, 5), (5, 8))
    for _ in range(15):
        lengths = [randomizer.randrange(9, 35) for _ in range(8)]
        source = alignment([(["x" * n for n in lengths], [(n * 1000, n * 1000 + 900) for n in range(8)])])
        analysis = typed(source.words, {1: ("punctuation",), 3: ("subject.predicate",), 4: ("ordinary",),
                                         6: (general_relation,), 7: ("phrase.preposition",)},
                         spans=tuple(SyntaxSpan(first, last, "statement") for first, last in statements))
        oracle, cuts = cut_interaction_oracle(source.words, statements, strong=(3,), general=(6,),
                                               grades={1: 1, 4: 3, 7: 2}, reading=reading, rhythm=rhythm)
        parts = _split_sentence(source.words, analysis, (), use_gap=False,
                                use_reading=reading, use_rhythm=rhythm)
        assert evaluate_partition(source.words, parts, analysis, use_gap=False,
                                  use_reading=reading, use_rhythm=rhythm) == oracle
        assert tuple(sum(len(part) for part in parts[:n]) for n in range(len(parts) + 1)) == cuts


def test_quantity_attachment_is_general_structure_not_washed_away_by_punctuation():
    source = alignment([(["10,", "20,", "30"], [(0, 1000), (1200, 2200), (2300, 3200)])])
    analysis = typed(source.words, {1: ("attachment.quantity", "evidence.quantity.enumeration", "punctuation")})
    parts = (source.words[:1], source.words[1:])
    score = evaluate_partition(source.words, parts, analysis)
    assert score[:2] == (0, 1)
    assert score[4:7] == (0, 0, 0)
    assert _PartitionScorer(source.words, analysis, None).pause_reward(1, 1) == 0


def test_long_quantity_attachment_is_soft_and_not_an_entire_list_hard_protection():
    source = alignment([(["x" * 50] * 3, [(n * 2000, n * 2000 + 1800) for n in range(3)])])
    analysis = typed(source.words, {1: ("attachment.quantity",), 2: ("attachment.quantity",)})
    parts = _split_sentence(source.words, analysis, ())
    assert tuple(len(part) for part in parts) == (1, 1, 1)
    assert evaluate_partition(source.words, parts, analysis)[:2] == (0, 2)


@pytest.mark.parametrize("marker", ["so", "And", "therefore", "as a result"])
def test_owned_marker_span_allows_a_later_split_but_marker_cannot_be_left_behind(marker):
    tokens = marker.split() + "the company will expand, and its patient shareholders will benefit over many years.".split()
    times, start = [], 0
    for n in range(len(tokens)):
        duration = 1000 if n == 0 else 400
        times.append((start, start + duration))
        start += duration
    source = alignment([(tokens, times)])
    marker_end, split = len(marker.split()), len(marker.split()) + 4
    analysis = typed(source.words, {marker_end: ("connector.after",), split: ("clause.coordinate",)},
                         spans=(SyntaxSpan(0, len(tokens), "statement"),))
    legitimate = (source.words[:split], source.words[split:])
    stranded_marker = (source.words[:marker_end], source.words[marker_end:])
    assert evaluate_partition(source.words, legitimate, analysis)[0] == 0
    assert evaluate_partition(source.words, stranded_marker, analysis)[0] == 1


@pytest.mark.parametrize("cuts", [(6,), (1,)])
def test_owned_connector_does_not_hide_true_old_statement_head_or_tail_mixing(cuts):
    source = alignment([(["word"] * 10, [(n * 1000, (n + 1) * 1000) for n in range(10)])])
    # The second statement includes its marker at 2, but must not swallow the old statement.
    analysis = typed(source.words, spans=(SyntaxSpan(0, 2, "statement"), SyntaxSpan(2, 10, "statement")))
    edges = (0,) + cuts + (len(source.words),)
    parts = tuple(source.words[first:last] for first, last in zip(edges, edges[1:]))
    assert evaluate_partition(source.words, parts, analysis)[0] == 1


def test_s16_shape_owned_and_allows_future_assuming_without_a_false_mixing_charge():
    tokens = "And there are going to be lots of years in the future assuming I live long enough, we will have plenty of down years.".split()
    source = alignment([(tokens, [(n * 400, (n + 1) * 400) for n in range(len(tokens))])])
    assuming, we = tokens.index("assuming"), tokens.index("we")
    analysis = typed(source.words, {1: ("connector.after",), assuming: ("clause.adverbial",)},
                         spans=(SyntaxSpan(0, we, "statement"), SyntaxSpan(assuming, we, "adverbial")))
    good = (source.words[:assuming], source.words[assuming:])
    bad = (source.words[:1], source.words[1:assuming], source.words[assuming:])
    assert evaluate_partition(source.words, good, analysis)[0] == 0
    assert evaluate_partition(source.words, bad, analysis)[0] == 1


@pytest.mark.parametrize("obsolete", ["attachment.scope", "attachment.frequency", "attachment.temporal"])
def test_retired_lexical_attachments_no_longer_influence_ranking(obsolete):
    assert _structural_level((obsolete,)) == 0
    assert _ordinary_grade((obsolete,)) == 3


def test_bare_prepositions_rank_between_punctuation_and_ordinary_boundaries():
    assert _ordinary_grade(("ordinary",)) == 3
    assert _ordinary_grade(("unrecognised.evidence",)) == 3
    assert _ordinary_grade(("phrase.preposition",)) == 2
    assert _ordinary_grade(("subject.predicate.long-np",)) == 1
    assert _ordinary_grade(("phrase.preposition", "punctuation")) == 1
    assert _ordinary_grade(("punctuation",)) == 1
    assert _ordinary_grade(("clause.independent",)) == 0
    # A known dependency remains in its independent structural tier, not this grade.
    source = alignment([(["one", "two"], [(0, 1000), (1000, 2000)])])
    analysis = typed(source.words, {1: ("subject.predicate", "punctuation")})
    assert evaluate_partition(source.words, (source.words[:1], source.words[1:]), analysis)[:2] == (1, 0)


@pytest.mark.parametrize("left,right,word_step", [
    ("And it took us a long time to,", "at least partially, correct that.", 700),
    ("a enormously sound investment,", "as long as they're an investment,", 850),
], ids=["part1-s293", "part1-s373"])
def test_punctuated_adverbial_attachment_returns_the_cut_to_the_comma(left, right, word_step):
    tokens = left.split() + right.split()
    words = alignment([(tokens, [(n * word_step, (n + 1) * word_step - 50) for n in range(len(tokens))])]).words
    cut = len(left.split())
    relations = ("punctuation", "attachment.adverbial")
    boundaries = tuple(SyntaxBoundary(n, relations if n == cut else ("punctuation",))
                       for n, token in enumerate(tokens[:-1], 1) if token.endswith(","))
    analysis = SyntaxAnalysis(boundaries, ())
    assert _structural_level(relations) == 0
    assert _ordinary_grade(relations) == 1
    assert _split_sentence(words, analysis, ()) == (words[:cut], words[cut:])


@pytest.mark.parametrize("left,right,punctuation", [
    ("But the truth is,", "if you owned the businesses you liked", ("punctuation",)),
    ("if you'll put up the next slide", "that we are now a better country", ()),
    ("the degree of what's happened", "we said, essentially, when you buy", ()),
    ('or whoever it was,"', "If the facts change, I change my mind.", ()),
], ids=["part1-s421", "part1-s287", "part2-s641", "part2-s965"])
def test_adverbial_clause_conflict_uses_the_good_boundary_rank(left, right, punctuation):
    tokens = left.split() + right.split()
    words = alignment([(tokens, [(n * 400, (n + 1) * 400) for n in range(len(tokens))])]).words
    cut = len(left.split())
    relations = ("clause.adverbial", "predicate.complement", *punctuation)
    analysis = SyntaxAnalysis((SyntaxBoundary(cut, relations),), ())
    assert _structural_level(relations) == 0
    assert _ordinary_grade(relations) == 0
    assert evaluate_partition(words, (words[:cut], words[cut:]), analysis)[:7] == (0,) * 7


@pytest.mark.parametrize("extra_relations", [
    ("connector.after",), ("subject.predicate",), ("noun.infinitive",),
])
def test_adverbial_clause_conflict_still_preserves_other_strong_relations(extra_relations):
    words = alignment([(["and", "if", "we", "can"], [(n * 1000, (n + 1) * 1000) for n in range(4)])]).words
    relations = ("clause.adverbial", "predicate.complement", *extra_relations)
    analysis = SyntaxAnalysis((SyntaxBoundary(1, relations),), ())
    assert _structural_level(("clause.adverbial", *extra_relations)) == 2
    assert _structural_level(relations) == 2
    assert evaluate_partition(words, (words[:1], words[1:]), analysis)[:7] == (1, 0, 0, 0, 0, 0, 0)


@pytest.mark.parametrize("relation", [
    "attachment.quantity", "attachment.nominal-of", "attachment.coordination", "attachment.adjectival", "noun.clause",
])
def test_level_one_relations_survive_a_punctuated_adverbial_downgrade(relation):
    assert _structural_level((relation, "punctuation", "attachment.adverbial",
                              "clause.adverbial", "predicate.complement")) == 1


@pytest.mark.parametrize("tokens,relations,level", [
    (("people", "who", "invest"), ("clause.relative", "evidence.relative.subject-embedded"), 1),
    (("people,", "who", "invest"), ("clause.relative", "evidence.relative.subject-embedded", "punctuation"), 1),
    (("works", "quite", "well"), ("attachment.adverbial",), 1),
    (("and,", "very", "quickly"), ("attachment.adverbial", "connector.after", "punctuation"), 2),
    (("said,", "that", "works"), ("predicate.complement", "punctuation"), 2),
])
def test_weak_attachment_rules_require_the_right_evidence_and_preserve_strong_relations(tokens, relations, level):
    words = alignment([(tokens, [(0, 1000), (1000, 2000), (2000, 3000)])]).words
    analysis = SyntaxAnalysis((SyntaxBoundary(1, relations),), ())
    assert _structural_level(relations) == level
    assert evaluate_partition(words, (words[:1], words[1:]), analysis)[:7] == (
        int(level == 2), int(level == 1), 0, 0, 0, 0, 0,
    )


@pytest.mark.parametrize("relations,grade", [
    (("clause.relative", "evidence.relative.no-comma"), 1),
    (("clause.relative", "evidence.relative.comma", "punctuation"), 0),
    (("attachment.adverbial", "punctuation"), 1),
])
def test_non_subject_relative_and_punctuated_adverbial_are_high_boundaries(relations, grade):
    assert _structural_level(relations) == 0
    assert _ordinary_grade(relations) == grade


def test_bare_pp_scores_between_punctuation_and_ordinary():
    tokens = "Look again, even, here for five years.".split()
    times = [(0, 833), *((n * 1000, (n + 1) * 1000) for n in range(1, len(tokens)))]
    words = alignment([(tokens, times)]).words
    analysis = typed(words, {1: ("clause.independent",), 2: ("punctuation",),
                             3: ("phrase.preposition",), 4: ("ordinary",),
                             5: ("attachment.quantity",), 6: ("predicate.complement",)})
    short, punctuation, pp, ordinary, level_one, level_two = (
        evaluate_partition(words, (words[:cut], words[cut:]), analysis) for cut in range(1, len(words))
    )
    assert punctuation < pp < ordinary < short < level_one < level_two


def test_better_ordinary_syntax_can_win_over_lower_cps_burden_without_disabling_cps():
    source = alignment([(["x" * 30] * 3, [(0, 2000), (2010, 3010), (3430, 5430)])])
    analysis = typed(source.words, {1: ("phrase.preposition",), 2: ("punctuation",)})
    syntax_good = (source.words[:2], source.words[2:])
    cps_good = (source.words[:1], source.words[1:])
    syntax_score = evaluate_partition(source.words, syntax_good, analysis, use_gap=False)
    cps_score = evaluate_partition(source.words, cps_good, analysis, use_gap=False)
    assert dict(zip(SCORE_FIELDS, syntax_score))["cps_exceed_cue_count"] == 1
    assert dict(zip(SCORE_FIELDS, cps_score))["cps_exceed_cue_count"] == 0
    assert syntax_score < cps_score
    assert _split_sentence(source.words, analysis, (), use_gap=False) == syntax_good


def test_cps_is_still_a_tiebreaker_when_the_syntax_tiers_are_equal():
    source = alignment([(["x" * 30] * 3, [(0, 2000), (2010, 3010), (3430, 5430)])])
    analysis = typed(source.words, {1: ("phrase.preposition",), 2: ("phrase.preposition",)})
    assert _split_sentence(source.words, analysis, (), use_gap=False) == (source.words[:1], source.words[1:])


def test_two_bare_pp_cuts_outrank_one_ordinary_cut_but_not_by_fragmenting_every_word():
    source = alignment([(["x" * 30] * 4, [(n * 2000, (n + 1) * 2000) for n in range(4)])])
    analysis = typed(source.words, {1: ("phrase.preposition",), 2: ("ordinary",), 3: ("phrase.preposition",)})
    coherent = (source.words[:2], source.words[2:])
    fragments = tuple((word,) for word in source.words)
    score = evaluate_partition(source.words, coherent, analysis, use_gap=False)
    assert dict(zip(SCORE_FIELDS, score))["ordinary_grade3_count"] == 1
    assert dict(zip(SCORE_FIELDS, score))["ordinary_grade2_count"] == 0
    assert score < evaluate_partition(source.words, fragments, analysis, use_gap=False)
    pp_cuts = (source.words[:1], source.words[1:3], source.words[3:])
    assert evaluate_partition(source.words, pp_cuts, analysis, use_gap=False) < score
    assert _split_sentence(source.words, analysis, (), use_gap=False) == pp_cuts


def test_interrogative_entry_is_low_and_uses_the_unchanged_ordered_fields():
    source = alignment([(["Question,", "would"], [(0, 1000), (1160, 2160)])])
    media = MediaBoundaryDTO("b" * 64, source.audio_duration_ms,
                             tuple(range(0, source.audio_duration_ms * 1000, 40000)))
    analysis = typed(source.words, {1: ("clause.interrogative", "punctuation")})
    score = evaluate_partition(source.words, (source.words[:1], source.words[1:]), analysis, media)
    named = dict(zip(SCORE_FIELDS, score))
    assert (named["high_impact_events"], named["ordinary_structure_events"],
            named["ordinary_grade1_count"], named["ordinary_grade2_count"]) == (0, 0, 0, 0)
    assert named["negative_pause_reward"] == -1
    assert chunking_policy()["score_fields"] == list(SCORE_FIELDS)
    assert SCORE_FIELDS.index("ordinary_grade1_count") < SCORE_FIELDS.index("cps_exceed_cue_count")


def test_interrogative_good_label_does_not_wash_away_a_true_strong_dependency():
    source = alignment([(["would", "you"], [(0, 1000), (1160, 2160)])])
    analysis = typed(source.words, {1: ("clause.interrogative", "subject.predicate", "punctuation")})
    assert evaluate_partition(source.words, (source.words[:1], source.words[1:]), analysis)[:2] == (1, 0)


def test_uncertain_noun_clause_stays_general_even_with_punctuation_and_good_label():
    source = alignment([(["claim,", "they"], [(0, 1000), (1160, 2160)])])
    analysis = typed(source.words, {1: ("noun.clause", "clause.interrogative", "punctuation")})
    assert evaluate_partition(source.words, (source.words[:1], source.words[1:]), analysis)[:2] == (0, 1)


def test_noun_clause_attachment_is_soft_when_capacity_requires_a_split():
    source = alignment([(["x" * 50] * 3, [(n * 2000, n * 2000 + 1800) for n in range(3)])])
    analysis = typed(source.words, {1: ("noun.clause",), 2: ("clause.interrogative",)})
    parts = _split_sentence(source.words, analysis, ())
    assert tuple(len(part) for part in parts) == (1, 1, 1)
    assert evaluate_partition(source.words, parts, analysis)[:2] == (0, 1)


def test_nominal_of_is_one_general_event_not_an_extra_preposition_or_punctuation_fee():
    source = alignment([(["rate", "of"], [(0, 1000), (1160, 2160)])])
    analysis = typed(source.words, {1: ("attachment.nominal-of", "phrase.preposition", "punctuation")})
    score = evaluate_partition(source.words, (source.words[:1], source.words[1:]), analysis)
    assert score[:2] == (0, 1)
    assert score[4:7] == (0, 0, 0)


def test_unannotated_verbal_or_other_preposition_boundary_is_not_a_nominal_attachment():
    source = alignment([(["think", "of"], [(0, 1000), (1160, 2160)])])
    analysis = typed(source.words, {1: ("phrase.preposition",)})
    score = evaluate_partition(source.words, (source.words[:1], source.words[1:]), analysis)
    assert score[:2] == (0, 0)
    assert score[4:7] == (0, 1, 0)


def test_long_nominal_of_attachment_is_still_a_legal_soft_cut_when_capacity_requires_it():
    source = alignment([(["x" * 50] * 3, [(n * 2000, n * 2000 + 1800) for n in range(3)])])
    analysis = typed(source.words, {1: ("attachment.nominal-of",), 2: ("attachment.nominal-of",)})
    parts = _split_sentence(source.words, analysis, ())
    assert tuple(len(part) for part in parts) == (1, 1, 1)
    assert evaluate_partition(source.words, parts, analysis)[:2] == (0, 2)
    assert tuple(word.id for part in parts for word in part) == tuple(word.id for word in source.words)


@pytest.mark.parametrize("relation", [
    "attachment.coordination", "attachment.adjectival",
])
def test_local_unit_attachment_is_one_general_event_and_never_overrides_strong_evidence(relation):
    source = alignment([(["left", "right"], [(0, 1000), (1160, 2160)])])
    analysis = typed(source.words, {1: (relation, "punctuation", "clause.independent")})
    parts = (source.words[:1], source.words[1:])
    score = evaluate_partition(source.words, parts, analysis)
    assert score[:2] == (0, 1)
    assert score[4:7] == (0, 0, 0)
    strong = typed(source.words, {1: (relation, "subject.predicate", "punctuation")})
    assert evaluate_partition(source.words, parts, strong)[:2] == (1, 0)


@pytest.mark.parametrize("relation", [
    "attachment.coordination", "attachment.adjectival",
])
def test_local_soft_attachment_does_not_become_a_long_hard_protection(relation):
    source = alignment([(["x" * 50] * 3, [(n * 2000, n * 2000 + 1800) for n in range(3)])])
    analysis = typed(source.words, {1: (relation,), 2: (relation,)})
    parts = _split_sentence(source.words, analysis, ())
    assert tuple(len(part) for part in parts) == (1, 1, 1)
    assert evaluate_partition(source.words, parts, analysis)[:2] == (0, 2)
    assert tuple(word.id for part in parts for word in part) == tuple(word.id for word in source.words)


@pytest.mark.parametrize("tokens", [("those", "times"), ("Times", "report"), ("from", "London"),
                                    ("income", "overseas"), ("actually,", "all"), ("related", "to"), ("proud", "of")])
def test_unannotated_words_do_not_invent_local_attachment_relations(tokens):
    source = alignment([(tokens, [(0, 1000), (1160, 2160)])])
    analysis = typed(source.words, {1: ("ordinary",)})
    assert evaluate_partition(source.words, (source.words[:1], source.words[1:]), analysis)[:2] == (0, 0)
