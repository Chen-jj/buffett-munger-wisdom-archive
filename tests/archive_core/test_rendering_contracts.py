"""Mechanical rendering contracts; no fonts, probe or renderer is invoked."""

from dataclasses import replace
import hashlib
import json

import pytest

from archive_core.domain import ArtifactType, canonical_filename
from archive_core.interfaces import (
    ASS_SERIALIZATION_VERSION, ASS_TIMING_POLICY, RenderArtifactEvidenceDTO, RenderAudioStreamDTO,
    RenderBoundsDTO, RenderChapterDTO, RenderCueDTO, RenderEncoderDTO,
    RenderFindingDTO, RenderFontIdentityDTO, RenderFontSpecDTO, RenderLineMetricsDTO,
    RenderMediaDTO, RenderPixelResultDTO, RenderProfileDTO, RenderScaledStyleDTO,
    RenderStreamMappingDTO, RenderSummaryDTO, RenderTagDTO, RenderTextStyleDTO, RenderToolsDTO,
    RenderVideoStreamDTO, SubtitleRenderManifestDTO, SubtitleRenderPlanDTO,
    SubtitleRenderReportDTO, project_ass_time_ms, RENDER_LAYOUT_VERSION, scale_render_style, target_canvas_dimensions, round_half_up_scaled, round_half_up_scaled_float,
)
from archive_core.interfaces.rendering import visual_line_edge_punctuation_problems
from tests.support.current_bilingual import source_plan


from tests.support.render_contracts import evidence, font_identity, tools, video, audio, media, scaled_style, render_cues, render_plan, summary, report, manifest


FACTORIES = (
    evidence, RenderFontSpecDTO, font_identity, lambda: RenderTextStyleDTO(60, "&H00FFFFFF", 2.5),
    RenderEncoderDTO, RenderStreamMappingDTO, RenderProfileDTO, tools, lambda: RenderTagDTO("title", "A"),
    lambda: RenderChapterDTO(0, 0, 1000), video, audio, media,
    lambda: RenderBoundsDTO(0, 0, 1, 1), lambda: RenderLineMetricsDTO(10, 20),
    scaled_style, lambda: render_cues()[0], render_plan,
    lambda: RenderFindingDTO("qa.safe", "info"), lambda: report().pixel_results[0],
    summary, report, manifest,
)


@pytest.mark.parametrize("factory", FACTORIES)
def test_render_dtos_have_explicit_json_round_trip(factory):
    dto = factory()
    data = json.loads(json.dumps(dto.to_dict(), ensure_ascii=False, allow_nan=False))
    assert type(dto).from_dict(data).to_dict() == dto.to_dict()


@pytest.mark.parametrize("factory", FACTORIES)
@pytest.mark.parametrize("operation", ("missing", "extra"))
def test_every_render_dto_rejects_unknown_or_missing_fields(factory, operation):
    dto = factory()
    data = dto.to_dict()
    if operation == "missing":
        data.pop(next(iter(data)))
    else:
        data["unknown"] = True
    with pytest.raises(ValueError, match="exactly"):
        type(dto).from_dict(data)


@pytest.mark.parametrize("factory", (render_plan, report, manifest))
def test_render_artifacts_reject_unknown_schema(factory):
    dto = factory()
    data = dto.to_dict()
    data["schema_version"] = "unknown.v99"
    with pytest.raises(ValueError, match="unsupported"):
        type(dto).from_dict(data)


@pytest.mark.parametrize(("kind", "filename"), (
    (ArtifactType.SUBTITLE_RENDER_PLAN, "subtitle_rendering_plan.json"),
    (ArtifactType.BILINGUAL_ASS, "bilingual.ass"),
    (ArtifactType.SUBTITLE_RENDER_REPORT, "subtitle_rendering_report.json"),
    (ArtifactType.SUBTITLE_RENDER_MANIFEST, "subtitle_rendering_manifest.json"),
    (ArtifactType.RENDERED_VIDEO, "video_中文字幕.mp4"),
))
def test_rendering_filenames_are_canonical(kind, filename):
    assert canonical_filename(kind) == filename


