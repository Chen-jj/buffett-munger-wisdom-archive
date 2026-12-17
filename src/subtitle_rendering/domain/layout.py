"""Deterministic visual-only line breaking; no filesystem or rendering libraries."""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from typing import Mapping

from archive_core.domain import (
    RENDER_DOMAIN_SUFFIXES,
    is_adjacent_english_number_unit,
    is_cohesive_dot_pair,
    is_non_terminal_period,
    word_lexical_surface,
)
from archive_core.interfaces import (
    RenderArtifactEvidenceDTO, RenderBoundsDTO, RenderCueDTO, RenderFontIdentityDTO,
    RenderLineMetricsDTO, RenderMediaDTO, RenderProfileDTO, RenderScaledStyleDTO,
    RenderToolsDTO, FinalCueDTO, FinalBilingualDraftDTO, SubtitleRenderPlanDTO,
    project_ass_time_ms, round_half_up_scaled, scale_render_style,
)

from archive_core.interfaces.bilingual import chinese_display_groups
from archive_core.interfaces.rendering import english_line_pitch, visual_line_edge_punctuation_problems

from .models import FontMeasurer, GraphemeSegmenter, LayoutError, VisualLayout


# These tables are frozen semantic content of the rendering layout profile.
# Runtime Unicode name/category/decimal classification is separately identity-bound.
NUMERIC_UNIT_RULES_VERSION = "numeric-units.v2"
UNICODE_CLASSIFICATION_VERSION = f"unicode-classification-{unicodedata.unidata_version}"
NUMERIC_UNITS = (
    "人民币", "美元", "美分", "欧元", "英镑", "港元", "日元", "元", "角", "分",
    "平方公里", "平方米", "平方厘米", "平方毫米", "立方米", "立方厘米", "公里", "千米",
    "厘米", "毫米", "米", "英里", "英尺", "英寸", "千克", "公斤", "毫克", "克", "吨", "盎司",
    "毫升", "升", "摄氏度", "华氏度", "度", "年", "个月", "月", "星期", "周", "天",
    "小时", "分钟", "毫秒", "秒", "日", "岁", "倍", "基点", "个百分点", "百分点", "个", "人", "家",
    "次", "股", "手", "台", "件", "本", "项", "笔", "份", "点", "℃", "℉", "°", "%", "％", "‰", "‱",
)
_STRONG_PUNCTUATION = frozenset("。！？!?；;.")
_WEAK_PUNCTUATION = frozenset("，、,:：")
_CLOSING_WRAPPER_PUNCTUATION = "”’\"')）】]》」』"
_MIDDLE_DOTS = frozenset("·・‧")
_EXTREME_IMBALANCE_RATIO = 0.15
_ENGLISH_CLAUSE_STARTERS = frozenset({
    "and", "but", "or", "nor", "so", "yet",
    "because", "although", "though", "while", "whereas",
    "when", "whenever", "where", "wherever",
    "which", "who", "whom", "whose", "that",
    "if", "unless", "until", "since", "before", "after", "whether",
})
_ENGLISH_DANGLING_WORDS = frozenset({
    "a", "an", "the",
    "my", "your", "his", "her", "its", "our", "their", "this", "these", "those",
    "to", "of", "in", "on", "at", "for", "from", "with", "by", "into", "onto", "upon", "about", "as",
})
_LATIN_JOINERS = frozenset("'’ʼ-‐‑.")
_LATIN_CHAR = r"A-Za-z\u00C0-\u024F\u1E00-\u1EFF"
_LATIN_TOKEN_BODY = rf"[{_LATIN_CHAR}0-9'\u2019\u02bc\-\u2010\u2011.]"
_TRAILING_DOT_TOKEN_RE = re.compile(
    rf"(?:(?P<prev>[{_LATIN_CHAR}0-9](?:{_LATIN_TOKEN_BODY}*[{_LATIN_CHAR}0-9.])?)\s+)?"
    rf"(?P<token>[{_LATIN_CHAR}0-9](?:{_LATIN_TOKEN_BODY}*[{_LATIN_CHAR}0-9])?\.)$"
)
_LEADING_TOKEN_RE = re.compile(
    rf"^[(\[\{{\"'“‘]*(?P<token>[{_LATIN_CHAR}0-9](?:{_LATIN_TOKEN_BODY}*[{_LATIN_CHAR}0-9.])?[,;:?!]*)"
)
_NUMBER_RE = re.compile(r"[+＋\-−－]?[¥￥$€£₩₹₽]?[+＋\-−－]?\d+(?:[.,:．，：/／\-－]\d+)*(?:[eE][+＋\-−－]?\d+)?")
_UNIT_NAMES = "|".join(re.escape(unit) for unit in sorted(NUMERIC_UNITS, key=lambda item: (-len(item), item)))
_UNIT_RE = re.compile(r"(?:" + _UNIT_NAMES + r"|[十百千万亿兆]+(?:" + _UNIT_NAMES + r")?)")
_LATIN_UNIT_RE = re.compile(r"[A-Za-zµμΩ]+(?:[/*·^²³0-9°][A-Za-zµμΩ0-9²³]*)*")


