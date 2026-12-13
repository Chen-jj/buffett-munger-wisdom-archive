"""Composition is strict and inert until command execution."""

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from archive_core.interfaces import RenderLineMetricsDTO
from subtitle_rendering.infrastructure.composition import build_subtitle_rendering_handler
from subtitle_rendering.interfaces import build_chinese_line_measurer, subtitle_rendering_profile_sha256
from tests.support.render_contracts import font_identity
from tests.subtitle_rendering.workflow_fakes import WorkflowCase


def test_default_composition_does_not_touch_fonts_media_or_external_processes(tmp_path, monkeypatch):
    import subtitle_rendering.infrastructure.composition as module
    def forbidden(*args, **kwargs):
        raise AssertionError("must not start a tool or read a font during construction")
    monkeypatch.setattr(module.ExactFontAdapter, "__init__", forbidden)
    monkeypatch.setattr(module.FfprobeMediaProbe, "version", forbidden)
    monkeypatch.setattr(module.FfprobeMediaProbe, "probe", forbidden)
    monkeypatch.setattr(module.FfmpegRenderer, "tool_identity", forbidden)
    handler = build_subtitle_rendering_handler(output_root=str(tmp_path))
    assert handler.workflow.profile.name == "bilingual-burnin.harmonyos-1920x1080.v2"
    assert not tuple(tmp_path.iterdir())


def test_explicit_fake_composition_uses_same_production_workflow(tmp_path):
    case = WorkflowCase()
    handler = build_subtitle_rendering_handler(output_root=case.root, artifacts=case.store, probe=case.probe,
        codec=case.codec, renderer=case.renderer, font_factory=case.fonts, segmenter=case.segmenter,
        pixel_preflight=case.pixels, media_validator=case.validate_media, clock=case.clock)
    assert handler.workflow.execute(asset_id=case.asset_id, srt_processing_manifest_path=case.path("srt_processing_manifest.json")).status == "succeeded"


@pytest.mark.parametrize("change", [
    lambda c: c.pop("subtitle_rendering"),
    lambda c: c["subtitle_rendering"].update(unknown=True),
    lambda c: c["subtitle_rendering"].update(name="not-allowed"),
    lambda c: c["subtitle_rendering"]["encoder"].update(video_codec="h264_videotoolbox"),
    lambda c: c["subtitle_rendering"].pop("font"),
])
def test_configuration_has_no_legacy_or_partial_fallback(tmp_path, change):
    config = yaml.safe_load(Path("config.yaml").read_text())
    change(config)
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    with pytest.raises(ValueError):
        build_subtitle_rendering_handler(config_path=path)


def test_clean_preset_is_selected_at_composition(tmp_path):
    config = yaml.safe_load(Path("config.yaml").read_text())
    config["subtitle_rendering"]["preset"] = "clean-16x9"
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    handler = build_subtitle_rendering_handler(config_path=path)
    assert handler.workflow.profile.vertical_margin == 68


@pytest.mark.parametrize("width, expected_width, font_size", [(1920, 1632, 60), (1440, 1282, 54)])
def test_public_chinese_measurer_uses_exact_scaled_width_and_never_downloads_by_default(
    tmp_path, monkeypatch, width, expected_width, font_size,
):
    import subtitle_rendering.infrastructure.composition as module

    config = yaml.safe_load(Path("config.yaml").read_text())
    config["subtitle_rendering"]["preset"] = "clean-16x9"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump(config))
    video_path = tmp_path / "video.mp4"
    probes, fonts, measurements = [], [], []

    def probe(self, path):
        probes.append(path)
        return SimpleNamespace(video=SimpleNamespace(width=width, height=1080))

    class Font:
        identity = font_identity()

        def __init__(self, spec, texts, *, allow_download):
            fonts.append((spec, texts, allow_download))

        def measure(self, text, size, outline, shadow):
            measurements.append((text, size, outline, shadow))
            return RenderLineMetricsDTO(size + outline * 2 + shadow, size)

    monkeypatch.setattr(module.FfprobeMediaProbe, "probe", probe)
    monkeypatch.setattr(module, "ExactFontAdapter", Font)
    profile_hash = subtitle_rendering_profile_sha256(config_path=config_path)
    assert not probes and not fonts
    measurer = build_chinese_line_measurer(video_path, config_path=config_path)
    assert probes == [str(video_path)]
    assert fonts == [(Font.identity.spec, (), False)]
    assert measurer.safe_width_px == expected_width
    assert measurer.identity["profile_sha256"] == profile_hash
    assert measurer.identity["scaled_style"]["vertical_margin"] == 68
    assert measurer.identity["font"] == Font.identity.to_dict()
    assert measurer.measure_width("甲") == pytest.approx(font_size + 7.2)
    assert measurements == [("甲", font_size, 2.5, 2.2)]


@pytest.mark.parametrize("change", [
    lambda c: c.update(preset="unknown"),
    lambda c: c["presets"]["clean-16x9"].update(vertical_margin=69),
])
def test_invalid_preset_configuration_blocks_composition(tmp_path, change):
    config = yaml.safe_load(Path("config.yaml").read_text())
    change(config["subtitle_rendering"])
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    with pytest.raises(ValueError):
        build_subtitle_rendering_handler(config_path=path)
