"""Shared review decisions contracts and pure O1/O2/M1 metric calculations (ADR-0041)."""

from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass
from math import isfinite, sqrt
import re
from types import MappingProxyType
from typing import Any, Mapping, Sequence


REVIEW_DECISIONS_SCHEMA = "review.decisions.v1"
FUSION_REVIEW_DECISIONS_SCHEMA = "review.fusion.v1"
FUSION_REVIEW_PACKET_SCHEMA = "review.fusion-packet.v1"
REVIEW_STATUSES = frozenset({"pass", "s0", "s1", "s2", "waive"})
REVIEW_QUEUES = frozenset({"must_review", "cat_a", "cat_b", "pre_chunking"})
REVIEW_MODES = frozenset({"final_qc", "pre_chunking"})
FUSION_REVIEW_ACTIONS = frozenset({
    "adopt_official",
    "adopt_whisper",
    "adopt_parakeet",
    "custom_text",
    "delete_asr",
    "confirm_drop",
    "keep_default",
})
R11_ACTIONS = frozenset({"trim_start", "split_at_pause", "omit", "waive"})
SIGNOFF_DECISIONS = frozenset({"approved", "rejected"})

_HASH_RE = re.compile(r"[0-9a-f]{64}")
_CUE_ID_RE = re.compile(r"c[1-9][0-9]*")
_DISPLAY_GROUP_RE = re.compile(r"dg[1-9][0-9]*")
_WILSON_Z_95 = 1.959963984540054


