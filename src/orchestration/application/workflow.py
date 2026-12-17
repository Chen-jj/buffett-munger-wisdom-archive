"""Synchronous orchestration through stage/store/lock ports, with no business imports."""

from typing import Protocol

from archive_core.domain import ArtifactType, canonical_filename
from orchestration.domain.models import PipelineCommand, PipelinePlan, STAGES, StageInspection, StagePlan


_QC_SUMMARY_FIELDS = ("hard_redline_passed", "qc_report_html_path", "redlines", "comparison_summary")


class StagePort(Protocol):
    def inspect(self, command: PipelineCommand) -> StageInspection: ...
    def run(self, command: PipelineCommand) -> dict: ...


class RunStore(Protocol):
    def create_run(self, command: PipelineCommand, plan: PipelinePlan) -> dict: ...
    def save_run(self, command: PipelineCommand, receipt: dict) -> None: ...
    def read_run(self, command: PipelineCommand, run_id: str) -> dict: ...


class AssetLock(Protocol):
    def acquire(self, command: PipelineCommand): ...


class PipelineService:
    def __init__(self, *, stages: dict[str, StagePort], store: RunStore, lock: AssetLock):
        if set(stages) != set(STAGES):
            raise ValueError("composition must explicitly provide every production stage")
        self.stages, self.store, self.lock = stages, store, lock

    def plan_asset(self, command: PipelineCommand) -> PipelinePlan:
        plan, _ = self._plan_asset(command)
        return plan

    def _plan_asset(self, command: PipelineCommand):
        plans = []
        qc_summary = {}
        blocked = False
        gate_blocked_reason = ""
        execution_count = 0
        first = STAGES.index(command.start_stage) if command.start_stage is not None else 0
        for name in STAGES[first:STAGES.index(command.target_stage) + 1]:
            if name == "media_derivation" and command.selection is None:
                continue
            inspection = self.stages[name].inspect(command)
            if name == "quality_inspection":
                qc_summary = inspection.summary
            if blocked:
                action, reason = "blocked", gate_blocked_reason or "upstream stage is blocked"
            elif inspection.status == "verified":
                action, reason = "verify_reuse", "current stage evidence verified"
                if not inspection.gate_passed:
                    blocked = True
                    gate_blocked_reason = inspection.gate_reason or f"{name} hard redline failed"
            elif inspection.status == "conflict":
                action, reason = "blocked", inspection.reason
            elif name not in command.allowed_actions:
                action, reason = "blocked", "stage execution is not authorized"
            elif execution_count >= command.max_stage_executions:
                action, reason = "blocked", "stage execution budget exhausted"
            else:
                action, reason = "execute", "missing current stage evidence; authorized execution"
                if inspection.reason:
                    reason = f"{reason}; {inspection.reason}"
                execution_count += 1
            blocked = blocked or action == "blocked"
            plans.append(StagePlan(name, action, reason, inspection.evidence))
        return PipelinePlan(command, tuple(plans)), qc_summary

    @staticmethod
    def _blocked_receipt(plan, qc_summary):
        return {"schema_version": "pipeline.run.v1", "asset_id": plan.command.asset_id.value,
                "status": "blocked", "plan": plan.to_dict(), "stages": [], "receipt_writes": 0,
                **{key: qc_summary[key] for key in _QC_SUMMARY_FIELDS if key in qc_summary}}

    def verify_run(self, command: PipelineCommand) -> PipelinePlan:
        # No run record is created, no lock file is touched and no stage is executed.
        from dataclasses import replace
        return self.plan_asset(replace(command, allowed_actions=(), max_stage_executions=0))

    def resume_asset(self, command: PipelineCommand, *, expected_plan_sha256=None):
        if command.resume_run_id is None:
            raise ValueError("resume requires a previous run ID")
        previous = self.store.read_run(command, command.resume_run_id)
        if previous.get("input_identity") != command.input_identity():
            raise ValueError("resume source, workspace or selection identity mismatch")
        return self.run_asset(command, expected_plan_sha256=expected_plan_sha256)

    def run_asset(self, command: PipelineCommand, *, expected_plan_sha256=None):
        initial, qc_summary = self._plan_asset(command)
        if not initial.executable:
            return self._blocked_receipt(initial, qc_summary)
        with self.lock.acquire(command):
            plan, qc_summary = self._plan_asset(command)
            if not plan.executable:
                return self._blocked_receipt(plan, qc_summary)
            if expected_plan_sha256 is not None and plan.sha256 != expected_plan_sha256:
                raise ValueError("pipeline plan is stale; replan before execution")
            receipt = self.store.create_run(command, plan)
            gate_blocked_reason = ""
            for stage in plan.stages:
                if gate_blocked_reason:
                    receipt["stages"].append({"stage": stage.stage, "action": "blocked", "status": "blocked",
                                              "reason": gate_blocked_reason})
                    receipt["status"] = "blocked"
                    continue
                entry = {"stage": stage.stage, "action": stage.action, "status": "running"}
                receipt["stages"].append(entry)
                self.store.save_run(command, receipt)
                try:
                    current = self.stages[stage.stage].inspect(command)
                    if stage.action == "verify_reuse" and (current.status != "verified" or dict(current.evidence) != dict(stage.evidence)):
                        raise ValueError("stage inputs changed after planning")
                    outcome = self.stages[stage.stage].run(command)
                    if outcome.get("status") not in {"succeeded", "reused"}:
                        raise ValueError(f"stage failed: {outcome.get('error_category', outcome.get('status'))}")
                    verified = self.stages[stage.stage].inspect(command)
                    if verified.status != "verified":
                        raise ValueError("stage did not publish verifiable current evidence")
                    entry.update(outcome)
                    entry["evidence"] = dict(verified.evidence)
                    if stage.stage == "quality_inspection":
                        for key in _QC_SUMMARY_FIELDS:
                            receipt[key] = entry.get(key)
                    if not verified.gate_passed:
                        gate_blocked_reason = verified.gate_reason or f"{stage.stage} hard redline failed"
                except Exception as error:
                    entry.update(status="failed", error_category=type(error).__name__, error_message=str(error)[:1000])
                    receipt["status"] = "failed"
                    self.store.save_run(command, receipt)
                    return receipt
                self.store.save_run(command, receipt)
            receipt["final_bindings"] = {stage["stage"]: stage["evidence"] for stage in receipt["stages"] if "evidence" in stage}
            if receipt["status"] != "blocked":
                receipt["status"] = "reused" if all(stage["status"] == "reused" for stage in receipt["stages"]) else "succeeded"
                render_entry = next((stage for stage in receipt["stages"] if stage["stage"] == "subtitle_rendering"), None)
                if render_entry is not None and hasattr(self.stages["quality_inspection"], "refresh_r7"):
                    self._refresh_r7(command, receipt, render_entry)
            self.store.save_run(command, receipt)
            return receipt

    def _refresh_r7(self, command, receipt, render_entry):
        qc_stage = self.stages["quality_inspection"]
        try:
            rendered_filename = canonical_filename(ArtifactType.RENDERED_VIDEO)
            rendered_video_path = render_entry.get("video_path") or next((
                path for path in receipt["final_bindings"]["subtitle_rendering"]
                if path.rsplit("/", 1)[-1] == rendered_filename
            ), None)
            if not rendered_video_path:
                raise ValueError("subtitle rendering did not expose a rendered video path")
            result = qc_stage.refresh_r7(command, rendered_video_path=rendered_video_path,
                                         render_status=render_entry["status"])
            if result.get("status") == "failed":
                raise ValueError(result.get("error_message") or "quality inspection R7 refresh failed")
            for key in ("r7_passed", "r7_status", "redlines", "hard_redline_passed", "qc_report_html_path",
                        "rendered_video_path", "writes", "observed_artifacts_changed"):
                if key in result:
                    receipt[key] = result[key]
            if result.get("status") != "reused":
                verified = qc_stage.inspect(command)
                if verified.status != "verified":
                    raise ValueError(verified.reason or "R7 refresh did not publish verifiable QC evidence")
                receipt["final_bindings"]["quality_inspection"] = dict(verified.evidence)
                if result.get("writes"):
                    receipt["status"] = "succeeded"
            if result.get("r7_passed") is False:
                receipt.update(status="failed", error_category="r7_audit_failed",
                               error_message=result.get("error_message") or "R7 rendered media audit failed")
        except Exception as error:
            receipt.update(status="failed", error_category="r7_audit_failed", error_message=str(error)[:1000])
