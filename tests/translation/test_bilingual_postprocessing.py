"""Offline scope planning, permission isolation and anchored bilingual timing."""

import json
from dataclasses import replace

import pytest

from archive_core.interfaces import (
    BoundarySource, SourceSectionDTO, SpeakerLabelSource, reconstruct_sentence_text,
)
from archive_core.interfaces.bilingual import MediaBoundaryDTO, ProtectedSpanDTO
from archive_core.interfaces.bilingual_timing import chinese_half_units
from tests.translation.chunk_support import source
from translation.domain import GlossaryEntry, TranslationGlossary
from translation.domain.postprocessing import (
    Group, attach_opening_quotes, build_judge_payload, build_refiner_payload, final_cues, judge_prompt,
    judge_schema, merge_allowed, parse_and_validate_refiner_output,
    parse_judge_decision, plan_postprocessing_scope, postprocessing_policy_spec, trial,
)


BOUNDARY_PERMISSIONS = {"adjust_boundary", "revise_text"}
TEXT_PERMISSIONS = {"revise_text"}
OMISSION_PERMISSIONS = {"omit", "revise_next_text"}
GLOSSARY = TranslationGlossary((GlossaryEntry("Berkshire", "伯克希尔"),))


def case(texts=("First.", "Second."), times=((0, 1000), (1200, 2200)), chinese=("甲", "乙"),
         *, owners=None, chunk_sizes=None, frames=None, duration=3000):
    alignment, chunks = source(len(texts), sentence_ids=owners)
    words = tuple(replace(word, text=text, start_ms=start, end_ms=end)
                  for word, text, (start, end) in zip(alignment.words, texts, times, strict=True))
    sentences = []
    for sentence in alignment.sentences:
        selected = words[int(sentence.first_word_id[1:]) - 1:int(sentence.last_word_id[1:])]
        sentences.append(replace(sentence, text=reconstruct_sentence_text(selected),
                                 start_ms=selected[0].start_ms, end_ms=selected[-1].end_ms))
    alignment = replace(alignment, words=words, sentences=tuple(sentences), audio_duration_ms=duration)
    media = MediaBoundaryDTO("b" * 64, duration, tuple(frames) if frames is not None else None)
    source_chunks = []
    cursor = 0
    for size in chunk_sizes or (1,) * len(words):
        selected = words[cursor:cursor + size]
        source_chunks.append(replace(
            chunks.chunks[len(source_chunks)], word_ids=tuple(word.id for word in selected),
            sentence_ids=tuple(dict.fromkeys(chunk.sentence_ids[0] for chunk in chunks.chunks[cursor:cursor + size])),
            english_text=reconstruct_sentence_text(selected),
            start_ms=selected[0].start_ms, base_end_ms=selected[-1].end_ms,
        ))
        cursor += size
    chunks = replace(chunks, media=media, chunks=tuple(source_chunks))
    groups = tuple(Group(chunk.word_ids, text, (chunk.id,))
                   for chunk, text in zip(chunks.chunks, chinese, strict=True))
    return alignment, chunks, groups


def scope(alignment, chunks, groups, *, glossary=None, review_mode="conditional_local"):
    return plan_postprocessing_scope(groups, alignment, chunks, glossary=glossary, review_mode=review_mode)


def judge(window, groups, action, *, omit=False, adjust_next=False, target_chunk_ids=None):
    response = {"decision": action, "reason": "Review the triggered issue."}
    if window.has_revise_permission:
        if target_chunk_ids is None:
            target_chunk_ids = [groups[i].initial_chunk_ids[0] for i in sorted(window.text_chunk_indices)
                                if i not in {lead for lead, _ in window.hesitation_pairs}]
        response.update(target_chunk_ids=target_chunk_ids, guidance="Preserve the complete meaning.")
    if window.has_omit_permission:
        response["adjust_next_chinese"] = adjust_next
        if window.has_revise_permission:
            response["omit_lead"] = omit
    return parse_judge_decision(response, window, groups)


def boundary_output(*ranges, omitted=()):
    return {
        "status": "proposed",
        "cues": [{"first_word_id": first, "last_word_id": last, "translated_text": text}
                 for first, last, text in ranges],
        "omitted_word_ranges": [{"first_word_id": first, "last_word_id": last, "reason": reason}
                                for first, last, reason in omitted],
    }


def refine(output, window, decision, data):
    alignment, chunks, groups = data
    return parse_and_validate_refiner_output(output, window, decision, groups, alignment=alignment, chunks=chunks)


def assert_trigger(plan, code, permissions, details):
    window, = plan.windows
    assert window.triggers == (code,)
    assert window.permissions == permissions
    assert window.chunk_triggers == ({"code": code, "chunk_id": "k1", **details},)
    return window


@pytest.mark.parametrize("owners,expected", [
    ((1, 1), ("他说：", "“计划开始”")),
    ((1, 2), ("他说：“", "计划开始”")),
])
def test_opening_quote_follows_the_quoted_text_in_a_split_sentence(owners, expected):
    alignment, _, groups = case(("He said", "Start."), chinese=("他说：“", "计划开始”"), owners=owners)
    updated = attach_opening_quotes(groups, alignment)
    assert updated == tuple(replace(group, chinese=text) for group, text in zip(groups, expected, strict=True))


