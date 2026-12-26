"""Candidate boundaries, independent decisions and deterministic group timing."""

from dataclasses import replace

import pytest

from archive_core.interfaces import BoundarySource, SourceSectionDTO
from tests.translation.test_bilingual_postprocessing import case
from translation.domain import GlossaryEntry, TranslationGlossary
from translation.domain.display_merge import (
    apply_display_merges, display_merge_decisions, display_merge_prompt,
    evaluate_display_merge, plan_display_merge,
)
from translation.domain.postprocessing import (
    Group, PERMISSION_REVISE_TEXT, V6_SUBTITLE_STYLE_RULES, final_cues, refiner_prompt, trial,
)


class Measurer:
    safe_width_px = 100
    identity = {"font": "offline", "safe_width_px": safe_width_px}

    def __init__(self, widths=None):
        self.widths = widths or {}

    def measure_width(self, text):
        return self.widths.get(text, 3 * len(text))


def merge(ids, text):
    return {"chunk_ids": list(ids), "chinese_text": text, "reason": "同句合并"}


def test_style_rules_are_shared_verbatim_with_pass1():
    rules = "\n".join(V6_SUBTITLE_STYLE_RULES)
    assert rules in refiner_prompt(PERMISSION_REVISE_TEXT)
    assert rules in display_merge_prompt()


@pytest.mark.parametrize("gap,last_end,owners,chinese,plain,comma,eligible", [
    (1499, 7000, (1, 1), "甲", 126, 125, True),
    (1500, 7000, (1, 1), "甲", 126, 125, False),
    (1499, 7001, (1, 1), "甲", 126, 125, False),
    (1499, 7000, (1, 2), "甲", 126, 125, False),
    (1499, 7000, (1, 1), "甲？”", 126, 125, False),
    (1499, 7000, (1, 1), "甲", 126, 126, False),
])
def test_candidate_thresholds(gap, last_end, owners, chinese, plain, comma, eligible):
    a, k, g = case(("It", "changed."), ((0, 1000), (1000 + gap, last_end)), (chinese, "乙"),
                   owners=owners, duration=8000)
    cues = final_cues(g, a, k.media, k.policy)
    candidates = plan_display_merge(cues, a, k, Measurer({chinese + "乙": plain, chinese + "，乙": comma}))
    if eligible:
        candidate, = candidates
        assert candidate.eligible_pairs == {("c1", "c2"): 125}
    else:
        assert candidates == ()


def test_adjacent_visible_cues_must_not_cross_an_omitted_word():
    a, k, g = case(("It", "really", "changed."), ((0, 1000), (1010, 1070), (1200, 2200)),
                   ("甲", "啊", "乙"), owners=(1, 1, 1))
    cues = final_cues((g[0], g[2]), a, k.media, k.policy)
    assert plan_display_merge(cues, a, k, Measurer()) == ()


@pytest.mark.parametrize("boundary", ("chapter", "anonymous_speakers", "speaker_change"))
def test_candidate_uses_union_speaker_and_chapter_boundaries(boundary):
    a, k, g = case(("Then.", "It", "changed."), ((0, 550), (600, 1200), (1260, 2200)),
                   ("后来", "情况变了"), owners=(1, 2, 2), chunk_sizes=(2, 1))
    left, right = a.sentences
    if boundary == "chapter":
        a = replace(a, sections=(SourceSectionDTO("sec1", "One", "s1", "s1"),
                                 SourceSectionDTO("sec2", "Two", "s2", "s2")))
    elif boundary == "anonymous_speakers":
        a = replace(a, sentences=(replace(left, speaker_group="spk1"), replace(right, speaker_group="spk2")))
    else:
        a = replace(a, sentences=(replace(left, boundary_source=BoundarySource.SPEAKER_CHANGE), right))
    cues = final_cues(g, a, k.media, k.policy)
    assert set(cues[0].sentence_ids) & set(cues[1].sentence_ids) == {"s2"}
    assert plan_display_merge(cues, a, k, Measurer()) == ()


