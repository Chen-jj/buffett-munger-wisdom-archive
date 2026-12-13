"""Data passed into and returned by the quality inspection rules."""

from dataclasses import dataclass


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
