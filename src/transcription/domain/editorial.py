"""Universal editorial annotation projection after completed fusion (ADR-0044)."""

from dataclasses import dataclass, replace
from typing import Sequence

from archive_core.interfaces import EditorialBreakDTO, TextSource, TimedWordDTO

from .alignment import AlignedAsrWord
from .fusion import ExcludedOfficialTokens, OfficialTranscriptToken


EDITORIAL_POLICY_VERSION = "editorial-break.v2"
LEGACY_CNBC_EDITORIAL_POLICY_VERSION = "cnbc-editorial-break.v1"

_EXISTING_END_PUNCT = (".", "?", "!", ",", ";", ":")
_TERMINAL_PUNCT = (".", "?", "!")


@dataclass(frozen=True)
class EditorialPunctuationRestoration:
    word_id: str
    asr_word_id: str
    before_text: str
    after_text: str
    restored_punctuation: str
    reason: str


def _first_alpha_is_upper(text: str) -> bool:
    for ch in text:
        if ch.isalpha():
            return ch.isupper()
    return False


def _extract_asr_trailing_punct(text: str) -> str:
    stripped = text.rstrip("\"'”’)]}")
    if stripped.endswith("..."):
        return ""
    if stripped and stripped[-1] in (*_TERMINAL_PUNCT, ","):
        return stripped[-1]
    return ""


def separate_editorial_breaks(
    words: Sequence[TimedWordDTO],
    official_tokens: Sequence[OfficialTranscriptToken],
    *,
    source: str,
    aligned_words: Sequence[AlignedAsrWord] = (),
    excluded_official: Sequence[ExcludedOfficialTokens] = (),
    policy_version: str = EDITORIAL_POLICY_VERSION,
    restorations_out: list[EditorialPunctuationRestoration] | None = None,
) -> tuple[tuple[TimedWordDTO, ...], tuple[EditorialBreakDTO, ...]]:
    """Remove only retained, officially sourced U+2014; restore ASR punctuation evidence; never change timing."""
    if not isinstance(source, str) or not source.strip():
        return tuple(words), ()
    if policy_version == LEGACY_CNBC_EDITORIAL_POLICY_VERSION and source != "cnbc":
        return tuple(words), ()

    token_map = {token.id: token for token in official_tokens}
    asr_map = {word.id: word for word in aligned_words}
    word_list = tuple(words)
    projected: list[TimedWordDTO] = []
    annotations: list[EditorialBreakDTO] = []

    # Map excluded official tokens containing em-dash to the last surviving word anchored before them.
    excluded_emdash_after_asr: dict[str, list[tuple[str, ...]]] = {}
    if excluded_official and policy_version == EDITORIAL_POLICY_VERSION:
        for excl in excluded_official:
            emdash_ids = tuple(
                tid for tid in excl.official_token_ids
                if tid in token_map and "—" in token_map[tid].text
            )
            if emdash_ids and excl.left_anchor_id:
                excluded_emdash_after_asr.setdefault(excl.left_anchor_id, []).append(emdash_ids)

    for idx, word in enumerate(word_list):
        evidence = tuple(
            token_id for token_id in word.official_token_ids
            if token_id in token_map and "—" in token_map[token_id].text
        )
        updated_word = word
        if "—" in word.text and evidence and word.text_source is TextSource.OFFICIAL_TRANSCRIPT:
            # A discrepancy is not permission to remove an unproven ASR symbol.
            count = sum(token_map[token_id].text.count("—") for token_id in evidence)
            if word.text.count("—") > count:
                raise ValueError("retained editorial symbols exceed official provenance")
            for _ in range(word.text.count("—")):
                annotations.append(
                    EditorialBreakDTO(
                        f"e{len(annotations) + 1}",
                        word.id,
                        evidence,
                        source=source,
                        policy_version=policy_version,
                    )
                )
            stripped_text = word.text.replace("—", "")
            restored_text = stripped_text
            if (
                policy_version == EDITORIAL_POLICY_VERSION
                and stripped_text
                and not stripped_text.rstrip("\"'”’)]}").endswith(_EXISTING_END_PUNCT)
                and word.asr_word_ids
                and asr_map
            ):
                last_asr_id = word.asr_word_ids[-1]
                asr_word = asr_map.get(last_asr_id)
                if asr_word is not None:
                    asr_punct = _extract_asr_trailing_punct(asr_word.text)
                    next_word = word_list[idx + 1] if idx + 1 < len(word_list) else None
                    pause_ms = (next_word.start_ms - word.end_ms) if next_word is not None else 1_000
                    next_upper = _first_alpha_is_upper(next_word.text) if next_word is not None else True
                    chosen_punct = ""
                    reason = ""
                    if asr_punct in _TERMINAL_PUNCT:
                        if next_word is None or next_upper or pause_ms >= 250:
                            chosen_punct = asr_punct
                            reason = "asr_terminal_punctuation_with_case_or_pause_evidence"
                        elif pause_ms >= 150:
                            chosen_punct = ","
                            reason = "asr_terminal_punctuation_downgraded_to_comma_mid_sentence"
                    elif asr_punct == ",":
                        chosen_punct = ","
                        reason = "asr_comma_preserved_across_editorial_em_dash"
                    if chosen_punct:
                        restored_text = stripped_text + chosen_punct
                        if restorations_out is not None:
                            restorations_out.append(
                                EditorialPunctuationRestoration(
                                    word_id=word.id,
                                    asr_word_id=last_asr_id,
                                    before_text=word.text,
                                    after_text=restored_text,
                                    restored_punctuation=chosen_punct,
                                    reason=reason,
                                )
                            )
            updated_word = replace(word, text=restored_text)
        projected.append(updated_word)

        # Attach any editorial breaks migrated from excluded official tokens immediately following this word.
        if excluded_emdash_after_asr and word.asr_word_ids:
            last_asr = word.asr_word_ids[-1]
            migrated_groups = excluded_emdash_after_asr.pop(last_asr, ())
            for emdash_ids in migrated_groups:
                annotations.append(
                    EditorialBreakDTO(
                        f"e{len(annotations) + 1}",
                        word.id,
                        emdash_ids,
                        source=source,
                        policy_version=EDITORIAL_POLICY_VERSION,
                        migrated_from_excluded=True,
                    )
                )

    return tuple(projected), tuple(annotations)
