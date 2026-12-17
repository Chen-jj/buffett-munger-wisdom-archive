"""Pure visual layout with fake pixel measurement and complete grapheme segmentation."""

from dataclasses import replace
from pathlib import Path

import pytest
import regex
import yaml

from archive_core.interfaces import (
    RenderBoundsDTO, RenderLineMetricsDTO, RenderProfileDTO,
)
from archive_core.interfaces.rendering import english_line_pitch
from subtitle_rendering.domain import layout
from subtitle_rendering.domain.layout import (
    NUMERIC_UNIT_RULES_VERSION, NUMERIC_UNITS, UNICODE_CLASSIFICATION_VERSION, build_render_plan,
    candidate_break_offsets, choose_visual_layout, layout_cue, protected_spans,
    round_half_up_scaled, scale_profile,
)
from subtitle_rendering.domain.models import LayoutError, profile_from_config
from subtitle_rendering.domain.validation import validate_render_plan
from tests.support.render_contracts import render_plan as contract_plan
from tests.support.current_bilingual import source_plan


from tests.support.render_layout import Measurer, Segments, display_merge_plan


def choose(text, language="chinese", width=70, measurer=None):
    return choose_visual_layout(text, language, 30, 2, 1, width, measurer or Measurer(), Segments())


def plan(measurer=None):
    base = contract_plan()
    return build_render_plan(
        asset_id=base.asset_id, inputs=base.inputs, input_media=base.input_media,
        source_plan=source_plan(), profile=base.profile,
        font=replace(base.font, measurement_adapter_version=base.font.measurement_adapter_version + ";" + Segments.version + ";" + UNICODE_CLASSIFICATION_VERSION),
        tools=base.tools, measurer=measurer or Measurer(), segmenter=Segments(),
    )


@pytest.mark.parametrize(("base", "pixels", "reference", "expected"), (
    (1, 1, 2, 1), (1, 5, 2, 3), (1, 3, 2, 2), (2, 1, 4, 1),
    (30, 360, 360, 30), (30, 1080, 360, 90), (1, 359, 360, 1),
    (0, 360, 360, 0), (10**25, 360, 360, 10**25),
))
def test_scaling_is_exact_integer_half_up(base, pixels, reference, expected):
    assert round_half_up_scaled(base, pixels, reference) == expected


@pytest.mark.parametrize("args", ((True, 1, 1), (1, False, 1), (1, 1, True), (1.0, 1, 1), (-1, 1, 1), (1, 0, 1)))
def test_scaling_rejects_invalid_or_bool_values(args):
    with pytest.raises(ValueError):
        round_half_up_scaled(*args)


@pytest.mark.parametrize(("width", "height", "values", "bounds", "resolution"), (
    (1920, 1080, (144, 124, 290, 60, 36, 2.5, 2.0, 2.2, 6, False), (144, 666, 1776, 956), (1920, 1080)),
    (1280, 720, (96, 83, 193, 40, 24, 1.67, 1.33, 1.47, 4, False), (96, 444, 1184, 637), (1280, 720)),
    (640, 360, (96, 83, 193, 40, 24, 1.67, 1.33, 1.47, 4, False), (96, 444, 1184, 637), (1280, 720)),
    (320, 180, (96, 83, 193, 40, 24, 1.67, 1.33, 1.47, 4, False), (96, 444, 1184, 637), (1280, 720)),
    (1440, 1080, (79, 124, 290, 54, 32, 2.5, 2.0, 2.2, 6, True), (79, 666, 1361, 956), (1440, 1080)),
    (480, 360, (53, 83, 193, 36, 22, 1.67, 1.33, 1.47, 4, True), (53, 444, 907, 637), (960, 720)),
))
def test_scaled_profile_uses_real_resolution_and_safe_rectangle(width, height, values, bounds, resolution):
    style, safe = scale_profile(RenderProfileDTO(), width, height)
    assert (style.horizontal_margin, style.vertical_margin, style.maximum_subtitle_height,
            style.chinese_font_size, style.english_font_size, style.chinese_outline_width,
            style.english_outline_width, style.shadow, style.zh_en_gap, style.narrow_aspect_applied) == values
    assert safe == RenderBoundsDTO(*bounds)
    assert (style.play_res_x, style.play_res_y) == resolution


def test_tiny_resolution_fails_without_shrinking_fonts_to_zero():
    with pytest.raises(LayoutError, match="safe area"):
        scale_profile(RenderProfileDTO(), 1, 720)


@pytest.mark.parametrize("token", (
    "A\u0301", "👩\u200d💻", "✈\ufe0f", "🇨🇳", "👍🏽", "👨\u200d👩\u200d👧\u200d👦", "क्\u200dष", "각",
))
def test_complete_unicode_graphemes_are_not_split(token):
    text = "甲" + token + "乙"
    assert regex.fullmatch(r"\X", token) is not None
    assert candidate_break_offsets(text, "chinese", Segments()) == (1, len(text) - 1)


