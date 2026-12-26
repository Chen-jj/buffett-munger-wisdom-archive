from datetime import datetime, timezone
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re

import pytest

from quality_inspection.application.inputs import QC_REPORT_JSON, input_artifact_paths
from quality_inspection.domain.chunking_diagnostics import compute_chunking_diagnostics
from quality_inspection.domain.models import HistorySnapshot
from quality_inspection.infrastructure.html_report import LocalHtmlReportRenderer
from quality_inspection.infrastructure.local import LocalHistoryScanner, LocalQualityArtifactStore, SystemClock


ASSET = "archive:2000:sample"
OLD = "2026-11-01T00:00:00Z"
NEW = "2026-12-01T00:00:00Z"


def test_local_artifact_store_round_trip_and_publish(tmp_path):
    store = LocalQualityArtifactStore()
    workspace = tmp_path / "new" / "workspace"
    staging = Path(store.plan_staging(str(workspace)))
    assert staging.parent == workspace
    assert staging.name.startswith(".qc-staging-")
    assert staging != Path(store.plan_staging(str(workspace)))
    assert not workspace.exists()

    store.create_staging(str(staging))
    with pytest.raises(FileExistsError):
        store.create_staging(str(staging))
    source = str(staging / "nested" / "report.json")
    payload = '{"asset_id":"示例"}'.encode()
    store.stage_bytes(source, payload)
    assert store.exists(source)
    assert store.read_bytes(source) == payload
    assert store.read_json(source) == {"asset_id": "示例"}
    assert store.size(source) == len(payload)
    assert store.sha256(source) == sha256(payload).hexdigest()

    target = str(workspace / "qc" / "reports" / "report.json")
    store.publish(source, target)
    assert not store.exists(source)
    assert store.read_bytes(target) == payload

    store.stage_bytes(source, b"{}")
    with pytest.raises(FileExistsError):
        store.publish(source, target)
    assert store.read_bytes(target) == payload
    assert store.read_bytes(source) == b"{}"
    store.publish(source, target, overwrite=True)
    assert store.read_json(target) == {}
    assert not store.exists(source)


def test_artifact_store_read_json_requires_an_object(tmp_path):
    store = LocalQualityArtifactStore()
    path = str(tmp_path / "staged" / "array.json")
    store.stage_bytes(path, b"[]")
    with pytest.raises(ValueError):
        store.read_json(path)
    store.stage_bytes(path, b"{bad json")
    with pytest.raises(json.JSONDecodeError):
        store.read_json(path)


@pytest.mark.parametrize("overwrite", [False, True])
def test_artifact_publication_rejects_symlink_target_or_ancestor(tmp_path, overwrite):
    store = LocalQualityArtifactStore()
    source = str(tmp_path / "stage" / "report.json")
    store.stage_bytes(source, b"new")
    outside = tmp_path / "outside"
    outside.mkdir()
    original = outside / "report.json"
    original.write_bytes(b"old")
    linked_target = tmp_path / "linked.json"
    linked_target.symlink_to(original)
    dangling_target = tmp_path / "dangling.json"
    dangling_target.symlink_to(outside / "missing.json")
    linked_parent = tmp_path / "linked-parent"
    linked_parent.symlink_to(outside, target_is_directory=True)

    assert store.exists(str(dangling_target))
    for target in (linked_target, dangling_target, linked_parent / "new" / "report.json"):
        with pytest.raises(ValueError, match="symlink"):
            store.publish(source, str(target), overwrite=overwrite)
    assert original.read_bytes() == b"old"
    assert store.read_bytes(source) == b"new"
    assert sorted(outside.iterdir()) == [original]
    assert linked_target.is_symlink() and dangling_target.is_symlink() and linked_parent.is_symlink()


