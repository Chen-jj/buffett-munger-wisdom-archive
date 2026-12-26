from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from archive_core.application.workspace import build_asset_workspace
from archive_core.domain import AssetId
from quality_inspection.application.inputs import parse_srt_bytes
from quality_inspection.application.workflow import (
    QualityInspectionWorkflow,
    QualityInspectionWorkflowError,
)
from quality_inspection.domain.models import HistorySnapshot, PreflightCueMetric, SrtCueRecord
from tests.support.current_bilingual import alignment, populate_current_chain


COMPLETED_AT = "2026-12-12T01:02:03Z"
PASS_REDLINES = {
    **dict.fromkeys(("R1", "R2", "R3", "R4", "R5", "R6", "R8", "R9", "R10", "R11", "R12", "R13"), "PASS"),
    "R7": "NOT_RUN",
}
STAGE_MANIFESTS = (
    "source_chunking_manifest.json", "translation_manifest.json",
    "bilingual_postprocessing_manifest.json", "srt_processing_manifest.json",
)


class MemoryStore:
    def __init__(self):
        self.files = {}
        self.directories = set()
        self.mutations = []

    def exists(self, path):
        path = str(path)
        return path in self.files or path in self.directories or any(
            Path(path) in Path(filename).parents for filename in self.files
        )

    def read_bytes(self, path):
        return self.files[str(path)]

    def read_json(self, path):
        return json.loads(self.read_bytes(path))

    def size(self, path):
        return len(self.read_bytes(path))

    def sha256(self, path):
        return sha256(self.read_bytes(path)).hexdigest()

    def plan_staging(self, workspace):
        return str(Path(workspace) / f".qc-staging-{len(self.directories)}")

    def create_staging(self, staging_dir):
        path = str(staging_dir)
        assert not self.exists(path)
        self.directories.add(path)
        self.mutations.append(("create_staging", path))

    def stage_bytes(self, path, data):
        path = str(path)
        assert not self.exists(path)
        self.files[path] = data
        self.mutations.append(("stage_bytes", path))

    def publish(self, staged_path, final_path, *, overwrite=False):
        path = str(final_path)
        if self.exists(path) and not overwrite:
            raise FileExistsError(path)
        self.files[path] = self.files.pop(str(staged_path))
        self.mutations.append(("publish", path))


