"""Pure rendering ports and immutable visual-layout values."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Protocol

from archive_core.interfaces import RenderLineMetricsDTO, RenderProfileDTO
from archive_core.interfaces.rendering import RENDER_LAYOUT_VERSION, SAFETY_MARGIN_PRESETS


class LayoutError(ValueError):
    """The fixed rendering profile cannot represent the authoritative cue."""

    category = "layout_failed"


class FontMeasurer(Protocol):
    def measure(self, text: str, font_size: int, outline_width: float, shadow: float) -> RenderLineMetricsDTO:
        """Measure one raw line, including outline and shadow safety allowance."""
        ...


class GraphemeSegmenter(Protocol):
    version: str

    def boundaries(self, text: str) -> tuple[int, ...]:
        """Return complete Unicode grapheme boundaries, including 0 and len(text)."""
        ...

    def lexical_boundaries(self, text: str) -> tuple[int, ...]:
        """Return preferred Chinese word boundaries, including 0 and len(text)."""
        ...


@dataclass(frozen=True)
class VisualLayout:
    break_offsets: tuple[int, ...]
    metrics: tuple[RenderLineMetricsDTO, ...]


def profile_from_config(parameters: Mapping[str, object]) -> RenderProfileDTO:
    """Translate the single explicit config block into the strict public profile."""
    if not isinstance(parameters, Mapping) or "profile" not in parameters:
        raise ValueError("subtitle_rendering configuration requires profile")
    data = dict(parameters)
    if any(name in data for name in ("name", "version", "layout_version", "horizontal_margin", "vertical_margin")):
        raise ValueError("subtitle_rendering configuration must not override profile identity or margins")
    preset = data.get("preset")
    if not isinstance(preset, str) or preset not in SAFETY_MARGIN_PRESETS:
        raise ValueError("unsupported rendering safety margin preset")
    presets = data.pop("presets", None)
    if not isinstance(presets, Mapping) or set(presets) != set(SAFETY_MARGIN_PRESETS):
        raise ValueError("configuration must contain exactly the supported presets")
    for name, expected in SAFETY_MARGIN_PRESETS.items():
        entry = presets[name]
        if not isinstance(entry, Mapping) or set(entry) != {"horizontal_margin", "vertical_margin"}:
            raise ValueError("preset must contain exactly the safety margins")
        if any(type(value) is not int or value < 0 for value in entry.values()) or dict(entry) != dict(expected):
            raise ValueError("preset safety margins must match supported values")
    data.update(presets[preset])
    data["name"] = data.pop("profile")
    data["version"] = "v2"
    data["layout_version"] = RENDER_LAYOUT_VERSION
    return RenderProfileDTO.from_dict(data)