@pytest.mark.parametrize("token", (
    "Buffett", "Munger", "O'Reilly", "O’Reilly", "Coca-Cola", "non‑executive", "Berkshire",
    "Café", "A\u0301BC", "U.S.A", "A123", "ＡＢＣ",
))
def test_latin_words_apostrophes_hyphens_and_accents_are_protected(token):
    text = "甲" + token + "乙"
    offsets = candidate_break_offsets(text, "chinese", Segments())
    assert 1 in offsets and len(text) - 1 in offsets
    assert not any(1 < offset < len(text) - 1 for offset in offsets)


@pytest.mark.parametrize("token", (
    "12,345.67", "9:30", "2026-10-24", "1/2", "$1,234.50", "￥１２３．４５", "−3.5%",
    "3.5亿美元", "20个百分点", "10km/h", "10kg/m²", "36°C", "3小时", "5千克", "2平方米",
    "2026年", "24日", "10bps", "15μm", "3.2‰", "5万", "1,234公斤", "-$1.50", "+￥123", "1.2e-3kg",
    "8盎司", "8000万份", "8盎司装", "500毫升装", "500ml装",
))
def test_numeric_separators_and_tight_recognized_units_are_not_split(token):
    text = "甲" + token + "乙"
    offsets = candidate_break_offsets(text, "chinese", Segments())
    assert not any(1 < offset < len(text) - 1 for offset in offsets), (token, offsets, protected_spans(text))


def test_numeric_units_table_has_frozen_version_and_common_multi_character_units():
    assert NUMERIC_UNIT_RULES_VERSION == "numeric-units.v2"
    assert {"美元", "人民币", "平方公里", "平方米", "千克", "毫秒", "百分点", "摄氏度", "盎司", "份"} <= set(NUMERIC_UNITS)
    assert RenderProfileDTO().layout_version == "pixel-wrap.v6"


def test_adjacent_serving_count_and_ounce_amount_each_keep_their_tight_unit():
    text = "8000万份8盎司装的软饮料"
    offsets = candidate_break_offsets(text, "chinese", Segments())
    assert 6 in offsets  # Between the complete quantity and serving-size tokens.
    assert not any(0 < offset < 6 or 6 < offset < 9 for offset in offsets)


def test_packaging_suffix_only_attaches_to_a_recognized_quantity_unit():
    text = "500毫升装的饮料"
    offsets = candidate_break_offsets(text, "chinese", Segments())
    assert len("500毫升装") in offsets
    assert len("500毫升装的") in offsets
    assert not any(0 < offset < len("500毫升装") for offset in offsets)
    assert 1 in candidate_break_offsets("3装饰物", "chinese", Segments())
    assert 1 in candidate_break_offsets("3盒装的饮料", "chinese", Segments())


@pytest.mark.parametrize("unit", NUMERIC_UNITS)
def test_every_frozen_multi_or_single_character_unit_is_preserved(unit):
    text = "甲10" + unit + "乙"
    assert not any(1 < offset < len(text) - 1 for offset in candidate_break_offsets(text, "chinese", Segments()))


def test_fixed_unit_recognition_does_not_claim_arbitrary_chinese_semantics():
    offsets = candidate_break_offsets("3米长的桌子", "chinese", Segments())
    assert 1 not in offsets
    assert 2 in offsets  # Unit 米 is protected; the following prose remains available.


def test_english_breaks_only_at_existing_whitespace_and_keeps_it_in_raw_slices():
    text = "Coca-Cola isn't small."
    offsets = candidate_break_offsets(text, "english", Segments())
    assert offsets == (10, 16)
    result = choose_visual_layout(text, "english", 20, 2, 1, 165, Measurer(), Segments())
    pieces = (text[:result.break_offsets[0]], text[result.break_offsets[0]:])
    assert "".join(pieces) == text
    assert pieces[0].endswith(" ")
    assert all(offset in offsets for offset in result.break_offsets)


@pytest.mark.parametrize("text", ("Supercalifragilisticexpialidocious", "Very-long-unsplittable-word"))
def test_english_long_word_never_gets_split_or_hyphenated(text):
    with pytest.raises(LayoutError, match="two visual lines"):
        choose(text, "english", width=70)


def test_single_line_fit_beats_strong_boundary_split():
    assert choose("甲乙。丙丁", width=100).break_offsets == ()
    assert choose("one. two", "english", width=100).break_offsets == ()
    assert choose("谢谢。Deck先生", width=200).break_offsets == ()
    assert choose("Yeah. yeah.", "english", width=200).break_offsets == ()
    assert choose("甲乙。丙丁", width=40).break_offsets == (3,)
    assert choose("one. two", "english", width=60).break_offsets == (5,)


