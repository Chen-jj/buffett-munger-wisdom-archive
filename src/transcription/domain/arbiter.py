"""Pure domain logic for optional local Parakeet-TDT arbiter, word-anchor extraction,
F1-F5 review triggers, inflated-neighbor expansion, 3-tier timing fallback, and no-transcript diagnostics (ADR-0044)."""

from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
from enum import Enum
import re
from typing import Any, Mapping, Sequence

from archive_core.interfaces import TimingSource

from .alignment import AlignedAsrWord
from .audio_asr import VadRegion
from .fusion import spoken_equivalence_units


_FILLER_WORDS = frozenset({
    "uh", "um", "ah", "er", "erm", "hmm", "hm", "mm", "mhm", "oh", "uhh", "umm",
})
_FUNCTION_WORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "so", "if", "of", "to", "in", "on", "at", "by",
    "for", "with", "as", "from", "that", "this", "these", "those", "it", "its", "is", "are",
    "was", "were", "be", "been", "being", "am", "do", "does", "did", "have", "has", "had",
    "well", "just", "you", "your", "i", "me", "my", "we", "us", "our", "he", "him", "his",
    "she", "her", "they", "them", "their", "know", "mean", "like", "yeah", "yes", "ok",
    "okay", "right", "now", "then", "there", "here", "where", "when", "why", "how", "who",
    "whom", "whose", "which", "what", "about", "into", "over", "under", "through", "between",
    "also", "even", "still", "very", "really", "quite", "too", "some", "any", "such", "than",
    "while", "though", "although", "because", "since", "until", "unless", "will", "would",
    "could", "should", "can", "may", "might", "shall", "must", "get", "got", "going", "gonna",
    "let", "out", "up", "down", "off", "back", "around", "way", "sort", "kind", "thing",
})
_NEGATION_WORDS = frozenset({
    "no", "not", "never", "none", "nothing", "nobody", "nowhere", "neither", "nor",
    "cannot", "cant", "dont", "doesnt", "didnt", "wont", "wouldnt", "couldnt", "shouldnt",
    "isnt", "arent", "wasnt", "werent", "hasnt", "havent", "hadnt", "without", "aint",
})
_ANTONYM_PAIRS = frozenset({
    frozenset({"increase", "decrease"}),
    frozenset({"increased", "decreased"}),
    frozenset({"increasing", "decreasing"}),
    frozenset({"inflation", "deflation"}),
    frozenset({"inflationary", "deflationary"}),
    frozenset({"import", "export"}),
    frozenset({"imports", "exports"}),
    frozenset({"more", "less"}),
    frozenset({"higher", "lower"}),
    frozenset({"above", "below"}),
    frozenset({"before", "after"}),
    frozenset({"buy", "sell"}),
    frozenset({"bought", "sold"}),
    frozenset({"buying", "selling"}),
    frozenset({"win", "lose"}),
    frozenset({"won", "lost"}),
    frozenset({"profit", "loss"}),
    frozenset({"profits", "losses"}),
    frozenset({"positive", "negative"}),
    frozenset({"bull", "bear"}),
    frozenset({"bullish", "bearish"}),
    frozenset({"true", "false"}),
    frozenset({"always", "never"}),
    frozenset({"all", "none"}),
    frozenset({"can", "cannot"}),
    frozenset({"will", "wont"}),
})
_ANTONYM_PREFIXES = ("un", "in", "im", "il", "ir", "dis", "non", "de", "mis", "over", "under")
_NUMERIC_WORDS = frozenset({
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
    "eighteen", "nineteen", "twenty", "thirty", "forty", "fifty", "sixty", "seventy",
    "eighty", "ninety", "hundred", "thousand", "million", "billion", "trillion", "percent",
    "dollar", "dollars", "pound", "pounds", "euro", "euros", "first", "second", "third",
    "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth", "half", "quarter",
})


class ArbiterStatus(str, Enum):
    OK = "ok"
    ABSTAIN = "abstain"
    LOW_CONFIDENCE = "low_confidence"
    DISABLED = "disabled"


