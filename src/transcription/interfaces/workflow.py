"""Stable orchestration/CLI boundary for the transcription workflow."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from archive_core.domain import AssetId
from transcription.application import (
    EventSeverity,
    TranscriptionEvent,
    TranscriptionWorkflow,
    TranscriptionWorkflowInput,
)


@dataclass(frozen=True)
class TranscriptionCommand:
    asset_id: AssetId
    download_manifest_path: str
    chapters_sha256: str | None = None
    overwrite: bool = False
    disable_fusion_arbiter: bool = False
    review_gate_mode: str = "pause"


@dataclass(frozen=True)
class TranscriptionFusionStageResult:
    manifest_path: str
    fusion_path: str | None
    review_packet_path: str | None
    gate_passed: bool
    gate_reason: str
    pending_review_count: int
    cache_hits: tuple[str, ...]
    findings: tuple[TranscriptionEvent, ...]
    summary: Mapping[str, int]


@dataclass(frozen=True)
class TranscriptionResult:
    source_alignment_path: str
    manifest_path: str
    log_path: str
    report_path: str
    cache_hits: tuple[str, ...]
    findings: tuple[TranscriptionEvent, ...]
    summary: Mapping[str, int]


class TranscriptionCommandHandler:
    """Translate a provider-neutral command into one application workflow run."""

    def __init__(self, workflow: TranscriptionWorkflow) -> None:
        self.workflow = workflow

    def execute_fusion(self, command: TranscriptionCommand) -> TranscriptionFusionStageResult:
        outcome = self.workflow.execute_fusion(
            TranscriptionWorkflowInput(
                asset_id=command.asset_id,
                download_manifest_path=command.download_manifest_path,
                chapters_sha256=command.chapters_sha256,
                overwrite=command.overwrite,
                review_gate_mode=command.review_gate_mode,
            )
        )
        findings = tuple(
            event
            for event in outcome.report.findings
            if event.severity in {EventSeverity.WARNING, EventSeverity.ERROR}
        )
        return TranscriptionFusionStageResult(
            manifest_path=outcome.manifest_path,
            fusion_path=outcome.fusion_path,
            review_packet_path=outcome.review_packet_path,
            gate_passed=outcome.gate_passed,
            gate_reason=outcome.gate_reason,
            pending_review_count=outcome.pending_review_count,
            cache_hits=outcome.cache_hits,
            findings=findings,
            summary=dict(outcome.report.counts),
        )

    def execute_source_alignment(self, command: TranscriptionCommand) -> TranscriptionResult:
        return self.execute(command)

    def execute(self, command: TranscriptionCommand) -> TranscriptionResult:
        outcome = self.workflow.execute(
            TranscriptionWorkflowInput(
                asset_id=command.asset_id,
                download_manifest_path=command.download_manifest_path,
                chapters_sha256=command.chapters_sha256,
                overwrite=command.overwrite,
                review_gate_mode=command.review_gate_mode,
            )
        )
        findings = tuple(
            event
            for event in outcome.report.findings
            if event.severity in {EventSeverity.WARNING, EventSeverity.ERROR}
        )
        return TranscriptionResult(
            source_alignment_path=outcome.source_alignment_path,
            manifest_path=outcome.manifest_path,
            log_path=outcome.log_path,
            report_path=outcome.report_path,
            cache_hits=outcome.cache_hits,
            findings=findings,
            summary=dict(outcome.report.counts),
        )
