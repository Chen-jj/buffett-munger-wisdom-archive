"""QC orchestration with real workspace evidence and fake media operations."""

from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import os

import pytest

from archive_core.application import build_asset_workspace, build_pipeline_run_path
from archive_core.domain import AssetId
from infrastructure.infrastructure.artifacts import evidence, read_json, write_json
from orchestration.domain.models import MediaSelection, PipelineCommand, RunIdentity, STAGES, StageInspection
from orchestration.infrastructure import composition
from orchestration.infrastructure.local import load_latest_run_identity_from_store
from tests.quality_inspection.test_workflow import WorkflowCase


@pytest.fixture
def workspace_case(tmp_path, monkeypatch):
    case = WorkflowCase(tmp_path)
    for filename, payload in case.store.files.items():
        path = Path(filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)

    real_inspect = composition.ProductionStage.inspect
    real_run = composition.ProductionStage.run
    upstream = STAGES[:STAGES.index("quality_inspection")]

    def inspect(stage, command):
        if stage.name in upstream:
            return StageInspection("verified", {stage.name: "upstream-evidence"})
        return real_inspect(stage, command)

    def run(stage, command):
        if stage.name in upstream:
            return {"status": "reused", "writes": 0, "observed_artifacts_changed": []}
        return real_run(stage, command)

    def render_clips(*, clips, clips_dir, process_runner, **kwargs):
        case.calls.append("clips")
        results = []
        for spec in clips:
            assert isinstance(spec, composition.PreviewClipSpec)
            path = Path(clips_dir) / spec.output_filename
            process_runner(["ffmpeg", "-c:v", "libx264", str(path)])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"preview")
            artifact = evidence(path)
            results.append(SimpleNamespace(clip_id=spec.clip_id, start_ms=spec.start_ms, end_ms=spec.end_ms,
                                           output_path=str(path), duration_ms=spec.end_ms - spec.start_ms,
                                           size_bytes=path.stat().st_size, sha256=artifact.sha256))
        return tuple(results)

    video = case.workspace / "video_中文字幕.mp4"
    render_manifest = case.workspace / "subtitle_rendering_manifest.json"

    def render(command):
        if render_manifest.exists():
            return {"status": "reused", "writes": 0}
        case.calls.append("render")
        video.write_bytes(b"rendered media")
        write_json(render_manifest, {"inputs": {}, "outputs": {
            "video": {"path": video.name, "sha256": evidence(video).sha256},
        }})
        return {"status": "succeeded", "writes": 2, "video_path": str(video)}

    def verify_render(command, *, output_root, config_path):
        assert config_path is None
        assert read_json(render_manifest)["outputs"]["video"]["sha256"] == evidence(video).sha256
        return SimpleNamespace(status="reused", video_path=str(video))

    monkeypatch.setattr(composition.ProductionStage, "inspect", inspect)
    monkeypatch.setattr(composition.ProductionStage, "run", run)
    monkeypatch.setattr(composition, "run_process", lambda argv, **kwargs: None)
    def preflight(*, config_path, **kwargs):
        assert config_path is None
        return case.preflight(**kwargs)

    monkeypatch.setattr(composition, "inspect_render_preflight", preflight)
    monkeypatch.setattr(composition, "render_preview_clips", render_clips)
    monkeypatch.setattr(composition, "audit_rendered_media", case.audit)
    monkeypatch.setattr(composition, "build_subtitle_rendering_handler", lambda **kwargs: SimpleNamespace(handle=render))
    monkeypatch.setattr(composition, "verify_subtitle_rendering", verify_render)
    asset = AssetId(*case.asset_id.split(":"))
    command = PipelineCommand(asset, asset, "fixture:qc", case.root)
    return case, composition.build_pipeline_handler(), command


def test_qc_stage_order():
    assert STAGES == (
        "acquisition", "media_download", "media_derivation",
        "transcription_fusion", "source_alignment", "source_chunking",
        "translation", "bilingual_postprocessing", "srt_export",
        "quality_inspection", "subtitle_rendering",
    )