@dataclass(frozen=True)
class FusionArbiterConfig:
    enabled: bool = True
    model_id: str = "parakeet-tdt-0.6b-v2"
    backend: str = "sherpa-onnx"
    window_padding_ms: int = 1200
    model_dir: str | None = None
    num_threads: int = 4

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise ValueError("enabled must be a bool")
        if not isinstance(self.model_id, str) or not self.model_id.strip():
            raise ValueError("model_id must be a non-empty string")
        if not isinstance(self.backend, str) or not self.backend.strip():
            raise ValueError("backend must be a non-empty string")
        if isinstance(self.window_padding_ms, bool) or not isinstance(self.window_padding_ms, int) or self.window_padding_ms < 0:
            raise ValueError("window_padding_ms must be a non-negative integer")
        if isinstance(self.num_threads, bool) or not isinstance(self.num_threads, int) or self.num_threads < 1:
            raise ValueError("num_threads must be >= 1")

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "model_id": self.model_id,
            "backend": self.backend,
            "window_padding_ms": self.window_padding_ms,
            "num_threads": self.num_threads,
        }


@dataclass(frozen=True)
class ArbiterToken:
    """One word-level token with source-timeline timestamps decoded by the secondary ASR arbiter."""

    text: str
    start_ms: int
    end_ms: int

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text.strip():
            raise ValueError("ArbiterToken text must be non-empty")
        if self.start_ms < 0 or self.end_ms <= self.start_ms:
            raise ValueError("ArbiterToken requires 0 <= start_ms < end_ms")


@dataclass(frozen=True)
class ArbiterDecodeResult:
    text: str
    tokens: tuple[ArbiterToken, ...]
    cache_hit: bool = False


@dataclass(frozen=True)
class ArbiterExtractionResult:
    status: ArbiterStatus
    extracted_text: str
    extracted_tokens: tuple[ArbiterToken, ...]
    left_anchor_matched: bool
    right_anchor_matched: bool
    reason: str


def _norm_word(surface: str) -> str:
    units = spoken_equivalence_units((surface,))
    if units:
        return " ".join(units)
    return re.sub(r"[^\w]", "", surface).casefold()


def _norm_token_seq(surfaces: Sequence[str]) -> tuple[str, ...]:
    return tuple(_norm_word(s) for s in surfaces if _norm_word(s))


def _flatten_units_with_token_idx(surfaces: Sequence[str]) -> list[tuple[str, int]]:
    """Flatten surface tokens into `(spoken_unit, original_token_index)` pairs."""
    flat: list[tuple[str, int]] = []
    for idx, surface in enumerate(surfaces):
        units = spoken_equivalence_units((surface,))
        if not units:
            fallback = re.sub(r"[^\w]", "", surface).casefold()
            if fallback:
                units = (fallback,)
        for u in units:
            flat.append((u, idx))
    return flat


def _find_anchor_matches(
    tokens: Sequence[ArbiterToken],
    anchor_words: Sequence[AlignedAsrWord],
    *,
    is_left: bool,
) -> list[tuple[int, int, int]]:
    """Find candidate `(tok_start_idx, tok_end_idx_exclusive, matched_units)` of anchor_words inside arbiter tokens.

    Operates on flattened spoken-form units so contractions (`it's` <-> `it is`) and
    numbers (`2008` <-> `two thousand eight`) match cleanly without false ABSTAINs.
    """
    if not tokens or not anchor_words:
        return []
    tok_flat = _flatten_units_with_token_idx([t.text for t in tokens])
    anc_flat = _flatten_units_with_token_idx([w.text for w in anchor_words])
    if not tok_flat or not anc_flat:
        return []
    tok_units = [u for u, _ in tok_flat]
    anc_units = [u for u, _ in anc_flat]

    # Try longest exact spoken-unit match anchored at the conflict boundary, down to 2 units.
    min_len = min(2, len(anc_units))
    candidates: list[tuple[int, int, int]] = []
    for k in range(len(anc_units), min_len - 1, -1):
        sub = anc_units[-k:] if is_left else anc_units[:k]
        for idx in range(0, len(tok_units) - k + 1):
            if tok_units[idx : idx + k] == sub:
                t_start = tok_flat[idx][1]
                t_end = tok_flat[idx + k - 1][1] + 1
                candidates.append((t_start, t_end, k))
        if candidates:
            return candidates

    # Fallback: allow exact 1-unit match on the immediate boundary anchor ONLY when tightly
    # supported by timestamp proximity (<= 1000ms), never blindly cropping by milliseconds.
    edge_word = anchor_words[-1] if is_left else anchor_words[0]
    edge_unit = anc_units[-1] if is_left else anc_units[0]
    if edge_unit:
        target_ms = edge_word.end_ms if is_left else edge_word.start_ms
        near: list[tuple[int, int, int]] = []
        seen_tok: set[int] = set()
        for u, t_idx in tok_flat:
            if u != edge_unit or t_idx in seen_tok:
                continue
            tok_ms = tokens[t_idx].end_ms if is_left else tokens[t_idx].start_ms
            if abs(tok_ms - target_ms) <= 1_000:
                near.append((t_idx, t_idx + 1, 1))
                seen_tok.add(t_idx)
        if near:
            return near
    return []


