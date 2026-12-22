"""Local filesystem store for WebUI reading qc_report.json and writing review_decisions.json."""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

from archive_core.domain import ArtifactType, canonical_filename


class SystemClock:
    def now_utc(self) -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class LocalReviewWorkspaceStore:
    """Read `qc/qc_report.json` and atomically persist `review_decisions.json` inside workspace."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        media_fallback_workspace: str | Path | None = None,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.media_fallback_workspace = (
            Path(media_fallback_workspace).resolve() if media_fallback_workspace is not None else None
        )

    @property
    def qc_report_path(self) -> Path:
        return self.workspace / "qc" / "qc_report.json"

    @property
    def review_decisions_path(self) -> Path:
        return self.workspace / canonical_filename(ArtifactType.REVIEW_DECISIONS)

    @property
    def fusion_review_packet_path(self) -> Path:
        return self.workspace / canonical_filename(ArtifactType.FUSION_REVIEW_PACKET)

    @property
    def fusion_review_decisions_path(self) -> Path:
        return self.workspace / canonical_filename(ArtifactType.FUSION_REVIEW_DECISIONS)

    @property
    def final_draft_path(self) -> Path:
        return self.workspace / canonical_filename(ArtifactType.FINAL_BILINGUAL_DRAFT)

    def has_qc_report(self) -> bool:
        return self.qc_report_path.is_file()

    def load_qc_report(self) -> tuple[dict[str, Any], str]:
        if not self.qc_report_path.is_file():
            raise FileNotFoundError(f"QC report not found: {self.qc_report_path}")
        raw = self.qc_report_path.read_bytes()
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("qc_report.json must be a JSON object")
        return data, sha256(raw).hexdigest()

    def final_bilingual_draft_sha256(self) -> str:
        if self.final_draft_path.is_file():
            return sha256(self.final_draft_path.read_bytes()).hexdigest()
        # Fallback: read from quality_inspection_manifest.json if final draft lives in a read-only source workspace.
        manifest_path = self.workspace / "quality_inspection_manifest.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_bytes())
            digest = (manifest.get("inputs") or {}).get("final_bilingual_draft", {}).get("sha256")
            if isinstance(digest, str) and len(digest) == 64:
                return digest
        if self.media_fallback_workspace is not None:
            fallback_draft = self.media_fallback_workspace / canonical_filename(ArtifactType.FINAL_BILINGUAL_DRAFT)
            if fallback_draft.is_file():
                return sha256(fallback_draft.read_bytes()).hexdigest()
        raise FileNotFoundError(f"final_bilingual_draft.json not found in {self.workspace}")

    def load_review_decisions_json(self) -> dict[str, Any] | None:
        if not self.review_decisions_path.is_file():
            return None
        try:
            data = json.loads(self.review_decisions_path.read_bytes())
            return data if isinstance(data, dict) else None
        except (ValueError, OSError):
            return None

    def save_review_decisions_json(self, payload: dict[str, Any]) -> str:
        target = self.review_decisions_path
        target.parent.mkdir(parents=True, exist_ok=True)
        encoded = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
        tmp = target.parent / f".review-decisions-{uuid4().hex}.tmp"
        tmp.write_bytes(encoded)
        os.replace(tmp, target)
        return str(target)

    def load_fusion_review_packet(self) -> tuple[dict[str, Any], str]:
        if not self.fusion_review_packet_path.is_file():
            raise FileNotFoundError(f"Fusion review packet not found: {self.fusion_review_packet_path}")
        raw = self.fusion_review_packet_path.read_bytes()
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("fusion_review_packet.json must be a JSON object")
        return data, sha256(raw).hexdigest()

    def load_fusion_review_decisions_json(self) -> dict[str, Any] | None:
        if not self.fusion_review_decisions_path.is_file():
            return None
        try:
            data = json.loads(self.fusion_review_decisions_path.read_bytes())
            return data if isinstance(data, dict) else None
        except (ValueError, OSError):
            return None

    def save_fusion_review_decisions_json(self, payload: dict[str, Any]) -> str:
        target = self.fusion_review_decisions_path
        target.parent.mkdir(parents=True, exist_ok=True)
        encoded = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
        tmp = target.parent / f".fusion-review-decisions-{uuid4().hex}.tmp"
        tmp.write_bytes(encoded)
        os.replace(tmp, target)
        return str(target)

    def _find_media(self, filename: str) -> Path | None:
        for base in (self.workspace, self.media_fallback_workspace):
            if base is None:
                continue
            candidate = base / filename
            if candidate.is_file():
                return candidate
        # Also inspect quality_inspection_manifest.json input video path (read-only).
        manifest_path = self.workspace / "quality_inspection_manifest.json"
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_bytes())
                video_path = (manifest.get("inputs") or {}).get("video", {}).get("path")
                if isinstance(video_path, str):
                    source_dir = Path(video_path).parent
                    candidate = source_dir / filename
                    if candidate.is_file():
                        return candidate
            except (ValueError, OSError):
                pass
        return None

    def media_info(self) -> dict[str, Any]:
        rendered = self._find_media(canonical_filename(ArtifactType.RENDERED_VIDEO))
        source_video = self._find_media(canonical_filename(ArtifactType.SOURCE_VIDEO))
        audio = self._find_media(canonical_filename(ArtifactType.SOURCE_AUDIO))
        primary_kind = "rendered_video" if rendered else ("source_video" if source_video else ("audio" if audio else None))
        return {
            "primary_kind": primary_kind,
            "primary_url": f"/api/media/{primary_kind}" if primary_kind else None,
            "has_rendered_video": rendered is not None,
            "has_source_video": source_video is not None,
            "has_audio": audio is not None,
            "rendered_video_url": "/api/media/rendered_video" if rendered else None,
            "source_video_url": "/api/media/source_video" if source_video else None,
            "audio_url": "/api/media/audio" if audio else None,
        }

    def resolve_media_path(self, kind: str, name: str | None = None) -> str | None:
        if kind == "rendered_video":
            found = self._find_media(canonical_filename(ArtifactType.RENDERED_VIDEO))
            return str(found) if found else None
        if kind == "source_video":
            found = self._find_media(canonical_filename(ArtifactType.SOURCE_VIDEO))
            return str(found) if found else None
        if kind == "audio":
            found = self._find_media(canonical_filename(ArtifactType.SOURCE_AUDIO))
            return str(found) if found else None
        if kind == "clip" and name:
            safe_name = Path(name).name
            if safe_name != name or ".." in name:
                return None
            for base in (self.workspace, self.media_fallback_workspace):
                if base is None:
                    continue
                candidate = (base / "qc" / "clips" / safe_name).resolve()
                if candidate.parent == (base / "qc" / "clips").resolve() and candidate.is_file():
                    return str(candidate)
        return None
