"""Filesystem evidence, publication, and read-only history discovery for QC."""

from dataclasses import replace
from datetime import datetime, timezone
from hashlib import file_digest
import json
import os
from pathlib import Path
from uuid import uuid4

from quality_inspection.application.inputs import QC_REPORT_JSON, compute_history_snapshot_from_workspace
from quality_inspection.domain.models import HistorySnapshot


class LocalQualityArtifactStore:
    def exists(self, path: str) -> bool:
        return os.path.lexists(path)

    def read_bytes(self, path: str) -> bytes:
        return Path(path).read_bytes()

    def read_json(self, path: str) -> dict:
        data = json.loads(self.read_bytes(path))
        if not isinstance(data, dict):
            raise ValueError(f"Expected a JSON object in {path}")
        return data

    def size(self, path: str) -> int:
        return Path(path).stat().st_size

    def sha256(self, path: str) -> str:
        with Path(path).open("rb") as stream:
            return file_digest(stream, "sha256").hexdigest()

    def plan_staging(self, workspace: str) -> str:
        return str(Path(workspace) / f".qc-staging-{uuid4().hex}")

    def create_staging(self, staging_dir: str) -> None:
        Path(staging_dir).mkdir(parents=True, exist_ok=False)

    def stage_bytes(self, path: str, data: bytes) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def publish(self, staged_path: str, final_path: str, *, overwrite: bool = False) -> None:
        target = Path(final_path).absolute()
        if any(path.is_symlink() for path in (target, *target.parents)):
            raise ValueError(f"QC publication target must not use symlinks: {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        if not overwrite and self.exists(str(target)):
            raise FileExistsError(f"QC publication target already exists: {target}")
        os.replace(staged_path, target)


class SystemClock:
    def now_utc(self) -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _child_directories(root: Path) -> tuple[Path, ...]:
    try:
        return tuple(path for path in root.iterdir() if not path.is_symlink() and path.is_dir())
    except OSError:
        return ()


class LocalHistoryScanner:
    def __init__(
        self, artifacts: LocalQualityArtifactStore | None = None, *, history_root: str | Path | None = None,
    ) -> None:
        self.artifacts = artifacts if artifacts is not None else LocalQualityArtifactStore()
        self.history_root = Path(history_root) if history_root is not None else None

    def scan(self, asset_id: str, output_root: str, current_workspace: str) -> tuple[HistorySnapshot, ...]:
        current = Path(current_workspace).resolve()
        if self.history_root is not None:
            roots = [(self.history_root.resolve(), 2)]
        else:
            root = Path(output_root).resolve()
            roots = [(root, 1)]
            if root.parent.name == "output":
                roots.append((root.parent, 2))

        seen = {current}
        snapshots = []
        for root, depth in roots:
            children = _child_directories(root)
            candidates = children
            if depth == 2:
                candidates += tuple(path for child in children for path in _child_directories(child))
            for path in candidates:
                if path in seen:
                    continue
                seen.add(path)
                label = path.relative_to(root).as_posix()
                snapshot = self._read_report(path, asset_id, label)
                if snapshot is None:
                    legacy = compute_history_snapshot_from_workspace(path, asset_id, self.artifacts)
                    if legacy is not None:
                        snapshot = replace(legacy, run_label=label)
                if snapshot is not None:
                    snapshots.append(snapshot)
        return tuple(sorted(snapshots, key=lambda row: (row.completed_at or "", row.run_label, row.workspace_path)))

    def _read_report(self, workspace: Path, asset_id: str, label: str) -> HistorySnapshot | None:
        path = workspace / QC_REPORT_JSON
        try:
            if path.is_symlink() or path.parent.is_symlink() or not self.artifacts.exists(str(path)):
                return None
            report = self.artifacts.read_json(str(path))
        except (ValueError, OSError):
            return None
        if report.get("schema_version") not in {"quality_inspection.report.v1", "quality_inspection.report.v2"} or report.get("asset_id") != asset_id:
            return None
        completed_at = report.get("completed_at")
        fingerprint = report.get("config_fingerprint", {})
        kpis = report.get("kpis", {})
        distributions = report.get("distributions", {})
        if (completed_at is not None and not isinstance(completed_at, str)
                or not all(isinstance(field, dict) for field in (fingerprint, kpis, distributions))):
            return None
        return HistorySnapshot(label, str(workspace), completed_at, fingerprint, kpis, distributions)