def scale_profile(profile: RenderProfileDTO, width: int, height: int) -> tuple[RenderScaledStyleDTO, RenderBoundsDTO]:
    if not isinstance(profile, RenderProfileDTO):
        raise ValueError("profile must be a RenderProfileDTO")
    try:
        style = scale_render_style(profile, width, height)
        bottom = style.play_res_y - style.vertical_margin
        safe_area = RenderBoundsDTO(style.horizontal_margin, bottom - style.maximum_subtitle_height,
                                    style.play_res_x - style.horizontal_margin, bottom)
    except ValueError as error:
        raise LayoutError("The fixed rendering profile has no valid safe area at this resolution.") from error
    return style, safe_area


def _is_latin(character: str) -> bool:
    return unicodedata.category(character).startswith("L") and "LATIN" in unicodedata.name(character, "")


def _latin_spans(text: str) -> tuple[tuple[int, int], ...]:
    spans = []
    position = 0
    while position < len(text):
        if not _is_latin(text[position]):
            position += 1
            continue
        start = position
        position += 1
        while position < len(text):
            if _is_latin(text[position]) or unicodedata.category(text[position]).startswith("M") or text[position].isdigit():
                position += 1
            elif text[position] in _LATIN_JOINERS and position + 1 < len(text) and _is_latin(text[position + 1]):
                position += 2
            else:
                break
        spans.append((start, position))
    return tuple(spans)


def protected_spans(text: str) -> tuple[tuple[int, int], ...]:
    """Protect Latin words and syntactically recognized tight numeric-unit tokens."""
    spans = list(_latin_spans(text))
    for match in _NUMBER_RE.finditer(text):
        start, end = match.span()
        unit = _UNIT_RE.match(text, end)
        if unit is not None:
            end = unit.end()
        latin_unit = _LATIN_UNIT_RE.match(text, end)
        if latin_unit is not None:
            end = latin_unit.end()
        if (unit is not None or latin_unit is not None) and text[end:end + 1] == "装":
            end += 1
        spans.append((start, end))
    return tuple(sorted(set(spans)))


def _grapheme_boundaries(text: str, segmenter: GraphemeSegmenter) -> tuple[int, ...]:
    if not isinstance(segmenter.version, str) or not segmenter.version:
        raise ValueError("grapheme segmenter requires a version identity")
    boundaries = segmenter.boundaries(text)
    if not isinstance(boundaries, tuple) or not boundaries or any(type(value) is not int for value in boundaries):
        raise ValueError("grapheme boundaries must be an integer tuple")
    if boundaries[0] != 0 or boundaries[-1] != len(text) or any(left >= right for left, right in zip(boundaries, boundaries[1:])):
        raise ValueError("grapheme boundaries must strictly cover 0..len(text)")
    return boundaries


