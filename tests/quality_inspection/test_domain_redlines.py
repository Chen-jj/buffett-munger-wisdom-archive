from dataclasses import FrozenInstanceError, replace

import pytest

from quality_inspection.domain.models import PreflightCueMetric, RedlineFinding, SrtCueRecord
from quality_inspection.domain.redlines import (
    build_redline_summary,
    evaluate_r1_source_integrity,
    evaluate_r2_timeline,
    evaluate_r3_speaker_chapter_isolation,
    evaluate_r4_bilingual_contract,
    evaluate_r6_from_preflight,
)


@pytest.fixture
def artifacts():
    words = [
        {"id": "w1", "text": "We", "start_ms": 100, "end_ms": 500},
        {"id": "w2", "text": "agree.", "start_ms": 500, "end_ms": 900},
        {"id": "w3", "text": "Really?", "start_ms": 1000, "end_ms": 2000},
    ]
    alignment = {
        "words": words,
        "sentences": [
            {"id": "s1", "first_word_id": "w1", "last_word_id": "w2", "speaker_label": "Alice",
             "speaker_label_source": "explicit", "boundary_source": "fused_punctuation"},
            {"id": "s2", "first_word_id": "w3", "last_word_id": "w3", "speaker_label": "Alice",
             "speaker_label_source": "inherited", "boundary_source": "document_end"},
        ],
        "sections": [{"id": "sec1", "first_sentence_id": "s1", "last_sentence_id": "s2"}],
    }
    chunks = {
        "chunks": [
            {"id": "k1", "word_ids": ["w1", "w2"], "english_text": "We agree.", "start_ms": 100, "base_end_ms": 900},
            {"id": "k2", "word_ids": ["w3"], "english_text": "Really?", "start_ms": 1000, "base_end_ms": 2000},
        ],
    }
    translation = {"chunks": [
        {"id": "k1", "translated_text": "我们同意"},
        {"id": "k2", "translated_text": "真的吗？"},
    ]}
    draft = {
        "cues": [
            {"id": f"c{index}", "word_ids": [word["id"]], "sentence_ids": [f"s{sentence}"],
             "english_text": word["text"], "chinese_text": chinese, "start_ms": word["start_ms"],
             "base_end_ms": word["end_ms"], "final_end_ms": word["end_ms"], "initial_chunk_ids": [f"k{sentence}"]}
            for index, (word, chinese, sentence) in enumerate(zip(words, ("我们", "同意", "真的吗？"), (1, 1, 2)), 1)
        ],
        "omitted_cues": [],
    }
    return alignment, chunks, translation, draft


def _omit(draft, index):
    row = draft["cues"].pop(index)
    omitted = {key: value for key, value in row.items()
               if key in ("word_ids", "sentence_ids", "english_text", "initial_chunk_ids", "start_ms")}
    omitted.update(initial_chinese_text=row["chinese_text"], end_ms=row["base_end_ms"], reason="approved_omission")
    draft["omitted_cues"].append(omitted)
    for position, cue in enumerate(draft["cues"], 1):
        cue["id"] = f"c{position}"
    return omitted


def _tracks(draft):
    result = {"english": [], "chinese": [], "bilingual": []}
    for index, row in enumerate(draft["cues"], 1):
        english, chinese = row["english_text"], row["chinese_text"]
        for track, text in zip(result, (english, chinese, f"{chinese}\n{english}")):
            result[track].append(SrtCueRecord(index, row["start_ms"], row["final_end_ms"], text))
    return {track: tuple(cues) for track, cues in result.items()}


def test_finding_serialization_and_frozen_fields():
    finding = RedlineFinding("R1", "missing_word", "error", None, None, None, "A source word is missing.")
    expected = {
        "rule_id": "R1",
        "code": "missing_word",
        "severity": "error",
        "cue_id": None,
        "start_ms": None,
        "end_ms": None,
        "reason": "A source word is missing.",
    }
    assert finding.to_dict() == expected
    assert replace(finding, details={}).to_dict() == {**expected, "details": {}}
    assert replace(finding, details={"word_id": "w1"}).to_dict() == {**expected, "details": {"word_id": "w1"}}
    with pytest.raises(FrozenInstanceError):
        finding.code = "other"


