"""Application helper for applying human pre-chunking review decisions with inflated-neighbor re-alignment (ADR-0044)."""

from __future__ import annotations

from dataclasses import replace
from typing import Sequence

from archive_core.interfaces import (
    FusionReviewDecisionDTO,
    FusionReviewDecisionsDTO,
    FusionReviewItemDTO,
    FusionReviewPacketDTO,
    MatchType,
    TextSource,
    TimedWordDTO,
    TimingSource,
)
from transcription.domain import (
    AlignedAsrWord,
    OfficialAlignmentConfig,
    OfficialTranscriptToken,
    tokenize_surface_text,
)
from transcription.domain.arbiter import (
    expand_inflated_neighbors,
    resolve_three_tier_word_timing,
)
from transcription.domain.fusion import ExcludedAsrWord, ExcludedOfficialTokens

from .ports import OfficialTranscriptAligner


def _span_key(asr_ids: Sequence[str], official_ids: Sequence[str], start_ms: int, end_ms: int) -> str:
    left = ",".join(asr_ids) if asr_ids else "none"
    right = ",".join(official_ids) if official_ids else "none"
    return f"asr:{left}|off:{right}|{start_ms}-{end_ms}"


def build_span_key(
    asr_word_ids: Sequence[str],
    official_token_ids: Sequence[str],
    start_ms: int,
    end_ms: int,
) -> str:
    return _span_key(asr_word_ids, official_token_ids, start_ms, end_ms)


