"""Advisory asset locks and persistent run receipts; failed files are retained."""

from contextlib import contextmanager
from datetime import UTC, datetime
import fcntl
from pathlib import Path
from uuid import uuid4

from archive_core.application import build_asset_workspace, build_pipeline_run_path
from archive_core.domain import AssetId
from infrastructure.infrastructure.artifacts import read_json, write_json
from orchestration.domain.models import MediaSelection, PipelineCommand, RunIdentity


class AssetBusyError(RuntimeError):
    pass


class LocalAssetLock:
    @contextmanager
    def acquire(self, command):
        from contextlib import ExitStack
        workspaces = sorted({build_asset_workspace(asset, Path(command.output_root).resolve())
                             for asset in (command.source_asset_id, command.asset_id)})
        with ExitStack() as stack:
            for workspace in workspaces:
                if workspace.is_symlink() or (workspace / ".pipeline.lock").is_symlink():
                    raise ValueError("pipeline workspace/lock cannot be a symlink")
                workspace.mkdir(parents=True, exist_ok=True)
                # Files remain; deterministic lock order also covers a shared downloaded parent.
                stream = stack.enter_context((workspace / ".pipeline.lock").open("a+"))
                try:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise AssetBusyError("asset_busy") from None
                stack.callback(fcntl.flock, stream.fileno(), fcntl.LOCK_UN)
            yield



class LocalRunStore:
    def create_run(self, command, plan):
        run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%S") + "-" + uuid4().hex[:12]
        path = build_pipeline_run_path(command.asset_id, Path(command.output_root).resolve(), run_id)
        receipt = {"schema_version": "pipeline.run.v1", "run_id": run_id, "parent_run_id": command.resume_run_id,
                   "asset_id": command.asset_id.value, "status": "running", "plan_sha256": plan.sha256,
                   "stages": [], "receipt_writes": 0, "input_identity": command.input_identity(),
                   "quality": {"technical": "pending", "semantic": "not_run", "visual": "not_run", "audio_sync": "not_run", "human_release": "not_run"}}
        write_json(path / "plan.json", plan.to_dict())
        write_json(path / "input_bindings.json", {"schema_version": "pipeline.input-bindings.v1", "asset_id": command.asset_id.value,
                                                   "evidence": {stage.stage: dict(stage.evidence) for stage in plan.stages}})
        receipt["receipt_writes"] = 2
        self.save_run(command, receipt)
        return receipt

    def save_run(self, command, receipt):
        path = build_pipeline_run_path(command.asset_id, Path(command.output_root).resolve(), receipt["run_id"])
        receipt["receipt_writes"] += 1
        write_json(path / "run.json", receipt)

    def read_run(self, command, run_id):
        path = build_pipeline_run_path(command.asset_id, Path(command.output_root).resolve(), run_id)
        receipt = read_json(path / "run.json")
        if (receipt.get("schema_version") != "pipeline.run.v1" or receipt.get("run_id") != run_id
                or receipt.get("status") not in {"running", "succeeded", "failed", "reused", "blocked"}
                or not isinstance(receipt.get("input_identity"), dict) or not isinstance(receipt.get("stages"), list)):
            raise ValueError("invalid pipeline run receipt")
        return receipt


def _parse_run_identity(asset_id: AssetId, run_id: str, receipt: dict) -> RunIdentity | None:
    if (not isinstance(receipt, dict) or receipt.get("schema_version") != "pipeline.run.v1"
            or receipt.get("run_id") != run_id or receipt.get("asset_id") != asset_id.value
            or receipt.get("status") not in ("succeeded", "reused")):
        return None
    identity = receipt.get("input_identity")
    if not isinstance(identity, dict) or identity.get("asset_id") != asset_id.value:
        return None
    locator, output_root, source = (identity[key] for key in ("locator", "output_root", "source_asset_id"))
    model_bundle_path = identity.get("model_bundle_path")
    if (not all(isinstance(value, str) and value.strip() for value in (locator, output_root, source))
            or (model_bundle_path is not None
                and (not isinstance(model_bundle_path, str) or not model_bundle_path.strip()))):
        return None
    selection = identity["selection"]
    if selection is not None:
        if not isinstance(selection, dict) or not isinstance(selection.get("chapter_numbers"), list):
            return None
        chapters = selection["chapter_numbers"]
        if any(type(chapter) is not int for chapter in chapters):
            return None
        selection = MediaSelection(selection["start_ms"], selection["end_ms"], tuple(chapters))
    source_asset_id = asset_id if source == asset_id.value else AssetId(*source.split(":"))
    command = PipelineCommand(
        asset_id, source_asset_id, locator, output_root, selection,
        model_bundle_path=model_bundle_path, download_height=identity.get("download_height"),
    )
    return RunIdentity(
        command.asset_id, command.source_asset_id, command.locator, command.output_root,
        command.selection, command.model_bundle_path, command.download_height, run_id, receipt["status"],
    )


def load_latest_run_identity_from_store(asset_id: AssetId, output_root: str | Path) -> RunIdentity | None:
    """Recover the latest successful run's command identity without modifying the workspace."""
    workspace = build_asset_workspace(asset_id, Path(output_root).resolve())
    runs = workspace / "pipeline_runs"
    if workspace.is_symlink() or runs.is_symlink():
        return None
    try:
        directories = tuple(runs.iterdir())
    except OSError:
        return None
    candidates = []
    for directory in directories:
        path = directory / "run.json"
        try:
            if directory.is_symlink() or not directory.is_dir() or path.is_symlink() or not path.is_file():
                continue
            run_id = directory.name
            identity = _parse_run_identity(asset_id, run_id, read_json(path))
            if identity is not None:
                candidates.append(((run_id[:15], path.stat().st_mtime_ns, run_id), identity))
        except (OSError, ValueError, TypeError, KeyError):
            continue
    candidates.sort(key=lambda candidate: candidate[0], reverse=True)
    return candidates[0][1] if candidates else None
