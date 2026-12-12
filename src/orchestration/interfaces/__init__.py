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
