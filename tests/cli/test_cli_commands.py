import ast
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from cli.interfaces import cli
from cli.interfaces.formatting import format_result


REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
FORBIDDEN_IMPORTS = (
    "acquisition",
    "media_download",
    "transcription",
    "srt_processing",
    "translation",
    "subtitle_rendering",
    "quality_inspection",
    "orchestration.domain",
    "orchestration.application",
    "orchestration.infrastructure",
)
CLI_DEPENDENCIES = {"archive_core.domain", "cli.interfaces.formatting", "orchestration.interfaces"}


@pytest.fixture
def pipeline(monkeypatch):
    service = Mock()
    interfaces = cli.orchestration_interfaces
    monkeypatch.setattr(interfaces, "build_pipeline_handler", Mock(return_value=service))
    monkeypatch.setattr(interfaces, "load_latest_run_identity", Mock(return_value=None), raising=False)
    monkeypatch.setattr(interfaces, "PipelineCommand", SimpleNamespace)
    return service


def _invoke(subcommand, tmp_path, *options, locator="source"):
    return cli.main([
        subcommand,
        "--asset-id", "cnbc:2020:part2",
        "--output-root", str(tmp_path / "runs"),
        "--locator", locator,
        "--model-bundle", str(tmp_path),
        *options,
    ])


@pytest.mark.parametrize(("passed", "verdict", "exit_code"), [(True, "PASS", 0), (False, "FAIL", 3)])
def test_prepare_prints_qc_result(passed, verdict, exit_code, tmp_path, pipeline, capsys):
    report = tmp_path / "qc_report.html"
    pipeline.run_asset.return_value = {
        "status": "succeeded",
        "stages": [{
            "stage": "quality_inspection",
            "status": "succeeded",
            "hard_redline_passed": passed,
            "redlines": {"R1": verdict},
            "comparison_summary": {"status": "no_baseline"},
            "qc_report_html_path": str(report),
        }],
    }

    assert _invoke("prepare", tmp_path) == exit_code

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "prepare succeeded"
    assert f"Hard redlines: {verdict}" in lines
    assert f'Redlines: {{"R1": "{verdict}"}}' in lines
    assert 'Historical comparison: {"status": "no_baseline"}' in lines
    assert f"QC report: {report}" in lines
    assert ("Review the QC report to identify the failed redlines." in lines) is (not passed)


@pytest.mark.parametrize("report_key", ["qc_report_html_path", "qc_report_html", "qc_report.html", None])
def test_render_prints_upstream_block(report_key, tmp_path, pipeline, capsys):
    report = tmp_path / "qc_report.html"
    quality_plan = {
        "stage": "quality_inspection",
        "action": "blocked",
        "reason": "upstream quality inspection failed hard redlines",
        "evidence": {},
    }
    receipt = {"status": "blocked", "stages": [], "plan": {"stages": [quality_plan]}}
    if report_key == "qc_report_html_path":
        receipt[report_key] = str(report)
        quality_plan["evidence"]["qc_report_html"] = str(tmp_path / "planned-report.html")
    elif report_key is not None:
        quality_plan["evidence"][report_key] = str(report)
    pipeline.run_asset.return_value = receipt

    assert _invoke("render", tmp_path) == 3

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "render blocked"
    assert "  quality_inspection: blocked (upstream quality inspection failed hard redlines)" in lines
    assert "Run prepare to resolve the upstream block." in lines
    report_lines = [line for line in lines if line.startswith("QC report:")]
    assert report_lines == ([f"QC report: {report}"] if report_key else [])


def test_render_prints_video_r7_and_qc_report(tmp_path, pipeline, capsys):
    video = tmp_path / "rendered.mp4"
    report = tmp_path / "qc_report.html"
    pipeline.run_asset.return_value = {
        "status": "succeeded",
        "stages": [{
            "stage": "subtitle_rendering",
            "status": "succeeded",
            "video_path": str(video),
            "r7_status": "passed",
            "qc_report_html_path": str(report),
        }],
    }

    assert _invoke("render", tmp_path) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "render succeeded"
    assert f"Rendered video: {video}" in lines
    assert "R7: passed" in lines
    assert f"QC report: {report}" in lines


