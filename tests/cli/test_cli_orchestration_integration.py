"""Offline CLI handoff through real orchestration, QC reports, and asset locks."""

from contextlib import contextmanager
from dataclasses import replace
import fcntl
import json
from pathlib import Path

import pytest

from archive_core.application import build_asset_workspace
from archive_core.domain import AssetId
from cli.interfaces import cli
from orchestration.interfaces import MediaSelection, STAGES, load_latest_run_identity
from tests.orchestration.unit.test_qc_orchestration import workspace_case


@pytest.fixture
def cli_workspace(workspace_case, tmp_path):
    case, service, command = workspace_case
    model_bundle = tmp_path / "model-bundle"
    model_bundle.mkdir()
    return case, service, replace(command, model_bundle_path=str(model_bundle), download_height=720)


def _invoke(capsys, command, subcommand, expected_exit, *options):
    exit_code = cli.main([
        subcommand, "--asset-id", command.asset_id.value, "--output-root", command.output_root,
        "--json", *options,
    ])
    captured = capsys.readouterr()
    assert exit_code == expected_exit, captured.err or captured.out
    payload = json.loads(captured.out)
    assert payload["exit_code"] == expected_exit
    return payload


def _prepare(capsys, command, expected_exit=0):
    return _invoke(
        capsys, command, "prepare", expected_exit, "--locator", command.locator,
        "--model-bundle", command.model_bundle_path, "--download-height", str(command.download_height),
    )