@pytest.mark.parametrize("passed", [True, False])
def test_qc_handoff_verifies_report_even_when_render_is_blocked(workspace_case, passed):
    case, service, command = workspace_case
    if not passed:
        case.r5_findings = ({"code": "missing_glyph", "reason": "Required glyph is missing."},)
    prepare = replace(command, target_stage="quality_inspection", allowed_actions=("quality_inspection",),
                      max_stage_executions=1)
    receipt = service.run_asset(prepare)
    assert receipt["status"] == "succeeded"
    assert receipt["hard_redline_passed"] is passed
    assert receipt["qc_report_html_path"] == case.path("qc/qc_report.html")
    assert receipt["redlines"]["R5"] == ("PASS" if passed else "FAIL")
    assert receipt["comparison_summary"] == receipt["stages"][-1]["comparison_summary"]
    assert receipt["stages"][-1]["counts"]["qc_clip_encoding_calls"] == 1
    assert "render" not in case.calls

    case.calls.clear()
    before = composition._stage_snapshot(case.workspace)
    summary = composition.inspect_workspace_stages_impl(command)
    assert [entry.stage for entry in summary.stages] == [name for name in STAGES if name != "media_derivation"]
    assert summary.to_dict()["stages"][-2]["status"] == "verified"
    assert summary.stages[-1].status == "absent"
    assert summary.hard_redline_passed is passed
    assert summary.qc_report_html_path == receipt["qc_report_html_path"]
    assert summary.redlines == receipt["redlines"] and summary.comparison_summary == receipt["comparison_summary"]
    assert not summary.has_conflict
    assert composition._stage_snapshot(case.workspace) == before
    assert case.calls == []

    render = replace(command, allowed_actions=("subtitle_rendering",), max_stage_executions=1)
    qc_plan, render_plan = service.plan_asset(render).stages[-2:]
    assert qc_plan.action == "verify_reuse"
    if passed:
        assert render_plan.action == "execute"
    else:
        assert render_plan.action == "blocked"
        assert receipt["qc_report_html_path"] in render_plan.reason
        blocked = service.run_asset(render)
        assert blocked["status"] == "blocked" and blocked["receipt_writes"] == 0
        assert "render" not in case.calls
    reused = service.run_asset(replace(prepare, allowed_actions=(), max_stage_executions=0))
    assert reused["status"] == "reused" and reused["hard_redline_passed"] is passed


def test_fresh_qc_failure_blocks_render_in_same_run(workspace_case):
    case, service, command = workspace_case
    case.r5_findings = ({"code": "missing_glyph", "reason": "Required glyph is missing."},)
    command = replace(command, allowed_actions=("quality_inspection", "subtitle_rendering"), max_stage_executions=2)
    assert service.plan_asset(command).executable
    receipt = service.run_asset(command)
    assert receipt["status"] == "blocked"
    assert receipt["hard_redline_passed"] is False
    assert [entry["status"] for entry in receipt["stages"][-2:]] == ["succeeded", "blocked"]
    assert "render" not in case.calls
    assert service.store.read_run(command, receipt["run_id"])["status"] == "blocked"


def test_post_lock_replan_returns_blocked_for_new_failed_qc(workspace_case, monkeypatch):
    case, service, command = workspace_case
    case.r5_findings = ({"code": "missing_glyph", "reason": "Required glyph is missing."},)
    command = replace(command, allowed_actions=("quality_inspection", "subtitle_rendering"), max_stage_executions=2)
    plan = service.plan_asset(command)
    assert plan.executable

    @contextmanager
    def acquire_after_qc(command):
        assert service.stages["quality_inspection"].run(command)["hard_redline_passed"] is False
        yield

    monkeypatch.setattr(service.lock, "acquire", acquire_after_qc)
    receipt = service.run_asset(command, expected_plan_sha256=plan.sha256)
    assert receipt["status"] == "blocked" and receipt["receipt_writes"] == 0
    assert receipt["plan"]["stages"][-1]["action"] == "blocked"
    assert "render" not in case.calls


