"""Select deterministic preview intervals from in-memory inspection evidence."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, replace
from hashlib import sha256

from archive_core.interfaces.bilingual import chinese_display_groups
from archive_core.interfaces.bilingual_timing import chinese_half_units

from .models import CueRecord, PreflightCueMetric, PreviewClipCandidate
from .statistics import postprocessing_window_changed


_RISK_FILENAMES = {
    "layout_extreme": "layout",
    "reading_flash_extreme": "reading",
    "number_unit_cross_screen": "numbers",
    "adr0033_style_residual": "style",
    "adr0034_postprocessing_change": "postprocessing",
}
_MIN_RISK_MS = 8_000
_MAX_RISK_MS = 15_000
_MAX_MERGED_RISK_MS = 30_000
_MIN_CONTINUOUS_MS = 30_000
_MAX_CONTINUOUS_MS = 45_000
_TOTAL_BUDGET_MS = 240_000


@dataclass(frozen=True)
class _RiskTarget:
    dimension: str
    start_ms: int
    end_ms: int
    cue_ids: tuple[str, ...]
    codes: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class _RiskWindow:
    start_ms: int
    end_ms: int
    targets: tuple[_RiskTarget, ...]


def _cue_target(dimension: str, cue: CueRecord, code: str, reason: str) -> _RiskTarget:
    return _RiskTarget(dimension, cue.start_ms, cue.final_end_ms, (cue.cue_id,), (code,), reason)


def _layout_targets(
    metrics: tuple[PreflightCueMetric, ...], cues_by_id: dict[str, CueRecord]
) -> list[_RiskTarget]:
    if not metrics:
        return []
    four_line = sorted(
        (m for m in metrics if m.chinese_line_count + m.english_line_count == 4),
        key=lambda m: (m.start_ms, m.cue_id),
    )
    four_line_ids = {m.cue_id for m in four_line}
    widest_chinese = min(metrics, key=lambda m: (
        -m.max_chinese_width, m.cue_id not in four_line_ids, m.start_ms, m.cue_id,
    ))
    widest_english = min(metrics, key=lambda m: (
        -m.max_english_width, m.cue_id not in four_line_ids, m.start_ms, m.cue_id,
    ))
    # Reserve the first two distinct cue slots in signal order. A four-line cue
    # can share a slot with either width extreme.
    signals = [
        (widest_chinese, "widest_chinese_line", "Widest Chinese line"),
        (widest_english, "widest_english_line", "Widest English line"),
        *((m, "four_line_layout", "Four-line layout") for m in four_line),
    ]
    selected: dict[str, _RiskTarget] = {}
    for metric, code, reason in signals:
        cue_id = metric.cue_id
        if cue_id in selected:
            old = selected[cue_id]
            selected[cue_id] = replace(old, codes=(*old.codes, code), reason=f"{old.reason}. {reason}")
        elif len(selected) < 2:
            cue = cues_by_id.get(cue_id)
            start, end = (cue.start_ms, cue.final_end_ms) if cue else (metric.start_ms, metric.end_ms)
            selected[cue_id] = _RiskTarget("layout_extreme", start, end, (cue_id,), (code,), reason)
    return list(selected.values())


def _reading_targets(cues: tuple[CueRecord, ...]) -> list[_RiskTarget]:
    positive = [cue for cue in cues if cue.final_end_ms > cue.start_ms]
    if not positive:
        return []
    groups = [group for group in chinese_display_groups(cues) if group[-1].final_end_ms > group[0].start_ms]
    shortest = min(positive, key=lambda cue: (
        cue.final_end_ms - cue.start_ms, cue.start_ms, cue.cue_id,
    ))
    dimension = "reading_flash_extreme"
    targets = []
    if groups:
        fastest = min(groups, key=lambda group: (
            -chinese_half_units(group[0].chinese_text) / (group[-1].final_end_ms - group[0].start_ms),
            group[0].start_ms, group[0].cue_id,
        ))
        targets.append(_RiskTarget(
            dimension, fastest[0].start_ms, fastest[-1].final_end_ms, tuple(cue.cue_id for cue in fastest),
            ("highest_chinese_cps",), "Highest Chinese reading speed",
        ))
    if shortest.final_end_ms - shortest.start_ms < 834:
        targets.append(_cue_target(dimension, shortest, "short_cue", "Shortest cue under 834 ms"))
    return targets


def _hit_targets(
    hits: list[dict], dimension: str, reason: str, default_code: str,
    cues_by_id: dict[str, CueRecord],
) -> list[_RiskTarget]:
    targets = []
    seen = set()
    for hit in sorted(hits, key=lambda row: (row["start_ms"], row["end_ms"], row["cue_id"])):
        cue_id = hit["cue_id"]
        if cue_id in seen:
            continue
        cue = cues_by_id.get(cue_id)
        start, end = (cue.start_ms, cue.final_end_ms) if cue else (hit["start_ms"], hit["end_ms"])
        targets.append(_RiskTarget(dimension, start, end, (cue_id,), tuple(hit.get("codes", (default_code,))), reason))
        seen.add(cue_id)
        if len(targets) == 2:
            break
    return targets


def _word_number(word_id: str | None) -> int | None:
    if isinstance(word_id, str) and word_id.startswith("w") and word_id[1:].isascii() and word_id[1:].isdecimal():
        return int(word_id[1:])
    return None


def _postprocessing_targets(
    windows: list[dict], cues: tuple[CueRecord, ...], sentences: tuple[dict, ...]
) -> list[_RiskTarget]:
    targets = []
    for window in windows:
        if len(targets) == 2 and window.get("pass") != 2:
            continue
        if not postprocessing_window_changed(window):
            continue
        first_word = _word_number(window.get("first_word_id"))
        last_word = _word_number(window.get("last_word_id"))
        cue_ids = set(window.get("cue_ids", ()))
        if first_word is not None and last_word is not None:
            for cue in cues:
                if cue.word_ids:
                    first, last = _word_number(cue.word_ids[0]), _word_number(cue.word_ids[-1])
                    if first is not None and last is not None and first <= last_word and last >= first_word:
                        cue_ids.add(cue.cue_id)
        matched = [cue for cue in cues if cue.cue_id in cue_ids]
        start, end = window.get("start_ms"), window.get("end_ms")
        if type(start) is not int or type(end) is not int:
            starts = [cue.start_ms for cue in matched]
            ends = [cue.final_end_ms for cue in matched]
            # A word omitted from the display may still be present at a source
            # sentence edge and should remain audible in the preview.
            if first_word is not None and last_word is not None:
                for sentence in sentences:
                    if _word_number(sentence.get("first_word_id")) == first_word:
                        starts.append(sentence["start_ms"])
                    if _word_number(sentence.get("last_word_id")) == last_word:
                        ends.append(sentence["end_ms"])
            if not starts or not ends:
                continue
            start, end = min(starts), max(ends)
        elif matched:
            start = min(start, min(cue.start_ms for cue in matched))
            end = max(end, max(cue.final_end_ms for cue in matched))
        if start < end:
            if not cue_ids:
                cue_ids = {cue.cue_id for cue in cues if cue.start_ms < end and cue.final_end_ms > start}
            targets.append(_RiskTarget(
                "adr0034_postprocessing_change", start, end,
                tuple(sorted(cue_ids)), tuple(window.get("triggers") or ("postprocessing_change",)),
                "Applied ADR-0038 Chinese display merge" if window.get("pass") == 2
                else "Applied ADR-0034 postprocessing change",
            ))
            if len(targets) >= 2 and any("display_merge" in target.codes for target in targets):
                break
    # Keep a representative applied merge even when Pass 1 has many earlier edits.
    merge_index = next((i for i, target in enumerate(targets) if "display_merge" in target.codes), None)
    if merge_index is not None and merge_index >= 2:
        return [targets[0], targets[merge_index]]
    return targets[:2]


def _snap(boundaries: tuple[int, ...], desired: int, lower: int, upper: int) -> int:
    first = bisect_left(boundaries, lower)
    last = bisect_right(boundaries, upper)
    if first == last:
        return min(max(lower, desired), upper)
    right = bisect_left(boundaries, desired, first, last)
    nearby = boundaries[max(first, right - 1):min(last, right + 1)]
    return min(nearby, key=lambda boundary: (abs(boundary - desired), boundary))


def _safe_clip_bounds(
    preferred: tuple[int, int], start_bounds: tuple[int, int], end_bounds: tuple[int, int],
    minimum: int, maximum: int, display_spans: tuple[tuple[int, int], ...],
) -> tuple[int, int] | None:
    def is_safe(time: int) -> bool:
        return not any(first < time < last for first, last in local_spans)

    start_min, start_max = start_bounds
    end_min, end_max = end_bounds
    local_spans = [(first, last) for first, last in display_spans
                   if first < end_max and start_min < last]
    desired_start, desired_end = preferred
    if is_safe(desired_start) and is_safe(desired_end):
        return preferred

    # Feasibility changes at the group edges and those edges shifted by a clip length bound.
    edges = {time for span in local_spans for time in span}
    starts = {desired_start, start_min, start_max, *edges}
    for edge in (*edges, end_min, end_max, desired_end):
        starts.update((edge - minimum, edge - maximum))
    choices = []
    for start in starts:
        if not start_min <= start <= start_max or not is_safe(start):
            continue
        lower, upper = max(end_min, start + minimum), min(end_max, start + maximum)
        if lower > upper:
            continue
        end = min(max(desired_end, lower), upper)
        for first, last in local_spans:
            if first < end < last:
                ends = [edge for edge in (first, last) if lower <= edge <= upper]
                if not ends:
                    break
                end = min(ends, key=lambda edge: (abs(edge - desired_end), -edge))
                choices.append((start, end))
                break
        else:
            choices.append((start, end))
    return min(choices, key=lambda bounds: (
        abs(bounds[0] - desired_start) + abs(bounds[1] - desired_end),
        bounds[0], -bounds[1],
    ), default=None)


def _risk_bounds(
    start: int, end: int, duration_ms: int,
    sentence_starts: tuple[int, ...], sentence_ends: tuple[int, ...],
    limit_ms: int, display_spans: tuple[tuple[int, int], ...],
) -> tuple[int, int] | None:
    minimum = min(duration_ms, _MIN_RISK_MS)
    maximum = max(limit_ms, end - start)
    desired_length = min(duration_ms, maximum, max(minimum, end - start + 6_000))
    desired_start = min(max(0, start - (desired_length - (end - start)) // 2), duration_ms - desired_length)
    desired_end = desired_start + desired_length
    left = _snap(sentence_starts, desired_start, max(0, end - maximum), min(start, duration_ms - minimum))
    right = _snap(sentence_ends, desired_end, max(end, left + minimum), min(duration_ms, left + maximum))
    return _safe_clip_bounds((left, right), (0, start), (end, duration_ms),
                             minimum, maximum, display_spans)


def _risk_windows(
    targets: list[_RiskTarget], duration_ms: int,
    sentence_starts: tuple[int, ...], sentence_ends: tuple[int, ...],
    display_spans: tuple[tuple[int, int], ...],
) -> list[_RiskWindow]:
    windows = []
    for target in targets:
        start, end = max(0, target.start_ms), min(duration_ms, target.end_ms)
        if start >= end:
            continue
        target = replace(target, start_ms=start, end_ms=end)
        bounds = _risk_bounds(start, end, duration_ms, sentence_starts, sentence_ends,
                              _MAX_RISK_MS, display_spans)
        if bounds is not None:
            windows.append(_RiskWindow(*bounds, (target,)))

    merged: list[_RiskWindow] = []
    latest_expanded_end = 0
    for window in sorted(windows, key=lambda item: (item.start_ms, item.end_ms)):
        if merged and window.start_ms - latest_expanded_end <= 10_000:
            previous = merged[-1]
            combined = (*previous.targets, *window.targets)
            start = min(target.start_ms for target in combined)
            end = max(target.end_ms for target in combined)
            if end - start <= _MAX_MERGED_RISK_MS:
                ceiling = _MAX_RISK_MS if end - start <= _MAX_RISK_MS else _MAX_MERGED_RISK_MS
                left, right = min(previous.start_ms, window.start_ms), max(previous.end_ms, window.end_ms)
                if right - left > ceiling:
                    bounds = _risk_bounds(start, end, duration_ms, sentence_starts, sentence_ends,
                                          ceiling, display_spans)
                else:
                    bounds = left, right
                if bounds is not None:
                    merged[-1] = _RiskWindow(*bounds, combined)
                    # Context trimming must not change the gap to the next expanded window.
                    latest_expanded_end = max(latest_expanded_end, window.end_ms)
                    continue
        merged.append(window)
        latest_expanded_end = window.end_ms
    return merged


def _continuous_bounds(
    asset_id: str, index: int, left: int, right: int, remaining_ms: int,
    starts: tuple[int, ...], ends: tuple[int, ...],
    display_spans: tuple[tuple[int, int], ...],
) -> tuple[int, int] | None:
    maximum = min(_MAX_CONTINUOUS_MS, right - left, remaining_ms - (3 - index) * _MIN_CONTINUOUS_MS)
    seed = sha256(f"{asset_id}:{index}".encode()).digest()
    length = _MIN_CONTINUOUS_MS + int.from_bytes(seed[:8], "big") % (maximum - _MIN_CONTINUOUS_MS + 1)
    desired_start = left + int.from_bytes(seed[8:16], "big") % (right - left - length + 1)
    desired_end = desired_start + length
    start = _snap(starts, desired_start, max(left, desired_start - 3_000),
                  min(right - _MIN_CONTINUOUS_MS, desired_start + 3_000))
    end = _snap(ends, desired_end, max(start + _MIN_CONTINUOUS_MS, desired_end - 3_000),
                min(right, start + maximum, desired_end + 3_000))
    return _safe_clip_bounds((start, end), (left, right - _MIN_CONTINUOUS_MS), (left, right),
                             _MIN_CONTINUOUS_MS, maximum, display_spans)


def select_preview_clips(
    *, asset_id: str, duration_ms: int, cues: tuple[CueRecord, ...],
    alignment_sentences: tuple[dict, ...], cue_metrics: tuple[PreflightCueMetric, ...],
    style_hits: list[dict], number_mismatch_hits: list[dict], postprocessing_windows: list[dict],
) -> tuple[PreviewClipCandidate, ...]:
    """Return a whole short preview or budgeted risk and continuous samples."""
    ordered = tuple(sorted(cues, key=lambda cue: (cue.start_ms, cue.cue_id)))
    if duration_ms < 300_000:
        return (PreviewClipCandidate(
            "clip_01", "full", "full_preview", "Full preview for media shorter than five minutes",
            0, duration_ms, "clip_01_full_preview.mp4", tuple(cue.cue_id for cue in ordered), (),
        ),)

    merged_groups = tuple(group for group in chinese_display_groups(cues) if len(group) > 1)
    display_spans = tuple((group[0].start_ms, group[-1].final_end_ms) for group in merged_groups)
    sentence_starts = tuple(sorted({sentence["start_ms"] for sentence in alignment_sentences}))
    sentence_ends = tuple(sorted({sentence["end_ms"] for sentence in alignment_sentences}))
    cues_by_id = {cue.cue_id: cue for cue in ordered}
    cue_order = {cue.cue_id: index for index, cue in enumerate(ordered)}
    targets = [
        *_layout_targets(cue_metrics, cues_by_id),
        *_reading_targets(cues),
        *_hit_targets(
            number_mismatch_hits, "number_unit_cross_screen", "Possible bilingual number mismatch",
            "number_mismatch", cues_by_id,
        ),
        *_hit_targets(
            style_hits, "adr0033_style_residual", "ADR-0033 style violation", "style_violation", cues_by_id,
        ),
        *_postprocessing_targets(postprocessing_windows, ordered, alignment_sentences),
    ]
    for index, target in enumerate(targets):
        for group, (first, last) in zip(merged_groups, display_spans):
            if first < target.end_ms and target.start_ms < last:
                target = replace(
                    target, start_ms=min(first, target.start_ms), end_ms=max(last, target.end_ms),
                    cue_ids=tuple(sorted(set(target.cue_ids) | {cue.cue_id for cue in group},
                                         key=lambda cue_id: (cue_order.get(cue_id, len(ordered)), cue_id))),
                )
        targets[index] = target

    clips = []
    remaining_ms = _TOTAL_BUDGET_MS
    for window in _risk_windows(targets, duration_ms, sentence_starts, sentence_ends, display_spans):
        length = window.end_ms - window.start_ms
        if length > remaining_ms - 3 * _MIN_CONTINUOUS_MS:
            continue
        clip_id = f"clip_{len(clips) + 1:02d}"
        dimension = window.targets[0].dimension
        clips.append(PreviewClipCandidate(
            clip_id, "A", dimension, ". ".join(dict.fromkeys(target.reason for target in window.targets)),
            window.start_ms, window.end_ms, f"{clip_id}_risk_{_RISK_FILENAMES[dimension]}.mp4",
            tuple(dict.fromkeys(cue_id for target in window.targets for cue_id in target.cue_ids)),
            tuple(dict.fromkeys(code for target in window.targets for code in target.codes)),
        ))
        remaining_ms -= length

    exclusion = 300_000 if duration_ms > 900_000 else (duration_ms + 9) // 10
    body = duration_ms - 2 * exclusion
    starts = tuple(sorted(set(sentence_starts) | {cue.start_ms for cue in ordered}))
    ends = tuple(sorted(set(sentence_ends) | {cue.final_end_ms for cue in ordered}))
    for index in range(1, 4):
        left = exclusion + body * (index - 1) // 3
        right = exclusion + body * index // 3
        bounds = _continuous_bounds(asset_id, index, left, right, remaining_ms, starts, ends, display_spans)
        if bounds is None:
            continue
        start, end = bounds
        clip_id = f"clip_{len(clips) + 1:02d}"
        clips.append(PreviewClipCandidate(
            clip_id, "B", "continuous_viewing", f"Continuous preview from body third {index}",
            start, end, f"{clip_id}_continuous_{index}.mp4",
            tuple(cue.cue_id for cue in ordered if cue.start_ms < end and cue.final_end_ms > start), (),
        ))
        remaining_ms -= end - start
    return tuple(clips)