def test_r1_accepts_current_artifact_chain(artifacts):
    assert evaluate_r1_source_integrity(*artifacts) == ()


def test_r1_accounts_for_pre_chunk_omissions_once_across_chunks_and_draft(artifacts):
    alignment, chunks, translation, draft = artifacts
    alignment["words"][1].update(start_ms=3000, end_ms=3400)
    alignment["words"][2].update(start_ms=4000, end_ms=5000)
    chunks["omitted_word_ranges"] = [["w1", "w2"]]
    chunks["chunks"].pop(0)
    translation["chunks"].pop(0)
    draft["cues"] = draft["cues"][2:]
    assert not evaluate_r1_source_integrity(*artifacts)
    draft["omitted_cues"].append({"word_ids": ["w1", "w2"], "english_text": "We agree."})
    assert any(f.code == "duplicate_word" for f in evaluate_r1_source_integrity(*artifacts))


@pytest.mark.parametrize("ranges", [None, "w1", [[]], [["w2"]], [["w1", "w2"]], [["w9"]]])
def test_r1_rejects_invalid_or_unpaused_omissions(artifacts, ranges):
    artifacts[1]["omitted_word_ranges"] = ranges
    assert any(f.code == "invalid_omission" for f in evaluate_r1_source_integrity(*artifacts))


def test_r2_uses_trimmed_display_start_and_rejects_overlaps_and_empty_windows():
    trimmed = {"id": "k2", "source_start_ms": 900, "start_ms": 4000, "base_end_ms": 5000}
    plan = {"schema_version": "subtitle.source-chunks.v2",
            "chunks": [{"id": "k1", "start_ms": 100, "base_end_ms": 900}, trimmed]}
    assert not evaluate_r2_timeline(plan, 5000, {})
    trimmed["start_ms"] = 5000
    assert [f.code for f in evaluate_r2_timeline(plan, 5000, {})] == ["nonpositive_duration"]
    trimmed["start_ms"] = 800
    assert [f.code for f in evaluate_r2_timeline(plan, 5000, {})] == ["overlap"]


@pytest.mark.parametrize("index", [0, 1, 2])
def test_r1_accepts_omitted_cues_interleaved_by_source_order(artifacts, index):
    _omit(artifacts[3], index)
    assert evaluate_r1_source_integrity(*artifacts) == ()


def test_r1_reconstructs_arbitrarily_attached_source_punctuation(artifacts):
    artifacts[0]["words"][0]["text"] = "We ("
    artifacts[0]["words"][1]["text"] = "agree.)"
    artifacts[1]["chunks"][0]["english_text"] = "We (agree.)"
    artifacts[3]["cues"][0]["english_text"] = "We ("
    artifacts[3]["cues"][1]["english_text"] = "agree.)"
    assert evaluate_r1_source_integrity(*artifacts) == ()


@pytest.mark.parametrize(("stage", "key", "indices", "code", "source_id"), [
    (0, "words", [0, 2], "missing_word", "w2"),
    (0, "words", [0, 0, 2], "duplicate_word", "w1"),
    (0, "words", [0, 2, 1], "out_of_order_word", "w2"),
    (1, "chunks", [0], "missing_word", "w3"),
    (1, "chunks", [0, 0, 1], "duplicate_word", "w1"),
    (1, "chunks", [1, 0], "out_of_order_word", "w1"),
    (2, "chunks", [1], "missing_chunk", "k1"),
    (2, "chunks", [0, 0, 1], "duplicate_chunk", "k1"),
    (2, "chunks", [1, 0], "out_of_order_chunk", "k1"),
    (3, "cues", [0, 2], "missing_word", "w2"),
    (3, "cues", [0, 1, 1, 2], "duplicate_word", "w2"),
    (3, "cues", [0, 2, 1], "out_of_order_word", "w2"),
])
def test_r1_reports_loss_duplicates_and_disorder(artifacts, stage, key, indices, code, source_id):
    artifact = artifacts[stage]
    rows = artifact[key]
    artifact[key] = [rows[index] for index in indices]
    findings = evaluate_r1_source_integrity(*artifacts)
    assert any(finding.code == code and source_id in finding.reason for finding in findings)
    assert all(finding.rule_id == "R1" and finding.severity == "error" for finding in findings)


