"""Compose quality inspection with local storage and injected rendering ports."""

from pathlib import Path

from quality_inspection.application.workflow import QualityInspectionWorkflow
from quality_inspection.interfaces.workflow import QualityInspectionCommandHandler

from .html_report import LocalHtmlReportRenderer
from .local import LocalHistoryScanner, LocalQualityArtifactStore, SystemClock


def _unconfigured_port(**kwargs):
    raise RuntimeError("port not configured")


def build_quality_inspection_handler(
    *,
    output_root: str = "output",
    render_preflight=None,
    clip_renderer=None,
    media_auditor=None,
    history_root: str | Path | None = None,
    artifacts=None,
    clock=None,
    history_scanner=None,
    html_renderer=None,
) -> QualityInspectionCommandHandler:
    if artifacts is None:
        artifacts = LocalQualityArtifactStore()
    workflow = QualityInspectionWorkflow(
        artifacts=artifacts,
        clock=clock if clock is not None else SystemClock(),
        history_scanner=history_scanner if history_scanner is not None else LocalHistoryScanner(
            artifacts, history_root=history_root,
        ),
        html_renderer=html_renderer if html_renderer is not None else LocalHtmlReportRenderer(),
        render_preflight=render_preflight,
        clip_renderer=clip_renderer if clip_renderer is not None else _unconfigured_port,
        media_auditor=media_auditor if media_auditor is not None else _unconfigured_port,
        output_root=output_root,
    )
    return QualityInspectionCommandHandler(workflow)
