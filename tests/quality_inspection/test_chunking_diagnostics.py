import pytest

from quality_inspection.domain.chunking_diagnostics import compute_chunking_diagnostics
from quality_inspection.domain.models import CueRecord
from quality_inspection.domain.redlines import evaluate_r11_severe_internal_pause


def _source(texts, gaps):
    words, chunks, cues = [], [], []
    start = 0
    for i, text in enumerate(texts):
        ids = []
        for token in text.split():
            wid = f"w{len(words) + 1}"
            ids.append(wid)
            words.append({"id": wid, "text": token, "start_ms": start, "end_ms": start + 100})
            start += 100
        chunk_start = words[-len(ids)]["start_ms"]
        chunks.append({"id": f"k{i}", "word_ids": ids, "sentence_ids": ["s"], "start_ms": chunk_start,
                       "english_text": text})
        cues.append(CueRecord(f"c{i}", tuple(ids), ("s",), text, "", chunk_start, start, start, (f"k{i}",)))
        if i < len(gaps):
            start += gaps[i]
    sentence = {"id": "s", "first_word_id": words[0]["id"], "last_word_id": words[-1]["id"]}
    return {"words": words, "sentences": [sentence]}, {"chunks": chunks}, tuple(cues)


@pytest.mark.parametrize("category,left,right", [
    ("dangling_determiner", "the", "house"),
    ("dangling_determiner", "their", "2027 plan"),
    ("dangling_determiner", "this", "company"),
    ("dangling_determiner", "this", "business"),
    ("dangling_preposition", "waiting for", "him"),
    ("dangling_preposition", "to", "me"),
    ("dangling_preposition", "to", "the market"),
    ("dangling_preposition", "to", "Berkshire"),
    ("pronoun_subject_verb", "This", "is"),
    ("pronoun_subject_verb", "this", "works"),
    ("pronoun_subject_verb", "that", "was"),
    ("pronoun_subject_verb", "there", "were"),
    ("pronoun_subject_verb", "I", "think"),
    ("pronoun_subject_verb", "he", "said"),
    ("pronoun_subject_verb", "we", "want"),
    ("pronoun_subject_verb", "they", "know"),
    ("pronoun_subject_verb", "she", "won’t"),
    ("pronoun_subject_verb", "you", "'re"),
    ("infinitive_to_verb", "to", "read"),
    ("infinitive_to_verb", "to", "be"),
    ("infinitive_to_verb", "to", "ask"),
    ("infinitive_to_verb", "to", "buy"),
    ("phrasal_verb_particle", "pointed", "out"),
    ("phrasal_verb_particle", "buying it", "back"),
    ("phrasal_verb_particle", "give", "up"),
    ("phrasal_verb_particle", "figure", "out"),
    ("phrasal_verb_particle", "turn it", "down"),
    ("phrasal_verb_particle", "handed them", "over"),
    ("phrasal_verb_particle", "went", "on and on"),
    ("proper_name_split", "Becky", "Quick"),
    ("proper_name_split", "met Clara", "Barton,"),
    ("reduplication_split", "very,", "Very"),
    ("reduplication_split", "so,", "so"),
    ("reduplication_split", "and from", "from Carol"),
    ("reduplication_split", "the", "the house"),
    ("bare_conjunction_after", "although", "the doors"),
    ("bare_conjunction_after", "And", "Mary"),
    ("bare_conjunction_after", "and", "then"),
    ("bare_conjunction_after", "because", "we"),
])
def test_individual_forbidden_splits(category, left, right):
    c1 = compute_chunking_diagnostics(*_source([left, right], [210]))["C1"]
    assert c1["intra_sentence_cut_count"] == c1["violating_cut_count"] == 1
    assert c1["tear_rate_pct"] == 100.0
    assert c1["total_violations"] == c1["breakdown"][category] == 1
    assert len(c1["breakdown"]) == 8
    assert c1["samples"] == [{
        "category": category, "chunk_id": "k0", "cue_id": "c0", "left_text": left,
        "right_text": right, "gap_ms": 210, "start_ms": 0,
    }]