@pytest.mark.parametrize("base,expected", [(833, 834), (834, 834), (1000, 1334),
                                          (6999, 6999), (7000, 7000), (7001, 7001)])
def test_required_extension_is_once_only_and_total_seven_second_cap(base, expected):
    text = "甲" * 12 if base == 1000 else "甲"
    a, k, g = case(("Spoken.",), ((0, base),), (text,), duration=max(8000, base + 500))
    result, = trial(g, a, k.media, k.policy)
    cue, = final_cues(g, a, k.media, k.policy)
    assert result["final_end_ms"] == expected
    assert (cue.start_ms, cue.base_end_ms, cue.final_end_ms) == (0, base, expected)


def test_chinese_need_borrows_only_needed_334_not_full_500():
    a, k, g = case(("Spoken.",), ((0, 1000),), ("甲" * 12,), duration=5000)
    assert trial(g, a, k.media, k.policy)[0]["final_end_ms"] == 1334


def test_media_tail_and_five_hundred_cap_are_binding():
    a, k, g = case(("Spoken.",), ((0, 1000),), ("甲" * 30,), duration=1300)
    assert trial(g, a, k.media, k.policy)[0]["final_end_ms"] == 1300
    a, k, g = case(("Spoken.",), ((0, 1000),), ("甲" * 30,), duration=5000)
    assert trial(g, a, k.media, k.policy)[0]["final_end_ms"] == 1500


def test_missing_frames_for_neighbor_gap_never_borrows_or_claims_pass():
    a, k, g = case(chinese=("甲" * 12, "乙"))
    row = trial(g, a, k.media, k.policy)[0]
    assert row["final_end_ms"] == 1000 and "frame_gap_unknown" in row["issues"]


def test_exact_frame_budget_retains_two_actual_pts_not_average_fps():
    a, k, g = case(chinese=("甲" * 12, "乙"), frames=(0, 1000000, 1030000, 1080000, 1160000, 1200000, 1300000, 2200000))
    row = trial(g, a, k.media, k.policy)[0]
    assert row["final_end_ms"] == 1080
    assert "short_gap" not in row["issues"]


def test_overlap_is_not_short_gap_warning():
    a, _, _ = case()
    with pytest.raises(ValueError):
        replace(a, words=(a.words[0], replace(a.words[1], start_ms=900)))


@pytest.mark.parametrize("characters", [84, 85])
def test_t1_english_length_threshold(characters):
    plan = scope(*case(("x" * (characters - 1) + ".",), ((0, 4000),), ("译",), duration=5000))
    if characters == 85:
        assert_trigger(plan, "T1", BOUNDARY_PERMISSIONS, {"english_characters": 85})
    else:
        assert plan.windows == ()


@pytest.mark.parametrize("base", [9500, 10000, 10001])
def test_t2_base_duration_threshold(base):
    plan = scope(*case(("Spoken.",), ((0, base),), ("译",), duration=11000))
    if base == 10001:
        assert_trigger(plan, "T2", BOUNDARY_PERMISSIONS, {"base_duration_ms": 10001})
    else:
        assert plan.windows == ()


@pytest.mark.parametrize("short_duration,owners,triggered", [
    (833, (1, 1), True), (834, (1, 1), False), (833, (1, 2), False),
])
def test_t3_only_short_fragments_of_split_sentences_trigger(short_duration, owners, triggered):
    plan = scope(*case(("Look", "here."), ((0, short_duration), (1200, 2200)), owners=owners))
    if triggered:
        window = assert_trigger(plan, "T3", BOUNDARY_PERMISSIONS,
                                {"base_duration_ms": 833, "split_sentence_ids": ["s1"]})
        assert window.word_ids == ("w1", "w2")
        assert window.boundary_chunk_indices == {0, 1}
    else:
        assert plan.windows == ()


@pytest.mark.parametrize("chinese,half_units", [("甲" * 20, 40), ("甲" * 32, 64), ("甲" * 32 + ",", 65)])
def test_t4_two_line_chinese_capacity_threshold(chinese, half_units):
    assert chinese_half_units(chinese) == half_units
    plan = scope(*case(("Spoken.",), ((0, 4000),), (chinese,), duration=5000))
    if half_units == 65:
        assert_trigger(plan, "T4", BOUNDARY_PERMISSIONS, {"chinese_half_units": 65})
    else:
        assert plan.windows == ()
        assert plan.chunk_reports[0]["issues"] == ("chinese_length",)


@pytest.mark.parametrize("chinese,half_units", [("甲" * 14, 28), ("甲" * 15, 30), ("甲" * 15 + ",", 31)])
def test_t5_uses_cps_after_legal_borrowing(chinese, half_units):
    assert chinese_half_units(chinese) == half_units
    plan = scope(*case(("Spoken.",), ((0, 1000),), (chinese,)))
    row, = plan.chunk_reports
    assert row["final_end_ms"] == 1500
    if half_units == 31:
        assert_trigger(plan, "T5", TEXT_PERMISSIONS, {"chinese_half_units": 31, "final_duration_ms": 1500})
    else:
        assert plan.windows == ()


@pytest.mark.parametrize("english", [
    "In 1929.", "It costs $.", "It costs €.", "It costs £.", "The rate was %.",
    "It rose by a few PERCENT.", "Around a thousand.", "Over a million.",
    "Over a billion.", "Over a trillion.",
])
def test_t6_each_numeric_signal_triggers_when_chinese_has_none(english):
    plan = scope(*case((english,), ((0, 2400),), ("当时如此",)))
    assert_trigger(plan, "T6", TEXT_PERMISSIONS, {"english_number_signal": True, "chinese_number_signal": False})


