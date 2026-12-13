"""Compose subtitle preflight, clip rendering, and rendered media checks."""

from collections.abc import Sequence
import hashlib
import os
from pathlib import Path
import tempfile

from archive_core.domain import ArtifactType, canonical_filename
from archive_core.interfaces import (
    FinalBilingualDraftDTO, FinalCueDTO, StageManifestDTO, SubtitleRenderPlanDTO, project_ass_time_ms,
    resolve_font_path,
)
from archive_core.interfaces.bilingual import chinese_display_groups
from subtitle_rendering.application.inputs import RenderingInputError, load_render_inputs, parse_json
from subtitle_rendering.domain.layout import build_render_plan, layout_cue, layout_english, scale_profile
from subtitle_rendering.domain.models import LayoutError
from subtitle_rendering.interfaces.preview import (
    PreviewClipSpec, RenderedMediaAuditResult, RenderedPreviewClip, RenderPreflightCueMetric, RenderPreflightResult,
)

from .ass import Pysubs2AssCodec
from .composition import load_render_profile
from .ffmpeg import FfmpegRenderer, RenderAdapterError
from .fonts import ExactFontAdapter, FontValidationError, RegexGraphemeSegmenter, validate_libass_font_selection
from .local import LocalRenderingArtifactStore
from .probe import FfprobeMediaProbe, MediaProbeError, MediaProbeUnavailable, _seconds


def render_preview_clips(
    *, asset_id, srt_processing_manifest_path, clips, clips_dir, output_root, config_path,
    process_runner, binary_process_runner, ffprobe_executable, ffmpeg_executable,
) -> tuple[RenderedPreviewClip, ...]:
    if not isinstance(clips, Sequence) or isinstance(clips, (str, bytes, bytearray)):
        raise ValueError("clips must be a sequence of PreviewClipSpec")
    clips = tuple(clips)
    if any(not isinstance(clip, PreviewClipSpec) for clip in clips):
        raise ValueError("clips must be a sequence of PreviewClipSpec")
    if not clips:
        return ()
    if len({clip.clip_id for clip in clips}) != len(clips):
        raise ValueError("clips must have unique clip_id values")
    if len({clip.output_filename for clip in clips}) != len(clips):
        raise ValueError("clips must have unique output_filename values")

    clips_dir = Path(clips_dir)
    if clips_dir.is_symlink():
        raise ValueError("clips_dir must not be a symlink")
    clips_dir = clips_dir.resolve()
    if clips_dir.exists() and not clips_dir.is_dir():
        raise ValueError("clips_dir must be a directory")

    profile = load_render_profile(config_path)
    artifacts = LocalRenderingArtifactStore()
    probe = FfprobeMediaProbe(executable=ffprobe_executable, process=process_runner)
    inputs = load_render_inputs(asset_id=asset_id, srt_processing_manifest_path=srt_processing_manifest_path,
                                artifacts=artifacts, probe=probe, output_root=output_root)
    for clip in clips:
        if clip.end_ms > inputs.source_plan.media.duration_ms:
            raise ValueError(f"clip {clip.clip_id!r} end_ms exceeds media duration")
    workspace = inputs.workspace.resolve()
    if clips_dir.is_relative_to(workspace):
        reserved_names = {canonical_filename(kind).casefold() for kind in ArtifactType}
        for clip in clips:
            if (clips_dir / clip.output_filename).relative_to(workspace).parts[0].casefold() in reserved_names:
                raise ValueError("preview clips cannot use workspace production artifact paths")

    font = ExactFontAdapter(profile.font, tuple(text for cue in inputs.source_plan.cues
                                                for text in (cue.chinese_text, cue.english_text)), allow_download=False)
    codec = Pysubs2AssCodec()
    renderer = FfmpegRenderer(executable=ffmpeg_executable, process=process_runner, binary_process=binary_process_runner)
    tools = renderer.tool_identity(pysubs2_version=codec.library_version, ffprobe_version=probe.version())
    plan = build_render_plan(asset_id=asset_id, inputs=inputs.evidence, input_media=inputs.media,
                             source_plan=inputs.source_plan, profile=profile, font=font.identity,
                             tools=tools, measurer=font, segmenter=RegexGraphemeSegmenter())
    ass = codec.encode(plan, inputs.source_plan)
    codec.validate(ass, plan, inputs.source_plan)

    source_video_path = str(inputs.workspace / canonical_filename(ArtifactType.SOURCE_VIDEO))
    fonts_dir = str(resolve_font_path(profile.font.path).parent)
    clips_dir.mkdir(parents=True, exist_ok=True)
    rendered = []
    for clip in clips:
        final_path = clips_dir / clip.output_filename
        with tempfile.TemporaryDirectory(dir=clips_dir, prefix=".preview-clip-") as staging_dir:
            staging = Path(staging_dir)
            (staging / "clip.ass").write_bytes(codec.encode_clip(plan, inputs.source_plan, clip.start_ms, clip.end_ms))
            staged_video = staging / "clip.mp4"
            command = renderer.build_clip_command(
                video_path=source_video_path, ass_path="clip.ass", fonts_dir=fonts_dir, output_path=str(staged_video),
                profile=profile, start_ms=clip.start_ms, end_ms=clip.end_ms,
                mapping=plan.stream_mapping, source_height=inputs.media.video.height,
            )
            renderer.render(command, cwd=staging_dir)
            if staged_video.is_symlink() or not staged_video.is_file():
                raise RenderAdapterError("render_validation_failed", "preview render did not produce a regular MP4 file")
            size_bytes = artifacts.size(str(staged_video))
            if size_bytes <= 0:
                raise RenderAdapterError("render_validation_failed", "preview MP4 is empty")
            duration_ms = probe.inspect_duration_ms(str(staged_video))
            if duration_ms is None:
                duration_ms = clip.end_ms - clip.start_ms
            sha256 = artifacts.sha256(str(staged_video))
            os.replace(staged_video, final_path)
        rendered.append(RenderedPreviewClip(clip.clip_id, clip.start_ms, clip.end_ms, str(final_path),
                                           duration_ms, size_bytes, sha256))
    return tuple(rendered)


