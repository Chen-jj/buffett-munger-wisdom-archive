"""Exercise preview clips with the real input chain and ASS codec, offline media tools, and local files."""

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pysubs2
import pytest

from infrastructure.infrastructure.process import ProcessResult
from subtitle_rendering.infrastructure.ass import Pysubs2AssCodec
from subtitle_rendering.infrastructure.ffmpeg import RenderAdapterError
from subtitle_rendering.infrastructure.probe import MediaProbeError
from subtitle_rendering.interfaces import PreviewClipSpec, RenderedPreviewClip, render_preview_clips
from tests.subtitle_rendering.test_preview_preflight import preflight_case
from tests.subtitle_rendering.workflow_fakes import WorkflowCase


@pytest.fixture
def preview_case(preflight_case, tmp_path):
    case = preflight_case
    renders, staged_probes = [], []
    state = SimpleNamespace(
        clips_dir=tmp_path / "preview" / "clips", renders=renders, staged_probes=staged_probes,
        workspace=case.workspace, probe=case.probe, ffmpeg=case.ffmpeg, font_path=case.font_path,
        failure=False, empty_mp4=False, metadata=[],
    )

    def process(command, **kwargs):
        if command[0] == "test-ffprobe":
            if renders and command[-1] == str(renders[-1].path):
                clip = renders[-1]
                assert clip.path.read_bytes() == clip.data
                staged_probes.append(clip.path)
                metadata = state.metadata[len(staged_probes) - 1] if state.metadata else {
                    "format": {"duration": "1.426000"},
                    "streams": [{"codec_type": "video", "duration": "1.400000"}],
                }
                return ProcessResult(tuple(command), 0, json.dumps(metadata), "")
            return case.probe(command, **kwargs)
        assert command[0] == "test-ffmpeg"
        if "-n" in command:
            staging, video = Path(kwargs["cwd"]), Path(command[-1])
            assert video.parent == staging and video.suffix == ".mp4" and not video.exists()
            assert staging.name.startswith(".preview-clip-")
            ass = (staging / "clip.ass").read_text(encoding="utf-8")
            data = b"" if state.empty_mp4 else f"mock MP4 {len(renders)}".encode()
            video.write_bytes(data)
            renders.append(SimpleNamespace(command=tuple(command), path=video, ass=ass, data=data))
            return ProcessResult(tuple(command), int(state.failure), "", "mux failed" if state.failure else "")
        return case.ffmpeg.text(command, **kwargs)

    def render(clips, **kwargs):
        options = dict(asset_id=WorkflowCase.asset_id,
                       srt_processing_manifest_path=str(case.workspace / "srt_processing_manifest.json"),
                       clips=clips, clips_dir=state.clips_dir, output_root=str(case.workspace.parent),
                       config_path=case.config_path, process_runner=process, binary_process_runner=case.ffmpeg.binary,
                       ffprobe_executable="test-ffprobe", ffmpeg_executable="test-ffmpeg")
        return render_preview_clips(**(options | kwargs))

    state.render = render
    return state


def _events(document):
    return [(event.name, event.style, event.start, event.end, event.text, event.marginv) for event in document.events]


def _snapshot(directory):
    return {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in directory.iterdir()}