class WorkflowCase:
    asset_id = "cnbc:2000:sample"

    def __init__(self, tmp_path, *, grouped=False):
        self.root = str(tmp_path / "output")
        self.workspace = build_asset_workspace(AssetId(*self.asset_id.split(":")), self.root)
        self.store = MemoryStore()
        self.calls = []
        self.profile_summary = {}
        self.r5_findings = ()
        self.cue_metrics = (
            PreflightCueMetric("c1", 100, 1216, 100, 1220, 1, 1, 120.0, 85.0, 40.0, True),
            PreflightCueMetric("c2", 1300, 2134, 1300, 2130, 1, 1, 100.0, 70.0, 40.0, True),
        )
        self.audit_passed = True
        self.bad_clip_hash = False
        self.put("video.mp4", b"source media")
        self.put("source_alignment.json", alignment(grouped=grouped).to_dict())
        self.put("transcription_manifest.json", {
            "schema_version": "transcription.audio-vad-asr-cache.v1",
            "asset": {"source": "cnbc", "group": "2000", "item": "sample"},
            "workflow": {"status": "succeeded"},
            "records": {
                "source_alignment": {**self.evidence("source_alignment.json"), "status": "succeeded"},
                "audio": {"provenance": {"video_sha256": self.evidence("video.mp4")["sha256"]}},
            },
        })
        populate_current_chain(self, grouped=grouped)
        for filename, identity in zip(STAGE_MANIFESTS, (
            {"policy": {"version": "chunk.v15"}}, {"prompt_version": "prompt.v4"},
            {"version": "postprocessing.v4"},
        )):
            self.put(filename, {**self.read(filename), "identity": identity})
        self.resign_chain()
        self.arguments = {
            "asset_id": self.asset_id,
            "srt_processing_manifest_path": self.path("srt_processing_manifest.json"),
        }
        self.workflow = QualityInspectionWorkflow(
            artifacts=self.store, clock=self, history_scanner=self, html_renderer=self,
            render_preflight=self.preflight, clip_renderer=self.render_clips,
            media_auditor=self.audit, output_root=self.root,
        )

    def path(self, filename):
        return str(self.workspace / filename)

    def put(self, filename, data):
        self.store.files[self.path(filename)] = data if isinstance(data, bytes) else json.dumps(
            data, ensure_ascii=False, sort_keys=True,
        ).encode("utf-8")

    def read(self, filename):
        return self.store.read_json(self.path(filename))

    def evidence(self, filename):
        path = self.path(filename)
        return {"path": path, "size_bytes": self.store.size(path), "sha256": self.store.sha256(path)}

    def resign_chain(self):
        """Give deliberately defective fixture contents a consistent upstream evidence chain."""
        transcription = self.read("transcription_manifest.json")
        transcription["records"]["source_alignment"].update(self.evidence("source_alignment.json"))
        self.put("transcription_manifest.json", transcription)
        for filename, dependencies in (
            ("source_chunks.json", ("source_alignment",)),
            ("translation_result.json", ("source_alignment", "source_chunks")),
            ("final_bilingual_draft.json", ("source_alignment", "source_chunks", "translation_result")),
        ):
            payload = self.read(filename)
            for name in dependencies:
                payload[f"{name}_sha256"] = self.evidence(name + ".json")["sha256"]
            self.put(filename, payload)
        for filename in STAGE_MANIFESTS:
            manifest = self.read(filename)
            for evidence in (*manifest["inputs"].values(), *manifest["outputs"].values()):
                evidence.update(self.evidence(Path(evidence["path"]).name))
            self.put(filename, manifest)

    def now_utc(self):
        self.calls.append("clock")
        return COMPLETED_AT

    def scan(self, asset_id, output_root, current_workspace):
        self.calls.append("history")
        assert (asset_id, output_root, str(current_workspace)) == (self.asset_id, self.root, str(self.workspace))
        return (HistorySnapshot("baseline", self.root + "/sample_previous", "2026-12-01T00:00:00Z",
                                {"chunking_version": "chunk.v14"}, {"cue_count": 1}, {}),)

    def render(self, report_data):
        self.calls.append("html")
        status = "PASS" if report_data["hard_redline_passed"] else "FAIL"
        return f'<!doctype html><html><p>{status} R7={report_data["r7_status"]}</p></html>'

    def preflight(self, **kwargs):
        self.calls.append("preflight")
        assert kwargs == {**self.arguments, "output_root": self.root}
        return SimpleNamespace(
            r5_passed=not self.r5_findings, r5_findings=self.r5_findings,
            r6_passed=all(metric.within_safe_area for metric in self.cue_metrics), r6_findings=(),
            cue_metrics=tuple(SimpleNamespace(**vars(metric)) for metric in self.cue_metrics),
            profile_summary=self.profile_summary,
        )

    def render_clips(self, *, asset_id, srt_processing_manifest_path, clips, clips_dir, output_root):
        self.calls.append("clips")
        assert asset_id == self.asset_id and output_root == self.root
        assert srt_processing_manifest_path == self.arguments["srt_processing_manifest_path"]
        assert Path(clips_dir) != self.workspace / "qc" / "clips"
        assert isinstance(clips, tuple)
        results = []
        for clip in clips:
            path = str(Path(clips_dir) / clip.output_filename)
            self.store.stage_bytes(path, f"mock preview {clip.clip_id}".encode())
            results.append(SimpleNamespace(
                clip_id=clip.clip_id, start_ms=clip.start_ms, end_ms=clip.end_ms, output_path=path,
                duration_ms=clip.end_ms - clip.start_ms, size_bytes=self.store.size(path),
                sha256="f" * 64 if self.bad_clip_hash else self.store.sha256(path),
            ))
        return tuple(results)

    def audit(self, *, source_video_path, rendered_video_path):
        self.calls.append("audit")
        assert str(source_video_path) == self.path("video.mp4")
        assert str(rendered_video_path) == self.path("video_中文字幕.mp4")
        return SimpleNamespace(
            r7_passed=self.audit_passed, r7_status="passed" if self.audit_passed else "failed",
            findings=() if self.audit_passed else ({
                "code": "audio_hash_mismatch", "diagnostic": "Rendered audio differs from source.",
            },),
            color_range="tv", pixel_format="yuv420p", audio_hash_match=self.audit_passed,
            audio_duration_match=True, source_audio_sha256="a" * 64,
            rendered_audio_sha256=("a" if self.audit_passed else "b") * 64,
            rendered_video_path=rendered_video_path,
        )

    def execute(self, **kwargs):
        return self.workflow.execute(**self.arguments, **kwargs)

    def verify(self):
        return self.workflow.verify(**self.arguments)

    def refresh_r7(self):
        return self.workflow.refresh_r7(**self.arguments, rendered_video_path=self.path("video_中文字幕.mp4"))


