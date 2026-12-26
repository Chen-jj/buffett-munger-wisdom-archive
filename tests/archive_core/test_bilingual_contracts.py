"""Pure current contracts: identity, exact coverage and mechanical timing only."""

from dataclasses import replace
import json

import pytest

from archive_core.application import build_pipeline_run_path
from archive_core.domain import AssetId
from archive_core.interfaces import (
    BoundarySource, BoundaryStatus, MatchType, OmittedCueDTO, SourceAlignmentDTO,
    SourceSectionDTO, SourceSentenceDTO, TextSource, TimedWordDTO, TimingSource,
)
from archive_core.interfaces.bilingual import (
    ArtifactEvidenceDTO, ChunkTranslationDTO, ChunkTranslationResultDTO, FinalBilingualDraftDTO,
    FinalCueDTO, MediaBoundaryDTO, ProtectedSpanDTO, ReadingBudgetDTO,
    SourceChunkDTO, SourceChunkPlanDTO, StageManifestDTO, chinese_display_groups,
)
from archive_core.interfaces.bilingual_timing import (
    chinese_half_units, empty_frame_count, english_characters, maximum_extension_ms,
)
from tests.support.current_bilingual import alignment as support_alignment, source_plan


HASH = "a" * 64


def inputs():
    words = tuple(TimedWordDTO(f"w{n}", text, start, end, (f"aw{n}",), (), MatchType.ASR_ONLY,
                              TextSource.ASR, TimingSource.ACOUSTIC_ALIGNMENT)
                  for n, (text, start, end) in enumerate((("Hello", 0, 400), ("world.", 500, 1000)), 1))
    sentence = SourceSentenceDTO("s1", "w1", "w2", 0, 1000, "Hello world.", None,
                                 TextSource.ASR, BoundarySource.FUSED_PUNCTUATION, BoundaryStatus.INFERRED)
    alignment = SourceAlignmentDTO("en", 3000, words, (sentence,), ())
    media = MediaBoundaryDTO(HASH, 3000, tuple(range(0, 3000000, 40000)))
    chunk = SourceChunkDTO("k1", ("w1", "w2"), ("s1",), "Hello world.", 0, 1000,
                           ReadingBudgetDTO(9, 13, 500), ())
    chunks = SourceChunkPlanDTO("test:group:item", HASH, media, {"version": "test"},
                               {"version": "test"}, (chunk,), (), ())
    translation = ChunkTranslationResultDTO(chunks.asset_id, HASH, HASH,
                                           (ChunkTranslationDTO("k1", "你好，世界。"),), ())
    cue = FinalCueDTO("c1", chunk.word_ids, chunk.sentence_ids, chunk.english_text, "你好，世界。",
                      0, 1000, 1200, ("k1",))
    draft = FinalBilingualDraftDTO(chunks.asset_id, HASH, HASH, HASH, media, {"version": "test"},
                                   (cue,), (), ({"code": "pending.semantic"},))
    return alignment, chunks, translation, draft


def inputs_with_omission():
    alignment, chunks, translation, draft = inputs()
    omitted = OmittedCueDTO(("w1",), ("s1",), "Hello", "你好", ("k1",), 0, 400, "hesitation")
    cue = replace(draft.cues[0], word_ids=("w2",), english_text="world.", chinese_text="世界。", start_ms=500)
    return alignment, chunks, translation, replace(draft, cues=(cue,), omitted_cues=(omitted,))


@pytest.mark.parametrize("position", range(1, 4))
def test_new_artifacts_round_trip_and_cross_validate(position):
    alignment, chunks, translation, draft = inputs()
    value = (chunks, translation, draft)[position - 1]
    assert type(value).from_dict(json.loads(json.dumps(value.to_dict()))) == value
    chunks.validate_against_alignment(alignment)
    translation.validate_against_inputs(alignment, chunks)
    draft.validate_against_inputs(alignment, chunks, translation)


@pytest.mark.parametrize("factory", (inputs, inputs_with_omission))
def test_final_draft_round_trips_omissions_as_json_array(factory):
    alignment, chunks, translation, draft = factory()
    data = json.loads(json.dumps(draft.to_dict(), ensure_ascii=False))
    assert data["omitted_cues"] == [cue.to_dict() for cue in draft.omitted_cues]
    restored = FinalBilingualDraftDTO.from_dict(data)
    assert restored == draft
    restored.validate_against_inputs(alignment, chunks, translation)