@pytest.mark.parametrize("passed", [True, False])
def test_post_render_r7_refresh_and_full_run_reuse(workspace_case, passed):
    case, service, command = workspace_case
    case.audit_passed = passed
    prepare = replace(command, target_stage="quality_inspection", allowed_actions=("quality_inspection",),
                      max_stage_executions=1)
    prepared = service.run_asset(prepare)
    qc_entry = prepared["stages"][-1]
    report_paths = (qc_entry["qc_report_json_path"], qc_entry["qc_report_html_path"], qc_entry["manifest_path"])
    original = {path: evidence(path).sha256 for path in report_paths}
    case.calls.clear()

    render = replace(command, allowed_actions=("subtitle_rendering",), max_stage_executions=1)
    receipt = service.run_asset(render)
    assert case.calls == ["render", "audit"]
    assert receipt["r7_passed"] is passed
    assert receipt["r7_status"] == ("passed" if passed else "failed")
    assert receipt["redlines"]["R7"] == ("PASS" if passed else "FAIL")
    assert receipt["hard_redline_passed"] is passed
    assert receipt["rendered_video_path"] == case.path("video_中文字幕.mp4")
    assert receipt["status"] == ("succeeded" if passed else "failed")
    if not passed:
        assert receipt["error_category"] == "r7_audit_failed"
    assert receipt["writes"] == 3
    assert set(receipt["observed_artifacts_changed"]) == set(report_paths)
    assert all(evidence(path).sha256 != original[path] for path in report_paths)
    assert read_json(report_paths[0])["r7_status"] == read_json(report_paths[2])["r7_status"] == receipt["r7_status"]
    assert receipt["final_bindings"]["quality_inspection"] == dict(service.stages["quality_inspection"].inspect(command).evidence)
    assert service.store.read_run(render, receipt["run_id"]) == receipt
    summary = composition.inspect_workspace_stages_impl(command)
    assert [entry.status for entry in summary.stages[-2:]] == ["verified", "verified"]
    assert summary.rendered_video_path == receipt["rendered_video_path"]
    assert summary.hard_redline_passed is passed
    assert service.verify_run(prepare).stages[-1].action == "verify_reuse"

    case.calls.clear()
    before_reuse = composition._stage_snapshot(case.workspace)
    if passed:
        reused = service.run_asset(command)
        assert reused["status"] == "reused"
        assert reused["r7_passed"] is True and reused["r7_status"] == "passed"
        assert reused["rendered_video_path"] == receipt["rendered_video_path"]
        assert reused["redlines"] == receipt["redlines"]
        assert reused["writes"] == 0 and reused["observed_artifacts_changed"] == []
        for entry in reused["stages"]:
            assert entry["writes"] == 0 and entry["observed_artifacts_changed"] == []
        qc_counts = reused["stages"][-2]["counts"]
        assert qc_counts == {"qc_clip_encoding_calls": 0, "artifact_files_changed": 0}
    else:
        assert service.run_asset(command)["status"] == "blocked"
        existing_audit = service.stages["quality_inspection"].refresh_r7(
            command, rendered_video_path=receipt["rendered_video_path"], render_status="reused",
        )
        assert existing_audit["r7_status"] == "failed" and existing_audit["r7_passed"] is False
        assert existing_audit["writes"] == 0
    assert case.calls == []
    assert composition._stage_snapshot(case.workspace) == before_reuse