@pytest.mark.parametrize("left,right", [
    ("the,", "road"), ("the", "..."), ("of,", "course"), ("to.", "read"), ("we,", "think"),
    ("I", "also"), ("there", "in town"), ("the students", "are waiting"), ("he", "and I"),
    ("a chair", "up there"), ("walked", "in the park"), ("passed", "through town"),
    ("went", "over him"), ("passed", "on this offer"), ("went", "through that door"),
    ("a hand", "up"), ("Maya,", "James"), ("MAYA", "James"),
    ("Well", "Mary"), ("Now", "Paris"), ("Yes", "Sarah"), ("I", "John"), ("You", "Alice"),
    ("very,", "different"), ("22,", "22"), ("because.", "it was"), ("time", "and again"),
    ("the last two months or so,", "Omaha had"), ("stay with that,", "when"),
    ('stay with that,"', "when something else"), ("because”", "we"),
    ("you're on", "and I hope"), ("it was over", "but we stayed"), ("come in", "or wait"),
])
def test_clean_cuts(left, right):
    c1 = compute_chunking_diagnostics(*_source([left, right], [0]))["C1"]
    assert c1["intra_sentence_cut_count"] == 1
    assert c1["total_violations"] == c1["violating_cut_count"] == c1["tear_rate_pct"] == 0
    assert c1["samples"] == []


def test_multiple_hits_count_once_per_cut_and_samples_are_bounded_chronologically():
    alignment, chunks, cues = _source(["that"] * 24 + ["we", "also"], [0] * 25)
    for i, chunk in enumerate(chunks["chunks"]):
        chunk["start_ms"] = 2500 - i * 100
    c1 = compute_chunking_diagnostics(alignment, chunks, cues)["C1"]
    assert c1["total_violations"] == 25
    assert c1["breakdown"]["reduplication_split"] == 23
    assert c1["breakdown"]["dangling_determiner"] == c1["breakdown"]["bare_conjunction_after"] == 1
    assert c1["violating_cut_count"] == 24
    assert c1["tear_rate_pct"] == 96.0
    assert len(c1["samples"]) == 20
    times = [row["start_ms"] for row in c1["samples"]]
    assert times == sorted(times) and times[0] == 200


def test_sentence_ranges_are_authoritative_and_use_word_order_across_omissions():
    alignment, chunks, cues = _source(["each", "word", "we", "read"], [0, 50, 100])
    alignment["sentences"] = [
        {"id": "s1", "first_word_id": "w1", "last_word_id": "w3"},
        {"id": "s2", "first_word_id": "w4", "last_word_id": "w4"},
    ]
    chunks["chunks"].pop(1)
    result = compute_chunking_diagnostics(alignment, chunks, cues)
    assert result["C1"]["intra_sentence_cut_count"] == 1
    assert result["C1"]["breakdown"]["dangling_determiner"] == 1
    assert result["C2"]["median_cut_pause_ms"] == 150


def test_fallback_to_cue_sentence_overlap_excludes_terminal_punctuation():
    alignment, _, cues = _source(["a", "day.”", "we", "wait"], [100, 200, 300])
    alignment["sentences"] = [{"id": "s"}]
    result = compute_chunking_diagnostics(alignment, {}, cues)
    assert result["C1"]["intra_sentence_cut_count"] == 2
    assert result["C1"]["samples"][0]["chunk_id"] == "k0"
    assert result["C2"]["pause_ge_200ms_count"] == 1


def test_fallback_rejects_distinct_chunk_sentence_ids():
    alignment, chunks, cues = _source(["we", "agree"], [200])
    alignment.pop("sentences")
    chunks["chunks"][1]["sentence_ids"] = ["other"]
    result = compute_chunking_diagnostics(alignment, chunks, cues)
    assert result["C1"]["intra_sentence_cut_count"] == result["C2"]["intra_sentence_cut_count"] == 0


@pytest.mark.parametrize("gaps,counts,rates,median", [
    ([], (0, 0, 0), (0.0, 0.0, 0.0), 0.0),
    ([-20], (0, 0, 1), (0.0, 0.0, 100.0), 0.0),
    ([400, 49, 399, 50, 200], (3, 1, 1), (60.0, 20.0, 20.0), 200.0),
    ([400, 49, 399, 50, 200, 199], (3, 1, 1), (50.0, 16.67, 16.67), 199.5),
])
def test_pause_alignment(gaps, counts, rates, median):
    c2 = compute_chunking_diagnostics(*_source(["word"] * (len(gaps) + 1), gaps))["C2"]
    assert c2["intra_sentence_cut_count"] == len(gaps)
    assert c2["median_cut_pause_ms"] == median
    keys = ("pause_ge_200ms", "pause_ge_400ms", "hard_cut_lt_50ms")
    assert tuple(c2[f"{key}_count"] for key in keys) == counts
    assert tuple(c2[f"{key}_rate_pct"] for key in keys) == rates