def test_final_draft_rejects_old_schema_and_missing_omission_evidence():
    data = inputs()[3].to_dict()
    with pytest.raises(ValueError, match="unsupported final draft schema"):
        FinalBilingualDraftDTO.from_dict({**data, "schema_version": "subtitle.final-draft.v1"})
    data.pop("omitted_cues")
    with pytest.raises(ValueError, match="missing"):
        FinalBilingualDraftDTO.from_dict(data)


def display_inputs():
    alignment, chunks, translation, draft = inputs()
    first = replace(draft.cues[0], word_ids=("w1",), english_text="Hello", base_end_ms=400,
                    final_end_ms=400, chinese_display_group_id="dg1")
    second = replace(draft.cues[0], id="c2", word_ids=("w2",), english_text="world.", start_ms=500,
                     chinese_display_group_id="dg1")
    return alignment, chunks, translation, replace(draft, cues=(first, second))


def test_shared_chinese_group_roundtrips_exact_text_and_acoustic_word_anchors():
    alignment, chunks, translation, draft = display_inputs()
    restored = FinalBilingualDraftDTO.from_dict(draft.to_dict())
    assert restored == draft
    assert chinese_display_groups(restored.cues) == (draft.cues,)
    restored.validate_against_inputs(alignment, chunks, translation)


@pytest.mark.parametrize(("change", "error"), (
    ({"chinese_text": "不同"}, "identical Chinese text"),
    ({"word_ids": ("w3",)}, "adjacent"),
    ({"sentence_ids": ("s3",)}, "continuous source sentence chain"),
    ({"base_end_ms": 7001, "final_end_ms": 7001}, "exceed 7000 ms"),
    ({"chinese_display_group_id": None}, "consecutive cues"),
))
def test_display_groups_reject_malformed_members(change, error):
    draft = display_inputs()[3]
    with pytest.raises(ValueError, match=error):
        replace(draft, media=replace(draft.media, duration_ms=9000),
                cues=(draft.cues[0], replace(draft.cues[1], **change)))


def test_display_group_allows_three_screens_and_preserves_ungrouped_singletons():
    draft = display_inputs()[3]
    first, second = draft.cues
    third = replace(second, id="c3", word_ids=("w3",), start_ms=1300, base_end_ms=1600, final_end_ms=1600)
    fourth = replace(third, id="c4", word_ids=("w4",), start_ms=1600, base_end_ms=2000, final_end_ms=2000,
                     chinese_display_group_id=None)
    extended = replace(draft, cues=(first, second, third, fourth))
    assert chinese_display_groups(extended.cues) == ((first, second, third), (fourth,))
    with pytest.raises(ValueError, match="contiguous"):
        chinese_display_groups((*extended.cues, first, second))
    with pytest.raises(ValueError, match="in order"):
        chinese_display_groups(tuple(replace(cue, chinese_display_group_id="dg2") for cue in draft.cues))


def test_display_group_cannot_skip_an_omitted_source_word():
    draft = display_inputs()[3]
    first, second = draft.cues
    omitted = OmittedCueDTO(("w2",), ("s1",), "world.", "世界", ("k1",), 500, 1000, "hesitation")
    second = replace(second, word_ids=("w3",), start_ms=1100, base_end_ms=1600, final_end_ms=1600)
    with pytest.raises(ValueError, match="cannot cross omissions"):
        replace(draft, cues=(first, second), omitted_cues=(omitted,))


