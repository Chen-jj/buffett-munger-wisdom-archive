"""Read-only canonical transcription evidence verification for pipeline planning."""

from pathlib import Path
from typing import Mapping

from archive_core.application import build_asset_workspace
from archive_core.domain import ArtifactType, canonical_filename
from archive_core.interfaces import (
    FusionReviewDecisionsDTO,
    FusionReviewPacketDTO,
    SourceAlignmentDTO,
)
from infrastructure.infrastructure.artifacts import evidence, read_json, verify_evidence
from archive_core.interfaces.bilingual import ArtifactEvidenceDTO


_ALLOWED_MANIFEST_RECORD_NAMES = {
    "audio": ArtifactType.SOURCE_AUDIO,
    "vad": ArtifactType.VAD,
    "raw_asr": ArtifactType.RAW_ASR,
    "aligned_asr": ArtifactType.ALIGNED_ASR,
    "transcript_fusion": ArtifactType.TRANSCRIPT_FUSION,
    "fusion_review_packet": ArtifactType.FUSION_REVIEW_PACKET,
    "fusion_review_decisions": ArtifactType.FUSION_REVIEW_DECISIONS,
    "source_alignment": ArtifactType.SOURCE_ALIGNMENT,
    "transcription_log": ArtifactType.TRANSCRIPTION_LOG,
    "transcription_report": ArtifactType.TRANSCRIPTION_REPORT,
    "speaker_diarization": ArtifactType.SPEAKER_DIARIZATION,
}


def verify_transcription_fusion(command, *, output_root="output", runtime=None):
    """Read-only verification for the explicit transcription_fusion stage & pre-chunking gate (ADR-0044)."""
    from transcription.application.audio_asr import AudioVadAsrCacheManifest

    workspace = build_asset_workspace(command.asset_id, Path(output_root).resolve())
    manifest_path = workspace / "transcription_manifest.json"
    manifest = AudioVadAsrCacheManifest.from_dict(read_json(manifest_path))
    if manifest.asset_id != command.asset_id:
        raise ValueError("transcription manifest asset identity mismatch")
    required = {"audio", "vad", "raw_asr", "aligned_asr"}
    if command.chapters_sha256 is not None:
        required.add("transcript_fusion")
    if not required <= set(manifest.records):
        raise ValueError("transcription_fusion cache records incomplete")
    fusion_records = {
        k: v for k, v in manifest.records.items()
        if k in {"audio", "vad", "raw_asr", "aligned_asr", "transcript_fusion", "fusion_review_packet", "fusion_review_decisions"}
    }
    bindings = {str(manifest_path): evidence(manifest_path).sha256}
    for name, record in fusion_records.items():
        if name not in _ALLOWED_MANIFEST_RECORD_NAMES or record.status != "succeeded":
            raise ValueError("unknown or unsuccessful transcription_fusion record")
        verify_evidence(
            ArtifactEvidenceDTO(record.path, record.size_bytes, record.sha256),
            workspace / canonical_filename(_ALLOWED_MANIFEST_RECORD_NAMES[name]),
        )
        bindings[record.path] = record.sha256
        if name == "transcript_fusion" and runtime is not None:
            _verify_fusion_window(read_json(record.path), record.provenance, runtime)

    video = evidence(workspace / "video.mp4")
    download = read_json(command.download_manifest_path)
    if download["artifact"]["checksum"]["value"] != video.sha256 or download["artifact"]["size_bytes"] != video.size_bytes:
        raise ValueError("transcription source video changed")
    if manifest.records["audio"].provenance.get("video_sha256") != video.sha256:
        raise ValueError("transcription audio source chain changed")
    if command.chapters_sha256 is not None and evidence(workspace / "chapters.json").sha256 != command.chapters_sha256:
        raise ValueError("transcription chapter evidence changed")

    # Evaluate pre-chunking listening gate
    review_gate_mode = getattr(command, "review_gate_mode", "pause")
    packet_path = workspace / canonical_filename(ArtifactType.FUSION_REVIEW_PACKET)
    decisions_path = workspace / canonical_filename(ArtifactType.FUSION_REVIEW_DECISIONS)
    gate_passed = True
    gate_reason = ""
    pending_count = 0
    if review_gate_mode not in {"auto", "auto_apply_arbiter"} and packet_path.is_file():
        packet = FusionReviewPacketDTO.from_dict(read_json(packet_path))
        required_ids = {item.item_id for item in packet.items if item.actual_listening_required}
        if required_ids:
            packet_sha = evidence(packet_path).sha256
            decided_ids: set[str] = set()
            approved = False
            if decisions_path.is_file():
                try:
                    decisions = FusionReviewDecisionsDTO.from_dict(read_json(decisions_path))
                    if decisions.asset_id == command.asset_id.value and decisions.packet_sha256 == packet_sha:
                        decided_ids = {d.item_id for d in decisions.decisions}
                        approved = decisions.signoff is not None and decisions.signoff.decision == "approved"
                        bindings[str(decisions_path)] = evidence(decisions_path).sha256
                except Exception:
                    decided_ids = set()
            remaining = len(required_ids - decided_ids)
            if remaining > 0 and not approved:
                gate_passed = False
                pending_count = remaining
                gate_reason = (
                    f"transcription_fusion has {remaining} pending pre-chunking listening items; "
                    f"run review --mode pre_chunking"
                )
    return {
        "bindings": bindings,
        "gate_passed": gate_passed,
        "gate_reason": gate_reason,
        "pending_review_count": pending_count,
        "packet_path": str(packet_path) if packet_path.is_file() else None,
    }