def apply_fusion_review_decisions(
    words: Sequence[TimedWordDTO],
    *,
    aligned_words: Sequence[AlignedAsrWord],
    official_tokens: Sequence[OfficialTranscriptToken],
    excluded_official: Sequence[ExcludedOfficialTokens],
    excluded_asr: Sequence[ExcludedAsrWord],
    packet: FusionReviewPacketDTO,
    decisions: FusionReviewDecisionsDTO,
    audio_path: str,
    audio_duration_ms: int,
    official_aligner: OfficialTranscriptAligner | None = None,
    official_alignment_config: OfficialAlignmentConfig | None = None,
) -> tuple[
    tuple[TimedWordDTO, ...],
    tuple[ExcludedOfficialTokens, ...],
    tuple[ExcludedAsrWord, ...],
    tuple[tuple[FusionReviewItemDTO, FusionReviewDecisionDTO], ...],
]:
    """Apply human pre-chunking decisions using immutable anchors and 3-tier monotonic timing."""
    decision_by_id = decisions.decision_by_item_id()
    if not decision_by_id:
        return tuple(words), tuple(excluded_official), tuple(excluded_asr), ()

    aligned_by_id = {w.id: (idx, w) for idx, w in enumerate(aligned_words)}
    official_by_id = {t.id: t for t in official_tokens}
    current_words = list(words)
    current_excl_off = list(excluded_official)
    current_excl_asr = list(excluded_asr)
    applied: list[tuple[FusionReviewItemDTO, FusionReviewDecisionDTO]] = []

    for item in packet.items:
        decision = decision_by_id.get(item.item_id)
        if decision is None or decision.action in {"keep_default", "confirm_drop"}:
            if decision is not None and decision.action == "confirm_drop":
                applied.append((item, decision))
            continue

        target_asr_set = set(item.asr_word_ids)
        target_off_set = set(item.official_token_ids)

        # Locate affected word indices in current_words via immutable source IDs
        matched_indices = [
            idx for idx, w in enumerate(current_words)
            if (target_asr_set and set(w.asr_word_ids) & target_asr_set)
            or (target_off_set and set(w.official_token_ids) & target_off_set)
        ]

        if decision.action == "delete_asr":
            if matched_indices:
                first_i, last_i = matched_indices[0], matched_indices[-1] + 1
                removed = current_words[first_i:last_i]
                for rw in removed:
                    for aid in rw.asr_word_ids:
                        if aid in aligned_by_id and not any(e.asr_word_id == aid for e in current_excl_asr):
                            _, aw = aligned_by_id[aid]
                            current_excl_asr.append(
                                ExcludedAsrWord(aid, aw.start_ms, aw.end_ms, "human_review_deleted_asr")
                            )
                del current_words[first_i:last_i]
                applied.append((item, decision))
            continue

        # Determine replacement text & provenance
        if decision.action == "adopt_official":
            target_tokens = tuple(official_by_id[tid] for tid in item.official_token_ids if tid in official_by_id)
            replacement_texts = tuple(t.text for t in target_tokens) if target_tokens else tokenize_surface_text(item.official_text)
            text_source = TextSource.OFFICIAL_TRANSCRIPT
        elif decision.action == "adopt_whisper":
            replacement_texts = tokenize_surface_text(item.whisper_text) if item.whisper_text.strip() else ()
            text_source = TextSource.ASR
        elif decision.action == "adopt_parakeet":
            text = (item.parakeet_text or "").strip()
            replacement_texts = tokenize_surface_text(text) if text else ()
            text_source = TextSource.HUMAN_VERIFIED
        elif decision.action == "custom_text":
            replacement_texts = tokenize_surface_text(decision.custom_text or "")
            text_source = TextSource.HUMAN_VERIFIED
        else:
            continue

        if not replacement_texts:
            continue

        # Find insertion position and surrounding bounds (with inflated-neighbor expansion if needed)
        if matched_indices:
            insert_start = matched_indices[0]
            insert_end = matched_indices[-1] + 1
            bound_start = current_words[insert_start - 1].end_ms if insert_start > 0 else 0
            bound_end = current_words[insert_end].start_ms if insert_end < len(current_words) else audio_duration_ms
            consumed_asr_ids = tuple(
                aid for w in current_words[insert_start:insert_end] for aid in w.asr_word_ids
            )
            consumed_off_ids = tuple(
                tid for w in current_words[insert_start:insert_end] for tid in w.official_token_ids
            )
        else:
            # Pure official-only recovery (was previously excluded): locate insertion point by timestamp
            insert_start = 0
            while insert_start < len(current_words) and current_words[insert_start].end_ms <= item.start_ms:
                insert_start += 1
            insert_end = insert_start
            bound_start = current_words[insert_start - 1].end_ms if insert_start > 0 else 0
            bound_end = current_words[insert_end].start_ms if insert_end < len(current_words) else audio_duration_ms
            consumed_asr_ids = ()
            consumed_off_ids = ()

            # Expand across inflated neighbor if gap is insufficient (< 80ms per word)
            if bound_end - bound_start < max(200, len(replacement_texts) * 80):
                left_idx = insert_start - 1 if insert_start > 0 else None
                right_idx = insert_end if insert_end < len(current_words) else None
                left_aw_idx = aligned_by_id[current_words[left_idx].asr_word_ids[-1]][0] if (left_idx is not None and current_words[left_idx].asr_word_ids) else None
                right_aw_idx = aligned_by_id[current_words[right_idx].asr_word_ids[0]][0] if (right_idx is not None and current_words[right_idx].asr_word_ids) else None
                expanded = expand_inflated_neighbors(
                    aligned_words,
                    left_aw_idx,
                    right_aw_idx,
                    audio_duration_ms=audio_duration_ms,
                )
                if expanded.left_absorbed_indices and left_idx is not None:
                    left_word = current_words[left_idx]
                    replacement_texts = (left_word.text, *replacement_texts)
                    consumed_asr_ids = (*left_word.asr_word_ids, *consumed_asr_ids)
                    consumed_off_ids = (*left_word.official_token_ids, *consumed_off_ids)
                    insert_start = left_idx
                    bound_start = current_words[insert_start - 1].end_ms if insert_start > 0 else 0
                if expanded.right_absorbed_indices and right_idx is not None:
                    right_word = current_words[right_idx]
                    replacement_texts = (*replacement_texts, right_word.text)
                    consumed_asr_ids = (*consumed_asr_ids, *right_word.asr_word_ids)
                    consumed_off_ids = (*consumed_off_ids, *right_word.official_token_ids)
                    insert_end = right_idx + 1
                    bound_end = current_words[insert_end].start_ms if insert_end < len(current_words) else audio_duration_ms

        # Attempt Tier-1 Wav2Vec2 forced alignment on the replacement window if official tokens match
        wav2vec_spans: tuple[tuple[int, int], ...] | None = None
        if (
            official_aligner is not None
            and official_alignment_config is not None
            and bound_end > bound_start
            and decision.action == "adopt_official"
            and len(item.official_token_ids) == len(replacement_texts)
            and all(tid in official_by_id for tid in item.official_token_ids)
        ):
            try:
                toks = tuple(official_by_id[tid] for tid in item.official_token_ids)
                cands = official_aligner.align_official_window(
                    audio_path, toks, bound_start, bound_end, official_alignment_config
                )
                if len(cands) == len(toks):
                    wav2vec_spans = tuple((c.start_ms, c.end_ms) for c in cands)
            except Exception:
                wav2vec_spans = None

        allocated = resolve_three_tier_word_timing(
            replacement_texts,
            bound_start_ms=bound_start,
            bound_end_ms=bound_end,
            audio_duration_ms=audio_duration_ms,
            wav2vec_spans=wav2vec_spans,
        )

        # Build replacement TimedWordDTOs preserving ASR/official provenance cleanly
        all_asr_ids = consumed_asr_ids or item.asr_word_ids
        all_off_ids = consumed_off_ids
        if decision.action == "adopt_official" or not (all_asr_ids or all_off_ids):
            all_off_ids = tuple(dict.fromkeys((*consumed_off_ids, *item.official_token_ids)))
        new_words: list[TimedWordDTO] = []
        for k, alloc in enumerate(allocated):
            w_asr = (all_asr_ids[k],) if k < len(all_asr_ids) else ()
            if k == len(allocated) - 1 and len(all_asr_ids) > len(allocated):
                w_asr = all_asr_ids[k:]
            w_off = (all_off_ids[k],) if k < len(all_off_ids) else ()
            if k == len(allocated) - 1 and len(all_off_ids) > len(allocated):
                w_off = all_off_ids[k:]
            if not w_asr and not w_off:
                # Keep words that share the last available anchor in one timed span.
                previous = new_words[-1]
                new_words[-1] = replace(previous, text=f"{previous.text} {alloc.text}", end_ms=alloc.end_ms,
                                        timing_source=TimingSource.INTERPOLATED)
                continue
            if w_asr and w_off:
                mtype = MatchType.SUBSTITUTION
            elif w_off:
                mtype = MatchType.OFFICIAL_ONLY
            else:
                mtype = MatchType.ASR_ONLY
            new_words.append(
                TimedWordDTO(
                    id="w1",  # Reindexed below
                    text=alloc.text,
                    start_ms=alloc.start_ms,
                    end_ms=alloc.end_ms,
                    asr_word_ids=w_asr,
                    official_token_ids=w_off,
                    match_type=mtype,
                    text_source=text_source,
                    timing_source=alloc.timing_source,
                )
            )

        current_words[insert_start:insert_end] = new_words

        if all_off_ids:
            published_off_ids = set(all_off_ids)
            updated_excl: list[ExcludedOfficialTokens] = []
            for excl in current_excl_off:
                remaining_ids = tuple(tid for tid in excl.official_token_ids if tid not in published_off_ids)
                if remaining_ids:
                    updated_excl.append(replace(excl, official_token_ids=remaining_ids))
            current_excl_off = updated_excl

        applied.append((item, decision))

    # Re-index w1..wN monotonically
    reindexed = tuple(
        replace(w, id=f"w{pos}") for pos, w in enumerate(current_words, start=1)
    )
    current_excl_asr.sort(key=lambda e: int(e.asr_word_id[2:]))
    return reindexed, tuple(current_excl_off), tuple(current_excl_asr), tuple(applied)