@pytest.mark.parametrize("change", (
    {"path": "../bilingual.ass"}, {"path": "/bilingual.ass"}, {"path": "report.json"},
    {"path": []}, {"size_bytes": True}, {"size_bytes": 0}, {"size_bytes": 1.5},
    {"sha256": "A" * 64}, {"sha256": "abc"},
))
def test_render_evidence_rejects_unsafe_or_untyped_fields(change):
    with pytest.raises(ValueError):
        RenderArtifactEvidenceDTO.from_dict({**evidence().to_dict(), **change})


@pytest.mark.parametrize(("source", "projected"), ((0, 0), (4, 0), (5, 10), (6, 10), (14, 10), (15, 20), (1216, 1220)))
def test_ass_projection_is_half_up_not_bankers_rounding(source, projected):
    assert project_ass_time_ms(source) == projected
    assert abs(source - projected) <= 5
    assert ASS_TIMING_POLICY == "nearest-centisecond-half-up.v1"
    assert ASS_SERIALIZATION_VERSION == "bilingual-ass.dual-style.v3"


@pytest.mark.parametrize("value", (True, False, -1, 1.5, "5", None))
def test_ass_projection_requires_non_negative_integer(value):
    with pytest.raises(ValueError):
        project_ass_time_ms(value)


def test_visual_line_edge_rules_allow_internal_open_quote_but_reject_trailing_opener():
    assert visual_line_edge_punctuation_problems("他说“计划开始", "chinese", 0) == 0
    assert visual_line_edge_punctuation_problems("计划开始，他说“", "chinese", 0) == 1
    assert visual_line_edge_punctuation_problems("”他说“", "chinese", 0) == 2


@pytest.mark.parametrize("change", (
    lambda d: d.update(start_ms=True), lambda d: d.update(ass_start_ms=101),
    lambda d: d.update(start_delta_ms=True), lambda d: d.update(end_delta_ms=3),
    lambda d: d.update(ass_end_ms=1210), lambda d: d.update(id="c0"),
    lambda d: d.update(chinese_break_offsets=[True]), lambda d: d.update(chinese_break_offsets=[0]),
    lambda d: d.update(english_break_offsets=[2, 3]), lambda d: d.update(chinese_lines=[]),
    lambda d: d["chinese_lines"][0].update(width=float("nan")),
    lambda d: d["expected_bounds"].update(left=float("inf")),
    lambda d: d["english_lines"][0].update(height=True),
))
def test_render_cue_rejects_non_finite_untyped_and_inconsistent_projection(change):
    data = render_cues()[0].to_dict()
    change(data)
    with pytest.raises(ValueError):
        RenderCueDTO.from_dict(data)


def test_ass_projection_must_not_collapse_positive_source_interval():
    cue = render_cues()[0]
    with pytest.raises(ValueError, match="positive duration"):
        replace(cue, start_ms=101, end_ms=104, ass_start_ms=100, ass_end_ms=100,
                start_delta_ms=-1, end_delta_ms=-4)


def test_source_text_and_milliseconds_remain_authoritative():
    plan = render_plan()
    source = source_plan()
    plan.validate_against_subtitle_plan(source)
    chinese, english = plan.cues[0].visual_lines(source.cues[0])
    assert "".join(chinese) == source.cues[0].chinese_text
    assert english == ("We ", "agree.")
    assert "".join(english) == source.cues[0].english_text
    assert plan.cues[0].end_ms == 1216
    assert plan.cues[0].ass_end_ms == 1220
    assert "completed_at" not in plan.to_dict()
    assert "argv" not in plan.to_dict()