@pytest.fixture
def case(tmp_path):
    return WorkflowCase(tmp_path)


def assert_published(case, result, *, redlines=PASS_REDLINES, r7_status="not_run"):
    assert result.qc_report_json_path == case.path("qc/qc_report.json")
    assert result.qc_report_html_path == case.path("qc/qc_report.html")
    assert result.manifest_path == case.path("quality_inspection_manifest.json")
    assert result.clips_dir == case.path("qc/clips")
    report = case.store.read_json(result.qc_report_json_path)
    manifest = case.store.read_json(result.manifest_path)
    assert report["schema_version"] == "quality_inspection.report.v2"
    assert manifest["schema_version"] == "quality_inspection.manifest.v1"
    assert manifest["stage"] == "quality_inspection"
    assert manifest["status"] == "succeeded"
    assert manifest["qc_report_html_path"] in (result.qc_report_html_path, "qc/qc_report.html")
    for payload in (report, manifest):
        assert payload["asset_id"] == case.asset_id
        assert payload["completed_at"] == COMPLETED_AT
        assert payload["hard_redline_passed"] is ("FAIL" not in redlines.values())
        assert payload["redlines"] == redlines
        assert payload["r7_status"] == r7_status
        assert payload["comparison_summary"] == result.comparison_summary
    assert result.hard_redline_passed is report["hard_redline_passed"]
    assert result.redlines == redlines and result.r7_status == r7_status
    assert result.finding_count == len(report["findings"])
    assert result.clip_count == len(report["clips"]) == 1
    [clip] = report["clips"]
    assert (clip["clip_id"], clip["start_ms"], clip["end_ms"]) == ("clip_01", 0, 3500)
    assert set(manifest["outputs"]) == {"qc_report_json", "qc_report_html", "clip_01"}
    for key, filename in (
        ("qc_report_json", "qc/qc_report.json"), ("qc_report_html", "qc/qc_report.html"),
        ("clip_01", "qc/clips/clip_01_full_preview.mp4"),
    ):
        assert manifest["outputs"][key] == {**case.evidence(filename), "path": filename}
    assert case.store.read_bytes(result.qc_report_html_path).startswith(b"<!doctype html>")
    return report, manifest


def test_grouped_qc_reports_pass_one_and_pass_two_without_duplicating_chinese(tmp_path):
    case = WorkflowCase(tmp_path, grouped=True)
    payload = case.read("bilingual_postprocessing_report.json")
    payload["windows"] = [{"window_id": "win1", "first_word_id": "w1", "last_word_id": "w3"}]
    case.put("bilingual_postprocessing_report.json", payload)
    case.resign_chain()

    result = case.execute()
    report, _ = assert_published(case, result)
    diagnostics = report["chunking_diagnostics"]
    assert set(diagnostics) == {"C1", "C2", "C3"}
    assert set(report["direct_metrics"]) == {"D1", "D2", "D3", "D4", "D5", "D6"}
    assert set(report["kpis"]) == {
        "cue_count", "display_group_count", "total_duration_ms", "fusion_divergence_rate", "zh_cps_p95",
        "zh_flash_rate", "zh_multiline_rate", "pass1_intervention_rate", "pass2_rejection_rate",
        "display_merge_coverage_pct", "zh_comfort_duration_ratio", "s1_lint_total",
    }
    assert diagnostics["C1"]["intra_sentence_cut_count"] == 1
    assert diagnostics["C3"]["total_cue_count"] == 2
    [chunking] = [stage for stage in report["health_funnel"] if stage["stage"] == "chunking"]
    assert chunking["drilldown"] == diagnostics
    assert all("drilldown" not in stage for stage in report["health_funnel"] if stage["stage"] != "chunking")
    assert chunking["signals"].items() >= {
        "c1_tear_rate_pct": 0.0, "c1_violating_cuts": 0,
        "c2_pause_ge_200ms_rate_pct": 100.0, "c2_median_cut_pause_ms": 300.0,
        "c3_gt_2000ms_cues": 0, "c3_gt_2500ms_cues": 0,
    }.items()
    assert report["kpis"]["display_merge_coverage_pct"] == 100.0
    assert report["direct_metrics"]["D6"]["coverage_pct"] == 100.0
    pass_one, pass_two = report["postprocessing_diffs"]
    assert pass_one["window_id"] == "win1"
    assert pass_one["after_chinese"] == pass_two["after_chinese"] == "我们确实同意"
    assert pass_two["before_chinese"] == "我们 同意。确实。"
    assert pass_two["before_english"] == pass_two["after_english"] == "We agree. Indeed."
    assert pass_two["cue_ids"] == ["c1", "c2"]
    assert (pass_two["start_ms"], pass_two["end_ms"], pass_two["changed"]) == (100, 2134, True)

    case.calls.clear()
    case.store.mutations.clear()
    assert case.verify().status == "reused"
    assert case.calls == case.store.mutations == []