def verify_transcription(command, *, output_root="output", runtime=None):
    from transcription.application.audio_asr import AudioVadAsrCacheManifest
    from transcription.application.observability import TranscriptionReport

    workspace = build_asset_workspace(command.asset_id, Path(output_root).resolve())
    manifest_path = workspace / "transcription_manifest.json"
    manifest = AudioVadAsrCacheManifest.from_dict(read_json(manifest_path))
    if manifest.asset_id != command.asset_id or manifest.workflow is None or manifest.workflow.get("status") != "succeeded":
        raise ValueError("transcription is not a completed matching workflow")
    required = {"audio", "vad", "raw_asr", "aligned_asr", "source_alignment", "transcription_log", "transcription_report"}
    if command.chapters_sha256 is not None:
        required.add("transcript_fusion")
    if not required <= set(manifest.records):
        raise ValueError("transcription cache records incomplete")
    names = _ALLOWED_MANIFEST_RECORD_NAMES
    for name, record in manifest.records.items():
        if name not in names or record.status != "succeeded":
            raise ValueError("unknown or unsuccessful transcription record")
        verify_evidence(ArtifactEvidenceDTO(record.path, record.size_bytes, record.sha256), workspace / canonical_filename(names[name]))
        if name not in {"audio", "transcription_log", "speaker_diarization", "fusion_review_packet", "fusion_review_decisions"}:
            artifact = read_json(record.path)
            if name == "transcript_fusion" and runtime is not None:
                _verify_fusion_window(artifact, record.provenance, runtime)
    report = TranscriptionReport.from_dict(read_json(workspace / "transcription_report.json"))
    if report.asset_id != command.asset_id.value or report.status.value != "succeeded" or dict(report.counts) != manifest.workflow.get("summary"):
        raise ValueError("transcription report does not match successful workflow")
    if manifest.workflow.get("inputs") != {"download_manifest_path": command.download_manifest_path, "chapters_sha256": command.chapters_sha256}:
        raise ValueError("transcription request evidence changed")
    alignment = SourceAlignmentDTO.from_dict(read_json(workspace / "source_alignment.json"))
    _verify_speaker_evidence(manifest, alignment, runtime)
    video = evidence(workspace / "video.mp4")
    download = read_json(command.download_manifest_path)
    if download["artifact"]["checksum"]["value"] != video.sha256 or download["artifact"]["size_bytes"] != video.size_bytes:
        raise ValueError("transcription source video changed")
    provenance = manifest.records["audio"].provenance
    if provenance.get("video_sha256") != video.sha256:
        raise ValueError("transcription audio source chain changed")
    if command.chapters_sha256 is not None and evidence(workspace / "chapters.json").sha256 != command.chapters_sha256:
        raise ValueError("transcription chapter evidence changed")
    return alignment


def _verify_fusion_window(artifact, provenance, runtime) -> None:
    if "matching" not in artifact and "matching" not in provenance:
        return
    from transcription.infrastructure.composition import matching_policy_for_runtime

    expected = matching_policy_for_runtime(runtime).max_local_window_words
    for source in (artifact, provenance):
        if "matching" in source:
            matching = source["matching"]
            if not isinstance(matching, Mapping) or matching.get("max_local_window_words") != expected:
                raise ValueError("transcript fusion window does not match runtime")


def _verify_speaker_evidence(manifest, alignment, runtime) -> None:
    from transcription.application.speakers import parse_speaker_evidence
    from transcription.domain.speakers import SPEAKER_PROJECTION_VERSION

    record = manifest.records.get("speaker_diarization")
    if runtime is not None:
        expected = runtime.get("speaker_diarization")
        if "speaker_diarization" in runtime and not isinstance(expected, Mapping):
            raise ValueError("speaker_diarization runtime must be an object")
        if (expected is None) != (record is None):
            raise ValueError("speaker diarization runtime and artifact presence differ")
        if expected is not None:
            from transcription.infrastructure.speakers import SherpaSpeakerDiarizer

            if record.provenance.get("provider") != SherpaSpeakerDiarizer(expected).identity:
                raise ValueError("speaker diarization model or runtime identity changed")
    binding = manifest.records["source_alignment"].provenance.get("speaker_diarization")
    published = {sentence.speaker_group for sentence in alignment.sentences if sentence.speaker_group}
    if record is None:
        if binding is not None or published:
            raise ValueError("source alignment lacks speaker diarization evidence")
        return
    segments = parse_speaker_evidence(
        read_json(record.path), record, manifest.records["audio"].sha256, alignment.audio_duration_ms,
    )
    if (binding != {"sha256": record.sha256, "projection": SPEAKER_PROJECTION_VERSION}
            or not published <= {segment.group for segment in segments}):
        raise ValueError("source alignment does not bind its published speaker groups to audio evidence")
