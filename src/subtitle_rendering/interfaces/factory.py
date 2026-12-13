"""Public composition and read-only verification for orchestration."""

from pathlib import Path

from .workflow import SubtitleRenderingCommand, SubtitleRenderingOutcome

def build_subtitle_rendering_handler(**kwargs):
    from subtitle_rendering.infrastructure.composition import build_subtitle_rendering_handler as build
    return build(**kwargs)


def build_chinese_line_measurer(video_path: str | Path, *, config_path: str | Path | None = None,
                                allow_download: bool = False):
    """Bind exact Chinese line measurement to the measured output canvas."""
    from subtitle_rendering.infrastructure.composition import build_chinese_line_measurer as build

    return build(video_path, config_path=config_path, allow_download=allow_download)


def subtitle_rendering_profile_sha256(*, config_path: str | Path | None = None) -> str:
    """Read the configured profile identity without probing media or loading fonts."""
    from subtitle_rendering.infrastructure.composition import load_render_profile

    return load_render_profile(config_path).sha256


def verify_subtitle_rendering(command: SubtitleRenderingCommand, *, output_root="output",
                              config_path: str | Path | None = None):
    """Static content/evidence verification, without executing media tools or layout search."""
    from archive_core.application import build_asset_workspace
    from archive_core.domain import AssetId
    from archive_core.interfaces import SubtitleRenderManifestDTO, SubtitleRenderPlanDTO, SubtitleRenderReportDTO
    from subtitle_rendering.application.inputs import load_render_inputs, parse_json
    from subtitle_rendering.infrastructure.local import LocalRenderingArtifactStore
    from subtitle_rendering.infrastructure.ass import Pysubs2AssCodec
    try:
        workspace = build_asset_workspace(AssetId(*command.asset_id.split(":")), output_root).resolve()
        store = LocalRenderingArtifactStore()
        manifest_path = workspace / "subtitle_rendering_manifest.json"
        manifest = SubtitleRenderManifestDTO.from_dict(parse_json(manifest_path.read_bytes()))
        for evidence in (*manifest.inputs.values(), *manifest.outputs.values()):
            path = workspace / evidence.path
            if path.parent != workspace or store.size(str(path)) != evidence.size_bytes or store.sha256(str(path)) != evidence.sha256:
                raise ValueError("render evidence differs")
        plan = SubtitleRenderPlanDTO.from_dict(parse_json((workspace / "subtitle_rendering_plan.json").read_bytes()))
        report = SubtitleRenderReportDTO.from_dict(parse_json((workspace / "subtitle_rendering_report.json").read_bytes()))
        manifest.validate_against_plan_and_report(plan, report)
        if plan.profile_sha256 != subtitle_rendering_profile_sha256(config_path=config_path):
            raise ValueError("render profile differs from the current configuration")
        # This mode validates the recorded media contract, not a fresh tool probe.
        class RecordedMedia:
            def probe(self, path):
                return manifest.input_media
        inputs = load_render_inputs(asset_id=command.asset_id, srt_processing_manifest_path=command.srt_processing_manifest_path,
                                    artifacts=store, probe=RecordedMedia(), output_root=output_root)
        if inputs.evidence != manifest.inputs:
            raise ValueError("render input evidence differs")
        plan.validate_against_subtitle_plan(inputs.source_plan)
        Pysubs2AssCodec().validate((workspace / "bilingual.ass").read_bytes(), plan, inputs.source_plan)
        return SubtitleRenderingOutcome("reused", "reuse", str(workspace / "subtitle_rendering_plan.json"),
                                         str(workspace / "bilingual.ass"), str(workspace / "video_中文字幕.mp4"),
                                         str(workspace / "subtitle_rendering_report.json"), str(manifest_path), len(plan.cues), report.summary.warning_count, None)
    except Exception as error:
        return SubtitleRenderingOutcome("failed", None, None, None, None, None, None, 0, 0, None, "input_invalid", str(error))