def test_no_break_has_zero_penalty_so_weak_or_ordinary_break_does_not_win_needlessly():
    assert choose("甲乙，丙丁", width=100).break_offsets == ()
    assert choose("甲乙丙丁", width=100).break_offsets == ()
    assert choose("one two", "english", width=100).break_offsets == ()


def test_boundary_priority_precedes_width_optimization():
    text = "甲乙。丙丁戊己庚辛"
    assert choose(text, width=80).break_offsets == (3,)
    # A more balanced ordinary split cannot outrank an available strong boundary.


@pytest.mark.parametrize("text", ("甲乙）丙丁", "甲乙，丙丁", "甲（乙丙丁", "甲【乙丙丁"))
def test_chosen_lines_never_start_with_closing_or_end_with_opening_punctuation(text):
    result = choose(text, width=45)
    boundaries = (0, *result.break_offsets, len(text))
    pieces = tuple(text[start:end] for start, end in zip(boundaries, boundaries[1:]))
    assert layout._punctuation_problem_count(pieces, "chinese") == 0
    assert "".join(pieces) == text


@pytest.mark.parametrize("text", ("）甲乙", "甲乙（"))
def test_impossible_original_edge_punctuation_is_controlled_failure(text):
    with pytest.raises(LayoutError):
        choose(text, width=1000)


@pytest.mark.parametrize(("chinese", "english", "chinese_lines", "english_lines"), (
    ("短句", "one", 1, 1), ("甲乙丙丁戊己庚辛", "one", 2, 1),
    ("短句", "one two", 1, 2), ("甲乙丙丁戊己庚辛", "one two", 2, 2),
))
def test_one_or_two_per_language_produces_two_to_four_bilingual_lines(chinese, english, chinese_lines, english_lines):
    style, _ = scale_profile(RenderProfileDTO(), 1920, 1080)
    safe = RenderBoundsDTO(925, 666, 995, 956)
    source = replace(source_plan().cues[0], chinese_text=chinese, english_text=english)
    measurer = Measurer()
    cue = layout_cue(source, style, safe, measurer, Segments())
    assert len(cue.chinese_lines) == chinese_lines
    assert len(cue.english_lines) == english_lines
    assert len(cue.chinese_lines) + len(cue.english_lines) <= 4
    assert safe.contains(cue.expected_bounds)
    actual_chinese, actual_english = cue.visual_lines(source)
    assert "".join(actual_chinese) == chinese and "".join(actual_english) == english
    assert cue.start_ms == source.start_ms and cue.end_ms == source.end_ms
    assert {call[1] for call in measurer.calls} == {36, 60}
    assert {call[2:] for call in measurer.calls} == {(2.5, 2.2), (2.0, 2.2)}


def test_cannot_fit_two_chinese_lines_without_changing_text_or_font():
    with pytest.raises(LayoutError, match="two visual lines"):
        choose("甲" * 20, width=70)


def test_display_group_reserves_an_english_line_of_empty_height_in_the_second_screen():
    result, source = display_merge_plan()
    first, second = result.cues
    assert [len(cue.english_lines) for cue in result.cues] == [2, 1]
    assert all(cue.chinese_margin_v_english_lines == 2 for cue in result.cues)
    assert all(cue.chinese_break_offsets == () for cue in result.cues)
    assert second.visual_lines(source.cues[1])[0] == ("同意",)
    assert second.expected_bounds.bottom - second.expected_bounds.top == (
        sum(line.height for line in (*second.chinese_lines, *second.english_lines))
        + result.scaled_style.zh_en_gap + english_line_pitch(result.scaled_style)
    )
    assert result.safe_area.contains(second.expected_bounds)
    too_short = replace(result.safe_area, top=second.expected_bounds.top + 1)
    with pytest.raises(LayoutError, match="safe height"):
        layout_cue(source.cues[1], result.scaled_style, too_short, Measurer(unit=320, line_height=40),
                   Segments(), max_en_lines=2)


def test_display_group_chinese_cannot_wrap_and_can_keep_internal_punctuation():
    result, source = display_merge_plan()
    cue = replace(source.cues[1], chinese_text="甲。乙")
    assert layout_cue(cue, result.scaled_style, result.safe_area, Measurer(unit=320), Segments(),
                      max_en_lines=2).chinese_break_offsets == ()
    with pytest.raises(LayoutError, match="one visual line"):
        layout_cue(replace(cue, chinese_text="甲乙丙丁戊己"), result.scaled_style, result.safe_area,
                   Measurer(unit=320), Segments(), max_en_lines=2)


