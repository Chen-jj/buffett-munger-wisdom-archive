"""The single English source chunking policy."""

from archive_core.interfaces.bilingual import MIN_CHUNK_DURATION_MS

ENGLISH_MAX_CHARACTERS = 84
ENGLISH_CPS_LIMIT = 20
MAX_CHUNK_DURATION_MS = 7000
CROSS_SENTENCE_MERGE_GAP_LIMIT_MS = 500
SHORT_RESPLIT_GAP_LIMIT_MS = 300
COMPLETE_SENTENCE_MAX_EMPTY_FRAMES = 1
SHORT_MERGE_OVERSPEED_MAX_EMPTY_FRAMES = 3
MIN_CHUNK_GAP_FRAMES = 2
SWALLOWED_CLAUSE_PAUSE_MIN_GAP_MS = 800
SWALLOWED_CLAUSE_PAUSE_MIN_SIDE_DURATION_MS = 1500
# ADR-0028 empirical minimum from the previous source word's end to the next word's start.
FINAL_PAUSE_MIN_GAP_MS = 1500
# ADR-0028 empirical minimum for each split side's base window, excluding reading extension.
FINAL_PAUSE_MIN_SIDE_DURATION_MS = 2000
FINAL_RESCUE_GAP_LIMIT_MS = 100
FINAL_RESCUE_MAX_EMPTY_FRAMES = 3
FINAL_RESCUE_VERY_SHORT_LIMIT_MS = 500
FINAL_RESCUE_OVERLONG_GAP_LIMIT_MS = 40
FINAL_RESCUE_OVERLONG_MAX_EMPTY_FRAMES = 1
MAX_EXTENSION_MS = 500
CHINESE_CPS_LIMIT = 9
CHINESE_LINE_TARGET_UNITS = 16
FLASH_DURATION_MS = 250
GAP_NEUTRAL_MAX_FRAMES = 3
GAP_WEAK_MAX_FRAMES = 8
GAP_RELATIVE_MIN_SAMPLES = 8
GAP_RELATIVE_WEAK_Z = 2
GAP_RELATIVE_STRONG_Z = 3
SCORE_FIELDS = (
    "high_impact_events", "ordinary_structure_events", "short_cue_count", "shortfall_ms",
    "ordinary_grade3_count", "ordinary_grade2_count", "ordinary_grade1_count",
    "cps_exceed_cue_count", "cps_excess_burden", "swallowed_clause_pause_count", "cue_count", "negative_pause_reward",
    "lca_depth", "adjacent_character_rhythm", "squared_character_load",
)


def chunking_policy() -> dict[str, object]:
    return {
        "version": "english-typed-cue-dp.v20",
        "non_initial_lead_trim": "post-rescue-pause-lead.v1",
        "english_counting": "unicode-codepoints-with-spaces.v1",
        "chinese_counting": "unicode14-latin-word.v2",
        "english_max_characters": ENGLISH_MAX_CHARACTERS,
        "english_cps_limit": ENGLISH_CPS_LIMIT,
        "minimum_duration_ms": MIN_CHUNK_DURATION_MS,
        "maximum_duration_ms": MAX_CHUNK_DURATION_MS,
        "cross_sentence_merge_gap_limit_ms": CROSS_SENTENCE_MERGE_GAP_LIMIT_MS,
        "maximum_extension_ms": MAX_EXTENSION_MS,
        "chinese_cps_limit": CHINESE_CPS_LIMIT,
        "chinese_line_target_units": CHINESE_LINE_TARGET_UNITS,
        "boundary_ranking": "typed-l0-l4-cps-clause-pause-count-pause-lca-rhythm.v12",
        "score_fields": list(SCORE_FIELDS),
        "ordinary_default_grade": 3,
        "flash_duration_ms": FLASH_DURATION_MS,
        "gap_ranking": {"neutral_max_frames": GAP_NEUTRAL_MAX_FRAMES, "weak_max_frames": GAP_WEAK_MAX_FRAMES,
                        "relative_minimum_samples": GAP_RELATIVE_MIN_SAMPLES, "relative_z": [GAP_RELATIVE_WEAK_Z, GAP_RELATIVE_STRONG_Z],
                        "relative_statistic": "log1p-frame-median-mad-unscaled.v1", "maximum_boundary_reward": 2},
        "rhythm_ranking": "second-order-previous-span-absolute-character-difference.v2",
        "short_merge_order": "speaker-guard;structure-shortfall-removed-pause-cps;strict-improvement.v5",
        "short_merge_overspeed_max_empty_frames": SHORT_MERGE_OVERSPEED_MAX_EMPTY_FRAMES,
        "short_resplit_gap_limit_ms": SHORT_RESPLIT_GAP_LIMIT_MS,
        "complete_sentence_max_empty_frames": COMPLETE_SENTENCE_MAX_EMPTY_FRAMES,
        "swallowed_clause_pause_min_gap_ms": SWALLOWED_CLAUSE_PAUSE_MIN_GAP_MS,
        "swallowed_clause_pause_min_side_duration_ms": SWALLOWED_CLAUSE_PAUSE_MIN_SIDE_DURATION_MS,
        "final_pause_min_gap_ms": FINAL_PAUSE_MIN_GAP_MS,
        "final_pause_min_side_duration_ms": FINAL_PAUSE_MIN_SIDE_DURATION_MS,
        "final_pause_min_empty_frames": MIN_CHUNK_GAP_FRAMES,
        "final_rescue_gap_limit_ms": FINAL_RESCUE_GAP_LIMIT_MS,
        "final_rescue_max_empty_frames": FINAL_RESCUE_MAX_EMPTY_FRAMES,
        "final_rescue_very_short_limit_ms": FINAL_RESCUE_VERY_SHORT_LIMIT_MS,
        "final_rescue_overlong_gap_limit_ms": FINAL_RESCUE_OVERLONG_GAP_LIMIT_MS,
        "final_rescue_overlong_max_empty_frames": FINAL_RESCUE_OVERLONG_MAX_EMPTY_FRAMES,
    }