@pytest.mark.parametrize("english,chinese", [
    ("Since 1929.", "自1929年起"),
    ("About a billion.", "大约十亿"),
    ("It costs £.", "价值两镑"),
    ("I counted two.", "我数过了"),
    ("I counted five.", "我数过了"),
])
def test_t6_retained_numerals_and_spelled_out_english_without_numeric_signals_do_not_trigger(english, chinese):
    assert scope(*case((english,), ((0, 2200),), (chinese,))).windows == ()


@pytest.mark.parametrize("english,chinese,triggered", [
    ("BERKSHIRE grew.", "企业发展了", True),
    ("Berkshire grew.", "伯克希尔发展了", False),
    ("Newberkshire grew.", "企业发展了", False),
])
def test_t7_glossary_requires_a_whole_term_and_no_target(english, chinese, triggered):
    plan = scope(*case((english,), ((0, 2000),), (chinese,)), glossary=GLOSSARY)
    if triggered:
        assert_trigger(plan, "T7", TEXT_PERMISSIONS, {"missing_glossary_targets": ["伯克希尔"]})
    else:
        assert plan.windows == ()


@pytest.mark.parametrize("lead", ["So", "aNd,", "wELL", "now,", "UH", "um,", "yEaH,"])
def test_t8_pairs_complete_short_lead_with_entire_following_sentence_group(lead):
    plan = scope(*case((lead, "Continue", "here."), ((0, 833), (2333, 3333), (3400, 4400)),
                       ("嗯", "继续", "在这里"), owners=(1, 2, 2), duration=5000))
    window = assert_trigger(plan, "T8", OMISSION_PERMISSIONS, {"base_duration_ms": 833, "silence_gap_ms": 1500})
    assert window.word_ids == ("w1", "w2", "w3")
    assert window.hesitation_pairs == ((0, 1),)
    assert window.text_chunk_indices == window.boundary_chunk_indices == frozenset()


@pytest.mark.parametrize("base,gap,owners,triggers", [
    (833, 1499, (1, 2), ()),
    (834, 1500, (1, 2), ()),
    (833, 1500, (1, 1), ("T3",)),
])
def test_t8_requires_a_split_free_complete_sentence_and_boundary_thresholds(base, gap, owners, triggers):
    plan = scope(*case(("So,", "we continue."), ((0, base), (base + gap, base + gap + 1000)),
                       owners=owners, duration=5000))
    assert tuple(code for window in plan.windows for code in window.triggers) == triggers


@pytest.mark.parametrize("english,additional_trigger,permissions", [
    ("x" * 85, "T1", BOUNDARY_PERMISSIONS),
    ("It was 1929.", "T6", TEXT_PERMISSIONS),
])
def test_t8_next_group_trigger_combines_instead_of_creating_overlapping_windows(english, additional_trigger, permissions):
    plan = scope(*case(("So", english, "today."), ((0, 500), (2000, 6000), (6200, 7200)),
                       ("嗯", "继续", "今天"), owners=(1, 2, 2), duration=8000))
    window, = plan.windows
    assert window.triggers == (additional_trigger, "T8")
    assert window.permissions == permissions | OMISSION_PERMISSIONS
    assert window.word_ids == ("w1", "w2", "w3")
    assert window.hesitation_pairs == ((0, 1),)
    assert window.text_chunk_indices == {1, 2}
    assert window.boundary_chunk_indices == ({1, 2} if additional_trigger == "T1" else set())


def test_nontrigger_metrics_still_reported_by_trial():
    data = case(("x" * 22, "Spoken.", "No."), ((0, 1000), (1010, 4010), (5300, 6000)),
                ("甲", "甲" * 20, "不"), frames=range(0, 6000000, 40000), duration=6000)
    a, k, g = data
    rows = trial(g, a, k.media, k.policy)
    assert [row["issues"] for row in rows] == [
        ("english_cps", "short_gap"), ("chinese_length",), ("minimum_duration",),
    ]
    assert [row["final_end_ms"] for row in rows] == [1000, 4010, 6000]
    plan = scope(*data)
    assert [row["issues"] for row in plan.chunk_reports] == [row["issues"] for row in rows]
    assert plan.windows == ()


@pytest.mark.parametrize("permissions,actions,fields", [
    (TEXT_PERMISSIONS, ["keep", "revise_text"], {"decision", "target_chunk_ids", "guidance", "reason"}),
    (OMISSION_PERMISSIONS, ["keep", "omit"], {"decision", "adjust_next_chinese", "reason"}),
])
def test_judge_prompt_and_schema_physically_omit_boundary_permissions(permissions, actions, fields):
    prompt = judge_prompt(permissions)
    for instruction in ("adjust_boundary", "cut exists", "recut", "protected spans", "crossing speakers"):
        assert instruction not in prompt
    assert ("Choose omit" in prompt) == (permissions == OMISSION_PERMISSIONS)
    assert ("Choose revise_text" in prompt) == (permissions == TEXT_PERMISSIONS)
    schema = judge_schema(permissions)
    assert set(schema["properties"]) == set(schema["required"]) == fields
    assert schema["properties"]["decision"]["enum"] == actions
    assert schema["additionalProperties"] is False


