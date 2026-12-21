"""Exercise ADR-0038 through production composition with local synthetic evidence."""

import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import yaml

from archive_core.domain import AssetId
from orchestration.infrastructure import composition
from orchestration.interfaces import PipelineCommand, build_pipeline_handler, inspect_workspace_stages
from quality_inspection.domain.models import PreflightCueMetric
from tests.orchestration.integration.offline.translation.workflow_support import (
    Clock, Provider, postprocessing_source, prepared,
)
from translation.domain import ProviderIdentity, ProviderResponse, ProviderStatus, canonical_json_sha256
from translation.interfaces import build_bilingual_postprocessing_handler


def test_composed_display_merge_handoff_and_new_process_verification(tmp_path, monkeypatch):
    words = (
        ("We", 100, 400, 1, 1), ("agree", 500, 1300, 1, 1),
        ("on", 1500, 1800, 1, 2), ("this.", 1850, 2800, 1, 2),
    )
    project = Path(__file__).resolve().parents[4]
    config = yaml.safe_load((project / "config.yaml").read_text())
    config["subtitle_rendering"]["preset"] = "clean-16x9"
    config_path = tmp_path / "pipeline.yaml"
    config_path.write_text(yaml.safe_dump(config))
    profile_hash = composition.subtitle_rendering_profile_sha256(config_path=config_path)
    provider_config_hash = canonical_json_sha256(config["translation"])
    initial_provider = Provider({"k1": "我们同意", "k2": "这件事"})
    initial_provider.configuration_sha256 = provider_config_hash
    initial, command, _, workspace = prepared(
        tmp_path, inputs=postprocessing_source(words), provider=initial_provider,
    )
    assert initial.handle(command).status == "succeeded"
    root = workspace.parent
    calls = []

    class MergeProvider:
        identity = ProviderIdentity("offline-merge", "fixture", {})
        configuration_sha256 = provider_config_hash

        def translate(self, call):
            payload = call.request.to_dict()
            assert payload["task"] == "bilingual_display_merge"
            group, = payload["groups"]
            pair, = group["eligible_pairs"]
            calls.append("provider")
            return ProviderResponse(ProviderStatus.COMPLETED, {"groups": [{
                "group_id": group["group_id"], "action": "merge",
                "merges": [{"chunk_ids": pair, "chinese_text": "这件事我们同意", "reason": "Same sentence."}],
            }]}, 1)

    def build_postprocessing(**kwargs):
        assert kwargs["config_path"] == config_path
        assert kwargs["measurer_configuration_sha256"] == profile_hash
        return build_bilingual_postprocessing_handler(provider=MergeProvider(), clock=Clock(), **kwargs)

    def measure(video_path, *, config_path, allow_download):
        assert Path(video_path) == workspace / "video.mp4"
        assert config_path == tmp_path / "pipeline.yaml" and allow_download is False
        calls.append("line measurement factory")
        return SimpleNamespace(safe_width_px=100, measure_width=lambda text: len(text) * 10,
                               identity={"profile_sha256": profile_hash, "safe_width_px": 100})

    def preflight(*, config_path, **kwargs):
        assert config_path == tmp_path / "pipeline.yaml"
        calls.append("preflight")
        draft = json.loads((workspace / "final_bilingual_draft.json").read_bytes())
        metrics = tuple(PreflightCueMetric(
            cue["id"], cue["start_ms"], cue["final_end_ms"], cue["start_ms"], cue["final_end_ms"],
            1, lines, 90, 100, 110, True,
        ) for cue, lines in zip(draft["cues"], (2, 1), strict=True))
        return SimpleNamespace(r5_passed=True, r6_passed=True, r5_findings=(), r6_findings=(),
                               profile_summary={"profile_sha256": profile_hash}, cue_metrics=metrics)

    def render_preview(*, clips, clips_dir, config_path, **kwargs):
        assert config_path == tmp_path / "pipeline.yaml"
        calls.append("preview")
        [clip] = clips
        path = Path(clips_dir) / clip.output_filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic preview")
        artifact = composition.evidence(path)
        return (SimpleNamespace(clip_id=clip.clip_id, start_ms=clip.start_ms, end_ms=clip.end_ms,
                               output_path=str(path), duration_ms=clip.end_ms - clip.start_ms,
                               size_bytes=artifact.size_bytes, sha256=artifact.sha256),)

    monkeypatch.setattr(composition, "build_translation_handler", lambda **kwargs: initial)
    monkeypatch.setattr(composition, "build_bilingual_postprocessing_handler", build_postprocessing)
    monkeypatch.setattr(composition, "build_chinese_line_measurer", measure)
    monkeypatch.setattr(composition, "inspect_render_preflight", preflight)
    monkeypatch.setattr(composition, "render_preview_clips", render_preview)
    asset = AssetId(*command.asset_id.split(":"))
    stages = ("bilingual_postprocessing", "srt_export", "quality_inspection")
    pipeline_command = PipelineCommand(
        asset, asset, "synthetic:display-merge", str(root), start_stage="translation", target_stage=stages[-1],
        allowed_actions=stages, max_stage_executions=len(stages),
    )
    handler = build_pipeline_handler(translation_config_path=config_path)
    result = handler.run_asset(pipeline_command)
    assert result["status"] == "succeeded", result["stages"]
    assert result["hard_redline_passed"]
    assert [entry["stage"] for entry in result["stages"]] == ["translation", *stages]
    assert calls == ["line measurement factory", "provider", "preflight", "preview"]
    assert (workspace / "chinese.srt").read_text().count("-->") == 1
    assert (workspace / "english.srt").read_text().count("-->") == 2
    assert (workspace / "bilingual.srt").read_text().count("-->") == 2
    report = json.loads((workspace / "qc/qc_report.json").read_bytes())
    assert report["kpis"]["display_merge_coverage_pct"] == 100.0
    assert report["direct_metrics"]["D6"]["merged_group_count"] == 1
    assert report["postprocessing_diffs"][0]["after_chinese"] == "这件事我们同意"
    assert "合屏覆盖率 100%" in (workspace / "qc/qc_report.html").read_text()

    calls.clear()
    before_verify = composition._stage_snapshot(workspace)
    summary = inspect_workspace_stages(pipeline_command, translation_config_path=config_path)
    assert all(entry.status == "verified" for entry in summary.stages)
    assert str(workspace / "video.mp4") in summary.stages[1].evidence
    assert all(stage.action == "verify_reuse" for stage in handler.verify_run(pipeline_command).stages)
    assert calls == []
    program = """
import json
import sys
def offline(event, args):
    if event in ('subprocess.Popen', 'socket.connect', 'socket.getaddrinfo'):
        raise AssertionError(event)
sys.addaudithook(offline)
from archive_core.domain import AssetId
from orchestration.interfaces import PipelineCommand, inspect_workspace_stages
root, config_path = sys.argv[1:]
asset = AssetId('synthetic', 'chunks', 'test')
command = PipelineCommand(asset, asset, 'synthetic:display-merge', root,
                          start_stage='translation', target_stage='quality_inspection')
print(json.dumps(inspect_workspace_stages(command, translation_config_path=config_path).to_dict()))
"""
    child = subprocess.check_output(
        [sys.executable, "-c", program, str(root), str(config_path)], cwd=project,
        env={"PYTHONPATH": str(project / "src")}, text=True,
    )
    assert json.loads(child) == summary.to_dict()
    assert composition._stage_snapshot(workspace) == before_verify
