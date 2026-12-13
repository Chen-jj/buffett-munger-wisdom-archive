"""Canonical pysubs2 ASS with a reversible, libass-specific plain-text dialect."""

from __future__ import annotations

import pysubs2

from archive_core.interfaces import (
    ASS_SERIALIZATION_VERSION, FinalBilingualDraftDTO, RenderCueDTO, SubtitleRenderPlanDTO, project_ass_time_ms,
)
from archive_core.interfaces.bilingual import chinese_display_groups
from archive_core.interfaces.rendering import chinese_margin_v, english_margin_v


WORD_JOINER = "\u2060"
CHINESE_STYLE_NAME = "ZH"
ENGLISH_STYLE_NAME = "EN"


class AssGenerationError(ValueError):
    category = "ass_generation_failed"


def escape_literal(text: str) -> str:
    if not isinstance(text, str) or any(ord(character) < 32 for character in text):
        raise AssGenerationError("ASS literal text must not contain control characters.")
    return "".join("\\" + WORD_JOINER if character == "\\" else "\\" + character
                   if character in "{}" else character for character in text)


def unescape_literal(text: str) -> str:
    result = []
    position = 0
    while position < len(text):
        character = text[position]
        if character == "\\":
            if position + 1 >= len(text) or text[position + 1] not in (WORD_JOINER, "{", "}"):
                raise AssGenerationError("An uncontrolled ASS text escape was found.")
            result.append("\\" if text[position + 1] == WORD_JOINER else text[position + 1])
            position += 2
        else:
            if character in "{}" or ord(character) < 32:
                raise AssGenerationError("An uncontrolled ASS text token was found.")
            result.append(character)
            position += 1
    return "".join(result)


def _color(value: str) -> pysubs2.Color:
    number = int(value[2:], 16)
    return pysubs2.Color(number & 255, (number >> 8) & 255, (number >> 16) & 255, (number >> 24) & 255)


def _file(plan: SubtitleRenderPlanDTO, source: FinalBilingualDraftDTO,
          window: tuple[int, int] | None = None) -> pysubs2.SSAFile:
    plan.validate_against_subtitle_plan(source)
    if plan.ass_serialization_version != ASS_SERIALIZATION_VERSION:
        raise AssGenerationError("The ASS plain-text serialization identity is unsupported.")
    style = plan.scaled_style
    file = pysubs2.SSAFile()
    file.info = {"ScriptType": "v4.00+", "PlayResX": str(style.play_res_x), "PlayResY": str(style.play_res_y),
                 "WrapStyle": "2", "ScaledBorderAndShadow": "yes", "Collisions": "Normal", "YCbCr Matrix": "None"}
    file.styles = {
        CHINESE_STYLE_NAME: pysubs2.SSAStyle(
            fontname=plan.font.spec.ass_fontname, fontsize=style.chinese_font_size,
            primarycolor=_color(plan.profile.chinese.primary_color),
            secondarycolor=_color(plan.profile.chinese.primary_color),
            outlinecolor=_color(plan.profile.outline_color), backcolor=_color(plan.profile.shadow_color),
            alignment=pysubs2.Alignment.BOTTOM_CENTER, outline=style.chinese_outline_width, shadow=style.shadow,
            marginl=style.horizontal_margin, marginr=style.horizontal_margin, marginv=chinese_margin_v(style, 1),
        ),
        ENGLISH_STYLE_NAME: pysubs2.SSAStyle(
            fontname=plan.font.spec.ass_fontname, fontsize=style.english_font_size,
            primarycolor=_color(plan.profile.english.primary_color),
            secondarycolor=_color(plan.profile.english.primary_color),
            outlinecolor=_color(plan.profile.outline_color), backcolor=_color(plan.profile.shadow_color),
            alignment=pysubs2.Alignment.BOTTOM_CENTER, outline=style.english_outline_width, shadow=style.shadow,
            marginl=style.horizontal_margin, marginr=style.horizontal_margin, marginv=english_margin_v(style),
        ),
    }

    def emit(first: RenderCueDTO, last: RenderCueDTO, lines: tuple[str, ...], style_name: str, margin: int) -> None:
        start_ms, end_ms = first.ass_start_ms, last.ass_end_ms
        if window is not None:
            clip_start, clip_end = window
            start, end = max(first.start_ms, clip_start), min(last.end_ms, clip_end)
            if end <= start:
                return
            start_ms = project_ass_time_ms(start - clip_start)
            end_ms = project_ass_time_ms(end - clip_start)
            if end_ms <= start_ms:
                return
        if end_ms > 35999990:
            raise AssGenerationError("The ASS timeline exceeds the supported serializer range.")
        file.events.append(pysubs2.SSAEvent(start=start_ms, end=end_ms,
                                           text=r"\N".join(escape_literal(line) for line in lines),
                                           style=style_name, name=first.id, marginv=margin))

    source_cues = {cue.id: cue for cue in source.cues}
    for group in chinese_display_groups(plan.cues):
        first, last = group[0], group[-1]
        for cue in group:
            chinese, english = cue.visual_lines(source_cues[cue.id])
            if cue is first:
                emit(first, last, chinese, CHINESE_STYLE_NAME, chinese_margin_v(style, first.chinese_margin_v_english_lines))
            emit(cue, cue, english, ENGLISH_STYLE_NAME, 0)
    return file


