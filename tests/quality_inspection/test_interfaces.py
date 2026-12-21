from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
import json
import re
import subprocess

import pytest

from archive_core.application.workspace import build_asset_workspace
from archive_core.domain import AssetId
from quality_inspection.domain.models import PreflightCueMetric
from quality_inspection.infrastructure.local import LocalQualityArtifactStore
from quality_inspection.interfaces import (
    QualityInspectionCommand,
    QualityInspectionCommandHandler,
    QualityInspectionOutcome,
    QualityInspectionR7Command,
    build_quality_inspection_handler,
    refresh_quality_inspection_r7,
    verify_quality_inspection,
)
from tests.support.current_bilingual import alignment, populate_current_chain


class FilesystemCase:
    asset_id = "cnbc:2000:sample"

    def __init__(self, root, *, failing_rule=None, profile="default"):
        self.root = str(root.resolve())
        self.workspace = build_asset_workspace(AssetId(*self.asset_id.split(":")), self.root)
        self.store = LocalQualityArtifactStore()
        self.failing_rule = failing_rule
        self.profile = profile
        self.calls = []
        self.command = QualityInspectionCommand(self.asset_id, self.path("srt_processing_manifest.json"))
        self.put("video.mp4", b"source video fixture")
        self.put("source_alignment.json", alignment().to_dict())
        alignment_path = self.path("source_alignment.json")
        self.put("transcription_manifest.json", {
            "schema_version": "transcription.audio-vad-asr-cache.v1",
            "asset": {"source": "cnbc", "group": "2000", "item": "sample"},
            "workflow": {"status": "succeeded"},
            "records": {
                "source_alignment": {"path": alignment_path, "status": "succeeded",
                                     "size_bytes": self.store.size(alignment_path),
                                     "sha256": self.store.sha256(alignment_path)},
                "audio": {"provenance": {"video_sha256": self.store.sha256(self.path("video.mp4"))}},
            },
        })
        populate_current_chain(self)

    def path(self, filename):
        return str(self.workspace / filename)

    def put(self, filename, data):
        if self.failing_rule == "R4" and filename == "chinese.srt":
            data = data.split(b"\n\n", 1)[0] + b"\n"
        self.store.stage_bytes(self.path(filename), data if isinstance(data, bytes) else json.dumps(data).encode())

    def read(self, filename):
        return self.store.read_json(self.path(filename))

    def preflight(self, **kwargs):
        self.calls.append("preflight")
        assert kwargs == {"asset_id": self.asset_id, "srt_processing_manifest_path": self.command.srt_processing_manifest_path,
                          "output_root": self.root}
        r5_findings = ({"code": "missing_glyph", "cue_id": "c1"},) if self.failing_rule == "R5" else ()
        return SimpleNamespace(
            r5_passed=not r5_findings, r5_findings=r5_findings,
            r6_passed=True, r6_findings=(),
            cue_metrics=(
                PreflightCueMetric("c1", 100, 1216, 100, 1220, 1, 1, 120.0, 85.0, 40.0, True),
                PreflightCueMetric("c2", 1300, 2134, 1300, 2130, 1, 1, 100.0, 70.0, 40.0, True),
            ),
            profile_summary={"name": self.profile},
        )

    def render_clips(self, *, clips, clips_dir, **kwargs):
        self.calls.append("clips")
        results = []
        for clip in clips:
            path = str(Path(clips_dir) / clip.output_filename)
            self.store.stage_bytes(path, f"offline preview {clip.clip_id}".encode())
            results.append(SimpleNamespace(
                clip_id=clip.clip_id, start_ms=clip.start_ms, end_ms=clip.end_ms, output_path=path,
                duration_ms=clip.end_ms - clip.start_ms, size_bytes=self.store.size(path), sha256=self.store.sha256(path),
            ))
        return tuple(results)

    def handler(self):
        return build_quality_inspection_handler(
            output_root=self.root, render_preflight=self.preflight, clip_renderer=self.render_clips,
        )


def _file_state(path):
    stat = path.stat()
    return stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size


def _tree_state(root):
    return {path.relative_to(root): _file_state(path) for path in (root, *root.rglob("*"))}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def reject_subprocess(*args, **kwargs):
        pytest.fail("Offline QC invoked a subprocess")

    monkeypatch.setattr(subprocess, "Popen", reject_subprocess)


@pytest.fixture
def case(tmp_path):
    return FilesystemCase(tmp_path / "output")