@pytest.mark.parametrize(("stage", "key", "omitted"), [(1, "chunks", False), (3, "cues", False),
                                                       (3, "omitted_cues", True)])
def test_r1_reconstructs_english_at_each_stage(artifacts, stage, key, omitted):
    if omitted:
        _omit(artifacts[3], 0)
    artifacts[stage][key][0]["english_text"] = "Substituted text"
    [finding] = evaluate_r1_source_integrity(*artifacts)
    assert finding.code == "english_text_mismatch"
    assert finding.cue_id == ("c1" if key == "cues" else None)
    assert finding.start_ms == 100
    assert finding.end_ms == (900 if stage == 1 else 500)


@pytest.mark.parametrize("word_ids", [None, "w1", {}, [], ["w1", {}, None], [{}], ["w999"]])
def test_r1_reports_corrupt_cue_word_ids_with_cue_evidence(artifacts, word_ids):
    artifacts[3]["cues"][0]["word_ids"] = word_ids
    findings = evaluate_r1_source_integrity(*artifacts)
    observed = [finding for finding in findings if finding.cue_id == "c1"]
    assert any(finding.code in {"invalid_word_ids", "unexpected_word"} for finding in observed)
    assert all((finding.start_ms, finding.end_ms) == (100, 500) for finding in observed)


@pytest.mark.parametrize(("rows", "code"), [(None, "invalid_sequence"), ({"cues": []}, "invalid_sequence"),
                                            ([None, "broken"], "invalid_entry"), ([{}], "invalid_word_ids")])
def test_r1_reports_malformed_draft_sequences(artifacts, rows, code):
    artifacts[3]["cues"] = rows
    assert any(finding.code == code for finding in evaluate_r1_source_integrity(*artifacts))


def test_r1_reports_unknown_translation_chunk(artifacts):
    artifacts[2]["chunks"][0]["id"] = "k99"
    findings = evaluate_r1_source_integrity(*artifacts)
    assert {finding.code for finding in findings} == {"missing_chunk", "unexpected_chunk"}


def test_r1_reports_duplicate_across_omitted_and_displayed_ranges(artifacts):
    draft = artifacts[3]
    omitted = _omit(draft, 1)
    draft["cues"][0].update(word_ids=["w1", "w2"], english_text="We agree.")
    [finding] = evaluate_r1_source_integrity(*artifacts)
    assert finding.code == "duplicate_word"
    assert omitted["word_ids"][0] in finding.reason


def test_r1_omitted_range_cannot_fill_a_hole_inside_a_displayed_cue(artifacts):
    draft = artifacts[3]
    _omit(draft, 1)
    draft["cues"][0].update(word_ids=["w1", "w3"], english_text="We Really?")
    draft["cues"].pop()
    findings = evaluate_r1_source_integrity(*artifacts)
    assert any(finding.code == "out_of_order_word" and "w2" in finding.reason for finding in findings)


def test_r1_does_not_sort_away_disorder_in_omitted_cues(artifacts):
    draft = artifacts[3]
    _omit(draft, 2)
    _omit(draft, 0)
    findings = evaluate_r1_source_integrity(*artifacts)
    assert any(finding.code == "out_of_order_word" and "w1" in finding.reason for finding in findings)


def test_r2_accepts_touching_cues_and_media_end(artifacts):
    draft = artifacts[3]
    assert evaluate_r2_timeline(draft, 2000, _tracks(draft)) == ()
    assert evaluate_r2_timeline(draft, None, _tracks(draft)) == ()