def test_pass_publishes_complete_report_and_static_verify_is_read_only(case):
    result = case.execute()
    report, manifest = assert_published(case, result)
    assert result.status == "succeeded" and result.writes == 4
    assert manifest["execution"]["writes"] == result.writes
    assert report["findings"] == [] and report["r7_audit"] is None
    assert report["kpis"]["cue_count"] == 2
    assert report["kpis"]["zh_multiline_rate"] == 0.0
    assert report["outcome_metrics"]["O3"]["value"] == 100.0
    assert report["history_snapshots"][0]["run_label"] == "baseline"
    assert result.comparison_summary["kpi_deltas"]["cue_count"] == 1
    fingerprint = report["config_fingerprint"]
    assert fingerprint == manifest["identity"]["config_fingerprint"]
    assert fingerprint["chunking_version"] == "chunk.v15"
    assert fingerprint["translation_prompt_version"] == "prompt.v4"
    assert fingerprint["postprocessing_version"] == "postprocessing.v4"
    assert report["postprocessing_diffs"] == []
    assert {evidence["path"] for evidence in manifest["inputs"].values()} == {
        case.path(filename) for filename in (
            *STAGE_MANIFESTS, "transcription_manifest.json", "source_alignment.json", "media_boundary.json",
            "source_chunks.json", "source_chunking_report.json", "translation_result.json",
            "final_bilingual_draft.json", "bilingual_postprocessing_report.json", "srt_processing_report.json",
            "english.srt", "chinese.srt", "bilingual.srt", "video.mp4",
        )
    }
    for evidence in manifest["inputs"].values():
        assert evidence == case.evidence(Path(evidence["path"]).name)
    assert case.store.mutations[-1] == ("publish", result.manifest_path)

    case.calls.clear()
    case.store.mutations.clear()
    assert case.verify() == replace(result, status="reused", writes=0)
    assert case.calls == case.store.mutations == []


@pytest.mark.parametrize(("rule", "codes"), [
    ("R1", ("english_text_mismatch", "duplicate_word", "missing_word")),
    ("R2", ("overlap",) * 4),
    ("R3", ("mixed_speakers",)),
    ("R4", ("cue_count_mismatch",)),
    ("R5", ("missing_glyph",)),
    ("R6", ("outside_safe_area",)),
])
def test_failed_redline_still_publishes_every_output(case, rule, codes):
    if rule == "R1":
        draft = case.read("final_bilingual_draft.json")
        draft["cues"][0]["word_ids"] = ["w1", "w1"]
        case.put("final_bilingual_draft.json", draft)
    elif rule == "R2":
        draft = case.read("final_bilingual_draft.json")
        draft["cues"][0]["final_end_ms"] = 1400
        case.put("final_bilingual_draft.json", draft)
        for track in ("english", "chinese", "bilingual"):
            name = track + ".srt"
            case.put(name, case.store.read_bytes(case.path(name)).replace(b"00:00:01,216", b"00:00:01,400"))
    elif rule == "R3":
        aligned = case.read("source_alignment.json")
        aligned["sentences"][0].update(last_word_id="w1", speaker_label="MUNGER")
        aligned["sentences"][1]["first_word_id"] = "w2"
        case.put("source_alignment.json", aligned)
    elif rule == "R4":
        name = "chinese.srt"
        case.put(name, case.store.read_bytes(case.path(name)).split(b"\n\n", 1)[0] + b"\n")
    elif rule == "R5":
        case.r5_findings = ({"code": "missing_glyph", "cue_id": "c1", "reason": "Required glyph is missing."},)
    elif rule == "R6":
        case.cue_metrics = (replace(case.cue_metrics[0], within_safe_area=False), case.cue_metrics[1])
    case.resign_chain()

    result = case.execute()
    report, _ = assert_published(case, result, redlines={**PASS_REDLINES, rule: "FAIL"})
    assert result.status == "succeeded" and result.writes == 4
    assert tuple(finding["code"] for finding in report["findings"]) == codes
    assert all(finding["rule_id"] == rule and finding["severity"] == "error" and finding["reason"]
               for finding in report["findings"])
    assert case.verify() == replace(result, status="reused", writes=0)


