"""Unit tests for ADR-0041 risk-score ranked review queue, Cat-B blind sampling, and timeline markers."""

from dataclasses import replace

import pytest

from quality_inspection.domain.models import CueRecord, InternalPauseSignal, PreflightCueMetric
from quality_inspection.domain.redlines import evaluate_r11_severe_internal_pause
from quality_inspection.domain.sampling import build_review_queue, select_preview_clips


def _cue(index, start, length=2_000, chinese="正常中文字幕", english="Normal English subtitle"):
    return CueRecord(
        f"c{index}", (f"w{index}",), (f"s{index}",), english, chinese,
        start, start + length, start + length, (f"k{index}",),
    )


def _metric(cue, zh_lines=1, en_lines=1):
    return PreflightCueMetric(
        cue.cue_id, cue.start_ms, cue.final_end_ms, cue.start_ms, cue.final_end_ms,
        zh_lines, en_lines, 150.0, 150.0, 50.0, True,
    )


@pytest.mark.parametrize("duration", [65_000, 299_999])
def test_short_media_uses_single_full_preview(duration):
    cue = _cue(1, 500)
    clips = select_preview_clips(
        asset_id="cnbc:2020:short", duration_ms=duration, cues=(cue,),
        alignment_sentences=(), cue_metrics=(), style_hits=[], number_mismatch_hits=[], postprocessing_windows=[],
    )
    assert len(clips) == 1
    assert (clips[0].start_ms, clips[0].end_ms) == (0, duration)
    assert clips[0].output_filename == "clip_01_full_preview.mp4"


def test_must_review_lists_all_s0_and_s1_lint_and_attaches_context_and_evidence():
    cues = tuple(_cue(i, i * 10_000, chinese=f"第{i}句中文字幕") for i in range(1, 8))
    findings = [
        {"rule_id": "R8", "code": "zh_untranslated_ascii", "severity": "error",
         "cue_id": "c4", "start_ms": 40_000, "end_ms": 42_000, "reason": "未译英文 warns",
         "details": {"tokens": ["warns"], "cue_ids": ["c4"]}},
        {"rule_id": "R11", "code": "lead_word_pause_trap", "severity": "error",
         "cue_id": "c5", "start_ms": 50_000, "end_ms": 52_000, "reason": "句首静音 4.1s",
         "details": {"cue_id": "c5", "pause_word_index": 0, "left_word": "And", "right_word": "now",
                     "pause_start_ms": 50_200, "pause_end_ms": 54_300, "gap_ms": 4100}},
    ]
    s1_lint = [
        {"rule_id": "S1_LINT", "code": "unclosed_cross_cue_quote", "severity": "warning",
         "cue_id": "c3", "start_ms": 30_000, "end_ms": 32_000, "reason": "未闭合引号",
         "details": {"codes": ["unclosed_cross_cue_quote"], "cue_ids": ["c3"]}},
    ]
    queue = build_review_queue(
        asset_id="cnbc:2020:part2",
        duration_ms=700_000,
        cues=cues,
        alignment_sentences=(),
        cue_metrics=tuple(_metric(c) for c in cues),
        findings=findings,
        s1_lint_findings=s1_lint,
        s1_pause_signals=(),
        fusion_data={
            "official_tokens": [{"id": "ot4", "text": "Warren's"}],
            "words": [{"id": "w4", "text": "warns", "match_type": "substitution",
                       "official_token_ids": ["ot4"], "asr_word_ids": ["aw4"]}],
        },
        aligned_asr_data={"words": [{"id": "aw4", "text": "warns", "alignment_score": 0.31}]},
    )
    must = queue["must_review"]
    assert len(must) == 3
    # S0 cards always come before S1 Lint!
    assert [c["severity"] for c in must] == ["s0", "s0", "s1"]
    r8_card = next(c for c in must if "R8" in c["rule_ids"])
    assert [c["cue_id"] for c in r8_card["context_before"]] == ["c2", "c3"]
    assert [c["cue_id"] for c in r8_card["context_after"]] == ["c5", "c6"]
    assert r8_card["upstream_evidence"]["fusion"]["min_alignment_score"] == 0.31
    assert r8_card["upstream_evidence"]["fusion"]["divergences"][0]["official_text"] == "Warren's"


