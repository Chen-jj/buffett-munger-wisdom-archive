"""Pixel and libass evidence validation on fake RGBA frames, without real tools."""

from dataclasses import replace
from types import SimpleNamespace

from PIL import Image, ImageDraw
import pysubs2
import pytest

from archive_core.interfaces import resolve_font_path

from subtitle_rendering.infrastructure.ass import AssGenerationError, Pysubs2AssCodec
from subtitle_rendering.infrastructure.fonts import FontValidationError
from subtitle_rendering.infrastructure.pixel import PixelValidationError, preflight, validate_frame
from tests.support.render_contracts import render_plan, source_plan
from tests.support.render_fonts import selection
from tests.support.render_layout import display_merge_plan


def frame(plan=None, cue=None, *, chinese=(900, 800, 920, 809), english=(900, 850, 920, 859),
          extra=None, breaks=None, memory=True, shadow=False):
    plan = plan or render_plan()
    cue = cue or plan.cues[0]
    image = Image.new("RGBA", (1920, 1080))
    draw = ImageDraw.Draw(image)
    if chinese is not None:
        draw.rectangle(chinese, fill=(255, 255, 255, 255))
    if english is not None:
        draw.rectangle(english, fill=(234, 226, 183, 255))
    if shadow:
        draw.rectangle((901, 810, 920, 811), fill=(0, 0, 0, 143))
    if extra is not None:
        draw.rectangle(extra[0], fill=extra[1])
    count = len(cue.chinese_lines) + len(cue.english_lines) - 2
    evidence = "\n".join(f"forced line break at {index + 1}" for index in range(count)) if breaks is None else breaks
    return SimpleNamespace(rgba=image.tobytes(), stderr=selection(plan.font, memory=memory) + "\n" + evidence, width=1920, height=1080)


def test_pixel_checks_actual_alpha_colors_order_geometry_and_libass_breaks():
    plan = render_plan()
    result = validate_frame(frame(plan), plan, plan.cues[0], plan.font)
    assert result.cue_id == "c1" and result.time_ms == 660
    assert result.line_count == 4 and result.font_identity_matches and result.styles_match
    assert result.bounds.to_dict() == {"left": 900, "top": 800, "right": 921, "bottom": 860}


@pytest.mark.parametrize("changes", (
    {"chinese": None, "english": None}, {"chinese": None}, {"english": None},
    {"chinese": (900, 870, 920, 879)},
    {"chinese": (30, 800, 40, 809)}, {"english": (900, 970, 920, 979)},
    {"chinese": (900, 600, 920, 609)}, {"english": (1800, 850, 1809, 859)},
    {"extra": ((900, 825, 910, 830), (255, 0, 0, 255))},
    {"extra": ((900, 970, 910, 971), (0, 0, 0, 1))},
    {"chinese": (800, 800, 1000, 809)},
    {"chinese": (900, 740, 920, 809)},
))
def test_pixels_missing_style_wrong_order_outside_safe_or_measurement_envelope_fail(changes):
    plan = render_plan()
    with pytest.raises(PixelValidationError):
        validate_frame(frame(plan, **changes), plan, plan.cues[0], plan.font)


@pytest.mark.parametrize("breaks", (
    "", "forced line break at 1",
    "\n".join(f"forced line break at {index}" for index in range(4)),
    "forced line break at 1\nforced line break at 2\nline break at 3",
    "forced line break at 1\nforced line break at 2\nforced line break at unknown",
    "\n".join(f"forced line break at {index}" for index in (1, 2, 3, 1, 2, 3)),
))
def test_actual_line_count_requires_current_single_frame_explicit_break_evidence(breaks):
    plan = render_plan()
    with pytest.raises(PixelValidationError, match="line-break"):
        validate_frame(frame(plan, breaks=breaks), plan, plan.cues[0], plan.font)


@pytest.mark.parametrize("mutation", (
    lambda item: setattr(item, "rgba", item.rgba[:-1]),
    lambda item: setattr(item, "width", 1280),
    lambda item: setattr(item, "rgba", bytearray(item.rgba)),
))
def test_frame_dimensions_and_exact_pipe_byte_count_are_checked(mutation):
    plan = render_plan()
    item = frame(plan)
    mutation(item)
    with pytest.raises(PixelValidationError):
        validate_frame(item, plan, plan.cues[0], plan.font)


def test_runtime_font_evidence_is_not_replaced_by_saved_plan_identity():
    plan = render_plan()
    item = frame(plan)
    item.stderr = item.stderr.replace("HarmonyOS_Sans_SC_Medium", "Other")
    with pytest.raises(FontValidationError):
        validate_frame(item, plan, plan.cues[0], plan.font)