def test_verify_prints_conflict_reason(tmp_path, pipeline, monkeypatch, capsys):
    summary = SimpleNamespace(has_conflict=True, to_dict=lambda: {
        "has_conflict": True,
        "stages": [{"stage": "translation", "status": "conflict", "reason": "SHA-256 mismatch"}],
    })
    monkeypatch.setattr(
        cli.orchestration_interfaces, "inspect_workspace_stages", Mock(return_value=summary), raising=False,
    )

    assert _invoke("verify", tmp_path) == 1

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "verify conflict"
    assert "  translation: conflict (SHA-256 mismatch)" in lines
    pipeline.run_asset.assert_not_called()


def test_format_minimal_verify_summary():
    assert format_result({"subcommand": "verify", "status": "verified"}, json_output=False) == "verify verified"


def test_usage_error_includes_message_in_json(tmp_path, pipeline, capsys):
    assert _invoke("prepare", tmp_path, "--json", locator="  ") == 2

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["status"] == "error"
    assert payload["exit_code"] == 2
    assert "--locator" in payload["error"]
    assert payload["error"] in captured.err
    pipeline.run_asset.assert_not_called()


def test_python_module_rejects_invalid_asset_id(tmp_path):
    result = subprocess.run(
        [
            sys.executable, "-m", "cli", "prepare", "--asset-id", "invalid",
            "--locator", "source", "--output-root", str(tmp_path),
        ],
        cwd=REPO_ROOT,
        env=dict(os.environ, PYTHONPATH="src"),
        capture_output=True,
        text=True,
        timeout=15,
    )

    assert result.returncode == 2, result.stderr
    assert "--asset-id" in result.stderr
    assert "expected source:group:item" in result.stderr


def _import_targets(tree, path):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name, alias.name
        elif isinstance(node, ast.ImportFrom):
            package = ".".join(path.parts[:-node.level]) if node.level else ""
            module = ".".join(part for part in (package, node.module) if part)
            for alias in node.names:
                yield node.lineno, module, f"{module}.{alias.name}"


@pytest.mark.parametrize("source", sorted((SRC_ROOT / "cli").rglob("*.py")), ids=lambda source: source.name)
def test_cli_source_respects_boundaries(source):
    path = source.relative_to(SRC_ROOT)
    content = source.read_text(encoding="utf-8")
    tree = ast.parse(content, filename=str(path))

    for line, module, target in _import_targets(tree, path):
        location = f"{path}:{line}: {target}"
        imported = target.removeprefix("src.")
        assert not any(imported == root or imported.startswith(f"{root}.") for root in FORBIDDEN_IMPORTS), location
        is_stdlib = module.split(".", 1)[0] in sys.stdlib_module_names
        if path == Path("cli/interfaces/cli.py"):
            assert is_stdlib or module in CLI_DEPENDENCIES or target in CLI_DEPENDENCIES, location
        if path == Path("cli/interfaces/formatting.py"):
            assert is_stdlib, location

    for forbidden in ("qc_report.json", "pipeline_runs"):
        assert forbidden not in content, f"{path}: {forbidden}"


def test_review_subcommand_delegates_to_orchestration_interfaces(tmp_path, monkeypatch, capsys):
    fake_server = SimpleNamespace(url="http://127.0.0.1:9999", server_close=Mock(), serve_forever=Mock())
    builder = Mock(return_value=fake_server)
    monkeypatch.setattr(cli.orchestration_interfaces, "build_review_workbench", builder, raising=False)

    code = cli.main([
        "review",
        "--asset-id", "cnbc:2020:part2",
        "--output-root", str(tmp_path),
        "--port", "9999",
        "--check",
        "--json",
    ])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["subcommand"] == "review"
    assert payload["url"] == "http://127.0.0.1:9999"
    assert payload["status"] == "ready"
    fake_server.server_close.assert_called_once()
    fake_server.serve_forever.assert_not_called()
