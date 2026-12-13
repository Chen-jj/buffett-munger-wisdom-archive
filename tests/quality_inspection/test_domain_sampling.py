from dataclasses import replace
from pathlib import PurePath

import pytest

from quality_inspection.domain.models import CueRecord, PreflightCueMetric
from quality_inspection.domain.sampling import select_preview_clips


def _cue(index, start, length=1_000, chinese="字幕"):
    return CueRecord(
        f"c{index}", (f"w{index}",), (f"s{index}",), "Subtitle", chinese,
        start, start + length, start + length, (f"k{index}",),
    )


def _metric(cue, chinese, english, lines=(1, 1)):
    return PreflightCueMetric(
        cue.cue_id, cue.start_ms, cue.final_end_ms, cue.start_ms, cue.final_end_ms,
        *lines, chinese, english, 100.0, True,
    )


def _hit(cue, code):
    return {"cue_id": cue.cue_id, "start_ms": cue.start_ms, "end_ms": cue.final_end_ms, "codes": [code]}


def _sample(**overrides):
    inputs = {
        "asset_id": "archive:item-2025",
        "duration_ms": 700_000,
        "cues": (),
        "alignment_sentences": (),
        "cue_metrics": (),
        "style_hits": [],
        "number_mismatch_hits": [],
        "postprocessing_windows": [],
    }
    inputs.update(overrides)
    return select_preview_clips(**inputs)


@pytest.mark.parametrize("duration", [65_000, 240_001, 299_999])
def test_short_media_uses_single_full_preview(duration):
    cue = _cue(1, 500)
    clips = _sample(duration_ms=duration, cues=(cue,), style_hits=[_hit(cue, "forbidden_dash")])

    assert len(clips) == 1
    clip = clips[0]
    assert (clip.start_ms, clip.end_ms) == (0, duration)
    assert clip.output_filename == "clip_01_full_preview.mp4"
    assert clip.cue_ids == ("c1",)


