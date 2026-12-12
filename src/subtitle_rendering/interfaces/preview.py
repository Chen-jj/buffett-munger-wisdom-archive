"""Public data and entry points for read-only rendering checks."""

from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
import unicodedata

from infrastructure.infrastructure.process import run_process, run_process_bytes


@dataclass(frozen=True)
class PreviewClipSpec:
    clip_id: str
    start_ms: int
    end_ms: int
    output_filename: str

    def __post_init__(self) -> None:
        if not isinstance(self.clip_id, str) or not self.clip_id.strip():
            raise ValueError("clip_id must be non-empty")
        if type(self.start_ms) is not int or type(self.end_ms) is not int or not 0 <= self.start_ms < self.end_ms:
            raise ValueError("clip times must be integers with 0 <= start_ms < end_ms")
        name = self.output_filename
        if (not isinstance(name, str) or not name.strip() or PureWindowsPath(name).name != name
                or any(token in name for token in ("/", "\\", ".."))
                or any(unicodedata.category(character) == "Cc" for character in name)):
            raise ValueError("output_filename must be a non-empty basename without traversal or control characters")


@dataclass(frozen=True)
class RenderedPreviewClip:
    clip_id: str
    start_ms: int
    end_ms: int
    output_path: str
    duration_ms: int
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class RenderPreflightCueMetric:
    cue_id: str
    start_ms: int
    end_ms: int
    ass_start_ms: int
    ass_end_ms: int
    chinese_line_count: int
    english_line_count: int
    max_chinese_width: float
    max_english_width: float
    box_height: float
    within_safe_area: bool

    def __post_init__(self) -> None:
        for name in ("max_chinese_width", "max_english_width", "box_height"):
            object.__setattr__(self, name, float(getattr(self, name)))


@dataclass(frozen=True)
class RenderPreflightResult:
    r5_passed: bool
    r5_findings: tuple[dict, ...]
    r6_passed: bool
    r6_findings: tuple[dict, ...]
    cue_metrics: tuple[RenderPreflightCueMetric, ...]
    profile_summary: dict[str, object]


@dataclass(frozen=True)
class RenderedMediaAuditResult:
    r7_passed: bool
    r7_status: str
    findings: tuple[dict, ...]
    color_range: str | None
    pixel_format: str | None
    audio_hash_match: bool | None
    audio_duration_match: bool | None
    source_audio_sha256: str | None
    rendered_audio_sha256: str | None
    rendered_video_path: str | None

    def __post_init__(self) -> None:
        if self.r7_status not in ("passed", "failed"):
            raise ValueError("r7_status must be passed or failed")


def render_preview_clips(
    *,
    asset_id: str,
    srt_processing_manifest_path: str,
    clips: tuple[PreviewClipSpec, ...],
    clips_dir: str | Path,
    output_root: str = "output",
    config_path: str | Path | None = None,
    process_runner=run_process,
    binary_process_runner=run_process_bytes,
    ffprobe_executable: str = "ffprobe",
    ffmpeg_executable: str = "ffmpeg",
) -> tuple[RenderedPreviewClip, ...]:
    """Render requested windows using the production subtitle profile."""
    from subtitle_rendering.infrastructure.preview import render_preview_clips as render

    return render(asset_id=asset_id, srt_processing_manifest_path=srt_processing_manifest_path,
                  clips=clips, clips_dir=clips_dir, output_root=output_root, config_path=config_path,
                  process_runner=process_runner, binary_process_runner=binary_process_runner,
                  ffprobe_executable=ffprobe_executable, ffmpeg_executable=ffmpeg_executable)


def inspect_render_preflight(
    *, asset_id: str, srt_processing_manifest_path: str, output_root: str = "output",
    config_path: str | Path | None = None, process_runner=run_process, binary_process_runner=run_process_bytes,
    ffprobe_executable: str = "ffprobe", ffmpeg_executable: str = "ffmpeg",
) -> RenderPreflightResult:
    """Inspect authoritative cues and verify libass font selection before rendering."""
    from subtitle_rendering.infrastructure.preview import inspect_render_preflight as inspect

    return inspect(asset_id=asset_id, srt_processing_manifest_path=srt_processing_manifest_path,
                   output_root=output_root, config_path=config_path, process_runner=process_runner,
                   binary_process_runner=binary_process_runner, ffprobe_executable=ffprobe_executable,
                   ffmpeg_executable=ffmpeg_executable)


def audit_rendered_media(
    *, source_video_path: str | Path, rendered_video_path: str | Path, process_runner=run_process,
    ffprobe_executable: str = "ffprobe", ffmpeg_executable: str = "ffmpeg",
) -> RenderedMediaAuditResult:
    """Check the finished video's color and copied audio streams."""
    from subtitle_rendering.infrastructure.preview import audit_rendered_media as audit

    return audit(source_video_path=source_video_path, rendered_video_path=rendered_video_path,
                 process_runner=process_runner, ffprobe_executable=ffprobe_executable,
                 ffmpeg_executable=ffmpeg_executable)