@pytest.mark.parametrize("text,width,expected", [
    ("“伯克希尔捐了三百九十万”", 100, None),
    ("“伯克希尔捐了390万”", 101, "single_line_width"),
    ("“伯克希尔捐了”", 100, "numbers_not_preserved"),
    ("“公司捐了390万”", 100, "glossary_not_preserved"),
    ("“伯克希尔捐了390万", 100, "quotation_marks_not_preserved"),
    ("…“伯克希尔捐了390万”", 100, "forbidden_leading_ellipsis"),
    ("“伯克希尔捐了390万”；", 100, "v6_style"),
])
def test_gates_reject_only_the_selected_sentence_group(text, width, expected):
    a, k, g = case(("Berkshire", "donated.", "Sales", "rose."),
                   ((0, 1000), (1100, 2200), (2300, 3300), (3400, 4400)),
                   ("“伯克希尔捐了", "390万”", "销量", "上升了"), owners=(1, 1, 2, 2), duration=5000)
    glossary = TranslationGlossary((GlossaryEntry("Berkshire", "伯克希尔"),))
    measurer = Measurer({text: width})
    cues = final_cues(g, a, k.media, k.policy)
    candidates = plan_display_merge(cues, a, k, measurer)
    decisions = display_merge_decisions({"groups": [
        {"group_id": "g1", "action": "merge", "merges": [merge(("c1", "c2"), text)]},
        {"group_id": "g2", "action": "merge", "merges": [merge(("c3", "c4"), "销量上升了")]},
    ]}, candidates)
    reports = [evaluate_display_merge(candidate, decisions[candidate.group_id], measurer, glossary)
               for candidate in candidates]
    rejected_or_valid, other = reports
    assert rejected_or_valid["fallback_reason"] == expected
    assert rejected_or_valid["proposals"][0]["width_px"] == width
    assert other["action"] == "merge"
    result = apply_display_merges(g, reports)
    if expected is None:
        assert [cue.chinese_display_group_id for cue in result] == ["dg1", "dg1", "dg2", "dg2"]
    else:
        assert result[:2] == g[:2]
        assert [cue.chinese_display_group_id for cue in result[2:]] == ["dg1", "dg1"]


@pytest.mark.parametrize("text,expected", [("新冠蔓延", None), ("…", "forbidden_leading_ellipsis")])
def test_english_identifier_digits_are_not_a_new_chinese_number_obligation(text, expected):
    a, k, g = case(("COVID-19", "spread."), ((0, 1000), (1150, 2400)), ("新冠", "蔓延"), owners=(1, 1))
    measurer = Measurer()
    candidate, = plan_display_merge(final_cues(g, a, k.media, k.policy), a, k, measurer)
    report = evaluate_display_merge(candidate, [{"group_id": "g1", "action": "merge", "merges": [
        merge(("c1", "c2"), text),
    ]}], measurer, None)
    assert report["fallback_reason"] == expected


def test_overlapping_pairs_reject_the_whole_sentence_group():
    a, k, g = case(("It", "also", "changed."), ((0, 1000), (1100, 2200), (2400, 3400)),
                   ("情况", "也", "变了"), owners=(1, 1, 1), duration=4000)
    measurer = Measurer()
    candidate, = plan_display_merge(final_cues(g, a, k.media, k.policy), a, k, measurer)
    report = evaluate_display_merge(candidate, [{"group_id": "g1", "action": "merge", "merges": [
        merge(("c1", "c2"), "情况也"), merge(("c2", "c3"), "也变了"),
    ]}], measurer, None)
    assert report["fallback_reason"] == "ineligible_or_overlapping_pair"
    assert apply_display_merges(g, [report]) == g


