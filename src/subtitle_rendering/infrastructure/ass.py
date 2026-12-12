"""Canonical pysubs2 ASS with a reversible, libass-specific plain-text dialect."""

from __future__ import annotations

import math

import pysubs2

from archive_core.interfaces import (
    ASS_SERIALIZATION_VERSION, FinalBilingualDraftDTO, RenderScaledStyleDTO, SubtitleRenderPlanDTO, project_ass_time_ms,
)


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


def english_margin_v(style: RenderScaledStyleDTO) -> int:
    return style.vertical_margin + math.ceil(style.english_outline_width + style.shadow) + 1


def english_line_pitch(style: RenderScaledStyleDTO) -> int:
    return (2 * style.english_font_size * 115 + 100) // 200


def chinese_margin_v(style: RenderScaledStyleDTO, english_line_count: int) -> int:
    return english_margin_v(style) + english_line_count * english_line_pitch(style) + style.zh_en_gap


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
    for cue, source_cue in zip(plan.cues, source.cues):
        start_ms, end_ms = cue.ass_start_ms, cue.ass_end_ms
        if window is not None:
            clip_start, clip_end = window
            start, end = max(cue.start_ms, clip_start), min(cue.end_ms, clip_end)
            if end <= start:
                continue
            start_ms = project_ass_time_ms(start - clip_start)
            end_ms = project_ass_time_ms(end - clip_start)
            if end_ms <= start_ms:
                continue
        if end_ms > 35999990:
            raise AssGenerationError("The ASS timeline exceeds the supported serializer range.")
        chinese, english = cue.visual_lines(source_cue)
        file.events.append(pysubs2.SSAEvent(start=start_ms, end=end_ms,
                                           text=r"\N".join(escape_literal(line) for line in chinese),
                                           style=CHINESE_STYLE_NAME, name=cue.id,
                                           marginv=chinese_margin_v(style, len(english))))
        file.events.append(pysubs2.SSAEvent(start=start_ms, end=end_ms,
                                           text=r"\N".join(escape_literal(line) for line in english),
                                           style=ENGLISH_STYLE_NAME, name=cue.id, marginv=0))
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
        """Encode overlapping cue rows at clip-relative ASS times."""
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
            if actual.info != expected.info or actual.styles != expected.styles or len(actual.events) != 2 * len(plan.cues):
                raise AssGenerationError("ASS header, style or event count did not survive round-trip.")
            for index, (planned, original) in enumerate(zip(plan.cues, source.cues)):
                zh_event, en_event = actual.events[2 * index], actual.events[2 * index + 1]
                expected_zh, expected_en = expected.events[2 * index], expected.events[2 * index + 1]
                if (zh_event != expected_zh or en_event != expected_en
                        or zh_event.style != CHINESE_STYLE_NAME or en_event.style != ENGLISH_STYLE_NAME):
                    raise AssGenerationError("ASS event identity, projected time or controls changed.")
                chinese = tuple(unescape_literal(line) for line in zh_event.text.split(r"\N"))
                english = tuple(unescape_literal(line) for line in en_event.text.split(r"\N"))
                if (chinese, english) != planned.visual_lines(original):
                    raise AssGenerationError("ASS logical text or visual offsets changed during round-trip.")
        except AssGenerationError:
            raise
        except (UnicodeError, ValueError, TypeError, KeyError) as error:
            raise AssGenerationError("The canonical ASS round-trip verification failed.") from error