def extract_anchored_conflict_substring(
    decode: ArbiterDecodeResult,
    *,
    left_anchors: Sequence[AlignedAsrWord],
    right_anchors: Sequence[AlignedAsrWord],
) -> ArbiterExtractionResult:
    """Strictly extract the conflict substring between matched left & right anchor words.

    Never hard-crops by raw milliseconds; returns ABSTAIN if either required side fails to align cleanly.
    """
    tokens = decode.tokens
    if not tokens:
        return ArbiterExtractionResult(
            status=ArbiterStatus.ABSTAIN,
            extracted_text="",
            extracted_tokens=(),
            left_anchor_matched=not left_anchors,
            right_anchor_matched=not right_anchors,
            reason="arbiter_empty_decode",
        )

    left_end_idx = 0
    left_matched = True
    if left_anchors:
        left_matches = _find_anchor_matches(tokens, left_anchors, is_left=True)
        if not left_matches:
            return ArbiterExtractionResult(
                status=ArbiterStatus.ABSTAIN,
                extracted_text="",
                extracted_tokens=(),
                left_anchor_matched=False,
                right_anchor_matched=False,
                reason="left_anchor_mismatch",
            )
        target_ms = left_anchors[-1].end_ms
        best_left = min(
            left_matches,
            key=lambda m: (-m[2], abs(tokens[m[1] - 1].end_ms - target_ms)),
        )
        left_end_idx = best_left[1]

    right_start_idx = len(tokens)
    right_matched = True
    if right_anchors:
        right_matches = _find_anchor_matches(tokens, right_anchors, is_left=False)
        valid_right = [m for m in right_matches if m[0] >= left_end_idx]
        if not valid_right:
            return ArbiterExtractionResult(
                status=ArbiterStatus.ABSTAIN,
                extracted_text="",
                extracted_tokens=(),
                left_anchor_matched=left_matched,
                right_anchor_matched=False,
                reason="right_anchor_mismatch",
            )
        target_ms = right_anchors[0].start_ms
        best_right = min(
            valid_right,
            key=lambda m: (-m[2], abs(tokens[m[0]].start_ms - target_ms)),
        )
        right_start_idx = best_right[0]

    if right_start_idx < left_end_idx:
        return ArbiterExtractionResult(
            status=ArbiterStatus.ABSTAIN,
            extracted_text="",
            extracted_tokens=(),
            left_anchor_matched=left_matched,
            right_anchor_matched=right_matched,
            reason="inverted_anchor_bounds",
        )

    extracted = tuple(tokens[left_end_idx:right_start_idx])
    extracted_text = " ".join(t.text for t in extracted).strip()
    return ArbiterExtractionResult(
        status=ArbiterStatus.OK,
        extracted_text=extracted_text,
        extracted_tokens=extracted,
        left_anchor_matched=left_matched,
        right_anchor_matched=right_matched,
        reason="anchors_aligned",
    )


def _content_words(surfaces: Sequence[str]) -> tuple[str, ...]:
    units = spoken_equivalence_units(surfaces)
    return tuple(u for u in units if u not in _FILLER_WORDS and u not in _FUNCTION_WORDS)


def count_content_words(surfaces: Sequence[str]) -> int:
    return len(_content_words(surfaces))


