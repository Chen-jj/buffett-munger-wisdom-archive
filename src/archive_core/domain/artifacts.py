"""Artifact naming contracts shared by pipeline modules."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .identifiers import AssetId, SessionId


class ArtifactType(str, Enum):
    TRANSCRIPT = "transcript"
    CHAPTERS = "chapters"
    SOURCE_META = "source_meta"
    SOURCE_VIDEO = "source_video"
    SOURCE_AUDIO = "source_audio"
    VAD = "vad"
    RAW_ASR = "raw_asr"
    ALIGNED_ASR = "aligned_asr"
    TRANSCRIPT_FUSION = "transcript_fusion"
    SOURCE_ALIGNMENT = "source_alignment"
    SPEAKER_DIARIZATION = "speaker_diarization"
    TRANSCRIPTION_LOG = "transcription_log"
    TRANSCRIPTION_REPORT = "transcription_report"
    TRANSCRIPTION_MANIFEST = "transcription_manifest"
    TRANSLATION_RESULT = "translation_result"
    TRANSLATION_MANIFEST = "translation_manifest"
    DOWNLOAD_MANIFEST = "download_manifest"
    MEDIA_DERIVATION_MANIFEST = "media_derivation_manifest"
    SOURCE_CHUNKS = "source_chunks"
    SOURCE_CHUNKING_REPORT = "source_chunking_report"
    SOURCE_CHUNKING_MANIFEST = "source_chunking_manifest"
    FINAL_BILINGUAL_DRAFT = "final_bilingual_draft"
    BILINGUAL_POSTPROCESSING_REPORT = "bilingual_postprocessing_report"
    BILINGUAL_POSTPROCESSING_MANIFEST = "bilingual_postprocessing_manifest"
    MEDIA_BOUNDARY = "media_boundary"
    ACQUISITION_RECEIPT = "acquisition_receipt"
    ENGLISH_SRT = "english_srt"
    CHINESE_SRT = "chinese_srt"
    SUBTITLE_PLAN = "subtitle_plan"
    BILINGUAL_SRT = "bilingual_srt"
    SRT_PROCESSING_REPORT = "srt_processing_report"
    SRT_PROCESSING_MANIFEST = "srt_processing_manifest"
    SUBTITLE_RENDER_PLAN = "subtitle_render_plan"
    BILINGUAL_ASS = "bilingual_ass"
    SUBTITLE_RENDER_REPORT = "subtitle_render_report"
    SUBTITLE_RENDER_MANIFEST = "subtitle_render_manifest"
    RENDERED_VIDEO = "rendered_video"
    REVIEW_DECISIONS = "review_decisions"
    FUSION_REVIEW_PACKET = "fusion_review_packet"
    FUSION_REVIEW_DECISIONS = "fusion_review_decisions"
    REVIEWED_BILINGUAL_DRAFT = "reviewed_bilingual_draft"
    REVIEW_OVERLAY_MANIFEST = "review_overlay_manifest"
    MANIFEST = "manifest"
    PROVENANCE = "provenance"


CANONICAL_FILENAMES: dict[ArtifactType, str] = {
    ArtifactType.TRANSCRIPT: "transcript.txt",
    ArtifactType.CHAPTERS: "chapters.json",
    ArtifactType.SOURCE_META: "meta.json",
    ArtifactType.SOURCE_VIDEO: "video.mp4",
    ArtifactType.SOURCE_AUDIO: "audio.wav",
    ArtifactType.VAD: "vad.json",
    ArtifactType.RAW_ASR: "raw_asr.json",
    ArtifactType.ALIGNED_ASR: "aligned_asr.json",
    ArtifactType.TRANSCRIPT_FUSION: "transcript_fusion.json",
    ArtifactType.SOURCE_ALIGNMENT: "source_alignment.json",
    ArtifactType.SPEAKER_DIARIZATION: "speaker_diarization.json",
    ArtifactType.TRANSCRIPTION_LOG: "transcription.log",
    ArtifactType.TRANSCRIPTION_REPORT: "transcription_report.json",
    ArtifactType.TRANSCRIPTION_MANIFEST: "transcription_manifest.json",
    ArtifactType.TRANSLATION_RESULT: "translation_result.json",
    ArtifactType.TRANSLATION_MANIFEST: "translation_manifest.json",
    ArtifactType.DOWNLOAD_MANIFEST: "download_manifest.json",
    ArtifactType.MEDIA_DERIVATION_MANIFEST: "media_derivation_manifest.json",
    ArtifactType.SOURCE_CHUNKS: "source_chunks.json",
    ArtifactType.SOURCE_CHUNKING_REPORT: "source_chunking_report.json",
    ArtifactType.SOURCE_CHUNKING_MANIFEST: "source_chunking_manifest.json",
    ArtifactType.FINAL_BILINGUAL_DRAFT: "final_bilingual_draft.json",
    ArtifactType.BILINGUAL_POSTPROCESSING_REPORT: "bilingual_postprocessing_report.json",
    ArtifactType.BILINGUAL_POSTPROCESSING_MANIFEST: "bilingual_postprocessing_manifest.json",
    ArtifactType.MEDIA_BOUNDARY: "media_boundary.json",
    ArtifactType.ACQUISITION_RECEIPT: "acquisition_receipt.json",
    ArtifactType.ENGLISH_SRT: "english.srt",
    ArtifactType.CHINESE_SRT: "chinese.srt",
    ArtifactType.SUBTITLE_PLAN: "subtitle_plan.json",
    ArtifactType.BILINGUAL_SRT: "bilingual.srt",
    ArtifactType.SRT_PROCESSING_REPORT: "srt_processing_report.json",
    ArtifactType.SRT_PROCESSING_MANIFEST: "srt_processing_manifest.json",
    ArtifactType.SUBTITLE_RENDER_PLAN: "subtitle_rendering_plan.json",
    ArtifactType.BILINGUAL_ASS: "bilingual.ass",
    ArtifactType.SUBTITLE_RENDER_REPORT: "subtitle_rendering_report.json",
    ArtifactType.SUBTITLE_RENDER_MANIFEST: "subtitle_rendering_manifest.json",
    ArtifactType.RENDERED_VIDEO: "video_中文字幕.mp4",
    ArtifactType.REVIEW_DECISIONS: "review_decisions.json",
    ArtifactType.FUSION_REVIEW_PACKET: "fusion_review_packet.json",
    ArtifactType.FUSION_REVIEW_DECISIONS: "fusion_review_decisions.json",
    ArtifactType.REVIEWED_BILINGUAL_DRAFT: "reviewed_bilingual_draft.json",
    ArtifactType.REVIEW_OVERLAY_MANIFEST: "review_overlay_manifest.json",
    ArtifactType.MANIFEST: "manifest.json",
    ArtifactType.PROVENANCE: "provenance.json",
}


def canonical_filename(artifact_type: ArtifactType) -> str:
    return CANONICAL_FILENAMES[artifact_type]


def canonical_artifact_path(
    asset_or_session_id: AssetId | SessionId, artifact_type: ArtifactType
) -> str:
    if isinstance(asset_or_session_id, SessionId):
        workspace_path = asset_or_session_id.workspace_path
    else:
        parts = [
            asset_or_session_id.source,
            asset_or_session_id.group,
            asset_or_session_id.item,
        ]
        workspace_path = "_".join(part for part in parts if part)
    return f"{workspace_path}/{canonical_filename(artifact_type)}"


@dataclass(frozen=True)
class ArtifactRef:
    """Reference to one artifact path under a session workspace."""

    asset_id: AssetId
    artifact_type: ArtifactType
    relative_path: str

    def __post_init__(self) -> None:
        if self.relative_path.startswith("/") or ".." in self.relative_path.split("/"):
            raise ValueError("relative_path must stay within the archive workspace")

    @classmethod
    def canonical(
        cls, asset_id: AssetId, artifact_type: ArtifactType
    ) -> "ArtifactRef":
        return cls(
            asset_id=asset_id,
            artifact_type=artifact_type,
            relative_path=canonical_artifact_path(asset_id, artifact_type),
        )


@dataclass(frozen=True)
class TimeRange:
    start_seconds: float
    end_seconds: float

    def __post_init__(self) -> None:
        if self.start_seconds < 0:
            raise ValueError("start_seconds must be non-negative")
        if self.end_seconds < self.start_seconds:
            raise ValueError("end_seconds must be greater than or equal to start_seconds")