def test_thin_antialiased_glyphs_without_exact_primary_rgb_still_have_verified_style_hues():
    plan = render_plan()
    item = frame(plan, shadow=True)
    image = Image.frombytes("RGBA", (1920, 1080), item.rgba)
    pixels = image.load()
    for y in range(1080):
        for x in range(1920):
            if pixels[x, y] == (255, 255, 255, 255):
                pixels[x, y] = (160, 160, 160, 255)
            elif pixels[x, y] == (234, 226, 183, 255):
                pixels[x, y] = (156, 151, 122, 255)
    item.rgba = image.tobytes()
    assert validate_frame(item, plan, plan.cues[0], plan.font).styles_match


def test_foreign_antialiased_color_is_not_ignored_only_because_it_is_not_opaque():
    plan = render_plan()
    item = frame(plan, extra=((900, 825, 910, 830), (128, 0, 0, 128)))
    with pytest.raises(PixelValidationError, match="color"):
        validate_frame(item, plan, plan.cues[0], plan.font)



def test_shadow_and_both_font_selection_modes_are_accepted():
    plan = render_plan()
    for memory in (True, False):
        assert validate_frame(frame(plan, shadow=True, memory=memory), plan, plan.cues[0], plan.font).styles_match


def test_ambiguous_fill_and_missing_memory_font_load_are_rejected():
    plan = render_plan()
    profile = replace(plan.profile, english=replace(
        plan.profile.english, primary_color=plan.profile.chinese.primary_color))
    ambiguous = replace(plan, profile=profile, profile_sha256=profile.sha256)
    with pytest.raises(PixelValidationError, match="overlap"):
        validate_frame(frame(ambiguous), ambiguous, ambiguous.cues[0], ambiguous.font)
    item = frame(plan, memory=True)
    item.stderr = "\n".join(line for line in item.stderr.splitlines() if "Loading font file" not in line)
    with pytest.raises(FontValidationError):
        validate_frame(item, plan, plan.cues[0], plan.font)

def test_different_font_identity_is_rejected_before_pixel_check():
    plan = render_plan()
    with pytest.raises(PixelValidationError):
        validate_frame(frame(plan), plan, plan.cues[0], replace(plan.font, postscript_name="Other"))


class Renderer:
    def __init__(self, plan):
        self.plan = plan
        self.calls = []

    def render_transparent_frame(self, ass_path, fonts_dir, width, height, time_ms):
        self.calls.append((ass_path, fonts_dir, width, height, time_ms))
        cue = next(item for item in self.plan.cues if (item.ass_start_ms + item.ass_end_ms) // 2 == time_ms)
        return frame(self.plan, cue)


def test_preflight_checks_staged_ass_then_every_cue_with_separate_midpoint_calls(tmp_path):
    plan, source = render_plan(), source_plan()
    ass = tmp_path / "staged.ass"
    ass.write_bytes(Pysubs2AssCodec().encode(plan, source))
    renderer = Renderer(plan)
    results = preflight(plan, source, ass, renderer)
    assert [result.cue_id for result in results] == ["c1", "c2"]
    assert [call[-1] for call in renderer.calls] == [660, 1715]
    assert all(call[1:4] == (str(resolve_font_path(plan.font.spec.path).parent), 1920, 1080) for call in renderer.calls)


def test_shared_chinese_second_midpoint_envelope_includes_empty_english_line(tmp_path):
    plan, source = display_merge_plan()
    ass = tmp_path / "shared.ass"
    ass.write_bytes(Pysubs2AssCodec().encode(plan, source))

    class SharedRenderer:
        def render_transparent_frame(self, ass_path, fonts_dir, width, height, time_ms):
            events = pysubs2.load(str(ass_path)).events
            zh, en = [event for event in events if event.start <= time_ms < event.end]
            assert (zh.style, zh.name) == ("ZH", "c1")
            assert en.style == "EN"
            cue = next(item for item in plan.cues if item.id == en.name)
            assert time_ms == (cue.ass_start_ms + cue.ass_end_ms) // 2
            return frame(plan, cue, chinese=(900, 841, 920, 849), english=(900, 936, 920, 944),
                         extra=((900, 895, 920, 903), (234, 226, 183, 255)) if en.name == "c1" else None)

    first, second = preflight(plan, source, ass, SharedRenderer())
    assert [(result.cue_id, result.time_ms, result.line_count) for result in (first, second)] == [
        ("c1", 660, 3), ("c2", 1715, 2),
    ]
    assert first.bounds == second.bounds
    cue = plan.cues[1]
    assert second.bounds.bottom - second.bounds.top > (
        sum(line.height for line in (*cue.chinese_lines, *cue.english_lines)) + plan.scaled_style.zh_en_gap
    )


@pytest.mark.parametrize("missing", (True, False))
def test_preflight_refuses_missing_or_modified_ass_before_any_process(tmp_path, missing):
    plan, source = render_plan(), source_plan()
    ass = tmp_path / "staged.ass"
    if not missing:
        ass.write_bytes(Pysubs2AssCodec().encode(plan, source) + b"; modified\n")
    renderer = Renderer(plan)
    with pytest.raises(AssGenerationError):
        preflight(plan, source, ass, renderer)
    assert renderer.calls == []
