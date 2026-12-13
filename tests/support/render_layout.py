"""Fake measurement and abstract grapheme port for rendering unit tests."""
from dataclasses import replace

import regex
from archive_core.interfaces import RenderLineMetricsDTO

class Segments:
    version = "unicode-grapheme.regex-2026.7.19.v1"

    def boundaries(self, text):
        return (0, *(match.end() for match in regex.finditer(r"\X", text)))

    def lexical_boundaries(self, text):
        return self.boundaries(text)


class Measurer:
    def __init__(self, unit=10, line_height=None):
        self.unit = unit
        self.line_height = line_height
        self.calls = []

    def measure(self, text, font_size, outline_width, shadow):
        self.calls.append((text, font_size, outline_width, shadow))
        width = len(text) * self.unit + 2 * outline_width + shadow
        return RenderLineMetricsDTO(width, self.line_height or font_size + 2 * outline_width + shadow)


def display_merge_plan():
    from subtitle_rendering.domain.layout import UNICODE_CLASSIFICATION_VERSION, build_render_plan
    from tests.support.render_contracts import render_plan, source_plan

    source = source_plan()
    source = replace(source, cues=tuple(
        replace(cue, english_text=english, chinese_text="同意", chinese_display_group_id="dg1")
        for cue, english in zip(source.cues, ("one two", "Yes"))
    ))
    base = render_plan()
    measurement_version = ";".join((base.font.measurement_adapter_version, Segments.version, UNICODE_CLASSIFICATION_VERSION))
    plan = build_render_plan(
        asset_id=base.asset_id, inputs=base.inputs, input_media=base.input_media, source_plan=source,
        profile=base.profile, font=replace(base.font, measurement_adapter_version=measurement_version),
        tools=base.tools, measurer=Measurer(unit=320, line_height=40), segmenter=Segments(),
    )
    return plan, source