def test_eighty_character_english_cue_uses_visual_wrap_without_recutting():
    english = "That doesn't mean we don't do it inadvertently and make mistakes, because we do."
    assert len(english) == 80
    source = replace(source_plan().cues[0], english_text=english)
    style, safe = scale_profile(RenderProfileDTO(), 1920, 1080)
    cue = layout_cue(source, style, safe, Measurer(unit=25), Segments())
    _, lines = cue.visual_lines(source)
    assert len(lines) == 2
    assert "".join(lines) == english
    assert (cue.start_ms, cue.end_ms) == (source.start_ms, source.end_ms)
    assert safe.contains(cue.expected_bounds)

    with pytest.raises(LayoutError, match="two visual lines"):
        layout_cue(source, style, safe, Measurer(unit=50), Segments())


def test_independently_selected_language_lines_must_fit_total_height():
    style, _ = scale_profile(RenderProfileDTO(), 1920, 1080)
    safe = RenderBoundsDTO(925, 666, 995, 956)
    source = replace(source_plan().cues[0], chinese_text="甲乙丙丁戊己庚辛", english_text="one two")
    cue = layout_cue(source, style, safe, Measurer(line_height=71), Segments())
    assert cue.expected_bounds.bottom - cue.expected_bounds.top == 4 * 71 + style.zh_en_gap
    with pytest.raises(LayoutError, match="safe height"):
        layout_cue(source, style, safe, Measurer(line_height=72), Segments())


def test_candidate_enumeration_order_cannot_change_chosen_result(monkeypatch):
    expected = choose("甲乙丙丁戊己庚辛", width=70)
    assert expected.break_offsets == (4,)
    original = layout.candidate_break_offsets
    monkeypatch.setattr(layout, "candidate_break_offsets", lambda *args: tuple(reversed(original(*args))))
    assert choose("甲乙丙丁戊己庚辛", width=70) == expected


def test_ordinary_legal_paths_use_width_balance_before_offset_tie_break():
    text = "甲乙丙丁戊己庚辛"
    class BalancedMeasurer:
        def measure(self, line, font_size, outline_width, shadow):
            widths = {text[:3]: 60, text[3:]: 40, text[:5]: 60, text[5:]: 55}
            return RenderLineMetricsDTO(widths.get(line, 100), 30)
    assert choose(text, width=70, measurer=BalancedMeasurer()).break_offsets == (5,)


def test_equal_ordinary_paths_use_complete_offset_tuple_as_last_tie_break():
    text = "甲乙丙丁戊己庚辛"
    class TiedMeasurer:
        def measure(self, line, font_size, outline_width, shadow):
            widths = {text[:3]: 60, text[3:]: 40, text[:5]: 60, text[5:]: 40}
            return RenderLineMetricsDTO(widths.get(line, 100), 30)
    assert choose(text, width=70, measurer=TiedMeasurer()).break_offsets == (3,)


def test_full_offset_tuple_is_last_deterministic_tie_break(monkeypatch):
    class TiedMeasurer:
        def measure(self, text, font_size, outline_width, shadow):
            return RenderLineMetricsDTO(100 if text == "甲。乙。丙" else 10, 30)
    expected = choose("甲。乙。丙", width=50, measurer=TiedMeasurer())
    assert expected.break_offsets == (2,)
    original = layout.candidate_break_offsets
    monkeypatch.setattr(layout, "candidate_break_offsets", lambda *args: tuple(reversed(original(*args))))
    assert choose("甲。乙。丙", width=50, measurer=TiedMeasurer()) == expected


def test_layout_plan_is_deterministic_source_preserving_and_read_only():
    first, second = plan(), plan()
    assert first == second
    assert first.to_dict() == second.to_dict()
    first.validate_against_subtitle_plan(source_plan())
    validate_render_plan(first, source_plan(), Measurer(), Segments())
    assert len(first.cues) == 2
    assert first.cues[0].end_ms == 1216
    assert first.cues[0].ass_end_ms == 1220


def test_recomputed_layout_qa_detects_resigned_measurement_or_break_tampering():
    original = plan()
    first = original.cues[0]
    corrupt = replace(original, cues=(replace(first, chinese_lines=(RenderLineMetricsDTO(first.chinese_lines[0].width + 1,
                                                                                       first.chinese_lines[0].height),)),
                                     original.cues[1]))
    with pytest.raises(LayoutError, match="deterministic"):
        validate_render_plan(corrupt, source_plan(), Measurer(), Segments())


def test_grapheme_engine_version_must_be_bound_to_font_identity():
    base = contract_plan()
    with pytest.raises(ValueError, match="bind"):
        build_render_plan(asset_id=base.asset_id, inputs=base.inputs, input_media=base.input_media,
                          source_plan=source_plan(), profile=base.profile, font=base.font,
                          tools=base.tools, measurer=Measurer(), segmenter=Segments())