def test_cat_a_ranks_by_risk_score_not_chronology_and_caps_at_15():
    # Create 25 well-spaced cues; put the highest-risk cue LAST chronologically!
    cues = tuple(
        _cue(i, 40_000 + i * 30_000, duration := (500 if i == 25 else 2_000),
             chinese="这是一句测试用中文字幕长度" if i == 25 else "这是一句普通中文字幕")
        for i in range(1, 26)
    )
    metrics = tuple(_metric(c, zh_lines=2 if c.cue_id != "c25" else 2, en_lines=2 if c.cue_id == "c25" else 1) for c in cues)
    s1_pauses = (
        InternalPauseSignal("c25", cues[-1].start_ms, cues[-1].final_end_ms, 1, "a", "b",
                            cues[-1].start_ms + 100, cues[-1].start_ms + 3200, 3100, False, 4, "s1"),
    )
    queue = build_review_queue(
        asset_id="cnbc:2020:ranked",
        duration_ms=2_000_000,
        cues=cues,
        alignment_sentences=(),
        cue_metrics=metrics,
        findings=[],
        s1_lint_findings=[],
        s1_pause_signals=s1_pauses,
    )
    cat_a = queue["cat_a"]
    assert len(cat_a) == 15
    # Highest-risk cue c25 must rank FIRST despite being chronologically last!
    assert cat_a[0]["cue_ids"] == ["c25"]
    assert "s1_internal_pause" in cat_a[0]["trigger_codes"]
    assert cat_a[0]["pause_detail"] == s1_pauses[0].to_dict()
    scores = [card["risk_score"] for card in cat_a]
    assert scores == sorted(scores, reverse=True)
    clips = select_preview_clips(
        asset_id="cnbc:2020:ranked", duration_ms=2_000_000, cues=cues, alignment_sentences=(),
        cue_metrics=metrics, style_hits=[], number_mismatch_hits=[], postprocessing_windows=[], review_queue=queue,
    )
    assert clips[0].dimension == "s1_internal_pause"
    assert sum(clip.end_ms - clip.start_ms for clip in clips) <= 240_000


def test_cat_b_unbiased_sampling_draws_4_segments_on_long_video_and_avoids_head_tail():
    duration_ms = 7_200_000  # 2 hours
    queue = build_review_queue(
        asset_id="cnbc:2020:part2",
        duration_ms=duration_ms,
        cues=(),
        alignment_sentences=(),
        cue_metrics=(),
        findings=[],
        s1_lint_findings=[],
        s1_pause_signals=(),
    )
    cat_b = queue["cat_b"]
    assert len(cat_b) == 4
    total_ms = sum(c["end_ms"] - c["start_ms"] for c in cat_b)
    assert 240_000 <= total_ms <= 360_000  # 4-6 minutes
    for card in cat_b:
        assert 300_000 <= card["start_ms"] < card["end_ms"] <= duration_ms - 300_000
    assert any(m["kind"] == "cat_b" for m in queue["timeline_markers"])


def test_cat_b_snaps_outside_display_groups_and_respects_preview_budget():
    duration_ms = 700_000
    initial = build_review_queue(
        asset_id="archive:item-2025", duration_ms=duration_ms, cues=(),
        alignment_sentences=(), cue_metrics=(), findings=[], s1_lint_findings=[], s1_pause_signals=(),
    )["cat_b"]
    assert len(initial) == 3
    group_start = initial[0]["start_ms"] - 1000
    cues = (
        replace(_cue(1, group_start, 700, "甲" * 8), chinese_display_group_id="dg1"),
        replace(_cue(2, group_start + 1100, 1200, "甲" * 8), chinese_display_group_id="dg1"),
    )
    clips = select_preview_clips(
        asset_id="archive:item-2025", duration_ms=duration_ms, cues=cues,
        alignment_sentences=(), cue_metrics=(), style_hits=[], number_mismatch_hits=[], postprocessing_windows=[],
    )
    group_end = cues[1].final_end_ms
    for clip in clips:
        assert not group_start < clip.start_ms < group_end
        assert not group_start < clip.end_ms < group_end
    assert sum(clip.end_ms - clip.start_ms for clip in clips) <= 240_000