@pytest.mark.parametrize(("boundary", "error"), (
    ("known", "different known speakers"), ("anonymous", "different speaker groups"),
    ("transition", "speaker change"), ("section", "section boundaries"),
))
def test_group_union_cannot_cross_speaker_or_section_boundaries(boundary, error):
    alignment = support_alignment(sections=False, last_speaker=None)
    sentences = alignment.sentences
    if boundary == "known":
        sentences = (replace(sentences[0], speaker_label="BUFFETT"), replace(sentences[1], speaker_label="MUNGER"))
    elif boundary == "anonymous":
        sentences = (replace(sentences[0], speaker_group="spk1"), replace(sentences[1], speaker_group="spk2"))
    elif boundary == "transition":
        sentences = (replace(sentences[0], boundary_source=BoundarySource.SPEAKER_CHANGE), sentences[1])
    else:
        alignment = replace(alignment, sections=(SourceSectionDTO("sec1", "", "s1", "s1"),
                                                 SourceSectionDTO("sec2", "", "s2", "s2")))
    alignment = replace(alignment, sentences=sentences)
    draft = source_plan()
    chunks = SourceChunkPlanDTO(draft.asset_id, draft.source_alignment_sha256, draft.media, {"version": "test"},
                               {"version": "test"}, tuple(
        SourceChunkDTO(cue.initial_chunk_ids[0], cue.word_ids, cue.sentence_ids, cue.english_text,
                       cue.start_ms, cue.base_end_ms, ReadingBudgetDTO(9, 13, 500), ()) for cue in draft.cues
    ), (), ())
    translation = ChunkTranslationResultDTO(draft.asset_id, draft.source_alignment_sha256, draft.source_chunks_sha256,
                                           tuple(ChunkTranslationDTO(cue.initial_chunk_ids[0], cue.chinese_text)
                                                 for cue in draft.cues), ())
    draft.validate_against_inputs(alignment, chunks, translation)
    merged = replace(draft, cues=tuple(replace(cue, chinese_display_group_id="dg1", chinese_text="同意")
                                       for cue in draft.cues))
    with pytest.raises(ValueError, match=error):
        merged.validate_against_inputs(alignment, chunks, translation)


@pytest.mark.parametrize("value", (None, {}, "", [None]))
def test_final_draft_rejects_invalid_omitted_cues_json(value):
    data = inputs()[3].to_dict()
    data["omitted_cues"] = value
    with pytest.raises(ValueError):
        FinalBilingualDraftDTO.from_dict(data)


@pytest.mark.parametrize("present", (True, False))
def test_final_draft_rejects_unknown_fields_with_or_without_omissions(present):
    data = inputs_with_omission()[3].to_dict()
    if not present:
        del data["omitted_cues"]
    with pytest.raises(ValueError, match="unknown fields"):
        FinalBilingualDraftDTO.from_dict({**data, "extra": True})


def test_omitted_cue_rejects_missing_and_unknown_fields():
    data = inputs_with_omission()[3].omitted_cues[0].to_dict()
    with pytest.raises(ValueError, match="missing or unknown fields"):
        OmittedCueDTO.from_dict({**data, "extra": True})
    del data["reason"]
    with pytest.raises(ValueError, match="missing or unknown fields"):
        OmittedCueDTO.from_dict(data)


@pytest.mark.parametrize("field,value", (
    ("word_ids", ()), ("word_ids", ("w2", "w1")), ("word_ids", ("w1", "w3")), ("word_ids", ("w01",)),
    ("sentence_ids", ()), ("sentence_ids", ("s1", "s1")), ("sentence_ids", ("s0",)),
    ("initial_chunk_ids", ()), ("initial_chunk_ids", ("k1", "k1")), ("initial_chunk_ids", ("c1",)),
    ("english_text", "Hello\nworld"), ("initial_chinese_text", " "), ("start_ms", True),
    ("start_ms", 401), ("start_ms", 400), ("end_ms", 0), ("reason", " "),
))
def test_omitted_cue_rejects_invalid_fields(field, value):
    data = inputs_with_omission()[3].omitted_cues[0].to_dict()
    with pytest.raises(ValueError):
        OmittedCueDTO.from_dict({**data, field: value})


def test_final_draft_rejects_missing_source_words_without_omission():
    alignment, chunks, translation, draft = inputs_with_omission()
    with pytest.raises(ValueError, match="covered in order exactly once"):
        replace(draft, omitted_cues=()).validate_against_inputs(alignment, chunks, translation)


def test_final_draft_rejects_rendered_and_omitted_word_overlap():
    draft = inputs()[3]
    omitted = inputs_with_omission()[3].omitted_cues[0]
    with pytest.raises(ValueError, match="word IDs must be disjoint"):
        replace(draft, omitted_cues=(omitted,))