@pytest.mark.parametrize("action,with_boundary_window,with_sections,previous,following", [
    ("revise_text", False, False, ("s3", "s4", "s5"), ("s7", "s8")),
    ("revise_text", True, False, ("s3", "s4", "s5"), ("s7", "s8")),
    ("adjust_boundary", True, True, ("s5",), ("s7",)),
])
def test_payloads_are_slim_context_is_bounded_and_only_boundary_mode_gets_word_evidence(
    action, with_boundary_window, with_sections, previous, following,
):
    english = ("Reported", "results.")
    texts = ("Previous.",) * 5 + english + ("Following.",) * 5
    times = tuple((i * 1100, i * 1100 + 1000) for i in range(len(texts)))
    chinese = ("甲",) * 5 + ("乙" * (33 if with_boundary_window else 24),) + ("丙",) * 5
    a, k, g = case(texts, times, chinese, owners=(1, 2, 3, 4, 5, 6, 6, 7, 8, 9, 10, 11),
                   chunk_sizes=(1, 1, 1, 1, 1, 2, 1, 1, 1, 1, 1), duration=14000)
    k = replace(k, protected_spans=(ProtectedSpanDTO("w6", "w7", "proper_name"),), analyzed_sentence_ids=("s6",))
    if with_sections:
        a = replace(a, sections=(
            SourceSectionDTO("sec1", "Earlier", "s1", "s4"),
            SourceSectionDTO("sec2", "Current", "s5", "s7"),
            SourceSectionDTO("sec3", "Later", "s8", "s11"),
        ))
    window, = scope(a, k, g).windows
    decision = judge(window, g, action)
    for payload, boundary in (
        (build_judge_payload(window, g, a, k), with_boundary_window),
        (build_refiner_payload(window, decision, g, a, k), action == "adjust_boundary"),
    ):
        serialized = json.dumps(payload)
        for removed in ("video_sha256", "analyzed_sentence_ids", "policy", "trial", "issues"):
            assert f'"{removed}":' not in serialized
        assert serialized.count('"Reported results."') == 1
        assert tuple(row["id"] for row in payload["readonly_context"]["previous_sentences"]) == previous
        assert tuple(row["id"] for row in payload["readonly_context"]["next_sentences"]) == following
        assert ("words" in payload) == ("protected_spans" in payload) == boundary
        if boundary:
            assert [word["id"] for word in payload["words"]] == ["w6", "w7"]
            assert payload["protected_spans"] == [k.protected_spans[0].to_dict()]


def test_t8_only_payload_omits_word_evidence_and_locks_following_sentence_boundaries():
    a, k, g = case(("So", "Continue", "here."), ((0, 400), (1900, 2900), (3000, 4000)),
                   ("嗯", "继续", "这里"), owners=(1, 2, 2), duration=5000)
    window, = scope(a, k, g).windows
    judge_payload = build_judge_payload(window, g, a, k)
    assert [cue["role"] for cue in judge_payload["cues"]] == ["hesitation_lead", "next_context", "next_context"]
    decision = judge(window, g, "omit", adjust_next=True)
    refiner_payload = build_refiner_payload(window, decision, g, a, k)
    assert refiner_payload["mode"] == "revise_text"
    assert refiner_payload["cues"] == [{"chunk_id": "k2", "english_text": "Continue", "initial_chinese_text": "继续"}]
    for payload in (judge_payload, refiner_payload):
        assert {"words", "protected_spans", "boundary_chunk_ids"}.isdisjoint(payload)
    response = {"status": "proposed", "revisions": [{"chunk_id": "k3", "translated_text": "在这里"}]}
    with pytest.raises(ValueError, match="text revisions must use unique editable chunk IDs"):
        refine(response, window, decision, (a, k, g))


@pytest.mark.parametrize("action", ["adjust_boundary", "revise_text"])
def test_refiner_expands_a_single_target_only_for_boundary_adjustment(action):
    a, k, g = case(
        ("We", "can", "wait", "until", "tomorrow."),
        ((0, 500), (600, 1100), (1200, 2300), (2400, 2800), (2900, 3700)),
        ("我们", "可以等", "到明天。"), owners=(1, 1, 1, 1, 1), chunk_sizes=(1, 2, 2), duration=4200,
    )
    window, = scope(a, k, g).windows
    decision = judge(window, g, action, target_chunk_ids=["k1"])
    payload = build_refiner_payload(window, decision, g, a, k)
    cue_ids = [cue["chunk_id"] for cue in payload["cues"]]

    if action == "adjust_boundary":
        assert cue_ids == payload["boundary_chunk_ids"] == ["k1", "k2", "k3"]
        response = boundary_output(("w1", "w2", "我们可以"), ("w3", "w3", "等"), ("w4", "w5", "到明天。"))
        proposal, omitted = refine(response, window, decision, (a, k, g))
        assert proposal == (
            Group(("w1", "w2"), "我们可以", ("k1", "k2")), Group(("w3",), "等", ("k2",)), g[2],
        )
        assert omitted == ()
    else:
        assert cue_ids == ["k1"]
        assert "boundary_chunk_ids" not in payload
        response = {"status": "proposed", "revisions": [{"chunk_id": "k2", "translated_text": "等待"}]}
        with pytest.raises(ValueError, match="text revisions must use unique editable chunk IDs"):
            refine(response, window, decision, (a, k, g))