def test_interrupted_r7_can_retry_using_verified_render(workspace_case, monkeypatch):
    case, service, command = workspace_case
    initial = replace(command, allowed_actions=("quality_inspection", "subtitle_rendering"), max_stage_executions=2)

    def interrupted_audit(**kwargs):
        raise RuntimeError("audit interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(composition, "audit_rendered_media", interrupted_audit)
        failed = service.run_asset(initial)
    assert failed["status"] == "failed" and failed["error_category"] == "r7_audit_failed"
    assert "audit interrupted" in failed["error_message"]
    assert read_json(case.path("quality_inspection_manifest.json"))["r7_status"] == "not_run"

    case.calls.clear()
    retried = service.run_asset(command)
    assert retried["status"] == "succeeded" and retried["r7_status"] == "passed"
    assert retried["stages"][-1]["status"] == "reused"
    assert case.calls == ["audit"]


@pytest.mark.parametrize("partial", ["qc/qc_report.json", "qc/qc_report.html", "qc/clips/nested/orphan.mp4"])
def test_workspace_inspection_detects_partial_qc_without_creating_receipts(tmp_path, partial):
    asset = AssetId("test", "group", "asset")
    command = PipelineCommand(asset, asset, "fixture:qc", str(tmp_path))
    workspace = build_asset_workspace(asset, tmp_path)
    path = workspace / partial
    path.parent.mkdir(parents=True)
    path.write_bytes(b"partial")
    summary = composition.inspect_workspace_stages_impl(command)
    assert summary.has_conflict and summary.hard_redline_passed is None
    assert [entry.status for entry in summary.stages[-3:]] == ["absent", "conflict", "absent"]
    assert not (workspace / "pipeline_runs").exists() and not (workspace / ".pipeline.lock").exists()


def test_latest_run_identity_uses_successful_receipts_and_orders_ties(tmp_path):
    asset = AssetId("test", "group", "derived")
    source = AssetId("test", "group", "source")
    selection = MediaSelection(100, 3500, (1, 2))
    command = PipelineCommand(asset, source, "fixture:qc", str(tmp_path), selection=selection,
                              model_bundle_path="model/bundle", download_height=720, start_stage="translation")
    assert load_latest_run_identity_from_store(asset, tmp_path) is None

    def put(run_id, *, status="succeeded", mtime=100, **overrides):
        path = build_pipeline_run_path(asset, tmp_path, run_id) / "run.json"
        write_json(path, {"schema_version": "pipeline.run.v1", "asset_id": asset.value, "run_id": run_id,
                          "status": status, "input_identity": command.input_identity(), **overrides})
        os.utime(path, ns=(mtime, mtime))
        return path

    put("20261210T011000-z", mtime=400)
    put("20261211T011000-z", mtime=100)
    put("20261211T011000-a", mtime=200)
    latest = "20261211T011000-b"
    good_receipt = put(latest, mtime=200, status="reused")
    put("20261212T011000-a", status="failed")
    put("20261212T011000-b", status="running")
    put("20261212T011000-c").write_text("not JSON")
    put("20261212T011000-d", schema_version="pipeline.run.v2")
    put("20261212T011000-e", asset_id=source.value)
    put("20261212T011000-f", input_identity={**command.input_identity(), "selection": {"start_ms": 100}})
    runs = good_receipt.parent.parent
    (runs / "20261212T011000-g").symlink_to(good_receipt.parent, target_is_directory=True)
    (runs / "20261212T011000-h").write_bytes(b"not a run directory")
    file_symlink = runs / "20261212T011000-i" / "run.json"
    file_symlink.parent.mkdir()
    file_symlink.symlink_to(good_receipt)

    identity = load_latest_run_identity_from_store(asset, tmp_path)
    assert identity == RunIdentity(asset, source, command.locator, str(tmp_path), selection,
                                   command.model_bundle_path, command.download_height, latest, "reused")
    assert not hasattr(identity, "start_stage")


def test_sha256_bound_review_decisions_waiver_unblocks_r8_render_gate(workspace_case):
    import json as _json
    from hashlib import sha256 as _sha256
    from archive_core.interfaces.review import ReviewCardDecisionDTO, ReviewDecisionsDTO

    case, service, command = workspace_case
    # Inject an R8 lowercase untranslated ASCII word into final_bilingual_draft and re-sign.
    draft = read_json(case.workspace / "final_bilingual_draft.json")
    draft["cues"][0]["chinese_text"] = "我们warns同意"
    write_json(case.workspace / "final_bilingual_draft.json", draft)
    for track in ("chinese", "bilingual"):
        p = case.workspace / f"{track}.srt"
        p.write_text(p.read_text(encoding="utf-8").replace("我们 同意。", "我们warns同意"), encoding="utf-8")
    # Refresh manifest hashes in workspace on disk.
    for filename in ("bilingual_postprocessing_manifest.json", "srt_processing_manifest.json"):
        m = read_json(case.workspace / filename)
        for group in (m["inputs"], m["outputs"]):
            for item in group.values():
                item.update(evidence(item["path"]).to_dict())
        write_json(case.workspace / filename, m)

    prepare = replace(command, target_stage="quality_inspection", allowed_actions=("quality_inspection",), max_stage_executions=1)
    prepared = service.run_asset(prepare)
    assert prepared["hard_redline_passed"] is False
    assert prepared["redlines"]["R8"] == "FAIL"

    render = replace(command, allowed_actions=("subtitle_rendering",), max_stage_executions=1)
    assert service.plan_asset(render).stages[-1].action == "blocked"

    # Write a STALE review_decisions.json (wrong qc_report_sha256) -> MUST stay blocked!
    draft_sha = evidence(case.workspace / "final_bilingual_draft.json").sha256
    report_sha = evidence(case.workspace / "qc/qc_report.json").sha256
    stale = ReviewDecisionsDTO(
        asset_id=case.asset_id, qc_report_sha256="0" * 64, final_bilingual_draft_sha256=draft_sha,
        decisions=(ReviewCardDecisionDTO("must_001", "must_review", ("c1",), "waive", rule_ids=("R8",)),),
    )
    write_json(case.workspace / "review_decisions.json", stale.to_dict())
    assert service.plan_asset(render).stages[-1].action == "blocked"

    # Bind exact qc_report_sha256 -> pure waive unblocks render gate with zero re-export!
    bound = ReviewDecisionsDTO(
        asset_id=case.asset_id, qc_report_sha256=report_sha, final_bilingual_draft_sha256=draft_sha,
        decisions=(ReviewCardDecisionDTO("must_001", "must_review", ("c1",), "waive", rule_ids=("R8",)),),
    )
    write_json(case.workspace / "review_decisions.json", bound.to_dict())
    plan = service.plan_asset(render)
    assert plan.stages[-1].action == "execute"