@pytest.mark.parametrize("target", ["draft", "english", "chinese", "bilingual"])
@pytest.mark.parametrize(("start", "end", "code"), [
    (500, 500, "nonpositive_duration"),
    (550, 500, "nonpositive_duration"),
    (-100, 250, "negative_timestamp"),
    (500, 2100, "exceeds_media_duration"),
    (50, 400, "time_reversal"),
    (400, 950, "overlap"),
])
def test_r2_detects_invalid_ranges_on_all_timelines(artifacts, target, start, end, code):
    draft = artifacts[3]
    tracks = _tracks(draft)
    if target == "draft":
        draft["cues"][1].update(start_ms=start, final_end_ms=end)
    else:
        old = tracks[target]
        tracks[target] = (old[0], replace(old[1], start_ms=start, end_ms=end), old[2])
    findings = evaluate_r2_timeline(draft, 2000, tracks)
    [finding] = [finding for finding in findings if finding.code == code]
    assert finding.rule_id == "R2"
    assert (finding.cue_id, finding.start_ms, finding.end_ms) == ("c2", start, end)


def test_r2_flags_missing_final_timing_despite_valid_base_timing(artifacts):
    draft = artifacts[3]
    del draft["cues"][0]["final_end_ms"]
    [finding] = evaluate_r2_timeline(draft, None, {})
    assert (finding.code, finding.cue_id, finding.start_ms, finding.end_ms) == (
        "invalid_timestamp", "c1", 100, None,
    )


def test_chinese_srt_matches_display_windows_and_reports_the_group_head(artifacts):
    draft = artifacts[3]
    for row in draft["cues"][1:]:
        row.update(chinese_display_group_id="dg1", chinese_text="同意了吗？")
    tracks = _tracks(draft)
    first, head, tail = tracks["chinese"]
    tracks["chinese"] = (first, replace(head, end_ms=tail.end_ms))

    assert evaluate_r2_timeline(draft, 2000, tracks) == ()
    assert evaluate_r4_bilingual_contract(draft, tracks) == ()
    tracks["chinese"] = (first, head)
    for evaluate, args in ((evaluate_r2_timeline, (draft, 2000, tracks)), (evaluate_r4_bilingual_contract, (draft, tracks))):
        [finding] = evaluate(*args)
        assert (finding.cue_id, finding.code) == ("c2", "timing_mismatch")


@pytest.mark.parametrize("invalid", ["discontinuous", "different_text"])
def test_r4_reports_invalid_display_group(artifacts, invalid):
    draft = artifacts[3]
    first, second, last = draft["cues"]
    first["chinese_display_group_id"] = "dg1"
    other = last if invalid == "discontinuous" else second
    other["chinese_display_group_id"] = "dg1"
    expected = "invalid_display_group" if invalid == "discontinuous" else "display_group_text_mismatch"
    assert expected in {finding.code for finding in evaluate_r4_bilingual_contract(draft, _tracks(draft))}


def _cross_sentence_boundary(draft):
    draft["cues"][1]["word_ids"].append("w3")
    # Cue sentence_ids are intentionally stale. The actual words are authoritative.
    draft["cues"][1]["final_end_ms"] = 2000
    draft["cues"].pop()


def test_r3_accepts_single_section_and_speaker_or_unknown_speaker(artifacts):
    alignment, _, _, draft = artifacts
    _cross_sentence_boundary(draft)
    assert evaluate_r3_speaker_chapter_isolation(alignment, draft) == ()
    alignment["sentences"][1]["speaker_label"] = None
    assert evaluate_r3_speaker_chapter_isolation(alignment, draft) == ()


def test_r3_detects_cross_chapter_word_provenance(artifacts):
    alignment, _, _, draft = artifacts
    alignment["sections"][0]["last_sentence_id"] = "s1"
    alignment["sections"].append({"id": "sec2", "first_sentence_id": "s2", "last_sentence_id": "s2"})
    assert evaluate_r3_speaker_chapter_isolation(alignment, draft) == ()
    _cross_sentence_boundary(draft)
    [finding] = evaluate_r3_speaker_chapter_isolation(alignment, draft)
    assert (finding.rule_id, finding.code, finding.cue_id, finding.start_ms, finding.end_ms) == (
        "R3", "cross_section", "c2", 500, 2000,
    )
    assert "sec1" in finding.reason and "sec2" in finding.reason


