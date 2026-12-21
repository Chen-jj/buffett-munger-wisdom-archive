"""Frozen Contract B for the public orchestration facade."""

from dataclasses import replace
import json
import os

import pytest

from archive_core.application import build_asset_workspace
from archive_core.domain import AssetId
from orchestration import interfaces
from orchestration.infrastructure import composition
from orchestration.infrastructure.local import LocalAssetLock, LocalRunStore
from tests.orchestration.unit.test_qc_orchestration import workspace_case


def test_contract_b_public_exports():
    exports = {
        "STAGES", "MediaSelection", "PipelineCommand", "PipelinePlan", "StagePlan", "StageInspection",
        "AssetBusyError", "build_pipeline_handler", "RunIdentity", "StageVerificationEntry",
        "WorkspaceVerificationSummary", "load_latest_run_identity", "inspect_workspace_stages",
        "build_review_workbench",
    }
    assert set(interfaces.__all__) == exports
    assert all(hasattr(interfaces, name) for name in exports)


def test_load_latest_run_identity_without_workspace_or_run_directory(tmp_path):
    asset = AssetId("test", "group", "asset")
    workspace = build_asset_workspace(asset, tmp_path)
    assert interfaces.load_latest_run_identity(asset, tmp_path) is None
    assert not workspace.exists()

    workspace.mkdir()
    assert interfaces.load_latest_run_identity(asset, tmp_path) is None
    assert not (workspace / "pipeline_runs").exists()


@pytest.mark.parametrize("latest_status", ["succeeded", "reused"])
def test_load_latest_run_identity_filters_and_orders_receipts(tmp_path, latest_status):
    asset = AssetId("test", "group", "derived")
    source = AssetId("test", "group", "source")
    selection = interfaces.MediaSelection(100, 3500, (1, 2))
    command = interfaces.PipelineCommand(
        asset, source, "fixture:source", str(tmp_path), selection,
        model_bundle_path="models/chunker", download_height=720, start_stage="translation",
    )
    identity = command.input_identity()
    assert identity["start_stage"] == "translation"
    runs = build_asset_workspace(asset, tmp_path) / "pipeline_runs"

    def put(directory, *, status="succeeded", receipt_asset=asset, mtime_ns=1_000_000_000):
        directory.mkdir(parents=True)
        path = directory / "run.json"
        path.write_text(json.dumps({
            "schema_version": "pipeline.run.v1", "run_id": directory.name, "status": status,
            "asset_id": receipt_asset.value, "input_identity": identity,
        }), encoding="utf-8")
        os.utime(path, ns=(mtime_ns, mtime_ns))
        return path

    latest = "20261211T011000-a"
    put(runs / latest, status=latest_status, mtime_ns=1_000_000_200)
    # Compare receipt mtimes within the same timestamp, even when the suffix sorts later.
    other_status = "reused" if latest_status == "succeeded" else "succeeded"
    put(runs / "20261211T011000-z", status=other_status, mtime_ns=1_000_000_100)
    # A newer mtime cannot outweigh an older run timestamp.
    put(runs / "20261210T011000-z", mtime_ns=2_000_000_000)
    put(runs / "20261212T011000-a", status="running")
    put(runs / "20261212T011000-b", status="failed")
    put(runs / "20261212T011000-c", receipt_asset=source)
    put(runs / "20261212T011000-d").write_text("{invalid JSON", encoding="utf-8")
    linked = tmp_path / "linked_runs" / "20261212T011000-e"
    put(linked)
    (runs / linked.name).symlink_to(linked, target_is_directory=True)

    restored = interfaces.load_latest_run_identity(asset, tmp_path)

    assert restored == interfaces.RunIdentity(
        asset, source, command.locator, str(tmp_path), selection,
        command.model_bundle_path, command.download_height, latest, latest_status,
    )
    assert isinstance(restored.selection, interfaces.MediaSelection)
    assert not hasattr(restored, "start_stage")


def _unexpected_side_effect(*args, **kwargs):
    pytest.fail("read-only orchestration attempted to lock, write a receipt, or execute a stage")


@pytest.mark.parametrize("root_exists", [False, True], ids=["absent-root", "empty-root"])
def test_inspect_empty_workspace_is_read_only(tmp_path, monkeypatch, root_exists):
    output_root = tmp_path / "output"
    if root_exists:
        output_root.mkdir()
    asset = AssetId("test", "group", "derived")
    source = AssetId("test", "group", "source")
    command = interfaces.PipelineCommand(
        asset, source, "fixture:source", str(output_root), interfaces.MediaSelection(100, 3500, (1,)),
        allowed_actions=interfaces.STAGES, max_stage_executions=len(interfaces.STAGES),
    )
    monkeypatch.setattr(LocalAssetLock, "acquire", _unexpected_side_effect)
    monkeypatch.setattr(LocalRunStore, "create_run", _unexpected_side_effect)
    monkeypatch.setattr(composition.ProductionStage, "run", _unexpected_side_effect)

    summary = interfaces.inspect_workspace_stages(command)

    assert summary == interfaces.WorkspaceVerificationSummary(
        asset_id=asset.value,
        stages=tuple(interfaces.StageVerificationEntry(stage, "absent") for stage in interfaces.STAGES),
        has_conflict=False, hard_redline_passed=None, qc_report_html_path=None, redlines=None,
        comparison_summary=None, rendered_video_path=None,
    )
    for workspace_asset in (asset, source):
        workspace = build_asset_workspace(workspace_asset, output_root)
        assert not (workspace / ".pipeline.lock").exists()
        assert not (workspace / "pipeline_runs").exists()
    assert output_root.exists() is root_exists
    if root_exists:
        assert list(output_root.iterdir()) == []