def test_final_draft_checks_omission_order_overlap_and_media_bounds():
    draft = inputs_with_omission()[3]
    first = draft.omitted_cues[0]
    second = replace(first, word_ids=("w2",), english_text="world.", start_ms=500, end_ms=1000)
    assert replace(draft, cues=(), omitted_cues=[first, second]).omitted_cues == (first, second)
    for omissions in ((second, first), (first, first), (replace(first, end_ms=draft.media.duration_ms + 1),)):
        with pytest.raises(ValueError, match="omitted cues must be ordered, non-overlapping and within media"):
            replace(draft, cues=(), omitted_cues=omissions)


def test_final_draft_rejects_protected_span_split_by_omission():
    alignment, chunks, translation, draft = inputs_with_omission()
    chunks = replace(chunks, protected_spans=(ProtectedSpanDTO("w1", "w2", "protected phrase"),))
    with pytest.raises(ValueError, match="final boundary breaks a known protected span"):
        draft.validate_against_inputs(alignment, chunks, translation)


@pytest.mark.parametrize("changes,error", (
    ({"initial_chunk_ids": ("k2",)}, "initial chunk provenance"),
    ({"english_text": "Hi"}, "English must be reconstructed"),
    ({"sentence_ids": ("s2",)}, "sentence IDs do not match"),
    ({"start_ms": 1}, "source timing anchors"),
    ({"end_ms": 399}, "source timing anchors"),
))
def test_omission_must_preserve_source_anchors_and_chunk_provenance(changes, error):
    alignment, chunks, translation, draft = inputs_with_omission()
    bad = replace(draft, omitted_cues=(replace(draft.omitted_cues[0], **changes),))
    with pytest.raises(ValueError, match=error):
        bad.validate_against_inputs(alignment, chunks, translation)


def test_rendered_cue_can_extend_across_an_omitted_window():
    alignment = support_alignment(sections=False)
    draft = source_plan()
    source_cues = draft.cues
    chunks = SourceChunkPlanDTO(draft.asset_id, draft.source_alignment_sha256, draft.media, {"version": "test"},
                               {"version": "test"}, tuple(
        SourceChunkDTO(cue.initial_chunk_ids[0], cue.word_ids, cue.sentence_ids, cue.english_text,
                       cue.start_ms, cue.base_end_ms, ReadingBudgetDTO(9, 13, 500), ()) for cue in source_cues
    ), (), ())
    translation = ChunkTranslationResultDTO(draft.asset_id, draft.source_alignment_sha256, draft.source_chunks_sha256,
                                           tuple(ChunkTranslationDTO(cue.initial_chunk_ids[0], cue.chinese_text)
                                                 for cue in source_cues), ())
    omitted = OmittedCueDTO(("w2",), ("s1",), "agree.", "同意。", ("k1",), 400, 1000, "test omission")
    rendered = replace(source_cues[0], word_ids=("w1",), english_text="We", chinese_text="我们",
                       base_end_ms=350, final_end_ms=650)
    replace(draft, cues=(rendered, source_cues[1]), omitted_cues=(omitted,)).validate_against_inputs(alignment, chunks, translation)


@pytest.mark.parametrize("position", range(1, 4))
@pytest.mark.parametrize("mutation", ("extra", "missing", "version"))
def test_new_artifacts_reject_legacy_unknown_or_partial_shapes(position, mutation):
    value = inputs()[position]
    data = value.to_dict()
    if mutation == "extra":
        data["legacy"] = True
    elif mutation == "missing":
        del data["asset_id"]
    else:
        data["schema_version"] = "old.v1"
    with pytest.raises(ValueError):
        type(value).from_dict(data)


@pytest.mark.parametrize("changes", ({"word_ids": ("w1",)}, {"english_text": "Hello there."},
                                      {"start_ms": 1}, {"sentence_ids": ("s2",)}))
def test_source_chunks_cannot_change_source(changes):
    alignment, chunks, _, _ = inputs()
    wrong = replace(chunks, chunks=(replace(chunks.chunks[0], **changes),))
    with pytest.raises(ValueError):
        wrong.validate_against_alignment(alignment)