def test_empty_clips_do_not_prepare_output_or_call_tools(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("an empty preview batch must not create a directory or call a media tool")

    clips_dir = tmp_path / "missing-parent" / "clips"
    monkeypatch.setattr(Path, "mkdir", unexpected)
    assert render_preview_clips(asset_id="unused", srt_processing_manifest_path="unused",
                                clips=(), clips_dir=clips_dir, config_path=tmp_path / "missing.yaml",
                                process_runner=unexpected, binary_process_runner=unexpected) == ()
    assert not clips_dir.parent.exists()


def test_single_clip_reuses_render_settings_and_atomically_publishes(preview_case, monkeypatch):
    case = preview_case
    spec = PreviewClipSpec("between", 311, 1701, "boundaries.mp4")
    through_parent = case.clips_dir.parent.parent / "unused" / ".." / "preview" / "clips"
    final = case.clips_dir.resolve() / spec.output_filename
    before = _snapshot(case.workspace)
    full_ass, published, writes = [], [], []
    validate = Pysubs2AssCodec.validate
    replace = os.replace
    write = Path.write_bytes

    def observe_validation(codec, data, plan, source):
        validate(codec, data, plan, source)
        full_ass.append(pysubs2.SSAFile.from_string(data.decode("utf-8"), "ass"))

    def observe_replace(source, target):
        assert Path(target) == final and not final.exists()
        assert case.staged_probes == [Path(source)]
        published.append((Path(source), Path(target)))
        return replace(source, target)

    def observe_write(path, data):
        writes.append(path)
        return write(path, data)

    monkeypatch.setattr(Pysubs2AssCodec, "validate", observe_validation)
    monkeypatch.setattr(os, "replace", observe_replace)
    monkeypatch.setattr(Path, "write_bytes", observe_write)

    [result] = case.render((spec,), clips_dir=through_parent)

    [render] = case.renders
    assert render.command == (
        "test-ffmpeg", "-nostdin", "-ss", "0.311", "-i", str(case.workspace / "video.mp4"), "-t", "1.390",
        "-vf", "scale=-2:720:flags=lanczos:in_range=auto:out_range=tv,ass=filename=clip.ass:fontsdir="
        + str(case.font_path.parent.resolve()),
        "-map", "0:v:0", "-map", "0:a?", "-sn", "-dn", "-c:v", "libx264", "-crf", "18",
        "-preset", "medium", "-pix_fmt", "yuv420p", "-color_range", "tv",
        "-bsf:v", "h264_metadata=video_full_range_flag=0", "-c:a", "copy",
        "-fps_mode:v", "passthrough", "-map_metadata", "0", "-map_chapters", "0", "-movflags", "+faststart",
        "-n", str(render.path),
    )
    assert full_ass
    ass = pysubs2.SSAFile.from_string(render.ass, "ass")
    assert ass.info == full_ass[0].info and ass.styles == full_ass[0].styles
    assert _events(ass) == [
        ("c1", "ZH", 0, 910, "我们 同意。", full_ass[0].events[0].marginv),
        ("c1", "EN", 0, 910, "We agree.", 0),
        ("c2", "ZH", 990, 1390, "确实。", full_ass[0].events[2].marginv),
        ("c2", "EN", 990, 1390, "Indeed.", 0),
    ]
    assert published == [(render.path, final)]
    assert render.path.parent.parent == case.clips_dir.resolve() and not render.path.parent.exists()
    assert writes == [render.path.parent / "clip.ass", render.path]
    assert final.read_bytes() == render.data
    assert result == RenderedPreviewClip(spec.clip_id, 311, 1701, str(final), 1426, len(render.data),
                                         hashlib.sha256(render.data).hexdigest())
    assert _snapshot(case.workspace) == before


def test_multiple_clips_preserve_order_and_skip_absent_or_collapsed_events(preview_case):
    case = preview_case
    specs = (
        PreviewClipSpec("silent", 2500, 3500, "z.mp4"),
        PreviewClipSpec("first-only", 845, 1227, "a.mp4"),
        PreviewClipSpec("collapsed-edges", 1214, 1302, "m.mp4"),
    )
    case.metadata = [
        {"format": {}, "streams": [{"codec_type": "video", "duration": "0.900000"}]},
        {"format": {"duration": "N/A"}, "streams": [{"codec_type": "video"}]},
        {"streams": [{"codec_type": "video", "duration": "N/A"}]},
    ]
    # A list exercises the supported sequence input alongside the tuple cases.
    results = case.render(list(specs))

    assert results == tuple(
        RenderedPreviewClip(spec.clip_id, spec.start_ms, spec.end_ms, str(case.clips_dir.resolve() / spec.output_filename),
                            duration, len(render.data), hashlib.sha256(render.data).hexdigest())
        for spec, render, duration in zip(specs, case.renders, (900, 382, 88), strict=True)
    )
    assert all(Path(result.output_path).read_bytes() == render.data for result, render in zip(results, case.renders))
    assert sorted(path.name for path in case.clips_dir.iterdir()) == ["a.mp4", "m.mp4", "z.mp4"]
    silent, first, collapsed = [pysubs2.SSAFile.from_string(render.ass, "ass") for render in case.renders]
    assert silent.info == first.info == collapsed.info
    assert silent.styles == first.styles == collapsed.styles and set(first.styles) == {"ZH", "EN"}
    assert not silent.events and not collapsed.events
    assert [(event.name, event.style, event.start, event.end, event.text) for event in first.events] == [
        ("c1", "ZH", 0, 370, "我们 同意。"), ("c1", "EN", 0, 370, "We agree."),
    ]


@pytest.mark.parametrize("second,field", [
    (PreviewClipSpec("same", 200, 300, "other.mp4"), "clip_id"),
    (PreviewClipSpec("other", 200, 300, "same.mp4"), "output_filename"),
])
def test_duplicate_clip_specs_are_rejected_before_processing(preview_case, second, field):
    case = preview_case
    with pytest.raises(ValueError, match=field):
        case.render((PreviewClipSpec("same", 100, 200, "same.mp4"), second))
    assert not case.probe.calls and not case.ffmpeg.calls and not case.clips_dir.exists()


@pytest.mark.parametrize("clips", ["clip", (object(),), None])
def test_clip_specs_must_be_a_sequence_of_clip_objects(preview_case, clips):
    with pytest.raises((ValueError, TypeError)):
        preview_case.render(clips)
    assert not preview_case.probe.calls and not preview_case.clips_dir.exists()


def test_out_of_bounds_clip_stops_the_batch_before_rendering(preview_case):
    case = preview_case
    with pytest.raises(ValueError, match="duration"):
        case.render((PreviewClipSpec("valid", 0, 100, "valid.mp4"),
                     PreviewClipSpec("too-long", 100, 3501, "out-of-range.mp4")))
    assert not case.renders
    assert not case.clips_dir.exists() or not list(case.clips_dir.iterdir())


@pytest.mark.parametrize("kind", ["symlink", "dangling symlink", "file"])
def test_invalid_clip_directory_is_rejected(preview_case, tmp_path, kind):
    case = preview_case
    clips_dir, target = tmp_path / "clips", tmp_path / "target"
    if kind == "file":
        clips_dir.write_bytes(b"existing file")
    else:
        if kind == "symlink":
            target.mkdir()
        clips_dir.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match="clips_dir"):
        case.render((PreviewClipSpec("one", 0, 100, "one.mp4"),), clips_dir=clips_dir)
    assert not case.renders
    if kind == "file":
        assert clips_dir.read_bytes() == b"existing file"
    else:
        assert clips_dir.is_symlink()
        assert not target.exists() or not list(target.iterdir())