def test_boundary_expansion_leaves_other_sentences_locked_in_composite_window():
    a, k, g = case(
        ("So", "We", "agreed.", "She", "came", "today."),
        ((0, 400), (1900, 2400), (2500, 3400), (3500, 3900), (4000, 5000), (5100, 6100)),
        ("嗯", "我们", "同意了。她", "今天来了。"), owners=(1, 2, 2, 3, 3, 3), chunk_sizes=(1, 1, 2, 2),
        duration=6600,
    )
    window, = scope(a, k, g).windows
    assert window.triggers == ("T3", "T8")
    assert window.boundary_chunk_indices == {1, 2, 3}
    decision = judge(window, g, "adjust_boundary", target_chunk_ids=["k2"])
    payload = build_refiner_payload(window, decision, g, a, k)
    assert [cue["chunk_id"] for cue in payload["cues"]] == payload["boundary_chunk_ids"] == ["k2", "k3"]
    assert [cue["chunk_id"] for cue in payload["readonly_cues"]] == ["k1", "k4"]

    original = (
        ("w1", "w1", "嗯"), ("w2", "w2", "我们"), ("w3", "w4", "同意了。她"), ("w5", "w6", "今天来了。"),
    )
    assert refine(boundary_output(*original), window, decision, (a, k, g)) == (g, ())
    with pytest.raises(ValueError, match="text change affects a locked or untargeted chunk"):
        refine(boundary_output(("w1", "w1", "所以"), *original[1:]), window, decision, (a, k, g))
    with pytest.raises(ValueError, match="text change affects a locked or untargeted chunk"):
        refine(boundary_output(*original[:3], ("w5", "w6", "来了。")), window, decision, (a, k, g))
    with pytest.raises(ValueError, match="boundary change affects a locked or untargeted chunk"):
        response = boundary_output(*original[:3], ("w5", "w5", "来了"), ("w6", "w6", "今天"))
        refine(response, window, decision, (a, k, g))


@pytest.mark.parametrize("change,message", [
    ({"decision": "adjust_boundary"}, "unauthorized Judge decision"),
    ({"word_ids": ["w1"]}, "invalid Judge response fields"),
])
def test_text_only_judge_rejects_unauthorized_action_or_field(change, message):
    a, k, g = case(("In 1929.",), ((0, 2200),), ("当时",))
    window, = scope(a, k, g).windows
    response = {"decision": "revise_text", "target_chunk_ids": ["k1"], "guidance": "Restore the year.",
                "reason": "The year is missing.", **change}
    with pytest.raises(ValueError, match=message):
        parse_judge_decision(response, window, g)


@pytest.mark.parametrize("change", [{"word_ids": ["w1"]}, {"first_word_id": "w1"}])
def test_text_only_refiner_rejects_word_edits(change):
    data = case(("In 1929.",), ((0, 2200),), ("当时",))
    window, = scope(*data).windows
    decision = judge(window, data[2], "revise_text")
    response = {"status": "proposed", "revisions": [{"chunk_id": "k1", "translated_text": "1929年", **change}]}
    with pytest.raises(ValueError, match="invalid text revision fields"):
        refine(response, window, decision, data)


@pytest.mark.parametrize("damage,message", [
    ("missing", "covered exactly once"),
    ("duplicate", "covered exactly once"),
    ("outside", "outside-window"),
    ("time", "invalid translated_text fields"),
    ("blank", "invalid blank"),
])
def test_refiner_boundary_proposal_requires_exact_source_coverage_and_only_schema_fields(damage, message):
    data = case(chinese=("甲" * 33, "乙"), owners=(1, 1))
    window, = scope(*data).windows
    decision = judge(window, data[2], "adjust_boundary", target_chunk_ids=["k1"])
    response = boundary_output(("w1", "w1", "甲"), ("w2", "w2", "乙"))
    cues = response["cues"]
    if damage == "missing":
        cues.pop()
    elif damage == "duplicate":
        cues[1] = dict(cues[0])
    elif damage == "outside":
        cues[1]["last_word_id"] = "w3"
    elif damage == "time":
        cues[0]["start_ms"] = 0
    elif damage == "blank":
        cues[0]["translated_text"] = " "
    with pytest.raises(ValueError, match=message):
        refine(response, window, decision, data)


@pytest.mark.parametrize("texts,times,error", [
    (("a" * 42, "b" * 42), ((0, 2000), (2100, 4100)), "English length above 84"),
    (("a" * 85, "b"), ((0, 4200), (4300, 5300)), "English length above 84"),
    (("First", "second."), ((0, 3500), (3501, 7001)), "base duration above 7000"),
    (("First", "second."), ((0, 7500), (7600, 10001)), "base duration above 10000"),
])
def test_path_b_rejects_new_or_worse_length_and_duration_violations(texts, times, error):
    data = case(texts, times, ("甲" * 33, "乙"), owners=(1, 1), duration=11000)
    window, = scope(*data).windows
    decision = judge(window, data[2], "adjust_boundary", target_chunk_ids=["k1"])
    with pytest.raises(ValueError, match=error):
        refine(boundary_output(("w1", "w2", "译")), window, decision, data)