def candidate_break_offsets(text: str, language: str, segmenter: GraphemeSegmenter) -> tuple[int, ...]:
    boundaries = _grapheme_boundaries(text, segmenter)
    if language == "chinese":
        protected = protected_spans(text)
        return tuple(offset for offset in boundaries[1:-1]
                     if not text[offset].isspace()
                     and not any(start < offset < end for start, end in protected))
    if language == "english":
        # Break before the next word, retaining existing whitespace at the prior line's end.
        return tuple(offset for offset in boundaries[1:-1]
                     if text[offset - 1].isspace() and not text[offset].isspace())
    raise ValueError("visual layout language must be chinese or english")


def _punctuation_problem_count(lines: tuple[str, ...], language: str) -> int:
    if any(not line.strip() for line in lines):
        return len(lines) + 1
    return sum(visual_line_edge_punctuation_problems(line, language, index) for index, line in enumerate(lines))


def _adjacent_dot_tokens(left_slice: str, right_slice: str) -> tuple[str | None, str, str]:
    if not left_slice.endswith(".") or left_slice.endswith("..."):
        return None, "", ""
    left_match = _TRAILING_DOT_TOKEN_RE.search(left_slice)
    if left_match is None:
        return None, "", ""
    right_match = _LEADING_TOKEN_RE.match(right_slice)
    if right_match is not None:
        right_token = right_match.group("token")
    elif right_slice and unicodedata.category(right_slice[0]).startswith(("L", "N")):
        right_token = right_slice[0]
    else:
        right_token = ""
    return left_match.group("prev"), left_match.group("token"), right_token


def _cohesive_penalty(text: str, offsets: tuple[int, ...], language: str) -> int:
    penalty = 0
    for offset in offsets:
        left_slice = text[:offset].rstrip()
        right_slice = text[offset:].lstrip()
        prev_token, left_token, right_token = _adjacent_dot_tokens(left_slice, right_slice)
        if left_token and right_token and is_cohesive_dot_pair(
            left_token,
            right_token,
            previous_word=prev_token,
            domain_suffixes=RENDER_DOMAIN_SUFFIXES,
        ):
            penalty += 2
            continue
        if language == "chinese" and (text[offset] in _MIDDLE_DOTS or text[offset - 1] in _MIDDLE_DOTS):
            penalty += 2
            continue
        if language == "english":
            left_words = left_slice.split()
            right_words = right_slice.split()
            if left_words and right_words and is_adjacent_english_number_unit(left_words[-1], right_words[0]):
                penalty += 2
                continue
            if left_words and left_words[-1].lstrip("\"'“‘([{").casefold() in _ENGLISH_DANGLING_WORDS:
                penalty += 1
    return penalty


def _boundary_penalty(
    text: str,
    offsets: tuple[int, ...],
    language: str,
    *,
    extreme_imbalance: bool = False,
) -> int:
    penalty = 0
    for offset in offsets:
        left_slice = text[:offset].rstrip()
        right_slice = text[offset:].lstrip()
        unwrapped_left = left_slice.rstrip(_CLOSING_WRAPPER_PUNCTUATION)
        previous = unwrapped_left[-1:]
        if previous == ".":
            if not unwrapped_left.endswith("..."):
                _, left_token, right_token = _adjacent_dot_tokens(unwrapped_left, right_slice)
                if not (left_token and is_non_terminal_period(
                    left_token,
                    right_token,
                    domain_suffixes=RENDER_DOMAIN_SUFFIXES,
                )):
                    continue
        elif previous in _STRONG_PUNCTUATION:
            continue
        elif previous in _WEAK_PUNCTUATION:
            penalty += 3 if extreme_imbalance else 1
            continue
        if language == "english" and not extreme_imbalance:
            right_words = right_slice.split()
            if right_words and word_lexical_surface(right_words[0]).rstrip(",;:?!").casefold() in _ENGLISH_CLAUSE_STARTERS:
                penalty += 2
                continue
        penalty += 3
    return penalty


