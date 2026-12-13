"""Run preflight against signed local evidence with offline media and font doubles."""

from dataclasses import FrozenInstanceError, replace
import hashlib
from pathlib import Path
from types import SimpleNamespace

import pysubs2
import pytest
import yaml

from archive_core.interfaces.rendering import chinese_margin_v, english_line_pitch
from infrastructure.infrastructure.config import load_yaml_config
from infrastructure.infrastructure.process import ProcessResult
from subtitle_rendering.application.inputs import RenderingInputError
from subtitle_rendering.domain.layout import scale_profile
from subtitle_rendering.domain.models import profile_from_config
from subtitle_rendering.infrastructure import fonts
from subtitle_rendering.interfaces import (
    PreviewClipSpec, RenderedMediaAuditResult, RenderedPreviewClip, RenderPreflightCueMetric,
    RenderPreflightResult, inspect_render_preflight,
)
from tests.subtitle_rendering.test_ffmpeg import FakeProcesses
from tests.subtitle_rendering.test_fonts import DATA, FakeMeasurementFont, face
from tests.subtitle_rendering.test_probe import FakeProbeProcess, media_json
from tests.subtitle_rendering.workflow_fakes import WorkflowCase


@pytest.mark.parametrize("filename", [
    "", " ", ".", "..", "a..mp4", "../clip.mp4", "/clip.mp4", "nested/clip.mp4",
    r"nested\clip.mp4", "C:clip.mp4", "a\x00.mp4", "a\n.mp4", "a\x7f.mp4", "a\x85.mp4", None,
])
def test_preview_clip_spec_rejects_unsafe_filenames(filename):
    with pytest.raises(ValueError, match="output_filename"):
        PreviewClipSpec("clip-1", 0, 1, filename)


@pytest.mark.parametrize("start,end", [(-1, 1), (1, 1), (2, 1), (True, 2), (0, False), (0.0, 1), (0, "1")])
def test_preview_clip_spec_requires_strictly_ordered_integer_times(start, end):
    with pytest.raises(ValueError, match="clip times"):
        PreviewClipSpec("clip-1", start, end, "clip.mp4")


@pytest.mark.parametrize("clip_id", ["", " ", None])
def test_preview_clip_spec_requires_a_nonempty_id(clip_id):
    with pytest.raises(ValueError, match="clip_id"):
        PreviewClipSpec(clip_id, 0, 1, "clip.mp4")


def test_public_dtos_are_frozen_and_measurements_are_floats():
    spec = PreviewClipSpec("clip-1", 0, 25, "片段 1.mp4")
    clip = RenderedPreviewClip(spec.clip_id, spec.start_ms, spec.end_ms, "/tmp/片段 1.mp4", 25, 40, "a" * 64)
    cue = RenderPreflightCueMetric("c1", 1, 25, 0, 30, 1, 2, 12, 34.25, 56, True)
    result = RenderPreflightResult(True, (), True, (), (cue,), {})
    audit = RenderedMediaAuditResult(True, "passed", (), "tv", "yuv420p", None, None, None, None, "rendered.mp4")
    assert (cue.max_chinese_width, cue.max_english_width, cue.box_height) == (12.0, 34.25, 56.0)
    assert all(type(value) is float for value in (cue.max_chinese_width, cue.max_english_width, cue.box_height))
    for dto, field in ((spec, "clip_id"), (clip, "size_bytes"), (cue, "box_height"),
                       (result, "r6_passed"), (audit, "r7_status")):
        with pytest.raises(FrozenInstanceError):
            setattr(dto, field, None)
    with pytest.raises(ValueError, match="r7_status"):
        replace(audit, r7_status="skipped")