def test_system_clock_returns_iso_8601_utc():
    before = datetime.now(timezone.utc)
    value = SystemClock().now_utc()
    after = datetime.now(timezone.utc)
    assert value.endswith("Z")
    assert before <= datetime.fromisoformat(value) <= after


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _write_history_report(workspace: Path, completed_at=NEW, **overrides) -> None:
    _write_json(workspace / QC_REPORT_JSON, {
        "schema_version": "quality_inspection.report.v1",
        "asset_id": ASSET,
        "completed_at": completed_at,
        "config_fingerprint": {"chunking_version": "v16"},
        "kpis": {"cue_count": 42},
        "distributions": {"english_duration": {"<0.834s": 4}},
        **overrides,
    })


def _write_legacy_history(workspace: Path, completed_at: str | None = OLD) -> None:
    paths = input_artifact_paths(workspace)
    _write_json(Path(paths["final_bilingual_draft"]), {
        "asset_id": ASSET,
        "policy": {"version": "v4"},
        "media": {"duration_ms": 4000},
        "cues": [
            {"id": "c1", "start_ms": 0, "end_ms": 500, "english_text": "Stop.", "chinese_text": "停。"},
            {"id": "c2", "start_ms": 900, "end_ms": 2500, "english_text": "Go.", "chinese_text": "走"},
        ],
    })
    _write_json(Path(paths["source_chunking_manifest"]), {
        "completed_at": completed_at,
        "identity": {"policy": {"version": "v15"}},
    })
    _write_json(Path(paths["translation_manifest"]), {"identity": {"prompt_version": "prompt-v2"}})


def _tree_metadata(root: Path) -> dict:
    metadata = {}
    for path in (root, *root.rglob("*")):
        stat = path.lstat()
        metadata[path.relative_to(root)] = (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_mode, stat.st_size)
    return metadata


def test_history_scans_sibling_output_runs_read_only_and_prefers_qc_reports(tmp_path):
    output = tmp_path / "output"
    run = output / "run-current"
    current = run / "current"
    peer = run / "peer"
    previous = output / "run-previous" / "asset"
    top_level = output / "top-level"
    _write_history_report(current)
    _write_history_report(peer)
    _write_legacy_history(peer)
    _write_legacy_history(previous, completed_at=None)
    _write_json(previous / "subtitle_rendering_plan.json", {
        "schema_version": "subtitle-rendering.plan.v2", "asset_id": ASSET,
    })
    _write_history_report(top_level)
    _write_history_report(output / "unrelated", asset_id="other:2000:sample")
    _write_history_report(output / "run-previous" / "too-deep" / "asset")
    elsewhere = tmp_path / "elsewhere"
    _write_history_report(elsewhere / "asset")
    (output / "linked-run").symlink_to(elsewhere, target_is_directory=True)
    (run / "linked-peer").symlink_to(elsewhere / "asset", target_is_directory=True)
    current_alias = tmp_path / "current-link"
    current_alias.symlink_to(current, target_is_directory=True)
    before = _tree_metadata(tmp_path)

    snapshots = LocalHistoryScanner().scan(ASSET, str(run), str(current_alias))

    assert tuple(item.run_label for item in snapshots) == ("run-previous/asset", "peer", "top-level")
    legacy, saved, _ = snapshots
    assert legacy.workspace_path == str(previous.resolve())
    assert legacy.completed_at is None
    assert legacy.config_fingerprint == {
        "chunking_version": "v15",
        "translation_prompt_version": "prompt-v2",
        "postprocessing_version": "v4",
        "render_profile_summary": {},
    }
    assert legacy.kpis["cue_count"] == 2
    assert legacy.kpis["zh_flash_rate"] == 900.0
    assert saved == HistorySnapshot(
        "peer", str(peer.resolve()), NEW, {"chunking_version": "v16"}, {"cue_count": 42},
        {"english_duration": {"<0.834s": 4}},
    )
    assert _tree_metadata(tmp_path) == before