def _assert_publication(case, outcome):
    assert isinstance(outcome, QualityInspectionOutcome)
    assert outcome.status == "succeeded"
    assert outcome.error_category is None and outcome.error_message is None
    assert outcome.qc_report_json_path == case.path("qc/qc_report.json")
    assert outcome.qc_report_html_path == case.path("qc/qc_report.html")
    assert outcome.manifest_path == case.path("quality_inspection_manifest.json")
    assert outcome.clips_dir == case.path("qc/clips")
    report = case.store.read_json(outcome.qc_report_json_path)
    manifest = case.store.read_json(outcome.manifest_path)
    html = Path(outcome.qc_report_html_path).read_text(encoding="utf-8")
    clips = sorted(Path(outcome.clips_dir).glob("clip_*.mp4"))
    assert clips and len(clips) == outcome.clip_count == len(report["clips"])
    assert outcome.finding_count == len(report["findings"])
    for field in ("hard_redline_passed", "redlines", "r7_status", "comparison_summary"):
        assert report[field] == manifest[field] == getattr(outcome, field)
    assert manifest["execution"]["writes"] == outcome.writes
    return report, manifest, html, clips


def test_full_public_run_and_static_reuse(case, monkeypatch):
    handler = case.handler()
    assert isinstance(handler, QualityInspectionCommandHandler)
    outcome = handler.handle(case.command)
    _, _, html, clips = _assert_publication(case, outcome)
    assert outcome.hard_redline_passed is True
    assert outcome.redlines == {
        **dict.fromkeys(("R1", "R2", "R3", "R4", "R5", "R6", "R8", "R9", "R10", "R11", "R12", "R13"), "PASS"),
        "R7": "NOT_RUN",
    }
    assert outcome.r7_status == "not_run" and outcome.writes == outcome.clip_count + 3

    assert not re.search(r"(?:https?:)?//", html)
    sources = re.findall(r'<video\b[^>]*\bsrc="([^"]+)"', html)
    assert all(not urlsplit(source).scheme and not source.startswith("/") for source in sources)
    assert sorted(Path(outcome.qc_report_html_path).parent / source for source in sources) == clips

    def reject_write(*args, **kwargs):
        pytest.fail("Static QC verification attempted a write")

    for method in ("create_staging", "stage_bytes", "publish"):
        monkeypatch.setattr(LocalQualityArtifactStore, method, reject_write)
    before = _tree_state(case.workspace)
    reused = replace(outcome, status="reused", writes=0)
    assert verify_quality_inspection(case.command, output_root=case.root) == reused
    assert handler.verify(case.command) == reused
    assert case.calls == ["preflight", "clips"]
    assert _tree_state(case.workspace) == before


@pytest.mark.parametrize(("rule", "code"), [("R4", "cue_count_mismatch"), ("R5", "missing_glyph")])
def test_failed_hard_redline_still_publishes_all_artifacts(tmp_path, rule, code):
    case = FilesystemCase(tmp_path / "output", failing_rule=rule)
    outcome = case.handler().handle(case.command)
    report, _, html, _ = _assert_publication(case, outcome)
    assert outcome.hard_redline_passed is False and outcome.redlines[rule] == "FAIL"
    assert outcome.writes == outcome.clip_count + 3
    assert any(finding["rule_id"] == rule and finding["code"] == code for finding in report["findings"])
    assert f"{rule} FAIL" in html