def test_render_plan_requires_group_lock_and_authoritative_group_id():
    source = source_plan()
    first_source, last_source = tuple(replace(cue, chinese_display_group_id="dg1", chinese_text="同意")
                                      for cue in source.cues)
    grouped_source = replace(source, cues=(first_source, last_source))
    plan = render_plan()
    grouped_cues = tuple(replace(cue, chinese_display_group_id="dg1", chinese_margin_v_english_lines=2,
                                 chinese_text_sha256=hashlib.sha256("同意".encode()).hexdigest(),
                                 chinese_break_offsets=(), chinese_lines=cue.chinese_lines[:1])
                         for cue in plan.cues)
    grouped_plan = replace(plan, cues=grouped_cues)
    grouped_plan.validate_against_subtitle_plan(grouped_source)
    grouped_summary = replace(summary(), chinese_line_counts=(2, 0), four_line_cue_count=0,
                              display_merge_group_count=1)
    grouped_summary.validate_against_plan(grouped_plan)
    with pytest.raises(ValueError, match="merged display group count"):
        replace(grouped_summary, display_merge_group_count=0).validate_against_plan(grouped_plan)
    with pytest.raises(ValueError, match="authoritative Chinese display group"):
        grouped_plan.validate_against_subtitle_plan(source)
    with pytest.raises(ValueError, match="maximum English line count"):
        replace(grouped_plan, cues=(grouped_cues[0], replace(grouped_cues[1], chinese_margin_v_english_lines=1)))
    with pytest.raises(ValueError, match="one text fingerprint"):
        replace(grouped_plan, cues=(grouped_cues[0], replace(grouped_cues[1], chinese_text_sha256="b" * 64)))
    with pytest.raises(ValueError, match="one visual line"):
        replace(plan.cues[0], chinese_display_group_id="dg1")
    for updates in ({"schema_version": "subtitle-rendering.plan.v2"},
                    {"ass_serialization_version": "bilingual-ass.dual-style.v2"}):
        with pytest.raises(ValueError, match="unsupported"):
            SubtitleRenderPlanDTO.from_dict({**grouped_plan.to_dict(), **updates})


@pytest.mark.parametrize("field", ("chinese_text_sha256", "english_text_sha256"))
def test_changing_source_fingerprint_cannot_bypass_source_validation(field):
    plan = render_plan()
    corrupt = replace(plan, cues=(replace(plan.cues[0], **{field: "f" * 64}), plan.cues[1]))
    with pytest.raises(ValueError, match="fingerprint"):
        corrupt.validate_against_subtitle_plan(source_plan())


def test_out_of_text_offsets_are_checked_against_authoritative_text():
    plan = render_plan()
    corrupt = replace(plan, cues=(replace(plan.cues[0], english_break_offsets=(999,)), plan.cues[1]))
    with pytest.raises(ValueError, match="internal"):
        corrupt.validate_against_subtitle_plan(source_plan())


def test_source_normalization_prevents_blank_edge_lines_and_legal_word_gap_is_preserved():
    assert source_plan().cues[0].english_text == source_plan().cues[0].english_text.strip()
    source = replace(source_plan().cues[0], english_text="A B")
    cue = replace(render_cues()[0], english_text_sha256=hashlib.sha256(b"A B").hexdigest(), english_break_offsets=(1,))
    _, english = cue.visual_lines(source)
    assert english == ("A", " B")
    assert "".join(english) == source.english_text


@pytest.mark.parametrize("change", (
    lambda d: d.update(asset_id="invalid"), lambda d: d.update(profile_sha256="f" * 64),
    lambda d: d["inputs"].pop("video"), lambda d: d["inputs"].update(extra=d["inputs"]["video"]),
    lambda d: d["inputs"]["video"].update(path="bilingual.ass"),
    lambda d: d["font"]["spec"].update(face_index=1),
    lambda d: d["scaled_style"].update(chinese_font_size=29),
    lambda d: d["safe_area"].update(top=157), lambda d: d["cues"][0]["expected_bounds"].update(left=0),
    lambda d: d["cues"][0]["chinese_lines"][0].update(width=2000),
    lambda d: d["cues"][1].update(id="c3"), lambda d: d.update(cues=[]),
    lambda d: d.update(ass_timing_policy="floor"), lambda d: d.update(ass_serialization_version="unknown"),
    lambda d: d["stream_mapping"].update(include_subtitles=True),
    lambda d: d["stream_mapping"].update(audio_selector="0:a:0"),
))
def test_render_plan_rejects_identity_timeline_or_safe_area_tampering(change):
    data = render_plan().to_dict()
    change(data)
    with pytest.raises(ValueError):
        SubtitleRenderPlanDTO.from_dict(data)