def test_path_b_allows_recut_at_exact_english_length_and_preferred_duration_limits():
    data = case(("a" * 41, "b" * 42), ((0, 3500), (3501, 7000)), ("甲" * 33, "乙"),
                owners=(1, 1), duration=8000)
    window, = scope(*data).windows
    decision = judge(window, data[2], "adjust_boundary")
    proposal, omitted = refine(boundary_output(("w1", "w2", "译")), window, decision, data)
    cue, = final_cues(proposal, data[0], data[1].media, data[1].policy)
    assert len(cue.english_text) == 84
    assert (cue.start_ms, cue.base_end_ms, cue.final_end_ms) == (0, 7000, 7000)
    assert omitted == ()


@pytest.mark.parametrize("end", [8600, 10000])
def test_path_b_allows_recut_up_to_hard_duration_limit_when_source_already_exceeds_preferred_limit(end):
    a, k, g = case(("First", "second."), ((0, 7500), (7600, end)), ("甲" * 33, "乙"),
                   owners=(1, 1), duration=11000)
    window, = scope(a, k, g).windows
    decision = judge(window, g, "adjust_boundary")
    proposal, omitted = refine(boundary_output(("w1", "w2", "译")), window, decision, (a, k, g))
    cue, = final_cues(proposal, a, k.media, k.policy)
    assert (cue.start_ms, cue.base_end_ms, cue.final_end_ms) == (0, end, end)
    assert omitted == ()


def test_path_b_rejects_more_cues_over_preferred_duration_even_when_maximum_improves():
    data = case(("First", "and", "second", "together."), ((0, 7200), (7300, 9000), (9100, 12500), (12600, 14700)),
                ("甲" * 33, "乙"), owners=(1, 1, 1, 1), chunk_sizes=(2, 2), duration=15000)
    window, = scope(*data).windows
    decision = judge(window, data[2], "adjust_boundary")
    with pytest.raises(ValueError, match="base duration above 7000"):
        refine(boundary_output(("w1", "w1", "甲"), ("w2", "w4", "乙")), window, decision, data)


@pytest.mark.parametrize("times,chunk_sizes,ranges", [
    pytest.param(((0, 1000), (1100, 2100), (2200, 2800)), (1, 2),
                 (("w1", "w2", "甲"), ("w3", "w3", "乙")), id="new-fragment"),
    pytest.param(((0, 700), (750, 1100), (1200, 1600), (1700, 2400), (2500, 3200)), (2, 1, 2),
                 (("w1", "w1", "甲"), ("w2", "w4", "乙"), ("w5", "w5", "丙")), id="higher-count"),
    pytest.param(((0, 800), (900, 1800), (1900, 2450)), (1, 2),
                 (("w1", "w2", "甲"), ("w3", "w3", "乙")), id="greater-shortfall"),
])
def test_path_b_rejects_new_short_fragment_greater_count_or_greater_shortfall(times, chunk_sizes, ranges):
    data = case(("Spoken",) * len(times), times, ("甲" * 33,) + ("乙",) * (len(chunk_sizes) - 1),
                owners=(1,) * len(times), chunk_sizes=chunk_sizes, duration=4000)
    window, = scope(*data).windows
    decision = judge(window, data[2], "adjust_boundary", target_chunk_ids=["k1"])
    with pytest.raises(ValueError, match="worsens short intra-sentence fragments"):
        refine(boundary_output(*ranges), window, decision, data)


@pytest.mark.parametrize("gap,allowed", [(499, True), (500, False)])
def test_cross_original_sentence_merge_gap_is_strict(gap, allowed):
    a, k, _ = case(times=((0, 1000), (1000 + gap, 2000 + gap)))
    merged = Group(("w1", "w2"), "甲乙", ("k1", "k2"))
    assert merge_allowed(merged, a, k.policy, chunks=k) == allowed


@pytest.mark.parametrize("guard,sentence_updates", [
    ("section", ({}, {})),
    ("speaker_label", ({"speaker_label": "BUFFETT"}, {"speaker_label": "MUNGER"})),
    ("speaker_group", ({"speaker_group": "spk1"}, {"speaker_group": "spk2"})),
    ("speaker_change", ({"boundary_source": BoundarySource.SPEAKER_CHANGE}, {})),
    ("unknown_speaker", ({"speaker_label": "BUFFETT"}, {"speaker_label": None}, {"speaker_label": "MUNGER"})),
    ("unknown_bridge_despite_official_match", (
        {"speaker_label": "BUFFETT", "speaker_label_source": SpeakerLabelSource.EXPLICIT, "speaker_group": "spk1"},
        {"speaker_label": None},
        {"speaker_label": "BUFFETT", "speaker_label_source": SpeakerLabelSource.INHERITED, "speaker_group": "spk2"},
    )),
])
def test_merge_guard_rejects_cross_section_cross_speaker_and_unknown_speaker_bridging(guard, sentence_updates):
    count = len(sentence_updates)
    a, k, _ = case(("Spoken.",) * count, tuple((i * 1100, i * 1100 + 1000) for i in range(count)),
                   ("译",) * count, duration=4000)
    merged = Group(tuple(word.id for word in a.words), "译", tuple(chunk.id for chunk in k.chunks))
    assert merge_allowed(merged, a, k.policy, chunks=k)
    first, rest = a.sentences[0].id, a.sentences[-1].id
    sections = (SourceSectionDTO("sec1", "First", first, first), SourceSectionDTO("sec2", "Second", rest, rest))
    if guard != "section":
        sections = (SourceSectionDTO("sec1", "Current", first, rest),)
    a = replace(a, sections=sections, sentences=tuple(
        replace(sentence, **update) for sentence, update in zip(a.sentences, sentence_updates, strict=True)
    ))
    assert not merge_allowed(merged, a, k.policy, chunks=k)