@pytest.mark.parametrize("report", [
    b"{",
    b"[]",
    json.dumps({"schema_version": "future", "asset_id": ASSET}).encode(),
    b'{"schema_version":"quality_inspection.report.v1","asset_id":"other"}',
    json.dumps({"schema_version": "quality_inspection.report.v1", "asset_id": ASSET, "kpis": []}).encode(),
])
def test_history_configured_root_falls_back_on_unusable_report(tmp_path, report):
    history_root = tmp_path / "archive"
    previous = history_root / "previous" / "asset"
    _write_legacy_history(previous)
    report_path = previous / QC_REPORT_JSON
    report_path.parent.mkdir()
    report_path.write_bytes(report)
    _write_history_report(history_root / "flat")
    _write_history_report(history_root / "previous" / "extra" / "asset")
    output = tmp_path / "output"
    _write_history_report(output / "ignored")
    before = _tree_metadata(tmp_path)

    snapshots = LocalHistoryScanner(history_root=str(history_root)).scan(ASSET, str(output), str(output / "current"))

    assert [snapshot.run_label for snapshot in snapshots] == ["previous/asset", "flat"]
    assert snapshots[0].completed_at == OLD
    assert snapshots[0].kpis["cue_count"] == 2
    assert _tree_metadata(tmp_path) == before


def test_history_default_root_without_run_parent_scans_direct_children_only(tmp_path):
    root = tmp_path / "ordinary"
    _write_history_report(root / "flat")
    _write_history_report(root / "nested" / "asset")
    previous = root / "legacy"
    _write_legacy_history(previous)
    qc_dir = previous / "qc"
    qc_dir.symlink_to(root / "flat" / "qc", target_is_directory=True)
    before = _tree_metadata(tmp_path)
    snapshots = LocalHistoryScanner(LocalQualityArtifactStore()).scan(ASSET, str(root), str(root / "current"))
    assert [(snapshot.run_label, snapshot.kpis["cue_count"]) for snapshot in snapshots] == [("legacy", 2), ("flat", 42)]
    assert _tree_metadata(tmp_path) == before


class _ReportHTML(HTMLParser):
    def __init__(self, source: str):
        super().__init__()
        self.tags = []
        self.scripts = []
        self._in_script = False
        self.feed(source)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        if tag == "script":
            self._in_script = True

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_script = False

    def handle_data(self, data):
        if self._in_script:
            self.scripts.append(data)

    def attrs_for(self, tag):
        return [attrs for current, attrs in self.tags if current == tag]


