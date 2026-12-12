"""Public local rendering command boundary."""

from .preview import (
    PreviewClipSpec, RenderedMediaAuditResult, RenderedPreviewClip, RenderPreflightCueMetric,
    RenderPreflightResult, audit_rendered_media, inspect_render_preflight, render_preview_clips,
)
from .workflow import SubtitleRenderingCommand, SubtitleRenderingCommandHandler, SubtitleRenderingOutcome

__all__ = [
    "SubtitleRenderingCommand", "SubtitleRenderingCommandHandler", "SubtitleRenderingOutcome",
    "PreviewClipSpec", "RenderedMediaAuditResult", "RenderedPreviewClip", "RenderPreflightCueMetric",
    "RenderPreflightResult", "audit_rendered_media", "inspect_render_preflight", "render_preview_clips",
]

from .factory import build_subtitle_rendering_handler, verify_subtitle_rendering
