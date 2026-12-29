"""Data passed into and returned by the quality inspection rules (ADR-0041)."""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class RedlineFinding:
    rule_id: str
    code: str
    severity: str
    cue_id: str | None
    start_ms: int | None
    end_ms: int | None
    reason: str
    details: dict | None = None

    def to_dict(self) -> dict:
        result = {
            "rule_id": self.rule_id,
            "code": self.code,
            "severity": self.severity,
            "cue_id": self.cue_id,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "reason": self.reason,
        }
        if self.details is not None:
            result["details"] = self.details
        return result


@dataclass(frozen=True)
class InternalPauseSignal:
    """Mid-cue internal silence span (`[2.5s, 3.5s)` S1 signal or S0 R11 trap)."""

    cue_id: str
    start_ms: int
    end_ms: int
    pause_word_index: int
    left_word: str
    right_word: str
    pause_start_ms: int
    pause_end_ms: int
    gap_ms: int
    is_lead_word_trap: bool
    word_count: int
    severity: str  # "s0" or "s1"

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class NumberAdditionSignal:
    """Non-blocking S1 diagnostic signal for ZH-only bare small-integer additions (2..4)."""

    cue_id: str
    cue_ids: tuple[str, ...]
    start_ms: int
    end_ms: int
    english_numbers: tuple[str, ...]
    chinese_numbers: tuple[str, ...]
    added_chinese_numbers: tuple[str, ...]
    english_text: str
    chinese_text: str
    code: str = "s1_zh_small_number_addition"
    severity: str = "s1"

    def to_dict(self) -> dict:
        return {
            "rule_id": "S1_NUMBER",
            "code": self.code,
            "severity": self.severity,
            "cue_id": self.cue_id,
            "cue_ids": list(self.cue_ids),
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "english_numbers": list(self.english_numbers),
            "chinese_numbers": list(self.chinese_numbers),
            "added_chinese_numbers": list(self.added_chinese_numbers),
            "english_text": self.english_text,
            "chinese_text": self.chinese_text,
        }


@dataclass(frozen=True)
class CueRecord:
    cue_id: str
    word_ids: tuple[str, ...]
    sentence_ids: tuple[str, ...]
    english_text: str
    chinese_text: str
    start_ms: int
    base_end_ms: int
    final_end_ms: int
    initial_chunk_ids: tuple[str, ...]
    chinese_display_group_id: str | None = None


@dataclass(frozen=True)
class SrtCueRecord:
    index: int
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True)
class PreflightCueMetric:
    cue_id: str
    start_ms: int
    end_ms: int
    ass_start_ms: int
    ass_end_ms: int
    chinese_line_count: int
    english_line_count: int
    max_chinese_width: float
    max_english_width: float
    box_height: float
    within_safe_area: bool


@dataclass(frozen=True)
class PreviewClipCandidate:
    clip_id: str
    category: str
    dimension: str
    reason: str
    start_ms: int
    end_ms: int
    output_filename: str
    cue_ids: tuple[str, ...]
    trigger_codes: tuple[str, ...]
    risk_score: float = 0.0


@dataclass(frozen=True)
class ConfigFingerprint:
    chunking_version: str
    translation_prompt_version: str
    postprocessing_version: str
    render_profile_summary: dict[str, object]


@dataclass(frozen=True)
class HistorySnapshot:
    run_label: str
    workspace_path: str
    completed_at: str | None
    config_fingerprint: dict[str, object]
    kpis: dict[str, object]
    distributions: dict[str, object]