@pytest.fixture
def report_data():
    hostile = '</script><img src="https://invalid.example/pixel" onerror="alert(1)"> &'
    fingerprint = {
        "chunking_version": "v16",
        "translation_prompt_version": hostile,
        "postprocessing_version": "v4",
        "render_profile_summary": {"font": 'A & "B"'},
    }
    distributions = {
        "english_duration": {"<0.834s": 3, "[0.834s, 2.0s)": 6, ">7.0s": 2},
        "chinese_cps": {"histogram": {"[0, 5)": 8}},
        "english_cps": {"histogram": {"[5, 10)": 7}},
        "line_layout_percentages": {"2": 60, "3": 30, "4": 10},
        "frame_gaps": {"short_gap_count": 5, "unverified_gap_count": 1},
        "orphan_endings": {"ratio": 0.17},
        "style_violations": {"counts": {"forbidden_dash": 3}},
        "postprocessing": {"trigger_count": 8, "rewritten_count": 3, "fallback_count": 1},
    }
    return {
        "schema_version": "quality_inspection.report.v1",
        "asset_id": hostile,
        "hard_redline_passed": False,
        "redlines": {"R1": "PASS", "R2": "FAIL", "R3": "PASS", "R4": "PASS",
                     "R5": "FAIL", "R6": "PASS", "R7": "NOT_RUN"},
        "findings": [{"rule_id": "R2", "code": "time_overlap", "cue_id": "c<1>",
                      "start_ms": 1250, "end_ms": 2750, "reason": hostile}],
        "config_fingerprint": fingerprint,
        "kpis": {"cue_count": 12, "orphan_ending_ratio": 0.17},
        "distributions": distributions,
        "history_snapshots": [
            {"run_label": "Latest & review", "workspace_path": f"/archive/{hostile}", "completed_at": NEW,
             "config_fingerprint": {**fingerprint, "chunking_version": "v15"},
             "kpis": {"cue_count": 10, "orphan_ending_ratio": 0.15},
             "distributions": {**distributions, "english_duration": {"<0.834s": 1}}},
            {"run_label": "Oldest", "workspace_path": "/archive/oldest", "completed_at": OLD,
             "config_fingerprint": {**fingerprint, "render_profile_summary": {"font": "Old font"}},
             "kpis": {"cue_count": 16},
             "distributions": {"english_duration": {"<0.834s": 5},
                               "line_layout_percentages": {"2": 25, "3": 50, "4": 25}}},
        ],
        "clips": [
            {"clip_id": "clip_01", "category": "A", "dimension": "postprocessing", "reason": hostile,
             "start_ms": 1250, "end_ms": 13_005, "output_path": "clips/clip_01.mp4",
             "cues": [{"cue_id": "c<1>", "chinese_text": "中文 <台词>", "english_text": hostile}]},
            {"clip_id": "clip_02", "category": "B", "dimension": "continuous_viewing", "reason": "Midpoint",
             "start_ms": 20_000, "end_ms": 50_000, "output_path": 'https://invalid.example/review #".mp4'},
            {"clip_id": "clip_03", "category": "full", "dimension": "full_preview", "reason": "Entire recording",
             "start_ms": 0, "end_ms": 65_000, "output_path": "clips/clip_03.mp4"},
        ],
        "postprocessing_diffs": [
            {"window_id": "w<1>", "start_ms": 1000, "end_ms": 2000, "before_chinese": "旧文本",
             "before_english": "<original>", "after_chinese": "新文本", "after_english": "<revised>",
             "boundary_changed": True, "before": [{"start_ms": 1000, "end_ms": 1900}],
             "after": [{"start_ms": 1000, "end_ms": 2000}]},
            {"window_id": "touches-clip-end", "start_ms": 13_005, "end_ms": 15_000},
        ],
    }


def test_html_report_redlines_fingerprints_and_history(report_data):
    report_data["direct_metrics"] = {
        "D1": {"id": "D1", "key": "fusion_divergence_rate", "value": 4.04, "unit": "%"},
        "D2": {"id": "D2", "key": "zh_cps_p95", "value": 8.13, "unit": "字/秒"},
        "D6": {"id": "D6", "key": "pass2_rejection_rate", "value": 12.65, "unit": "%", "coverage_pct": 18.0},
    }
    report_data["outcome_metrics"] = {"O3": {"id": "O3", "value": 97.14, "unit": "%"}}
    page = LocalHtmlReportRenderer().render(report_data)
    parsed = _ReportHTML(page)
    assert page.startswith("<!doctype html>")
    assert "Overall redlines FAIL" in page
    for rule, status in report_data["redlines"].items():
        assert f"{rule} {status}" in page
    assert "<td>time_overlap</td><td>c&lt;1&gt;</td>" in page
    assert "Chunking version" in page and "Translation prompt version" in page
    assert "Postprocessing version" in page and "Render profile summary" in page
    assert "A &amp; \\&quot;B\\&quot;" in page
    assert parsed.attrs_for("select") == [{"id": "history-baseline"}]
    assert parsed.attrs_for("option") == [{"value": "0", "selected": None}, {"value": "1"}]
    assert "Latest &amp; review" in page
    assert '<td class="previous">v15</td><td class="change">Changed</td>' in page
    assert ">+2</span>" in page
    assert parsed.attrs_for("script") == [{"id": "qc-report-data", "type": "application/json"}, {}]
    embedded, script = parsed.scripts
    assert r"\u003c/script>" in embedded
    assert json.loads(embedded) == report_data
    assert 'picker.addEventListener("change"' in script