def test_runtime_unicode_classification_is_independently_bound_and_version_change_rejects_reuse(monkeypatch):
    original = plan()
    assert UNICODE_CLASSIFICATION_VERSION in original.font.measurement_adapter_version.split(";")
    missing = replace(original.font, measurement_adapter_version=original.font.measurement_adapter_version.replace(";" + UNICODE_CLASSIFICATION_VERSION, ""))
    with pytest.raises(ValueError, match="Unicode classification"):
        build_render_plan(asset_id=original.asset_id, inputs=original.inputs, input_media=original.input_media,
                          source_plan=source_plan(), profile=original.profile, font=missing,
                          tools=original.tools, measurer=Measurer(), segmenter=Segments())
    monkeypatch.setattr(layout, "UNICODE_CLASSIFICATION_VERSION", "unicode-classification-99.0.0")
    with pytest.raises(ValueError, match="Unicode classification"):
        validate_render_plan(original, source_plan(), Measurer(), Segments())


def test_identity_tokens_cannot_be_forged_by_a_substring():
    original = plan()
    misleading = replace(original.font, measurement_adapter_version=original.font.measurement_adapter_version.replace(";" + UNICODE_CLASSIFICATION_VERSION, ";not-" + UNICODE_CLASSIFICATION_VERSION))
    with pytest.raises(ValueError, match="Unicode classification"):
        build_render_plan(asset_id=original.asset_id, inputs=original.inputs, input_media=original.input_media,
                          source_plan=source_plan(), profile=original.profile, font=misleading,
                          tools=original.tools, measurer=Measurer(), segmenter=Segments())


@pytest.mark.parametrize("boundaries", ((0, True, 4), (0, 4, 3), (1, 4), (0, 3), [0, 4]))
def test_injected_segmenter_must_return_strict_complete_boundary_tuple(boundaries):
    class InvalidSegments:
        version = "bad.v1"
        def boundaries(self, text):
            return boundaries
    with pytest.raises(ValueError, match="boundar"):
        choose_visual_layout("甲乙丙丁", "chinese", 30, 2, 1, 100, Measurer(), InvalidSegments())


def test_invalid_measurement_adapter_result_is_controlled_failure():
    class InvalidMeasurer:
        def measure(self, *args):
            return {"width": 10, "height": 20}
    with pytest.raises(LayoutError, match="invalid line metrics"):
        choose("甲乙丙丁", measurer=InvalidMeasurer())


@pytest.mark.parametrize("width", (True, 0, -1, float("nan"), float("inf")))
def test_visual_layout_does_not_accept_an_unusable_safe_width(width):
    with pytest.raises(ValueError, match="safe_width"):
        choose("甲乙", width=width)


def test_config_replaces_only_old_unconsumed_rendering_blocks_and_matches_default_profile():
    root = Path(__file__).resolve().parents[2]
    data = yaml.safe_load((root / "config.yaml").read_text())
    assert not {"subtitle_style", "bilingual", "ffmpeg"} & set(data)
    assert {"translation", "download", "whisperx", "crawl"} <= set(data)
    assert profile_from_config(data["subtitle_rendering"]) == RenderProfileDTO()
    assert "regex==2026.7.19" in (root / "requirements.txt").read_text().splitlines()


@pytest.mark.parametrize("change", (
    lambda d: d.pop("font"), lambda d: d.pop("preset"), lambda d: d.pop("presets"),
    lambda d: d.update(name="hidden"), lambda d: d.update(version="v1"),
    lambda d: d.update(layout_version="pixel-wrap.v5"), lambda d: d.update(unknown=True),
    lambda d: d["font"].update(unknown=True), lambda d: d["chinese"].update(font_size=True),
    lambda d: d.update(horizontal_margin=144), lambda d: d.update(vertical_margin=124),
    lambda d: d.update(preset="unknown"),
    lambda d: d["presets"]["clean-16x9"].update(vertical_margin=69),
    lambda d: d["presets"]["clean-16x9"].update(vertical_margin=True),
))
def test_profile_config_rejects_legacy_unknown_missing_and_untyped_fields(change):
    root = Path(__file__).resolve().parents[2]
    data = yaml.safe_load((root / "config.yaml").read_text())["subtitle_rendering"]
    assert profile_from_config(data) == RenderProfileDTO()
    change(data)
    with pytest.raises(ValueError):
        profile_from_config(data)


def test_clean_preset_loads_with_distinct_profile_identity():
    root = Path(__file__).resolve().parents[2]
    data = yaml.safe_load((root / "config.yaml").read_text())["subtitle_rendering"]
    default = profile_from_config(data)
    data["preset"] = "clean-16x9"
    clean = profile_from_config(data)
    assert clean.vertical_margin == 68
    assert clean.sha256 != default.sha256