def pause_inputs(action="trim_start", *, spoken=999, gap=2500, second_gap=1500):
    alignment, chunks, translation, draft = inputs()
    start = spoken + gap
    rest = start + 100 + second_gap
    text = ("Well", "uh", "the", "show", "continues.")
    starts = (0, start, rest, rest + 300, rest + 600)
    words = tuple(replace(alignment.words[0], id=f"w{i}", text=value, start_ms=at,
                          end_ms=spoken if i == 1 else at + 100, asr_word_ids=(f"aw{i}",))
                  for i, (value, at) in enumerate(zip(text, starts), 1))
    end = words[-1].end_ms
    sentence = replace(alignment.sentences[0], last_word_id="w5", end_ms=end, text=" ".join(text))
    alignment = replace(alignment, audio_duration_ms=end, words=words, sentences=(sentence,))
    media = replace(chunks.media, duration_ms=end)
    trim = action == "trim_start"
    ids = tuple(word.id for word in words)
    count = 1 if trim else 2
    chunk = replace(chunks.chunks[0], word_ids=ids if trim else ids[2:],
                    english_text=" ".join(text if trim else text[2:]), start_ms=starts[count],
                    source_start_ms=0 if trim else None, base_end_ms=end)
    chunks = replace(chunks, media=media, chunks=(chunk,), omitted_word_ranges=() if trim else (ids[:2],),
                     pause_lead_records=({"id": "s1", "action": action, "prefix_word_count": count},))
    cue = replace(draft.cues[0], word_ids=chunk.word_ids, english_text=chunk.english_text,
                  start_ms=chunk.start_ms, base_end_ms=end, final_end_ms=end)
    return alignment, chunks, translation, replace(draft, media=media, cues=(cue,))


@pytest.mark.parametrize("action", ["trim_start", "omit_prefix"])
def test_pause_lead_contract_round_trip_and_draft_provenance(action):
    alignment, chunks, translation, draft = pause_inputs(action)
    restored = SourceChunkPlanDTO.from_dict(json.loads(json.dumps(chunks.to_dict())))
    assert restored == chunks
    draft.validate_against_inputs(alignment, restored, translation)
    with pytest.raises(ValueError, match="anchors"):
        replace(draft, cues=(replace(draft.cues[0], start_ms=0),)).validate_against_inputs(
            alignment, restored, translation)
    with pytest.raises(ValueError, match="unsupported"):
        replace(restored, schema_version="subtitle.source-chunks.v1")


@pytest.mark.parametrize("changes", [{"spoken": 1000}, {"gap": 2499}])
def test_trim_checks_acoustic_evidence_and_speech_budget(changes):
    alignment, chunks, _, _ = pause_inputs(**changes)
    with pytest.raises(ValueError, match="trimmed"):
        chunks.validate_against_alignment(alignment)


@pytest.mark.parametrize("change", [{"source_start_ms": 1}, {"source_start_ms": None}, {"start_ms": 3500}])
def test_trim_cannot_move_or_discard_source_anchor(change):
    alignment, chunks, _, _ = pause_inputs()
    with pytest.raises(ValueError):
        replace(chunks, chunks=(replace(chunks.chunks[0], **change),)).validate_against_alignment(alignment)


@pytest.mark.parametrize("ranges", [None, (), (("w1", "w3"),), (("w2",),), (("w1", "w2", "w3"),),
                                    (("w1", "w2"), ("w1",)), (("w1",), ("w2",))])
def test_lead_omission_cannot_hide_corrupt_coverage(ranges):
    alignment, chunks, _, _ = pause_inputs("omit_prefix")
    with pytest.raises(ValueError):
        replace(chunks, omitted_word_ranges=ranges).validate_against_alignment(alignment)


def test_second_omitted_word_must_be_followed_by_a_marked_pause():
    alignment, chunks, _, _ = pause_inputs("omit_prefix", second_gap=1499)
    with pytest.raises(ValueError, match="opening pause"):
        chunks.validate_against_alignment(alignment)


def test_final_chinese_is_not_required_to_be_initial_translation_slice():
    alignment, chunks, translation, draft = inputs()
    revised = replace(draft, cues=(replace(draft.cues[0], chinese_text="大家好。"),))
    revised.validate_against_inputs(alignment, chunks, translation)


@pytest.mark.parametrize("changes", ({"final_end_ms": 1501}, {"final_end_ms": 999},
                                      {"word_ids": ("w1", "w3")}, {"chinese_text": " "}))