@pytest.fixture
def preflight_case(tmp_path, monkeypatch, request):
    output = (tmp_path / "archive").resolve()
    workspace = output / "cnbc_2000_sample"
    monkeypatch.setattr(WorkflowCase, "root", str(output))
    monkeypatch.setattr(WorkflowCase, "workspace", str(workspace))
    chain = WorkflowCase(grouped=getattr(request, "param", False))
    workspace.mkdir(parents=True)
    for path, data in chain.store.files.items():
        Path(path).write_bytes(data)

    font_path = tmp_path / "exact-font.ttc"
    font_path.write_bytes(DATA)
    font_face = face()
    cmap = font_face["cmap"].tables[0].cmap
    cmap.update({ord(char): "glyph" + char for char in "我们 同意。确实"})
    monkeypatch.setattr(fonts, "TTCollection", lambda stream: SimpleNamespace(fonts=[font_face], close=lambda: None))
    monkeypatch.setattr(fonts.features, "check_feature", lambda name: True)
    monkeypatch.setattr(fonts.features, "version", lambda name: "test-" + name)
    state = SimpleNamespace(wide_chinese=False, wide_english=False, wide_glyph=None, tall_glyph=None)

    class MeasurementFont(FakeMeasurementFont):
        def getbbox(self, text):
            left, top, right, bottom = super().getbbox(text)
            if state.wide_chinese and any(ord(char) > 127 for char in text):
                right = len(text) * 500
            if (state.wide_chinese or state.wide_english) and text.isascii() and " " in text:
                right = len(text) * 130
            if state.wide_glyph and state.wide_glyph in text:
                right = 1200
            if state.tall_glyph and state.tall_glyph in text:
                bottom = 220
            return left, top, right, bottom

    monkeypatch.setattr(fonts.ImageFont, "truetype", lambda stream, size, **kwargs: MeasurementFont(size))
    config = load_yaml_config()
    config["subtitle_rendering"]["font"].update(path=str(font_path), sha256=hashlib.sha256(DATA).hexdigest())
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")

    data = media_json()
    data["streams"][0].update(duration="3.500000", nb_frames="105")
    data["format"]["duration"] = "3.500000"
    probe = FakeProbeProcess(data=data, packets=[{"pts": i * 512, "duration": 512} for i in range(105)])
    ffmpeg = FakeProcesses()
    ffmpeg.frame = b"\0" * (1280 * 720 * 4)
    ffmpeg.frame_log = f"fontselect: (HarmonyOS Sans SC Medium, 400, 0) -> {font_path}, 0, HarmonyOS-Sans-SC-Medium\n"
    state.probe_failure = None
    state.frame_evidence = []

    def text_process(command, **kwargs):
        if command[0] == "test-ffprobe":
            if state.probe_failure is not None:
                return ProcessResult(tuple(command), state.probe_failure, "", "probe failed")
            return probe(command, **kwargs)
        assert command[0] == "test-ffmpeg"
        return ffmpeg.text(command, **kwargs)

    def binary_process(command, **kwargs):
        assert command[0] == "test-ffmpeg"
        if command[command.index("-frames:v") + 1] == "1":
            path = Path(kwargs["cwd"]) / "bilingual.ass"
            assert not path.is_relative_to(output)
            assert f"ass=filename={path}" in command[command.index("-vf") + 1]
            state.frame_evidence.append((path, path.read_text(encoding="utf-8"), command))
        return ffmpeg.binary(command, **kwargs)

    def inspect(**kwargs):
        options = dict(asset_id=chain.asset_id, srt_processing_manifest_path=chain.path("srt_processing_manifest.json"),
                       output_root=str(output), config_path=config_path, process_runner=text_process,
                       binary_process_runner=binary_process, ffprobe_executable="test-ffprobe",
                       ffmpeg_executable="test-ffmpeg")
        return inspect_render_preflight(**(options | kwargs))

    state.probe, state.ffmpeg, state.inspect = probe, ffmpeg, inspect
    state.config, state.config_path, state.font_path, state.cmap = config, config_path, font_path, cmap
    state.workspace = workspace
    return state


