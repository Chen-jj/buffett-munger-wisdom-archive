"""Public commands and outcomes for quality inspection."""

from dataclasses import dataclass

from quality_inspection.application.workflow import QualityInspectionWorkflow, QualityInspectionWorkflowError


@dataclass(frozen=True)
class QualityInspectionCommand:
    asset_id: str
    srt_processing_manifest_path: str
    overwrite: bool = False
    render_clips: bool = True


@dataclass(frozen=True)
class QualityInspectionR7Command:
    asset_id: str
    srt_processing_manifest_path: str
    rendered_video_path: str


@dataclass(frozen=True)
class QualityInspectionOutcome:
    status: str
    qc_report_json_path: str | None
    qc_report_html_path: str | None
    manifest_path: str | None
    clips_dir: str | None
    hard_redline_passed: bool
    redlines: dict[str, str]
    r7_status: str
    comparison_summary: dict | None
    clip_count: int
    finding_count: int
    writes: int
    gate_status: str = "READY"
    unresolved_s0_count: int = 0
    error_category: str | None = None
    error_message: str | None = None


def _failed_outcome(error: QualityInspectionWorkflowError) -> QualityInspectionOutcome:
    return QualityInspectionOutcome(
        status="failed",
        qc_report_json_path=None,
        qc_report_html_path=None,
        manifest_path=None,
        clips_dir=None,
        hard_redline_passed=False,
        redlines={},
        r7_status="not_run",
        comparison_summary=None,
        clip_count=0,
        finding_count=0,
        writes=0,
        error_category=error.category,
        error_message=str(error),
    )


class QualityInspectionCommandHandler:
    def __init__(self, workflow: QualityInspectionWorkflow) -> None:
        self.workflow = workflow

    def handle(self, command: QualityInspectionCommand) -> QualityInspectionOutcome:
        if not isinstance(command, QualityInspectionCommand):
            raise ValueError("command must be a QualityInspectionCommand")
        try:
            result = self.workflow.execute(
                asset_id=command.asset_id,
                srt_processing_manifest_path=command.srt_processing_manifest_path,
                overwrite=command.overwrite,
                render_clips=command.render_clips,
            )
        except QualityInspectionWorkflowError as error:
            return _failed_outcome(error)
        return QualityInspectionOutcome(**vars(result))

    def verify(self, command: QualityInspectionCommand) -> QualityInspectionOutcome:
        try:
            result = self.workflow.verify(
                asset_id=command.asset_id,
                srt_processing_manifest_path=command.srt_processing_manifest_path,
            )
        except QualityInspectionWorkflowError as error:
            return _failed_outcome(error)
        return QualityInspectionOutcome(**vars(result))

    def refresh_r7(self, command: QualityInspectionR7Command) -> QualityInspectionOutcome:
        try:
            result = self.workflow.refresh_r7(
                asset_id=command.asset_id,
                srt_processing_manifest_path=command.srt_processing_manifest_path,
                rendered_video_path=command.rendered_video_path,
            )
        except QualityInspectionWorkflowError as error:
            return _failed_outcome(error)
        return QualityInspectionOutcome(**vars(result))