@pytest.mark.parametrize(("filename", "codes"), [
    ("source_chunks.json", ("missing_word", "unexpected_chunk")),
    ("translation_result.json", ("missing_chunk",)),
])
def test_semantically_incomplete_json_reaches_r1(case, filename, codes):
    data = case.read(filename)
    data["chunks"].pop()
    case.put(filename, data)
    case.resign_chain()

    report, _ = assert_published(case, case.execute(), redlines={**PASS_REDLINES, "R1": "FAIL"})
    assert [(finding["rule_id"], finding["code"]) for finding in report["findings"]] == [("R1", code) for code in codes]


def test_execute_reuses_verified_outputs_without_invoking_ports(case):
    result = case.execute()
    case.calls.clear()
    case.store.mutations.clear()

    assert case.execute() == replace(result, status="reused", writes=0)
    assert case.calls == case.store.mutations == []


def test_active_profile_is_checked_on_execute_only(case):
    case.profile_summary = {"profile_sha256": "a" * 64}
    result = case.execute()
    assert case.store.read_json(result.manifest_path)["identity"]["profile_sha256"] == "a" * 64
    case.calls.clear()
    case.store.mutations.clear()

    assert case.execute().status == "reused"
    assert case.calls == ["preflight"]
    case.calls.clear()
    case.profile_summary = {"profile_sha256": "b" * 64}
    assert case.verify().status == "reused"
    assert case.calls == []
    with pytest.raises(QualityInspectionWorkflowError) as error:
        case.execute()
    assert error.value.category == "artifact_conflict"
    assert case.calls == ["preflight"] and case.store.mutations == []


@pytest.mark.parametrize("initial_redline_failure", [False, True])
def test_refresh_r7_republishes_reports_and_preserves_clips(case, initial_redline_failure):
    redlines = PASS_REDLINES
    if initial_redline_failure:
        case.r5_findings = ({"code": "missing_glyph", "reason": "Required glyph is missing."},)
        redlines = {**PASS_REDLINES, "R5": "FAIL"}
    original = case.execute()
    original_report, original_manifest = assert_published(case, original, redlines=redlines)
    case.put("video_中文字幕.mp4", b"rendered media")
    for passed in (True, False, True):
        case.audit_passed = passed
        case.calls.clear()
        case.store.mutations.clear()
        result = case.refresh_r7()
        report, manifest = assert_published(
            case, result, redlines={**redlines, "R7": "PASS" if passed else "FAIL"},
            r7_status="passed" if passed else "failed",
        )
        assert result.status == "succeeded" and result.writes == 3
        assert manifest["rendered_video_path"] == case.path("video_中文字幕.mp4")
        assert manifest["inputs"] == original_manifest["inputs"]
        assert manifest["identity"] == original_manifest["identity"]
        assert manifest["outputs"]["clip_01"] == original_manifest["outputs"]["clip_01"]
        assert report["clips"] == original_report["clips"]
        assert report["r7_audit"]["audio_hash_match"] is passed
        non_r7 = [finding for finding in report["findings"] if finding["rule_id"] != "R7"]
        assert non_r7 == original_report["findings"]
        assert [finding["code"] for finding in report["findings"] if finding["rule_id"] == "R7"] == (
            [] if passed else ["audio_hash_mismatch"]
        )
        assert not {"preflight", "clips", "history"}.intersection(case.calls)
        assert [path for action, path in case.store.mutations if action == "publish"] == [
            result.qc_report_json_path, result.qc_report_html_path, result.manifest_path,
        ]
        case.calls.clear()
        case.store.mutations.clear()
        assert case.verify() == replace(result, status="reused", writes=0)
        assert case.execute() == replace(result, status="reused", writes=0)
        assert case.calls == case.store.mutations == []