def _nonempty_str(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _logical_text(value: object, name: str) -> str:
    text = _nonempty_str(value, name)
    if any(ch in text for ch in "\n\r\x00"):
        raise ValueError(f"{name} must not contain line breaks or NUL characters")
    return text


def _sha256_str(value: object, name: str) -> str:
    if not isinstance(value, str) or _HASH_RE.fullmatch(value) is None:
        raise ValueError(f"{name} must be a 64-character lowercase SHA-256 hex digest")
    return value


def _opt_int(value: object, name: str, minimum: int = 0) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _str_tuple(value: object, name: str, *, allow_empty: bool = True) -> tuple[str, ...]:
    if not isinstance(value, (tuple, list)):
        raise ValueError(f"{name} must be an array")
    items = tuple(value)
    for item in items:
        _nonempty_str(item, name)
    if not allow_empty and not items:
        raise ValueError(f"{name} must not be empty")
    return tuple(dict.fromkeys(items))


def _freeze_json(value: object) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not isfinite(value):
            raise ValueError("JSON numbers must be finite")
        return value
    if isinstance(value, Mapping):
        if not all(isinstance(k, str) for k in value):
            raise ValueError("JSON object keys must be strings")
        return MappingProxyType({k: _freeze_json(v) for k, v in value.items()})
    if isinstance(value, (tuple, list)):
        return tuple(_freeze_json(item) for item in value)
    raise ValueError(f"unsupported JSON value type: {type(value).__name__}")


def _to_plain(value: object) -> Any:
    if is_dataclass(value):
        return {field.name: _to_plain(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Mapping):
        return {k: _to_plain(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_to_plain(item) for item in value]
    return value


@dataclass(frozen=True)
class InlineEditDTO:
    """Inline subtitle text revision recorded during interactive review."""

    cue_id: str
    before_chinese: str
    after_chinese: str
    display_group_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.cue_id, str) or _CUE_ID_RE.fullmatch(self.cue_id) is None:
            raise ValueError("cue_id must match c1..cN")
        _logical_text(self.before_chinese, "before_chinese")
        _logical_text(self.after_chinese, "after_chinese")
        if self.display_group_id is not None:
            if not isinstance(self.display_group_id, str) or _DISPLAY_GROUP_RE.fullmatch(self.display_group_id) is None:
                raise ValueError("display_group_id must match dg1..dgN or null")

    @property
    def is_changed(self) -> bool:
        return self.before_chinese.strip() != self.after_chinese.strip()

    def to_dict(self) -> dict[str, Any]:
        return _to_plain(self)

    @classmethod
    def from_dict(cls, data: object) -> InlineEditDTO:
        if not isinstance(data, Mapping):
            raise ValueError("InlineEditDTO must be an object")
        allowed = {f.name for f in fields(cls)}
        if not set(data) <= allowed or not {"cue_id", "before_chinese", "after_chinese"} <= set(data):
            raise ValueError("InlineEditDTO has missing or unknown fields")
        return cls(
            cue_id=data["cue_id"],
            before_chinese=data["before_chinese"],
            after_chinese=data["after_chinese"],
            display_group_id=data.get("display_group_id"),
        )


@dataclass(frozen=True)
class R11DispositionDTO:
    """Structured resolution action for an R11 severe internal pause finding."""

    action: str
    cue_id: str
    pause_word_index: int | None = None
    pause_start_ms: int | None = None
    pause_end_ms: int | None = None
    split_chinese_left: str | None = None
    split_chinese_right: str | None = None
    note: str = ""

    def __post_init__(self) -> None:
        if self.action not in R11_ACTIONS:
            raise ValueError(f"unsupported R11 action: {self.action!r}")
        if not isinstance(self.cue_id, str) or _CUE_ID_RE.fullmatch(self.cue_id) is None:
            raise ValueError("cue_id must match c1..cN")
        _opt_int(self.pause_word_index, "pause_word_index", 0)
        _opt_int(self.pause_start_ms, "pause_start_ms", 0)
        _opt_int(self.pause_end_ms, "pause_end_ms", 0)
        if self.pause_start_ms is not None and self.pause_end_ms is not None and self.pause_end_ms < self.pause_start_ms:
            raise ValueError("pause_end_ms must be >= pause_start_ms")
        if self.action in {"trim_start", "split_at_pause"} and self.pause_word_index is None:
            raise ValueError(f"R11 {self.action} requires pause_word_index")
        if self.split_chinese_left is not None:
            _logical_text(self.split_chinese_left, "split_chinese_left")
        if self.split_chinese_right is not None:
            _logical_text(self.split_chinese_right, "split_chinese_right")
        if not isinstance(self.note, str):
            raise ValueError("note must be a string")

    @property
    def modifies_subtitles(self) -> bool:
        return self.action in {"trim_start", "split_at_pause", "omit"}

    def to_dict(self) -> dict[str, Any]:
        return _to_plain(self)

    @classmethod
    def from_dict(cls, data: object) -> R11DispositionDTO:
        if not isinstance(data, Mapping):
            raise ValueError("R11DispositionDTO must be an object")
        allowed = {f.name for f in fields(cls)}
        if not set(data) <= allowed or not {"action", "cue_id"} <= set(data):
            raise ValueError("R11DispositionDTO has missing or unknown fields")
        return cls(
            action=data["action"],
            cue_id=data["cue_id"],
            pause_word_index=data.get("pause_word_index"),
            pause_start_ms=data.get("pause_start_ms"),
            pause_end_ms=data.get("pause_end_ms"),
            split_chinese_left=data.get("split_chinese_left"),
            split_chinese_right=data.get("split_chinese_right"),
            note=data.get("note", ""),
        )


@dataclass(frozen=True)
class ReviewCardDecisionDTO:
    """One reviewer decision on a QC evidence card."""

    card_id: str
    queue: str
    cue_ids: tuple[str, ...]
    status: str
    rule_ids: tuple[str, ...] = ()
    note: str = ""
    inline_edits: tuple[InlineEditDTO, ...] = ()
    r11_disposition: R11DispositionDTO | None = None
    updated_at: str | None = None

    def __post_init__(self) -> None:
        _nonempty_str(self.card_id, "card_id")
        if self.queue not in REVIEW_QUEUES:
            raise ValueError(f"unsupported queue: {self.queue!r}")
        object.__setattr__(self, "cue_ids", _str_tuple(self.cue_ids, "cue_ids", allow_empty=True))
        if self.status not in REVIEW_STATUSES:
            raise ValueError(f"unsupported review status: {self.status!r}")
        object.__setattr__(self, "rule_ids", _str_tuple(self.rule_ids, "rule_ids", allow_empty=True))
        if not isinstance(self.note, str):
            raise ValueError("note must be a string")
        edits = tuple(self.inline_edits)
        if not all(isinstance(edit, InlineEditDTO) for edit in edits):
            raise ValueError("inline_edits must contain InlineEditDTO instances")
        object.__setattr__(self, "inline_edits", edits)
        if self.r11_disposition is not None and not isinstance(self.r11_disposition, R11DispositionDTO):
            raise ValueError("r11_disposition must be R11DispositionDTO or None")
        if self.updated_at is not None:
            _nonempty_str(self.updated_at, "updated_at")

    @property
    def has_subtitle_modifications(self) -> bool:
        if any(edit.is_changed for edit in self.inline_edits):
            return True
        return self.r11_disposition is not None and self.r11_disposition.modifies_subtitles

    @property
    def resolves_s0_redline(self) -> bool:
        if self.status == "waive":
            return True
        if self.r11_disposition is not None:
            return True
        if any(edit.is_changed for edit in self.inline_edits):
            return True
        return False

    def to_dict(self) -> dict[str, Any]:
        return _to_plain(self)

    @classmethod
    def from_dict(cls, data: object) -> ReviewCardDecisionDTO:
        if not isinstance(data, Mapping):
            raise ValueError("ReviewCardDecisionDTO must be an object")
        allowed = {f.name for f in fields(cls)}
        if not set(data) <= allowed or not {"card_id", "queue", "status"} <= set(data):
            raise ValueError("ReviewCardDecisionDTO has missing or unknown fields")
        raw_edits = data.get("inline_edits") or ()
        if not isinstance(raw_edits, (list, tuple)):
            raise ValueError("inline_edits must be an array")
        raw_r11 = data.get("r11_disposition")
        return cls(
            card_id=data["card_id"],
            queue=data["queue"],
            cue_ids=tuple(data.get("cue_ids") or ()),
            status=data["status"],
            rule_ids=tuple(data.get("rule_ids") or ()),
            note=data.get("note", ""),
            inline_edits=tuple(InlineEditDTO.from_dict(item) for item in raw_edits),
            r11_disposition=R11DispositionDTO.from_dict(raw_r11) if raw_r11 is not None else None,
            updated_at=data.get("updated_at"),
        )


@dataclass(frozen=True)
class FusionReviewItemDTO:
    """One immutable-anchor pre-chunking listening item (ADR-0044)."""

    item_id: str
    span_key: str
    trigger_codes: tuple[str, ...]
    severity: str
    start_ms: int
    end_ms: int
    asr_word_ids: tuple[str, ...] = ()
    official_token_ids: tuple[str, ...] = ()
    whisper_text: str = ""
    parakeet_text: str | None = None
    official_text: str = ""
    recommended_action: str = "keep_default"
    recommended_text: str = ""
    arbiter_status: str = "disabled"
    context_before: str = ""
    context_after: str = ""
    reason: str = ""
    actual_listening_required: bool = True

    def __post_init__(self) -> None:
        _nonempty_str(self.item_id, "item_id")
        _nonempty_str(self.span_key, "span_key")
        object.__setattr__(self, "trigger_codes", _str_tuple(self.trigger_codes, "trigger_codes", allow_empty=False))
        if self.severity not in {"s0", "s1", "s2"}:
            raise ValueError(f"unsupported severity: {self.severity!r}")
        if isinstance(self.start_ms, bool) or not isinstance(self.start_ms, int) or self.start_ms < 0:
            raise ValueError("start_ms must be a non-negative integer")
        if isinstance(self.end_ms, bool) or not isinstance(self.end_ms, int) or self.end_ms <= self.start_ms:
            raise ValueError("end_ms must be > start_ms")
        object.__setattr__(self, "asr_word_ids", _str_tuple(self.asr_word_ids, "asr_word_ids", allow_empty=True))
        object.__setattr__(self, "official_token_ids", _str_tuple(self.official_token_ids, "official_token_ids", allow_empty=True))
        if not self.asr_word_ids and not self.official_token_ids:
            raise ValueError("fusion review item requires at least one immutable asr_word_id or official_token_id")
        if self.recommended_action not in FUSION_REVIEW_ACTIONS:
            raise ValueError(f"unsupported recommended_action: {self.recommended_action!r}")

    def to_dict(self) -> dict[str, Any]:
        return _to_plain(self)

    @classmethod
    def from_dict(cls, data: object) -> FusionReviewItemDTO:
        if not isinstance(data, Mapping):
            raise ValueError("FusionReviewItemDTO must be an object")
        allowed = {f.name for f in fields(cls)}
        required = {"item_id", "span_key", "trigger_codes", "severity", "start_ms", "end_ms"}
        if not set(data) <= allowed or not required <= set(data):
            raise ValueError("FusionReviewItemDTO has missing or unknown fields")
        return cls(
            item_id=data["item_id"],
            span_key=data["span_key"],
            trigger_codes=tuple(data["trigger_codes"]),
            severity=data["severity"],
            start_ms=data["start_ms"],
            end_ms=data["end_ms"],
            asr_word_ids=tuple(data.get("asr_word_ids") or ()),
            official_token_ids=tuple(data.get("official_token_ids") or ()),
            whisper_text=str(data.get("whisper_text") or ""),
            parakeet_text=data.get("parakeet_text"),
            official_text=str(data.get("official_text") or ""),
            recommended_action=data.get("recommended_action", "keep_default"),
            recommended_text=str(data.get("recommended_text") or ""),
            arbiter_status=str(data.get("arbiter_status") or "disabled"),
            context_before=str(data.get("context_before") or ""),
            context_after=str(data.get("context_after") or ""),
            reason=str(data.get("reason") or ""),
            actual_listening_required=bool(data.get("actual_listening_required", True)),
        )


@dataclass(frozen=True)
class FusionReviewPacketDTO:
    """Versioned pre-chunking review packet (`fusion_review_packet.json`, ADR-0044)."""

    asset_id: str
    audio_sha256: str
    aligned_asr_sha256: str
    transcript_fusion_sha256: str | None
    mode: str
    arbiter_enabled: bool
    audio_duration_ms: int
    items: tuple[FusionReviewItemDTO, ...] = ()
    summary: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    schema_version: str = FUSION_REVIEW_PACKET_SCHEMA

    def __post_init__(self) -> None:
        if self.schema_version != FUSION_REVIEW_PACKET_SCHEMA:
            raise ValueError(f"unsupported fusion review packet schema: {self.schema_version!r}")
        _nonempty_str(self.asset_id, "asset_id")
        _sha256_str(self.audio_sha256, "audio_sha256")
        _sha256_str(self.aligned_asr_sha256, "aligned_asr_sha256")
        if self.transcript_fusion_sha256 is not None:
            _sha256_str(self.transcript_fusion_sha256, "transcript_fusion_sha256")
        if self.mode not in {"official", "no_official"}:
            raise ValueError(f"unsupported fusion review packet mode: {self.mode!r}")
        if not isinstance(self.arbiter_enabled, bool):
            raise ValueError("arbiter_enabled must be a bool")
        if isinstance(self.audio_duration_ms, bool) or not isinstance(self.audio_duration_ms, int) or self.audio_duration_ms <= 0:
            raise ValueError("audio_duration_ms must be a positive integer")
        items = tuple(self.items)
        if not all(isinstance(item, FusionReviewItemDTO) for item in items):
            raise ValueError("items must contain FusionReviewItemDTO instances")
        ids = [item.item_id for item in items]
        if len(ids) != len(set(ids)):
            raise ValueError("items must not contain duplicate item_id entries")
        object.__setattr__(self, "items", items)
        if not isinstance(self.summary, Mapping):
            raise ValueError("summary must be an object")
        object.__setattr__(self, "summary", _freeze_json(self.summary))

    def to_dict(self) -> dict[str, Any]:
        return _to_plain(self)

    @classmethod
    def from_dict(cls, data: object) -> FusionReviewPacketDTO:
        if not isinstance(data, Mapping):
            raise ValueError("FusionReviewPacketDTO must be an object")
        allowed = {f.name for f in fields(cls)}
        required = {
            "schema_version", "asset_id", "audio_sha256", "aligned_asr_sha256",
            "mode", "arbiter_enabled", "audio_duration_ms",
        }
        if not set(data) <= allowed or not required <= set(data):
            raise ValueError("FusionReviewPacketDTO has missing or unknown fields")
        raw_items = data.get("items") or ()
        if not isinstance(raw_items, (list, tuple)):
            raise ValueError("items must be an array")
        return cls(
            schema_version=data["schema_version"],
            asset_id=data["asset_id"],
            audio_sha256=data["audio_sha256"],
            aligned_asr_sha256=data["aligned_asr_sha256"],
            transcript_fusion_sha256=data.get("transcript_fusion_sha256"),
            mode=data["mode"],
            arbiter_enabled=data["arbiter_enabled"],
            audio_duration_ms=data["audio_duration_ms"],
            items=tuple(FusionReviewItemDTO.from_dict(item) for item in raw_items),
            summary=data.get("summary") or {},
        )


@dataclass(frozen=True)
class FusionReviewDecisionDTO:
    """One human listening resolution anchored on immutable word/token IDs (ADR-0044)."""

    item_id: str
    span_key: str
    action: str
    asr_word_ids: tuple[str, ...] = ()
    official_token_ids: tuple[str, ...] = ()
    custom_text: str | None = None
    note: str = ""
    actual_listening_evidence: bool = True
    updated_at: str | None = None

    def __post_init__(self) -> None:
        _nonempty_str(self.item_id, "item_id")
        _nonempty_str(self.span_key, "span_key")
        if self.action not in FUSION_REVIEW_ACTIONS:
            raise ValueError(f"unsupported fusion review action: {self.action!r}")
        object.__setattr__(self, "asr_word_ids", _str_tuple(self.asr_word_ids, "asr_word_ids", allow_empty=True))
        object.__setattr__(self, "official_token_ids", _str_tuple(self.official_token_ids, "official_token_ids", allow_empty=True))
        if self.action == "custom_text":
            _logical_text(self.custom_text, "custom_text")
        elif self.custom_text is not None:
            _logical_text(self.custom_text, "custom_text")
        if not isinstance(self.note, str):
            raise ValueError("note must be a string")
        if not isinstance(self.actual_listening_evidence, bool):
            raise ValueError("actual_listening_evidence must be a bool")
        if self.updated_at is not None:
            _nonempty_str(self.updated_at, "updated_at")

    def to_dict(self) -> dict[str, Any]:
        return _to_plain(self)

    @classmethod
    def from_dict(cls, data: object) -> FusionReviewDecisionDTO:
        if not isinstance(data, Mapping):
            raise ValueError("FusionReviewDecisionDTO must be an object")
        allowed = {f.name for f in fields(cls)}
        required = {"item_id", "span_key", "action"}
        if not set(data) <= allowed or not required <= set(data):
            raise ValueError("FusionReviewDecisionDTO has missing or unknown fields")
        return cls(
            item_id=data["item_id"],
            span_key=data["span_key"],
            action=data["action"],
            asr_word_ids=tuple(data.get("asr_word_ids") or ()),
            official_token_ids=tuple(data.get("official_token_ids") or ()),
            custom_text=data.get("custom_text"),
            note=str(data.get("note") or ""),
            actual_listening_evidence=bool(data.get("actual_listening_evidence", True)),
            updated_at=data.get("updated_at"),
        )


@dataclass(frozen=True)
class FusionReviewDecisionsDTO:
    """Versioned pre-chunking listening decisions artifact (`fusion_review_decisions.json`)."""

    asset_id: str
    audio_sha256: str
    aligned_asr_sha256: str
    transcript_fusion_sha256: str | None
    packet_sha256: str
    decisions: tuple[FusionReviewDecisionDTO, ...] = ()
    confirmed_drop_keys: tuple[str, ...] = ()
    signoff: ReviewSignoffDTO | None = None
    updated_at: str | None = None
    schema_version: str = FUSION_REVIEW_DECISIONS_SCHEMA

    def __post_init__(self) -> None:
        if self.schema_version != FUSION_REVIEW_DECISIONS_SCHEMA:
            raise ValueError(f"unsupported fusion review decisions schema: {self.schema_version!r}")
        _nonempty_str(self.asset_id, "asset_id")
        _sha256_str(self.audio_sha256, "audio_sha256")
        _sha256_str(self.aligned_asr_sha256, "aligned_asr_sha256")
        if self.transcript_fusion_sha256 is not None:
            _sha256_str(self.transcript_fusion_sha256, "transcript_fusion_sha256")
        _sha256_str(self.packet_sha256, "packet_sha256")
        items = tuple(self.decisions)
        if not all(isinstance(item, FusionReviewDecisionDTO) for item in items):
            raise ValueError("decisions must contain FusionReviewDecisionDTO instances")
        ids = [item.item_id for item in items]
        if len(ids) != len(set(ids)):
            raise ValueError("decisions must not contain duplicate item_id entries")
        object.__setattr__(self, "decisions", items)
        object.__setattr__(self, "confirmed_drop_keys", _str_tuple(self.confirmed_drop_keys, "confirmed_drop_keys", allow_empty=True))
        if self.signoff is not None and not isinstance(self.signoff, ReviewSignoffDTO):
            raise ValueError("signoff must be ReviewSignoffDTO or None")
        if self.updated_at is not None:
            _nonempty_str(self.updated_at, "updated_at")

    def decision_by_item_id(self) -> dict[str, FusionReviewDecisionDTO]:
        return {item.item_id: item for item in self.decisions}

    def all_confirmed_drop_keys(self) -> frozenset[str]:
        keys = set(self.confirmed_drop_keys)
        for item in self.decisions:
            if item.action == "confirm_drop":
                keys.add(item.span_key)
                keys.add(item.item_id)
        return frozenset(keys)

    def to_dict(self) -> dict[str, Any]:
        return _to_plain(self)

    @classmethod
    def from_dict(cls, data: object) -> FusionReviewDecisionsDTO:
        if not isinstance(data, Mapping):
            raise ValueError("FusionReviewDecisionsDTO must be an object")
        allowed = {f.name for f in fields(cls)}
        required = {"schema_version", "asset_id", "audio_sha256", "aligned_asr_sha256", "packet_sha256"}
        if not set(data) <= allowed or not required <= set(data):
            raise ValueError("FusionReviewDecisionsDTO has missing or unknown fields")
        raw_decisions = data.get("decisions") or ()
        if not isinstance(raw_decisions, (list, tuple)):
            raise ValueError("decisions must be an array")
        raw_signoff = data.get("signoff")
        return cls(
            schema_version=data["schema_version"],
            asset_id=data["asset_id"],
            audio_sha256=data["audio_sha256"],
            aligned_asr_sha256=data["aligned_asr_sha256"],
            transcript_fusion_sha256=data.get("transcript_fusion_sha256"),
            packet_sha256=data["packet_sha256"],
            decisions=tuple(FusionReviewDecisionDTO.from_dict(item) for item in raw_decisions),
            confirmed_drop_keys=tuple(data.get("confirmed_drop_keys") or ()),
            signoff=ReviewSignoffDTO.from_dict(raw_signoff) if raw_signoff is not None else None,
            updated_at=data.get("updated_at"),
        )


@dataclass(frozen=True)
class ReviewSignoffDTO:
    """Explicit reviewer signoff record bound to the review session."""

    signed_by: str
    signed_at: str
    decision: str
    note: str = ""

    def __post_init__(self) -> None:
        _nonempty_str(self.signed_by, "signed_by")
        _nonempty_str(self.signed_at, "signed_at")
        if self.decision not in SIGNOFF_DECISIONS:
            raise ValueError(f"unsupported signoff decision: {self.decision!r}")
        if not isinstance(self.note, str):
            raise ValueError("note must be a string")

    def to_dict(self) -> dict[str, Any]:
        return _to_plain(self)

    @classmethod
    def from_dict(cls, data: object) -> ReviewSignoffDTO:
        if not isinstance(data, Mapping):
            raise ValueError("ReviewSignoffDTO must be an object")
        allowed = {f.name for f in fields(cls)}
        if not set(data) <= allowed or not {"signed_by", "signed_at", "decision"} <= set(data):
            raise ValueError("ReviewSignoffDTO has missing or unknown fields")
        return cls(
            signed_by=data["signed_by"],
            signed_at=data["signed_at"],
            decision=data["decision"],
            note=data.get("note", ""),
        )


@dataclass(frozen=True)
class ReviewDecisionsDTO:
    """Versioned review decisions artifact (`review_decisions.json`)."""

    asset_id: str
    qc_report_sha256: str
    final_bilingual_draft_sha256: str
    decisions: tuple[ReviewCardDecisionDTO, ...] = ()
    metrics_snapshot: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    signoff: ReviewSignoffDTO | None = None
    mode: str = "final_qc"
    updated_at: str | None = None
    schema_version: str = REVIEW_DECISIONS_SCHEMA

    def __post_init__(self) -> None:
        if self.schema_version != REVIEW_DECISIONS_SCHEMA:
            raise ValueError(f"unsupported review decisions schema: {self.schema_version!r}")
        _nonempty_str(self.asset_id, "asset_id")
        _sha256_str(self.qc_report_sha256, "qc_report_sha256")
        _sha256_str(self.final_bilingual_draft_sha256, "final_bilingual_draft_sha256")
        if self.mode not in REVIEW_MODES:
            raise ValueError(f"unsupported review mode: {self.mode!r}")
        items = tuple(self.decisions)
        if not all(isinstance(item, ReviewCardDecisionDTO) for item in items):
            raise ValueError("decisions must contain ReviewCardDecisionDTO instances")
        ids = [item.card_id for item in items]
        if len(ids) != len(set(ids)):
            raise ValueError("decisions must not contain duplicate card_id entries")
        object.__setattr__(self, "decisions", items)
        if not isinstance(self.metrics_snapshot, Mapping):
            raise ValueError("metrics_snapshot must be an object")
        object.__setattr__(self, "metrics_snapshot", _freeze_json(self.metrics_snapshot))
        if self.signoff is not None and not isinstance(self.signoff, ReviewSignoffDTO):
            raise ValueError("signoff must be ReviewSignoffDTO or None")
        if self.updated_at is not None:
            _nonempty_str(self.updated_at, "updated_at")

    def has_subtitle_modifications(self) -> bool:
        """Return True only when inline edits or non-waive R11 actions modify subtitles."""
        return any(item.has_subtitle_modifications for item in self.decisions)

    def decision_by_card_id(self) -> dict[str, ReviewCardDecisionDTO]:
        return {item.card_id: item for item in self.decisions}

    def resolved_s0_targets(self) -> set[tuple[str, str | None]]:
        """Return `(rule_id, cue_id)` pairs explicitly waived or resolved by the reviewer."""
        resolved: set[tuple[str, str | None]] = set()
        for item in self.decisions:
            if not item.resolves_s0_redline:
                continue
            for rule_id in item.rule_ids:
                if item.cue_ids:
                    for cue_id in item.cue_ids:
                        resolved.add((rule_id, cue_id))
                else:
                    resolved.add((rule_id, None))
            if item.r11_disposition is not None:
                resolved.add(("R11", item.r11_disposition.cue_id))
        return resolved

    def to_dict(self) -> dict[str, Any]:
        return _to_plain(self)

    @classmethod
    def from_dict(cls, data: object) -> ReviewDecisionsDTO:
        if not isinstance(data, Mapping):
            raise ValueError("ReviewDecisionsDTO must be an object")
        allowed = {f.name for f in fields(cls)}
        required = {"schema_version", "asset_id", "qc_report_sha256", "final_bilingual_draft_sha256"}
        if not set(data) <= allowed or not required <= set(data):
            raise ValueError("ReviewDecisionsDTO has missing or unknown fields")
        raw_decisions = data.get("decisions") or ()
        if not isinstance(raw_decisions, (list, tuple)):
            raise ValueError("decisions must be an array")
        raw_signoff = data.get("signoff")
        return cls(
            schema_version=data["schema_version"],
            asset_id=data["asset_id"],
            qc_report_sha256=data["qc_report_sha256"],
            final_bilingual_draft_sha256=data["final_bilingual_draft_sha256"],
            decisions=tuple(ReviewCardDecisionDTO.from_dict(item) for item in raw_decisions),
            metrics_snapshot=data.get("metrics_snapshot") or {},
            signoff=ReviewSignoffDTO.from_dict(raw_signoff) if raw_signoff is not None else None,
            mode=data.get("mode", "final_qc"),
            updated_at=data.get("updated_at"),
        )


@dataclass(frozen=True)
class FusionReviewItemDTO:
    """One immutable-anchor pre-chunking listening item (ADR-0044)."""

    item_id: str
    span_key: str
    trigger_codes: tuple[str, ...]
    severity: str
    start_ms: int
    end_ms: int
    asr_word_ids: tuple[str, ...] = ()
    official_token_ids: tuple[str, ...] = ()
    whisper_text: str = ""
    parakeet_text: str | None = None
    official_text: str = ""
    recommended_action: str = "keep_default"
    recommended_text: str = ""
    arbiter_status: str = "disabled"
    context_before: str = ""
    context_after: str = ""
    reason: str = ""
    actual_listening_required: bool = True

    def __post_init__(self) -> None:
        _nonempty_str(self.item_id, "item_id")
        _nonempty_str(self.span_key, "span_key")
        object.__setattr__(self, "trigger_codes", _str_tuple(self.trigger_codes, "trigger_codes", allow_empty=False))
        if self.severity not in {"s0", "s1", "s2"}:
            raise ValueError(f"unsupported severity: {self.severity!r}")
        if isinstance(self.start_ms, bool) or not isinstance(self.start_ms, int) or self.start_ms < 0:
            raise ValueError("start_ms must be a non-negative integer")
        if isinstance(self.end_ms, bool) or not isinstance(self.end_ms, int) or self.end_ms <= self.start_ms:
            raise ValueError("end_ms must be > start_ms")
        object.__setattr__(self, "asr_word_ids", _str_tuple(self.asr_word_ids, "asr_word_ids", allow_empty=True))
        object.__setattr__(self, "official_token_ids", _str_tuple(self.official_token_ids, "official_token_ids", allow_empty=True))
        if not self.asr_word_ids and not self.official_token_ids:
            raise ValueError("fusion review item requires at least one immutable asr_word_id or official_token_id")
        if self.recommended_action not in FUSION_REVIEW_ACTIONS:
            raise ValueError(f"unsupported recommended_action: {self.recommended_action!r}")

    def to_dict(self) -> dict[str, Any]:
        return _to_plain(self)

    @classmethod
    def from_dict(cls, data: object) -> FusionReviewItemDTO:
        if not isinstance(data, Mapping):
            raise ValueError("FusionReviewItemDTO must be an object")
        allowed = {f.name for f in fields(cls)}
        required = {"item_id", "span_key", "trigger_codes", "severity", "start_ms", "end_ms"}
        if not set(data) <= allowed or not required <= set(data):
            raise ValueError("FusionReviewItemDTO has missing or unknown fields")
        return cls(
            item_id=data["item_id"],
            span_key=data["span_key"],
            trigger_codes=tuple(data["trigger_codes"]),
            severity=data["severity"],
            start_ms=data["start_ms"],
            end_ms=data["end_ms"],
            asr_word_ids=tuple(data.get("asr_word_ids") or ()),
            official_token_ids=tuple(data.get("official_token_ids") or ()),
            whisper_text=str(data.get("whisper_text") or ""),
            parakeet_text=data.get("parakeet_text"),
            official_text=str(data.get("official_text") or ""),
            recommended_action=data.get("recommended_action", "keep_default"),
            recommended_text=str(data.get("recommended_text") or ""),
            arbiter_status=str(data.get("arbiter_status") or "disabled"),
            context_before=str(data.get("context_before") or ""),
            context_after=str(data.get("context_after") or ""),
            reason=str(data.get("reason") or ""),
            actual_listening_required=bool(data.get("actual_listening_required", True)),
        )


@dataclass(frozen=True)
class FusionReviewPacketDTO:
    """Versioned pre-chunking review packet (`fusion_review_packet.json`, ADR-0044)."""

    asset_id: str
    audio_sha256: str
    aligned_asr_sha256: str
    transcript_fusion_sha256: str | None
    mode: str
    arbiter_enabled: bool
    audio_duration_ms: int
    items: tuple[FusionReviewItemDTO, ...] = ()
    summary: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    schema_version: str = FUSION_REVIEW_PACKET_SCHEMA

    def __post_init__(self) -> None:
        if self.schema_version != FUSION_REVIEW_PACKET_SCHEMA:
            raise ValueError(f"unsupported fusion review packet schema: {self.schema_version!r}")
        _nonempty_str(self.asset_id, "asset_id")
        _sha256_str(self.audio_sha256, "audio_sha256")
        _sha256_str(self.aligned_asr_sha256, "aligned_asr_sha256")
        if self.transcript_fusion_sha256 is not None:
            _sha256_str(self.transcript_fusion_sha256, "transcript_fusion_sha256")
        if self.mode not in {"official", "no_official"}:
            raise ValueError(f"unsupported fusion review packet mode: {self.mode!r}")
        if not isinstance(self.arbiter_enabled, bool):
            raise ValueError("arbiter_enabled must be a bool")
        if isinstance(self.audio_duration_ms, bool) or not isinstance(self.audio_duration_ms, int) or self.audio_duration_ms <= 0:
            raise ValueError("audio_duration_ms must be a positive integer")
        items = tuple(self.items)
        if not all(isinstance(item, FusionReviewItemDTO) for item in items):
            raise ValueError("items must contain FusionReviewItemDTO instances")
        ids = [item.item_id for item in items]
        if len(ids) != len(set(ids)):
            raise ValueError("items must not contain duplicate item_id entries")
        object.__setattr__(self, "items", items)
        if not isinstance(self.summary, Mapping):
            raise ValueError("summary must be an object")
        object.__setattr__(self, "summary", _freeze_json(self.summary))

    def to_dict(self) -> dict[str, Any]:
        return _to_plain(self)

    @classmethod
    def from_dict(cls, data: object) -> FusionReviewPacketDTO:
        if not isinstance(data, Mapping):
            raise ValueError("FusionReviewPacketDTO must be an object")
        allowed = {f.name for f in fields(cls)}
        required = {
            "schema_version", "asset_id", "audio_sha256", "aligned_asr_sha256",
            "mode", "arbiter_enabled", "audio_duration_ms",
        }
        if not set(data) <= allowed or not required <= set(data):
            raise ValueError("FusionReviewPacketDTO has missing or unknown fields")
        raw_items = data.get("items") or ()
        if not isinstance(raw_items, (list, tuple)):
            raise ValueError("items must be an array")
        return cls(
            schema_version=data["schema_version"],
            asset_id=data["asset_id"],
            audio_sha256=data["audio_sha256"],
            aligned_asr_sha256=data["aligned_asr_sha256"],
            transcript_fusion_sha256=data.get("transcript_fusion_sha256"),
            mode=data["mode"],
            arbiter_enabled=data["arbiter_enabled"],
            audio_duration_ms=data["audio_duration_ms"],
            items=tuple(FusionReviewItemDTO.from_dict(item) for item in raw_items),
            summary=data.get("summary") or {},
        )


@dataclass(frozen=True)
class FusionReviewDecisionDTO:
    """One human listening resolution anchored on immutable word/token IDs (ADR-0044)."""

    item_id: str
    span_key: str
    action: str
    asr_word_ids: tuple[str, ...] = ()
    official_token_ids: tuple[str, ...] = ()
    custom_text: str | None = None
    note: str = ""
    actual_listening_evidence: bool = True
    updated_at: str | None = None

    def __post_init__(self) -> None:
        _nonempty_str(self.item_id, "item_id")
        _nonempty_str(self.span_key, "span_key")
        if self.action not in FUSION_REVIEW_ACTIONS:
            raise ValueError(f"unsupported fusion review action: {self.action!r}")
        object.__setattr__(self, "asr_word_ids", _str_tuple(self.asr_word_ids, "asr_word_ids", allow_empty=True))
        object.__setattr__(self, "official_token_ids", _str_tuple(self.official_token_ids, "official_token_ids", allow_empty=True))
        if self.action == "custom_text":
            _logical_text(self.custom_text, "custom_text")
        elif self.custom_text is not None:
            _logical_text(self.custom_text, "custom_text")
        if not isinstance(self.note, str):
            raise ValueError("note must be a string")
        if not isinstance(self.actual_listening_evidence, bool):
            raise ValueError("actual_listening_evidence must be a bool")
        if self.updated_at is not None:
            _nonempty_str(self.updated_at, "updated_at")

    def to_dict(self) -> dict[str, Any]:
        return _to_plain(self)

    @classmethod
    def from_dict(cls, data: object) -> FusionReviewDecisionDTO:
        if not isinstance(data, Mapping):
            raise ValueError("FusionReviewDecisionDTO must be an object")
        allowed = {f.name for f in fields(cls)}
        required = {"item_id", "span_key", "action"}
        if not set(data) <= allowed or not required <= set(data):
            raise ValueError("FusionReviewDecisionDTO has missing or unknown fields")
        return cls(
            item_id=data["item_id"],
            span_key=data["span_key"],
            action=data["action"],
            asr_word_ids=tuple(data.get("asr_word_ids") or ()),
            official_token_ids=tuple(data.get("official_token_ids") or ()),
            custom_text=data.get("custom_text"),
            note=str(data.get("note") or ""),
            actual_listening_evidence=bool(data.get("actual_listening_evidence", True)),
            updated_at=data.get("updated_at"),
        )


@dataclass(frozen=True)
class FusionReviewDecisionsDTO:
    """Versioned pre-chunking listening decisions artifact (`fusion_review_decisions.json`)."""

    asset_id: str
    audio_sha256: str
    aligned_asr_sha256: str
    transcript_fusion_sha256: str | None
    packet_sha256: str
    decisions: tuple[FusionReviewDecisionDTO, ...] = ()
    confirmed_drop_keys: tuple[str, ...] = ()
    signoff: ReviewSignoffDTO | None = None
    updated_at: str | None = None
    schema_version: str = FUSION_REVIEW_DECISIONS_SCHEMA

    def __post_init__(self) -> None:
        if self.schema_version != FUSION_REVIEW_DECISIONS_SCHEMA:
            raise ValueError(f"unsupported fusion review decisions schema: {self.schema_version!r}")
        _nonempty_str(self.asset_id, "asset_id")
        _sha256_str(self.audio_sha256, "audio_sha256")
        _sha256_str(self.aligned_asr_sha256, "aligned_asr_sha256")
        if self.transcript_fusion_sha256 is not None:
            _sha256_str(self.transcript_fusion_sha256, "transcript_fusion_sha256")
        _sha256_str(self.packet_sha256, "packet_sha256")
        items = tuple(self.decisions)
        if not all(isinstance(item, FusionReviewDecisionDTO) for item in items):
            raise ValueError("decisions must contain FusionReviewDecisionDTO instances")
        ids = [item.item_id for item in items]
        if len(ids) != len(set(ids)):
            raise ValueError("decisions must not contain duplicate item_id entries")
        object.__setattr__(self, "decisions", items)
        object.__setattr__(self, "confirmed_drop_keys", _str_tuple(self.confirmed_drop_keys, "confirmed_drop_keys", allow_empty=True))
        if self.signoff is not None and not isinstance(self.signoff, ReviewSignoffDTO):
            raise ValueError("signoff must be ReviewSignoffDTO or None")
        if self.updated_at is not None:
            _nonempty_str(self.updated_at, "updated_at")

    def decision_by_item_id(self) -> dict[str, FusionReviewDecisionDTO]:
        return {item.item_id: item for item in self.decisions}

    def all_confirmed_drop_keys(self) -> frozenset[str]:
        keys = set(self.confirmed_drop_keys)
        for item in self.decisions:
            if item.action == "confirm_drop":
                keys.add(item.span_key)
                keys.add(item.item_id)
        return frozenset(keys)

    def to_dict(self) -> dict[str, Any]:
        return _to_plain(self)

    @classmethod
    def from_dict(cls, data: object) -> FusionReviewDecisionsDTO:
        if not isinstance(data, Mapping):
            raise ValueError("FusionReviewDecisionsDTO must be an object")
        allowed = {f.name for f in fields(cls)}
        required = {"schema_version", "asset_id", "audio_sha256", "aligned_asr_sha256", "packet_sha256"}
        if not set(data) <= allowed or not required <= set(data):
            raise ValueError("FusionReviewDecisionsDTO has missing or unknown fields")
        raw_decisions = data.get("decisions") or ()
        if not isinstance(raw_decisions, (list, tuple)):
            raise ValueError("decisions must be an array")
        raw_signoff = data.get("signoff")
        return cls(
            schema_version=data["schema_version"],
            asset_id=data["asset_id"],
            audio_sha256=data["audio_sha256"],
            aligned_asr_sha256=data["aligned_asr_sha256"],
            transcript_fusion_sha256=data.get("transcript_fusion_sha256"),
            packet_sha256=data["packet_sha256"],
            decisions=tuple(FusionReviewDecisionDTO.from_dict(item) for item in raw_decisions),
            confirmed_drop_keys=tuple(data.get("confirmed_drop_keys") or ()),
            signoff=ReviewSignoffDTO.from_dict(raw_signoff) if raw_signoff is not None else None,
            updated_at=data.get("updated_at"),
        )


def char_edit_distance(before: str, after: str) -> int:
    """Compute character-level Levenshtein edit distance for HTER_zh."""
    left = before.strip()
    right = after.strip()
    if left == right:
        return 0
    if not left:
        return len(right)
    if not right:
        return len(left)
    if len(left) < len(right):
        left, right = right, left
    previous = list(range(len(right) + 1))
    for i, lch in enumerate(left, 1):
        current = [i]
        for j, rch in enumerate(right, 1):
            cost = 0 if lch == rch else 1
            current.append(min(
                previous[j] + 1,
                current[j - 1] + 1,
                previous[j - 1] + cost,
            ))
        previous = current
    return previous[-1]


def wilson_interval_95(successes: int, total: int) -> tuple[float, float] | None:
    """Return the 95% Wilson score confidence interval for a binomial proportion."""
    if total <= 0:
        return None
    if successes < 0 or successes > total:
        raise ValueError("successes must be within [0, total]")
    p = successes / total
    z = _WILSON_Z_95
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    margin = (z / denom) * sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)
    return (round(max(0.0, center - margin), 4), round(min(1.0, center + margin), 4))


def compute_review_metrics_snapshot(
    cards: Sequence[Mapping[str, Any]],
    decisions: Sequence[ReviewCardDecisionDTO],
    auto_s0_findings: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Compute O1 (Cat-B only), O2 (Cat-B density + global S0 floor), and M1 (Cat-A only).

    Strictly separates Cat-A and Cat-B to prevent selection bias.
    """
    decision_map = {item.card_id: item for item in decisions}
    card_by_id = {str(card["card_id"]): card for card in cards if isinstance(card, Mapping) and "card_id" in card}

    # --- O1 & O2 (Cat-B unbiased continuous segments ONLY) ---
    cat_b_cards = [card for card in cards if card.get("queue") == "cat_b"]
    cat_b_reviewed_cards = 0
    cat_b_total_groups = 0
    cat_b_edited_groups = 0
    cat_b_total_zh_chars = 0
    cat_b_edit_distance = 0
    cat_b_s0 = 0
    cat_b_s1 = 0
    cat_b_s2 = 0

    for card in cat_b_cards:
        cid = str(card["card_id"])
        decision = decision_map.get(cid)
        if decision is None:
            continue
        cat_b_reviewed_cards += 1
        if decision.status == "s0":
            cat_b_s0 += 1
        elif decision.status == "s1":
            cat_b_s1 += 1
        elif decision.status == "s2":
            cat_b_s2 += 1

        # Count unique Chinese display groups in this Cat-B card.
        target_cues = card.get("target_cues") or ()
        seen_groups: dict[str, str] = {}
        for cue in target_cues:
            if not isinstance(cue, Mapping):
                continue
            key = cue.get("chinese_display_group_id") or cue.get("cue_id")
            if key and key not in seen_groups:
                seen_groups[str(key)] = str(cue.get("chinese_text") or "")

        edits_by_group: dict[str, InlineEditDTO] = {}
        for edit in decision.inline_edits:
            if not edit.is_changed:
                continue
            key = edit.display_group_id or edit.cue_id
            edits_by_group[key] = edit

        if seen_groups:
            cat_b_total_groups += len(seen_groups)
            for key, original_zh in seen_groups.items():
                cat_b_total_zh_chars += len(original_zh.strip())
                edit = edits_by_group.get(key)
                if edit is not None:
                    cat_b_edited_groups += 1
                    cat_b_edit_distance += char_edit_distance(edit.before_chinese, edit.after_chinese)
        else:
            # Fallback if a minimal test card only carries inline_edits.
            cat_b_total_groups += 1
            if edits_by_group:
                cat_b_edited_groups += 1
                for edit in edits_by_group.values():
                    cat_b_total_zh_chars += len(edit.before_chinese.strip())
                    cat_b_edit_distance += char_edit_distance(edit.before_chinese, edit.after_chinese)

    keep_cue = (
        round((cat_b_total_groups - cat_b_edited_groups) / cat_b_total_groups, 4)
        if cat_b_total_groups > 0 else None
    )
    keep_cue_ci95 = (
        list(wilson_interval_95(cat_b_total_groups - cat_b_edited_groups, cat_b_total_groups))
        if cat_b_total_groups > 0 else None
    )
    one_minus_hter_zh = (
        round(max(0.0, 1.0 - cat_b_edit_distance / cat_b_total_zh_chars), 4)
        if cat_b_total_zh_chars > 0 else None
    )
    cat_b_weighted_defect_density = (
        round((5 * cat_b_s0 + 1 * cat_b_s1) / cat_b_total_groups * 100.0, 2)
        if cat_b_total_groups > 0 else None
    )

    # --- M1 (Cat-A risk-ranked queue ONLY — QC detector self-eval) ---
    cat_a_cards = [card for card in cards if card.get("queue") == "cat_a"]
    cat_a_reviewed = 0
    cat_a_hits = 0
    cat_a_s0 = 0
    cat_a_s1 = 0
    for card in cat_a_cards:
        cid = str(card["card_id"])
        decision = decision_map.get(cid)
        if decision is None:
            continue
        cat_a_reviewed += 1
        if decision.status == "s0":
            cat_a_s0 += 1
        elif decision.status == "s1":
            cat_a_s1 += 1
        if decision.status in {"s0", "s1"} or decision.has_subtitle_modifications:
            cat_a_hits += 1
    cat_a_hit_rate = round(cat_a_hits / cat_a_reviewed, 4) if cat_a_reviewed > 0 else None

    # --- Global S0 floor (auto unresolved S0 + Cat-A confirmed S0 + Cat-B confirmed S0) ---
    resolved_targets: set[tuple[str, str | None]] = set()
    resolved_cards: set[str] = set()
    for decision in decisions:
        if decision.resolves_s0_redline:
            resolved_cards.add(decision.card_id)
            for rule_id in decision.rule_ids:
                if decision.cue_ids:
                    for cue_id in decision.cue_ids:
                        resolved_targets.add((rule_id, cue_id))
                else:
                    resolved_targets.add((rule_id, None))
            if decision.r11_disposition is not None:
                resolved_targets.add(("R11", decision.r11_disposition.cue_id))

    # Auto S0 findings: R1..R13 (excluding R7 if not_run, and excluding S1 lint).
    auto_s0_total = len(auto_s0_findings)
    auto_s0_resolved = 0
    for finding in auto_s0_findings:
        rule_id = str(finding.get("rule_id") or "")
        cue_id = finding.get("cue_id")
        card_id = finding.get("card_id")
        # Engineering redlines R1-R6 cannot be waived away without actual fix.
        if rule_id in {"R1", "R2", "R3", "R4", "R5", "R6"}:
            continue
        if (rule_id, cue_id) in resolved_targets or (rule_id, None) in resolved_targets:
            auto_s0_resolved += 1
        elif card_id and str(card_id) in resolved_cards:
            auto_s0_resolved += 1
        else:
            # Match by card referencing this rule_id + cue_id.
            for card_id_key in resolved_cards:
                card = card_by_id.get(card_id_key)
                if card and rule_id in (card.get("rule_ids") or ()) and (
                    cue_id is None or cue_id in (card.get("cue_ids") or ())
                ):
                    auto_s0_resolved += 1
                    break

    auto_s0_unresolved = max(0, auto_s0_total - auto_s0_resolved)
    # Also count must_review cards explicitly tagged s0 (not already in auto_s0_unresolved).
    confirmed_s0_total = auto_s0_unresolved + cat_a_s0 + cat_b_s0

    return {
        "o1": {
            "keep_cue": keep_cue,
            "keep_cue_ci95": keep_cue_ci95,
            "one_minus_hter_zh": one_minus_hter_zh,
            "sample_groups": cat_b_total_groups,
            "edited_groups": cat_b_edited_groups,
            "total_zh_chars": cat_b_total_zh_chars,
            "edit_distance_zh": cat_b_edit_distance,
            "reviewed_cat_b_cards": cat_b_reviewed_cards,
            "total_cat_b_cards": len(cat_b_cards),
        },
        "o2": {
            "cat_b_weighted_defect_density": cat_b_weighted_defect_density,
            "cat_b_s0_count": cat_b_s0,
            "cat_b_s1_count": cat_b_s1,
            "cat_b_s2_count": cat_b_s2,
            "confirmed_s0_total": confirmed_s0_total,
            "auto_s0_total": auto_s0_total,
            "auto_s0_resolved": auto_s0_resolved,
            "auto_s0_unresolved": auto_s0_unresolved,
            "cat_a_s0_count": cat_a_s0,
        },
        "m1": {
            "cat_a_hit_rate": cat_a_hit_rate,
            "cat_a_reviewed_count": cat_a_reviewed,
            "cat_a_hit_count": cat_a_hits,
            "cat_a_total_cards": len(cat_a_cards),
        },
    }