@pytest.mark.parametrize(
    ("duration", "excluded"),
    [(300_000, 30_000), (745_000, 74_500), (900_000, 90_000), (900_001, 300_000), (1_200_000, 300_000)],
)
def test_continuous_selection_keeps_one_segment_inside_each_body_third(duration, excluded):
    clips = _sample(duration_ms=duration)
    third_boundaries = [excluded + (duration - 2 * excluded) * i // 3 for i in range(4)]

    assert len(clips) == 3
    for index, clip in enumerate(clips, 1):
        assert clip.category == "B"
        assert third_boundaries[index - 1] <= clip.start_ms < clip.end_ms <= third_boundaries[index]
        assert 30_000 <= clip.end_ms - clip.start_ms <= 45_000
        assert clip.output_filename == f"clip_{index:02d}_continuous_{index}.mp4"


def test_continuous_selection_snaps_to_available_sentence_and_cue_edges():
    initial = _sample()
    boundaries = [initial[0].start_ms + 100, initial[0].end_ms + 100]
    cue_start, cue_end = initial[1].start_ms + 100, initial[1].end_ms + 100
    cue = _cue(1, cue_start, cue_end - cue_start)
    clips = _sample(cues=(cue,), alignment_sentences=({"start_ms": boundaries[0], "end_ms": boundaries[1]},))
    continuous = [clip for clip in clips if clip.category == "B"]

    assert (continuous[0].start_ms, continuous[0].end_ms) == tuple(boundaries)
    assert (continuous[1].start_ms, continuous[1].end_ms) == (cue_start, cue_end)
    assert continuous[1].cue_ids == ("c1",)


def test_layout_selection_shares_a_slot_for_both_width_extremes_and_samples_four_lines():
    wide, four_lines, weaker = (_cue(index, index * 45_000) for index in (1, 2, 3))
    clips = _sample(
        cues=(wide, four_lines, weaker),
        cue_metrics=(_metric(wide, 200, 300), _metric(four_lines, 100, 200, (2, 2)), _metric(weaker, 110, 150)),
    )
    layout = [clip for clip in clips if "widest_chinese_line" in clip.trigger_codes or "four_line_layout" in clip.trigger_codes]

    assert [clip.cue_ids for clip in layout] == [("c1",), ("c2",)]
    assert {"widest_chinese_line", "widest_english_line"} <= set(layout[0].trigger_codes)
    assert layout[1].dimension == "layout_extreme"


def test_four_line_metric_breaks_width_ties():
    earlier, four_lines, widest_english = (_cue(index, index * 45_000) for index in (1, 2, 3))
    clips = _sample(
        cues=(earlier, four_lines, widest_english),
        cue_metrics=(
            _metric(earlier, 200, 200),
            _metric(four_lines, 200, 250, (2, 2)),
            _metric(widest_english, 180, 300),
        ),
    )
    layout = [clip for clip in clips if clip.dimension == "layout_extreme"]

    assert [clip.cue_ids for clip in layout] == [("c2",), ("c3",)]
    assert set(layout[0].trigger_codes) == {"widest_chinese_line", "four_line_layout"}
    assert layout[1].trigger_codes == ("widest_english_line",)


def test_reading_selection_uses_half_units_per_second_and_strict_short_cutoff():
    widest = _cue(1, 50_000, 4_000, "甲" * 8)
    fastest = _cue(2, 110_000, 1_000, "甲" * 5)
    flash = _cue(3, 170_000, 833, "甲")
    at_cutoff = _cue(4, 230_000, 834, "甲")
    risk = [clip for clip in _sample(cues=(widest, fastest, flash, at_cutoff)) if clip.category == "A"]

    assert [(clip.dimension, clip.cue_ids, clip.trigger_codes) for clip in risk] == [
        ("reading_flash_extreme", ("c2",), ("highest_chinese_cps",)),
        ("reading_flash_extreme", ("c3",), ("short_cue",)),
    ]
    cutoff_only = _sample(cues=(at_cutoff,))
    assert not any("short_cue" in clip.trigger_codes for clip in cutoff_only)


@pytest.mark.parametrize("gap, risk_count", [(9_999, 1), (10_000, 1), (10_001, 2)])
def test_risk_context_merge_uses_the_padded_window_gap(gap, risk_count):
    first = _cue(1, 100_000)
    second = _cue(2, first.start_ms + 8_000 + gap)
    clips = _sample(cues=(first, second), style_hits=[_hit(second, "forbidden_dash")])
    risk = [clip for clip in clips if clip.category == "A"]

    assert len(risk) == risk_count
    assert all(any(clip.start_ms <= cue.start_ms < cue.final_end_ms <= clip.end_ms for clip in risk)
               for cue in (first, second))
    if risk_count == 1:
        assert risk[0].cue_ids == ("c1", "c2")
        assert risk[0].trigger_codes == ("highest_chinese_cps", "forbidden_dash")
        assert risk[0].end_ms - risk[0].start_ms <= 30_000


def test_risk_merge_splits_long_chains_without_losing_targets():
    cues = tuple(_cue(index, 82_000 + index * 18_000) for index in (1, 2, 3))
    clips = _sample(cues=cues, style_hits=[_hit(cue, "forbidden_dash") for cue in cues[1:]])
    risk = [clip for clip in clips if clip.category == "A"]

    assert len(risk) == 2
    assert all(clip.end_ms - clip.start_ms <= 30_000 for clip in risk)
    for cue in cues:
        clip = next(clip for clip in risk if cue.cue_id in clip.cue_ids)
        assert clip.start_ms <= cue.start_ms < cue.final_end_ms <= clip.end_ms


def test_trimming_merged_context_preserves_original_adjacency():
    cues = tuple(_cue(index, start) for index, start in enumerate((100_000, 113_000, 129_000), 1))
    clips = _sample(cues=cues, style_hits=[_hit(cue, "forbidden_dash") for cue in cues[1:]])
    risk = [clip for clip in clips if clip.category == "A"]

    assert len(risk) == 1
    assert risk[0].cue_ids == ("c1", "c2", "c3")
    assert (risk[0].start_ms, risk[0].end_ms) == (100_000, 130_000)


def test_risk_selection_snaps_to_sentences_and_clamps_at_media_edges():
    head = _cue(1, 500)
    center = _cue(2, 100_000)
    tail = _cue(3, 699_500, 500)
    clips = _sample(
        cues=(head, center, tail),
        alignment_sentences=(
            {"start_ms": 0, "end_ms": 9_000},
            {"start_ms": 96_000, "end_ms": 105_000},
            {"start_ms": 692_000, "end_ms": 700_000},
        ),
        style_hits=[_hit(head, "forbidden_dash"), _hit(center, "semicolon_used")],
    )
    risk = [clip for clip in clips if clip.category == "A"]

    assert [(clip.start_ms, clip.end_ms) for clip in risk] == [
        (0, 9_000), (96_000, 105_000), (692_000, 700_000),
    ]


def test_number_and_style_caps_leave_zero_style_slots_when_style_is_clean():
    cues = tuple(_cue(index, index * 45_000) for index in range(1, 8))
    number_hits = [_hit(cue, "number_mismatch") for cue in reversed(cues[1:4])]
    style_hits = [_hit(cue, "forbidden_dash") for cue in reversed(cues[4:])]
    clean = _sample(cues=cues, number_mismatch_hits=number_hits)
    with_style = _sample(cues=cues, number_mismatch_hits=number_hits, style_hits=style_hits)

    assert [clip.cue_ids for clip in clean if clip.dimension == "number_unit_cross_screen"] == [("c2",), ("c3",)]
    assert [clip.cue_ids for clip in with_style if clip.dimension == "adr0033_style_residual"] == [("c5",), ("c6",)]
    assert not any(clip.dimension == "adr0033_style_residual" for clip in clean)
    assert len(with_style) == len(clean) + 2


def test_postprocessing_selection_uses_applied_change_evidence_and_word_ranges():
    cues = tuple(_cue(index, index * 55_000) for index in range(1, 8))
    windows = [
        {"cue_ids": ["c2"], "retained_initial_draft": True, "text_changed": True},
        {"cue_ids": ["c3"], "retained_initial_draft": False, "judge_decision": {"decision": "keep"}},
        {"cue_ids": ["c4"], "retained_initial_draft": False, "text_changed": False,
         "judge_decision": {"decision": "revise_text"}},
        {"first_word_id": "w5", "last_word_id": "w5", "retained_initial_draft": False,
         "judge_decision": {"decision": "adjust_boundary"}, "triggers": ["T3", "T6"]},
        {"cue_ids": ["c6"], "text_changed": True},
        {"cue_ids": ["c7"], "boundary_changed": True},
    ]
    clips = _sample(cues=cues, postprocessing_windows=windows)
    postprocessing = [clip for clip in clips if clip.dimension == "adr0034_postprocessing_change"]

    assert [clip.cue_ids for clip in postprocessing] == [("c5",), ("c6",)]
    assert postprocessing[0].trigger_codes == ("T3", "T6")


def test_omitted_source_still_gets_audio_preview_from_sentence_boundaries():
    clips = _sample(
        alignment_sentences=({
            "first_word_id": "w8", "last_word_id": "w8", "start_ms": 200_000, "end_ms": 200_500,
        },),
        postprocessing_windows=[{
            "first_word_id": "w8", "last_word_id": "w8", "judge_decision": {"decision": "omit"},
            "retained_initial_draft": False, "triggers": ["T8"],
        }],
    )
    risk = [clip for clip in clips if clip.category == "A"]

    assert len(risk) == 1
    assert risk[0].start_ms <= 200_000 < 200_500 <= risk[0].end_ms
    assert risk[0].cue_ids == ()
    assert risk[0].trigger_codes == ("T8",)


def test_postprocessing_preview_covers_cues_extending_past_the_edit_window():
    first = _cue(1, 40_000)
    edited = _cue(2, 100_000, 8_000)
    clips = _sample(cues=(first, edited), postprocessing_windows=[{
        "cue_ids": ["c2"], "start_ms": 105_500, "end_ms": 106_000, "text_changed": True,
    }])
    edit = next(clip for clip in clips if clip.dimension == "adr0034_postprocessing_change")

    assert edit.start_ms <= edited.start_ms < edited.final_end_ms <= edit.end_ms


def test_maximum_clip_count_and_budget_with_all_risk_dimensions():
    cues = tuple(
        _cue(index, index * 60_000, 833 if index == 4 else 9_000, "甲" * (100 if index == 3 else 1))
        for index in range(1, 11)
    )
    overrides = {
        "asset_id": "../../unsafe/name",
        "duration_ms": 1_200_000,
        "cues": cues,
        "alignment_sentences": tuple(
            {"start_ms": cue.start_ms - 3_000, "end_ms": cue.start_ms + 12_000} for cue in cues
        ),
        "cue_metrics": (_metric(cues[0], 300, 100), _metric(cues[1], 100, 300)),
        "number_mismatch_hits": [_hit(cue, "number_mismatch") for cue in cues[4:6]],
        "style_hits": [_hit(cue, "forbidden_dash") for cue in cues[6:8]],
        "postprocessing_windows": [{"cue_ids": [cue.cue_id], "boundary_changed": True} for cue in cues[8:]],
    }
    clips = _sample(**overrides)
    risk = [clip for clip in clips if clip.category == "A"]
    continuous = [clip for clip in clips if clip.category == "B"]

    assert len(risk) == 10
    assert len(continuous) == 3
    assert len(clips) == 13
    assert sum(clip.end_ms - clip.start_ms for clip in clips) == 240_000
    assert all(clip.end_ms - clip.start_ms == 30_000 for clip in continuous)
    assert all(clip.end_ms - clip.start_ms == 15_000 for clip in risk)
    assert len({clip.output_filename for clip in clips}) == 13
    assert all(PurePath(clip.output_filename).name == clip.output_filename for clip in clips)
    assert clips == _sample(**overrides)


def test_over_budget_risk_is_pruned_to_reserve_three_body_clips():
    clips = _sample(postprocessing_windows=[
        {"start_ms": 100_000, "end_ms": 260_000, "text_changed": True, "triggers": ["T1"]},
        {"start_ms": 460_000, "end_ms": 462_000, "text_changed": True, "triggers": ["T2"]},
    ])

    assert [clip.trigger_codes for clip in clips if clip.category == "A"] == [("T2",)]
    assert sum(clip.category == "B" for clip in clips) == 3
    assert sum(clip.end_ms - clip.start_ms for clip in clips) <= 240_000


def test_continuous_selection_depends_on_asset_id():
    assert _sample(asset_id="item-a") != _sample(asset_id="item-b")


def test_risk_and_continuous_clips_snap_outside_display_groups():
    first_continuous = _sample()[0]
    group_start = first_continuous.start_ms - 1000
    cues = (
        replace(_cue(1, group_start, 700, "甲" * 8), chinese_display_group_id="dg1"),
        replace(_cue(2, group_start + 1100, 1200, "甲" * 8), chinese_display_group_id="dg1"),
        _cue(3, 400_000, 1_000, "甲" * 5),
    )
    clips = _sample(cues=cues, alignment_sentences=(
        {"start_ms": first_continuous.start_ms, "end_ms": first_continuous.end_ms},
        {"start_ms": group_start + 600, "end_ms": group_start + 1000},
    ), postprocessing_windows=[
        {"cue_ids": ["c2"], "pass": 2, "triggers": ["display_merge"], "changed": True},
    ])
    group_end = cues[1].final_end_ms
    for clip in clips:
        assert not group_start < clip.start_ms < group_end
        assert not group_start < clip.end_ms < group_end
    [merge] = [clip for clip in clips if "display_merge" in clip.trigger_codes]
    assert merge.start_ms <= group_start < group_end <= merge.end_ms
    assert merge.cue_ids == ("c1", "c2")
    fastest, = (clip for clip in clips if "highest_chinese_cps" in clip.trigger_codes)
    assert fastest.cue_ids == ("c3",)
    assert len([clip for clip in clips if clip.category == "B"]) == 3


def test_postprocessing_sampling_reserves_a_slot_for_applied_pass_two():
    cues = tuple(_cue(index, index * 60_000) for index in range(1, 4))
    clips = _sample(cues=cues, postprocessing_windows=[
        {"cue_ids": ["c1"], "triggers": ["T1"], "changed": True},
        {"cue_ids": ["c2"], "triggers": ["T6"], "changed": True},
        {"cue_ids": ["c3"], "triggers": ["display_merge"], "pass": 2, "changed": True},
    ])
    sampled_codes = {code for clip in clips for code in clip.trigger_codes}
    assert sampled_codes == {"highest_chinese_cps", "T1", "display_merge"}