@pytest.mark.parametrize("filename", [
    "english.srt", "qc/clips/clip_01_full_preview.mp4", "qc/qc_report.json", "qc/qc_report.html",
])
def test_verify_and_reuse_reject_tampered_artifacts(case, filename):
    case.execute()
    case.put(filename, case.store.read_bytes(case.path(filename)) + b"tampered")
    case.calls.clear()
    case.store.mutations.clear()

    for check in (case.verify, case.execute):
        with pytest.raises(QualityInspectionWorkflowError) as error:
            check()
        categories = {"artifact_conflict", "input_invalid"} if filename == "english.srt" else {"artifact_conflict"}
        assert error.value.category in categories
    assert case.calls == case.store.mutations == []


def test_reuse_rejects_qc_identity_predating_chunk_diagnostics_and_mandatory_previews(case):
    result = case.execute()
    manifest = case.store.read_json(result.manifest_path)
    manifest["identity"]["qc_version"] = "v3"
    case.put("quality_inspection_manifest.json", manifest)
    case.store.mutations.clear()

    with pytest.raises(QualityInspectionWorkflowError) as error:
        case.execute()
    assert error.value.category == "artifact_conflict"
    assert case.store.mutations == []


def test_verify_rejects_report_that_disagrees_with_manifest_even_when_resigned(case):
    result = case.execute()
    report = case.store.read_json(result.qc_report_json_path)
    report["hard_redline_passed"] = False
    case.put("qc/qc_report.json", report)
    manifest = case.store.read_json(result.manifest_path)
    manifest["outputs"]["qc_report_json"].update(
        size_bytes=case.store.size(result.qc_report_json_path), sha256=case.store.sha256(result.qc_report_json_path),
    )
    case.put("quality_inspection_manifest.json", manifest)

    with pytest.raises(QualityInspectionWorkflowError) as error:
        case.verify()
    assert error.value.category == "artifact_conflict"


@pytest.mark.parametrize("filename", ["qc/qc_report.json", "qc/clips/orphan.mp4"])
def test_execute_rejects_partial_output_before_calling_ports(case, filename):
    case.put(filename, b"partial publish")

    with pytest.raises(QualityInspectionWorkflowError) as error:
        case.execute()
    assert error.value.category == "artifact_conflict"
    assert case.calls == case.store.mutations == []


def test_refresh_rejects_missing_clip_before_calling_auditor(case):
    case.execute()
    case.store.files.pop(case.path("qc/clips/clip_01_full_preview.mp4"))
    case.calls.clear()
    case.store.mutations.clear()

    with pytest.raises(QualityInspectionWorkflowError) as error:
        case.refresh_r7()
    assert error.value.category == "artifact_conflict"
    assert case.calls == case.store.mutations == []


def test_renderer_evidence_is_checked_before_publishing(case):
    case.bad_clip_hash = True

    with pytest.raises(QualityInspectionWorkflowError) as error:
        case.execute()
    assert error.value.category == "clip_render_failed"
    assert "clips" in case.calls and "html" not in case.calls
    assert all(action != "publish" for action, _ in case.store.mutations)


def test_failed_layout_still_publishes_the_report_if_preview_cannot_render(case, monkeypatch):
    case.cue_metrics = (replace(case.cue_metrics[0], within_safe_area=False), case.cue_metrics[1])

    def fail_preview(**kwargs):
        raise ValueError("Authoritative text cannot fit.")

    monkeypatch.setattr(case.workflow, "clip_renderer", fail_preview)
    result = case.execute()
    report = case.store.read_json(result.qc_report_json_path)
    assert result.writes == 3 and result.redlines["R6"] == "FAIL"
    assert report["clips"] == []
    assert report["preview_error"] == "Authoritative text cannot fit."
    assert case.verify() == replace(result, status="reused", writes=0)


def test_parse_srt_keeps_empty_text_and_cue_numbers_for_redline_checks():
    data = ("\ufeff1\r\n00:00:01,125 --> 00:00:03,000\r\n中文\r\nEnglish\r\n\r\n"
            "3\r\n00:00:02,000 --> 00:00:02,000\r\n\r\n").encode("utf-8")
    assert parse_srt_bytes(data) == (
        SrtCueRecord(1, 1125, 3000, "中文\nEnglish"), SrtCueRecord(3, 2000, 2000, ""),
    )