def test_preflight_measures_all_cues_and_verifies_full_ass_without_workspace_writes(preflight_case, monkeypatch):
    case = preflight_case
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in case.workspace.iterdir()}
    write_bytes = Path.write_bytes
    writes = []

    def observe_write(path, data):
        writes.append(path)
        return write_bytes(path, data)

    monkeypatch.setattr(Path, "write_bytes", observe_write)
    result = case.inspect()

    assert result.r5_passed and not result.r5_findings
    assert result.r6_passed and not result.r6_findings
    assert [(cue.cue_id, cue.start_ms, cue.end_ms, cue.ass_start_ms, cue.ass_end_ms) for cue in result.cue_metrics] == [
        ("c1", 100, 1216, 100, 1220), ("c2", 1300, 2134, 1300, 2130),
    ]
    for cue in result.cue_metrics:
        assert cue.within_safe_area
        assert (cue.chinese_line_count, cue.english_line_count) == (1, 1)
        assert all(type(value) is float and value > 0 for value in (cue.max_chinese_width, cue.max_english_width, cue.box_height))
    profile = profile_from_config(case.config["subtitle_rendering"])
    assert result.profile_summary == {
        "profile_name": profile.name, "profile_sha256": profile.sha256, "preset": profile.preset,
        "font_ass_name": profile.font.ass_fontname, "font_sha256": profile.font.sha256,
        "play_res_x": 1280, "play_res_y": 720, "maximum_subtitle_height": 193,
        "chinese_font_size": 40, "english_font_size": 24, "maximum_total_lines": 4,
    }
    [(path, ass, command)] = case.frame_evidence
    assert writes == [path] and not path.parent.exists()
    assert "setpts=PTS+660" in command[command.index("-vf") + 1]
    assert "-version" in case.probe.calls[-1][0]
    assert "-version" in case.ffmpeg.calls[0][1]
    events = pysubs2.SSAFile.from_string(ass, "ass").events
    assert [(event.name, event.style, event.text) for event in events] == [
        ("c1", "ZH", "我们 同意。"), ("c1", "EN", "We agree."),
        ("c2", "ZH", "确实。"), ("c2", "EN", "Indeed."),
    ]
    assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in case.workspace.iterdir()} == before


@pytest.mark.parametrize("preflight_case", [True], indirect=True)
def test_grouped_preflight_uses_the_same_two_line_reserve_on_both_screens(preflight_case):
    case = preflight_case
    case.wide_english = True
    result = case.inspect()
    assert result.r5_passed and result.r6_passed
    first, second = result.cue_metrics
    assert (first.chinese_line_count, second.chinese_line_count) == (1, 1)
    assert (first.english_line_count, second.english_line_count) == (2, 1)
    profile = profile_from_config(case.config["subtitle_rendering"])
    style, _ = scale_profile(profile, 1280, 720)
    english_height = style.english_font_size + 5 + 2 * style.english_outline_width + style.shadow
    assert second.box_height == pytest.approx(first.box_height - english_height + english_line_pitch(style))
    events = pysubs2.SSAFile.from_string(case.frame_evidence[0][1], "ass").events
    assert [(event.style, event.start, event.end) for event in events] == [
        ("ZH", 100, 2130), ("EN", 100, 1220), ("EN", 1300, 2130),
    ]
    assert events[0].marginv == chinese_margin_v(style, 2)


def assert_cue_finding(finding, rule, code, cue_id, start_ms, end_ms):
    assert isinstance(finding["reason"], str) and finding["reason"]
    assert finding == {"rule_id": rule, "code": code, "severity": "error", "reason": finding["reason"],
                       "cue_id": cue_id, "start_ms": start_ms, "end_ms": end_ms}


def assert_unmeasured(metric):
    assert not metric.within_safe_area
    assert (metric.chinese_line_count, metric.english_line_count) == (0, 0)
    assert (metric.max_chinese_width, metric.max_english_width, metric.box_height) == (0.0, 0.0, 0.0)


def test_preflight_reports_missing_glyph_at_the_affected_cue(preflight_case):
    case = preflight_case
    case.cmap.pop(ord("确"))

    result = case.inspect()

    assert not result.r5_passed and not result.r6_passed
    assert_cue_finding(result.r5_findings[0], "R5", "missing_glyph", "c2", 1300, 2134)
    assert_cue_finding(result.r6_findings[0], "R6", "layout_unverified", "c2", 1300, 2134)
    assert [row.cue_id for row in result.cue_metrics] == ["c1", "c2"]
    assert result.cue_metrics[0].within_safe_area
    assert_unmeasured(result.cue_metrics[1])
    assert not case.ffmpeg.calls


