"""Assembly and manifest lifecycle for the complete transcription stage."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
import json
from pathlib import Path
from typing import Any, Mapping

from archive_core.application import build_asset_workspace
from archive_core.domain import AssetId, ArtifactType, canonical_filename
from archive_core.interfaces import (
    FusionReviewDecisionsDTO,
    FusionReviewPacketDTO,
    StructuredTranscriptDTO,
)
from transcription.domain import (
    AlignedAsrArtifact,
    AlignmentTimingSource,
    AsrConfig,
    ForcedAlignmentConfig,
    MatchingPolicy,
    NormalizationPolicy,
    OfficialAlignmentConfig,
    SentenceBoundaryPolicy,
    TranscriptFusionArtifact,
    TranscriptionQaPolicy,
    VadConfig,
)
from transcription.domain.arbiter import FusionArbiterConfig

from .alignment import ForcedAlignmentPolicy, ForcedAlignmentResult, ForcedAlignmentService
from .audio_asr import (
    AudioVadAsrCacheManifest,
    AudioVadAsrPolicy,
    AudioVadAsrResult,
    AudioVadAsrService,
    CacheRecord,
    SourceVideoInput,
    _cache_key,
)
from .fusion import (
    OfficialTranscriptInput,
    TranscriptFusionPolicy,
    TranscriptFusionResult,
    TranscriptFusionService,
    identity_fusion_words,
)
from .fusion_review import apply_fusion_review_decisions
from .observability import (
    EventCode,
    EventSeverity,
    QaResult,
    TranscriptionEvent,
    TranscriptionReport,
    TranscriptionReportAggregator,
)
from .ports import ChecksumService, TranscriptionArtifactStore
from .sentences import (
    SentenceBoundaryPublicationPolicy,
    SentenceBoundaryResult,
    SentenceBoundaryService,
)


WORKFLOW_STAGE_NAME = "transcription_workflow"
DOWNLOAD_MANIFEST_SCHEMA = "media-download.manifest.1"


class WorkflowStatus(str, Enum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"


WORKFLOW_STAGE_ORDER = (
    "audio_vad_asr",
    "forced_alignment",
    "official_transcript_fusion",
    "sentence_boundaries",
)


@dataclass(frozen=True)
class TranscriptionWorkflowConfig:
    vad: VadConfig
    asr: AsrConfig
    alignment: ForcedAlignmentConfig
    normalization: NormalizationPolicy = field(default_factory=NormalizationPolicy)
    matching: MatchingPolicy = field(default_factory=MatchingPolicy)
    official_alignment: OfficialAlignmentConfig | None = None
    sentence_boundary: SentenceBoundaryPolicy = field(
        default_factory=SentenceBoundaryPolicy
    )
    qa: TranscriptionQaPolicy = field(default_factory=TranscriptionQaPolicy)

    def __post_init__(self) -> None:
        expected = (
            (self.vad, VadConfig, "vad"),
            (self.asr, AsrConfig, "asr"),
            (self.alignment, ForcedAlignmentConfig, "alignment"),
            (self.normalization, NormalizationPolicy, "normalization"),
            (self.matching, MatchingPolicy, "matching"),
            (self.sentence_boundary, SentenceBoundaryPolicy, "sentence_boundary"),
            (self.qa, TranscriptionQaPolicy, "qa"),
        )
        for value, value_type, name in expected:
            if not isinstance(value, value_type):
                raise ValueError(f"{name} must be a {value_type.__name__}")
        if self.official_alignment is not None and not isinstance(
            self.official_alignment, OfficialAlignmentConfig
        ):
            raise ValueError(
                "official_alignment must be an OfficialAlignmentConfig or null"
            )


@dataclass(frozen=True)
class TranscriptionWorkflowInput:
    asset_id: AssetId
    download_manifest_path: str
    chapters_sha256: str | None = None
    overwrite: bool = False
    review_gate_mode: str = "pause"

    def __post_init__(self) -> None:
        if not isinstance(self.asset_id, AssetId):
            raise ValueError("asset_id must be an AssetId")
        if not isinstance(self.download_manifest_path, str) or not self.download_manifest_path.strip():
            raise ValueError("download_manifest_path must be a non-empty string")
        if self.chapters_sha256 is not None and (
            not isinstance(self.chapters_sha256, str)
            or not self.chapters_sha256.strip()
        ):
            raise ValueError("chapters_sha256 must be a non-empty string or null")
        if not isinstance(self.overwrite, bool):
            raise ValueError("overwrite must be a bool")
        if self.review_gate_mode not in {"pause", "auto", "auto_apply_arbiter"}:
            raise ValueError("review_gate_mode must be pause, auto, or auto_apply_arbiter")


@dataclass(frozen=True)
class TranscriptionFusionStageOutcome:
    status: WorkflowStatus
    manifest_path: str
    fusion_path: str | None
    review_packet_path: str | None
    gate_passed: bool
    gate_reason: str
    pending_review_count: int
    cache_hits: tuple[str, ...]
    report: TranscriptionReport


@dataclass(frozen=True)
class TranscriptionWorkflowOutcome:
    status: WorkflowStatus
    source_alignment_path: str
    manifest_path: str
    log_path: str
    report_path: str
    report: TranscriptionReport
    cache_hits: tuple[str, ...]


class TranscriptionWorkflowInputError(RuntimeError):
    pass


class TranscriptionWorkflowQaError(RuntimeError):
    pass


class TranscriptionWorkflowEventRecorder:
    """Record the full event stream while aggregating only actionable findings."""

    def __init__(self, asset_id: str) -> None:
        self._report = TranscriptionReportAggregator(asset_id)
        self._events: list[TranscriptionEvent] = []

    @property
    def events(self) -> tuple[TranscriptionEvent, ...]:
        return tuple(self._events)

    def emit(self, event: TranscriptionEvent) -> None:
        self._report.emit(event)
        self._events.append(event)

    def flush(self) -> None:
        self._report.flush()

    def record_qa(self, result: QaResult) -> None:
        self._report.record_qa(result)

    def finalize_success(self) -> TranscriptionReport:
        self._report.mark_succeeded()
        return self._report.snapshot()

    def finalize_failure(self, error: Exception) -> TranscriptionReport:
        reason = str(error).strip() or error.__class__.__name__
        self.emit(
            TranscriptionEvent(
                asset_id=self._report.snapshot().asset_id,
                stage=WORKFLOW_STAGE_NAME,
                code=EventCode.STAGE_FAILED,
                severity=EventSeverity.ERROR,
                action="abort_workflow",
                reason=reason,
                details={"error_type": error.__class__.__name__},
            )
        )
        self._report.mark_failed(reason)
        return self._report.snapshot()

    def reset(self) -> None:
        self._report = TranscriptionReportAggregator(self._report.snapshot().asset_id)
        self._events.clear()


class TranscriptionWorkflow:
    """Run the fixed Phase 1 stage order and own final manifest state."""

    def __init__(
        self,
        *,
        audio_vad_asr: AudioVadAsrService,
        forced_alignment: ForcedAlignmentService,
        transcript_fusion: TranscriptFusionService,
        sentence_boundaries: SentenceBoundaryService,
        checksum: ChecksumService,
        artifacts: TranscriptionArtifactStore,
        events: TranscriptionWorkflowEventRecorder,
        config: TranscriptionWorkflowConfig,
        output_root: str = "output",
    ) -> None:
        self.audio_vad_asr = audio_vad_asr
        self.forced_alignment = forced_alignment
        self.transcript_fusion = transcript_fusion
        self.sentence_boundaries = sentence_boundaries
        self.checksum = checksum
        self.artifacts = artifacts
        self.events = events
        self.config = config
        self.output_root = output_root

    def execute_fusion(
        self, request: TranscriptionWorkflowInput
    ) -> TranscriptionFusionStageOutcome:
        """Execute explicit stage 1: audio_vad_asr -> forced_alignment -> official_transcript_fusion + review packet."""
        self.events.reset()
        paths = self._paths(request.asset_id)
        completed: list[str] = []
        cache_hits: list[str] = []
        self.events.emit(
            TranscriptionEvent(
                asset_id=request.asset_id.value,
                stage=WORKFLOW_STAGE_NAME,
                code=EventCode.STAGE_STARTED,
                severity=EventSeverity.INFO,
                action="run_transcription_fusion",
                reason="transcription_fusion stage requested",
                details={"review_gate_mode": request.review_gate_mode},
            )
        )
        try:
            source = self._load_download_input(request)
            official = self._load_official_input(request, paths["chapters"])

            audio = self.audio_vad_asr.execute(
                source,
                vad_config=self.config.vad,
                asr_config=self.config.asr,
                policy=AudioVadAsrPolicy(overwrite=request.overwrite),
            )
            completed.append(WORKFLOW_STAGE_ORDER[0])
            cache_hits.extend(audio.cache_hits)

            aligned = self.forced_alignment.execute(
                audio,
                config=self.config.alignment,
                policy=ForcedAlignmentPolicy(overwrite=request.overwrite),
            )
            completed.append(WORKFLOW_STAGE_ORDER[1])
            if aligned.cache_hit:
                cache_hits.append("aligned_asr")
            self._evaluate_alignment_qa(aligned)

            fusion = self.transcript_fusion.execute(
                aligned,
                official=official,
                normalization=self.config.normalization,
                matching=self.config.matching,
                official_alignment_config=(
                    self.config.official_alignment if official is not None else None
                ),
                policy=TranscriptFusionPolicy(overwrite=request.overwrite),
            )
            completed.append(WORKFLOW_STAGE_ORDER[2])
            if fusion.cache_hit:
                cache_hits.append("transcript_fusion")

            gate_passed, gate_reason, pending_count = self._evaluate_fusion_gate(
                request, paths, fusion
            )
            report = self.events.finalize_success()
            manifest = self._load_transcription_manifest(paths["manifest"], request.asset_id)
            workflow_state = dict(manifest.workflow or {})
            workflow_state["fusion_stage"] = {
                "status": WorkflowStatus.SUCCEEDED.value,
                "completed_stages": list(completed),
                "cache_hits": list(cache_hits),
                "inputs": {
                    "download_manifest_path": request.download_manifest_path,
                    "chapters_sha256": request.chapters_sha256,
                },
                "review_gate_mode": request.review_gate_mode,
                "gate_passed": gate_passed,
                "gate_reason": gate_reason,
                "pending_review_count": pending_count,
            }
            manifest.workflow = workflow_state
            self.artifacts.write_json(paths["manifest"], manifest.to_dict(), overwrite=True)
            return TranscriptionFusionStageOutcome(
                status=WorkflowStatus.SUCCEEDED,
                manifest_path=paths["manifest"],
                fusion_path=fusion.path,
                review_packet_path=fusion.review_packet_path,
                gate_passed=gate_passed,
                gate_reason=gate_reason,
                pending_review_count=pending_count,
                cache_hits=tuple(cache_hits),
                report=report,
            )
        except Exception as error:
            report = self.events.finalize_failure(error)
            self._persist_failure(paths, request, completed, cache_hits, report)
            raise

    def execute_source_alignment(
        self, request: TranscriptionWorkflowInput
    ) -> TranscriptionWorkflowOutcome:
        """Execute explicit stage 2: apply human pre-chunking decisions (if any) + editorial + sentence boundaries."""
        return self.execute(request)

    def _evaluate_fusion_gate(
        self,
        request: TranscriptionWorkflowInput,
        paths: Mapping[str, str],
        fusion: TranscriptFusionResult,
    ) -> tuple[bool, str, int]:
        if request.review_gate_mode in {"auto", "auto_apply_arbiter"}:
            return True, "", 0
        packet = fusion.review_packet
        if packet is None or not packet.items:
            return True, "", 0
        decisions_path = paths["fusion_review_decisions"]
        packet_path = fusion.review_packet_path
        if packet_path and self.artifacts.exists(decisions_path):
            try:
                packet_sha = self.checksum.sha256(packet_path)
                decisions = FusionReviewDecisionsDTO.from_dict(self.artifacts.read_json(decisions_path))
                if (
                    decisions.asset_id == request.asset_id.value
                    and decisions.packet_sha256 == packet_sha
                ):
                    decided_ids = {d.item_id for d in decisions.decisions}
                    required_ids = {
                        item.item_id for item in packet.items if item.actual_listening_required
                    }
                    remaining = len(required_ids - decided_ids)
                    if remaining == 0 or (decisions.signoff is not None and decisions.signoff.decision == "approved"):
                        return True, "", 0
                    return (
                        False,
                        f"transcription_fusion has {remaining} pending pre-chunking listening items; run review --mode pre_chunking",
                        remaining,
                    )
            except Exception:
                pass
        pending = sum(1 for item in packet.items if item.actual_listening_required)
        if pending == 0:
            return True, "", 0
        return (
            False,
            f"transcription_fusion has {pending} pending pre-chunking listening items; run review --mode pre_chunking",
            pending,
        )

    def _apply_bound_fusion_review_decisions(
        self,
        request: TranscriptionWorkflowInput,
        paths: Mapping[str, str],
        aligned: ForcedAlignmentResult,
        fusion: TranscriptFusionResult,
    ) -> TranscriptFusionResult:
        """If valid bound fusion_review_decisions.json exists, apply human listening edits with audit evidence."""
        decisions_path = paths["fusion_review_decisions"]
        packet_path = fusion.review_packet_path or paths["fusion_review_packet"]
        if not (self.artifacts.exists(decisions_path) and self.artifacts.exists(packet_path)):
            return fusion
        try:
            packet = FusionReviewPacketDTO.from_dict(self.artifacts.read_json(packet_path))
            decisions = FusionReviewDecisionsDTO.from_dict(self.artifacts.read_json(decisions_path))
            packet_sha = self.checksum.sha256(packet_path)
        except Exception:
            return fusion
        if (
            decisions.asset_id != request.asset_id.value
            or decisions.packet_sha256 != packet_sha
            or decisions.aligned_asr_sha256 != self.checksum.sha256(aligned.path)
            or not decisions.decisions
        ):
            return fusion

        audio_path = paths["audio"]
        official_tokens = fusion.artifact.official_tokens if fusion.artifact is not None else ()
        excl_off = fusion.artifact.excluded_official if fusion.artifact is not None else ()
        excl_asr = fusion.artifact.excluded_asr if fusion.artifact is not None else ()
        updated_words, updated_excl_off, updated_excl_asr, applied = apply_fusion_review_decisions(
            fusion.words,
            aligned_words=aligned.artifact.words,
            official_tokens=official_tokens,
            excluded_official=excl_off,
            excluded_asr=excl_asr,
            packet=packet,
            decisions=decisions,
            audio_path=audio_path,
            audio_duration_ms=aligned.artifact.audio_duration_ms,
            official_aligner=self.transcript_fusion.official_aligner,
            official_alignment_config=self.config.official_alignment,
        )
        if not applied:
            return fusion

        for item, dec in applied:
            self.events.emit(
                TranscriptionEvent(
                    asset_id=request.asset_id.value,
                    stage=WORKFLOW_STAGE_NAME,
                    code=EventCode.FUSION_REVIEW_APPLIED,
                    severity=EventSeverity.INFO,
                    action=f"human_review_{dec.action}",
                    reason=dec.note or "human pre-chunking listening decision applied",
                    related_ids={
                        "item_id": item.item_id,
                        "asr_word_ids": ",".join(item.asr_word_ids) or "none",
                        "official_word_ids": ",".join(item.official_token_ids) or "none",
                    },
                    source_text=item.whisper_text or item.official_text or None,
                    result_text=dec.custom_text or (item.official_text if dec.action == "adopt_official" else item.whisper_text) or None,
                    start_ms=item.start_ms,
                    end_ms=item.end_ms,
                    details={"actual_listening_evidence": dec.actual_listening_evidence},
                )
            )

        manifest = self._load_transcription_manifest(paths["manifest"], request.asset_id)
        decisions_sha = self.checksum.sha256(decisions_path)
        manifest.records["fusion_review_decisions"] = CacheRecord(
            path=decisions_path,
            size_bytes=self.artifacts.size(decisions_path),
            sha256=decisions_sha,
            cache_key=_cache_key("fusion_review_decisions.v1", {"packet_sha256": packet_sha, "decisions_sha256": decisions_sha}),
            provenance={"applied_count": len(applied), "actual_listening_evidence": True},
        )
        if fusion.artifact is not None and fusion.path is not None:
            excluded_ids = {word.asr_word_id for word in updated_excl_asr}
            sentence_spans = []
            for span in fusion.artifact.official_sentence_spans:
                retained_ids = tuple(word_id for word_id in span.asr_word_ids if word_id not in excluded_ids)
                if retained_ids:
                    sentence_spans.append(replace(span, asr_word_ids=retained_ids))
            revised_artifact = replace(
                fusion.artifact,
                words=updated_words,
                excluded_official=updated_excl_off,
                excluded_asr=updated_excl_asr,
                official_sentence_spans=tuple(sentence_spans),
            )
            self.artifacts.write_json(fusion.path, revised_artifact.to_dict(), overwrite=True)
            fusion_record = manifest.records.get("transcript_fusion")
            if fusion_record is not None:
                manifest.records["transcript_fusion"] = replace(
                    fusion_record,
                    size_bytes=self.artifacts.size(fusion.path),
                    sha256=self.checksum.sha256(fusion.path),
                )
            self.artifacts.write_json(paths["manifest"], manifest.to_dict(), overwrite=True)
            return replace(fusion, words=updated_words, artifact=revised_artifact, cache_hit=False)
        self.artifacts.write_json(paths["manifest"], manifest.to_dict(), overwrite=True)
        return replace(fusion, words=updated_words, cache_hit=False)

    def execute(
        self, request: TranscriptionWorkflowInput
    ) -> TranscriptionWorkflowOutcome:
        self.events.reset()
        paths = self._paths(request.asset_id)
        completed: list[str] = []
        cache_hits: list[str] = []
        self.events.emit(
            TranscriptionEvent(
                asset_id=request.asset_id.value,
                stage=WORKFLOW_STAGE_NAME,
                code=EventCode.STAGE_STARTED,
                severity=EventSeverity.INFO,
                action="run_transcription",
                reason="fixed Phase 1 transcription workflow requested",
                details={"stage_count": len(WORKFLOW_STAGE_ORDER)},
            )
        )
        try:
            source = self._load_download_input(request)
            official = self._load_official_input(request, paths["chapters"])

            audio = self.audio_vad_asr.execute(
                source,
                vad_config=self.config.vad,
                asr_config=self.config.asr,
                policy=AudioVadAsrPolicy(overwrite=request.overwrite),
            )
            completed.append(WORKFLOW_STAGE_ORDER[0])
            cache_hits.extend(audio.cache_hits)

            aligned = self.forced_alignment.execute(
                audio,
                config=self.config.alignment,
                policy=ForcedAlignmentPolicy(overwrite=request.overwrite),
            )
            completed.append(WORKFLOW_STAGE_ORDER[1])
            if aligned.cache_hit:
                cache_hits.append("aligned_asr")
            self._evaluate_alignment_qa(aligned)

            fusion = self.transcript_fusion.execute(
                aligned,
                official=official,
                normalization=self.config.normalization,
                matching=self.config.matching,
                official_alignment_config=(
                    self.config.official_alignment if official is not None else None
                ),
                policy=TranscriptFusionPolicy(overwrite=request.overwrite),
            )
            fusion = self._apply_bound_fusion_review_decisions(request, paths, aligned, fusion)
            completed.append(WORKFLOW_STAGE_ORDER[2])
            if fusion.cache_hit:
                cache_hits.append("transcript_fusion")

            sentence = self.sentence_boundaries.execute(
                aligned,
                fusion,
                official=official,
                boundary_policy=self.config.sentence_boundary,
                publication_policy=SentenceBoundaryPublicationPolicy(
                    overwrite=request.overwrite,
                    publish=False,
                ),
            )
            completed.append(WORKFLOW_STAGE_ORDER[3])
            if sentence.speaker_diarization_cache_hit:
                cache_hits.append("speaker_diarization")
            if sentence.cache_hit:
                cache_hits.append("source_alignment")
            self.events.record_qa(
                QaResult(
                    name="source_alignment_public_contract",
                    passed=True,
                    detail=(
                        f"{len(sentence.alignment.words)} words and "
                        f"{len(sentence.alignment.sentences)} sentences round-tripped"
                    ),
                )
            )
            self.events.emit(
                TranscriptionEvent(
                    asset_id=request.asset_id.value,
                    stage=WORKFLOW_STAGE_NAME,
                    code=EventCode.STAGE_COMPLETED,
                    severity=EventSeverity.INFO,
                    action="publish_transcription",
                    reason="all stages and workflow QA gates succeeded",
                    details={"cache_hits": len(cache_hits)},
                )
            )
            report = self.events.finalize_success()
            expected_hits = {"audio", "vad", "raw_asr", "aligned_asr", "source_alignment"}
            if official is not None:
                expected_hits.add("transcript_fusion")
            if sentence.speaker_diarization_cache_hit is not None:
                expected_hits.add("speaker_diarization")
            if sentence.cache_hit and set(cache_hits) == expected_hits:
                existing = self._load_transcription_manifest(paths["manifest"], request.asset_id)
                if existing.workflow is not None and existing.workflow.get("status") == WorkflowStatus.SUCCEEDED.value:
                    for key, path_key in (("transcription_log", "log"), ("transcription_report", "report")):
                        record = existing.records.get(key)
                        if (record is None or record.path != paths[path_key]
                                or record.status != "succeeded"
                                or self.artifacts.size(record.path) != record.size_bytes
                                or self.checksum.sha256(record.path) != record.sha256):
                            raise TranscriptionWorkflowInputError("existing observability evidence is invalid")
                    published = TranscriptionReport.from_dict(self.artifacts.read_json(paths["report"]))
                    if (published.asset_id != request.asset_id.value or published.status.value != "succeeded"
                            or published.failure_reason is not None or not all(item.passed for item in published.qa)
                            or dict(published.counts) != existing.workflow.get("summary")):
                        raise TranscriptionWorkflowInputError("existing report content differs from its successful workflow")
                    if existing.workflow.get("inputs") != {
                        "download_manifest_path": request.download_manifest_path, "chapters_sha256": request.chapters_sha256
                    } or existing.workflow.get("qa_policy") != self.config.qa.to_dict():
                        raise TranscriptionWorkflowInputError("existing successful workflow identity changed")
                    return TranscriptionWorkflowOutcome(
                        status=WorkflowStatus.SUCCEEDED, source_alignment_path=sentence.path,
                        manifest_path=paths["manifest"], log_path=paths["log"], report_path=paths["report"],
                        report=published, cache_hits=tuple(cache_hits),
                    )
            log_record, report_record = self._persist_observability(paths, report)
            manifest = self._load_transcription_manifest(
                paths["manifest"], request.asset_id
            )
            manifest.records["transcription_log"] = log_record
            manifest.records["transcription_report"] = report_record
            manifest.workflow = self._workflow_state(
                WorkflowStatus.SUCCEEDED,
                request,
                completed,
                cache_hits,
                report,
            )
            if sentence.cache_hit:
                self.artifacts.write_json(
                    paths["manifest"], manifest.to_dict(), overwrite=True
                )
            else:
                def build_final_manifest(size_bytes: int, sha256: str) -> Mapping[str, Any]:
                    manifest.records["source_alignment"] = CacheRecord(
                        path=sentence.path,
                        size_bytes=size_bytes,
                        sha256=sha256,
                        cache_key=sentence.cache_key,
                        provenance=dict(sentence.provenance),
                    )
                    return manifest.to_dict()

                self.artifacts.publish_json_pair(
                    sentence.path,
                    sentence.alignment.to_dict(),
                    paths["manifest"],
                    build_final_manifest,
                    overwrite=request.overwrite,
                )
            return TranscriptionWorkflowOutcome(
                status=WorkflowStatus.SUCCEEDED,
                source_alignment_path=sentence.path,
                manifest_path=paths["manifest"],
                log_path=paths["log"],
                report_path=paths["report"],
                report=report,
                cache_hits=tuple(cache_hits),
            )
        except Exception as error:
            report = self.events.finalize_failure(error)
            self._persist_failure(paths, request, completed, cache_hits, report)
            raise

    def _load_download_input(
        self, request: TranscriptionWorkflowInput
    ) -> SourceVideoInput:
        expected_manifest = self._paths(request.asset_id)["download_manifest"]
        if Path(request.download_manifest_path) != Path(expected_manifest):
            raise TranscriptionWorkflowInputError(
                "download manifest path is not canonical"
            )
        try:
            data = self.artifacts.read_json(request.download_manifest_path)
            if data.get("schema_version") != DOWNLOAD_MANIFEST_SCHEMA:
                raise ValueError("unsupported download manifest schema")
            asset_data = _mapping(data.get("asset"), "asset")
            artifact_data = _mapping(data.get("artifact"), "artifact")
            checksum_data = _mapping(artifact_data.get("checksum"), "checksum")
            download_data = _mapping(data.get("download"), "download")
            manifest_asset = AssetId(
                source=asset_data.get("source"),
                group=asset_data.get("group", ""),
                item=asset_data.get("item"),
            )
            source = SourceVideoInput(
                asset_id=request.asset_id,
                path=artifact_data.get("path"),
                manifest_asset_id=manifest_asset,
                manifest_status=download_data.get("status"),
                size_bytes=artifact_data.get("size_bytes"),
                checksum_algorithm=checksum_data.get("algorithm"),
                checksum_value=checksum_data.get("value"),
            )
        except Exception as error:
            raise TranscriptionWorkflowInputError(
                "download manifest is missing or invalid"
            ) from error
        return source

    def _load_official_input(
        self, request: TranscriptionWorkflowInput, chapters_path: str
    ) -> OfficialTranscriptInput | None:
        if not self.artifacts.exists(chapters_path):
            if request.chapters_sha256 is not None:
                raise TranscriptionWorkflowInputError(
                    "chapters checksum supplied but canonical chapters.json is missing"
                )
            return None
        if request.chapters_sha256 is None:
            raise TranscriptionWorkflowInputError(
                "canonical chapters.json requires checksum evidence"
            )
        if self.checksum.sha256(chapters_path) != request.chapters_sha256:
            raise TranscriptionWorkflowInputError("chapters checksum is invalid")
        try:
            transcript = StructuredTranscriptDTO.from_dict(
                self.artifacts.read_json(chapters_path)
            )
        except Exception as error:
            raise TranscriptionWorkflowInputError(
                "canonical chapters.json is invalid"
            ) from error
        return OfficialTranscriptInput(
            path=chapters_path,
            sha256=request.chapters_sha256,
            transcript=transcript,
        )

    def _evaluate_alignment_qa(self, aligned: ForcedAlignmentResult) -> None:
        words = aligned.artifact.words
        if self.config.qa.require_non_empty_alignment and not words:
            result = QaResult(
                name="non_empty_alignment",
                passed=False,
                detail="workflow QA policy requires at least one aligned word",
            )
            self.events.record_qa(result)
            raise TranscriptionWorkflowQaError(result.detail)
        interpolated = sum(
            word.timing_source is AlignmentTimingSource.INTERPOLATED for word in words
        )
        ratio = interpolated / len(words) if words else 0.0
        passed = ratio <= self.config.qa.max_interpolated_word_ratio
        result = QaResult(
            name="interpolated_word_ratio",
            passed=passed,
            detail=(
                f"{interpolated}/{len(words)}={ratio:.6f}; maximum "
                f"{self.config.qa.max_interpolated_word_ratio:.6f} under "
                f"{self.config.qa.version}"
            ),
        )
        self.events.record_qa(result)
        if not passed:
            raise TranscriptionWorkflowQaError(result.detail)

    def _persist_observability(
        self, paths: Mapping[str, str], report: TranscriptionReport
    ) -> tuple[CacheRecord, CacheRecord]:
        lines = "".join(
            json.dumps(event.to_dict(), ensure_ascii=False, allow_nan=False) + "\n"
            for event in self.events.events
        )
        self.artifacts.write_text(paths["log"], lines, overwrite=True)
        self.artifacts.write_json(paths["report"], report.to_dict(), overwrite=True)
        return (
            self._diagnostic_record(paths["log"], "transcription_log", report),
            self._diagnostic_record(paths["report"], "transcription_report", report),
        )

    def _diagnostic_record(
        self, path: str, name: str, report: TranscriptionReport
    ) -> CacheRecord:
        return CacheRecord(
            path=path,
            size_bytes=self.artifacts.size(path),
            sha256=self.checksum.sha256(path),
            cache_key=_cache_key(
                f"{name}.v1",
                {"status": report.status.value, "event_count": len(self.events.events)},
            ),
            provenance={"status": report.status.value},
        )

    def _persist_failure(
        self,
        paths: Mapping[str, str],
        request: TranscriptionWorkflowInput,
        completed: list[str],
        cache_hits: list[str],
        report: TranscriptionReport,
    ) -> None:
        records: tuple[CacheRecord, CacheRecord] | None = None
        try:
            records = self._persist_observability(paths, report)
        except Exception:
            pass
        try:
            manifest = self._load_transcription_manifest(
                paths["manifest"], request.asset_id
            )
            if records is not None:
                manifest.records["transcription_log"] = records[0]
                manifest.records["transcription_report"] = records[1]
            manifest.workflow = self._workflow_state(
                WorkflowStatus.FAILED,
                request,
                completed,
                cache_hits,
                report,
            )
            self.artifacts.write_json(paths["manifest"], manifest.to_dict(), overwrite=True)
        except Exception:
            pass

    def _workflow_state(
        self,
        status: WorkflowStatus,
        request: TranscriptionWorkflowInput,
        completed: list[str],
        cache_hits: list[str],
        report: TranscriptionReport,
    ) -> dict[str, Any]:
        state: dict[str, Any] = {
            "status": status.value,
            "stage_order": list(WORKFLOW_STAGE_ORDER),
            "completed_stages": list(completed),
            "cache_hits": list(cache_hits),
            "inputs": {
                "download_manifest_path": request.download_manifest_path,
                "chapters_sha256": request.chapters_sha256,
            },
            "qa_policy": self.config.qa.to_dict(),
            "summary": dict(report.counts),
        }
        if report.failure_reason is not None:
            state["failure_reason"] = report.failure_reason
        return state

    def _load_transcription_manifest(
        self, path: str, asset_id: AssetId
    ) -> AudioVadAsrCacheManifest:
        if not self.artifacts.exists(path):
            return AudioVadAsrCacheManifest(asset_id=asset_id)
        manifest = AudioVadAsrCacheManifest.from_dict(self.artifacts.read_json(path))
        if manifest.asset_id != asset_id:
            raise TranscriptionWorkflowInputError(
                "transcription manifest asset identity is invalid"
            )
        return manifest

    def _paths(self, asset_id: AssetId) -> dict[str, str]:
        workspace = build_asset_workspace(asset_id, self.output_root)
        return {
            "audio": str(workspace / canonical_filename(ArtifactType.SOURCE_AUDIO)),
            "download_manifest": str(workspace / "download_manifest.json"),
            "chapters": str(workspace / canonical_filename(ArtifactType.CHAPTERS)),
            "fusion_review_packet": str(
                workspace / canonical_filename(ArtifactType.FUSION_REVIEW_PACKET)
            ),
            "fusion_review_decisions": str(
                workspace / canonical_filename(ArtifactType.FUSION_REVIEW_DECISIONS)
            ),
            "source_alignment": str(
                workspace / canonical_filename(ArtifactType.SOURCE_ALIGNMENT)
            ),
            "manifest": str(
                workspace / canonical_filename(ArtifactType.TRANSCRIPTION_MANIFEST)
            ),
            "log": str(
                workspace / canonical_filename(ArtifactType.TRANSCRIPTION_LOG)
            ),
            "report": str(
                workspace / canonical_filename(ArtifactType.TRANSCRIPTION_REPORT)
            ),
        }


def _mapping(value: object, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be an object")
    return value