def is_spoken_equivalent(left: Sequence[str], right: Sequence[str]) -> bool:
    ua = spoken_equivalence_units(left)
    ub = spoken_equivalence_units(right)
    if ua == ub:
        return True
    if not ua or not ub:
        return False
    # Currency-sign-only formatting difference on identical standalone number (e.g. "$150" vs "150", "$3" vs "3").
    if len(left) == 1 and len(right) == 1:
        la = left[0].strip(".,!?;:\"'“”‘’()[]—–…")
        rb = right[0].strip(".,!?;:\"'“”‘’()[]—–…")
        num_re = r"[$£€]?\d+(?:,\d{3})*(?:\.\d+)?%?"
        if re.fullmatch(num_re, la) and re.fullmatch(num_re, rb):
            if re.sub(r"[$£€,\s]", "", la) == re.sub(r"[$£€,\s]", "", rb):
                return True
        # Two-digit year abbreviation equivalence (e.g. "2009" <-> "'09" / "09", "1929" <-> "'29")
        la_y = la.lstrip("'’")
        rb_y = rb.lstrip("'’")
        if (re.fullmatch(r"(?:19|20)\d{2}", la_y) and re.fullmatch(r"\d{2}", rb_y) and la_y[2:] == rb_y) or (
            re.fullmatch(r"(?:19|20)\d{2}", rb_y) and re.fullmatch(r"\d{2}", la_y) and rb_y[2:] == la_y
        ):
            return True
    # Optional leading "zero" before "point" (e.g. "0.6" <-> "point-six" <-> ".6").
    def _strip_zero_point(units: tuple[str, ...]) -> tuple[str, ...]:
        if len(units) >= 2 and units[0] == "zero" and units[1] == "point":
            return units[1:]
        return units
    if _strip_zero_point(ua) == _strip_zero_point(ub):
        return True
    # Compound-word spacing / hyphenation equivalence (e.g. "share owners" == "shareowners", "S-K" == "SK").
    ja = "".join(re.sub(r"[^a-z0-9]", "", u) for u in _strip_zero_point(ua))
    jb = "".join(re.sub(r"[^a-z0-9]", "", u) for u in _strip_zero_point(ub))
    return bool(ja) and ja == jb


def is_trivial_filler_or_function_diff(left: Sequence[str], right: Sequence[str]) -> bool:
    """Return True if two spans differ only by fillers, punctuation, or spoken-form equivalence."""
    left_u = spoken_equivalence_units(left)
    right_u = spoken_equivalence_units(right)
    if left_u == right_u:
        return True
    left_no_filler = tuple(u for u in left_u if u not in _FILLER_WORDS)
    right_no_filler = tuple(u for u in right_u if u not in _FILLER_WORDS)
    if left_no_filler == right_no_filler:
        return True
    return False


def _has_antonym_prefix_pair(word_a: str, word_b: str) -> bool:
    if frozenset({word_a, word_b}) in _ANTONYM_PAIRS:
        return True
    for prefix in _ANTONYM_PREFIXES:
        if word_a.startswith(prefix) and word_a[len(prefix) :] == word_b and len(word_b) >= 3:
            return True
        if word_b.startswith(prefix) and word_b[len(prefix) :] == word_a and len(word_a) >= 3:
            return True
    # e.g. inflationary vs deflationary, increase vs decrease
    for p1, p2 in (("in", "de"), ("im", "ex"), ("over", "under"), ("pre", "post"), ("pro", "anti")):
        if word_a.startswith(p1) and word_b.startswith(p2) and word_a[len(p1) :] == word_b[len(p2) :] and len(word_a) - len(p1) >= 4:
            return True
        if word_b.startswith(p1) and word_a.startswith(p2) and word_b[len(p1) :] == word_a[len(p2) :] and len(word_b) - len(p1) >= 4:
            return True
    return False


def is_high_risk_fact_flip(left: Sequence[str], right: Sequence[str]) -> tuple[bool, str]:
    """Detect F2 high-risk fact flips after spoken-form equivalence normalization.

    Checks: numbers, currency amounts, percentages, years, negation words, and antonym prefix pairs.
    """
    if is_spoken_equivalent(left, right):
        return False, ""
    left_u = spoken_equivalence_units(left)
    right_u = spoken_equivalence_units(right)
    if left_u == right_u:
        return False, ""
    # Implied leading "one" before scale+currency (e.g. "$1,000" <-> "thousand dollars" is NOT a fact flip).
    scales = {("thousand",), ("million",), ("billion",), ("trillion",)}
    if (left_u[:1] == ("one",) and left_u[1:] == right_u and right_u[:1] in scales) or (
        right_u[:1] == ("one",) and right_u[1:] == left_u and left_u[:1] in scales
    ):
        return False, ""

    # Diff only the differing tokens
    matcher = SequenceMatcher(None, left_u, right_u, autojunk=False)
    diff_left: list[str] = []
    diff_right: list[str] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "equal":
            diff_left.extend(left_u[i1:i2])
            diff_right.extend(right_u[j1:j2])

    diff_all = set(diff_left) | set(diff_right)
    # 1. Negation flip
    if any(w in _NEGATION_WORDS for w in diff_all):
        return True, "negation_flip"
    # 2. Numeric / amount / percentage / year flip
    if any(w in _NUMERIC_WORDS or any(ch.isdigit() for ch in w) for w in diff_all):
        return True, "numeric_or_quantity_flip"
    # 3. Antonym / polarity prefix flip
    for a in diff_left:
        for b in diff_right:
            if _has_antonym_prefix_pair(a, b):
                return True, f"antonym_flip:{a}/{b}"
    return False, ""