@pytest.mark.parametrize("provenance", ["explicit", "inherited", "acoustic"])
def test_r3_detects_different_known_speakers(artifacts, provenance):
    alignment, _, _, draft = artifacts
    alignment["sentences"][1].update(speaker_label="Bob", speaker_label_source=provenance)
    assert evaluate_r3_speaker_chapter_isolation(alignment, draft) == ()
    _cross_sentence_boundary(draft)
    [finding] = evaluate_r3_speaker_chapter_isolation(alignment, draft)
    assert (finding.code, finding.cue_id) == ("mixed_speakers", "c2")
    assert "Alice" in finding.reason and "Bob" in finding.reason


def test_r3_detects_explicit_transition_even_if_speaker_labels_agree(artifacts):
    alignment, _, _, draft = artifacts
    alignment["sentences"][0]["boundary_source"] = "speaker_change"
    assert evaluate_r3_speaker_chapter_isolation(alignment, draft) == ()
    _cross_sentence_boundary(draft)
    [finding] = evaluate_r3_speaker_chapter_isolation(alignment, draft)
    assert (finding.code, finding.cue_id) == ("speaker_transition", "c2")


@pytest.mark.parametrize("boundary,code", [
    ("section", "cross_section"), ("label", "mixed_speakers"),
    ("anonymous", "mixed_speaker_groups"), ("transition", "speaker_transition"),
])
def test_r3_checks_provenance_across_both_members_of_a_display_group(artifacts, boundary, code):
    alignment, _, _, draft = artifacts
    left, right = alignment["sentences"]
    if boundary == "section":
        alignment["sections"][0]["last_sentence_id"] = "s1"
        alignment["sections"].append({"id": "sec2", "first_sentence_id": "s2", "last_sentence_id": "s2"})
    elif boundary == "label":
        right["speaker_label"] = "Bob"
    elif boundary == "anonymous":
        left.update(speaker_label=None, speaker_group="spk1")
        right.update(speaker_label=None, speaker_group="spk2")
    else:
        left["boundary_source"] = "speaker_change"

    assert evaluate_r3_speaker_chapter_isolation(alignment, draft) == ()
    for row in draft["cues"][1:]:
        row.update(chinese_display_group_id="dg1", chinese_text="仍然同意")
    [finding] = evaluate_r3_speaker_chapter_isolation(alignment, draft)
    assert (finding.code, finding.cue_id, finding.start_ms, finding.end_ms) == (code, "c2", 500, 2000)


def test_r4_accepts_exact_projected_srt_tracks(artifacts):
    draft = artifacts[3]
    _omit(draft, 1)
    assert evaluate_r4_bilingual_contract(draft, _tracks(draft)) == ()


@pytest.mark.parametrize("track", ["english", "chinese", "bilingual"])
@pytest.mark.parametrize("difference", ["missing", "too_few", "too_many"])
def test_r4_detects_missing_or_wrong_count_tracks(artifacts, track, difference):
    draft = artifacts[3]
    tracks = _tracks(draft)
    if difference == "missing":
        tracks.pop(track)
    elif difference == "too_few":
        tracks[track] = tracks[track][:-1]
    else:
        tracks[track] += (replace(tracks[track][-1], index=4),)
    [finding] = evaluate_r4_bilingual_contract(draft, tracks)
    assert finding.code == ("missing_srt_track" if difference == "missing" else "cue_count_mismatch")
    assert track in finding.reason


@pytest.mark.parametrize("track", ["english", "chinese", "bilingual"])
@pytest.mark.parametrize(("updates", "code"), [
    ({"index": 2}, "srt_index_mismatch"),
    ({"start_ms": 101}, "timing_mismatch"),
    ({"end_ms": 501}, "timing_mismatch"),
    ({"text": "wrong"}, "text_mismatch"),
    ({"text": ""}, "empty_srt_text"),
    ({"text": " \t "}, "empty_srt_text"),
])
def test_r4_detects_srt_index_timing_and_text_mismatches(artifacts, track, updates, code):
    draft = artifacts[3]
    tracks = _tracks(draft)
    first, *remaining = tracks[track]
    tracks[track] = (replace(first, **updates), *remaining)
    findings = evaluate_r4_bilingual_contract(draft, tracks)
    [finding] = [finding for finding in findings if finding.code == code]
    assert (finding.rule_id, finding.cue_id) == ("R4", "c1")
    assert track in finding.reason