def test_mutated_and_resigned_profile_cannot_bypass_scaled_style_check():
    plan = render_plan()
    profile = replace(plan.profile, horizontal_margin=33)
    with pytest.raises(ValueError, match="scaling"):
        replace(plan, profile=profile, profile_sha256=profile.sha256)


def test_original_and_ass_timeline_must_fit_media_and_not_overlap():
    plan = render_plan()
    shortened_media = replace(plan.input_media, video=replace(plan.input_media.video, duration_us=2133000))
    with pytest.raises(ValueError, match="duration"):
        replace(plan, input_media=shortened_media)
    overlap = replace(plan.cues[1], start_ms=1215, ass_start_ms=1220, start_delta_ms=5)
    with pytest.raises(ValueError, match="non-overlapping"):
        replace(plan, cues=(plan.cues[0], overlap))


def test_ass_projection_end_must_fit_authoritative_audio_video_minimum():
    plan = render_plan()
    source = source_plan()
    last = replace(plan.cues[-1], end_ms=2996, ass_end_ms=3000, end_delta_ms=4)
    # Keep the source endpoint identical, but its smaller usable media end cannot contain the projection.
    source_last = replace(source.cues[-1], base_end_ms=2996, final_end_ms=2996)
    source = replace(source, cues=(source.cues[0], source_last), media=replace(source.media, duration_ms=2998, frame_timestamps_us=None))
    plan = replace(plan, cues=(plan.cues[0], last))
    with pytest.raises(ValueError, match="usable"):
        plan.validate_against_subtitle_plan(source)