class Pysubs2AssCodec:
    version = ASS_SERIALIZATION_VERSION
    library_version = pysubs2.__version__

    def encode(self, plan: SubtitleRenderPlanDTO, source: FinalBilingualDraftDTO) -> bytes:
        try:
            data = _file(plan, source).to_string("ass").encode("utf-8")
            self.validate(data, plan, source)
            return data
        except AssGenerationError:
            raise
        except (ValueError, TypeError, KeyError, OverflowError) as error:
            raise AssGenerationError("The canonical ASS could not be generated.") from error

    def encode_clip(self, plan: SubtitleRenderPlanDTO, source: FinalBilingualDraftDTO,
                    start_ms: int, end_ms: int) -> bytes:
        """Intersect display groups and English cues with a clip, retaining full-film geometry."""
        return _file(plan, source, (start_ms, end_ms)).to_string("ass").encode("utf-8")

    def validate(self, data: bytes, plan: SubtitleRenderPlanDTO, source: FinalBilingualDraftDTO) -> None:
        try:
            if not isinstance(data, bytes):
                raise AssGenerationError("ASS validation requires canonical UTF-8 bytes.")
            text = data.decode("utf-8")
            expected = _file(plan, source)
            if (text.startswith("\ufeff") or "\r" in text or not text.endswith("\n")
                    or text != expected.to_string("ass")):
                raise AssGenerationError("ASS bytes do not match the canonical serialization.")
            actual = pysubs2.SSAFile.from_string(text, "ass")
            zh_events = [event for event in actual.events if event.style == CHINESE_STYLE_NAME]
            en_events = [event for event in actual.events if event.style == ENGLISH_STYLE_NAME]
            groups = chinese_display_groups(plan.cues)
            if (actual.info != expected.info or actual.styles != expected.styles or len(zh_events) != len(groups)
                    or len(en_events) != len(plan.cues) or len(actual.events) != len(expected.events)):
                raise AssGenerationError("ASS header, style or event count did not survive round-trip.")
            if any(not event.equals(expected_event) for event, expected_event in zip(actual.events, expected.events)):
                raise AssGenerationError("ASS event identity, projected time, margin or controls changed.")
            source_cues = {cue.id: cue for cue in source.cues}
            for zh_event, group in zip(zh_events, groups):
                first = group[0]
                chinese = tuple(unescape_literal(line) for line in zh_event.text.split(r"\N"))
                if chinese != first.visual_lines(source_cues[first.id])[0]:
                    raise AssGenerationError("ASS Chinese text or visual offsets changed during round-trip.")
            for en_event, planned, original in zip(en_events, plan.cues, source.cues):
                english = tuple(unescape_literal(line) for line in en_event.text.split(r"\N"))
                if english != planned.visual_lines(original)[1]:
                    raise AssGenerationError("ASS English text or visual offsets changed during round-trip.")
        except AssGenerationError:
            raise
        except (UnicodeError, ValueError, TypeError, KeyError) as error:
            raise AssGenerationError("The canonical ASS round-trip verification failed.") from error