def test_render_failure_cleans_partial_output_and_can_be_retried(preview_case):
    case = preview_case
    spec = PreviewClipSpec("one", 0, 300, "one.mp4")
    case.failure = True
    with pytest.raises(RenderAdapterError, match="render_failed"):
        case.render((spec,))
    assert len(case.renders) == 1 and not case.staged_probes
    assert list(case.clips_dir.iterdir()) == []

    case.failure = False
    [result] = case.render((spec,))
    assert Path(result.output_path).read_bytes() == case.renders[-1].data


def test_nonpositive_reported_duration_prevents_publication(preview_case):
    case = preview_case
    case.metadata = [{"format": {"duration": "0"}, "streams": [{"codec_type": "video"}]}]
    with pytest.raises(MediaProbeError, match="duration"):
        case.render((PreviewClipSpec("one", 0, 300, "one.mp4"),))
    assert list(case.clips_dir.iterdir()) == []


def test_empty_render_prevents_probe_and_publication(preview_case):
    case = preview_case
    case.empty_mp4 = True
    with pytest.raises((RenderAdapterError, ValueError)):
        case.render((PreviewClipSpec("one", 0, 300, "one.mp4"),))
    assert not case.staged_probes and list(case.clips_dir.iterdir()) == []


@pytest.mark.parametrize("filename", ["subtitle_rendering_manifest.json", "video.mp4"])
def test_clip_destination_cannot_replace_production_artifacts(preview_case, filename):
    case = preview_case
    manifest = case.workspace / "subtitle_rendering_manifest.json"
    manifest.write_bytes(b"existing production manifest")
    before = _snapshot(case.workspace)
    with pytest.raises(ValueError):
        case.render((PreviewClipSpec("one", 0, 300, filename),), clips_dir=case.workspace)
    assert not case.renders and _snapshot(case.workspace) == before
