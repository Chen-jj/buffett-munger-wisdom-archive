"""Risk-score ranked review queue, unbiased Cat-B sampling, and timeline risk markers (ADR-0041)."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Mapping
from dataclasses import dataclass, replace
from hashlib import sha256
import re

from archive_core.interfaces.bilingual import chinese_display_groups
from archive_core.interfaces.bilingual_timing import chinese_half_units

from .models import (
    CueRecord,
    InternalPauseSignal,
    NumberAdditionSignal,
    PreflightCueMetric,
    PreviewClipCandidate,
)
from .statistics import postprocessing_window_changed


_MIN_RISK_MS = 8_000
_MAX_RISK_MS = 15_000
_MAX_MERGED_RISK_MS = 30_000
_MIN_CONTINUOUS_MS = 30_000
_MAX_CONTINUOUS_MS = 45_000
_TOTAL_BUDGET_MS = 240_000

_CAT_A_TARGET_LIMIT = 15
_CONTEXT_NEIGHBORS = 2

_RULE_PRIORITY_SCORE = {
    "R1": 100.0,
    "R2": 98.0,
    "R3": 97.0,
    "R4": 96.0,
    "R5": 95.0,
    "R6": 95.0,
    "R7": 95.0,
    "R10": 94.0,
    "R8": 92.0,
    "R12": 90.0,
    "R11": 88.0,
    "R9": 86.0,
    "R13": 85.0,
    "S1_LINT": 70.0,
}

_RULE_LABELS = {
    "R1": "R1 词级覆盖/溯源红线",
    "R2": "R2 时间轴重叠/越界红线",
    "R3": "R3 说话人/章节隔离红线",
    "R4": "R4 双语契约红线",
    "R5": "R5 字体缺字红线",
    "R6": "R6 安全区/行数红线",
    "R7": "R7 成片音画一致性红线",
    "R8": "R8 中文未译小写英文",
    "R9": "R9 源码脏符号/编辑旁注",
    "R10": "R10 官网稿大段丢词",
    "R11": "R11 句内极端静音/首词陷阱",
    "R12": "R12 中英数字/百分比失配",
    "R13": "R13 Pass 1 Refiner 回退",
    "S1_LINT": "S1 ADR-0033 样式规范",
}


def _array(value: object) -> tuple | list:
    return value if isinstance(value, (tuple, list)) else ()


def _cue_summary_row(
    cue: CueRecord,
    metrics_by_id: dict[str, PreflightCueMetric],
    *,
    highlight_tokens: list[str] | None = None,
    pause_detail: dict | None = None,
) -> dict:
    dur = max(1, cue.final_end_ms - cue.start_ms)
    zh_cps = round(chinese_half_units(cue.chinese_text) * 500.0 / dur, 2)
    metric = metrics_by_id.get(cue.cue_id)
    row = {
        "cue_id": cue.cue_id,
        "start_ms": cue.start_ms,
        "end_ms": cue.final_end_ms,
        "base_end_ms": cue.base_end_ms,
        "english_text": cue.english_text,
        "chinese_text": cue.chinese_text,
        "word_ids": list(cue.word_ids),
        "chinese_display_group_id": cue.chinese_display_group_id,
        "zh_cps": zh_cps,
        "chinese_line_count": metric.chinese_line_count if metric else None,
        "english_line_count": metric.english_line_count if metric else None,
    }
    if highlight_tokens:
        row["highlight_tokens"] = highlight_tokens
    if pause_detail:
        row["pause_detail"] = pause_detail
    return row


def _build_upstream_evidence_index(
    fusion_data: Mapping | None,
    aligned_asr_data: Mapping | None,
    postprocessing_report: Mapping | None,
    postprocessing_diffs: list[dict] | None,
) -> dict:
    asr_by_id = {
        str(row["id"]): row
        for row in _array((aligned_asr_data or {}).get("words"))
        if isinstance(row, Mapping) and row.get("id")
    }
    ot_by_id = {
        str(row["id"]): row
        for row in _array((fusion_data or {}).get("official_tokens"))
        if isinstance(row, Mapping) and row.get("id")
    }
    fw_by_id = {
        str(row["id"]): row
        for row in _array((fusion_data or {}).get("words"))
        if isinstance(row, Mapping) and row.get("id")
    }

    pass1_by_cue: dict[str, list[dict]] = {}
    for diff in (postprocessing_diffs or ()):
        if not isinstance(diff, Mapping) or diff.get("pass") == 2:
            continue
        judge = diff.get("judge_decision") if isinstance(diff.get("judge_decision"), Mapping) else {}
        item = {
            "window_id": diff.get("window_id"),
            "triggers": list(diff.get("triggers") or ()),
            "decision": judge.get("decision"),
            "guidance": judge.get("guidance") or judge.get("reason") or "",
            "retained_initial_draft": diff.get("retained_initial_draft") is True,
            "before_chinese": diff.get("before_chinese", ""),
            "after_chinese": diff.get("after_chinese", ""),
            "before_english": diff.get("before_english", ""),
            "after_english": diff.get("after_english", ""),
            "text_changed": bool(diff.get("text_changed")),
            "boundary_changed": bool(diff.get("boundary_changed")),
            "cue_ids": list(diff.get("cue_ids") or ()),
        }
        for cid in item["cue_ids"]:
            pass1_by_cue.setdefault(cid, []).append(item)

    pass2_by_cue: dict[str, list[dict]] = {}
    dm = (postprocessing_report or {}).get("display_merge")
    if isinstance(dm, Mapping):
        for group in _array(dm.get("groups")):
            if not isinstance(group, Mapping):
                continue
            action = str(group.get("action") or "")
            fallback_reason = group.get("fallback_reason")
            cue_ids: list[str] = []
            before_zh = ""
            after_zh = ""
            for cand in _array(group.get("candidates")):
                if isinstance(cand, Mapping):
                    cue_ids.extend(str(c) for c in _array(cand.get("chunk_ids")) if isinstance(c, str))
                    if not before_zh and cand.get("before_chinese"):
                        before_zh = str(cand["before_chinese"])
            for merge_row in _array(group.get("merges")):
                if isinstance(merge_row, Mapping):
                    cue_ids.extend(str(c) for c in _array(merge_row.get("chunk_ids")) if isinstance(c, str))
                    if merge_row.get("before_chinese"):
                        before_zh = str(merge_row["before_chinese"])
                    if merge_row.get("chinese_text"):
                        after_zh = str(merge_row["chinese_text"])
            unique_cids = list(dict.fromkeys(cue_ids))
            item = {
                "group_id": group.get("group_id"),
                "action": action,
                "fallback_reason": fallback_reason,
                "before_chinese": before_zh,
                "after_chinese": after_zh,
                "cue_ids": unique_cids,
            }
            for cid in unique_cids:
                pass2_by_cue.setdefault(cid, []).append(item)

    return {
        "asr_by_id": asr_by_id,
        "ot_by_id": ot_by_id,
        "fw_by_id": fw_by_id,
        "pass1_by_cue": pass1_by_cue,
        "pass2_by_cue": pass2_by_cue,
    }


def _collect_cue_fusion_evidence(cues: list[CueRecord], index: dict) -> dict:
    fw_by_id = index["fw_by_id"]
    asr_by_id = index["asr_by_id"]
    ot_by_id = index["ot_by_id"]
    words_detail = []
    divergences = []
    min_score = None
    scores = []
    for cue in cues:
        for wid in cue.word_ids:
            fw = fw_by_id.get(wid)
            if not fw:
                continue
            asr_ids = list(_array(fw.get("asr_word_ids")))
            ot_ids = list(_array(fw.get("official_token_ids")))
            asr_texts = [str(asr_by_id[aid].get("text") or "") for aid in asr_ids if aid in asr_by_id]
            asr_scores = [
                float(asr_by_id[aid]["alignment_score"])
                for aid in asr_ids
                if aid in asr_by_id and isinstance(asr_by_id[aid].get("alignment_score"), (int, float))
            ]
            ot_texts = [str(ot_by_id[oid].get("text") or "") for oid in ot_ids if oid in ot_by_id]
            score = round(min(asr_scores), 3) if asr_scores else None
            if score is not None:
                scores.append(score)
                min_score = score if min_score is None else min(min_score, score)
            match_type = str(fw.get("match_type") or "")
            entry = {
                "word_id": wid,
                "final_text": str(fw.get("text") or ""),
                "official_text": " ".join(ot_texts),
                "asr_text": " ".join(asr_texts),
                "match_type": match_type,
                "alignment_score": score,
            }
            words_detail.append(entry)
            if match_type in {"substitution", "asr_only", "official_only"} or (score is not None and score < 0.45):
                divergences.append(entry)
    return {
        "official_text": " ".join(w["official_text"] for w in words_detail if w["official_text"]),
        "asr_text": " ".join(w["asr_text"] for w in words_detail if w["asr_text"]),
        "min_alignment_score": min_score,
        "mean_alignment_score": round(sum(scores) / len(scores), 3) if scores else None,
        "divergences": divergences[:12],
    }


def _collect_upstream_evidence(
    target_cues: list[CueRecord],
    index: dict,
    *,
    dropped_official: list[dict] | None = None,
) -> dict:
    fusion_ev = _collect_cue_fusion_evidence(target_cues, index)
    if dropped_official:
        fusion_ev["dropped_official"] = dropped_official
    pass1_seen = {}
    pass2_seen = {}
    for cue in target_cues:
        for item in index["pass1_by_cue"].get(cue.cue_id, ()):
            pass1_seen[item.get("window_id") or id(item)] = item
        for item in index["pass2_by_cue"].get(cue.cue_id, ()):
            pass2_seen[item.get("group_id") or id(item)] = item
    return {
        "fusion": fusion_ev,
        "pass1": list(pass1_seen.values()),
        "pass2": list(pass2_seen.values()),
    }


def _context_slices(
    ordered_cues: tuple[CueRecord, ...],
    cue_order: dict[str, int],
    target_cue_ids: list[str],
    metrics_by_id: dict[str, PreflightCueMetric],
) -> tuple[list[dict], list[dict]]:
    positions = [cue_order[cid] for cid in target_cue_ids if cid in cue_order]
    if not positions:
        return [], []
    first_pos, last_pos = min(positions), max(positions)
    before = [
        _cue_summary_row(ordered_cues[idx], metrics_by_id)
        for idx in range(max(0, first_pos - _CONTEXT_NEIGHBORS), first_pos)
    ]
    after = [
        _cue_summary_row(ordered_cues[idx], metrics_by_id)
        for idx in range(last_pos + 1, min(len(ordered_cues), last_pos + 1 + _CONTEXT_NEIGHBORS))
    ]
    return before, after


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
    local_spans = [(first, last) for first, last in display_spans if first < end_max and start_min < last]
    desired_start, desired_end = preferred
    if is_safe(desired_start) and is_safe(desired_end):
        return preferred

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


def _cat_b_segments(
    *,
    asset_id: str,
    duration_ms: int,
    ordered_cues: tuple[CueRecord, ...],
    alignment_sentences: tuple[dict, ...],
    display_spans: tuple[tuple[int, int], ...],
) -> list[tuple[int, int, int]]:
    """Draw 3-4 unbiased contiguous segments (4-6 min total on long videos), avoiding head/tail."""
    if duration_ms <= 0:
        return []
    if duration_ms < 300_000:
        return [(1, 0, duration_ms)]

    exclusion = 300_000 if duration_ms > 900_000 else (duration_ms + 9) // 10
    body = duration_ms - 2 * exclusion
    # For long videos (>= 30 min), draw 4 segments of 65-85s (~5 min total); else 3 segments of 30-45s.
    if duration_ms >= 1_800_000:
        segment_count = 4
        min_len, max_len = 65_000, 85_000
    else:
        segment_count = 3
        min_len, max_len = _MIN_CONTINUOUS_MS, _MAX_CONTINUOUS_MS

    sentence_starts = {s["start_ms"] for s in alignment_sentences if type(s.get("start_ms")) is int}
    sentence_ends = {s["end_ms"] for s in alignment_sentences if type(s.get("end_ms")) is int}
    starts = tuple(sorted(sentence_starts | {cue.start_ms for cue in ordered_cues}))
    ends = tuple(sorted(sentence_ends | {cue.final_end_ms for cue in ordered_cues}))

    segments = []
    for index in range(1, segment_count + 1):
        left = exclusion + body * (index - 1) // segment_count
        right = exclusion + body * index // segment_count
        available = right - left
        if available < _MIN_CONTINUOUS_MS:
            continue
        seg_min = min(min_len, available)
        seg_max = min(max_len, available)
        seed = sha256(f"{asset_id}:cat_b:{index}".encode()).digest()
        length = seg_min + int.from_bytes(seed[:8], "big") % (seg_max - seg_min + 1)
        desired_start = left + int.from_bytes(seed[8:16], "big") % max(1, (available - length + 1))
        desired_end = desired_start + length
        start = _snap(starts, desired_start, max(left, desired_start - 3_000), min(right - seg_min, desired_start + 3_000))
        end = _snap(ends, desired_end, max(start + seg_min, desired_end - 3_000), min(right, start + seg_max, desired_end + 3_000))
        bounds = _safe_clip_bounds((start, end), (left, right - seg_min), (left, right), seg_min, seg_max, display_spans)
        if bounds is not None:
            segments.append((index, bounds[0], bounds[1]))
    return segments


def build_review_queue(
    *,
    asset_id: str,
    duration_ms: int,
    cues: tuple[CueRecord, ...],
    alignment_sentences: tuple[dict, ...],
    cue_metrics: tuple[PreflightCueMetric, ...],
    findings: list[dict],
    s1_lint_findings: list[dict],
    s1_pause_signals: tuple[InternalPauseSignal, ...],
    s1_number_signals: tuple[NumberAdditionSignal, ...] = (),
    fusion_data: Mapping | None = None,
    aligned_asr_data: Mapping | None = None,
    postprocessing_report: Mapping | None = None,
    postprocessing_diffs: list[dict] | None = None,
    cat_a_limit: int = _CAT_A_TARGET_LIMIT,
) -> dict:
    """Build ADR-0041 risk-score ranked review cards (Must-Review, Cat-A Top 12-15, Cat-B) + timeline markers."""
    ordered = tuple(sorted(cues, key=lambda cue: (cue.start_ms, cue.cue_id)))
    cues_by_id = {cue.cue_id: cue for cue in ordered}
    cue_order = {cue.cue_id: idx for idx, cue in enumerate(ordered)}
    metrics_by_id = {m.cue_id: m for m in cue_metrics}
    groups = chinese_display_groups(ordered)
    cue_to_group: dict[str, tuple[CueRecord, ...]] = {}
    for grp in groups:
        for cue in grp:
            cue_to_group[cue.cue_id] = grp
    merged_groups = tuple(grp for grp in groups if len(grp) > 1)
    display_spans = tuple((grp[0].start_ms, grp[-1].final_end_ms) for grp in merged_groups)

    evidence_index = _build_upstream_evidence_index(
        fusion_data, aligned_asr_data, postprocessing_report, postprocessing_diffs,
    )

    # 1. Must-Review Queue: ALL S0 redlines (R1-R13) + ALL deterministic S1 Lint findings.
    must_buckets: dict[str, dict] = {}
    must_cue_ids_covered: set[str] = set()
    timeline_markers: list[dict] = []

    def _expand_cues(cue_id: str | None, extra_cids: list[str] | None = None) -> list[CueRecord]:
        cid_set = set(extra_cids or ())
        if cue_id:
            cid_set.add(cue_id)
        expanded: dict[str, CueRecord] = {}
        for cid in cid_set:
            if cid in cue_to_group:
                for member in cue_to_group[cid]:
                    expanded[member.cue_id] = member
            elif cid in cues_by_id:
                expanded[cid] = cues_by_id[cid]
        return sorted(expanded.values(), key=lambda c: cue_order.get(c.cue_id, 0))

    combined_must = [
        *[({**f, "_is_s0": True}) for f in findings if f.get("rule_id") != "R7"],
        *[({**f, "_is_s0": False}) for f in s1_lint_findings],
    ]

    for idx, finding in enumerate(combined_must):
        rule_id = str(finding.get("rule_id") or "")
        is_s0 = bool(finding["_is_s0"])
        details = finding.get("details") if isinstance(finding.get("details"), Mapping) else {}
        cue_id = finding.get("cue_id")
        extra_cids = list(details.get("cue_ids") or ())
        target_cues = _expand_cues(cue_id, extra_cids)
        target_cids = [c.cue_id for c in target_cues]

        # Key bucket by primary display group / cue_id (or unique finding index if no cue_id).
        if target_cues:
            bucket_key = target_cues[0].chinese_display_group_id or target_cues[0].cue_id
            # A card has one actionable pause, even when several cues share the display group.
            if rule_id == "R11" and must_buckets.get(bucket_key, {}).get("pause_detail") is not None:
                bucket_key = f"pause:{cue_id}"
        else:
            bucket_key = f"global:{rule_id}:{idx}"

        score = _RULE_PRIORITY_SCORE.get(rule_id, 80.0)
        if rule_id == "R11" and isinstance(details.get("gap_ms"), int):
            score += min(10.0, details["gap_ms"] / 1000.0)
        elif rule_id == "R10" and isinstance(details.get("content_word_count"), int):
            score += min(6.0, details["content_word_count"] * 0.5)

        start_ms = finding.get("start_ms")
        end_ms = finding.get("end_ms")
        if target_cues:
            start_ms = min(c.start_ms for c in target_cues) if start_ms is None else min(start_ms, min(c.start_ms for c in target_cues))
            end_ms = max(c.final_end_ms for c in target_cues) if end_ms is None else max(end_ms, max(c.final_end_ms for c in target_cues))

        bucket = must_buckets.get(bucket_key)
        if bucket is None:
            bucket = {
                "key": bucket_key,
                "is_s0": is_s0,
                "risk_score": score,
                "rule_ids": [],
                "trigger_codes": [],
                "push_reasons": [],
                "target_cues": target_cues,
                "start_ms": start_ms if isinstance(start_ms, int) else 0,
                "end_ms": end_ms if isinstance(end_ms, int) else 0,
                "highlight_tokens": [],
                "pause_detail": None,
                "dropped_official": [],
            }
            must_buckets[bucket_key] = bucket
        else:
            bucket["is_s0"] = bucket["is_s0"] or is_s0
            bucket["risk_score"] = max(bucket["risk_score"], score)
            if isinstance(start_ms, int):
                bucket["start_ms"] = min(bucket["start_ms"], start_ms)
            if isinstance(end_ms, int):
                bucket["end_ms"] = max(bucket["end_ms"], end_ms)

        if rule_id not in bucket["rule_ids"]:
            bucket["rule_ids"].append(rule_id)
        code = str(finding.get("code") or "")
        if code and code not in bucket["trigger_codes"]:
            bucket["trigger_codes"].append(code)
        reason_text = str(finding.get("reason") or _RULE_LABELS.get(rule_id, rule_id))
        if reason_text not in bucket["push_reasons"]:
            bucket["push_reasons"].append(reason_text)
        if rule_id == "R8":
            bucket["highlight_tokens"].extend(str(t) for t in _array(details.get("tokens")))
        elif rule_id == "R9":
            bucket["highlight_tokens"].extend(
                str(a).split(":", 1)[-1] for a in _array(details.get("artifacts"))
            )
        elif rule_id == "R11" and bucket["pause_detail"] is None:
            bucket["pause_detail"] = dict(details)
        elif rule_id == "R10":
            bucket["dropped_official"].append(dict(details))
        must_cue_ids_covered.update(target_cids)

    must_cards: list[dict] = []
    sorted_must = sorted(
        must_buckets.values(),
        key=lambda b: (0 if b["is_s0"] else 1, -b["risk_score"], b["start_ms"], b["key"]),
    )
    for pos, bucket in enumerate(sorted_must, 1):
        card_id = f"must_{pos:03d}"
        tcues = bucket["target_cues"]
        tcids = [c.cue_id for c in tcues]
        before, after = _context_slices(ordered, cue_order, tcids, metrics_by_id)
        tokens = list(dict.fromkeys(bucket["highlight_tokens"]))
        pause_detail = bucket["pause_detail"]
        target_rows = [
            _cue_summary_row(
                c, metrics_by_id,
                highlight_tokens=tokens if tokens else None,
                pause_detail=pause_detail if pause_detail and pause_detail.get("cue_id") == c.cue_id else None,
            )
            for c in tcues
        ]
        card = {
            "card_id": card_id,
            "queue": "must_review",
            "severity": "s0" if bucket["is_s0"] else "s1",
            "risk_score": round(bucket["risk_score"], 1),
            "title": " · ".join(_RULE_LABELS.get(r, r) for r in bucket["rule_ids"]),
            "push_reasons": bucket["push_reasons"],
            "rule_ids": bucket["rule_ids"],
            "trigger_codes": bucket["trigger_codes"],
            "start_ms": bucket["start_ms"],
            "end_ms": bucket["end_ms"],
            "cue_ids": tcids,
            "display_group_id": tcues[0].chinese_display_group_id if tcues else None,
            "pause_detail": pause_detail,
            "target_cues": target_rows,
            "context_before": before,
            "context_after": after,
            "upstream_evidence": _collect_upstream_evidence(
                tcues, evidence_index, dropped_official=bucket["dropped_official"] or None,
            ),
        }
        must_cards.append(card)
        timeline_markers.append({
            "card_id": card_id,
            "queue": "must_review",
            "kind": "s0" if bucket["is_s0"] else "s1_lint",
            "rule_ids": bucket["rule_ids"],
            "start_ms": bucket["start_ms"],
            "end_ms": bucket["end_ms"],
            "risk_score": round(bucket["risk_score"], 1),
            "label": card["title"],
        })

    # 2. Cat-A High-Risk Ranked Queue (Top 12-15 across whole video by risk_score descending)
    s1_pause_by_cue = {sig.cue_id: sig for sig in s1_pause_signals}
    s1_number_by_cue = {sig.cue_id: sig for sig in s1_number_signals}
    scored_groups: list[dict] = []

    for group in groups:
        tcids = [c.cue_id for c in group]
        if any(cid in must_cue_ids_covered for cid in tcids):
            continue
        start_ms = group[0].start_ms
        end_ms = group[-1].final_end_ms
        group_duration_ms = max(1, end_ms - start_ms)
        zh_cps = chinese_half_units(group[0].chinese_text) * 500.0 / group_duration_ms

        score = 0.0
        reasons: list[str] = []
        codes: list[str] = []
        pause_detail = None

        # Signal A: S1 mid-cue pause [2.5s, 3.5s)
        for c in group:
            if c.cue_id in s1_pause_by_cue:
                sig = s1_pause_by_cue[c.cue_id]
                score += 36.0 + (sig.gap_ms - 2500) / 250.0
                reasons.append(f"句内停顿 {sig.gap_ms / 1000:.2f}s（{sig.left_word!r} → {sig.right_word!r}）")
                codes.append("s1_internal_pause")
                pause_detail = sig.to_dict()
                break

        # Signal A2: S1 ZH-only bare small-integer addition (2..4, non-percent)
        for c in group:
            if c.cue_id in s1_number_by_cue:
                num_sig = s1_number_by_cue[c.cue_id]
                score += 20.0
                added_str = ", ".join(num_sig.added_chinese_numbers)
                reasons.append(
                    f"中文补充小整数（+{added_str}，EN={list(num_sig.english_numbers)} vs ZH={list(num_sig.chinese_numbers)}）"
                )
                codes.append("s1_zh_small_number_addition")
                break

        # Signal B: Fusion substitution / low acoustic alignment score
        fusion_ev = _collect_cue_fusion_evidence(list(group), evidence_index)
        divs = fusion_ev["divergences"]
        sub_divs = [d for d in divs if d["match_type"] == "substitution"]
        min_align = fusion_ev["min_alignment_score"]
        if sub_divs:
            score += min(44.0, 24.0 + len(sub_divs) * 10.0)
            sample_sub = ", ".join(f"{d['official_text']}→{d['asr_text'] or d['final_text']}" for d in sub_divs[:3])
            reasons.append(f"融合高分歧替换（{len(sub_divs)} 处: {sample_sub}）")
            codes.append("fusion_substitution")
        elif min_align is not None and min_align < 0.45:
            score += 22.0 + (0.45 - min_align) * 30.0
            reasons.append(f"声学对齐置信度偏低（min={min_align:.2f}）")
            codes.append("low_acoustic_score")

        # Signal C: Pass 2 rejected fallback
        p2_items = [item for cid in tcids for item in evidence_index["pass2_by_cue"].get(cid, ())]
        p2_rejected = [item for item in p2_items if item.get("fallback_reason") or item.get("action") == "fallback"]
        if p2_rejected:
            score += 32.0
            reason = p2_rejected[0].get("fallback_reason") or "rejected"
            reasons.append(f"Pass 2 拒合回退（{reason}）")
            codes.append("pass2_rejected_fallback")

        # Signal D: Pass 1 rewritten window
        p1_items = [item for cid in tcids for item in evidence_index["pass1_by_cue"].get(cid, ())]
        p1_changed = [item for item in p1_items if item.get("text_changed") or item.get("boundary_changed")]
        if p1_changed:
            score += 26.0
            triggers = ",".join(p1_changed[0].get("triggers") or ("Pass1",))
            reasons.append(f"Pass 1 改写窗口（{triggers}）")
            codes.append("pass1_rewritten")

        # Signal E: ZH flash screen (< 834ms)
        if group_duration_ms < 834:
            score += 30.0 + (834 - group_duration_ms) / 100.0
            reasons.append(f"中文闪屏（{group_duration_ms}ms < 834ms）")
            codes.append("zh_flash_screen")

        # Signal F: High ZH CPS (> 8.5)
        if zh_cps > 8.5:
            score += min(34.0, 14.0 + (zh_cps - 8.5) * 4.5)
            reasons.append(f"中文语速偏高（{zh_cps:.1f} 字/秒）")
            codes.append("high_zh_cps")

        # Signal G: Chinese multiline (>= 2 lines) or 4-line total layout
        group_metrics = [metrics_by_id[cid] for cid in tcids if cid in metrics_by_id]
        if group_metrics:
            max_zh_lines = max(m.chinese_line_count for m in group_metrics)
            max_total_lines = max(m.chinese_line_count + m.english_line_count for m in group_metrics)
            if max_total_lines >= 4:
                score += 24.0
                reasons.append("四行双语布局（视觉遮挡高危）")
                codes.append("four_line_layout")
            elif max_zh_lines >= 2:
                score += 18.0
                reasons.append("中文折行（≥2 行）")
                codes.append("zh_multiline")

        # Signal H: Abnormal short punctuation fragment
        if len(group[0].chinese_text.strip()) <= 2 and group_duration_ms < 1200:
            score += 10.0
            reasons.append("超短残片字幕")
            codes.append("short_fragment")

        if score <= 0.0:
            continue

        scored_groups.append({
            "group": group,
            "cue_ids": tcids,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "risk_score": score,
            "reasons": list(dict.fromkeys(reasons)),
            "codes": list(dict.fromkeys(codes)),
            "pause_detail": pause_detail,
        })

    # Deduplicate & merge adjacent high-risk windows within 10s, keeping highest score first!
    scored_groups.sort(key=lambda item: (-item["risk_score"], item["start_ms"], item["cue_ids"][0]))
    selected_cat_a: list[dict] = []
    for candidate in scored_groups:
        merged_into = None
        for existing in selected_cat_a:
            if (candidate["start_ms"] <= existing["end_ms"] + 10_000
                    and existing["start_ms"] <= candidate["end_ms"] + 10_000):
                merged_into = existing
                break
        if merged_into is not None:
            merged_into["cue_ids"] = sorted(
                set(merged_into["cue_ids"]) | set(candidate["cue_ids"]),
                key=lambda cid: cue_order.get(cid, 0),
            )
            merged_into["start_ms"] = min(merged_into["start_ms"], candidate["start_ms"])
            merged_into["end_ms"] = max(merged_into["end_ms"], candidate["end_ms"])
            merged_into["reasons"] = list(dict.fromkeys([*merged_into["reasons"], *candidate["reasons"]]))
            merged_into["codes"] = list(dict.fromkeys([*merged_into["codes"], *candidate["codes"]]))
            if merged_into["pause_detail"] is None:
                merged_into["pause_detail"] = candidate["pause_detail"]
            continue
        if len(selected_cat_a) >= cat_a_limit:
            continue
        selected_cat_a.append(candidate)

    cat_a_cards: list[dict] = []
    for pos, item in enumerate(selected_cat_a, 1):
        card_id = f"cat_a_{pos:03d}"
        tcues = [cues_by_id[cid] for cid in item["cue_ids"] if cid in cues_by_id]
        before, after = _context_slices(ordered, cue_order, item["cue_ids"], metrics_by_id)
        pause_detail = item["pause_detail"]
        target_rows = [
            _cue_summary_row(
                c, metrics_by_id,
                pause_detail=pause_detail if pause_detail and pause_detail.get("cue_id") == c.cue_id else None,
            )
            for c in tcues
        ]
        card = {
            "card_id": card_id,
            "queue": "cat_a",
            "severity": "s1",
            "risk_score": round(item["risk_score"], 1),
            "title": item["reasons"][0] if item["reasons"] else "高危风险窗口",
            "push_reasons": item["reasons"],
            "rule_ids": [],
            "trigger_codes": item["codes"],
            "start_ms": item["start_ms"],
            "end_ms": item["end_ms"],
            "cue_ids": item["cue_ids"],
            "display_group_id": tcues[0].chinese_display_group_id if tcues else None,
            "pause_detail": pause_detail,
            "target_cues": target_rows,
            "context_before": before,
            "context_after": after,
            "upstream_evidence": _collect_upstream_evidence(tcues, evidence_index),
        }
        cat_a_cards.append(card)
        timeline_markers.append({
            "card_id": card_id,
            "queue": "cat_a",
            "kind": "pause" if "s1_internal_pause" in item["codes"] else (
                "fusion" if "fusion_substitution" in item["codes"] else "cat_a"
            ),
            "rule_ids": [],
            "start_ms": item["start_ms"],
            "end_ms": item["end_ms"],
            "risk_score": round(item["risk_score"], 1),
            "label": card["title"],
        })

    # 3. Cat-B Unbiased Continuous Blind Sample (3-4 segments, ~4-6 min total)
    cat_b_cards: list[dict] = []
    for seg_index, start_ms, end_ms in _cat_b_segments(
        asset_id=asset_id,
        duration_ms=duration_ms,
        ordered_cues=ordered,
        alignment_sentences=alignment_sentences,
        display_spans=display_spans,
    ):
        card_id = f"cat_b_{seg_index:03d}"
        tcues = [c for c in ordered if c.start_ms < end_ms and c.final_end_ms > start_ms]
        tcids = [c.cue_id for c in tcues]
        before, after = _context_slices(ordered, cue_order, tcids, metrics_by_id)
        dur_s = round((end_ms - start_ms) / 1000.0, 1)
        card = {
            "card_id": card_id,
            "queue": "cat_b",
            "severity": "info",
            "risk_score": 0.0,
            "title": f"Cat-B 无偏连续盲抽片段 #{seg_index}（{dur_s}s，{len(tcues)} 屏）",
            "push_reasons": [f"分层随机无偏抽样，用于计算 O1 留存率与 O2 缺陷密度（绝不与 Cat-A 混算）"],
            "rule_ids": [],
            "trigger_codes": ["cat_b_unbiased_sample"],
            "start_ms": start_ms,
            "end_ms": end_ms,
            "cue_ids": tcids,
            "display_group_id": None,
            "pause_detail": None,
            "target_cues": [_cue_summary_row(c, metrics_by_id) for c in tcues],
            "context_before": before,
            "context_after": after,
            "upstream_evidence": _collect_upstream_evidence(tcues, evidence_index),
        }
        cat_b_cards.append(card)
        timeline_markers.append({
            "card_id": card_id,
            "queue": "cat_b",
            "kind": "cat_b",
            "rule_ids": [],
            "start_ms": start_ms,
            "end_ms": end_ms,
            "risk_score": 0.0,
            "label": card["title"],
        })

    timeline_markers.sort(key=lambda m: (m["start_ms"], m["card_id"]))

    return {
        "must_review": must_cards,
        "cat_a": cat_a_cards,
        "cat_b": cat_b_cards,
        "all_cards": [*must_cards, *cat_a_cards, *cat_b_cards],
        "summary": {
            "must_review_count": len(must_cards),
            "s0_card_count": sum(1 for c in must_cards if c["severity"] == "s0"),
            "s1_lint_card_count": sum(1 for c in must_cards if c["severity"] == "s1"),
            "cat_a_count": len(cat_a_cards),
            "cat_b_count": len(cat_b_cards),
            "cat_b_total_duration_ms": sum(c["end_ms"] - c["start_ms"] for c in cat_b_cards),
        },
        "timeline_markers": timeline_markers,
    }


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
    return _safe_clip_bounds((left, right), (0, start), (end, duration_ms), minimum, maximum, display_spans)


def _safe_slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return slug[:24] or "risk"


def select_preview_clips(
    *, asset_id: str, duration_ms: int, cues: tuple[CueRecord, ...],
    alignment_sentences: tuple[dict, ...], cue_metrics: tuple[PreflightCueMetric, ...],
    style_hits: list[dict], number_mismatch_hits: list[dict], postprocessing_windows: list[dict],
    review_queue: dict | None = None,
) -> tuple[PreviewClipCandidate, ...]:
    """Select deterministic preview clips from the risk-score ranked queue + Cat-B segments."""
    ordered = tuple(sorted(cues, key=lambda cue: (cue.start_ms, cue.cue_id)))
    clips: list[PreviewClipCandidate] = []
    if duration_ms < 300_000:
        clips.append(PreviewClipCandidate(
            "clip_01", "full", "full_preview", "Full preview for media shorter than five minutes",
            0, duration_ms, "clip_01_full_preview.mp4", tuple(cue.cue_id for cue in ordered), (),
        ))
        # The full preview replaces budgeted samples, but each R11 still gets its own clip.
        mandatory_cards = [
            card for card in (review_queue or {}).get("must_review", ()) if "R11" in (card.get("rule_ids") or ())
        ]
        if not mandatory_cards:
            return tuple(clips)
        review_queue = {"must_review": mandatory_cards}

    if review_queue is None:
        # Build a ranked queue on the fly when called directly in unit tests.
        synth_findings = [
            {
                "rule_id": "R12", "code": "verified_number_mismatch", "severity": "error",
                "cue_id": hit.get("cue_id"), "start_ms": hit.get("start_ms"), "end_ms": hit.get("end_ms"),
                "reason": "Possible bilingual number mismatch",
            }
            for hit in number_mismatch_hits
        ]
        synth_s1 = [
            {
                "rule_id": "S1_LINT", "code": ",".join(hit.get("codes") or ("style_violation",)),
                "severity": "warning", "cue_id": hit.get("cue_id"),
                "start_ms": hit.get("start_ms"), "end_ms": hit.get("end_ms"),
                "reason": "ADR-0033 style violation",
                "details": {"codes": list(hit.get("codes") or ("style_violation",))},
            }
            for hit in style_hits
        ]
        review_queue = build_review_queue(
            asset_id=asset_id,
            duration_ms=duration_ms,
            cues=ordered,
            alignment_sentences=alignment_sentences,
            cue_metrics=cue_metrics,
            findings=synth_findings,
            s1_lint_findings=synth_s1,
            s1_pause_signals=(),
            postprocessing_diffs=postprocessing_windows,
        )

    merged_groups = tuple(grp for grp in chinese_display_groups(ordered) if len(grp) > 1)
    display_spans = tuple((grp[0].start_ms, grp[-1].final_end_ms) for grp in merged_groups)
    sentence_starts = tuple(sorted({s["start_ms"] for s in alignment_sentences if type(s.get("start_ms")) is int}))
    sentence_ends = tuple(sorted({s["end_ms"] for s in alignment_sentences if type(s.get("end_ms")) is int}))

    # Prioritize Must-Review (S0 -> S1 Lint) then highest risk_score Cat-A within preview clip budget.
    cat_b_cards = list(review_queue.get("cat_b") or ())
    reserved_b_ms = min(len(cat_b_cards), 3) * _MIN_CONTINUOUS_MS
    remaining_ms = _TOTAL_BUDGET_MS

    ranked_risk = [*(review_queue.get("must_review") or ()), *(review_queue.get("cat_a") or ())]
    for card in ranked_risk:
        mandatory = "R11" in (card.get("rule_ids") or ())
        start = max(0, int(card.get("start_ms") or 0))
        end = min(duration_ms, int(card.get("end_ms") or 0))
        if end <= start:
            continue
        bounds = _risk_bounds(start, end, duration_ms, sentence_starts, sentence_ends, _MAX_RISK_MS, display_spans)
        if bounds is None:
            if not mandatory:
                continue
            # The queue already expanded the target to include its entire display group.
            bounds = (start, end)
        budget_cost = 0 if mandatory else bounds[1] - bounds[0]
        if budget_cost > remaining_ms - reserved_b_ms:
            continue
        clip_id = f"clip_{len(clips) + 1:02d}"
        dim = "R11" if mandatory else (card.get("rule_ids") or card.get("trigger_codes") or ["risk"])[0]
        clips.append(PreviewClipCandidate(
            clip_id=clip_id,
            category="A",
            dimension=str(dim),
            reason="; ".join(card.get("push_reasons") or (card.get("title") or "High-risk sample",)),
            start_ms=bounds[0],
            end_ms=bounds[1],
            output_filename=f"{clip_id}_risk_{_safe_slug(str(dim))}.mp4",
            cue_ids=tuple(card.get("cue_ids") or ()),
            trigger_codes=tuple(card.get("trigger_codes") or card.get("rule_ids") or ()),
            risk_score=float(card.get("risk_score") or 0.0),
        ))
        remaining_ms -= budget_cost

    # Add up to 3 Cat-B previews within the shared non-R11 budget.
    for idx, card in enumerate(cat_b_cards[:3], 1):
        start = max(0, int(card["start_ms"]))
        end = min(duration_ms, int(card["end_ms"]))
        if end - start > _MAX_CONTINUOUS_MS:
            end = start + _MAX_CONTINUOUS_MS
        if end - start > remaining_ms:
            end = start + min(remaining_ms, max(_MIN_CONTINUOUS_MS, end - start))
        if end <= start:
            continue
        clip_id = f"clip_{len(clips) + 1:02d}"
        clips.append(PreviewClipCandidate(
            clip_id=clip_id,
            category="B",
            dimension="continuous_viewing",
            reason=card.get("title") or f"Continuous preview segment {idx}",
            start_ms=start,
            end_ms=end,
            output_filename=f"{clip_id}_continuous_{idx}.mp4",
            cue_ids=tuple(c.cue_id for c in ordered if c.start_ms < end and c.final_end_ms > start),
            trigger_codes=(),
        ))
        remaining_ms = max(0, remaining_ms - (end - start))

    return tuple(clips)
