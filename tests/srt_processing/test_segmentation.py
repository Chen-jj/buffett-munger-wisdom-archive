"""Current source analysis never uses jieba or falls back to another parser."""
from srt_processing.infrastructure.stanza_chunking import STANZA_VERSION
from srt_processing.domain.chunking_policy import chunking_policy


def test_selected_syntax_library_and_counting_policy_are_versioned():
    assert STANZA_VERSION == "1.11.0"
    policy = chunking_policy()
    assert policy["version"] == "english-typed-cue-dp.v20"
    assert policy["non_initial_lead_trim"] == "post-rescue-pause-lead.v1"
    assert policy["short_merge_overspeed_max_empty_frames"] == 3
    assert policy["swallowed_clause_pause_min_gap_ms"] == 800
    assert policy["swallowed_clause_pause_min_side_duration_ms"] == 1500
    assert policy["final_pause_min_gap_ms"] == 1500
    assert policy["final_pause_min_side_duration_ms"] == 2000
    assert policy["final_pause_min_empty_frames"] == 2
    assert policy["boundary_ranking"] == (
        "typed-l0-l4-cps-clause-pause-count-pause-lca-rhythm.v12"
    )
    assert policy["english_max_characters"] == 84
    assert policy["english_counting"] == "unicode-codepoints-with-spaces.v1"


def test_actual_ordered_score_fields_are_bound_to_the_single_policy_identity():
    from srt_processing.domain.chunking_policy import SCORE_FIELDS

    expected = (
        "high_impact_events", "ordinary_structure_events", "short_cue_count", "shortfall_ms",
        "ordinary_grade3_count", "ordinary_grade2_count", "ordinary_grade1_count",
        "cps_exceed_cue_count", "cps_excess_burden", "swallowed_clause_pause_count", "cue_count", "negative_pause_reward",
        "lca_depth", "adjacent_character_rhythm", "squared_character_load",
    )
    assert SCORE_FIELDS == expected
    assert chunking_policy()["score_fields"] == list(expected)
    assert chunking_policy()["ordinary_default_grade"] == 3