def test_refresh_r7_republishes_reports_without_rendering_and_remains_verifiable(case):
    initial = case.handler().handle(case.command)
    _, manifest, _, clips = _assert_publication(case, initial)
    clip_state = {path: (_file_state(path), path.read_bytes()) for path in clips}
    case.put("video_中文字幕.mp4", b"rendered full video fixture")
    command = QualityInspectionR7Command(case.asset_id, case.command.srt_processing_manifest_path,
                                         case.path("video_中文字幕.mp4"))

    for passed in (True, False, True):
        status = "passed" if passed else "failed"
        redline = "PASS" if passed else "FAIL"

        def audit(*, source_video_path, rendered_video_path):
            case.calls.append("audit")
            assert source_video_path == case.path("video.mp4")
            assert rendered_video_path == command.rendered_video_path
            return SimpleNamespace(
                r7_passed=passed, r7_status=status, color_range="tv", pixel_format="yuv420p",
                audio_hash_match=passed, audio_duration_match=True, source_audio_sha256="a" * 64,
                rendered_audio_sha256=("a" if passed else "b") * 64, rendered_video_path=rendered_video_path,
                findings=() if passed else ({"code": "audio_hash_mismatch"},),
            )

        refreshed = refresh_quality_inspection_r7(command, output_root=case.root, media_auditor=audit)
        report, refreshed_manifest, html, refreshed_clips = _assert_publication(case, refreshed)
        assert refreshed.r7_status == status and refreshed.redlines["R7"] == redline
        assert refreshed.hard_redline_passed is passed and refreshed.writes == 3
        assert report["r7_audit"]["audio_hash_match"] is passed
        assert [row["code"] for row in report["findings"] if row["rule_id"] == "R7"] == (
            [] if passed else ["audio_hash_mismatch"]
        )
        assert f"R7 {redline}" in html
        assert refreshed_manifest["rendered_video_path"] == command.rendered_video_path
        assert refreshed_manifest["inputs"] == manifest["inputs"]
        assert {path: (_file_state(path), path.read_bytes()) for path in refreshed_clips} == clip_state
        before_verify = _tree_state(case.workspace)
        assert verify_quality_inspection(case.command, output_root=case.root) == replace(refreshed, status="reused", writes=0)
        assert _tree_state(case.workspace) == before_verify

    assert case.calls == ["preflight", "clips", "audit", "audit", "audit"]


def test_sibling_run_history_comparison_is_read_only(tmp_path):
    output = tmp_path / "output"
    history_root = output / "run-previous"
    previous = FilesystemCase(history_root, profile="old")
    previous_outcome = previous.handler().handle(previous.command)
    previous_report, _, _, _ = _assert_publication(previous, previous_outcome)
    before = _tree_state(history_root)

    current = FilesystemCase(output / "run-current", profile="current")
    outcome = current.handler().handle(current.command)
    _, _, html, _ = _assert_publication(current, outcome)

    label = f"run-previous/{previous.workspace.name}"
    comparison = outcome.comparison_summary
    assert comparison["baseline"] == {"run_label": label, "workspace_path": str(previous.workspace),
                                       "completed_at": previous_report["completed_at"]}
    assert comparison["kpi_deltas"]["cue_count"] == 0
    assert comparison["baseline_distributions"] == previous_report["distributions"]
    assert comparison["fingerprint_diffs"]["render_profile_summary"] == {
        "baseline": {"name": "old"}, "current": {"name": "current"},
    }
    assert f'<option value="0" selected>{label}' in html
    assert _tree_state(history_root) == before


def test_static_verify_rejects_same_size_clip_tampering(case):
    outcome = case.handler().handle(case.command)
    _, _, _, clips = _assert_publication(case, outcome)
    original = clips[0].read_bytes()
    clips[0].write_bytes(bytes([original[0] ^ 1]) + original[1:])
    before = _tree_state(case.workspace)

    failed = verify_quality_inspection(case.command, output_root=case.root)

    assert failed == QualityInspectionOutcome(
        status="failed", qc_report_json_path=None, qc_report_html_path=None, manifest_path=None, clips_dir=None,
        hard_redline_passed=False, redlines={}, r7_status="not_run", comparison_summary=None,
        clip_count=0, finding_count=0, writes=0, error_category="artifact_conflict", error_message=failed.error_message,
    )
    assert failed.error_message
    assert _tree_state(case.workspace) == before


def test_unconfigured_ports_become_failed_outcomes(case):
    handler = build_quality_inspection_handler(output_root=case.root, render_preflight=case.preflight)
    with pytest.raises(ValueError, match="QualityInspectionCommand"):
        handler.handle(object())
    handle_failure = handler.handle(case.command)
    assert (handle_failure.status, handle_failure.error_category, handle_failure.error_message) == (
        "failed", "clip_render_failed", "port not configured",
    )

    published = case.handler().handle(case.command)
    assert published.status == "succeeded"
    command = QualityInspectionR7Command(case.asset_id, case.command.srt_processing_manifest_path,
                                         case.path("video_中文字幕.mp4"))
    before = _tree_state(case.workspace)
    refresh_failure = refresh_quality_inspection_r7(command, output_root=case.root)
    assert (refresh_failure.status, refresh_failure.error_category, refresh_failure.error_message) == (
        "failed", "r7_audit_failed", "port not configured",
    )
    assert _tree_state(case.workspace) == before