@pytest.mark.parametrize("text", ["We\n我们", "我们 We", "我们\n\nWe", "我们\n \t"])
def test_r4_detects_wrong_bilingual_line_order_or_structure(artifacts, text):
    draft = artifacts[3]
    tracks = _tracks(draft)
    first, *remaining = tracks["bilingual"]
    tracks["bilingual"] = (replace(first, text=text), *remaining)
    findings = evaluate_r4_bilingual_contract(draft, tracks)
    assert any(finding.code == "bilingual_line_format" for finding in findings)


def test_r4_detects_wrong_draft_cue_id(artifacts):
    draft = artifacts[3]
    draft["cues"][0]["id"] = "c9"
    [finding] = evaluate_r4_bilingual_contract(draft, _tracks(draft))
    assert (finding.code, finding.cue_id) == ("draft_cue_id_mismatch", "c9")


@pytest.mark.parametrize("language", ["english", "chinese"])
@pytest.mark.parametrize("text", ["", " \t"])
def test_r4_detects_blank_draft_text(artifacts, language, text):
    draft = artifacts[3]
    draft["cues"][1][f"{language}_text"] = text
    findings = evaluate_r4_bilingual_contract(draft, _tracks(draft))
    [finding] = [finding for finding in findings if finding.code == "empty_draft_text"]
    assert finding.cue_id == "c2"
    assert language in finding.reason


@pytest.fixture
def metric():
    return PreflightCueMetric(
        cue_id="c1", start_ms=100, end_ms=500, ass_start_ms=100, ass_end_ms=500,
        chinese_line_count=2, english_line_count=2, max_chinese_width=300.0,
        max_english_width=320.0, box_height=100.0, within_safe_area=True,
    )


def test_r6_requires_one_chinese_line_only_for_group_members(metric):
    [finding] = evaluate_r6_from_preflight((metric,), (), merged_cue_ids=frozenset({"c1"}))
    assert (finding.code, finding.cue_id) == ("display_group_chinese_line_count", "c1")
    assert evaluate_r6_from_preflight((replace(metric, chinese_line_count=1),), (),
                                      merged_cue_ids=frozenset({"c1"})) == ()


def test_r6_accepts_limits_and_normalizes_preflight_evidence(metric):
    assert evaluate_r6_from_preflight((metric,), ()) == ()
    raw = {
        "rule_id": "whatever", "severity": "warning", "cue_id": "c1", "code": "outside_safe_area",
        "diagnostic": "Subtitle exceeds the right margin.", "start_ms": None, "end_ms": None,
        "observed_width": 350.0, "details": {"limit": 300.0},
    }
    [finding] = evaluate_r6_from_preflight(
        (replace(metric, within_safe_area=False),), (raw, raw),
    )
    assert finding.to_dict() == {
        "rule_id": "R6", "code": "outside_safe_area", "severity": "error", "cue_id": "c1",
        "start_ms": 100, "end_ms": 500, "reason": "Subtitle exceeds the right margin.",
        "details": {"observed_width": 350.0, "limit": 300.0},
    }


@pytest.mark.parametrize(("chinese", "english", "codes"), [
    (3, 1, {"chinese_line_limit"}),
    (1, 3, {"english_line_limit"}),
    (3, 2, {"chinese_line_limit", "total_line_limit"}),
    (2, 3, {"english_line_limit", "total_line_limit"}),
    (3, 3, {"chinese_line_limit", "english_line_limit", "total_line_limit"}),
])
def test_r6_checks_chinese_english_and_total_line_limits(metric, chinese, english, codes):
    changed = replace(metric, chinese_line_count=chinese, english_line_count=english)
    findings = evaluate_r6_from_preflight((changed,), ())
    assert {finding.code for finding in findings} == codes
    assert all(finding.rule_id == "R6" and finding.cue_id == "c1" for finding in findings)