@pytest.mark.parametrize("gap,lead,tier", [
    (1999, True, None), (2000, False, None), (2001, True, "stats"), (2499, False, "stats"),
    (2500, True, "s0"), (2500, False, "s1"), (2501, False, "s1"), (3499, False, "s1"),
    (3500, False, "s0"), (3500, True, "s0"),
])
def test_residual_cue_pause_tiers_match_r11_and_s1(gap, lead, tier):
    alignment, chunks, cues = _source(["read it again"], [])
    for word in alignment["words"][1 if lead else 2:]:
        word["start_ms"] += gap
        word["end_ms"] += gap
    c3 = compute_chunking_diagnostics(alignment, chunks, cues)["C3"]
    s0, s1 = evaluate_r11_severe_internal_pause(alignment, cues)
    assert c3["total_cue_count"] == 1
    assert c3["gt_2000ms_cue_count"] == int(gap > 2000)
    assert c3["gt_2500ms_cue_count"] == int(gap > 2500)
    assert c3["max_internal_pause_ms"] == gap
    assert c3["band_2000_2500_count"] == int(tier == "stats")
    assert c3["r11_s0_cue_count"] == len(s0) == int(tier == "s0")
    assert c3["s1_mid_pause_cue_count"] == len(s1) == int(tier == "s1")
    assert c3["review_tiering"] == {
        "r11_s0_mandatory_full_clip": len(s0),
        "s1_cat_a_priority_2500_3500": len(s1),
        "stats_only_2000_2500": int(tier == "stats"),
    }


@pytest.mark.parametrize("prefix_count", [1, 2])
def test_trim_start_display_anchor_eliminates_r11_and_c3_false_positives(prefix_count):
    alignment, chunks, cues = _source(["I really went back home"], [])
    # Simulate a 3.8s opening silence after the 1- or 2-word prefix, plus a 120ms post-trim gap.
    for word in alignment["words"][prefix_count:]:
        word["start_ms"] += 3800
        word["end_ms"] += 3800
    for word in alignment["words"][prefix_count + 1:]:
        word["start_ms"] += 120
        word["end_ms"] += 120

    tightened_start = alignment["words"][prefix_count]["start_ms"]
    end_ms = alignment["words"][-1]["end_ms"]
    trimmed_cues = (
        CueRecord("c0", cues[0].word_ids, ("s",), cues[0].english_text, "", tightened_start, end_ms, end_ms, ("k0",)),
    )
    c3 = compute_chunking_diagnostics(alignment, chunks, trimmed_cues)["C3"]
    s0, s1 = evaluate_r11_severe_internal_pause(alignment, trimmed_cues)
    assert s0 == () and s1 == ()
    assert c3["r11_s0_cue_count"] == c3["s1_mid_pause_cue_count"] == 0
    assert c3["gt_2000ms_cue_count"] == c3["gt_2500ms_cue_count"] == 0
    assert c3["max_internal_pause_ms"] == 120


def test_trimmed_cue_still_flags_genuine_later_displayed_pause():
    alignment, chunks, cues = _source(["I went back home later"], [])
    # Pre-display 3.6s opening silence tightened by trim_start(1), followed by a real 3.7s mid-cue pause.
    for word in alignment["words"][1:]:
        word["start_ms"] += 3600
        word["end_ms"] += 3600
    for word in alignment["words"][3:]:
        word["start_ms"] += 3700
        word["end_ms"] += 3700

    tightened_start = alignment["words"][1]["start_ms"]
    end_ms = alignment["words"][-1]["end_ms"]
    trimmed_cues = (
        CueRecord("c0", cues[0].word_ids, ("s",), cues[0].english_text, "", tightened_start, end_ms, end_ms, ("k0",)),
    )
    c3 = compute_chunking_diagnostics(alignment, chunks, trimmed_cues)["C3"]
    s0, s1 = evaluate_r11_severe_internal_pause(alignment, trimmed_cues)
    assert len(s0) == 1 and s1 == ()
    assert s0[0].code == "severe_internal_pause"
    assert s0[0].details["pause_word_index"] == 2
    assert s0[0].details["is_lead_word_trap"] is False
    assert s0[0].details["gap_ms"] == 3700
    assert c3["r11_s0_cue_count"] == 1 and c3["max_internal_pause_ms"] == 3700