def test_html_report_distributions_clips_and_escaping(report_data):
    page = LocalHtmlReportRenderer().render(report_data)
    parsed = _ReportHTML(page)
    assert parsed.attrs_for("style") == [{}]
    assert not parsed.attrs_for("link") and not parsed.attrs_for("img")
    for tag, attrs in parsed.tags:
        if tag in ("script", "style", "link", "img", "video"):
            assert all(not value or not re.search(r"https?://|^//", value) for value in attrs.values())
    assert all(not re.search(r"https?://", script) for script in parsed.scripts)
    assert "Bullet Gauges" in page
    assert "O3 中文阅读舒适时长占比" in page
    assert parsed.attrs_for("video") == [
        {"controls": None, "preload": "metadata", "src": "clips/clip_01.mp4"},
        {"controls": None, "preload": "metadata", "src": "clips/review%20%23%22.mp4"},
        {"controls": None, "preload": "metadata", "src": "clips/clip_03.mp4"},
    ]
    assert "A 风险定向 · postprocessing" in page and "B 无偏连播 · continuous_viewing" in page
    assert "full · full_preview" in page and "00:00:01.250–00:00:13.005" in page
    assert "中文 &lt;台词&gt;" in page and "&lt;/script&gt;&lt;img" in page


def test_chunking_diagnostics_are_collapsed_inside_the_offline_funnel():
    diagnostics = compute_chunking_diagnostics({
        "words": [
            {"id": "w1", "text": "to", "start_ms": 0, "end_ms": 100},
            {"id": "w2", "text": "read", "start_ms": 310, "end_ms": 600},
        ],
        "sentences": [{"id": "s1", "first_word_id": "w1", "last_word_id": "w2"}],
    }, {"chunks": [{"id": "k1", "word_ids": ["w1"]}, {"id": "k2", "word_ids": ["w2"]}]}, ())
    diagnostics["C1"]["samples"][0]["left_text"] = '<img src="https://invalid.example/pixel">'
    page = LocalHtmlReportRenderer().render({
        "chunking_diagnostics": diagnostics,
        "health_funnel": [{"stage": "chunking", "title": "语义切块与时序", "drilldown": diagnostics}],
    })
    parsed = _ReportHTML(page)
    assert parsed.attrs_for("details") == [{}]
    assert not parsed.attrs_for("img") and not re.search(r"https?://", page)
    gauges, funnel = page.split("四阶段健康漏斗")
    assert "<details>" not in gauges and "C1" not in gauges
    block = funnel.split("<details>")[1].split("</details>")[0]
    assert "C1 八大禁拆违规明细" in block and "撕裂率 100%" in block
    assert block.count('<th scope="row">') == 8
    assert "不定式 to 与动词</th><td>1" in block
    assert "C2 声学停顿贴合度" in block and "停顿中位数 210 ms" in block
    assert "C3 残余句内异常长静音分布" in block
    assert all(label in block for label in ("R11 S0 全量截取必审", "S1 Cat-A 优先抽取", "仅统计"))


def test_html_report_formats_display_merge_coverage_in_bullet_gauge(report_data):
    report_data["direct_metrics"] = {
        "D6": {"id": "D6", "key": "pass2_rejection_rate", "value": 13.2, "unit": "%", "coverage_pct": 18.5},
    }
    page = LocalHtmlReportRenderer().render(report_data)
    assert "D6 Pass 2 拒合率" in page
    assert "合屏覆盖率 18.5%" in page


def test_html_report_without_history_or_findings():
    page = LocalHtmlReportRenderer().render({"asset_id": ASSET, "hard_redline_passed": True})
    assert "Overall redlines PASS" in page
    assert "Redline findings" not in page
    assert '<select id="history-baseline" disabled><option>No historical runs</option></select>' in page


def test_html_report_shows_an_escaped_preview_error():
    page = LocalHtmlReportRenderer().render({
        "asset_id": ASSET, "preview_error": 'Cannot fit <subtitle> & text.',
    })
    assert "Preview unavailable. Cannot fit &lt;subtitle&gt; &amp; text." in page
    assert not _ReportHTML(page).attrs_for("video")