def test_scope_rejects_connected_sentence_group_crossing_sections():
    a, k, g = case(chinese=("译",), chunk_sizes=(2,))
    a = replace(a, sections=(SourceSectionDTO("sec1", "First", "s1", "s1"),
                             SourceSectionDTO("sec2", "Second", "s2", "s2")))
    with pytest.raises(ValueError, match="complete sentence group crosses a section"):
        scope(a, k, g)


def test_path_b_rejects_new_cross_sentence_merge_even_when_legacy_merge_rule_allows_it():
    a, k, g = case(("Yeah.", "I", "agree", "today."), ((0, 400), (460, 1300), (1400, 2300), (2400, 3300)),
                   ("甲" * 33, "乙"), owners=(1, 2, 2, 2), chunk_sizes=(2, 2), duration=4000)
    a = replace(a, sections=(SourceSectionDTO("sec1", "Current", "s1", "s2"),),
                sentences=tuple(replace(s, speaker_label="BUFFETT") for s in a.sentences))
    expanded_lead = Group(("w1", "w2", "w3"), "甲", ("k1", "k2"))
    assert merge_allowed(expanded_lead, a, k.policy, chunks=k)
    window, = scope(a, k, g).windows
    decision = judge(window, g, "adjust_boundary")
    with pytest.raises(ValueError, match="new cue must stay within one source sentence"):
        refine(boundary_output(("w1", "w3", "甲"), ("w4", "w4", "乙")), window, decision, (a, k, g))


@pytest.mark.parametrize("gap,allowed", [(1499, True), (1500, False)])
def test_path_b_preserves_a_punctuation_pause_of_at_least_1500_ms(gap, allowed):
    data = case(("First,", "second."), ((0, 1000), (1000 + gap, 2000 + gap)),
                ("甲" * 33, "乙"), owners=(1, 1), duration=4000)
    window, = scope(*data).windows
    decision = judge(window, data[2], "adjust_boundary")
    response = boundary_output(("w1", "w2", "译"))
    if allowed:
        assert refine(response, window, decision, data)[0][0].word_ids == ("w1", "w2")
    else:
        with pytest.raises(ValueError, match="punctuation pause of at least 1500 ms"):
            refine(response, window, decision, data)


def test_path_b_rejects_splitting_a_protected_span_between_cues():
    a, k, g = case(("New", "York", "grew."), ((0, 1000), (1100, 2100), (2200, 3200)),
                   ("甲" * 33, "乙"), owners=(1, 1, 1), chunk_sizes=(2, 1), duration=4000)
    k = replace(k, protected_spans=(ProtectedSpanDTO("w1", "w2", "proper_name"),))
    window, = scope(a, k, g).windows
    decision = judge(window, g, "adjust_boundary", target_chunk_ids=["k1"])
    with pytest.raises(ValueError, match="known protected span split"):
        refine(boundary_output(("w1", "w1", "甲"), ("w2", "w3", "乙")), window, decision, (a, k, g))


def test_path_b_rejects_splitting_a_protected_span_at_an_omitted_cue():
    a, k, g = case(("So", "we", "continue."), ((0, 400), (1900, 2700), (2800, 3800)),
                   ("嗯", "甲" * 33), owners=(1, 2, 2), chunk_sizes=(1, 2), duration=4500)
    window, = scope(a, k, g).windows
    decision = judge(window, g, "adjust_boundary", omit=True)
    response = boundary_output(("w2", "w3", "继续"), omitted=(("w1", "w1", "Hesitation."),))
    assert refine(response, window, decision, (a, k, g))[1][0].word_ids == ("w1",)
    # Exercise parser defense with synthetic protection straddling the immutable lead.
    protected = replace(k, protected_spans=(ProtectedSpanDTO("w1", "w2", "proper_name"),))
    with pytest.raises(ValueError, match="known protected span split"):
        refine(response, window, decision, (a, protected, g))


def test_boundary_refiner_keeps_word_anchors_and_final_initial_chunk_provenance():
    a, k, g = case(("First", "second."), ((0, 1000), (1200, 2200)), ("甲" * 33, "乙"), owners=(1, 1))
    window, = scope(a, k, g).windows
    decision = judge(window, g, "adjust_boundary")
    proposal, omitted = refine(boundary_output(("w1", "w2", "完整意思")), window, decision, (a, k, g))
    cue, = final_cues(proposal, a, k.media, k.policy)
    assert (cue.start_ms, cue.base_end_ms, cue.english_text) == (0, 2200, "First second.")
    assert (cue.word_ids, cue.sentence_ids, cue.initial_chunk_ids) == (("w1", "w2"), ("s1",), ("k1", "k2"))
    assert omitted == ()