@pytest.mark.parametrize(("width", "line_count"), [(100, 1), (45, 2)])
def test_original_chinese_cue_leading_ellipsis_is_preserved(width, line_count):
    text = "……甲乙丙丁"
    result = choose(text, width=width)
    boundaries = (0, *result.break_offsets, len(text))
    lines = tuple(text[start:end] for start, end in zip(boundaries, boundaries[1:]))
    assert len(lines) == line_count
    assert lines[0].startswith("……") and "".join(lines) == text
    assert all(not line.lstrip().startswith("…") for line in lines[1:])


@pytest.mark.parametrize("text", ["甲乙……丙丁", "……甲……乙"])
def test_wrap_must_not_create_a_new_leading_ellipsis(text):
    # Only a 3+3 split fits this width; its second line would begin with an ellipsis.
    with pytest.raises(LayoutError, match="two visual lines"):
        choose(text, width=35)


@pytest.mark.parametrize(("text", "language"), [
    ("…We agree.", "english"), ("...甲乙", "chinese"), ("　……甲乙", "chinese"),
])
def test_source_leading_ellipsis_exception_is_narrow(text, language):
    with pytest.raises(LayoutError, match="two visual lines"):
        choose(text, language, width=200)


def test_original_chinese_leading_ellipsis_does_not_bypass_safe_width():
    with pytest.raises(LayoutError, match="two visual lines"):
        choose("……甲乙丙丁戊", width=35)


@pytest.mark.parametrize("text,words", (
    ("证券价值稳定", (0, 2, 4, 6)),
    ("公司净资产增加", (0, 2, 5, 7)),
    ("经济优势稳定", (0, 2, 4, 6)),
))
def test_chinese_word_boundary_beats_more_balanced_character_cut(text, words):
    class Words(Segments):
        def lexical_boundaries(self, text):
            return words
    result = choose_visual_layout(text, "chinese", 30, 2, 1, 55, Measurer(), Words())
    assert result.break_offsets[0] in words
    assert "".join((text[:result.break_offsets[0]], text[result.break_offsets[0]:])) == text


def test_chinese_word_boundary_is_soft_when_only_an_internal_cut_fits():
    class LongWord(Segments):
        def lexical_boundaries(self, text):
            return (0, len(text))
    result = choose_visual_layout("甲乙丙丁戊己", "chinese", 30, 2, 1, 35, Measurer(), LongWord())
    assert result.break_offsets == (3,)
    with pytest.raises(LayoutError, match="two visual lines"):
        choose_visual_layout("甲乙丙丁戊己", "chinese", 30, 2, 1, 34, Measurer(), LongWord())


@pytest.mark.parametrize("boundaries", ((1, 4), (0, 3), (0, 4, 3), (0, True, 4), [0, 4]))
def test_chinese_lexical_boundary_port_is_strict(boundaries):
    class InvalidWords(Segments):
        def lexical_boundaries(self, text):
            return boundaries
    with pytest.raises(ValueError, match="lexical boundaries"):
        choose_visual_layout("甲乙丙丁", "chinese", 30, 2, 1, 100, Measurer(), InvalidWords())


@pytest.mark.parametrize(("text", "language", "forbidden_prefix"), (
    ("We listened carefully to Prof. Graham during the seminar.", "english", "Prof."),
    ("Please visit example. org for the full report.", "english", "example."),
    ("We met G. Émile before the morning session.", "english", "G."),
    ("You can compare John D. Rockefeller with modern founders.", "english", "D."),
    ("They discussed the U. S. Treasury bond market today.", "english", "U."),
    ("Look at underlying demand, i. e., what customers actually buy.", "english", "i."),
    ("Our offices in St. Louis reopened on Jan. 15 this year.", "english", "St."),
    ("Our offices in St. Louis reopened on Jan. 15 this year.", "english", "Jan."),
    ("Refer to Fig. 2 and No. 3 in the annual filing.", "english", "Fig."),
    ("Refer to Fig. 2 and No. 3 in the annual filing.", "english", "No."),
))
def test_english_overflow_avoids_splitting_cohesive_dot_pairs(text, language, forbidden_prefix):
    # Width forces two lines (roughly 65% of total width) while leaving ample non-cohesive breaks.
    width = int(len(text) * 10 * 0.65)
    result = choose(text, language, width=width)
    assert len(result.break_offsets) == 1
    left, right = text[:result.break_offsets[0]], text[result.break_offsets[0]:]
    assert "".join((left, right)) == text
    assert not left.rstrip().endswith(forbidden_prefix), (left, right)