def _finding(rule: str, code: str, reason: str, cue: FinalCueDTO | None = None) -> dict:
    return {
        "rule_id": rule, "code": code, "severity": "error", "reason": reason,
        "cue_id": None if cue is None else cue.id,
        "start_ms": None if cue is None else cue.start_ms,
        "end_ms": None if cue is None else cue.end_ms,
    }


def _cue_metric(cue, layout=None) -> RenderPreflightCueMetric:
    if layout is None:
        return RenderPreflightCueMetric(
            cue.id, cue.start_ms, cue.end_ms, project_ass_time_ms(cue.start_ms), project_ass_time_ms(cue.end_ms),
            0, 0, 0.0, 0.0, 0.0, False,
        )
    return RenderPreflightCueMetric(
        cue.id, cue.start_ms, cue.end_ms, layout.ass_start_ms, layout.ass_end_ms,
        len(layout.chinese_lines), len(layout.english_lines), max(line.width for line in layout.chinese_lines),
        max(line.width for line in layout.english_lines), layout.expected_bounds.bottom - layout.expected_bounds.top,
        True,
    )


def _read_verified_draft(artifacts, manifest_path: str, asset_id: str) -> FinalBilingualDraftDTO:
    # The input loader reaches ffprobe only after checking the evidence chain. Recheck
    # the draft fingerprint when recovering cue rows without a media probe result.
    try:
        manifest = StageManifestDTO.from_dict(parse_json(artifacts.read_bytes(manifest_path)))
        draft_path = Path(manifest_path).parent / canonical_filename(ArtifactType.FINAL_BILINGUAL_DRAFT)
        evidence = manifest.inputs["final_bilingual_draft"]
        if manifest.asset_id != asset_id or manifest.stage != "srt_export" or Path(evidence.path) != draft_path.absolute():
            raise ValueError("SRT manifest identity changed during preflight")
        raw = artifacts.read_bytes(str(draft_path))
        if len(raw) != evidence.size_bytes or hashlib.sha256(raw).hexdigest() != evidence.sha256:
            raise ValueError("final draft evidence changed during preflight")
        draft = FinalBilingualDraftDTO.from_dict(parse_json(raw))
        if draft.asset_id != asset_id:
            raise ValueError("final draft asset differs from the requested asset")
        return draft
    except (OSError, ValueError, KeyError) as error:
        raise RenderingInputError(str(error)) from error


