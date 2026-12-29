"""Run dual-track QC (R1-R13, D1-D6, O1-O3, M1), verify frozen evidence, and refresh R7 (ADR-0041)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields, is_dataclass
import json
from pathlib import Path
import re
from typing import Literal

from archive_core.interfaces.review import compute_review_metrics_snapshot
from quality_inspection.domain.chunking_diagnostics import compute_chunking_diagnostics
from quality_inspection.domain.models import ConfigFingerprint, PreflightCueMetric, RedlineFinding
from quality_inspection.domain.redlines import (
    ALL_REDLINE_IDS,
    CONTENT_REDLINE_IDS,
    ENGINEERING_REDLINE_IDS,
    build_redline_summary,
    evaluate_r1_source_integrity,
    evaluate_r2_timeline,
    evaluate_r3_speaker_chapter_isolation,
    evaluate_r4_bilingual_contract,
    evaluate_r6_from_preflight,
    evaluate_r8_zh_untranslated_ascii,
    evaluate_r9_dirty_source_artifact,
    evaluate_r10_large_official_drop,
    evaluate_r11_severe_internal_pause,
    evaluate_r12_with_s1_signals,
    evaluate_r13_pass1_refiner_fallback,
)
from quality_inspection.domain.sampling import build_review_queue, select_preview_clips
from quality_inspection.domain.statistics import (
    build_health_funnel,
    compute_distributions_and_kpis,
    compute_history_comparison,
)

from .inputs import (
    QC_CLIPS_DIR,
    QC_MANIFEST,
    QC_REPORT_HTML,
    QC_REPORT_JSON,
    QualityInspectionInputError,
    evidence_matches,
    input_artifact_paths,
    load_bound_review_decisions,
    load_qc_inputs,
    resolve_qc_workspace,
)
from .ports import (
    Clock,
    HistoryScanner,
    HtmlReportRenderer,
    PreviewClipRendererPort,
    PreviewClipRequest,
    QualityArtifactStore,
    RenderedMediaAuditorPort,
    RenderPreflightPort,
)


_MANIFEST_SCHEMA = "quality_inspection.manifest.v1"
_REPORT_SCHEMA = "quality_inspection.report.v2"
_QC_VERSION = "v4"
_REPORT_PATHS = {"qc_report_json": QC_REPORT_JSON, "qc_report_html": QC_REPORT_HTML}
_SHARED_FIELDS = ("asset_id", "completed_at", "hard_redline_passed", "redlines", "r7_status", "comparison_summary")
_R7_STATES = {"not_run": "NOT_RUN", "passed": "PASS", "failed": "FAIL"}


class QualityInspectionWorkflowError(RuntimeError):
    def __init__(self, category: str, diagnostic: str) -> None:
        self.category = category
        super().__init__(diagnostic)


@dataclass(frozen=True)
class QualityInspectionRunResult:
    status: Literal["succeeded", "reused"]
    qc_report_json_path: str
    qc_report_html_path: str
    manifest_path: str
    clips_dir: str
    hard_redline_passed: bool
    redlines: dict[str, str]
    r7_status: str
    comparison_summary: dict | None
    clip_count: int
    finding_count: int
    writes: int
    gate_status: str = "READY"
    unresolved_s0_count: int = 0


def _json_bytes(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def _record(value) -> dict:
    if isinstance(value, Mapping):
        return dict(value)
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if is_dataclass(value):
        return asdict(value)
    return vars(value)


def _profile_hash(preflight) -> str | None:
    return getattr(preflight, "profile_sha256", None) or preflight.profile_summary.get("profile_sha256")


def _findings(rule_id: str, rows) -> tuple[RedlineFinding, ...]:
    findings = []
    for value in rows:
        row = _record(value)
        details = {key: row[key] for key in ("observed_width", "observed_height", "bounds") if row.get(key) is not None}
        details.update(row.get("details") or {})
        findings.append(RedlineFinding(
            rule_id, row["code"], row.get("severity", "error"), row.get("cue_id"),
            row.get("start_ms"), row.get("end_ms"), row.get("reason") or row.get("diagnostic") or row["code"],
            details or row.get("details"),
        ))
    return tuple(findings)


def _preflight_findings(rule_id: str, passed: bool, findings: tuple[RedlineFinding, ...]) -> tuple[RedlineFinding, ...]:
    if type(passed) is not bool:
        raise ValueError(f"Invalid {rule_id} preflight status.")
    if not passed and not findings:
        return (RedlineFinding(rule_id, "preflight_failed", "error", None, None, None,
                               f"Rendering preflight reported {rule_id} failure."),)
    return findings


def _reconcile_review_decisions_for_report(
    workspace: Path,
    artifacts: QualityArtifactStore,
    manifest: dict,
    report: dict,
) -> dict:
    """Reconcile a SHA-256-bound `review_decisions.json` read-only onto a verified report."""
    draft_sha = manifest.get("inputs", {}).get("final_bilingual_draft", {}).get("sha256")
    report_sha = manifest.get("outputs", {}).get("qc_report_json", {}).get("sha256")
    if not draft_sha or not report_sha:
        return report
    review = load_bound_review_decisions(
        workspace,
        artifacts,
        asset_id=report["asset_id"],
        final_bilingual_draft_sha256=draft_sha,
        qc_report_sha256=report_sha,
    )
    if review is None:
        return report

    raw_redlines = dict(report.get("raw_redlines") or report["redlines"])
    effective_redlines = dict(raw_redlines)
    resolved_targets = review.resolved_s0_targets()
    resolved_cards = {item.card_id for item in review.decisions if item.resolves_s0_redline}
    card_by_id = {
        str(card["card_id"]): card
        for card in (report.get("review_queue", {}).get("all_cards") or ())
        if isinstance(card, Mapping) and "card_id" in card
    }

    findings = report.get("findings") or ()
    unresolved_s0 = 0
    for rule_id in ENGINEERING_REDLINE_IDS:
        if raw_redlines.get(rule_id) == "FAIL":
            unresolved_s0 += max(1, sum(1 for f in findings if f.get("rule_id") == rule_id))
    if raw_redlines.get("R7") == "FAIL":
        unresolved_s0 += max(1, sum(1 for f in findings if f.get("rule_id") == "R7"))

    for rule_id in CONTENT_REDLINE_IDS:
        rule_findings = [f for f in findings if f.get("rule_id") == rule_id]
        if not rule_findings:
            effective_redlines[rule_id] = "PASS"
            continue
        remaining = 0
        for f in rule_findings:
            cid = f.get("cue_id")
            details = f.get("details") if isinstance(f.get("details"), Mapping) else {}
            detail_cids = [c for c in (details.get("cue_ids") or ()) if isinstance(c, str)]
            matched = (
                (rule_id, cid) in resolved_targets
                or (rule_id, None) in resolved_targets
                or any((rule_id, dcid) in resolved_targets for dcid in detail_cids)
            )
            if not matched:
                for card_id_key in resolved_cards:
                    card = card_by_id.get(card_id_key)
                    if card and rule_id in (card.get("rule_ids") or ()) and (
                        cid is None or cid in (card.get("cue_ids") or ())
                    ):
                        matched = True
                        break
            if not matched:
                remaining += 1
        unresolved_s0 += remaining
        effective_redlines[rule_id] = "FAIL" if remaining > 0 else "WAIVED"

    hard_passed = "FAIL" not in effective_redlines.values()
    s1_lint_total = int(report.get("s1_lint", {}).get("total", 0))
    if not hard_passed:
        gate_status = "BLOCKED"
    elif review.signoff is not None and review.signoff.decision == "approved":
        gate_status = "READY"
    elif s1_lint_total > 0 or any(v == "WAIVED" for v in effective_redlines.values()):
        gate_status = "REVIEW_NEEDED"
    else:
        gate_status = "READY"

    cards = report.get("review_queue", {}).get("all_cards") or ()
    auto_s0 = [f for f in findings if f.get("rule_id") != "R7"]
    metrics_snapshot = compute_review_metrics_snapshot(cards, review.decisions, auto_s0)

    return {
        **report,
        "redlines": effective_redlines,
        "hard_redline_passed": hard_passed,
        "unresolved_s0_count": unresolved_s0,
        "gate_status": gate_status,
        "review_metrics": metrics_snapshot,
        "review_decisions_bound": True,
    }


def _result(workspace: Path, report: dict, *, reused: bool, writes: int) -> QualityInspectionRunResult:
    return QualityInspectionRunResult(
        status="reused" if reused else "succeeded",
        qc_report_json_path=str(workspace / QC_REPORT_JSON),
        qc_report_html_path=str(workspace / QC_REPORT_HTML),
        manifest_path=str(workspace / QC_MANIFEST),
        clips_dir=str(workspace / QC_CLIPS_DIR),
        hard_redline_passed=report["hard_redline_passed"],
        redlines=dict(report["redlines"]),
        r7_status=report["r7_status"],
        comparison_summary=report["comparison_summary"],
        clip_count=len(report["clips"]),
        finding_count=len(report["findings"]),
        writes=writes,
        gate_status=report.get("gate_status", "READY" if report["hard_redline_passed"] else "BLOCKED"),
        unresolved_s0_count=int(report.get("unresolved_s0_count", 0)),
    )


class QualityInspectionWorkflow:
    def __init__(
        self, *, artifacts: QualityArtifactStore, clock: Clock, history_scanner: HistoryScanner,
        html_renderer: HtmlReportRenderer, render_preflight: RenderPreflightPort | None,
        clip_renderer: PreviewClipRendererPort, media_auditor: RenderedMediaAuditorPort,
        output_root: str = "output",
    ) -> None:
        self.artifacts = artifacts
        self.clock = clock
        self.history_scanner = history_scanner
        self.html_renderer = html_renderer
        self.render_preflight = render_preflight
        self.clip_renderer = clip_renderer
        self.media_auditor = media_auditor
        self.output_root = output_root

    def execute(
        self, *, asset_id: str, srt_processing_manifest_path: str,
        overwrite: bool = False, render_clips: bool = True,
    ) -> QualityInspectionRunResult:
        workspace = self._workspace(asset_id, srt_processing_manifest_path)
        render_args = {
            "asset_id": asset_id,
            "srt_processing_manifest_path": srt_processing_manifest_path,
            "output_root": self.output_root,
        }
        category = "artifact_conflict"
        try:
            if not overwrite and any(self.artifacts.exists(str(workspace / name))
                                     for name in (QC_MANIFEST, QC_REPORT_JSON, QC_REPORT_HTML, QC_CLIPS_DIR)):
                manifest, report = self._verified(workspace, asset_id)
                profile_hash = manifest["identity"]["profile_sha256"]
                if self.render_preflight is not None and profile_hash is not None:
                    if _profile_hash(self.render_preflight(**render_args)) != profile_hash:
                        raise ValueError("Rendering profile differs from the published QC profile.")
                reconciled = _reconcile_review_decisions_for_report(workspace, self.artifacts, manifest, report)
                return _result(workspace, reconciled, reused=True, writes=0)

            category = "input_invalid"
            inputs = load_qc_inputs(asset_id, srt_processing_manifest_path, self.artifacts, self.output_root)
            r1 = evaluate_r1_source_integrity(
                inputs.alignment_data, inputs.chunks_data, inputs.translation_data, inputs.draft_data,
            )
            r2 = evaluate_r2_timeline(inputs.draft_data, inputs.duration_ms, inputs.srt_tracks)
            r3 = evaluate_r3_speaker_chapter_isolation(inputs.alignment_data, inputs.draft_data)
            r4 = evaluate_r4_bilingual_contract(inputs.draft_data, inputs.srt_tracks)

            category = "preflight_failed"
            if self.render_preflight is None:
                raise ValueError("Rendering preflight is required to create QC artifacts.")
            preflight = self.render_preflight(**render_args)
            metrics = tuple(PreflightCueMetric(**{field.name: row[field.name] for field in fields(PreflightCueMetric)})
                            for row in map(_record, preflight.cue_metrics))
            r5 = _preflight_findings("R5", preflight.r5_passed, _findings("R5", preflight.r5_findings))
            r6 = _preflight_findings("R6", preflight.r6_passed,
                                      evaluate_r6_from_preflight(
                                          metrics, tuple(map(_record, preflight.r6_findings)),
                                          merged_cue_ids=frozenset(
                                              cue.cue_id for cue in inputs.cues if cue.chinese_display_group_id is not None
                                          ),
                                      ))

            # ADR-0041 R8-R13 deterministic content & timing S0 redlines
            r8 = evaluate_r8_zh_untranslated_ascii(inputs.cues)
            r9 = evaluate_r9_dirty_source_artifact(inputs.cues)
            r10 = evaluate_r10_large_official_drop(
                inputs.fusion_data, inputs.cues, confirmed_drop_keys=inputs.confirmed_official_drops,
            )
            r11, s1_pause_signals = evaluate_r11_severe_internal_pause(inputs.alignment_data, inputs.cues)
            r12, s1_number_signals = evaluate_r12_with_s1_signals(inputs.cues)
            r13 = evaluate_r13_pass1_refiner_fallback(inputs.postprocessing_report, inputs.postprocessing_diffs)

            profile_hash = _profile_hash(preflight)
            fingerprint = asdict(ConfigFingerprint(
                inputs.chunking_version, inputs.translation_prompt_version, inputs.postprocessing_version,
                preflight.profile_summary,
            ))

            category = "publication_failed"
            initial_chunk_count = len(inputs.chunks_data.get("chunks") or ())
            stats = compute_distributions_and_kpis(
                inputs.cues, inputs.media_data, metrics, inputs.postprocessing_report, inputs.srt_report,
                fusion_data=inputs.fusion_data, initial_chunk_count=initial_chunk_count,
            )
            summary = build_redline_summary(
                r1, r2, r3, r4, r5, r6,
                r8_findings=r8, r9_findings=r9, r10_findings=r10,
                r11_findings=r11, r12_findings=r12, r13_findings=r13,
                s1_lint_count=stats["s1_lint"]["total"],
            )
            chunking_diagnostics = compute_chunking_diagnostics(inputs.alignment_data, inputs.chunks_data, inputs.cues)
            health_funnel = build_health_funnel(
                direct_metrics=stats["direct_metrics"],
                outcome_metrics=stats["outcome_metrics"],
                redlines=summary["redlines"],
                findings=summary["findings"],
                s1_lint=stats["s1_lint"],
                s1_pause_signals=s1_pause_signals,
                s1_number_signals=s1_number_signals,
                chunking_diagnostics=chunking_diagnostics,
            )
            review_queue = build_review_queue(
                asset_id=asset_id,
                duration_ms=inputs.duration_ms,
                cues=inputs.cues,
                alignment_sentences=inputs.sentences,
                cue_metrics=metrics,
                findings=summary["findings"],
                s1_lint_findings=stats["s1_lint"]["findings"],
                s1_pause_signals=s1_pause_signals,
                s1_number_signals=s1_number_signals,
                fusion_data=inputs.fusion_data,
                aligned_asr_data=inputs.aligned_asr_data,
                postprocessing_report=inputs.postprocessing_report,
                postprocessing_diffs=inputs.postprocessing_diffs,
            )
            review_metrics = compute_review_metrics_snapshot(
                review_queue["all_cards"], (), [f for f in summary["findings"] if f.get("rule_id") != "R7"],
            )
            history = self.history_scanner.scan(asset_id=asset_id, output_root=self.output_root,
                                                current_workspace=str(workspace))
            comparison = compute_history_comparison(stats["kpis"], stats["distributions"], fingerprint, history)

            staging = self._staging(workspace)
            category = "clip_render_failed"
            preview_error = None
            clips_skipped = False
            if render_clips:
                candidates = select_preview_clips(
                    asset_id=asset_id, duration_ms=inputs.duration_ms, cues=inputs.cues,
                    alignment_sentences=inputs.sentences, cue_metrics=metrics,
                    style_hits=stats["s1_lint"]["hits"], number_mismatch_hits=[],
                    postprocessing_windows=inputs.postprocessing_diffs,
                    review_queue=review_queue,
                )
                try:
                    clips = self._render_clips(staging, candidates, inputs.cues, render_args)
                except ValueError as error:
                    if preflight.r5_passed and preflight.r6_passed:
                        raise
                    clips = []
                    preview_error = str(error)
            else:
                clips = []
                clips_skipped = True

            category = "publication_failed"
            report = {
                "schema_version": _REPORT_SCHEMA,
                "asset_id": asset_id,
                "completed_at": self.clock.now_utc(),
                **summary,
                "r7_status": "not_run",
                "r7_audit": None,
                "config_fingerprint": fingerprint,
                **stats,
                "chunking_diagnostics": chunking_diagnostics,
                "health_funnel": health_funnel,
                "review_queue": review_queue,
                "review_metrics": review_metrics,
                "s1_pause_signals": [sig.to_dict() for sig in s1_pause_signals],
                "s1_number_signals": [sig.to_dict() for sig in s1_number_signals],
                "comparison_summary": comparison,
                "history_snapshots": [asdict(snapshot) for snapshot in history],
                "clips": clips,
                "postprocessing_diffs": inputs.postprocessing_diffs,
                "using_reviewed_draft": inputs.using_reviewed_draft,
            }
            if preview_error is not None:
                report["preview_error"] = preview_error
            if clips_skipped:
                report["clips_skipped"] = True
            manifest = {
                "schema_version": _MANIFEST_SCHEMA,
                "stage": "quality_inspection",
                "status": "succeeded",
                **{key: report[key] for key in _SHARED_FIELDS},
                "gate_status": report["gate_status"],
                "unresolved_s0_count": report["unresolved_s0_count"],
                "inputs": inputs.evidence,
                "outputs": {clip["clip_id"]: self._clip_evidence(clip) for clip in clips},
                "identity": {"qc_version": _QC_VERSION, "profile_sha256": profile_hash, "config_fingerprint": fingerprint},
                "qc_report_html_path": str(workspace / QC_REPORT_HTML),
            }
            staged = self._stage_publication(staging, manifest, report, publish_clips=bool(clips))
            category = "input_invalid"
            if not evidence_matches(self.artifacts, inputs.evidence):
                raise ValueError("Upstream evidence changed during quality inspection.")
            category = "publication_failed"
            self._publish(staged, workspace, overwrite=overwrite)
            return _result(workspace, report, reused=False, writes=len(staged))
        except FileExistsError as error:
            raise QualityInspectionWorkflowError("artifact_conflict" if not overwrite and category == "publication_failed"
                                                 else category, str(error)) from error
        except Exception as error:
            raise QualityInspectionWorkflowError(category, str(error)) from error

    def verify(self, *, asset_id: str, srt_processing_manifest_path: str) -> QualityInspectionRunResult:
        workspace = self._workspace(asset_id, srt_processing_manifest_path)
        manifest, report = self._verified(workspace, asset_id)
        reconciled = _reconcile_review_decisions_for_report(workspace, self.artifacts, manifest, report)
        return _result(workspace, reconciled, reused=True, writes=0)

    def refresh_r7(
        self, *, asset_id: str, srt_processing_manifest_path: str, rendered_video_path: str,
    ) -> QualityInspectionRunResult:
        workspace = self._workspace(asset_id, srt_processing_manifest_path)
        manifest, report = self._verified(workspace, asset_id)
        category = "r7_audit_failed"
        try:
            audit = self.media_auditor(source_video_path=manifest["inputs"]["video"]["path"],
                                       rendered_video_path=rendered_video_path)
            if type(audit.r7_passed) is not bool or audit.r7_status != ("passed" if audit.r7_passed else "failed"):
                raise ValueError("Inconsistent R7 audit status.")
            audit_findings = [finding.to_dict() for finding in _findings("R7", audit.findings)]
            redlines = {**report["redlines"], "R7": _R7_STATES[audit.r7_status]}
            raw_redlines = {**(report.get("raw_redlines") or report["redlines"]), "R7": _R7_STATES[audit.r7_status]}
            audit_data = {key: getattr(audit, key) for key in (
                "r7_passed", "r7_status", "color_range", "pixel_format", "audio_hash_match", "audio_duration_match",
                "source_audio_sha256", "rendered_audio_sha256",
            )}
            audit_data.update(findings=audit_findings, rendered_video_path=str(audit.rendered_video_path))
            updated = {
                **report,
                "r7_status": audit.r7_status,
                "r7_audit": audit_data,
                "redlines": redlines,
                "raw_redlines": raw_redlines,
                "hard_redline_passed": "FAIL" not in redlines.values(),
                "findings": [row for row in report["findings"] if row["rule_id"] != "R7"] + audit_findings,
            }
            category = "artifact_conflict"
            current, _ = self._verified(workspace, asset_id)
            if current != manifest:
                raise ValueError("Published QC evidence changed during the R7 audit.")
            category = "publication_failed"
            updated_manifest = {
                **manifest, **{key: updated[key] for key in _SHARED_FIELDS},
                "outputs": dict(manifest["outputs"]), "rendered_video_path": audit_data["rendered_video_path"],
            }
            staged = self._stage_publication(self._staging(workspace), updated_manifest, updated, publish_clips=False)
            self._publish(staged, workspace, overwrite=True)
            return _result(workspace, updated, reused=False, writes=len(staged))
        except QualityInspectionWorkflowError:
            raise
        except Exception as error:
            raise QualityInspectionWorkflowError(category, str(error)) from error

    def _workspace(self, asset_id: str, manifest_path: str) -> Path:
        try:
            return resolve_qc_workspace(asset_id, manifest_path, self.output_root)
        except QualityInspectionInputError as error:
            raise QualityInspectionWorkflowError("input_invalid", str(error)) from error

    def _staging(self, workspace: Path) -> Path:
        staging = self.artifacts.plan_staging(str(workspace))
        self.artifacts.create_staging(staging)
        return Path(staging)

    def _render_clips(self, staging, candidates, cues, render_args) -> list[dict]:
        requests = tuple(PreviewClipRequest(clip.clip_id, clip.start_ms, clip.end_ms, clip.output_filename)
                         for clip in candidates)
        clips_dir = staging / QC_CLIPS_DIR
        results = self.clip_renderer(**render_args, clips=requests, clips_dir=clips_dir)
        by_id = {clip.clip_id: clip for clip in results}
        if len(results) != len(requests) or by_id.keys() != {clip.clip_id for clip in requests}:
            raise ValueError("Preview renderer returned a different set of clips.")
        cues_by_id = {cue.cue_id: cue for cue in cues}
        clips = []
        for candidate in candidates:
            clip = by_id[candidate.clip_id]
            expected = clips_dir / candidate.output_filename
            if (Path(clip.output_path).resolve() != expected.resolve() or expected.resolve() != expected
                    or (clip.start_ms, clip.end_ms) != (candidate.start_ms, candidate.end_ms)
                    or type(clip.duration_ms) is not int or clip.duration_ms <= 0
                    or type(clip.size_bytes) is not int or clip.size_bytes <= 0
                    or (self.artifacts.size(str(expected)), self.artifacts.sha256(str(expected))) != (clip.size_bytes, clip.sha256)):
                raise ValueError(f"Preview clip evidence differs for {candidate.clip_id}.")
            clips.append({
                **asdict(candidate), "output_path": str(Path(QC_CLIPS_DIR).name / Path(candidate.output_filename)),
                "duration_ms": clip.duration_ms, "size_bytes": clip.size_bytes, "sha256": clip.sha256,
                "cues": [asdict(cues_by_id[cue_id]) for cue_id in candidate.cue_ids if cue_id in cues_by_id],
            })
        return clips

    @staticmethod
    def _clip_evidence(clip: dict) -> dict:
        filename = clip["output_filename"]
        if (re.fullmatch(r"clip_[0-9]+", clip["clip_id"]) is None
                or re.fullmatch(r"[A-Za-z0-9_-]+\.mp4", filename) is None
                or clip["output_path"] != f"{Path(QC_CLIPS_DIR).name}/{filename}"
                or type(clip["size_bytes"]) is not int or clip["size_bytes"] <= 0):
            raise ValueError("Invalid canonical preview clip evidence.")
        return {"path": f"{QC_CLIPS_DIR}/{filename}", "size_bytes": clip["size_bytes"], "sha256": clip["sha256"]}

    def _stage_publication(self, staging: Path, manifest: dict, report: dict, *, publish_clips: bool) -> dict[str, str]:
        staged = {entry["path"]: str(staging / entry["path"]) for entry in manifest["outputs"].values()
                  } if publish_clips else {}
        payloads = {"qc_report_json": _json_bytes(report),
                    "qc_report_html": self.html_renderer.render(report).encode("utf-8")}
        for key, data in payloads.items():
            relative = _REPORT_PATHS[key]
            path = str(staging / Path(relative).name)
            self._stage_bytes(path, data)
            manifest["outputs"][key] = {"path": relative, "size_bytes": len(data), "sha256": self.artifacts.sha256(path)}
            staged[relative] = path
        manifest["execution"] = {"writes": len(staged) + 1}
        staged[QC_MANIFEST] = str(staging / QC_MANIFEST)
        self._stage_bytes(staged[QC_MANIFEST], _json_bytes(manifest))
        return staged

    def _stage_bytes(self, path: str, data: bytes) -> None:
        self.artifacts.stage_bytes(path, data)
        if self.artifacts.read_bytes(path) != data:
            raise ValueError("Staged QC artifact differs from the prepared bytes.")

    def _publish(self, staged: dict[str, str], workspace: Path, *, overwrite: bool) -> None:
        for name, path in staged.items():
            destination = workspace / name
            if destination.resolve() != destination:
                raise ValueError(f"QC publication target is not canonical: {destination}.")
            self.artifacts.publish(path, str(destination), overwrite=overwrite)

    def _verified(self, workspace: Path, asset_id: str) -> tuple[dict, dict]:
        try:
            manifest_path = workspace / QC_MANIFEST
            if manifest_path.resolve() != manifest_path:
                raise ValueError("QC manifest path is not canonical.")
            manifest = self.artifacts.read_json(str(manifest_path))
            if (manifest["schema_version"] != _MANIFEST_SCHEMA or manifest["stage"] != "quality_inspection"
                    or manifest["status"] != "succeeded" or manifest["asset_id"] != asset_id
                    or manifest["qc_report_html_path"] != str(workspace / QC_REPORT_HTML)):
                raise ValueError("Invalid QC manifest identity.")
            identity = manifest["identity"]
            if identity["qc_version"] != _QC_VERSION or (identity["profile_sha256"] is not None
                                                        and not isinstance(identity["profile_sha256"], str)):
                raise ValueError("Invalid QC configuration identity.")
            expected_inputs = input_artifact_paths(workspace)
            for opt_key in ("transcript_fusion", "aligned_asr", "reviewed_bilingual_draft", "review_decisions"):
                if opt_key in manifest["inputs"]:
                    recorded_path = manifest["inputs"][opt_key]["path"]
                    if Path(recorded_path).parent != workspace:
                        raise ValueError(f"Input {opt_key} escapes workspace.")
                    expected_inputs[opt_key] = recorded_path
            self._verify_evidence(manifest["inputs"], expected_inputs, "Input")
            outputs = manifest["outputs"]
            report_paths = {key: str(workspace / relative) for key, relative in _REPORT_PATHS.items()}
            self._verify_evidence({key: outputs[key] for key in report_paths}, report_paths, "Report", workspace)
            report = self.artifacts.read_json(report_paths["qc_report_json"])
            if (report["schema_version"] != _REPORT_SCHEMA
                    or any(report[key] != manifest[key] for key in _SHARED_FIELDS)
                    or report["config_fingerprint"] != identity["config_fingerprint"]):
                raise ValueError("QC report differs from the manifest.")
            redlines = report["redlines"]
            expected_redline_keys = set(ALL_REDLINE_IDS)
            if (redlines.keys() != expected_redline_keys
                    or any(redlines[rule] not in ("PASS", "FAIL") for rule in ENGINEERING_REDLINE_IDS)
                    or any(redlines[rule] not in ("PASS", "FAIL", "WAIVED") for rule in CONTENT_REDLINE_IDS)
                    or redlines["R7"] != _R7_STATES[report["r7_status"]]
                    or report["hard_redline_passed"] is not ("FAIL" not in redlines.values())
                    or not isinstance(report["findings"], list)
                    or any(finding["rule_id"] not in redlines for finding in report["findings"])):
                raise ValueError("Inconsistent QC redline summary.")
            audit = report["r7_audit"]
            r7_findings = [row for row in report["findings"] if row["rule_id"] == "R7"]
            if report["r7_status"] == "not_run":
                if audit is not None or r7_findings or "rendered_video_path" in manifest:
                    raise ValueError("Unexpected R7 audit evidence.")
            elif (audit["r7_status"] != report["r7_status"] or audit["r7_passed"] is not (redlines["R7"] == "PASS")
                  or audit["findings"] != r7_findings or audit["rendered_video_path"] != manifest["rendered_video_path"]):
                raise ValueError("Inconsistent R7 audit evidence.")
            clips = report["clips"]
            clip_outputs = {clip["clip_id"]: self._clip_evidence(clip) for clip in clips}
            preview_error = report.get("preview_error")
            clips_skipped = report.get("clips_skipped") is True
            if (not isinstance(clips, list) or len(clip_outputs) != len(clips)
                    or (not clips and not clips_skipped and (not isinstance(preview_error, str)
                                                             or all(redlines[rule] == "PASS" for rule in ("R5", "R6"))))
                    or (clips and preview_error is not None)
                    or len({entry["path"] for entry in clip_outputs.values()}) != len(clips)
                    or outputs.keys() != report_paths.keys() | clip_outputs.keys()
                    or any(outputs[key] != entry for key, entry in clip_outputs.items())):
                raise ValueError("QC report clip evidence differs from the manifest.")
            self._verify_evidence(clip_outputs, {key: str(workspace / entry["path"]) for key, entry in clip_outputs.items()},
                                  "Clip", workspace)
            return manifest, report
        except Exception as error:
            raise QualityInspectionWorkflowError("artifact_conflict", str(error)) from error

    def _verify_evidence(self, evidence: dict, paths: dict[str, str], label: str, workspace: Path | None = None) -> None:
        if evidence.keys() != paths.keys():
            raise ValueError(f"{label} evidence does not contain the canonical artifact set.")
        for key, path in paths.items():
            entry = evidence[key]
            target = Path(path)
            recorded_path = str(target.relative_to(workspace)) if workspace is not None else path
            if (entry["path"] != recorded_path or target.resolve() != target
                    or type(entry["size_bytes"]) is not int or entry["size_bytes"] != self.artifacts.size(path)
                    or entry["sha256"] != self.artifacts.sha256(path)):
                raise ValueError(f"{label} evidence differs for {key}.")
