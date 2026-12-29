"""Unit tests for archive_core review_decisions.json contracts and O1/O2/M1 metrics (ADR-0041)."""

from decimal import Decimal
import pytest

from archive_core.interfaces.review import (
    InlineEditDTO,
    R11DispositionDTO,
    ReviewCardDecisionDTO,
    ReviewDecisionsDTO,
    ReviewSignoffDTO,
    char_edit_distance,
    compute_review_metrics_snapshot,
    wilson_interval_95,
)
from archive_core.interfaces.subtitle_text import verified_chinese_numbers


def test_review_decisions_round_trip_and_pure_waive_does_not_modify_subtitles():
    waive_only = ReviewDecisionsDTO(
        asset_id="cnbc:2020:part2",
        qc_report_sha256="a" * 64,
        final_bilingual_draft_sha256="b" * 64,
        decisions=(
            ReviewCardDecisionDTO(
                card_id="must_001",
                queue="must_review",
                cue_ids=("c1831",),
                status="waive",
                rule_ids=("R8",),
                note="Confirmed intentional",
                updated_at="2026-12-21T10:00:00Z",
            ),
            ReviewCardDecisionDTO(
                card_id="must_002",
                queue="must_review",
                cue_ids=("c619",),
                status="waive",
                rule_ids=("R11",),
                r11_disposition=R11DispositionDTO(action="waive", cue_id="c619", pause_word_index=0),
            ),
        ),
        signoff=ReviewSignoffDTO(signed_by="editor", signed_at="2026-12-21T10:05:00Z", decision="approved"),
        updated_at="2026-12-21T10:05:00Z",
    )
    assert waive_only.has_subtitle_modifications() is False
    restored = ReviewDecisionsDTO.from_dict(waive_only.to_dict())
    assert restored == waive_only
    assert ("R8", "c1831") in restored.resolved_s0_targets()
    assert ("R11", "c619") in restored.resolved_s0_targets()


def test_inline_edit_and_r11_actions_mark_subtitle_modifications():
    edit = InlineEditDTO("c1831", "warns是对的做法", "沃伦是对的做法")
    d_edit = ReviewCardDecisionDTO("must_001", "must_review", ("c1831",), "pass", inline_edits=(edit,))
    assert d_edit.has_subtitle_modifications is True

    d_trim = ReviewCardDecisionDTO(
        "must_002", "must_review", ("c619",), "pass",
        r11_disposition=R11DispositionDTO("trim_start", "c619", pause_word_index=0),
    )
    assert d_trim.has_subtitle_modifications is True

    with pytest.raises(ValueError, match="pause_word_index"):
        R11DispositionDTO("split_at_pause", "c619", pause_word_index=None)


def test_o1_o2_m1_strictly_separate_cat_a_and_cat_b():
    cards = [
        {"card_id": "must_001", "queue": "must_review", "rule_ids": ["R8"], "cue_ids": ["c10"],
         "target_cues": [{"cue_id": "c10", "chinese_text": "这是warns"}]},
        {"card_id": "cat_a_001", "queue": "cat_a", "rule_ids": [], "cue_ids": ["c20"],
         "target_cues": [{"cue_id": "c20", "chinese_text": "高危字幕甲"}]},
        {"card_id": "cat_a_002", "queue": "cat_a", "rule_ids": [], "cue_ids": ["c21"],
         "target_cues": [{"cue_id": "c21", "chinese_text": "高危字幕乙"}]},
        {"card_id": "cat_b_001", "queue": "cat_b", "rule_ids": [], "cue_ids": ["c100", "c101", "c102", "c103"],
         "target_cues": [
             {"cue_id": "c100", "chinese_text": "第一句非常自然"},
             {"cue_id": "c101", "chinese_text": "第二句也很顺滑"},
             {"cue_id": "c102", "chinese_text": "第三句需要微调"},
             {"cue_id": "c103", "chinese_text": "第四句完美无瑕"},
         ]},
    ]
    decisions = [
        # Cat-A: 1 hit (s1), 1 false positive (pass) -> M1 = 0.50; must NOT affect O1!
        ReviewCardDecisionDTO("cat_a_001", "cat_a", ("c20",), "s1"),
        ReviewCardDecisionDTO("cat_a_002", "cat_a", ("c21",), "pass"),
        # Cat-B: 1 of 4 cues edited (2 chars changed out of 28 chars) + 1 S1 + 0 S0
        ReviewCardDecisionDTO(
            "cat_b_001", "cat_b", ("c100", "c101", "c102", "c103"), "s1",
            inline_edits=(InlineEditDTO("c102", "第三句需要微调", "第三句已经改好"),),
        ),
    ]
    auto_s0 = [{"rule_id": "R8", "cue_id": "c10"}]
    metrics = compute_review_metrics_snapshot(cards, decisions, auto_s0)

    # O1 (Cat-B ONLY): 3/4 unedited -> Keep_cue = 0.75; edit distance = 4/28 -> 1-HTER_zh = 24/28
    assert metrics["o1"]["sample_groups"] == 4
    assert metrics["o1"]["edited_groups"] == 1
    assert metrics["o1"]["keep_cue"] == 0.75
    lo, hi = metrics["o1"]["keep_cue_ci95"]
    assert 0.2 < lo < 0.75 < hi < 1.0
    dist = char_edit_distance("第三句需要微调", "第三句已经改好")
    assert dist == 4
    assert metrics["o1"]["one_minus_hter_zh"] == round(1.0 - dist / 28, 4)

    # O2: Cat-B weighted density = (5*0 + 1*1)/4 * 100 = 25.0; confirmed_s0_total = 1 (auto unresolved R8)
    assert metrics["o2"]["cat_b_weighted_defect_density"] == 25.0
    assert metrics["o2"]["confirmed_s0_total"] == 1
    assert metrics["o2"]["auto_s0_unresolved"] == 1

    # M1 (Cat-A ONLY): 1/2 = 0.5
    assert metrics["m1"]["cat_a_hit_rate"] == 0.5
    assert metrics["m1"]["cat_a_reviewed_count"] == 2
    assert metrics["m1"]["cat_a_hit_count"] == 1


