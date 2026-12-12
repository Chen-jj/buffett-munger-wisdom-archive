"""Injected capabilities for inspecting and publishing quality evidence."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from quality_inspection.domain.models import HistorySnapshot


@dataclass(frozen=True)
class PreviewClipRequest:
    clip_id: str
    start_ms: int
    end_ms: int
    output_filename: str


class QualityArtifactStore(Protocol):
    def exists(self, path: str) -> bool: ...
    def read_bytes(self, path: str) -> bytes: ...
    def read_json(self, path: str) -> dict: ...
    def size(self, path: str) -> int: ...
    def sha256(self, path: str) -> str: ...
    def stage_bytes(self, path: str, data: bytes) -> None: ...
    def publish(self, staged_path: str, final_path: str, *, overwrite: bool = False) -> None: ...
    def plan_staging(self, workspace: str) -> str: ...
    def create_staging(self, staging_dir: str) -> None: ...


class Clock(Protocol):
    def now_utc(self) -> str: ...


class HistoryScanner(Protocol):
    def scan(self, asset_id: str, output_root: str, current_workspace: str) -> tuple[HistorySnapshot, ...]: ...


class HtmlReportRenderer(Protocol):
    def render(self, report_data: dict) -> str: ...


class RenderPreflightPort(Protocol):
    def __call__(self, *, asset_id: str, srt_processing_manifest_path: str,
                 output_root: str = "output") -> Any: ...


class PreviewClipRendererPort(Protocol):
    def __call__(self, *, asset_id: str, srt_processing_manifest_path: str,
                 clips: tuple[PreviewClipRequest, ...], clips_dir: str | Path,
                 output_root: str = "output") -> tuple[Any, ...]: ...


class RenderedMediaAuditorPort(Protocol):
    def __call__(self, *, source_video_path: str | Path, rendered_video_path: str | Path) -> Any: ...