def choose_visual_layout(
    text: str, language: str, font_size: int, outline_width: float, shadow: float,
    safe_width: float, measurer: FontMeasurer, segmenter: GraphemeSegmenter,
    *, one_line_only: bool = False,
) -> VisualLayout:
    if not isinstance(text, str) or not text.strip():
        raise LayoutError("Visual layout requires non-empty authoritative logical text.")
    if type(safe_width) not in (int, float) or (type(safe_width) is float and not math.isfinite(safe_width)) or safe_width <= 0:
        raise ValueError("safe_width must be a finite positive number")
    if type(font_size) is not int or font_size < 1:
        raise ValueError("font_size must be an integer >= 1")
    for value, name in ((outline_width, "outline_width"), (shadow, "shadow")):
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError(f"{name} must be a finite non-negative number")
    paths = ((),) if one_line_only else ((), *((offset,) for offset in candidate_break_offsets(text, language, segmenter)))
    lexical = ()
    if language == "chinese" and not one_line_only:
        lexical = segmenter.lexical_boundaries(text)
        if (not isinstance(lexical, tuple) or not lexical or lexical[0] != 0 or lexical[-1] != len(text)
                or any(type(value) is not int for value in lexical)
                or any(left >= right for left, right in zip(lexical, lexical[1:]))):
            raise ValueError("Chinese lexical boundaries must strictly cover 0..len(text)")
    candidates = []
    for offsets in paths:
        boundaries = (0, *offsets, len(text))
        lines = tuple(text[start:end] for start, end in zip(boundaries, boundaries[1:]))
        problems = _punctuation_problem_count(lines, language)
        if problems:
            continue
        metrics = tuple(measurer.measure(line, font_size, outline_width, shadow) for line in lines)
        if any(not isinstance(metric, RenderLineMetricsDTO) for metric in metrics):
            raise LayoutError("The font measurement adapter returned invalid line metrics.")
        overflow_count = sum(metric.width > safe_width for metric in metrics)
        if overflow_count:
            continue
        widths = tuple(metric.width for metric in metrics)
        total_width = sum(widths)
        mean = total_width / len(widths)
        extreme_imbalance = len(widths) > 1 and (min(widths) / total_width) < _EXTREME_IMBALANCE_RATIO
        lexical_penalty = sum(offset not in lexical for offset in offsets) if language == "chinese" else 0
        score = (overflow_count, len(offsets), _cohesive_penalty(text, offsets, language),
                 _boundary_penalty(text, offsets, language, extreme_imbalance=extreme_imbalance),
                 lexical_penalty, problems, max(widths), sum((width - mean) ** 2 for width in widths), offsets)
        candidates.append((score, VisualLayout(offsets, metrics)))
    if not candidates:
        if one_line_only:
            raise LayoutError("Shared Chinese text cannot fit one visual line at the fixed font size.")
        raise LayoutError("Authoritative text cannot fit two visual lines at the fixed font size.")
    return min(candidates, key=lambda item: item[0])[1]


def layout_english(
    source_cue: FinalCueDTO, scaled_style: RenderScaledStyleDTO, safe_area: RenderBoundsDTO,
    measurer: FontMeasurer, segmenter: GraphemeSegmenter,
) -> VisualLayout:
    return choose_visual_layout(source_cue.english_text, "english", scaled_style.english_font_size,
                                scaled_style.english_outline_width, scaled_style.shadow,
                                safe_area.right - safe_area.left, measurer, segmenter)