def has_segment_tail_repetition_echo(
    words: Sequence[AlignedAsrWord],
    start_idx: int,
    end_idx: int,
    *,
    lookback_words: int = 15,
) -> bool:
    """Return True if a 1-3 word segment-tail span forms a 2-gram repetition echo with the preceding 15 words."""
    span_len = end_idx - start_idx
    if span_len <= 0 or span_len > 3:
        return False
    # Must be at a segment tail
    seg_id = words[end_idx - 1].segment_id
    if end_idx < len(words) and words[end_idx].segment_id == seg_id:
        return False
    lookback_start = max(0, start_idx - lookback_words)
    prev_norms = [_norm_word(w.text) for w in words[lookback_start:start_idx]]
    tail_norms = [_norm_word(w.text) for w in words[start_idx:end_idx]]
    if not any(tail_norms):
        return False
    # Check 2-gram echo using the span (or [prev_last] + span when span_len == 1)
    if len(tail_norms) >= 2:
        for i in range(len(prev_norms) - 1):
            if prev_norms[i : i + 2] == tail_norms[:2]:
                return True
    elif prev_norms and len(prev_norms) >= 3:
        cand = [prev_norms[-1], tail_norms[0]]
        for i in range(len(prev_norms) - 2):
            if prev_norms[i : i + 2] == cand:
                return True
    return False


@dataclass(frozen=True)
class StructuralAnomaly:
    trigger_code: str  # "F4" | "F5"
    start_idx: int
    end_idx: int  # exclusive
    start_ms: int
    end_ms: int
    asr_word_ids: tuple[str, ...]
    whisper_text: str
    reason: str


def _inside_continuous_vad(start_ms: int, end_ms: int, vad_regions: Sequence[VadRegion], *, max_pause_ms: int = 300) -> bool:
    """Return True if [start_ms, end_ms] lies within active VAD speech with no internal pause >= max_pause_ms."""
    if not vad_regions:
        return True
    overlapping = [r for r in vad_regions if r.end_ms > start_ms and r.start_ms < end_ms]
    if not overlapping:
        return False
    # Check for any gap >= max_pause_ms between consecutive overlapping VAD regions inside [start_ms, end_ms]
    for a, b in zip(overlapping, overlapping[1:]):
        if b.start_ms - a.end_ms >= max_pause_ms:
            return False
    covered = sum(min(r.end_ms, end_ms) - max(r.start_ms, start_ms) for r in overlapping)
    return covered >= 0.70 * (end_ms - start_ms)


def detect_no_transcript_anomalies(
    aligned_words: Sequence[AlignedAsrWord],
    vad_regions: Sequence[VadRegion] = (),
) -> tuple[StructuralAnomaly, ...]:
    """Generic structural anomaly diagnostics for no-transcript mode (catches dual-ASR blind spots)."""
    anomalies: list[StructuralAnomaly] = []
    n = len(aligned_words)
    if not n:
        return ()

    # 1. Single aligned word >= 1500ms inside continuous VAD speech (F5 swallowed-word suspect)
    for idx, word in enumerate(aligned_words):
        dur = word.end_ms - word.start_ms
        if dur >= 1_500 and _inside_continuous_vad(word.start_ms, word.end_ms, vad_regions):
            anomalies.append(
                StructuralAnomaly(
                    trigger_code="F5",
                    start_idx=idx,
                    end_idx=idx + 1,
                    start_ms=word.start_ms,
                    end_ms=word.end_ms,
                    asr_word_ids=(word.id,),
                    whisper_text=word.text,
                    reason=f"inflated_single_word_{dur}ms_in_continuous_vad",
                )
            )

    # 2. >= 5s continuous VAD speech region with speaking rate < 1.3 words/sec (F5)
    for region in vad_regions:
        dur_ms = region.end_ms - region.start_ms
        if dur_ms < 5_000:
            continue
        in_region = [
            (i, w) for i, w in enumerate(aligned_words)
            if w.end_ms > region.start_ms and w.start_ms < region.end_ms
        ]
        wps = len(in_region) / (dur_ms / 1000.0)
        if wps < 1.3 and in_region:
            first_i = in_region[0][0]
            last_i = in_region[-1][0] + 1
            anomalies.append(
                StructuralAnomaly(
                    trigger_code="F5",
                    start_idx=first_i,
                    end_idx=last_i,
                    start_ms=region.start_ms,
                    end_ms=region.end_ms,
                    asr_word_ids=tuple(w.id for _, w in in_region),
                    whisper_text=" ".join(w.text for _, w in in_region),
                    reason=f"low_speech_rate_{wps:.2f}_wps_over_{dur_ms}ms_vad",
                )
            )

    # 3. Segment-tail 1-3 word 2-gram repetition echo (F4)
    seg_end = 0
    while seg_end < n:
        seg_id = aligned_words[seg_end].segment_id
        seg_start = seg_end
        while seg_end < n and aligned_words[seg_end].segment_id == seg_id:
            seg_end += 1
        for tail_len in (3, 2, 1):
            t_start = seg_end - tail_len
            if t_start > seg_start and has_segment_tail_repetition_echo(aligned_words, t_start, seg_end):
                span = aligned_words[t_start:seg_end]
                anomalies.append(
                    StructuralAnomaly(
                        trigger_code="F4",
                        start_idx=t_start,
                        end_idx=seg_end,
                        start_ms=span[0].start_ms,
                        end_ms=span[-1].end_ms,
                        asr_word_ids=tuple(w.id for w in span),
                        whisper_text=" ".join(w.text for w in span),
                        reason="segment_tail_2gram_repetition_echo",
                    )
                )
                break

    return tuple(anomalies)