def _prepare(service, command):
    receipt = service.run_asset(replace(
        command, target_stage="quality_inspection", allowed_actions=("quality_inspection",),
        max_stage_executions=1,
    ))
    assert receipt["status"] == "succeeded", receipt
    return receipt


@pytest.mark.parametrize("passed", [True, False], ids=["pass", "fail"])
def test_inspect_prepared_workspace_exposes_qc_report(workspace_case, passed):
    case, _, command = workspace_case
    if not passed:
        case.r5_findings = ({"code": "missing_glyph", "reason": "Required glyph is missing."},)
    prepared = _prepare(interfaces.build_pipeline_handler(), command)
    case.calls.clear()

    summary = interfaces.inspect_workspace_stages(command)

    statuses = {entry.stage: entry.status for entry in summary.stages}
    assert statuses["quality_inspection"] == "verified"
    assert statuses["subtitle_rendering"] == "absent"
    assert summary.has_conflict is False
    assert summary.hard_redline_passed is passed
    assert summary.qc_report_html_path == case.path("qc/qc_report.html")
    assert summary.redlines == prepared["redlines"]
    assert summary.redlines["R5"] == ("PASS" if passed else "FAIL")
    assert summary.comparison_summary == prepared["comparison_summary"]
    assert summary.comparison_summary is not None
    assert summary.rendered_video_path is None
    assert case.calls == []


def test_inspect_upstream_conflict_preserves_downstream_states(monkeypatch, request):
    real_inspect = composition.ProductionStage.inspect
    case, _, command = request.getfixturevalue("workspace_case")
    _prepare(interfaces.build_pipeline_handler(), command)
    fixture_inspect = composition.ProductionStage.inspect

    # Use the real acquisition verifier to detect a partial output outside QC's evidence.
    def inspect(stage, command):
        if stage.name == "acquisition":
            return real_inspect(stage, command)
        return fixture_inspect(stage, command)

    monkeypatch.setattr(composition.ProductionStage, "inspect", inspect)
    (case.workspace / "meta.json").write_text("{}", encoding="utf-8")

    summary = interfaces.inspect_workspace_stages(command)

    entries = {entry.stage: entry for entry in summary.stages}
    assert entries["acquisition"].status == "conflict"
    assert entries["quality_inspection"].status == "verified"
    assert entries["subtitle_rendering"].status == "absent"
    assert summary.has_conflict is True
    assert summary.hard_redline_passed is True
    assert summary.qc_report_html_path == case.path("qc/qc_report.html")


def test_inspect_rendered_workspace_exposes_video_and_r7(workspace_case):
    case, _, command = workspace_case
    service = interfaces.build_pipeline_handler()
    _prepare(service, command)
    render = replace(command, allowed_actions=("subtitle_rendering",), max_stage_executions=1)
    rendered = service.run_asset(render)
    assert rendered["status"] == "succeeded", rendered
    assert rendered["r7_passed"] is True

    summary = interfaces.inspect_workspace_stages(command)

    statuses = {entry.stage: entry.status for entry in summary.stages}
    assert statuses["quality_inspection"] == "verified"
    assert statuses["subtitle_rendering"] == "verified"
    assert summary.has_conflict is False
    assert summary.hard_redline_passed is True
    assert summary.rendered_video_path == case.path("video_中文字幕.mp4")
    assert summary.redlines["R7"] == "PASS"


def test_blocked_render_receipt_exposes_verified_qc_failure(workspace_case, monkeypatch):
    case, _, command = workspace_case
    service = interfaces.build_pipeline_handler()
    case.r5_findings = ({"code": "missing_glyph", "reason": "Required glyph is missing."},)
    prepared = _prepare(service, command)
    render = replace(command, target_stage="subtitle_rendering", allowed_actions=("subtitle_rendering",),
                     max_stage_executions=1)
    assert service.plan_asset(render).stages[-2].action == "verify_reuse"
    monkeypatch.setattr(service.lock, "acquire", _unexpected_side_effect)
    monkeypatch.setattr(service.store, "create_run", _unexpected_side_effect)
    monkeypatch.setattr(composition.ProductionStage, "run", _unexpected_side_effect)

    blocked = service.run_asset(render)

    assert blocked["status"] == "blocked"
    assert blocked["receipt_writes"] == 0
    assert blocked["hard_redline_passed"] is False
    assert blocked["qc_report_html_path"] == case.path("qc/qc_report.html")
    assert blocked["redlines"] == prepared["redlines"]
    assert blocked["redlines"]["R5"] == "FAIL"