def layout_cue(
    source_cue: FinalCueDTO, scaled_style: RenderScaledStyleDTO, safe_area: RenderBoundsDTO,
    measurer: FontMeasurer, segmenter: GraphemeSegmenter,
    *, english: VisualLayout | None = None, max_en_lines: int | None = None,
) -> RenderCueDTO:
    if not isinstance(source_cue, FinalCueDTO) or not isinstance(scaled_style, RenderScaledStyleDTO) or not isinstance(safe_area, RenderBoundsDTO):
        raise ValueError("layout_cue requires typed source cue, scaled style and safe area")
    width = safe_area.right - safe_area.left
    shared = source_cue.chinese_display_group_id is not None
    chinese = choose_visual_layout(source_cue.chinese_text, "chinese", scaled_style.chinese_font_size,
                                   scaled_style.chinese_outline_width, scaled_style.shadow, width, measurer, segmenter,
                                   one_line_only=shared)
    if english is None:
        english = layout_english(source_cue, scaled_style, safe_area, measurer, segmenter)
    if shared and (chinese.break_offsets or max_en_lines is None):
        raise LayoutError("Shared Chinese needs one line and the full group's maximum English line count.")
    if max_en_lines is None:
        max_en_lines = len(english.metrics)
    if not len(english.metrics) <= max_en_lines <= scaled_style.maximum_english_lines:
        raise LayoutError("The English line count exceeds the reserved group height.")
    metrics = (*chinese.metrics, *english.metrics)
    empty_lines = max_en_lines - len(english.metrics)
    block_width = max(metric.width for metric in metrics)
    block_height = (sum(metric.height for metric in metrics) + scaled_style.zh_en_gap
                    + empty_lines * english_line_pitch(scaled_style))
    if len(metrics) + empty_lines > scaled_style.maximum_total_lines or block_height > safe_area.bottom - safe_area.top:
        raise LayoutError("The selected bilingual visual lines exceed the fixed safe height.")
    left = (scaled_style.play_res_x - block_width) / 2
    bounds = RenderBoundsDTO(left, safe_area.bottom - block_height, left + block_width, safe_area.bottom)
    if not safe_area.contains(bounds):
        raise LayoutError("The selected bilingual visual lines exceed the fixed safe area.")
    start, end = project_ass_time_ms(source_cue.start_ms), project_ass_time_ms(source_cue.end_ms)
    try:
        result = RenderCueDTO(
            source_cue.id, source_cue.start_ms, source_cue.end_ms, start, end,
            start - source_cue.start_ms, end - source_cue.end_ms,
            hashlib.sha256(source_cue.chinese_text.encode("utf-8")).hexdigest(),
            hashlib.sha256(source_cue.english_text.encode("utf-8")).hexdigest(),
            chinese.break_offsets, english.break_offsets, chinese.metrics, english.metrics, bounds,
            chinese_display_group_id=source_cue.chinese_display_group_id,
            chinese_margin_v_english_lines=max_en_lines,
        )
    except ValueError as error:
        raise LayoutError("The authoritative cue has no valid ASS timing projection.") from error
    result.visual_lines(source_cue)
    return result


def build_render_plan(
    *, asset_id: str, inputs: Mapping[str, RenderArtifactEvidenceDTO], input_media: RenderMediaDTO,
    source_plan: FinalBilingualDraftDTO, profile: RenderProfileDTO, font: RenderFontIdentityDTO,
    tools: RenderToolsDTO, measurer: FontMeasurer, segmenter: GraphemeSegmenter,
) -> SubtitleRenderPlanDTO:
    if not isinstance(source_plan, FinalBilingualDraftDTO) or not isinstance(input_media, RenderMediaDTO) or not isinstance(font, RenderFontIdentityDTO):
        raise ValueError("render plan requires typed source, media and font identity")
    measurement_identities = font.measurement_adapter_version.split(";")
    if not isinstance(segmenter.version, str) or not segmenter.version or segmenter.version not in measurement_identities:
        raise ValueError("font measurement identity must bind the grapheme segmentation version")
    if UNICODE_CLASSIFICATION_VERSION not in measurement_identities:
        raise ValueError("font measurement identity must bind the runtime Unicode classification version")
    style, safe = scale_profile(profile, input_media.video.width, input_media.video.height)
    cues = []
    for group in chinese_display_groups(source_plan.cues):
        english = tuple(layout_english(cue, style, safe, measurer, segmenter) for cue in group)
        max_en_lines = max(len(layout.metrics) for layout in english)
        cues.extend(layout_cue(cue, style, safe, measurer, segmenter, english=layout, max_en_lines=max_en_lines)
                    for cue, layout in zip(group, english))
    try:
        result = SubtitleRenderPlanDTO(asset_id, inputs, input_media, profile, profile.sha256,
                                       font, tools, style, safe, tuple(cues))
        result.validate_against_subtitle_plan(source_plan)
    except ValueError as error:
        raise LayoutError("The visual plan does not preserve a valid original/ASS media timeline.") from error
    return result