def test_recut_inherits_trim_only_at_source_start_and_keeps_acoustic_word_evidence():
    a, k, g = case(("I", "was", "reading", "the", "report", "last", "night."),
                   ((0, 200), (250, 400), (3200, 3700), (3700, 4300), (4300, 4700), (4800, 5400), (5400, 6000)),
                   ("甲" * 33, "乙"), owners=(1,) * 7, chunk_sizes=(5, 2), duration=6500)
    first, second = k.chunks
    k = replace(k, chunks=(replace(first, source_start_ms=0, start_ms=3200), second),
                protected_spans=(ProtectedSpanDTO("w1", "w3", "pause-lead.trim-start.v1"),))
    k.validate_against_alignment(a)
    g = tuple(Group.from_source(k, group.word_ids, group.chinese, group.initial_chunk_ids) for group in g)
    window, = scope(a, k, g).windows
    payload = build_judge_payload(window, g, a, k)
    assert payload["cues"][0]["start_ms"] == 3200
    assert payload["cues"][0]["base_duration_ms"] == 1500
    assert payload["words"][0]["start_ms"] == 0

    decision = judge(window, g, "adjust_boundary")
    proposal, _ = refine(boundary_output(("w1", "w4", "我在读"), ("w5", "w7", "昨晚的报告")),
                         window, decision, (a, k, g))
    cues = final_cues(proposal, a, k.media, k.policy)
    assert [(c.start_ms, c.base_end_ms) for c in cues] == [(3200, 4300), (4300, 6000)]
    assert cues[1].initial_chunk_ids == ("k1", "k2")


def test_accepted_same_sentence_recut_keeps_english_cps_and_short_gap_warnings():
    a, k, g = case(("a" * 36, "b" * 31, "Third."), ((0, 1000), (1010, 2010), (2020, 3020)),
                   ("甲" * 33, "乙", "丙"), owners=(1, 1, 2),
                   frames=range(0, 4000000, 40000), duration=4000)
    window, = scope(a, k, g).windows
    decision = judge(window, g, "adjust_boundary")
    proposal, _ = refine(boundary_output(("w1", "w2", "甲乙")), window, decision, (a, k, g))
    row, _ = trial(proposal + g[2:], a, k.media, k.policy)
    assert {"english_cps", "short_gap"} <= set(row["issues"])


def test_text_refiner_leaves_timing_intact_and_keeps_actual_reading_warnings():
    a, k, g = case(("x" * 80 + "9",), ((0, 7001),), ("甲",), duration=8000)
    window, = scope(a, k, g).windows
    decision = judge(window, g, "revise_text")
    proposed, omitted = refine({"status": "proposed", "revisions": [{"chunk_id": "k1", "translated_text": "甲" * 80}]},
                               window, decision, (a, k, g))
    row, = trial(proposed, a, k.media, k.policy)
    assert {"english_length", "base_duration", "display_duration", "chinese_length", "chinese_cps"} <= set(row["issues"])
    cue, = final_cues(proposed, a, k.media, k.policy)
    assert cue.chinese_text == "甲" * 80
    assert cue.word_ids == g[0].word_ids
    assert (cue.start_ms, cue.base_end_ms, cue.final_end_ms) == (0, 7001, 7001)
    assert omitted == ()


@pytest.mark.parametrize("lead,opening,opening_times,speaker_group", [
    (("Yeah.",), ("if", "they're", "buying", "it", "back"), (
        (460, 640), (660, 1000), (1030, 1350), (1400, 1600), (1620, 2200)), None),
    (("OK,", "thanks."), ("you", "mentioned", "earlier"), (
        (360, 600), (620, 1070), (1100, 2000)), "spk20"),
], ids=("k1668", "k1317"))
def test_v15_legal_short_lead_is_preserved_as_an_initial_boundary(lead, opening, opening_times, speaker_group):
    lead_times = ((0, 400),) if len(lead) == 1 else ((0, 150), (180, 340))
    a, k, g = case(lead + opening + ("today.",), lead_times + opening_times + ((2300, 3300),),
                   ("甲" * 33, "乙"), owners=(1,) * len(lead) + (2,) * (len(opening) + 1),
                   chunk_sizes=(len(lead) + len(opening), 1), duration=4000)
    a = replace(a, sections=(SourceSectionDTO("sec1", "Current", "s1", "s2"),), sentences=(
        replace(a.sentences[0], speaker_label="Speaker", speaker_label_source=SpeakerLabelSource.EXPLICIT,
                speaker_group=speaker_group),
        replace(a.sentences[1], speaker_label="Speaker", speaker_label_source=SpeakerLabelSource.EXPLICIT),
    ))
    assert k.chunks[0].sentence_ids == ("s1", "s2")
    assert g[0].word_ids[-1] != a.sentences[1].last_word_id
    assert merge_allowed(g[0], a, k.policy, chunks=k)
    window, = scope(a, k, g).windows
    decision = judge(window, g, "adjust_boundary")
    proposal, omitted = refine(boundary_output(*(
        (group.word_ids[0], group.word_ids[-1], group.chinese) for group in g
    )), window, decision, (a, k, g))
    assert proposal == g
    assert omitted == ()
    assert final_cues(proposal, a, k.media, k.policy)[0].sentence_ids == ("s1", "s2")


def test_polished_full_has_separate_policy_identity_and_reserved_scope_planner():
    default = postprocessing_policy_spec("conditional_local")
    polished = postprocessing_policy_spec("polished_full")
    assert default["review_mode"] == "conditional_local"
    assert polished["review_mode"] == "polished_full"
    assert default != polished
    with pytest.raises(NotImplementedError, match="polished_full.*reserved for P2"):
        scope(*case(), review_mode="polished_full")