@pytest.mark.parametrize(("text", "forbidden_prefix"), (
    ("分管保险业务的副董事长G. Jane也出席了今天上午的年度股东大会", "G."),
    ("这就像Dr. Faust一样决定我们行为的将是病毒和整个社会的应对方式", "Dr."),
    ("你可以直接访问example. org查阅今年完整的股东信与财务附注说明", "example."),
    ("他长期担任U. S. Treasury顾问并参与了多次大型危机应对与评估", "U."),
    ("今天上午请看Dr.张的专题演讲以及随后的现场投资者问答环节", "Dr."),
))
def test_chinese_mixed_overflow_avoids_splitting_cohesive_dot_pairs_and_leading_spaces(text, forbidden_prefix):
    width = int(len(text) * 10 * 0.65)
    result = choose(text, "chinese", width=width)
    assert len(result.break_offsets) == 1
    left, right = text[:result.break_offsets[0]], text[result.break_offsets[0]:]
    assert "".join((left, right)) == text
    assert not right[0].isspace(), (left, right)
    assert not left.rstrip().endswith(forbidden_prefix), (left, right)


def test_real_sentence_boundary_beats_cohesive_title_and_non_terminal_periods_on_overflow():
    text = "Thank you, Mr. Jackson. The proposal fails today."
    result = choose(text, "english", width=320)
    assert text[:result.break_offsets[0]] == "Thank you, Mr. Jackson. "

    ellipsis = "We prepare for uh... problems, which create real momentum."
    ellipsis_result = choose(ellipsis, "english", width=360)
    assert ellipsis[:ellipsis_result.break_offsets[0]] == "We prepare for uh... problems, "

    # Even when a cohesive pair sits at the exact midpoint with no commas, it must not split.
    centered = "listen to Dr. Fauci today"
    centered_result = choose(centered, "english", width=160)
    assert centered[:centered_result.break_offsets[0]] != "listen to Dr. "
    assert centered[:centered_result.break_offsets[0]] in ("listen to ", "listen to Dr. Fauci ")

    corp_mid = "Apple Inc. announced quarterly results, and analysts reacted."
    corp_mid_result = choose(corp_mid, "english", width=420)
    assert corp_mid[:corp_mid_result.break_offsets[0]] == "Apple Inc. announced quarterly results, "

    corp_end = "We bought Apple Inc. They delivered great long-term returns."
    corp_end_result = choose(corp_end, "english", width=420)
    assert corp_end[:corp_end_result.break_offsets[0]] == "We bought Apple Inc. "

    compact = "We study U.S. government bonds, and compare them with cash."
    compact_result = choose(compact, "english", width=400)
    assert compact[:compact_result.break_offsets[0]] == "We study U.S. government bonds, "


def test_spaced_initialism_stays_intact_while_allowing_break_after_the_pair():
    text = "He lives in Washington, D. C. Then he retired to Omaha."
    result = choose(text, "english", width=360)
    left, right = text[:result.break_offsets[0]], text[result.break_offsets[0]:]
    assert left == "He lives in Washington, " or left == "He lives in Washington, D. C. "
    assert not left.rstrip().endswith("D.")


def test_cohesive_protection_is_soft_when_only_internal_split_fits():
    en = "Dr. Supercalifragilisticexpialidocious"
    en_result = choose(en, "english", width=350)
    assert (en[:en_result.break_offsets[0]], en[en_result.break_offsets[0]:]) == (
        "Dr. ", "Supercalifragilisticexpialidocious",
    )

    zh = "G. Jane"
    zh_result = choose(zh, "chinese", width=45)
    left, right = zh[:zh_result.break_offsets[0]], zh[zh_result.break_offsets[0]:]
    assert (left, right) == ("G. ", "Jane")
    assert not right[0].isspace()


def test_extreme_imbalance_guard_demotes_stub_comma_but_keeps_real_clauses_and_sentences():
    # 3 chars / 28 chars = 10.7% < 15% -> stub comma demoted to balanced break.
    zh_stub = "所以，我们必须长期坚持理性思考并保持充足现金储备面对周期波动"
    zh_stub_result = choose(zh_stub, "chinese", width=220)
    assert zh_stub[:zh_stub_result.break_offsets[0]] != "所以，"

    # 5 chars / 29 chars = 17.2% >= 15% -> complete clause after comma is preserved.
    zh_clause = "我们还为这家公司的长期资本项目提前筹措了资金，当时想的是"
    zh_clause_result = choose(zh_clause, "chinese", width=240)
    assert zh_clause[zh_clause_result.break_offsets[0]:] == "当时想的是"

    # English stub comma ("Now, " = 5/61 = 8.2% < 15%) is demoted.
    en_stub = "Now, we really need to study long term capital allocation carefully."
    en_stub_result = choose(en_stub, "english", width=480)
    assert en_stub[:en_stub_result.break_offsets[0]] != "Now, "

    # Real strong sentence boundary is not demoted even when short (2/23 = 8.7% < 15%).
    zh_strong = "好。我们必须长期坚持理性思考并保持充足现金储备"
    zh_strong_result = choose(zh_strong, "chinese", width=220)
    assert zh_strong[:zh_strong_result.break_offsets[0]] == "好。"