def _check_ass(inputs, profile, font, style, safe_area, layouts, probe, renderer) -> dict | None:
    codec = Pysubs2AssCodec()
    try:
        tools = renderer.tool_identity(pysubs2_version=codec.library_version, ffprobe_version=probe.version())
    except RenderAdapterError as error:
        return _finding("R5", "tool_unavailable", error.diagnostic)
    except (OSError, MediaProbeError) as error:
        return _finding("R5", "tool_unavailable", str(error))
    try:
        plan = SubtitleRenderPlanDTO(inputs.asset.value, inputs.evidence, inputs.media, profile, profile.sha256,
                                     font.identity, tools, style, safe_area, tuple(layouts))
        ass = codec.encode(plan, inputs.source_plan)
        codec.validate(ass, plan, inputs.source_plan)
    except ValueError as error:
        return _finding("R5", "ass_validation_failed", str(error))
    first = plan.cues[0]
    midpoint = (first.ass_start_ms + first.ass_end_ms) // 2
    try:
        with tempfile.TemporaryDirectory() as directory:
            ass_path = Path(directory) / "bilingual.ass"
            ass_path.write_bytes(ass)
            frame = renderer.render_transparent_frame(
                str(ass_path), str(resolve_font_path(font.identity.spec.path).parent),
                style.play_res_x, style.play_res_y, midpoint, cwd=directory,
            )
            validate_libass_font_selection(frame.stderr, font.identity)
    except RenderAdapterError as error:
        return _finding("R5", error.category, error.diagnostic, inputs.source_plan.cues[0])
    except (OSError, ValueError) as error:
        return _finding("R5", "libass_font_selection", str(error), inputs.source_plan.cues[0])
    return None


def inspect_render_preflight(
    *, asset_id, srt_processing_manifest_path, output_root, config_path, process_runner,
    binary_process_runner, ffprobe_executable, ffmpeg_executable,
) -> RenderPreflightResult:
    profile = load_render_profile(config_path)
    profile_summary = {
        "profile_name": profile.name, "profile_sha256": profile.sha256, "preset": profile.preset,
        "font_ass_name": profile.font.ass_fontname, "font_sha256": profile.font.sha256,
        "play_res_x": None, "play_res_y": None, "maximum_subtitle_height": None,
        "chinese_font_size": None, "english_font_size": None, "maximum_total_lines": profile.maximum_total_lines,
    }
    artifacts = LocalRenderingArtifactStore()
    probe = FfprobeMediaProbe(executable=ffprobe_executable, process=process_runner)
    try:
        inputs = load_render_inputs(asset_id=asset_id, srt_processing_manifest_path=srt_processing_manifest_path,
                                    artifacts=artifacts, probe=probe, output_root=output_root)
    except RenderingInputError as error:
        if not isinstance(error.__cause__, MediaProbeUnavailable):
            raise
        cues = _read_verified_draft(artifacts, srt_processing_manifest_path, asset_id).cues
        r5 = (_finding("R5", "tool_unavailable", str(error)),)
        r6 = tuple(_finding("R6", "layout_unverified", "Media dimensions are unavailable.", cue) for cue in cues)
        return RenderPreflightResult(False, r5, False, r6, tuple(_cue_metric(cue) for cue in cues), profile_summary)

    r5, r6, layouts = [], [], {}
    style, scale_error, font = None, None, None
    try:
        style, safe_area = scale_profile(profile, inputs.media.video.width, inputs.media.video.height)
    except LayoutError as error:
        scale_error = str(error)
    else:
        for name in ("play_res_x", "play_res_y", "maximum_subtitle_height", "chinese_font_size", "english_font_size"):
            profile_summary[name] = getattr(style, name)
    try:
        font = ExactFontAdapter(profile.font, (), allow_download=False)
    except FontValidationError as error:
        r5.append(_finding("R5", "font_invalid", str(error)))
    segmenter = RegexGraphemeSegmenter()
    for group in chinese_display_groups(inputs.source_plan.cues):
        english_layouts = {}
        for cue in group:
            glyphs_valid = False
            if font is not None:
                try:
                    font.validate_glyphs((cue.chinese_text, cue.english_text))
                    glyphs_valid = True
                except FontValidationError as error:
                    r5.append(_finding("R5", "missing_glyph", str(error), cue))
            if style is None:
                r6.append(_finding("R6", "layout_failed", scale_error, cue))
            elif not glyphs_valid:
                r6.append(_finding("R6", "layout_unverified", "The exact font could not measure this cue.", cue))
            else:
                try:
                    english_layouts[cue.id] = layout_english(cue, style, safe_area, font, segmenter)
                except FontValidationError as error:
                    r5.append(_finding("R5", "font_invalid", str(error), cue))
                    r6.append(_finding("R6", "layout_unverified", "The exact font could not measure this cue.", cue))
                except ValueError as error:
                    r6.append(_finding("R6", "layout_failed", str(error), cue))
        if len(english_layouts) != len(group):
            for cue in group:
                if cue.id in english_layouts:
                    r6.append(_finding("R6", "layout_unverified", "The English height of this display group is unavailable.", cue))
            continue
        max_en_lines = max(len(layout.metrics) for layout in english_layouts.values())
        for cue in group:
            try:
                layouts[cue.id] = layout_cue(cue, style, safe_area, font, segmenter,
                                             english=english_layouts[cue.id], max_en_lines=max_en_lines)
            except FontValidationError as error:
                r5.append(_finding("R5", "font_invalid", str(error), cue))
                r6.append(_finding("R6", "layout_unverified", "The exact font could not measure this cue.", cue))
            except ValueError as error:
                r6.append(_finding("R6", "layout_failed", str(error), cue))

    if not r5 and not r6:
        renderer = FfmpegRenderer(executable=ffmpeg_executable, process=process_runner,
                                  binary_process=binary_process_runner)
        finding = _check_ass(inputs, profile, font, style, safe_area, layouts.values(), probe, renderer)
        if finding is not None:
            r5.append(finding)
    metrics = tuple(_cue_metric(cue, layouts.get(cue.id)) for cue in inputs.source_plan.cues)
    r6.sort(key=lambda finding: finding["start_ms"])
    return RenderPreflightResult(not r5, tuple(r5), not r6, tuple(r6), metrics, profile_summary)