@pytest.mark.parametrize("diagnostic", ["", "silent replacement"])
def test_preflight_rejects_missing_fontselect_evidence_or_a_libass_fallback(preflight_case, diagnostic):
    case = preflight_case
    case.ffmpeg.frame_log = case.ffmpeg.frame_log.replace(str(case.font_path), "/fallback.ttf") if diagnostic else ""

    result = case.inspect()

    assert not result.r5_passed and result.r6_passed
    assert_cue_finding(result.r5_findings[0], "R5", "libass_font_selection", "c1", 100, 1216)
    assert all(cue.within_safe_area for cue in result.cue_metrics)
    assert len(case.frame_evidence) == 1


@pytest.mark.parametrize("fault,reason,cue_id,start,end", [
    ({"wide_chinese": True}, "cannot fit two visual lines", "c1", 100, 1216),
    ({"wide_glyph": "I"}, "cannot fit two visual lines", "c2", 1300, 2134),
    ({"tall_glyph": "确"}, "exceed the fixed safe height", "c2", 1300, 2134),
])
def test_preflight_rejects_excess_lines_width_and_height(preflight_case, fault, reason, cue_id, start, end):
    case = preflight_case
    for name, value in fault.items():
        setattr(case, name, value)

    result = case.inspect()

    assert result.r5_passed and not result.r6_passed
    [finding] = result.r6_findings
    assert_cue_finding(finding, "R6", "layout_failed", cue_id, start, end)
    assert reason in finding["reason"]
    assert [row.cue_id for row in result.cue_metrics] == ["c1", "c2"]
    for metric in result.cue_metrics:
        if metric.cue_id == cue_id:
            assert_unmeasured(metric)
        else:
            assert metric.within_safe_area
    assert not case.ffmpeg.calls


def test_preflight_collects_multiple_layout_failures_in_source_order(preflight_case):
    case = preflight_case
    case.wide_glyph, case.tall_glyph = "W", "确"

    result = case.inspect()

    assert result.r5_passed and not result.r6_passed
    first, second = result.r6_findings
    assert_cue_finding(first, "R6", "layout_failed", "c1", 100, 1216)
    assert_cue_finding(second, "R6", "layout_failed", "c2", 1300, 2134)
    for cue in result.cue_metrics:
        assert_unmeasured(cue)


@pytest.mark.parametrize("font_missing", [False, True])
def test_preflight_reports_an_invalid_or_missing_local_font(preflight_case, monkeypatch, font_missing):
    case = preflight_case
    if font_missing:
        case.config["subtitle_rendering"]["font"]["path"] = str(case.font_path.with_name("missing.ttf"))
        case.config_path.write_text(yaml.safe_dump(case.config), encoding="utf-8")
        monkeypatch.setattr(fonts.urllib.request, "urlopen", lambda *args, **kwargs: pytest.fail("unexpected network call"))
    else:
        case.font_path.write_bytes(b"incorrect font bytes")

    result = case.inspect()

    assert isinstance(result, RenderPreflightResult) and not result.r5_passed and not result.r6_passed
    [finding] = result.r5_findings
    assert_cue_finding(finding, "R5", "font_invalid", None, None, None)
    assert [row.cue_id for row in result.cue_metrics] == ["c1", "c2"]
    for metric in result.cue_metrics:
        assert_unmeasured(metric)
    assert not case.ffmpeg.calls


def test_preflight_reports_unavailable_ffmpeg_with_measured_cues(preflight_case):
    preflight_case.ffmpeg.version = "missing FFmpeg"

    result = preflight_case.inspect()

    assert not result.r5_passed and result.r6_passed
    assert_cue_finding(result.r5_findings[0], "R5", "tool_unavailable", None, None, None)
    assert all(cue.within_safe_area for cue in result.cue_metrics)
    assert not preflight_case.frame_evidence


def test_preflight_reports_unavailable_ffprobe_with_unmeasured_cues(preflight_case):
    preflight_case.probe_failure = 127

    result = preflight_case.inspect()

    assert not result.r5_passed and not result.r6_passed
    assert_cue_finding(result.r5_findings[0], "R5", "tool_unavailable", None, None, None)
    assert [row.cue_id for row in result.cue_metrics] == ["c1", "c2"]
    for metric in result.cue_metrics:
        assert_unmeasured(metric)


def test_preflight_keeps_manifest_validation_errors(preflight_case):
    with pytest.raises(RenderingInputError, match="not canonical"):
        preflight_case.inspect(srt_processing_manifest_path=str(preflight_case.workspace / "wrong-manifest.json"))
