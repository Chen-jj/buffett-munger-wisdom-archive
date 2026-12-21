import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from archive_core.domain import AssetId
from cli.interfaces import cli
from orchestration import interfaces as orchestration_interfaces


REPO_ROOT = Path(__file__).resolve().parents[2]
PREPARE_ACTIONS = (
    "acquisition",
    "media_download",
    "media_derivation",
    "transcription_fusion",
    "source_alignment",
    "source_chunking",
    "translation",
    "bilingual_postprocessing",
    "srt_export",
    "quality_inspection",
)


def test_project_metadata_supports_offline_editable_install(tmp_path):
    metadata = REPO_ROOT / "pyproject.toml"
    with metadata.open("rb") as source:
        project = tomllib.load(source)
    assert project["build-system"] == {
        "requires": ["setuptools"],
        "build-backend": "setuptools.build_meta",
    }
    assert project["project"]["name"] == "buffett-munger-wisdom-archive"
    assert project["project"]["version"] == "0.1.0"
    assert project["project"]["requires-python"] == ">=3.11"
    assert not project["project"].get("dependencies")
    assert project["tool"]["setuptools"]["packages"]["find"]["where"] == ["src"]

    # Setuptools can write egg-info during metadata preparation, even on a dry run.
    shutil.copy2(metadata, tmp_path)
    shutil.copytree(
        REPO_ROOT / "src",
        tmp_path / "src",
        ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"),
    )
    result = subprocess.run(
        [
            sys.executable, "-m", "pip", "--isolated", "--disable-pip-version-check",
            "install", "--no-index", "--no-deps", "--no-build-isolation", "--dry-run",
            "--editable", ".",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "buffett-munger-wisdom-archive-0.1.0" in result.stdout


def test_python_module_help():
    result = subprocess.run(
        [sys.executable, "-m", "cli", "--help"],
        cwd=REPO_ROOT,
        env=dict(os.environ, PYTHONPATH=str(REPO_ROOT / "src")),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert "{prepare,render,verify,review}" in result.stdout


def verification_summary(*stages, has_conflict=False):
    return SimpleNamespace(
        has_conflict=has_conflict,
        to_dict=lambda: {
            "has_conflict": has_conflict,
            "stages": list(stages),
            "qc_report_html_path": None,
        },
    )


@pytest.fixture
def pipeline(monkeypatch):
    service = Mock()
    service.plan_asset.return_value = SimpleNamespace(
        executable=True,
        to_dict=lambda: {"stages": []},
    )
    service.run_asset.return_value = {"status": "succeeded", "stages": []}
    build = Mock(return_value=service)
    load = Mock(return_value=None)
    inspect = Mock(return_value=verification_summary())
    monkeypatch.setattr(orchestration_interfaces, "build_pipeline_handler", build)
    monkeypatch.setattr(orchestration_interfaces, "load_latest_run_identity", load, raising=False)
    monkeypatch.setattr(orchestration_interfaces, "inspect_workspace_stages", inspect, raising=False)

    # Wave 3 adds quality_inspection to PipelineCommand's valid stages.
    command_type = orchestration_interfaces.PipelineCommand

    def pipeline_command(**fields):
        if fields["target_stage"] == "quality_inspection":
            fields.setdefault("start_stage", None)
            return SimpleNamespace(**fields)
        return command_type(**fields)

    monkeypatch.setattr(orchestration_interfaces, "PipelineCommand", Mock(side_effect=pipeline_command))
    return SimpleNamespace(service=service, build=build, load=load, inspect=inspect)


def invoke(command, *options, asset_id="cnbc:2020:part2", output_root="runs"):
    return cli.main([command, "--asset-id", asset_id, "--output-root", str(output_root), *options])


@pytest.mark.parametrize("raw", ["cnbc:2020:part2", "youtube::abc"])
def test_valid_asset_ids(raw, tmp_path, pipeline):
    assert invoke("render", "--locator", "source", "--dry-run", asset_id=raw, output_root=tmp_path) == 0
    command = pipeline.service.plan_asset.call_args.args[0]
    assert command.asset_id == AssetId(*raw.split(":"))
    assert command.source_asset_id == command.asset_id


@pytest.mark.parametrize("raw", ["cnbc:2020", "cnbc:2020:a:b", "bad/slash", "youtube::bad/slash"])
def test_invalid_asset_ids(raw, tmp_path, pipeline):
    assert invoke("render", "--locator", "source", "--dry-run", asset_id=raw, output_root=tmp_path) == 2
    pipeline.load.assert_not_called()
    pipeline.build.assert_not_called()


@pytest.mark.parametrize(
    ("command", "options"),
    [
        ("prepare", ["--dry-run"]),
        ("prepare", ["--locator", "  ", "--dry-run"]),
        ("prepare", ["--locator", "source", "--dry-run", "--video-cache", "cache", "--no-video-cache"]),
        ("render", ["--dry-run"]),
        ("render", ["--locator", "source", "--dry-run", "--video-cache", "cache"]),
        ("verify", ["--locator", "  "]),
        ("verify", ["--locator", "source", "--no-video-cache"]),
        ("render", ["--locator", "source", "--download-height", "0", "--dry-run"]),
        ("render", ["--locator", "source", "--download-height", "1.5", "--dry-run"]),
        ("verify", ["--locator", "source", "--config", "missing.yaml"]),
    ],
)
def test_invalid_arguments_do_not_execute(command, options, tmp_path, pipeline):
    assert invoke(command, *options, output_root=tmp_path) == 2
    pipeline.build.assert_not_called()
    pipeline.inspect.assert_not_called()


@pytest.mark.parametrize("disabled", [False, True])
def test_prepare_passes_video_cache_option_to_orchestration(disabled, tmp_path, monkeypatch, pipeline):
    monkeypatch.chdir(tmp_path)
    options = ["--no-video-cache"] if disabled else ["--video-cache", "custom-cache"]
    assert invoke("prepare", "--locator", "source", "--dry-run", *options) == 0
    command = pipeline.service.plan_asset.call_args.args[0]
    assert command.video_cache_dir == (None if disabled else str(tmp_path / "custom-cache"))
    assert command.disable_video_cache is disabled
    assert not (tmp_path / "custom-cache").exists()


@pytest.fixture
def identity(tmp_path, monkeypatch, pipeline):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "models").mkdir()
    restored = SimpleNamespace(
        source_asset_id=AssetId("cnbc", "2020", "full"),
        selection=orchestration_interfaces.MediaSelection(1000, 4000, (2,)),
        locator="recorded source",
        output_root="./runs",
        model_bundle_path="./models",
        download_height=720,
        start_stage="translation",
    )
    pipeline.load.return_value = restored
    return restored


@pytest.mark.parametrize("subcommand", ["render", "verify"])
def test_restores_derived_identity_without_start_stage(subcommand, tmp_path, pipeline, identity):
    options = ["--dry-run"] if subcommand == "render" else []
    config = tmp_path / "config.yaml"
    config.touch()
    assert invoke(subcommand, *options, "--config", "./config.yaml") == 0

    action = pipeline.service.plan_asset if subcommand == "render" else pipeline.inspect
    command = action.call_args.args[0]
    lookup_asset, lookup_root = pipeline.load.call_args.args
    assert lookup_asset == command.asset_id == AssetId("cnbc", "2020", "part2")
    assert Path(lookup_root) == Path(command.output_root) == tmp_path / "runs"
    assert command.source_asset_id == identity.source_asset_id
    assert command.selection == identity.selection
    assert command.locator == identity.locator
    assert Path(command.model_bundle_path) == tmp_path / "models"
    assert command.download_height == identity.download_height
    assert command.start_stage is None
    assert command.target_stage == "subtitle_rendering"
    assert command.allowed_actions == (("subtitle_rendering",) if subcommand == "render" else ())
    assert command.max_stage_executions == (1 if subcommand == "render" else 0)
    configured = pipeline.build if subcommand == "render" else pipeline.inspect
    assert Path(configured.call_args.kwargs["translation_config_path"]) == config
    pipeline.service.run_asset.assert_not_called()


def test_matching_explicit_identity_accepts_absolute_paths(tmp_path, pipeline, identity):
    assert invoke(
        "render", "--dry-run", "--locator", identity.locator, "--download-height", "720",
        "--model-bundle", str(tmp_path / "models"), output_root=tmp_path / "runs",
    ) == 0
    pipeline.service.plan_asset.assert_called_once()
    pipeline.build.assert_called_once_with(translation_config_path=None)


@pytest.mark.parametrize("subcommand", ["render", "verify"])
@pytest.mark.parametrize(
    "conflict",
    ["--locator", "--download-height", "--model-bundle", "--output-root"],
)
def test_explicit_identity_conflicts_stop_dispatch(subcommand, conflict, tmp_path, pipeline, identity):
    (tmp_path / "different-models").mkdir()
    values = {
        "--locator": "different source",
        "--download-height": "1080",
        "--model-bundle": "different-models",
        "--output-root": "different-runs",
    }
    options = [conflict, values[conflict]] if conflict != "--output-root" else []
    output_root = values[conflict] if conflict == "--output-root" else "runs"
    assert invoke(subcommand, *options, output_root=output_root) == 2
    pipeline.build.assert_not_called()
    pipeline.inspect.assert_not_called()


@pytest.fixture
def default_bundle(tmp_path, monkeypatch):
    fake_repo = tmp_path / "repo"
    monkeypatch.setattr(cli, "__file__", str(fake_repo / "src" / "cli" / "interfaces" / "cli.py"))
    return fake_repo / "output" / "models" / "stanza-en-1.11.0"


def test_prepare_prefers_explicit_bundle_to_repo_default(tmp_path, pipeline, default_bundle):
    default_bundle.mkdir(parents=True)
    explicit = tmp_path / "explicit-models"
    explicit.mkdir()
    assert invoke(
        "prepare", "--locator", "source", "--model-bundle", str(explicit), output_root=tmp_path,
    ) == 0
    command = pipeline.service.run_asset.call_args.args[0]
    assert command.model_bundle_path == str(explicit)
    assert command.target_stage == "quality_inspection"
    assert command.allowed_actions == PREPARE_ACTIONS
    assert command.max_stage_executions == 10
    pipeline.service.plan_asset.assert_not_called()


@pytest.mark.parametrize("recorded_model_exists", [True, False])
def test_render_prefers_existing_identity_model_then_repo_default(
    tmp_path, pipeline, identity, default_bundle, recorded_model_exists,
):
    default_bundle.mkdir(parents=True)
    if not recorded_model_exists:
        identity.model_bundle_path = "./missing-models"
    assert invoke("render") == 0
    expected = tmp_path / "models" if recorded_model_exists else default_bundle
    assert pipeline.service.run_asset.call_args.args[0].model_bundle_path == str(expected)


@pytest.mark.parametrize("subcommand", ["prepare", "render"])
def test_missing_bundle_fails_fast_only_for_execution(subcommand, tmp_path, pipeline, default_bundle):
    assert invoke(subcommand, "--locator", "source", output_root=tmp_path) == 2
    pipeline.build.assert_not_called()
    assert invoke(subcommand, "--locator", "source", "--dry-run", output_root=tmp_path) == 0
    assert pipeline.service.plan_asset.call_args.args[0].model_bundle_path is None
    pipeline.service.run_asset.assert_not_called()


@pytest.mark.parametrize("subcommand", ["prepare", "render"])
def test_explicit_bundle_must_be_a_directory(subcommand, tmp_path, pipeline, default_bundle):
    default_bundle.mkdir(parents=True)
    model_file = tmp_path / "not-a-directory"
    model_file.touch()
    assert invoke(
        subcommand, "--locator", "source", "--dry-run", "--model-bundle", str(model_file),
        output_root=tmp_path,
    ) == 2
    pipeline.build.assert_not_called()


@pytest.mark.parametrize("subcommand", ["prepare", "render"])
def test_blocked_dry_run_outputs_one_json_object(subcommand, tmp_path, pipeline, monkeypatch, capsys):
    plan = {"stages": [{"stage": "acquisition", "action": "blocked", "reason": "fixture"}]}
    pipeline.service.plan_asset.return_value = SimpleNamespace(executable=False, to_dict=lambda: plan)
    open_report = Mock()
    monkeypatch.setattr(cli.webbrowser, "open", open_report)
    assert invoke(subcommand, "--locator", "source", "--dry-run", "--open", "--json", output_root=tmp_path) == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["stages"] == plan["stages"]
    pipeline.service.run_asset.assert_not_called()
    open_report.assert_not_called()


@pytest.mark.parametrize(("passed", "expected_exit"), [(True, 0), (False, 3)])
def test_prepare_surfaces_qc_and_opens_existing_report(
    passed, expected_exit, tmp_path, pipeline, default_bundle, monkeypatch, capsys,
):
    default_bundle.mkdir(parents=True)
    report = tmp_path / "qc report.html"
    report.touch()
    stage = {
        "stage": "quality_inspection",
        "status": "succeeded",
        "hard_redline_passed": passed,
        "qc_report_html_path": str(report),
        "redlines": {"R1": "PASS" if passed else "FAIL"},
        "comparison_summary": {"status": "no_baseline"},
    }
    pipeline.service.run_asset.return_value["stages"] = [stage]
    open_report = Mock()
    monkeypatch.setattr(cli.webbrowser, "open", open_report)

    assert invoke("prepare", "--locator", "source", "--open", "--json", output_root=tmp_path) == expected_exit
    payload = json.loads(capsys.readouterr().out)
    for field in ("hard_redline_passed", "qc_report_html_path", "redlines", "comparison_summary"):
        assert payload[field] == stage[field]
    open_report.assert_called_once_with(report.as_uri())


@pytest.mark.parametrize(
    ("receipt", "expected_exit"),
    [
        ({"status": "blocked"}, 3),
        ({"status": "failed"}, 1),
        ({"status": "succeeded", "r7_passed": False}, 1),
        ({"status": "succeeded", "r7_status": "failed"}, 1),
        ({"status": "reused", "r7_passed": True, "r7_status": "passed"}, 0),
    ],
)
def test_render_maps_receipt_status_and_r7(receipt, expected_exit, tmp_path, pipeline, default_bundle):
    default_bundle.mkdir(parents=True)
    pipeline.service.run_asset.return_value = receipt
    assert invoke("render", "--locator", "source", output_root=tmp_path) == expected_exit
    pipeline.service.plan_asset.assert_not_called()


@pytest.mark.parametrize("report_exists", [False, True])
def test_render_open_failures_leave_exit_code_unchanged(
    report_exists, tmp_path, pipeline, default_bundle, monkeypatch, capsys,
):
    default_bundle.mkdir(parents=True)
    report = tmp_path / "qc_report.html"
    if report_exists:
        report.touch()
    pipeline.service.run_asset.return_value["stages"] = [{
        "stage": "subtitle_rendering",
        "status": "succeeded",
        "r7_status": "passed",
        "video_path": str(tmp_path / "rendered.mp4"),
        "qc_report_html_path": str(report),
    }]
    open_report = Mock(side_effect=OSError("browser unavailable"))
    monkeypatch.setattr(cli.webbrowser, "open", open_report)
    assert invoke("render", "--locator", "source", "--open", output_root=tmp_path) == 0
    captured = capsys.readouterr()
    assert "rendered.mp4" in captured.out
    if report_exists:
        open_report.assert_called_once_with(report.as_uri())
        assert "browser unavailable" in captured.err
    else:
        open_report.assert_not_called()


def test_asset_busy_returns_runtime_error(tmp_path, pipeline, default_bundle, monkeypatch, capsys):
    default_bundle.mkdir(parents=True)
    busy = type("AssetBusyError", (RuntimeError,), {})
    monkeypatch.setattr(orchestration_interfaces, "AssetBusyError", busy, raising=False)
    pipeline.service.run_asset.side_effect = busy("already locked")
    assert invoke("render", "--locator", "source", "--json", output_root=tmp_path) == 1
    captured = capsys.readouterr()
    assert "already locked" in captured.err
    assert json.loads(captured.out)["exit_code"] == 1


@pytest.mark.parametrize(("state", "expected_exit"), [("absent", 0), ("conflict", 1)])
def test_verify_reports_actual_stage_states(state, expected_exit, tmp_path, pipeline, capsys):
    pipeline.inspect.return_value = verification_summary(
        {"stage": "subtitle_rendering", "status": state, "reason": "fixture"},
        has_conflict=state == "conflict",
    )
    assert invoke("verify", "--locator", "source", "--json", output_root=tmp_path) == expected_exit
    payload = json.loads(capsys.readouterr().out)
    assert payload["stages"][0]["status"] == state
    assert payload["stages"][0]["reason"] == "fixture"
    pipeline.build.assert_not_called()


def test_verify_shows_next_step_after_prepare(tmp_path, pipeline, capsys):
    pipeline.inspect.return_value = verification_summary(
        {"stage": "quality_inspection", "status": "verified"},
        {"stage": "subtitle_rendering", "status": "absent"},
    )
    assert invoke("verify", "--locator", "source", output_root=tmp_path) == 0
    assert "Run render to continue." in capsys.readouterr().out


def test_prepare_parses_adr0044_arbiter_and_gate_flags(tmp_path, pipeline, default_bundle):
    default_bundle.mkdir(parents=True)
    assert invoke(
        "prepare",
        "--locator",
        "source",
        "--disable-fusion-arbiter",
        "--review-gate-mode",
        "auto",
        output_root=tmp_path,
    ) == 0
    command = pipeline.service.run_asset.call_args.args[0]
    assert command.disable_fusion_arbiter is True
    assert command.review_gate_mode == "auto"