def test_distinct_eligible_pairs_receive_ids_in_source_order():
    a, k, g = case(("We", "stay,", "and", "invest."),
                   ((0, 1000), (1100, 2200), (2300, 3300), (3400, 4400)),
                   ("我们", "留下", "并且", "投资"), owners=(1, 1, 1, 1), duration=5000)
    measurer = Measurer()
    candidate, = plan_display_merge(final_cues(g, a, k.media, k.policy), a, k, measurer)
    report = evaluate_display_merge(candidate, [{"group_id": "g1", "action": "merge", "merges": [
        merge(("c3", "c4"), "也会投资"), merge(("c1", "c2"), "我们留下"),
    ]}], measurer, None)
    groups = apply_display_merges(g, [report])
    assert [group.chinese_display_group_id for group in groups] == ["dg1", "dg1", "dg2", "dg2"]


def test_v6_accepts_numeric_comma_and_retained_english_identifiers():
    a, k, g = case(("Account", "details."), ((0, 1000), (1100, 2200)),
                   ("有1,000个401(k)账户", "详见10-Q"), owners=(1, 1))
    measurer = Measurer()
    candidate, = plan_display_merge(final_cues(g, a, k.media, k.policy), a, k, measurer)
    report = evaluate_display_merge(candidate, [{"group_id": "g1", "action": "merge", "merges": [
        merge(("c1", "c2"), "有1,000个401(k)账户，详见10-Q"),
    ]}], measurer, None)
    assert report["action"] == "merge"


@pytest.mark.parametrize("text,expected", [
    ("他说“计划可能有效", None),
    ("计划可能有效，他说“", "visual_line_edge_punctuation"),
])
def test_one_line_can_preserve_a_cross_group_quote_without_invalid_edge_punctuation(text, expected):
    a, k, g = case(("The", "plan."), ((0, 1000), (1100, 2200)), ("他说“计划开始", "可能有效"), owners=(1, 1))
    measurer = Measurer()
    candidate, = plan_display_merge(final_cues(g, a, k.media, k.policy), a, k, measurer)
    report = evaluate_display_merge(candidate, [{"group_id": "g1", "action": "merge", "merges": [
        merge(("c1", "c2"), text),
    ]}], measurer, None)
    assert report["fallback_reason"] == expected


def test_display_merge_reading_budget_excludes_trimmed_opening_silence():
    a, k, g = case(("We", "kept", "the", "shares."), ((0, 200), (3200, 3700), (3700, 4100), (4200, 5100)),
                   ("我们保留了", "股份"), owners=(1,) * 4, chunk_sizes=(3, 1),
                   duration=6000, frames=range(0, 6000000, 40000))
    first, second = k.chunks
    k = replace(k, chunks=(replace(first, source_start_ms=0, start_ms=3200), second))
    k.validate_against_alignment(a)
    g = tuple(Group.from_source(k, group.word_ids, group.chinese, group.initial_chunk_ids) for group in g)
    merged = apply_display_merges(g, [{"merges": [{"chunk_ids": ["c1", "c2"], "after_chinese": "译" * 18}]}])
    left, right = final_cues(merged, a, k.media, k.policy)
    assert left.start_ms == 3200 and right.start_ms == 4200
    assert right.final_end_ms == 5200  # 18 characters at 9 CPS starting at 3200 ms.


@pytest.mark.parametrize("first_end,last_start,last_end,length,expected_first,expected_last", [
    (1000, 1300, 2300, 22, 1000, 2445),
    (700, 1300, 2300, 22, 834, 2445),
    (3200, 3500, 6970, 70, 3200, 7000),
])
def test_group_reading_extension_only_uses_tail_and_entire_group_duration(first_end, last_start, last_end, length,
                                                                            expected_first, expected_last):
    text = "译" * length
    a, k, g = case(("It", "changed."), ((0, first_end), (last_start, last_end)), (text, text),
                   owners=(1, 1), duration=8000, frames=tuple(range(0, 8000000, 40000)))
    grouped = tuple(replace(group, chinese_display_group_id="dg1") for group in g)
    first, last = trial(grouped, a, k.media, k.policy)
    assert (first["final_end_ms"], last["final_end_ms"]) == (expected_first, expected_last)
    assert "chinese_cps" not in first["issues"] and "chinese_length" not in first["issues"]
    assert ("chinese_cps" in last["issues"]) == (length == 70)
    assert last["chinese_first_index"] == 0
