from dataclasses import replace

import pytest

from quality_inspection.domain.models import (
    ConfigFingerprint, CueRecord, HistorySnapshot, PreflightCueMetric,
)
from quality_inspection.domain.statistics import (
    compute_distributions_and_kpis, compute_history_comparison,
    count_orphan_function_word_endings, find_number_mismatch_cues,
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
    assert hits == [{"cue_id": "c1", "start_ms": 0, "end_ms": 2300, "codes": ["semicolon_used"]}]


def test_grouped_numbers_and_chinese_cps_use_the_entire_display_window():
    shared = "约390万户和5%的增长"
    cues = (
        replace(cue(1, english="About 3.9", chinese=shared, duration=800), chinese_display_group_id="dg1"),
        replace(cue(2, english="million homes and a 5% increase", chinese=shared, start=1100, duration=900),
                chinese_display_group_id="dg1"),
    )
    assert find_number_mismatch_cues(cues) == []
    [hit] = find_number_mismatch_cues((cues[0], replace(cues[1], english_text="million homes and a 7% increase")))
    assert (hit["cue_id"], hit["start_ms"], hit["end_ms"]) == ("c1", 0, 2000)
    assert hit["english_numbers"] == ["7%", "3900000"]
    stats = compute_distributions_and_kpis(cues, {"duration_ms": 3000}, (), {
        "display_merge": {"merged_pair_count": 1, "rejected_fallback_group_count": 2},
    })
    assert sum(stats["distributions"]["chinese_cps"]["histogram"].values()) == 1
    assert sum(stats["distributions"]["english_cps"]["histogram"].values()) == 2
    assert stats["kpis"]["display_merge_pair_count"] == 1
    assert stats["kpis"]["display_merge_coverage_ratio"] == 1
    assert stats["kpis"]["display_merge_fallback_count"] == 2


@pytest.mark.parametrize(("chinese", "code"), [
    ("这一句——还有", "forbidden_dash"),
    ("这一句—还有", "forbidden_dash"),
    ("这一句--还有", "forbidden_dash"),
    ("说……等会", "bad_ellipsis"),
    ("等会...再讲", "bad_ellipsis"),
    ("等会⋯再讲", "bad_ellipsis"),
    ("…等会再讲", "bad_ellipsis"),
    ("…\n等会再讲", "bad_ellipsis"),
    ("句号。 ", "trailing_forbidden_punct"),
    ("逗号，", "trailing_forbidden_punct"),
    ("列项、", "trailing_forbidden_punct"),
    ("甲；乙", "semicolon_used"),
    ("甲;乙", "semicolon_used"),
    ("如下：", "dangling_colon"),
    ("如下:", "dangling_colon"),
    ("真的!?", "stacked_punct"),
    ("真的？！", "stacked_punct"),
    ("真的！？", "stacked_punct"),
    ("真的？?", "stacked_punct"),
    ("真的！！", "stacked_punct"),
    ("真的?!", "stacked_punct"),
    ("甲,乙", "halfwidth_punct"),
    ("甲(说明)乙", "halfwidth_punct"),
    ("真的?", "halfwidth_punct"),
    ("涨了10!", "halfwidth_punct"),
    ("包括５", "fullwidth_alnum"),
    ("包括Ａ", "fullwidth_alnum"),
    ("包括ｚ", "fullwidth_alnum"),
    ("超过5％", "fullwidth_alnum"),
    ("中文 Latin", "cjk_latin_space"),
    ("Latin 中文", "cjk_latin_space"),
    ("大约 20", "cjk_latin_space"),
    ("20\u00a0万", "cjk_latin_space"),
    ("名・姓", "wrong_middle_dot"),
    ("名•姓", "wrong_middle_dot"),
])
def test_style_patterns_report_per_cue(chinese, code):
    report = scan_adr0033_style_violations((cue(chinese=chinese, start=500),))
    hit, = report["hits"]
    assert (hit["cue_id"], hit["start_ms"], hit["end_ms"]) == ("c1", 500, 1500)
    assert code in hit["codes"]
    assert report["counts"][code] == 1


@pytest.mark.parametrize("chinese", [
    "…", "他说…又停住了", "这就很…", "例如：“测试”", "《书名》",
    "交易了3,000股", "示例(ABC, DEF)", "品牌Yahoo!", "名·姓", "公司Zoom",
])
def test_style_allows_balanced_quotes_ascii_names_and_valid_punctuation(chinese):
    report = scan_adr0033_style_violations((cue(chinese=chinese),))
    assert not report["hits"]
    assert not any(report["counts"].values())


def test_balanced_cross_cue_quotes_and_unmatched_delimiters():
    balanced = (
        cue(1, chinese="他说：“请翻到《那本书"),
        cue(2, chinese="的下一章节》"),
        cue(3, chinese="继续读”"),
    )
    assert not scan_adr0033_style_violations(balanced)["hits"]

    unmatched = (
        cue(1, chinese="他的答案”"),
        cue(2, chinese="再看《旧书"),
        cue(3, chinese="他说：“这是一句话"),
        cue(4, chinese="下一句"),
    )
    report = scan_adr0033_style_violations(unmatched)
    assert report["counts"]["unclosed_cross_cue_quote"] == 3
    assert [hit["cue_id"] for hit in report["hits"]] == ["c1", "c2", "c3"]


def test_multiple_style_codes_count_once_each_in_the_same_cue():
    report = scan_adr0033_style_violations((cue(chinese="甲—乙--丙；丁;戊，"),))
    assert report["hits"][0]["codes"] == [
        "forbidden_dash", "trailing_forbidden_punct", "semicolon_used",
    ]
    assert sum(report["counts"].values()) == 3


def test_orphan_function_word_endings_require_isolated_unpunctuated_words():
    texts = (
        "I saw THE", "We bought it for", "Not just this but", "We might",
        "I spoke to whom", "I thought that,", "But", '"So are?"', "Yes, I do.",
        "We saw them…", "She likes walking", "Please check-in", "I waited for 10",
        "Talk to John", "Fortunately", "The log-in",
    )
    report = count_orphan_function_word_endings(tuple(
        cue(index, english=text) for index, text in enumerate(texts, 1)
    ))
    assert report == {"count": 7, "ratio": 7 / len(texts),
                      "cue_ids": [f"c{index}" for index in range(1, 8)]}
    assert count_orphan_function_word_endings(()) == {"count": 0, "ratio": 0.0, "cue_ids": []}


@pytest.mark.parametrize(("english", "chinese"), [
    ("No numeric data", "没有数字"),
    ("three apples and two pears", "三个苹果和两个梨"),
    ("one hundred million dollars", "一亿美元"),
    ("3.9 million shares", "390万股"),
    ("two billion dollars", "20亿美元"),
    ("one trillion dollars", "一万亿美元"),
    ("two hundred thousand", "二十万"),
    ("ninety-nine dollars", "九十九美元"),
    ("one thousand and twenty", "一千零二十"),
    ("a hundred people", "百人"),
    ("3,000 shares", "3000股"),
    ("10.5 percent", "百分之十点五"),
    ("three-point-five million", "三点五百万"),
    ("three point five zero seven", "三点五零七"),
    ("five per cent", "5％"),
    ("three percent and 4%", "3%和百分之四"),
    ("half a million dollars", "五十万美元"),
    ("half the total", "总量的一半"),
    ("a few dozen", "几十"),
    ("-5 degrees", "零下负五度"),
    ("minus five degrees", "零下五度"),
    ("zero billion", "零亿"),
    ("between 2019 and 2020", "2019-2020年"),
    ("5, and again 5", "5"),
])
def test_number_matching_normalizes_scales_and_percentage_units(english, chinese):
    assert not find_number_mismatch_cues((cue(english=english, chinese=chinese),))


def test_number_mismatches_include_both_values_and_cue_context():
    cues = (
        cue(1, "There were five", "有三", start=100),
        cue(2, "The fund", "两只基金"),
        cue(3, "It gained 5%", "涨了五"),
        cue(4, "It gained 3.5%", "上涨"),
    )
    hits = find_number_mismatch_cues(cues)
    assert hits[0] == {
        "cue_id": "c1", "start_ms": 100, "end_ms": 1100, "codes": ["number_mismatch"],
        "english_numbers": ["5"], "chinese_numbers": ["3"],
    }
    assert [(hit["english_numbers"], hit["chinese_numbers"]) for hit in hits] == [
        (["5"], ["3"]), ([], ["2"]), (["5%"], ["5"]), (["3.5%"], []),
    ]


def test_number_comparison_flags_numbers_moved_to_different_screens():
    cues = (cue(1, "500 shares", "这些股票"), cue(2, "Were sold", "已出售500股"))
    assert [hit["cue_id"] for hit in find_number_mismatch_cues(cues)] == ["c1", "c2"]


def test_distribution_boundaries_duration_samples_and_kpis():
    durations = (833, 834, 1999, 2000, 3999, 4000, 7000, 7001)
    cues = tuple(cue(i, "abcd", "中A12", start=i * 10_000, duration=duration)
                 for i, duration in enumerate(durations, 1))
    metrics = (
        PreflightCueMetric("c1", 0, 833, 0, 840, 1, 1, 1.0, 1.0, 2.0, True),
        PreflightCueMetric("c2", 0, 834, 0, 840, 2, 1, 1.0, 1.0, 3.0, True),
        PreflightCueMetric("c3", 0, 1999, 0, 2000, 2, 2, 1.0, 1.0, 4.0, True),
        PreflightCueMetric("c4", 0, 2000, 0, 2000, 2, 2, 1.0, 1.0, 4.0, True),
    )
    result = compute_distributions_and_kpis(cues, {"duration_ms": 90_000}, metrics, {})
    dist, kpis = result["distributions"], result["kpis"]
    assert dist["english_duration"] == {
        "<0.834s": 1, "[0.834s, 2.0s)": 2, "[2.0s, 4.0s)": 2,
        "[4.0s, 7.0s]": 2, ">7.0s": 1,
    }
    assert dist["line_layout_percentages"] == {"2": 25.0, "3": 25.0, "4": 50.0}
    assert kpis["cue_count"] == 8
    assert kpis["total_duration_ms"] == 90_000
    assert kpis["short_cue_count"] == kpis["long_cue_count"] == 1
    assert kpis["four_line_count"] == 2
    for key, units, median_key in (
        ("english_cps", 4.0, "median_en_cps"), ("chinese_cps", 3.0, "median_zh_cps"),
    ):
        cps = dist[key]
        assert cps["min"] == pytest.approx(units / 7.001)
        assert cps["median"] == pytest.approx((units / 2 + units / 3.999) / 2)
        assert cps["max"] == pytest.approx(units / 0.833)
        assert cps["p95"] == pytest.approx(0.35 * units / 0.834 + 0.65 * units / 0.833)
        assert sum(cps["histogram"].values()) == 8
        assert kpis[median_key] == cps["median"]


def test_cps_buckets_and_invalid_duration_with_exact_timing():
    cues = (
        cue(1, "12345", "甲乙丙丁戊", duration=1000),
        cue(2, "x" * 30, "中" * 30, start=1033, duration=1000),
        cue(3, "x" * 15, "中" * 15, start=2100, duration=1000),
        cue(4, "x" * 20, "中" * 20, start=3100, duration=0),
    )
    media = {"duration_ms": 4000, "frame_timestamps_us": (0, 1_000_000, 1_033_000,
            2_033_000, 2_067_000, 2_100_000, 3_100_000)}
    result = compute_distributions_and_kpis(cues, media, (), {})
    assert result["distributions"]["frame_gaps"] == {"short_gap_count": 2, "unverified_gap_count": 0}
    assert result["kpis"]["short_gap_count"] == 2
    for key in ("english_cps", "chinese_cps"):
        assert result["distributions"][key]["histogram"] == {
            "[0, 5)": 0, "[5, 10)": 1, "[10, 15)": 0, "[15, 20)": 1,
            "[20, 25)": 0, "[25, 30)": 0, ">=30": 1,
        }


def test_missing_frame_timeline_can_use_verified_historical_srt_evidence():
    cues = (cue(1), cue(2, start=1500), cue(3, start=3000))
    media = {"duration_ms": 4000, "frame_timestamps_us": None}
    report = {"findings": [
        {"code": "timing.short_frame_gap"}, {"code": "timing.frame_gap_unverified"},
    ]}
    result = compute_distributions_and_kpis(cues, media, (), {}, report)
    assert result["distributions"]["frame_gaps"] == {"short_gap_count": 1, "unverified_gap_count": 1}


def test_empty_distributions_and_overlapping_timelines_are_descriptive():
    empty = compute_distributions_and_kpis((), {}, (), {})
    assert empty["kpis"]["cue_count"] == 0
    assert empty["kpis"]["median_zh_cps"] is None
    assert empty["distributions"]["line_layout_percentages"] == {"2": 0.0, "3": 0.0, "4": 0.0}
    overlapping = (cue(1), cue(2, start=800))
    result = compute_distributions_and_kpis(overlapping, {}, (), {})
    assert result["distributions"]["frame_gaps"] == {"short_gap_count": 0, "unverified_gap_count": 0}


def test_postprocessing_trigger_rewrite_and_fallback_counts():
    report = {
        "triggered_chunks": 5,
        "trigger_counts": {"T2": 3, "T7": 4},
        "windows": [
            {"retained_initial_draft": False, "judge_decision": {"decision": "keep"}},
            {"retained_initial_draft": False, "judge_decision": {"decision": "revise_text"}},
            {"retained_initial_draft": False, "judge_decision": {"decision": "adjust_boundary"}},
            {"retained_initial_draft": False, "judge_decision": {"decision": "omit"}},
            {"retained_initial_draft": True, "judge_decision": {"decision": "adjust_boundary"}},
            {"retained_initial_draft": False, "text_changed": False,
             "judge_decision": {"decision": "revise_text"}},
            {"retained_initial_draft": False, "boundary_changed": True},
            {"changed": True},
            {"retained_initial_draft": True, "changed": True},
            {"retained_initial_draft": False, "judge_decision": None},
        ],
    }
    cues = (cue(english="We took it from", chinese="这个；那个，"),)
    result = compute_distributions_and_kpis(cues, {"duration_ms": 1000}, (), report)
    assert result["distributions"]["postprocessing"] == {
        "trigger_counts": {"T2": 3, "T7": 4}, "trigger_count": 7, "triggered_chunk_count": 5,
        "window_count": 10, "rewritten_count": 5, "fallback_count": 2,
    }
    assert result["kpis"]["orphan_ending_ratio"] == 1.0
    assert result["kpis"]["postprocess_rewritten_count"] == 5
    assert result["kpis"]["style_violation_total"] == 2


def test_history_selects_latest_instant_compares_numeric_kpis_and_lists_config_changes():
    latest = HistorySnapshot(
        "run-a", "/archive/a", "2026-12-10T10:00:00Z",
        {"chunking_version": "v15", "translation_prompt_version": "v5",
         "postprocessing_version": "v1", "render_profile_summary": {"font": "old"},
         "removed": "flag"},
        {"cue_count": 50, "median_en_cps": 13.5, "nullable": None, "coupled": True},
        {"english_duration": {"<0.834s": 3}},
    )
    older = replace(latest, run_label="run-z", workspace_path="/archive/z",
                    completed_at="2026-12-10T16:00:00+08:00")
    unknown = replace(latest, run_label="run-zz", completed_at=None)
    current_distribution = {"english_duration": {"<0.834s": 2}}
    result = compute_history_comparison(
        {"cue_count": 55, "median_en_cps": 12.5, "nullable": 8, "coupled": 1.0, "new": 1},
        current_distribution, ConfigFingerprint("v15", "v6", "v1", {"font": "new"}),
        (latest, older, unknown),
    )
    assert result["baseline"] == {"run_label": "run-a", "workspace_path": "/archive/a",
                                  "completed_at": latest.completed_at}
    assert result["kpi_deltas"] == {"cue_count": 5, "median_en_cps": -1.0}
    assert result["fingerprint_diffs"] == {
        "translation_prompt_version": {"baseline": "v5", "current": "v6"},
        "render_profile_summary": {"baseline": {"font": "old"}, "current": {"font": "new"}},
        "removed": {"baseline": "flag", "current": None},
    }
    assert result["current_distributions"] == current_distribution
    assert result["baseline_distributions"] == latest.distributions
    assert compute_history_comparison({}, {}, {}, (older,))["baseline"]["run_label"] == "run-z"
    assert compute_history_comparison({}, {}, {}, ()) == {
        "baseline": None, "kpi_deltas": {}, "fingerprint_diffs": {},
        "current_distributions": {}, "baseline_distributions": None,
    }
