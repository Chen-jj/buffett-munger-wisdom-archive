"""Unit tests for ADR-0041 streamlined Chinese-first direct metrics (D1-D6), O3, S1 Lint, and R12."""

from dataclasses import replace

import pytest

from quality_inspection.domain.models import (
    ConfigFingerprint, CueRecord, HistorySnapshot, InternalPauseSignal, PreflightCueMetric,
)
from quality_inspection.domain.statistics import (
    build_health_funnel,
    compute_distributions_and_kpis,
    compute_history_comparison,
    find_number_mismatch_cues,
    scan_adr0033_style_violations,
)


def cue(index=1, english="A subtitle", chinese="字幕", *, start=0, duration=1000):
    return CueRecord(f"c{index}", (f"w{index}",), ("s1",), english, chinese,
                     start, start + duration, start + duration, (f"k{index}",))


def test_grouped_style_scan_counts_a_cross_screen_open_quote_once():
    shared = "他问“已经改了吗"
    cues = (
        replace(cue(1, chinese=shared), chinese_display_group_id="dg1"),
        replace(cue(2, chinese=shared, start=1300), chinese_display_group_id="dg1"),
        cue(3, chinese="他说改过了”", start=2500),
    )
    assert scan_adr0033_style_violations(cues)["hits"] == []

    deformed = tuple(replace(item, chinese_text=item.chinese_text + "；") if item.chinese_display_group_id else item
                     for item in cues)
    hits = scan_adr0033_style_violations(deformed)["hits"]
    assert len(hits) == 1
    assert (hits[0]["cue_id"], hits[0]["start_ms"], hits[0]["end_ms"], hits[0]["codes"]) == (
        "c1", 0, 2300, ["semicolon_used"]
    )


def test_grouped_numbers_and_chinese_cps_use_display_groups_and_omit_english_redundancies():
    shared = "约390万户和5%的增长"
    cues = (
        replace(cue(1, english="About 3.9", chinese=shared, duration=500), chinese_display_group_id="dg1"),
        replace(cue(2, english="million homes and a 5% increase", chinese=shared, start=600, duration=600),
                chinese_display_group_id="dg1"),
    )
    assert find_number_mismatch_cues(cues) == []
    [hit] = find_number_mismatch_cues((cues[0], replace(cues[1], english_text="million homes and a 7% increase")))
    assert (hit["cue_id"], hit["start_ms"], hit["end_ms"]) == ("c1", 0, 1200)
    assert hit["english_numbers"] == ["7%", "3900000"]

    stats = compute_distributions_and_kpis(
        cues,
        {"duration_ms": 3_600_000},
        (
            PreflightCueMetric("c1", 0, 500, 0, 500, 1, 1, 100.0, 100.0, 40.0, True),
            PreflightCueMetric("c2", 600, 1200, 600, 1200, 1, 2, 100.0, 200.0, 60.0, True),
        ),
        {"display_merge": {"candidate_group_count": 4, "merged_group_count": 3, "rejected_fallback_group_count": 1}},
        fusion_data={
            "official_tokens": [{"id": f"ot{i}"} for i in range(1, 101)],
            "words": [{"match_type": "substitution"}, {"match_type": "asr_only"}],
            "excluded_official": [{"official_token_ids": ["ot99"]}],
        },
        initial_chunk_count=10,
    )
    # D3 counts Chinese display groups (<834ms), NOT individual 500ms/600ms English cues!
    assert stats["direct_metrics"]["D3"]["flash_group_count"] == 0
    assert stats["kpis"]["zh_flash_rate"] == 0.0
    # D4 isolates Chinese multiline (>=2 lines) from English 2-line wrap!
    assert stats["kpis"]["zh_multiline_rate"] == 0.0
    # D1 fusion divergence = (1 + 1 + 1) / 100 = 3.0%
    assert stats["kpis"]["fusion_divergence_rate"] == 3.0
    # D6 rejection rate = 1 / 4 = 25.0%, merge coverage = 2/2 = 100.0%
    assert stats["kpis"]["pass2_rejection_rate"] == 25.0
    assert stats["kpis"]["display_merge_coverage_pct"] == 100.0
    # Chinese-scale CPS buckets only!
    assert list(stats["distributions"]["chinese_cps"]["histogram"]) == [
        "[0, 4)", "[4, 6)", "[6, 8)", "[8, 10)", ">=10",
    ]
    # Redundant English-centric fields must be absent.
    for removed_kpi in ("median_en_cps", "orphan_ending_ratio", "short_gap_count", "display_merge_pair_count"):
        assert removed_kpi not in stats["kpis"]
    for removed_dist in ("english_cps", "english_duration", "frame_gaps", "orphan_endings", "line_layout_percentages"):
        assert removed_dist not in stats["distributions"]


@pytest.mark.parametrize(("chinese", "code"), [
    ("这一句——还有", "forbidden_dash"),
    ("说……等会", "bad_ellipsis"),
    ("句号。 ", "trailing_forbidden_punct"),
    ("甲；乙", "semicolon_used"),
    ("如下：", "dangling_colon"),
    ("真的!?", "stacked_punct"),
    ("甲,乙", "halfwidth_punct"),
    ("包括５", "fullwidth_alnum"),
    ("中文 Latin", "cjk_latin_space"),
    ("名・姓", "wrong_middle_dot"),
])
def test_style_patterns_report_per_cue(chinese, code):
    report = scan_adr0033_style_violations((cue(chinese=chinese, start=500),))
    hit, = report["hits"]
    assert code in hit["codes"]
    assert report["counts"][code] == 1