@contextmanager
def _hold_asset_lock(workspace):
    with (workspace / ".pipeline.lock").open("r+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _snapshot(workspace, *, include_receipts=True):
    return {
        path.relative_to(workspace): (path.stat().st_mtime_ns, path.read_bytes() if path.is_file() else None)
        for path in workspace.rglob("*")
        if include_receipts or "pipeline_runs" not in path.relative_to(workspace).parts
    }


@pytest.mark.parametrize("passed", [True, False], ids=["pass", "fail"])
def test_prepare_publishes_qc_and_releases_lock(cli_workspace, capsys, passed):
    case, _, command = cli_workspace
    if not passed:
        case.r5_findings = ({"code": "missing_glyph", "reason": "Required glyph is missing."},)

    prepared = _prepare(capsys, command, 0 if passed else 3)

    html = Path(case.path("qc/qc_report.html"))
    report = json.loads(Path(case.path("qc/qc_report.json")).read_bytes())
    assert html.is_file()
    assert prepared["status"] == "succeeded"
    assert prepared["qc_report_html_path"] == str(html)
    assert prepared["hard_redline_passed"] is report["hard_redline_passed"] is passed
    redlines = dict.fromkeys(("R1", "R2", "R3", "R4", "R5", "R6", "R8", "R9", "R10", "R11", "R12", "R13"), "PASS")
    redlines.update(R5="PASS" if passed else "FAIL", R7="NOT_RUN")
    assert prepared["redlines"] == report["redlines"] == redlines
    assert case.calls == ["preflight", "clips"]

    # An independent descriptor can take the kernel lock after CLI prepare returns.
    with _hold_asset_lock(case.workspace):
        pass

    if not passed:
        before = _snapshot(case.workspace)
        case.calls.clear()
        blocked = _invoke(capsys, command, "render", 3)
        assert blocked["status"] == "blocked"
        assert blocked["qc_report_html_path"] == str(html)
        render_plan = blocked["plan"]["stages"][-1]
        assert (render_plan["stage"], render_plan["action"]) == ("subtitle_rendering", "blocked")
        assert str(html) in render_plan["reason"]
        assert blocked["receipt_writes"] == 0
        assert case.calls == []
        assert _snapshot(case.workspace) == before


@pytest.mark.parametrize("derived", [False, True], ids=["direct", "derived"])
def test_render_restores_identity_refreshes_r7_and_reuses(cli_workspace, capsys, derived):
    case, service, command = cli_workspace
    if derived:
        # The CLI cannot author a MediaSelection or a partial run. Create that receipt via orchestration.
        command = replace(command, source_asset_id=AssetId("cnbc", "2000", "full-source"),
                          selection=MediaSelection(1000, 4500, (1, 2)), start_stage="translation")
        prepared = service.run_asset(replace(command, target_stage="quality_inspection",
                                             allowed_actions=("quality_inspection",), max_stage_executions=1))
        assert prepared["input_identity"]["start_stage"] == "translation"
    else:
        prepared = _prepare(capsys, command)
    assert prepared["status"] == "succeeded", prepared
    assert prepared["hard_redline_passed"] is True
    latest = load_latest_run_identity(command.asset_id, command.output_root)
    assert latest.run_id == prepared["run_id"]
    assert latest.source_asset_id == command.source_asset_id
    assert latest.selection == command.selection
    html = Path(prepared["qc_report_html_path"])
    before_html = html.read_bytes()
    report = Path(case.path("qc/qc_report.json"))
    assert json.loads(report.read_bytes())["r7_status"] == "not_run"
    case.calls.clear()

    # Everything except the asset and output root must come from the saved identity.
    rendered = _invoke(capsys, command, "render", 0)

    identity = replace(command, start_stage=None).input_identity()
    assert rendered["input_identity"] == identity
    stages = [stage for stage in STAGES if derived or stage != "media_derivation"]
    expected = [(stage, "verify_reuse", "reused") for stage in stages[:-1]]
    expected.append(("subtitle_rendering", "execute", "succeeded"))
    assert [(stage["stage"], stage["action"], stage["status"]) for stage in rendered["stages"]] == expected
    for stage in rendered["stages"][:-1]:
        assert stage.get("writes", 0) == 0
        assert stage["observed_artifacts_changed"] == []
    assert case.calls == ["render", "audit"]
    assert rendered["status"] == "succeeded"
    assert rendered["rendered_video_path"] == case.path("video_中文字幕.mp4")
    assert Path(rendered["rendered_video_path"]).is_file()
    assert rendered["r7_passed"] is True
    assert rendered["r7_status"] == json.loads(report.read_bytes())["r7_status"] == "passed"
    assert rendered["redlines"]["R7"] == "PASS"
    assert rendered["qc_report_html_path"] == str(html)
    assert html.read_bytes() != before_html
    if derived:
        source_workspace = build_asset_workspace(command.source_asset_id, command.output_root)
        with _hold_asset_lock(source_workspace):
            pass

    case.calls.clear()
    before_verify = _snapshot(case.workspace)
    verified = _invoke(capsys, command, "verify", 0)
    assert [(stage["stage"], stage["status"]) for stage in verified["stages"]] == [
        (stage, "verified") for stage in stages
    ]
    assert verified["rendered_video_path"] == rendered["rendered_video_path"]
    assert verified["redlines"]["R7"] == "PASS"
    assert _snapshot(case.workspace) == before_verify
    assert case.calls == []

    before_reuse = _snapshot(case.workspace, include_receipts=False)
    reused = _invoke(capsys, command, "render", 0)
    assert reused["status"] == "reused"
    assert reused["r7_status"] == "passed"
    assert reused["rendered_video_path"] == rendered["rendered_video_path"]
    assert reused["writes"] == 0 and reused["observed_artifacts_changed"] == []
    assert [(stage["stage"], stage["action"], stage["status"]) for stage in reused["stages"]] == [
        (stage, "verify_reuse", "reused") for stage in stages
    ]
    assert case.calls == []
    assert _snapshot(case.workspace, include_receipts=False) == before_reuse


def test_verify_prepared_workspace_is_read_only_and_detects_corruption(cli_workspace, capsys):
    case, _, command = cli_workspace
    prepared = _prepare(capsys, command)
    case.calls.clear()

    with _hold_asset_lock(case.workspace):
        before = _snapshot(case.workspace)
        verified = _invoke(capsys, command, "verify", 0)
        assert verified["has_conflict"] is False
        assert verified["qc_report_html_path"] == prepared["qc_report_html_path"]
        states = {stage["stage"]: stage["status"] for stage in verified["stages"]}
        assert states["quality_inspection"] == "verified"
        assert states["subtitle_rendering"] == "absent"
        assert _snapshot(case.workspace) == before

        html = Path(prepared["qc_report_html_path"])
        original = html.read_bytes()
        html.write_bytes(b"!" + original[1:])
        before = _snapshot(case.workspace)
        conflicted = _invoke(capsys, command, "verify", 1)
        assert conflicted["has_conflict"] is True
        states = {stage["stage"]: stage["status"] for stage in conflicted["stages"]}
        assert states["quality_inspection"] == "conflict"
        assert states["subtitle_rendering"] == "absent"
        assert _snapshot(case.workspace) == before
    assert case.calls == []


def test_render_reports_real_asset_lock_contention(cli_workspace, capsys):
    case, _, command = cli_workspace
    _prepare(capsys, command)
    case.calls.clear()

    with _hold_asset_lock(case.workspace):
        before = _snapshot(case.workspace)
        busy = _invoke(capsys, command, "render", 1)
        assert busy["status"] == "error"
        assert busy["error"] == "asset lock is busy: asset_busy"
        assert _snapshot(case.workspace) == before
    assert case.calls == []