def _pause_queue_and_clips(cues, gap_ms, duration_ms, other_findings=()):
    words = []
    for cue in cues:
        words.extend([
            {"id": cue.word_ids[0], "start_ms": cue.start_ms, "end_ms": cue.start_ms + 100, "text": "We"},
            {"id": cue.word_ids[1], "start_ms": cue.start_ms + 100 + gap_ms, "end_ms": cue.final_end_ms,
             "text": "agree."},
        ])
    findings, signals = evaluate_r11_severe_internal_pause({"words": words}, cues)
    inputs = dict(asset_id="archive:pauses", duration_ms=duration_ms, cues=cues, alignment_sentences=(), cue_metrics=())
    queue = build_review_queue(
        **inputs, findings=[*other_findings, *(f.to_dict() for f in findings)],
        s1_lint_findings=[], s1_pause_signals=signals,
    )
    clips = select_preview_clips(
        **inputs, style_hits=[], number_mismatch_hits=[], postprocessing_windows=[], review_queue=queue,
    )
    return findings, signals, queue, clips


def test_every_r11_card_gets_a_clip_outside_the_normal_budget_including_mixed_rules():
    cues = tuple(
        replace(_cue(i, i * 20_000, 5_000), word_ids=(f"w{i}a", f"w{i}b")) for i in range(1, 102)
    )
    other = [{"rule_id": "R8", "cue_id": "c1", "code": "zh_untranslated_ascii"}]
    _, _, queue, clips = _pause_queue_and_clips(cues, 4_000, 2_500_000, other)
    must = queue["must_review"]
    assert len(must) == len(cues)
    assert all(card["severity"] == "s0" and card["pause_detail"]["gap_ms"] == 4_000 for card in must)
    mandatory = [clip for clip in clips if clip.dimension == "R11"]
    assert [clip.cue_ids for clip in mandatory] == [tuple(card["cue_ids"]) for card in must]
    for clip, card in zip(mandatory, must, strict=True):
        assert clip.start_ms <= card["start_ms"] < card["end_ms"] <= clip.end_ms
    assert sum(clip.end_ms - clip.start_ms for clip in mandatory) > 240_000
    assert any(clip.category == "B" for clip in clips)
    assert sum(clip.end_ms - clip.start_ms for clip in clips if clip.dimension != "R11") <= 240_000
    assert [clip.clip_id for clip in clips] == [f"clip_{i:02d}" for i in range(1, len(clips) + 1)]
    assert len({clip.output_filename for clip in clips}) == len(clips)


def test_short_media_keeps_full_preview_and_each_pause_within_a_shared_display_group():
    cues = tuple(
        replace(_cue(i, i * 4_000, 4_000), word_ids=(f"w{i}a", f"w{i}b"), chinese_display_group_id="dg1")
        for i in (1, 2)
    )
    _, _, queue, clips = _pause_queue_and_clips(cues, 2_500, 60_000)
    assert {card["pause_detail"]["cue_id"] for card in queue["must_review"]} == {"c1", "c2"}
    assert clips[0].dimension == "full_preview"
    assert [clip.dimension for clip in clips[1:]] == ["R11", "R11"]
    assert all(clip.start_ms <= 4_000 and clip.end_ms >= 12_000 for clip in clips[1:])


def test_2200ms_internal_pause_does_not_trigger_review_or_targeted_preview():
    cue = replace(_cue(1, 1_000, 3_000), word_ids=("w1", "w2"))
    findings, signals, queue, clips = _pause_queue_and_clips((cue,), 2_200, 700_000)
    assert not findings and not signals
    assert not queue["must_review"] and not queue["cat_a"]
    assert clips and all(clip.category == "B" and not clip.cue_ids for clip in clips)


def test_s1_number_addition_signal_surfaces_in_cat_a_without_blocking_must_review():
    from quality_inspection.domain.models import NumberAdditionSignal

    cue = _cue(1, 10_000, 2_500, chinese="这两个州产出了210亿桶石油", english="They produced 21 billion barrels")
    sig = NumberAdditionSignal(
        cue_id="c1",
        cue_ids=("c1",),
        start_ms=10_000,
        end_ms=12_500,
        english_numbers=("21000000000",),
        chinese_numbers=("2", "21000000000"),
        added_chinese_numbers=("2",),
        english_text=cue.english_text,
        chinese_text=cue.chinese_text,
    )
    queue = build_review_queue(
        asset_id="cnbc:2020:s1num",
        duration_ms=700_000,
        cues=(cue,),
        alignment_sentences=(),
        cue_metrics=(_metric(cue),),
        findings=[],
        s1_lint_findings=[],
        s1_pause_signals=(),
        s1_number_signals=(sig,),
    )
    assert queue["must_review"] == []
    assert len(queue["cat_a"]) == 1
    assert queue["cat_a"][0]["severity"] == "s1"
    assert "s1_zh_small_number_addition" in queue["cat_a"][0]["trigger_codes"]