def test_wilson_interval_and_verified_chinese_numbers():
    assert wilson_interval_95(0, 0) is None
    lo, hi = wilson_interval_95(95, 100)
    assert 0.88 < lo < 0.95 < hi < 0.99

    for idiom in (
        "一如既往地敏锐", "让他跑这一趟", "花一段时间", "希望一切顺利", "一家百货公司", "独一无二",
        "千万别把矿产权卖了", "千万不要借钱", "千万记住这一点", "拿个三明治吃",
    ):
        vals, explicit = verified_chinese_numbers(idiom)
        assert vals == set() and explicit is False

    # Real 千万 amounts must NOT be suppressed by adverbial 千万别 filter.
    assert verified_chinese_numbers("一千万美元") == ({(Decimal("10000000"), False)}, True)
    assert verified_chinese_numbers("千万美元") == ({(Decimal("10000000"), False)}, True)
    assert verified_chinese_numbers("三个三明治") == ({(Decimal("3"), False)}, True)

    # NFKC ellipsis must not turn …1930 into 0.193.
    assert verified_chinese_numbers("从1920年…1930年算起") == (
        {(Decimal("1920"), False), (Decimal("1930"), False)}, True,
    )

    # 百分之X must be parsed as percentages, not stripped as fractions.
    assert verified_chinese_numbers("付清了百分之二十，剩下百分之五十") == (
        {(Decimal("20"), True), (Decimal("50"), True)}, True,
    )

    # Clock times, non-percent fractions, mixed halves, and adjacent pairs.
    assert verified_chinese_numbers("奥马哈时间3点45分和三点半") == (
        {(Decimal("3.45"), False), (Decimal("3.3"), False)}, True,
    )
    assert verified_chinese_numbers("概率约为80亿分之一，每股万分之一票，十分之一人") == (
        {
            (Decimal(1) / Decimal("8000000000"), False),
            (Decimal("0.0001"), False),
            (Decimal("0.1"), False),
        },
        True,
    )
    assert verified_chinese_numbers("大约9个半月，也就是三年半和9半") == (
        {(Decimal("9.5"), False), (Decimal("3.5"), False)}, True,
    )
    assert verified_chinese_numbers("那一两天和两三年还有六七周以及两三百万") == (
        {
            (Decimal("2"), False), (Decimal("3"), False),
            (Decimal("6"), False), (Decimal("7"), False),
            (Decimal("2000000"), False), (Decimal("3000000"), False),
        },
        True,
    )

    vals, explicit = verified_chinese_numbers("在起点1789年收于381.17点并涨了5%")
    assert explicit is True
    assert vals == {(Decimal("1789"), False), (Decimal("381.17"), False), (Decimal("5"), True)}