def test_closing_quotes_do_not_hide_strong_punctuation_or_misclassify_quoted_abbreviations():
    zh = "他说：“这个原则很重要。”我们接着看接下来的长期案例"
    zh_result = choose(zh, "chinese", width=180)
    assert zh[:zh_result.break_offsets[0]] == "他说：“这个原则很重要。”"

    en = 'He said, "We completely agree." Then they walked out together.'
    en_result = choose(en, "english", width=420)
    assert en[:en_result.break_offsets[0]] == 'He said, "We completely agree." '

    quoted_abbr = 'The title "Dr." means doctor, and people use it daily.'
    quoted_result = choose(quoted_abbr, "english", width=360)
    assert quoted_abbr[:quoted_result.break_offsets[0]] == 'The title "Dr." means doctor, '


def test_english_clause_starters_and_dangling_function_word_protection():
    clause = "We invest patiently because compounding needs real discipline."
    clause_result = choose(clause, "english", width=440)
    assert clause[clause_result.break_offsets[0]:].startswith("because ")

    coord = "They raised capital and expanded across three new regions."
    coord_result = choose(coord, "english", width=420)
    assert coord[coord_result.break_offsets[0]:].startswith("and ")

    dangling = "We expect steady returns in the global insurance market."
    dangling_result = choose(dangling, "english", width=360)
    left_word = dangling[:dangling_result.break_offsets[0]].rstrip().split()[-1].casefold()
    assert left_word not in {"in", "the"}

    # Tier 1 dangling word ("to") yields before Tier 2 atomic pair ("Dr. Fauci").
    tiered = "listen to Dr. Fauci today"
    tiered_result = choose(tiered, "english", width=160)
    assert tiered[:tiered_result.break_offsets[0]] == "listen to "


@pytest.mark.parametrize(("text", "forbidden_left"), (
    ("They hold $8 billion inside their liquid cash reserves.", "$8"),
    ("Operating margins jumped 50 percent across every major unit.", "50"),
    ("We owned that business 15 years before expanding overseas.", "15"),
    ("The turbine outputs 250 mw during peak summer demand.", "250"),
))
def test_english_numeric_units_are_protected_on_overflow(text, forbidden_left):
    width = int(len(text) * 10 * 0.65)
    result = choose(text, "english", width=width)
    left = text[:result.break_offsets[0]].rstrip()
    assert not left.endswith(forbidden_left), (left, text[result.break_offsets[0]:])


def test_english_preposition_in_after_number_is_not_treated_as_unit():
    from archive_core.domain import is_adjacent_english_number_unit
    assert not is_adjacent_english_number_unit("10", "in")
    assert is_adjacent_english_number_unit("$8", "billion,")
    assert is_adjacent_english_number_unit("50", "percent.")


def test_chinese_middle_dot_is_protected_without_crashing_narrow_fallback():
    text = "我们一直敬佩查理·芒格长期坚持的理性思考方式"
    result = choose(text, "chinese", width=120)
    left, right = text[:result.break_offsets[0]], text[result.break_offsets[0]:]
    assert not left.endswith("·") and not right.startswith("·"), (left, right)

    # Soft fallback still succeeds when only a break next to the dot fits.
    tiny = choose("甲·乙", "chinese", width=25)
    assert len(tiny.break_offsets) == 1


def test_modern_render_domain_suffixes_protect_without_colliding_with_common_words():
    from archive_core.domain import is_split_domain

    # Upstream default stays unchanged for chunking/transcription.
    assert not is_split_domain("openai.", "ai")
    assert not is_split_domain("cloudflare.", "dev")

    for text, stem in (
        ("Please check documentation on openai. ai before running tests.", "openai."),
        ("We published the notes at cloudflare. dev earlier this week.", "cloudflare."),
        ("Their investor portal moved to example. io last quarter.", "example."),
    ):
        result = choose(text, "english", width=int(len(text) * 10 * 0.65))
        assert not text[:result.break_offsets[0]].rstrip().endswith(stem)

    # Common 2-letter English words (.it / .in / .to / .me) are not treated as split domains.
    non_domain = "He told me. it really worked well for everyone involved."
    non_domain_result = choose(non_domain, "english", width=460)
    assert non_domain[:non_domain_result.break_offsets[0]] == "He told me. "
