"""Streamlined Chinese-first QC direct metrics (D1-D6), O3, funnel, and history comparison (ADR-0041)."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Mapping
from dataclasses import asdict
from datetime import datetime, timezone

from archive_core.interfaces.bilingual import chinese_display_groups
from archive_core.interfaces.bilingual_timing import chinese_half_units

from .models import (
    ConfigFingerprint,
    CueRecord,
    HistorySnapshot,
    InternalPauseSignal,
    NumberAdditionSignal,
    PreflightCueMetric,
    RedlineFinding,
)
from .redlines import evaluate_r12_verified_number_mismatch, evaluate_s1_style_lint


# Chinese-scale CPS buckets (ADR-0041 D2)
_ZH_CPS_BUCKET_EDGES = (4.0, 6.0, 8.0, 10.0)
_ZH_CPS_BUCKETS = ("[0, 4)", "[4, 6)", "[6, 8)", "[8, 10)", ">=10")

# Comfort-zone reference bands for bullet gauges & baseline deviation alerts (non-blocking)
DIRECT_METRIC_BANDS: dict[str, dict] = {
    "D1": {
        "key": "fusion_divergence_rate",
        "label": "融合分歧率",
        "unit": "%",
        "comfort_min": 0.0,
        "comfort_max": 6.0,
        "scale_max": 15.0,
        "baseline_deviation_pp": 2.0,
        "lower_is_better": True,
    },
    "D2": {
        "key": "zh_cps_p95",
        "label": "中文语速 P95",
        "unit": "字/秒",
        "comfort_min": 0.0,
        "comfort_max": 8.5,
        "scale_max": 14.0,
        "baseline_deviation_pp": 1.0,
        "lower_is_better": True,
    },
    "D3": {
        "key": "zh_flash_rate",
        "label": "中文闪屏率",
        "unit": "条/小时",
        "comfort_min": 0.0,
        "comfort_max": 5.0,
        "scale_max": 20.0,
        "baseline_deviation_pp": 3.0,
        "lower_is_better": True,
    },
    "D4": {
        "key": "zh_multiline_rate",
        "label": "中文折行占比",
        "unit": "%",
        "comfort_min": 0.0,
        "comfort_max": 4.0,
        "scale_max": 15.0,
        "baseline_deviation_pp": 2.0,
        "lower_is_better": True,
    },
    "D5": {
        "key": "pass1_intervention_rate",
        "label": "Pass 1 改写率",
        "unit": "%",
        "comfort_min": 0.5,
        "comfort_max": 5.0,
        "scale_max": 15.0,
        "baseline_deviation_pp": 2.0,
        "lower_is_better": False,
    },
    "D6": {
        "key": "pass2_rejection_rate",
        "label": "Pass 2 拒合率",
        "unit": "%",
        "comfort_min": 0.0,
        "comfort_max": 20.0,
        "scale_max": 50.0,
        "baseline_deviation_pp": 8.0,
        "lower_is_better": True,
        "liveness_coverage_band": [5.0, 35.0],
    },
}


def scan_adr0033_style_violations(cues: tuple[CueRecord, ...]) -> dict:
    """Count each ADR-0033 v6 style code once per displayed Chinese line group."""
    result = evaluate_s1_style_lint(cues)
    return {"counts": result["counts"], "hits": result["hits"]}


def find_number_mismatch_cues(cues: tuple[CueRecord, ...]) -> list[dict]:
    """Return R12 verified number mismatch hits in structured dict format."""
    hits = []
    for finding in evaluate_r12_verified_number_mismatch(cues):
        details = finding.details or {}
        hits.append({
            "cue_id": finding.cue_id,
            "start_ms": finding.start_ms,
            "end_ms": finding.end_ms,
            "codes": [finding.code],
            "english_numbers": details.get("english_numbers", []),
            "chinese_numbers": details.get("chinese_numbers", []),
        })
    return hits


def postprocessing_window_changed(window: dict) -> bool:
    """Use explicit change evidence when available, or the successful v4 action."""
    if window.get("retained_initial_draft"):
        return False
    flags = ("changed", "text_changed", "boundary_changed")
    if any(flag in window for flag in flags):
        return any(window.get(flag) is True for flag in flags)
    decision = window.get("judge_decision") or {}
    return decision.get("decision") in {"revise_text", "adjust_boundary", "omit"}


def _percentile(sorted_values: list[float], fraction: float) -> float | None:
    if not sorted_values:
        return None
    rank = fraction * (len(sorted_values) - 1)
    lower = int(rank)
    upper = min(lower + 1, len(sorted_values) - 1)
    return sorted_values[lower] + (rank - lower) * (sorted_values[upper] - sorted_values[lower])


def _zh_cps_distribution(values: list[float]) -> dict:
    histogram = dict.fromkeys(_ZH_CPS_BUCKETS, 0)
    for value in values:
        histogram[_ZH_CPS_BUCKETS[bisect_right(_ZH_CPS_BUCKET_EDGES, value)]] += 1
    if not values:
        return {"histogram": histogram, "p95": None}
    ordered = sorted(values)
    p95 = _percentile(ordered, 0.95)
    return {"histogram": histogram, "p95": round(p95, 2) if p95 is not None else None}


def _fusion_divergence(fusion_data: Mapping | None) -> dict:
    if not isinstance(fusion_data, Mapping):
        return {
            "rate_pct": None,
            "substitution_count": 0,
            "asr_only_count": 0,
            "excluded_official_count": 0,
            "official_token_count": 0,
        }
    official_tokens = fusion_data.get("official_tokens")
    words = fusion_data.get("words")
    excluded_official = fusion_data.get("excluded_official")
    total_official = len(official_tokens) if isinstance(official_tokens, (list, tuple)) else 0
    if total_official <= 0:
        return {
            "rate_pct": None,
            "substitution_count": 0,
            "asr_only_count": 0,
            "excluded_official_count": 0,
            "official_token_count": 0,
        }
    sub_count = 0
    asr_only_count = 0
    if isinstance(words, (list, tuple)):
        for row in words:
            if isinstance(row, Mapping):
                match_type = row.get("match_type")
                if match_type == "substitution":
                    sub_count += 1
                elif match_type == "asr_only":
                    asr_only_count += 1
    excl_count = len(excluded_official) if isinstance(excluded_official, (list, tuple)) else 0
    rate_pct = round((sub_count + asr_only_count + excl_count) / total_official * 100.0, 2)
    return {
        "rate_pct": rate_pct,
        "substitution_count": sub_count,
        "asr_only_count": asr_only_count,
        "excluded_official_count": excl_count,
        "official_token_count": total_official,
    }


def _postprocessing_counts(report: Mapping | None) -> dict:
    if not isinstance(report, Mapping):
        return {
            "trigger_counts": {},
            "trigger_count": 0,
            "triggered_chunk_count": 0,
            "total_initial_chunks": 0,
            "window_count": 0,
            "rewritten_count": 0,
            "fallback_count": 0,
        }
    windows = report.get("windows") or ()
    trigger_counts = report.get("trigger_counts") or {}
    return {
        "trigger_counts": dict(trigger_counts),
        "trigger_count": sum(trigger_counts.values()),
        "triggered_chunk_count": int(report.get("triggered_chunks") or 0),
        "total_initial_chunks": int(report.get("total_initial_chunks") or 0),
        "window_count": len(windows),
        "rewritten_count": sum(1 for window in windows if isinstance(window, Mapping) and postprocessing_window_changed(dict(window))),
        "fallback_count": sum(1 for window in windows if isinstance(window, Mapping) and window.get("retained_initial_draft") is True),
    }


def compute_distributions_and_kpis(
    cues: tuple[CueRecord, ...],
    media_data: dict,
    cue_metrics: tuple[PreflightCueMetric, ...],
    postprocessing_report: dict,
    srt_report: dict | None = None,
    *,
    fusion_data: Mapping | None = None,
    initial_chunk_count: int | None = None,
) -> dict:
    """Compute ADR-0041 streamlined Chinese-first direct metrics (D1-D6), O3, and S1 Lint.

    Explicitly omits redundant/English-centric metrics (EN CPS, orphan endings,
    short frame gaps, English duration histogram, combined 2/3/4 line ratios,
    raw merge pair count).
    """
    display_groups = chinese_display_groups(cues)
    metrics_by_id = {metric.cue_id: metric for metric in cue_metrics}

    zh_cps_values: list[float] = []
    zh_flash_group_count = 0
    zh_multiline_group_count = 0
    total_display_duration_ms = 0
    comfort_duration_ms = 0

    for group in display_groups:
        duration_ms = group[-1].final_end_ms - group[0].start_ms
        if duration_ms <= 0:
            continue
        total_display_duration_ms += duration_ms
        half_units = chinese_half_units(group[0].chinese_text)
        cps = half_units * 500.0 / duration_ms
        zh_cps_values.append(cps)

        if duration_ms < 834:
            zh_flash_group_count += 1

        group_line_counts = [
            metrics_by_id[cue.cue_id].chinese_line_count
            for cue in group if cue.cue_id in metrics_by_id
        ]
        if group_line_counts:
            zh_lines = max(group_line_counts)
        else:
            zh_lines = 1 if half_units <= 32 else 2

        if zh_lines >= 2:
            zh_multiline_group_count += 1

        if zh_lines == 1 and duration_ms >= 834 and cps <= 8.5:
            comfort_duration_ms += duration_ms

    media_duration_ms = media_data.get("duration_ms")
    hours = (media_duration_ms / 3_600_000.0) if isinstance(media_duration_ms, int) and media_duration_ms > 0 else None

    # D1: fusion_divergence_rate (%)
    fusion_stats = _fusion_divergence(fusion_data)
    d1_fusion_divergence_rate = fusion_stats["rate_pct"]

    # D2: zh_cps_p95 (chars/s) + Chinese-scale histogram
    zh_cps_dist = _zh_cps_distribution(zh_cps_values)
    d2_zh_cps_p95 = zh_cps_dist["p95"]

    # D3: zh_flash_rate (groups < 834ms per hour)
    d3_zh_flash_rate = round(zh_flash_group_count / hours, 2) if hours is not None else 0.0

    # D4: zh_multiline_rate (% of Chinese display groups with >= 2 lines)
    d4_zh_multiline_rate = (
        round(zh_multiline_group_count / len(display_groups) * 100.0, 2) if display_groups else 0.0
    )

    # D5: pass1_intervention_rate (% of initial chunks rewritten by Pass 1)
    pp_stats = _postprocessing_counts(postprocessing_report)
    chunk_denom = initial_chunk_count if (initial_chunk_count and initial_chunk_count > 0) else pp_stats["total_initial_chunks"]
    if chunk_denom <= 0:
        chunk_denom = len(cues)
    d5_pass1_intervention_rate = (
        round(pp_stats["rewritten_count"] / chunk_denom * 100.0, 2) if chunk_denom > 0 else 0.0
    )

    # D6: pass2_rejection_rate (% of candidate merge groups rejected/fallback) + coverage liveness
    display_merge = postprocessing_report.get("display_merge") if isinstance(postprocessing_report, Mapping) else None
    candidate_groups = 0
    rejected_groups = 0
    merged_groups = 0
    if isinstance(display_merge, Mapping):
        candidate_groups = int(display_merge.get("candidate_group_count") or 0)
        rejected_groups = int(display_merge.get("rejected_fallback_group_count") or 0)
        merged_groups = int(display_merge.get("merged_group_count") or 0)
    d6_pass2_rejection_rate = (
        round(rejected_groups / candidate_groups * 100.0, 2) if candidate_groups > 0 else 0.0
    )
    display_merge_coverage_pct = (
        round(sum(len(group) for group in display_groups if len(group) > 1) / len(cues) * 100.0, 2)
        if cues else 0.0
    )

    # O3: Full-video Chinese reading comfort duration ratio (% of total display ms)
    o3_zh_comfort_duration_ratio = (
        round(comfort_duration_ms / total_display_duration_ms * 100.0, 2)
        if total_display_duration_ms > 0 else 0.0
    )

    # Deterministic S1 Lint (ADR-0033 v6)
    s1_lint = evaluate_s1_style_lint(cues)

    direct_metrics = {
        "D1": {
            "id": "D1",
            "key": "fusion_divergence_rate",
            "value": d1_fusion_divergence_rate,
            "unit": "%",
            "comfort_band": [0.0, 6.0],
            "breakdown": fusion_stats,
        },
        "D2": {
            "id": "D2",
            "key": "zh_cps_p95",
            "value": d2_zh_cps_p95,
            "unit": "字/秒",
            "comfort_band": [0.0, 8.5],
            "histogram": zh_cps_dist["histogram"],
        },
        "D3": {
            "id": "D3",
            "key": "zh_flash_rate",
            "value": d3_zh_flash_rate,
            "unit": "条/小时",
            "comfort_band": [0.0, 5.0],
            "flash_group_count": zh_flash_group_count,
            "display_group_count": len(display_groups),
        },
        "D4": {
            "id": "D4",
            "key": "zh_multiline_rate",
            "value": d4_zh_multiline_rate,
            "unit": "%",
            "comfort_band": [0.0, 4.0],
            "multiline_group_count": zh_multiline_group_count,
            "display_group_count": len(display_groups),
        },
        "D5": {
            "id": "D5",
            "key": "pass1_intervention_rate",
            "value": d5_pass1_intervention_rate,
            "unit": "%",
            "comfort_band": [0.5, 5.0],
            "rewritten_count": pp_stats["rewritten_count"],
            "fallback_count": pp_stats["fallback_count"],
            "initial_chunk_count": chunk_denom,
        },
        "D6": {
            "id": "D6",
            "key": "pass2_rejection_rate",
            "value": d6_pass2_rejection_rate,
            "unit": "%",
            "comfort_band": [0.0, 20.0],
            "rejected_group_count": rejected_groups,
            "candidate_group_count": candidate_groups,
            "merged_group_count": merged_groups,
            "coverage_pct": display_merge_coverage_pct,
            "coverage_liveness_band": [5.0, 35.0],
        },
    }

    return {
        "kpis": {
            "cue_count": len(cues),
            "display_group_count": len(display_groups),
            "total_duration_ms": media_duration_ms,
            "fusion_divergence_rate": d1_fusion_divergence_rate,
            "zh_cps_p95": d2_zh_cps_p95,
            "zh_flash_rate": d3_zh_flash_rate,
            "zh_multiline_rate": d4_zh_multiline_rate,
            "pass1_intervention_rate": d5_pass1_intervention_rate,
            "pass2_rejection_rate": d6_pass2_rejection_rate,
            "display_merge_coverage_pct": display_merge_coverage_pct,
            "zh_comfort_duration_ratio": o3_zh_comfort_duration_ratio,
            "s1_lint_total": s1_lint["total"],
        },
        "direct_metrics": direct_metrics,
        "outcome_metrics": {
            "O3": {
                "id": "O3",
                "key": "zh_comfort_duration_ratio",
                "label": "全片中文阅读舒适时长占比",
                "value": o3_zh_comfort_duration_ratio,
                "unit": "%",
                "comfort_duration_ms": comfort_duration_ms,
                "total_display_duration_ms": total_display_duration_ms,
                "note": "按播放时长加权的物理阅读舒适度（单行 AND ≥834ms AND ZH_CPS ≤8.5），不代表语义分",
            },
        },
        "s1_lint": s1_lint,
        "distributions": {
            "chinese_cps": zh_cps_dist,
            "style_violations": {"counts": s1_lint["counts"], "hits": s1_lint["hits"]},
            "postprocessing": pp_stats,
        },
    }


def build_health_funnel(
    *,
    direct_metrics: Mapping[str, dict],
    outcome_metrics: Mapping[str, dict],
    redlines: Mapping[str, str],
    findings: list[dict],
    s1_lint: Mapping[str, object],
    s1_pause_signals: tuple[InternalPauseSignal, ...],
    s1_number_signals: tuple[NumberAdditionSignal, ...] = (),
    chunking_diagnostics: Mapping[str, object] | None = None,
) -> list[dict]:
    """Construct the four-stage horizontal health funnel for WebUI (Fusion -> Chunking -> Translation/Merge -> Rendering)."""
    def _count(rule_ids: tuple[str, ...]) -> int:
        return sum(1 for f in findings if f.get("rule_id") in rule_ids)

    d1 = direct_metrics["D1"]
    d2 = direct_metrics["D2"]
    d3 = direct_metrics["D3"]
    d4 = direct_metrics["D4"]
    d5 = direct_metrics["D5"]
    d6 = direct_metrics["D6"]
    o3 = outcome_metrics["O3"]

    r10_cnt = _count(("R10",))
    r11_cnt = _count(("R11",))
    r8_r9_r12_r13_cnt = _count(("R8", "R9", "R12", "R13"))
    r5_r6_r7_cnt = _count(("R5", "R6", "R7"))

    chunk_signals = {
        "initial_chunks": d5["initial_chunk_count"],
        "r11_severe_pauses": r11_cnt,
        "s1_mid_pauses": len(s1_pause_signals),
        "flash_groups": d3["flash_group_count"],
    }
    if chunking_diagnostics is not None:
        c1, c2, c3 = (chunking_diagnostics[key] for key in ("C1", "C2", "C3"))
        chunk_signals.update({
            "c1_tear_rate_pct": c1["tear_rate_pct"],
            "c1_violating_cuts": c1["violating_cut_count"],
            "c2_pause_ge_200ms_rate_pct": c2["pause_ge_200ms_rate_pct"],
            "c2_median_cut_pause_ms": c2["median_cut_pause_ms"],
            "c3_gt_2000ms_cues": c3["gt_2000ms_cue_count"],
            "c3_gt_2500ms_cues": c3["gt_2500ms_cue_count"],
        })

    return [
        {
            "stage": "fusion",
            "title": "1. 官网稿融合",
            "status": "FAIL" if r10_cnt > 0 or redlines.get("R1") == "FAIL" else "PASS",
            "primary_metric": {"label": "融合分歧率 (D1)", "value": d1["value"], "unit": "%"},
            "s0_blockers": r10_cnt + _count(("R1",)),
            "signals": {
                "official_tokens": d1["breakdown"]["official_token_count"],
                "substitutions": d1["breakdown"]["substitution_count"],
                "asr_only": d1["breakdown"]["asr_only_count"],
                "excluded_official": d1["breakdown"]["excluded_official_count"],
                "r10_large_drops": r10_cnt,
            },
        },
        {
            "stage": "chunking",
            "title": "2. 语义切块与时序",
            "status": "FAIL" if r11_cnt > 0 or redlines.get("R2") == "FAIL" or redlines.get("R3") == "FAIL" else "PASS",
            "primary_metric": {"label": "中文闪屏率 (D3)", "value": d3["value"], "unit": "条/小时"},
            "s0_blockers": r11_cnt + _count(("R2", "R3")),
            "signals": chunk_signals,
            **({"drilldown": chunking_diagnostics} if chunking_diagnostics is not None else {}),
        },
        {
            "stage": "translation_merge",
            "title": "3. 翻译与合屏",
            "status": "FAIL" if r8_r9_r12_r13_cnt > 0 or redlines.get("R4") == "FAIL" else ("WARN" if int(s1_lint.get("total", 0)) > 0 else "PASS"),
            "primary_metric": {"label": "Pass 1 改写率 (D5)", "value": d5["value"], "unit": "%"},
            "s0_blockers": r8_r9_r12_r13_cnt + _count(("R4",)),
            "signals": {
                "r8_untranslated": _count(("R8",)),
                "r9_dirty_artifact": _count(("R9",)),
                "r12_number_mismatch": _count(("R12",)),
                "s1_zh_small_number_additions": len(s1_number_signals),
                "r13_fallback": _count(("R13",)),
                "s1_lint_total": int(s1_lint.get("total", 0)),
                "pass2_rejection_rate": d6["value"],
                "display_merge_coverage_pct": d6["coverage_pct"],
            },
        },
        {
            "stage": "rendering",
            "title": "4. 排版与渲染",
            "status": "FAIL" if r5_r6_r7_cnt > 0 else "PASS",
            "primary_metric": {"label": "阅读舒适时长 (O3)", "value": o3["value"], "unit": "%"},
            "s0_blockers": r5_r6_r7_cnt,
            "signals": {
                "zh_cps_p95": d2["value"],
                "zh_multiline_rate": d4["value"],
                "r5": redlines.get("R5", "PASS"),
                "r6": redlines.get("R6", "PASS"),
                "r7": redlines.get("R7", "NOT_RUN"),
            },
        },
    ]


def _completion_key(snapshot: HistorySnapshot) -> tuple:
    time = datetime.min.replace(tzinfo=timezone.utc)
    if snapshot.completed_at:
        try:
            time = datetime.fromisoformat(snapshot.completed_at.replace("Z", "+00:00"))
        except ValueError:
            pass
        if time.tzinfo is None:
            time = time.replace(tzinfo=timezone.utc)
    return time, snapshot.run_label, snapshot.workspace_path


def compute_history_comparison(
    current_kpis: dict,
    current_distributions: dict,
    current_fingerprint: ConfigFingerprint | dict,
    history_snapshots: tuple[HistorySnapshot, ...],
) -> dict:
    """Compare to the latest snapshot, computing KPI deltas, baseline alerts, and fingerprint diffs."""
    baseline = max(history_snapshots, key=_completion_key, default=None)
    if baseline is None:
        return {
            "baseline": None,
            "kpi_deltas": {},
            "baseline_alerts": [],
            "fingerprint_diffs": {},
            "current_distributions": current_distributions,
            "baseline_distributions": None,
        }

    deltas = {}
    for key, current in current_kpis.items():
        previous = baseline.kpis.get(key)
        if type(current) in (int, float) and type(previous) in (int, float):
            deltas[key] = round(current - previous, 4)

    baseline_alerts = []
    for metric_id, spec in DIRECT_METRIC_BANDS.items():
        key = spec["key"]
        delta = deltas.get(key)
        if delta is None:
            continue
        threshold = spec["baseline_deviation_pp"]
        if (spec["lower_is_better"] and delta > threshold) or (not spec["lower_is_better"] and abs(delta) > threshold):
            baseline_alerts.append({
                "metric_id": metric_id,
                "key": key,
                "label": spec["label"],
                "delta": delta,
                "unit": spec["unit"],
                "severity": "warning",
                "reason": f"{spec['label']} 较历史基线偏移 {delta:+.2f} {spec['unit']}",
            })

    fingerprint = asdict(current_fingerprint) if isinstance(current_fingerprint, ConfigFingerprint) else current_fingerprint
    fingerprint_diffs = {
        key: {"baseline": baseline.config_fingerprint.get(key), "current": fingerprint.get(key)}
        for key in sorted(fingerprint.keys() | baseline.config_fingerprint.keys())
        if key not in fingerprint or key not in baseline.config_fingerprint
        or fingerprint[key] != baseline.config_fingerprint[key]
    }
    return {
        "baseline": {
            "run_label": baseline.run_label,
            "workspace_path": baseline.workspace_path,
            "completed_at": baseline.completed_at,
        },
        "kpi_deltas": deltas,
        "baseline_alerts": baseline_alerts,
        "fingerprint_diffs": fingerprint_diffs,
        "current_distributions": current_distributions,
        "baseline_distributions": baseline.distributions,
    }