def audit_rendered_media(
    *, source_video_path, rendered_video_path, process_runner, ffprobe_executable, ffmpeg_executable,
) -> RenderedMediaAuditResult:
    source, rendered = str(source_video_path), str(rendered_video_path)
    probe = FfprobeMediaProbe(executable=ffprobe_executable, process=process_runner)
    findings, audio = [], {}
    color_range = pixel_format = None
    hash_match = duration_match = source_hash = rendered_hash = None
    for label, path in (("source", source), ("rendered", rendered)):
        try:
            streams = probe.inspect_streams(path)
        except MediaProbeError as error:
            findings.append(_finding("R7", "probe_failed", f"Cannot inspect {label} media ({path}): {error}"))
            continue
        audio[label] = [stream for stream in streams if stream.get("codec_type") == "audio"]
        video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
        if video is None:
            findings.append(_finding("R7", "video_stream_missing", f"The {label} media has no video stream."))
        elif label == "rendered":
            pixel_format = video.get("pix_fmt") if isinstance(video.get("pix_fmt"), str) else None
            color_range = video.get("color_range") if isinstance(video.get("color_range"), str) else None
            if pixel_format != "yuv420p":
                findings.append(_finding("R7", "pixel_format", f"Expected rendered yuv420p, got {pixel_format!r}."))
            if color_range != "tv":
                findings.append(_finding("R7", "color_range", f"Expected rendered TV color range, got {color_range!r}."))

    if len(audio) == 2:
        source_audio, rendered_audio = audio["source"], audio["rendered"]
        if len(source_audio) != len(rendered_audio):
            hash_match = duration_match = False
            findings.append(_finding("R7", "audio_stream_count",
                                     f"Expected {len(source_audio)} audio streams, got {len(rendered_audio)}."))
        elif source_audio:
            duration_match = True
            for index, (original, copy) in enumerate(zip(source_audio, rendered_audio), 1):
                try:
                    expected = _seconds(original.get("duration"), "source audio duration")
                    actual = _seconds(copy.get("duration"), "rendered audio duration")
                    if expected < 0 or actual < 0:
                        raise MediaProbeError("audio durations must be nonnegative")
                    if expected != actual:
                        raise MediaProbeError(f"expected {expected} microseconds, got {actual}")
                except MediaProbeError as error:
                    duration_match = False
                    findings.append(_finding("R7", "audio_duration", f"Audio stream {index} duration differs or is unavailable ({error})."))
            renderer = FfmpegRenderer(executable=ffmpeg_executable, process=process_runner)
            hashes = {}
            for label, path in (("source", source), ("rendered", rendered)):
                try:
                    hashes[label] = renderer.audio_stream_sha256(path)
                except RenderAdapterError as error:
                    findings.append(_finding("R7", "audio_hash_failed", f"Cannot hash {label} audio ({path}): {error.diagnostic}"))
            source_hash, rendered_hash = hashes.get("source"), hashes.get("rendered")
            hash_match = len(hashes) == 2 and source_hash == rendered_hash
            if len(hashes) == 2 and not hash_match:
                findings.append(_finding("R7", "audio_hash_mismatch", "Rendered audio SHA-256 differs from the source."))

    passed = not findings
    return RenderedMediaAuditResult(passed, "passed" if passed else "failed", tuple(findings), color_range,
                                    pixel_format, hash_match, duration_match, source_hash, rendered_hash, rendered)
