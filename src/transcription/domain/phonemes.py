"""Offline length-normalized phoneme proper-noun & acronym guardrail (ADR-0044)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
import re
from typing import Mapping


_LETTER_PHONEMES: Mapping[str, tuple[str, ...]] = {
    "a": ("EY",), "b": ("B", "IY"), "c": ("S", "IY"), "d": ("D", "IY"),
    "e": ("IY",), "f": ("EH", "F"), "g": ("JH", "IY"), "h": ("EY", "CH"),
    "i": ("AY",), "j": ("JH", "EY"), "k": ("K", "EY"), "l": ("EH", "L"),
    "m": ("EH", "M"), "n": ("EH", "N"), "o": ("OW",), "p": ("P", "IY"),
    "q": ("K", "Y", "UW"), "r": ("AA", "R"), "s": ("EH", "S"), "t": ("T", "IY"),
    "u": ("Y", "UW"), "v": ("V", "IY"), "w": ("D", "AH", "B", "AH", "L", "Y", "UW"),
    "x": ("EH", "K", "S"), "y": ("W", "AY"), "z": ("Z", "IY"),
}

# Common sentence-initial English words that are NOT proper nouns just because they start a sentence.
_COMMON_SENTENCE_INITIALS = frozenset({
    "a", "an", "the", "this", "that", "these", "those", "there", "here",
    "i", "we", "you", "he", "she", "it", "they", "my", "our", "your", "his", "her", "its", "their",
    "and", "but", "or", "so", "for", "nor", "yet", "because", "although", "though", "while", "when",
    "where", "if", "unless", "until", "since", "as", "after", "before", "then", "now", "well", "yes",
    "no", "not", "never", "maybe", "perhaps", "actually", "basically", "obviously", "certainly",
    "in", "on", "at", "by", "to", "from", "with", "about", "into", "over", "under", "of",
    "what", "who", "whom", "whose", "which", "why", "how", "is", "are", "was", "were", "be",
    "have", "has", "had", "do", "does", "did", "can", "could", "will", "would", "shall", "should",
    "may", "might", "must", "let", "look", "see", "think", "know", "just", "only", "even", "also",
    "some", "any", "all", "many", "much", "more", "most", "every", "each", "both", "one", "two",
    "three", "four", "five", "six", "seven", "eight", "nine", "ten", "first", "second", "third",
    "people", "things", "sometimes", "always", "often", "still", "again", "very", "really", "too",
    "yeah", "okay", "ok", "right", "sure", "thank", "thanks", "please", "sorry",
})

_PUNCT_STRIP = ".,!?;:\"'“”‘’()[]{}—–…"


@dataclass(frozen=True)
class PhonemeGuardrailDecision:
    eligible: bool
    action: str  # "none" | "preserve_official" | "escalate_review"
    normalized_distance: float | None
    is_oov: bool
    is_acronym: bool
    reason: str


@lru_cache(maxsize=1)
def _load_local_cmudict() -> Mapping[str, tuple[tuple[str, ...], ...]]:
    """Load local CMUdict if already installed offline; never trigger network downloads."""
    try:
        from nltk.corpus import cmudict

        raw = cmudict.dict()
        return {
            word.casefold(): tuple(
                tuple(re.sub(r"\d+$", "", p) for p in pron) for pron in prons
            )
            for word, prons in raw.items()
        }
    except Exception:
        return {}


def _strip_word(surface: str) -> str:
    return surface.strip(_PUNCT_STRIP)


def _alpha_only(surface: str) -> str:
    return re.sub(r"[^A-Za-z]", "", surface)


def _g2p_word(word: str) -> tuple[str, ...]:
    """Deterministic zero-dependency English grapheme-to-ARPAbet approximation."""
    w = re.sub(r"[^a-z]", "", word.casefold())
    if not w:
        return ()
    # Collapse simple double letters in spelling (e.g. GAAP -> gap, butter -> buter) except ee/oo.
    collapsed: list[str] = []
    for ch in w:
        if collapsed and collapsed[-1] == ch and ch not in {"e", "o"}:
            continue
        collapsed.append(ch)
    s = "".join(collapsed)

    phonemes: list[str] = []
    i = 0
    n = len(s)
    while i < n:
        rem = s[i:]
        # Common English multi-character suffixes/digraphs
        if rem.startswith(("tion", "sion")):
            phonemes.extend(("SH", "AH", "N"))
            i += 4
            continue
        if rem.startswith("ough"):
            phonemes.append("AO")
            i += 4
            continue
        if rem.startswith("igh"):
            phonemes.append("AY")
            i += 3
            continue
        if rem.startswith("tch"):
            phonemes.append("CH")
            i += 3
            continue
        if rem.startswith("sch"):
            phonemes.extend(("S", "K"))
            i += 3
            continue
        if rem.startswith(("ci", "ti")) and i + 2 < n and s[i + 2] in "aeiou":
            phonemes.append("SH")
            i += 2
            continue
        if rem.startswith("ph"):
            phonemes.append("F")
            i += 2
            continue
        if rem.startswith("sh"):
            phonemes.append("SH")
            i += 2
            continue
        if rem.startswith("ch"):
            phonemes.append("CH")
            i += 2
            continue
        if rem.startswith("th"):
            phonemes.append("TH")
            i += 2
            continue
        if rem.startswith("wh"):
            phonemes.append("W")
            i += 2
            continue
        if rem.startswith("ck"):
            phonemes.append("K")
            i += 2
            continue
        if rem.startswith("ng"):
            phonemes.append("NG")
            i += 2
            continue
        if rem.startswith("qu"):
            phonemes.extend(("K", "W"))
            i += 2
            continue
        if i == 0 and rem.startswith("kn"):
            phonemes.append("N")
            i += 2
            continue
        if i == 0 and rem.startswith("wr"):
            phonemes.append("R")
            i += 2
            continue
        if rem.startswith("gh"):
            if i == 0:
                phonemes.append("G")
            i += 2
            continue
        if rem.startswith(("ee", "ea", "ie", "ei")):
            phonemes.append("IY")
            i += 2
            continue
        if rem.startswith(("ai", "ay", "ey")):
            phonemes.append("EY")
            i += 2
            continue
        if rem.startswith(("au", "aw")):
            phonemes.append("AO")
            i += 2
            continue
        if rem.startswith(("ou", "ow")):
            phonemes.append("AW")
            i += 2
            continue
        if rem.startswith(("oi", "oy")):
            phonemes.append("OY")
            i += 2
            continue
        if rem.startswith(("oo", "ew", "eu")):
            phonemes.append("UW")
            i += 2
            continue
        if rem.startswith("oa"):
            phonemes.append("OW")
            i += 2
            continue

        ch = s[i]
        # Silent trailing 'e' on multi-letter words
        if ch == "e" and i == n - 1 and n > 2 and s[i - 1] not in "aeiou":
            i += 1
            continue
        if ch == "c":
            phonemes.append("S" if i + 1 < n and s[i + 1] in "eiy" else "K")
        elif ch == "g":
            phonemes.append("JH" if i + 1 < n and s[i + 1] in "eiy" else "G")
        elif ch == "x":
            phonemes.extend(("K", "S"))
        elif ch == "y":
            phonemes.append("Y" if i == 0 else "IY")
        elif ch == "a":
            phonemes.append("AE")
        elif ch == "e":
            phonemes.append("EH")
        elif ch == "i":
            phonemes.append("IH")
        elif ch == "o":
            phonemes.append("AA")
        elif ch == "u":
            phonemes.append("AH")
        else:
            mapping = {
                "b": "B", "d": "D", "f": "F", "h": "HH", "j": "JH", "k": "K",
                "l": "L", "m": "M", "n": "N", "p": "P", "q": "K", "r": "R",
                "s": "S", "t": "T", "v": "V", "w": "W", "z": "Z",
            }
            if ch in mapping:
                phonemes.append(mapping[ch])
        i += 1
    return tuple(phonemes)


def word_phoneme_variants(surface: str, *, include_letter_by_letter: bool = False) -> tuple[tuple[str, ...], ...]:
    """Return candidate ARPAbet phoneme sequences for one English surface token."""
    clean = _strip_word(surface)
    alpha = _alpha_only(clean)
    if not alpha:
        return ()
    variants: list[tuple[str, ...]] = []
    cmudict_map = _load_local_cmudict()
    key = alpha.casefold()
    if key in cmudict_map:
        variants.extend(cmudict_map[key])
    # Also evaluate possessive base if ending in 's
    if clean.casefold().endswith(("'s", "’s")):
        base = _alpha_only(clean[:-2]).casefold()
        if base in cmudict_map:
            for pron in cmudict_map[base]:
                variants.append((*pron, "Z"))
        else:
            base_g2p = _g2p_word(base)
            if base_g2p:
                variants.append((*base_g2p, "Z"))
    g2p = _g2p_word(alpha)
    if g2p:
        variants.append(g2p)
    if include_letter_by_letter and 2 <= len(alpha) <= 6:
        spelled: list[str] = []
        for ch in key:
            spelled.extend(_LETTER_PHONEMES.get(ch, ()))
        if spelled:
            variants.append(tuple(spelled))
    # Single-letter initials / filings (e.g. "G.", "J.", "Q,") carry English letter pronunciation.
    if len(alpha) == 1 and (alpha.isupper() or surface.rstrip().endswith(".")):
        letter_ph = _LETTER_PHONEMES.get(key)
        if letter_ph:
            variants.append(letter_ph)
    return tuple(dict.fromkeys(variants))


def phoneme_edit_distance(left: tuple[str, ...], right: tuple[str, ...]) -> int:
    """Optimal string alignment (Damerau-Levenshtein) edit distance on phoneme sequences."""
    if left == right:
        return 0
    if not left:
        return len(right)
    if not right:
        return len(left)
    m, n = len(left), len(right)
    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m + 1):
        dp[i][0] = i
    for j in range(n + 1):
        dp[0][j] = j
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            cost = 0 if left[i - 1] == right[j - 1] else 1
            best = min(dp[i - 1][j] + 1, dp[i][j - 1] + 1, dp[i - 1][j - 1] + cost)
            if (
                i > 1
                and j > 1
                and left[i - 1] == right[j - 2]
                and left[i - 2] == right[j - 1]
            ):
                best = min(best, dp[i - 2][j - 2] + 1)
            dp[i][j] = best
    return dp[m][n]


def normalized_span_phoneme_distance(
    official_surfaces: Sequence[str],
    asr_surfaces: Sequence[str],
) -> float | None:
    """Return min length-normalized Damerau-Levenshtein distance across concatenated token phonemes."""
    def _concat_variants(surfaces: Sequence[str]) -> list[tuple[str, ...]]:
        per_tok = [
            word_phoneme_variants(s, include_letter_by_letter=is_all_caps_acronym(s))
            for s in surfaces
        ]
        per_tok = [v for v in per_tok if v]
        if not per_tok:
            return []
        acc: list[tuple[str, ...]] = [()]
        for vs in per_tok:
            nxt: list[tuple[str, ...]] = []
            for prefix in acc[:8]:
                for v in vs[:2]:
                    nxt.append(prefix + v)
            acc = nxt
        return acc

    off_vs = _concat_variants(official_surfaces)
    asr_vs = _concat_variants(asr_surfaces)
    if not off_vs or not asr_vs:
        return None
    best = float("inf")
    for a in off_vs:
        for b in asr_vs:
            denom = max(len(a), len(b))
            if denom == 0:
                continue
            dist = phoneme_edit_distance(a, b) / denom
            if dist < best:
                best = dist
    return None if best == float("inf") else round(best, 4)


def normalized_phoneme_distance(
    official_surface: str,
    asr_surface: str,
    *,
    is_acronym: bool = False,
) -> float | None:
    """Return min length-normalized edit distance: dist / max(len_a, len_b)."""
    off_variants = word_phoneme_variants(official_surface, include_letter_by_letter=is_acronym)
    asr_variants = word_phoneme_variants(asr_surface, include_letter_by_letter=is_acronym)
    if not off_variants or not asr_variants:
        return None
    best = float("inf")
    for a in off_variants:
        for b in asr_variants:
            denom = max(len(a), len(b))
            if denom == 0:
                continue
            dist = phoneme_edit_distance(a, b) / denom
            if dist < best:
                best = dist
    return None if best == float("inf") else round(best, 4)


def is_all_caps_acronym(surface: str) -> bool:
    clean = _strip_word(surface)
    alpha = _alpha_only(clean)
    return len(alpha) >= 2 and alpha.isupper()


def is_proper_noun_candidate(surface: str, *, sentence_initial: bool = False) -> bool:
    """Strictly restrict protection to capitalized proper nouns and all-caps acronyms (never lowercase words)."""
    clean = _strip_word(surface)
    alpha = _alpha_only(clean)
    if not alpha or any(ch.isdigit() for ch in clean):
        return False
    if is_all_caps_acronym(clean):
        return True
    if not alpha[0].isupper():
        return False
    # CamelCase / internal uppercase (e.g. PacifiCorp, McKinsey) is always a proper noun.
    if any(ch.isupper() for ch in alpha[1:]):
        return True
    # Contractions like I'm, I've, They've, We're, Don't, It's are never proper nouns!
    norm_clean = clean.replace("’", "'").casefold()
    if "'" in norm_clean:
        stem, suffix = norm_clean.split("'", 1)
        if stem == "i" and suffix in {"m", "ve", "ll", "d"}:
            return False
        if sentence_initial and (
            stem in _COMMON_SENTENCE_INITIALS
            or suffix in {"m", "re", "ve", "ll", "d", "t", "s"}
        ):
            return False
    if sentence_initial and alpha.casefold() in _COMMON_SENTENCE_INITIALS:
        return False
    return True


def is_oov_in_dictionary(surface: str) -> bool:
    """Return True if the surface token has no verified offline CMUdict entry."""
    alpha = _alpha_only(_strip_word(surface))
    if not alpha:
        return False
    if any(ch.isupper() for ch in alpha[1:]) and not alpha.isupper():
        return True  # CamelCase proper noun (e.g. PacifiCorp)
    cmudict_map = _load_local_cmudict()
    if cmudict_map:
        return alpha.casefold() not in cmudict_map
    # Without CMUdict installed, non-common capitalized proper nouns lack verified dictionary phonology.
    return alpha.casefold() not in _COMMON_SENTENCE_INITIALS


def evaluate_proper_noun_phoneme_guardrail(
    official_surface: str,
    asr_surface: str,
    *,
    sentence_initial: bool = False,
    threshold: float = 0.35,
    oov_max_distance: float = 0.65,
) -> PhonemeGuardrailDecision:
    """Apply ADR-0044 proper-noun & acronym default-to-official guardrail (with official transcript).

    Rules:
    - Lowercase common words, numbers, and negations are NEVER protected (eligible=False).
    - All-caps acronyms evaluate both letter-by-letter and spelled-out readings (e.g. GAAP <-> gap).
    - Exact / near-homophone (normalized distance <= 0.35) on eligible proper noun/acronym -> preserve_official.
    - OOV proper noun/acronym (e.g. Jaksich, Fauci, Marmon, PacifiCorp, Guyman) with non-wildly-divergent
      phonology (acronym or distance is None or distance <= 0.65) -> preserve_official (auto-adopt official
      spelling without spamming human review queue).
    - Only wildly divergent phonology (distance > 0.65, non-acronym) escalates to human review as a safety
      valve against genuine transcript wrong-person or alignment drift.
    """
    acronym = is_all_caps_acronym(official_surface)
    eligible = is_proper_noun_candidate(official_surface, sentence_initial=sentence_initial)
    if not eligible:
        return PhonemeGuardrailDecision(
            eligible=False,
            action="none",
            normalized_distance=None,
            is_oov=False,
            is_acronym=False,
            reason="not_proper_noun_or_acronym",
        )

    oov = is_oov_in_dictionary(official_surface)
    dist = normalized_phoneme_distance(official_surface, asr_surface, is_acronym=acronym)

    if dist is not None and dist == 0.0:
        return PhonemeGuardrailDecision(
            eligible=True,
            action="preserve_official",
            normalized_distance=0.0,
            is_oov=oov,
            is_acronym=acronym,
            reason="exact_phoneme_homophone_proper_noun_or_acronym",
        )
    if dist is not None and dist <= threshold:
        return PhonemeGuardrailDecision(
            eligible=True,
            action="preserve_official",
            normalized_distance=dist,
            is_oov=oov,
            is_acronym=acronym,
            reason="near_homophone_proper_noun_adopt_official",
        )
    if oov and (acronym or dist is None or dist <= oov_max_distance):
        return PhonemeGuardrailDecision(
            eligible=True,
            action="preserve_official",
            normalized_distance=dist,
            is_oov=True,
            is_acronym=acronym,
            reason="oov_proper_noun_adopt_official",
        )
    if oov:
        return PhonemeGuardrailDecision(
            eligible=True,
            action="escalate_review",
            normalized_distance=dist,
            is_oov=True,
            is_acronym=acronym,
            reason="divergent_proper_noun_escalate_review",
        )
    return PhonemeGuardrailDecision(
        eligible=True,
        action="none",
        normalized_distance=dist,
        is_oov=False,
        is_acronym=acronym,
        reason="distinct_phonology_in_dictionary",
    )