def test_profile_fingerprint_is_full_content_deterministic_and_immutable():
    profile = RenderProfileDTO()
    reordered = dict(reversed(tuple(profile.to_dict().items())))
    assert RenderProfileDTO.from_dict(reordered).sha256 == profile.sha256
    assert replace(profile, horizontal_margin=33).sha256 != profile.sha256
    assert replace(profile, chinese=RenderTextStyleDTO(61, "&H00FFFFFF", 2.5)).sha256 != profile.sha256
    assert profile.sha256 == hashlib.sha256(json.dumps(profile.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    plan = render_plan()
    with pytest.raises(TypeError):
        plan.inputs["video"] = evidence("video.mp4")


@pytest.mark.parametrize("change", (
    {"shadow": True}, {"horizontal_margin": 960}, {"vertical_margin": 900},
    {"reference_width": 640}, {"maximum_chinese_lines": 3}, {"version": "v1"},
    {"alignment": 8}, {"outline_color": "#000"},
))
def test_profile_rejects_unsupported_or_impossible_parameters(change):
    with pytest.raises(ValueError):
        RenderProfileDTO.from_dict({**RenderProfileDTO().to_dict(), **change})


@pytest.mark.parametrize("change", (
    lambda d: d["video"].update(fps_denominator=0), lambda d: d["video"].update(duration_us=None),
    lambda d: d["video"].update(width=True), lambda d: d["video"].update(dar_numerator=17),
    lambda d: d["audio_streams"][0].update(index=0), lambda d: d["audio_streams"][0].update(default=1),
    lambda d: d["audio_streams"][0].update(sample_rate=0), lambda d: d.update(duration_us=float("inf")),
    lambda d: d.update(tags=[{"key": "title", "value": "one"}, {"key": "title", "value": "two"}]),
    lambda d: d.update(tags=[{"key": "z", "value": "one"}, {"key": "a", "value": "two"}]),
    lambda d: d["chapters"][0].update(end_us=4000000),
))
def test_media_identity_is_typed_and_precise(change):
    data = media().to_dict()
    change(data)
    with pytest.raises(ValueError):
        RenderMediaDTO.from_dict(data)


def test_precise_stream_durations_and_nullable_audio_duration_round_trip():
    dto = replace(media(), audio_streams=(replace(audio(), duration_us=None),))
    assert RenderMediaDTO.from_dict(dto.to_dict()).video.duration_us == 3500123
    assert RenderMediaDTO.from_dict(dto.to_dict()).audio_streams[0].duration_us is None


def test_report_and_manifest_validate_complete_plan_and_pixel_evidence():
    plan = render_plan()
    report().validate_against_plan(plan)
    manifest().validate_against_plan_and_report(plan, report())
    assert report().summary.all_qa_passed


@pytest.mark.parametrize("change", (
    lambda d: d.update(status="partial"), lambda d: d.update(error_category="render_failed"),
    lambda d: d["summary"].update(font_glyph_passed=False),
    lambda d: d["summary"].update(warning_count=0), lambda d: d["summary"].update(chinese_line_counts=[2, 1]),
    lambda d: d["summary"].update(chinese_line_counts=[True, 1]),
    lambda d: d["summary"].update(maximum_width=float("nan")),
    lambda d: d.update(pixel_results=d["pixel_results"][:1]),
    lambda d: d["pixel_results"][0].update(font_identity_matches=False),
    lambda d: d["pixel_results"][0].update(styles_match=1),
    lambda d: d["pixel_results"][0].update(line_count=5),
    lambda d: d["findings"][0].update(diagnostic="x" * 2049),
    lambda d: d["findings"][0].update(start_ms=1),
))
def test_success_report_rejects_incomplete_qa_or_inconsistent_summary(change):
    data = report().to_dict()
    change(data)
    with pytest.raises(ValueError):
        SubtitleRenderReportDTO.from_dict(data)


@pytest.mark.parametrize("change", (
    lambda d: d["summary"].update(maximum_width=121),
    lambda d: d["summary"].update(four_line_cue_count=0),
    lambda d: d["pixel_results"][0].update(time_ms=100),
    lambda d: d["pixel_results"][0]["bounds"].update(top=0),
    lambda d: d["pixel_results"][0].update(line_count=3),
    lambda d: d["findings"][0].update(cue_id="c9"),
))
def test_resigned_report_cannot_bypass_plan_mechanical_checks(change):
    data = report().to_dict()
    change(data)
    dto = SubtitleRenderReportDTO.from_dict(data)
    with pytest.raises(ValueError):
        dto.validate_against_plan(render_plan())


def test_failed_report_has_controlled_category_and_may_preserve_partial_evidence():
    good = report()
    failed = replace(good, status="failed", error_category="render_failed")
    assert SubtitleRenderReportDTO.from_dict(failed.to_dict()) == failed
    with pytest.raises(ValueError, match="stable"):
        replace(failed, error_category="raw stderr")


@pytest.mark.parametrize("change", (
    lambda d: d.update(status="failed"), lambda d: d.update(completed_at="2026-10-23T23:00:00+08:00"),
    lambda d: d.update(completed_at="2026-02-30T12:00:00Z"),
    lambda d: d["outputs"].pop("ass"), lambda d: d["outputs"]["video"].update(path="video.mp4"),
    lambda d: d["output_media"].update(subtitle_stream_count=1),
    lambda d: d["output_media"]["video"].update(codec_name="hevc"),
    lambda d: d["summary"].update(pixel_preflight_passed=False),
))
def test_success_manifest_requires_canonical_complete_evidence_and_qa(change):
    data = manifest().to_dict()
    change(data)
    with pytest.raises(ValueError):
        SubtitleRenderManifestDTO.from_dict(data)


def test_manifest_report_and_plan_cross_checks_cannot_be_resigned_away():
    dto = manifest()
    with pytest.raises(ValueError, match="summary"):
        replace(dto, summary=replace(dto.summary, maximum_width=121)).validate_against_plan_and_report(render_plan(), report())
    with pytest.raises(ValueError, match="tools"):
        replace(dto, tools=replace(dto.tools, ffmpeg_version="other")).validate_against_plan_and_report(render_plan(), report())
    with pytest.raises(ValueError, match="inputs"):
        replace(dto, inputs={**dto.inputs, "video": evidence("video.mp4", "f" * 64)}).validate_against_plan_and_report(render_plan(), report())


@pytest.mark.parametrize(("language", "text", "offsets", "accepted"), [
    ("chinese", "……我们同意。", (), True),
    ("chinese", "……我们同意。", (4,), True),
    ("chinese", "……我们同意。", (1,), False),
    ("chinese", "我们 ……同意。", (2,), False),
    ("chinese", "...我们同意。", (), False),
    ("english", "…We agree.", (), False),
])
def test_public_plan_only_permits_ellipsis_at_authoritative_chinese_cue_start(language, text, offsets, accepted):
    source = source_plan()
    first = replace(source.cues[0], **{f"{language}_text": text})
    source = replace(source, cues=(first, source.cues[1]))
    plan = render_plan()
    changes = {
        f"{language}_text_sha256": hashlib.sha256(text.encode()).hexdigest(),
        f"{language}_break_offsets": offsets,
        f"{language}_lines": getattr(plan.cues[0], f"{language}_lines")[:len(offsets) + 1],
    }
    if language == "english":
        changes["chinese_margin_v_english_lines"] = len(offsets) + 1
    cue = replace(plan.cues[0], **changes)
    plan = replace(plan, cues=(cue, plan.cues[1]))
    if accepted:
        plan.validate_against_subtitle_plan(source)
        assert "".join(cue.visual_lines(first)[0]) == text
    else:
        with pytest.raises(ValueError, match="ellipsis"):
            plan.validate_against_subtitle_plan(source)


def test_new_ellipsis_policy_rejects_previous_layout_identity():
    profile = RenderProfileDTO().to_dict()
    assert profile["layout_version"] == RENDER_LAYOUT_VERSION == "pixel-wrap.v5"
    profile["layout_version"] = "pixel-wrap.v4"
    with pytest.raises(ValueError, match="rendering profile identity"):
        RenderProfileDTO.from_dict(profile)


@pytest.mark.parametrize(("width", "height", "expected"), [
    (1920, 1080, (1920, 1080)), (1280, 720, (1280, 720)),
    (640, 360, (1280, 720)), (480, 360, (960, 720)),
    (854, 480, (1282, 720)), (426, 240, (1278, 720)),
])
def test_target_canvas(width, height, expected):
    assert target_canvas_dimensions(width, height, 720) == expected


@pytest.mark.parametrize("args", [(True, 360, 720), (640, 0, 720), (640, 360, False)])
def test_target_canvas_rejects_invalid_dimensions(args):
    with pytest.raises(ValueError):
        target_canvas_dimensions(*args)


def test_profile_scaling_at_multiple_canvases():
    profile = RenderProfileDTO()
    standard = scale_render_style(profile, 1920, 1080)
    assert (standard.horizontal_margin, standard.vertical_margin, standard.maximum_subtitle_height) == (144, 124, 290)
    assert (standard.chinese_font_size, standard.english_font_size, standard.chinese_outline_width, standard.english_outline_width, standard.shadow, standard.zh_en_gap) == (60, 36, 2.5, 2.0, 2.2, 6)
    hd = scale_render_style(profile, 1280, 720)
    assert (hd.chinese_font_size, hd.english_font_size, hd.vertical_margin, hd.zh_en_gap) == (40, 24, 83, 4)
    assert scale_render_style(profile, 640, 360) == hd
    narrow = scale_render_style(profile, 1440, 1080)
    assert (narrow.chinese_font_size, narrow.english_font_size, narrow.horizontal_margin, narrow.narrow_aspect_applied) == (54, 32, 79, True)
    narrow_small = scale_render_style(profile, 480, 360)
    assert (narrow_small.play_res_x, narrow_small.play_res_y, narrow_small.narrow_aspect_applied) == (960, 720, True)
    clean = scale_render_style(replace(profile, preset="clean-16x9", vertical_margin=68), 1920, 1080)
    assert clean.vertical_margin == 68


@pytest.mark.parametrize("width,height", [(1, 720), (2, 1080)])
def test_profile_scaling_rejects_absurdly_narrow_canvases(width, height):
    with pytest.raises(ValueError, match="scaled safe area must fit the video resolution"):
        scale_render_style(RenderProfileDTO(), width, height)


def test_rounding_helpers_validate_and_round_half_up():
    assert round_half_up_scaled(1, 1, 2) == 1
    assert round_half_up_scaled_float(2.5, 1, 2) == 1.25
    assert round_half_up_scaled_float(2.5, 1, 2, decimals=1) == 1.3
    for args in ((True, 1, 1), (1, True, 1), (1, 1, 0)):
        with pytest.raises(ValueError):
            round_half_up_scaled(*args)
        with pytest.raises(ValueError):
            round_half_up_scaled_float(*args)
    with pytest.raises(ValueError):
        round_half_up_scaled_float(float('nan'), 1, 1)


@pytest.mark.parametrize("change", [
    {"preset": "clean-16x9"}, {"shadow_color": "&H60000000"}, {"shadow": 2.1},
    {"zh_en_gap": 7}, {"chinese": RenderTextStyleDTO(60, "&H00FFFFFF", 2.4)},
    {"english": RenderTextStyleDTO(36, "&H00B7E2EA", 1.9)}, {"narrow_font_scale": 0.8},
])
def test_profile_digest_covers_v2_fields(change):
    assert replace(RenderProfileDTO(), **change).sha256 != RenderProfileDTO().sha256


def test_plan_accepts_upscaled_source_and_rejects_wrong_style():
    plan = render_plan()
    low_video = replace(video(), width=640, height=360)
    style = scale_render_style(plan.profile, 640, 360)
    bottom = style.play_res_y - style.vertical_margin
    cues = tuple(replace(cue, expected_bounds=RenderBoundsDTO(500, 500, 620, 620)) for cue in plan.cues)
    low_plan = replace(plan, input_media=replace(plan.input_media, video=low_video), scaled_style=style,
                       safe_area=RenderBoundsDTO(style.horizontal_margin, bottom - style.maximum_subtitle_height, style.play_res_x - style.horizontal_margin, bottom), cues=cues)
    assert (low_plan.scaled_style.play_res_x, low_plan.scaled_style.play_res_y) == (1280, 720)
    with pytest.raises(ValueError, match="scaled style must use profile scaling"):
        replace(low_plan, scaled_style=replace(style, shadow=1.0))


def test_config_presets_and_encoder():
    from pathlib import Path
    import yaml
    from subtitle_rendering.domain.models import profile_from_config

    config = yaml.safe_load(Path("config.yaml").read_text())["subtitle_rendering"]
    profile = profile_from_config(config)
    assert profile == RenderProfileDTO()
    clean = profile_from_config({**config, "preset": "clean-16x9"})
    assert clean == replace(profile, preset="clean-16x9", vertical_margin=68)
    assert clean.sha256 != profile.sha256
    with pytest.raises(ValueError, match="unsupported v2 encoder parameters"):
        RenderEncoderDTO(color_range="pc")
    for change in ({"horizontal_margin": 144}, {"version": "v1"}, {"preset": "unknown"}, {"presets": {}}, {"presets": {**config["presets"], "clean-16x9": {"horizontal_margin": True, "vertical_margin": 68}}}):
        with pytest.raises(ValueError):
            profile_from_config({**config, **change})