@dataclass(frozen=True)
class NoTranscriptDivergence:
    trigger_codes: tuple[str, ...]
    severity: str
    start_idx: int
    end_idx: int
    start_ms: int
    end_ms: int
    asr_word_ids: tuple[str, ...]
    whisper_text: str
    parakeet_text: str
    reason: str


def detect_no_transcript_divergences(
    aligned_words: Sequence[AlignedAsrWord],
    parakeet_tokens: Sequence[ArbiterToken],
    *,
    vad_regions: Sequence[VadRegion] = (),
) -> tuple[NoTranscriptDivergence, ...]:
    """Compare Whisper backbone vs Parakeet tokens in no-transcript mode using spoken-form normalization.

    Primary-ASR-Backbone rule: routine divergences stay Whisper; only high-risk divergences
    (multi-word insertion/deletion, F2 fact flips, proper-noun divergences, structural anomalies)
    are surfaced to the pre-chunking review gate.
    """
    anomalies = detect_no_transcript_anomalies(aligned_words, vad_regions)
    results: list[NoTranscriptDivergence] = []
    covered_asr_ids: set[str] = set()

    if aligned_words and parakeet_tokens:
        w_norms = [_norm_word(w.text) for w in aligned_words]
        p_norms = [_norm_word(t.text) for t in parakeet_tokens]
        matcher = SequenceMatcher(None, w_norms, p_norms, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                continue
            w_slice = aligned_words[i1:i2]
            p_slice = parakeet_tokens[j1:j2]
            w_surfaces = tuple(w.text for w in w_slice)
            p_surfaces = tuple(t.text for t in p_slice)
            if is_trivial_filler_or_function_diff(w_surfaces, p_surfaces):
                continue

            triggers: list[str] = []
            reasons: list[str] = []
            severity = "s1"

            is_flip, flip_reason = is_high_risk_fact_flip(w_surfaces, p_surfaces)
            if is_flip:
                triggers.append("F2")
                reasons.append(flip_reason)
                severity = "s0"

            w_content = count_content_words(w_surfaces)
            p_content = count_content_words(p_surfaces)
            if abs(w_content - p_content) >= 2 or (not w_slice and p_content >= 2) or (not p_slice and w_content >= 2):
                triggers.append("F1" if not w_slice else "F3")
                reasons.append(f"multi_word_divergence_w{w_content}_p{p_content}")
                if max(w_content, p_content) >= 3:
                    severity = "s0"

            # Proper noun divergence (capitalized mid-sentence content word mismatch)
            if w_slice and p_slice:
                has_cap_diff = any(
                    (w.text[0].isupper() and i1 + k > 0 and not aligned_words[i1 + k - 1].text.endswith((".", "?", "!")))
                    for k, w in enumerate(w_slice)
                    if w.text and w.text[0].isalpha()
                ) or any(
                    (t.text[0].isupper() and j1 + k > 0 and not parakeet_tokens[j1 + k - 1].text.endswith((".", "?", "!")))
                    for k, t in enumerate(p_slice)
                    if t.text and t.text[0].isalpha()
                )
                if has_cap_diff and w_content >= 1 and p_content >= 1 and "F3" not in triggers:
                    triggers.append("F3")
                    reasons.append("proper_noun_divergence_between_dual_asr")

            if not triggers:
                continue

            if w_slice:
                start_ms = w_slice[0].start_ms
                end_ms = w_slice[-1].end_ms
                asr_ids = tuple(w.id for w in w_slice)
            else:
                # Parakeet heard words Whisper missed: anchor on nearest Whisper neighbor ID
                anchor_idx = min(max(0, i1 - 1), len(aligned_words) - 1)
                start_ms = min(p_slice[0].start_ms, aligned_words[anchor_idx].end_ms)
                end_ms = max(p_slice[-1].end_ms, start_ms + 1)
                asr_ids = (aligned_words[anchor_idx].id,)
            covered_asr_ids.update(asr_ids)
            results.append(
                NoTranscriptDivergence(
                    trigger_codes=tuple(dict.fromkeys(triggers)),
                    severity=severity,
                    start_idx=i1,
                    end_idx=max(i2, i1 + 1) if i1 < len(aligned_words) else len(aligned_words),
                    start_ms=start_ms,
                    end_ms=end_ms,
                    asr_word_ids=asr_ids,
                    whisper_text=" ".join(w_surfaces),
                    parakeet_text=" ".join(p_surfaces),
                    reason="; ".join(reasons),
                )
            )

    for anomaly in anomalies:
        if set(anomaly.asr_word_ids) <= covered_asr_ids:
            continue
        p_overlap = tuple(
            t.text for t in parakeet_tokens
            if t.end_ms > anomaly.start_ms and t.start_ms < anomaly.end_ms
        )
        results.append(
            NoTranscriptDivergence(
                trigger_codes=(anomaly.trigger_code,),
                severity="s0" if anomaly.trigger_code == "F5" else "s1",
                start_idx=anomaly.start_idx,
                end_idx=anomaly.end_idx,
                start_ms=anomaly.start_ms,
                end_ms=anomaly.end_ms,
                asr_word_ids=anomaly.asr_word_ids,
                whisper_text=anomaly.whisper_text,
                parakeet_text=" ".join(p_overlap),
                reason=anomaly.reason,
            )
        )

    results.sort(key=lambda item: (item.start_ms, item.end_ms))
    return tuple(results)


@dataclass(frozen=True)
class ExpandedRealignWindow:
    left_absorbed_indices: tuple[int, ...]
    right_absorbed_indices: tuple[int, ...]
    outer_start_ms: int
    outer_end_ms: int


def expand_inflated_neighbors(
    aligned_words: Sequence[AlignedAsrWord],
    left_neighbor_idx: int | None,
    right_neighbor_idx: int | None,
    *,
    audio_duration_ms: int,
    inflated_duration_ms: int = 1_200,
    weak_score_threshold: float = 0.5,
    max_expand_each_side: int = 3,
) -> ExpandedRealignWindow:
    """Expand outward across inflated (>=1200ms) or weak (<0.5) neighbors to find reliable outer anchors.

    Solves the 0ms-gap trap (e.g. c2033 where an inflated neighbor word swallowed the dropped clause's time).
    """
    def _is_inflated_or_weak(word: AlignedAsrWord) -> bool:
        return (
            (word.end_ms - word.start_ms) >= inflated_duration_ms
            or word.alignment_score is None
            or word.alignment_score < weak_score_threshold
        )

    left_absorbed: list[int] = []
    cursor = left_neighbor_idx
    while cursor is not None and cursor >= 0 and len(left_absorbed) < max_expand_each_side:
        if _is_inflated_or_weak(aligned_words[cursor]):
            left_absorbed.append(cursor)
            cursor -= 1
        else:
            break
    left_absorbed.reverse()
    outer_left_idx = (left_absorbed[0] - 1) if left_absorbed else left_neighbor_idx
    outer_start_ms = aligned_words[outer_left_idx].end_ms if (outer_left_idx is not None and outer_left_idx >= 0) else 0

    right_absorbed: list[int] = []
    cursor = right_neighbor_idx
    while cursor is not None and cursor < len(aligned_words) and len(right_absorbed) < max_expand_each_side:
        if _is_inflated_or_weak(aligned_words[cursor]):
            right_absorbed.append(cursor)
            cursor += 1
        else:
            break
    outer_right_idx = (right_absorbed[-1] + 1) if right_absorbed else right_neighbor_idx
    outer_end_ms = (
        aligned_words[outer_right_idx].start_ms
        if (outer_right_idx is not None and outer_right_idx < len(aligned_words))
        else audio_duration_ms
    )

    if outer_end_ms <= outer_start_ms:
        outer_start_ms = aligned_words[left_neighbor_idx].start_ms if (left_neighbor_idx is not None and left_neighbor_idx >= 0) else 0
        outer_end_ms = aligned_words[right_neighbor_idx].end_ms if (right_neighbor_idx is not None and right_neighbor_idx < len(aligned_words)) else audio_duration_ms

    return ExpandedRealignWindow(
        left_absorbed_indices=tuple(left_absorbed),
        right_absorbed_indices=tuple(right_absorbed),
        outer_start_ms=max(0, outer_start_ms),
        outer_end_ms=min(audio_duration_ms, max(outer_start_ms + 1, outer_end_ms)),
    )


@dataclass(frozen=True)
class TimedSpanAllocation:
    text: str
    start_ms: int
    end_ms: int
    timing_source: TimingSource


def resolve_three_tier_word_timing(
    words_text: Sequence[str],
    *,
    bound_start_ms: int,
    bound_end_ms: int,
    audio_duration_ms: int,
    wav2vec_spans: Sequence[tuple[int, int]] | None = None,
    parakeet_tokens: Sequence[ArbiterToken] | None = None,
) -> tuple[TimedSpanAllocation, ...]:
    """Deterministic 3-tier timing fallback strictly guaranteeing prev.end_ms <= start_ms < end_ms <= bound_end_ms.

    Tier 1: Wav2Vec2 local forced alignment spans (if exact count, strictly monotonic, inside bounds).
    Tier 2: Parakeet TDT word timestamps (if exact count, strictly monotonic, inside bounds).
    Tier 3: Character-length proportional monotonic interpolation (TimingSource.INTERPOLATED).
    """
    texts = tuple(t for t in words_text if t.strip())
    if not texts:
        return ()
    start_bound = max(0, bound_start_ms)
    end_bound = min(audio_duration_ms, bound_end_ms)
    if end_bound - start_bound < len(texts):
        end_bound = min(audio_duration_ms, start_bound + len(texts))
        if end_bound - start_bound < len(texts):
            start_bound = max(0, end_bound - len(texts))

    def _valid_spans(spans: Sequence[tuple[int, int]]) -> bool:
        if len(spans) != len(texts):
            return False
        prev = start_bound
        for s, e in spans:
            if not (prev <= s < e <= end_bound):
                return False
            prev = e
        return True

    # Tier 1: Wav2Vec2 local forced alignment
    if wav2vec_spans is not None and _valid_spans(wav2vec_spans):
        return tuple(
            TimedSpanAllocation(text, s, e, TimingSource.ACOUSTIC_ALIGNMENT)
            for text, (s, e) in zip(texts, wav2vec_spans, strict=True)
        )

    # Tier 2: Parakeet TDT word-level timestamps
    if parakeet_tokens is not None and len(parakeet_tokens) == len(texts):
        p_spans = tuple((t.start_ms, t.end_ms) for t in parakeet_tokens)
        if _valid_spans(p_spans):
            return tuple(
                TimedSpanAllocation(text, s, e, TimingSource.ACOUSTIC_ALIGNMENT)
                for text, (s, e) in zip(texts, p_spans, strict=True)
            )

    # Tier 3: Character-proportional monotonic interpolation
    weights = [max(1, sum(ch.isalnum() for ch in t)) for t in texts]
    total_weight = sum(weights)
    total_ms = end_bound - start_bound
    allocations: list[TimedSpanAllocation] = []
    cursor = start_bound
    cum_weight = 0
    for idx, (text, weight) in enumerate(zip(texts, weights, strict=True)):
        remaining_words = len(texts) - idx - 1
        cum_weight += weight
        if idx + 1 == len(texts):
            word_end = end_bound
        else:
            proportional = start_bound + round(total_ms * cum_weight / total_weight)
            word_end = max(cursor + 1, min(proportional, end_bound - remaining_words))
        allocations.append(TimedSpanAllocation(text, cursor, word_end, TimingSource.INTERPOLATED))
        cursor = word_end
    return tuple(allocations)