def test_final_cue_rejects_hard_correctness_errors(changes):
    with pytest.raises(ValueError):
        replace(inputs()[3].cues[0], **changes)


def test_final_preserves_initial_chunk_provenance():
    alignment, chunks, translation, draft = inputs()
    with pytest.raises(ValueError, match="provenance"):
        replace(draft, cues=(replace(draft.cues[0], initial_chunk_ids=("k2",)),)).validate_against_inputs(alignment, chunks, translation)


def test_protected_spans_and_analysis_references_are_validated():
    alignment, chunks, _, _ = inputs()
    with pytest.raises(ValueError, match="unknown"):
        replace(chunks, protected_spans=(ProtectedSpanDTO("w1", "w3", "name"),)).validate_against_alignment(alignment)
    with pytest.raises(ValueError, match="unknown"):
        replace(chunks, analyzed_sentence_ids=("s2",)).validate_against_alignment(alignment)


@pytest.mark.parametrize("text,half_units", (("中文", 4), ("Coca-Cola", 2), ("See’s", 2), ("12%", 3),
                                            ("中 Latin word，", 8), ("a\u0301", 2), (" ", 0)))
def test_frozen_chinese_mixed_count(text, half_units):
    assert chinese_half_units(text) == half_units


def test_english_count_includes_spaces_punctuation_and_codepoints():
    assert english_characters("a b.") == 4
    assert english_characters("e\u0301") == 2


@pytest.mark.parametrize("end,next_start,count", ((1000, 1000, 0), (1000, 1040, 1), (1000, 1080, 2), (1001, 1080, 1)))
def test_actual_frame_half_open_count(end, next_start, count):
    assert empty_frame_count(inputs()[1].media, end, next_start) == count


def test_actual_frame_borrowing_floors_second_last_reserved_pts():
    media = MediaBoundaryDTO(HASH, 3000, (1000123, 1040123, 1080123, 1120123, 1160123))
    assert maximum_extension_ms(media, 0, 1000, 1161) == 120
    assert maximum_extension_ms(media, 0, 1000, 1041) == 0
    assert maximum_extension_ms(replace(media, frame_timestamps_us=None), 0, 1000, 2000) == 0
    assert maximum_extension_ms(replace(media, frame_timestamps_us=None), 0, 1000, None) == 500
    assert empty_frame_count(replace(media, frame_timestamps_us=None), 1000, 2000) is None
    with pytest.raises(ValueError, match="overlap"):
        empty_frame_count(media, 1000, 999)


@pytest.mark.parametrize("frames", ((0, 0), (2, 1), (-1,), (3000000,), (True,), ()))
def test_frame_evidence_rejects_invalid_timestamps(frames):
    with pytest.raises(ValueError):
        MediaBoundaryDTO(HASH, 3000, frames)


def test_stage_manifest_roundtrip_and_strict_evidence():
    evidence = ArtifactEvidenceDTO("/tmp/source.json", 10, HASH)
    manifest = StageManifestDTO("translation", "test:group:item", {"source": evidence},
                                {"result": replace(evidence, path="/tmp/result.json")}, {"version": "x"},
                                "2026-11-05T00:00:00Z", {"provider_calls": 0})
    assert StageManifestDTO.from_dict(manifest.to_dict()) == manifest
    with pytest.raises(ValueError):
        replace(manifest, inputs={})
    assert replace(manifest, stage="acquisition", inputs={}).inputs == {}
    with pytest.raises(ValueError):
        replace(manifest, identity={"x": float("nan")})
    with pytest.raises(ValueError):
        replace(manifest, execution={"provider_calls": True})
    with pytest.raises(ValueError):
        replace(manifest, status="failed")


@pytest.mark.parametrize("run_id", ("../x", "x/y", "", "/tmp", "a.b"))
def test_run_path_rejects_unsafe_ids(run_id):
    with pytest.raises(ValueError):
        build_pipeline_run_path(AssetId("test", "group", "item"), "/tmp", run_id)


def test_run_path_uses_workspace_contract_without_io():
    assert str(build_pipeline_run_path(AssetId("test", "group", "item"), "/tmp", "run-1")) == "/tmp/test_group_item/pipeline_runs/run-1"