def test_r6_deduplicates_by_cue_and_code(metric):
    first = replace(metric, within_safe_area=False)
    second = replace(first, cue_id="c2")
    findings = evaluate_r6_from_preflight((first, second, second), ())
    assert {(finding.cue_id, finding.code) for finding in findings} == {
        ("c1", "outside_safe_area"), ("c2", "outside_safe_area"),
    }
    assert len(findings) == 2


def test_redline_summary_defaults_to_not_run_for_r7():
    result = build_redline_summary((), (), (), (), (), ())
    expected_redlines = {
        **{f"R{index}": "PASS" for index in range(1, 7)},
        "R7": "NOT_RUN",
        **{f"R{index}": "PASS" for index in range(8, 14)},
    }
    assert result["hard_redline_passed"] is True
    assert result["redlines"] == expected_redlines
    assert result["raw_redlines"] == expected_redlines
    assert result["unresolved_s0_count"] == 0
    assert result["gate_status"] == "READY"
    assert result["findings"] == []


def test_r8_r9_r10_r11_r12_r13_deterministic_redlines_and_waiver():
    from archive_core.interfaces.review import ReviewCardDecisionDTO, ReviewDecisionsDTO
    from quality_inspection.domain.models import CueRecord
    from quality_inspection.domain.redlines import (
        evaluate_r8_zh_untranslated_ascii,
        evaluate_r9_dirty_source_artifact,
        evaluate_r10_large_official_drop,
        evaluate_r11_severe_internal_pause,
        evaluate_r12_verified_number_mismatch,
        evaluate_r13_pass1_refiner_fallback,
    )

    cues = (
        CueRecord("c1", ("w1", "w2"), ("s1",), "Our warns approach", "我觉得warns是对的做法", 0, 2000, 2000, ("k1",)),
        CueRecord("c2", ("w3",), ("s2",), "Visit berkshirehathaway.com", "请访问berkshirehathaway.com和Zoom", 2100, 4000, 4000, ("k2",)),
        CueRecord("c3", ("w4",), ("s3",), "less credibility>' (CEO)", "可信度低得多", 4100, 6000, 6000, ("k3",)),
        CueRecord("c4", ("w5",), ("s4",), "Mind is good as ever", "他的思维一如既往地敏锐，跑这一趟，花一段时间，一切顺利", 6100, 9000, 9000, ("k4",)),
        CueRecord("c5", ("w6",), ("s5",), "Revenue rose 15% to $20 billion", "营收增长5%至20亿美元", 9100, 12000, 12000, ("k5",)),
    )
    r8 = evaluate_r8_zh_untranslated_ascii(cues)
    assert [f.cue_id for f in r8] == ["c1"]
    assert r8[0].details["tokens"] == ["warns"]

    r9 = evaluate_r9_dirty_source_artifact(cues)
    assert [f.cue_id for f in r9] == ["c3"]

    r12 = evaluate_r12_verified_number_mismatch(cues)
    assert [f.cue_id for f in r12] == ["c5"]  # c4 idioms/虚指 "一" has 0 FPs!

    # R10 large official drop (>= 4 content words) + ADR-0042 pre-translation confirmation
    fusion = {
        "official_tokens": [
            {"id": "ot1", "text": "Hello"},
            {"id": "ot2", "text": "Lidor"},
            {"id": "ot3", "text": "Zloof,"},
            {"id": "ot4", "text": "Yossi"},
            {"id": "ot5", "text": "Zloof,"},
            {"id": "ot6", "text": "and"},
            {"id": "ot7", "text": "Dan"},
            {"id": "ot8", "text": "Gorfung."},
        ],
        "words": [{"id": "w1", "text": "Hello", "start_ms": 0, "end_ms": 500, "official_token_ids": ["ot1"]}],
        "excluded_official": [{"official_token_ids": ["ot2", "ot3", "ot4", "ot5", "ot6", "ot7", "ot8"], "reason": "unaligned"}],
    }
    r10 = evaluate_r10_large_official_drop(fusion, cues)
    assert len(r10) == 1 and r10[0].cue_id == "c1"
    assert evaluate_r10_large_official_drop(fusion, cues, confirmed_drop_keys=frozenset({"ot2..ot8"})) == ()

    # R11: lead-word pause >= 2.5s -> S0; mid-cue 2.8s -> S1 only (NOT S0); mid-cue >= 3.5s -> S0
    alignment = {
        "words": [
            {"id": "w1", "text": "And", "start_ms": 0, "end_ms": 200},
            {"id": "w2", "text": "then", "start_ms": 2900, "end_ms": 3200},  # lead-word 2.7s -> S0
            {"id": "w3", "text": "We", "start_ms": 4000, "end_ms": 4200},
            {"id": "w4", "text": "think", "start_ms": 4300, "end_ms": 4600},
            {"id": "w5", "text": "carefully", "start_ms": 7400, "end_ms": 7900},  # mid-cue 2.8s -> S1 only!
        ]
    }
    pause_cues = (
        CueRecord("c1", ("w1", "w2"), ("s1",), "And then", "然后", 0, 3200, 3200, ("k1",)),
        CueRecord("c2", ("w3", "w4", "w5"), ("s2",), "We think carefully", "我们仔细思考", 4000, 7900, 7900, ("k2",)),
        CueRecord("c3", ("w1", "w2"), ("s1",), "And then", "然后", 2900, 3200, 3200, ("k1",)),
    )
    r11_s0, s1_pauses = evaluate_r11_severe_internal_pause(alignment, pause_cues)
    assert [f.cue_id for f in r11_s0] == ["c1"]
    assert [s.cue_id for s in s1_pauses] == ["c2"]

    # R13 fallback
    r13 = evaluate_r13_pass1_refiner_fallback({"windows": [{"window_id": "win1", "retained_initial_draft": True}]})
    assert len(r13) == 1 and r13[0].code == "pass1_refiner_fallback"

    # Waiver reconciles content redlines R8-R13 while keeping R1-R6 non-waivable
    waiver = ReviewDecisionsDTO(
        asset_id="cnbc:2020:part2",
        qc_report_sha256="a" * 64,
        final_bilingual_draft_sha256="b" * 64,
        decisions=(
            ReviewCardDecisionDTO("must_001", "must_review", ("c1",), "waive", rule_ids=("R8",)),
        ),
    )
    summary = build_redline_summary((), (), (), (), (), (), r8_findings=r8, review_decisions=waiver)
    assert summary["redlines"]["R8"] == "WAIVED"
    assert summary["hard_redline_passed"] is True


@pytest.mark.parametrize("rule", range(1, 7))
def test_redline_summary_blocks_on_each_hard_redline(rule):
    finding = RedlineFinding(f"R{rule}", "check_failed", "error", None, None, None, "Check failed.")
    groups = [(finding,) if index == rule else () for index in range(1, 7)]
    result = build_redline_summary(*groups, r7_status="PASS")
    assert result["hard_redline_passed"] is False
    assert {key for key, status in result["redlines"].items() if status == "FAIL"} == {f"R{rule}"}
    assert result["findings"] == [finding.to_dict()]


def test_redline_summary_preserves_r7_and_combines_findings_in_rule_order():
    font = RedlineFinding("R5", "font", "error", None, None, None, "Font missing.")
    video = RedlineFinding("R7", "audio", "error", None, None, None, "Audio differs.")
    result = build_redline_summary((), (), (), (), (font,), (), "FAIL", (video,))
    assert result["redlines"]["R7"] == "FAIL"
    assert result["findings"] == [font.to_dict(), video.to_dict()]
    assert build_redline_summary((), (), (), (), (), (), "FAIL")["hard_redline_passed"] is False
    assert build_redline_summary((), (), (), (), (), (), "PASS")["hard_redline_passed"] is True
