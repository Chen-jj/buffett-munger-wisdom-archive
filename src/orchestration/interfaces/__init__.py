"""Public entry points and data contracts for single-asset orchestration."""

from pathlib import Path

from archive_core.domain import AssetId
from orchestration.domain.models import (
    STAGES, MediaSelection, PipelineCommand, PipelinePlan, RunIdentity, StageInspection, StagePlan,
    StageVerificationEntry, WorkspaceVerificationSummary,
)
from orchestration.infrastructure.local import AssetBusyError, load_latest_run_identity_from_store


__all__ = [
    "STAGES", "MediaSelection", "PipelineCommand", "PipelinePlan", "StagePlan", "StageInspection",
    "AssetBusyError", "build_pipeline_handler", "RunIdentity", "StageVerificationEntry",
    "WorkspaceVerificationSummary", "load_latest_run_identity", "inspect_workspace_stages",
    "build_review_workbench",
]


def build_pipeline_handler(*, runtime=None, translation_config_path=None):
    from orchestration.infrastructure.composition import build_pipeline_handler as build
    return build(runtime=runtime, translation_config_path=translation_config_path)


def load_latest_run_identity(asset_id: AssetId, output_root: str | Path) -> RunIdentity | None:
    """Recover command identity from the latest successful receipt."""
    if not isinstance(asset_id, AssetId):
        raise TypeError("asset_id must be an AssetId")
    return load_latest_run_identity_from_store(asset_id, output_root)


def inspect_workspace_stages(command: PipelineCommand, *, runtime=None,
                             translation_config_path=None) -> WorkspaceVerificationSummary:
    """Verify requested workspace stages independently without writes or locks."""
    if not isinstance(command, PipelineCommand):
        raise TypeError("command must be a PipelineCommand")
    from orchestration.infrastructure.composition import inspect_workspace_stages_impl
    return inspect_workspace_stages_impl(command, runtime=runtime, translation_config_path=translation_config_path)


def build_review_workbench(
    asset_id: AssetId,
    output_root: str | Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    mode: str = "final_qc",
    translation_config_path: str | Path | None = None,
    media_fallback_workspace: str | Path | None = None,
):
    """Build a local interactive review WebUI server for one asset workspace."""
    if not isinstance(asset_id, AssetId):
        raise TypeError("asset_id must be an AssetId")
    from orchestration.infrastructure.composition import build_review_workbench_impl
    return build_review_workbench_impl(
        asset_id=asset_id,
        output_root=output_root,
        host=host,
        port=port,
        mode=mode,
        translation_config_path=translation_config_path,
        media_fallback_workspace=media_fallback_workspace,
    )