@pytest.mark.parametrize(("english", "chinese"), [
    ("No numeric data", "没有数字"),
    ("His mind is as good as ever", "他的思维一如既往地敏锐"),
    ("have him make the trip", "让他跑这一趟"),
    ("answering them for some time", "花一段时间来回答"),
    ("I hope everything works", "希望一切顺利"),
    ("three apples and two pears", "三个苹果和两个梨"),
    ("one hundred million dollars", "一亿美元"),
    ("3.9 million shares", "390万股"),
    ("7 or 8 billion dollars", "70亿或80亿美元"),
    ("17- or 18- thousand seats", "1.7万或1.8万个座位"),
    ("half of 1% of the population", "占总人口的0.5%"),
    ("in 2008 and '09", "2008年和2009年"),
    ("minus $37 a barrel", "每桶-37美元"),
    ("addressing the COVID-19 crisis", "应对COVID-19危机"),
    ("in 1789 our starting point", "在我们的起点1789年"),
    ("closed at 381.17", "收于381.17点"),
    ("department store in Baltimore", "巴尔的摩的一家百货公司"),
    ("in April 17th", "4月17日"),
])
def test_r12_verified_number_matching_eliminates_false_positives(english, chinese):
    assert not find_number_mismatch_cues((cue(english=english, chinese=chinese),))


def test_r12_verified_number_mismatch_catches_real_discrepancies():
    from quality_inspection.domain.redlines import evaluate_r12_with_s1_signals

    cues = (
        cue(1, "There were five", "有三", start=100),
        cue(2, "The fund", "两只基金"),
        cue(3, "It gained 5%", "涨了五"),
        cue(4, "It gained 3.5%", "上涨"),
        cue(5, "In 1998 we bought $20 billion", "1988年我们买了200亿美元"),
        cue(6, "The fund", "五只基金"),
        cue(7, "The fund", "涨了3%"),
    )
    hits = find_number_mismatch_cues(cues)
    assert [hit["cue_id"] for hit in hits] == ["c1", "c3", "c4", "c5", "c6", "c7"]

    s0, s1 = evaluate_r12_with_s1_signals(cues)
    assert [f.cue_id for f in s0] == ["c1", "c3", "c4", "c5", "c6", "c7"]
    assert [sig.cue_id for sig in s1] == ["c2"]
    assert s1[0].code == "s1_zh_small_number_addition"
    assert s1[0].added_chinese_numbers == ("2",)


def test_o3_comfort_duration_ratio_and_four_stage_funnel():
    from quality_inspection.domain.models import NumberAdditionSignal

    cues = (
        cue(1, "Comfortable line", "舒适单行字幕", start=0, duration=3000),  # comfort (3000ms)
        cue(2, "Flash", "闪屏", start=3500, duration=500),                    # <834ms (500ms, not comfort)
        cue(3, "Multiline", "多行中文折行字幕测试", start=4500, duration=2500),  # 2 lines (2500ms, not comfort)
    )
    metrics = (
        PreflightCueMetric("c1", 0, 3000, 0, 3000, 1, 1, 100.0, 100.0, 40.0, True),
        PreflightCueMetric("c2", 3500, 4000, 3500, 4000, 1, 1, 60.0, 60.0, 40.0, True),
        PreflightCueMetric("c3", 4500, 7000, 4500, 7000, 2, 1, 200.0, 100.0, 60.0, True),
    )
    stats = compute_distributions_and_kpis(cues, {"duration_ms": 3_600_000}, metrics, {})
    assert stats["outcome_metrics"]["O3"]["value"] == 50.0  # 3000 / 6000 ms
    assert stats["kpis"]["zh_flash_rate"] == 1.0  # 1 flash group in 1 hour
    assert stats["kpis"]["zh_multiline_rate"] == pytest.approx(33.33, abs=0.01)

    funnel = build_health_funnel(
        direct_metrics=stats["direct_metrics"],
        outcome_metrics=stats["outcome_metrics"],
        redlines={"R1": "PASS", "R2": "PASS", "R3": "PASS", "R4": "PASS", "R5": "PASS", "R6": "PASS", "R7": "NOT_RUN"},
        findings=[],
        s1_lint=stats["s1_lint"],
        s1_pause_signals=(InternalPauseSignal("c1", 0, 3000, 1, "a", "b", 200, 3000, 2800, False, 3, "s1"),),
        s1_number_signals=(
            NumberAdditionSignal("c1", ("c1",), 0, 3000, (), ("2",), ("2",), "The fund", "两只基金"),
        ),
    )
    assert [stage["stage"] for stage in funnel] == ["fusion", "chunking", "translation_merge", "rendering"]
    assert funnel[1]["signals"]["s1_mid_pauses"] == 1
    assert funnel[2]["signals"]["s1_zh_small_number_additions"] == 1


def test_history_comparison_computes_deltas_baseline_alerts_and_fingerprint_diffs():
    latest = HistorySnapshot(
        "run-a", "/archive/a", "2026-12-10T10:00:00Z",
        {"chunking_version": "v15", "translation_prompt_version": "v5",
         "postprocessing_version": "v1", "render_profile_summary": {"font": "old"}},
        {"cue_count": 50, "zh_cps_p95": 7.0, "fusion_divergence_rate": 4.0},
        {},
    )
    result = compute_history_comparison(
        {"cue_count": 55, "zh_cps_p95": 8.6, "fusion_divergence_rate": 4.5},
        {},
        ConfigFingerprint("v15", "v6", "v1", {"font": "new"}),
        (latest,),
    )
    assert result["kpi_deltas"]["zh_cps_p95"] == 1.6
    assert any(alert["metric_id"] == "D2" for alert in result["baseline_alerts"])
    assert "translation_prompt_version" in result["fingerprint_diffs"]
