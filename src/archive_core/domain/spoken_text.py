"""Shared lexical rules for spoken word surfaces."""

import re


DEFAULT_ENGLISH_ABBREVIATIONS = (
    "co.",
    "corp.",
    "dr.",
    "e.g.",
    "etc.",
    "i.e.",
    "inc.",
    "jr.",
    "mr.",
    "mrs.",
    "ms.",
    "prof.",
    "sr.",
    "st.",
    "vs.",
)
COHESIVE_PREFIX_ABBREVIATIONS = frozenset({
    "adm.",
    "apr.",
    "aug.",
    "capt.",
    "cmdr.",
    "col.",
    "dec.",
    "dr.",
    "feb.",
    "fig.",
    "ft.",
    "gen.",
    "gov.",
    "hon.",
    "jan.",
    "jul.",
    "jun.",
    "lt.",
    "maj.",
    "mar.",
    "mr.",
    "mrs.",
    "ms.",
    "mt.",
    "mx.",
    "no.",
    "nov.",
    "oct.",
    "pres.",
    "prof.",
    "rep.",
    "rev.",
    "sen.",
    "sep.",
    "sept.",
    "sgt.",
    "st.",
    "vol.",
})
_CONTEXTUAL_POST_ABBREVIATIONS = frozenset({
    "co.",
    "corp.",
    "etc.",
    "inc.",
    "jr.",
    "ltd.",
    "sr.",
})
_OTHER_NON_TERMINAL_ABBREVIATIONS = frozenset({
    "bros.",
    "cf.",
    "ch.",
    "dept.",
    "e.g.",
    "est.",
    "i.e.",
    "pp.",
    "pt.",
    "sec.",
    "v.",
    "vs.",
})
NON_TERMINAL_ABBREVIATIONS = (
    frozenset(DEFAULT_ENGLISH_ABBREVIATIONS)
    | COHESIVE_PREFIX_ABBREVIATIONS
    | _CONTEXTUAL_POST_ABBREVIATIONS
    | _OTHER_NON_TERMINAL_ABBREVIATIONS
)

_OPENING_PUNCTUATION = "\"'\u201c\u2018([{"
_CLOSING_PUNCTUATION = "\"'\u201d\u2019)]}"
_DOMAIN_SUFFIXES = frozenset({"com", "edu", "gov", "int", "mil", "net", "org"})
RENDER_DOMAIN_SUFFIXES = _DOMAIN_SUFFIXES | frozenset({
    "ai", "au", "biz", "ca", "cn", "co", "de", "dev", "eu",
    "fr", "hk", "info", "io", "jp", "sg", "tv", "tw", "uk", "xyz",
})
_INITIAL_RE = re.compile(r"^[A-Za-z]\.$")
_MULTI_DOT_ABBREVIATION_RE = re.compile(r"^(?:[A-Za-z]{1,4}\.){2,}$")
_UNSIGNED_NUMBER_PATTERN = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
NUMBER_PATTERN = rf"[-−]?{_UNSIGNED_NUMBER_PATTERN}"
CURRENCY_NUMBER_PATTERN = rf"(?:[-−][$£€]|[$£€][-−]?){_UNSIGNED_NUMBER_PATTERN}"
NUMBER_MAGNITUDES = ("trillion", "billion", "million", "thousand")
ENGLISH_NUMERIC_UNITS = frozenset(NUMBER_MAGNITUDES) | frozenset({
    "hundred",
    "percent", "bps",
    "dollar", "dollars", "cent", "cents", "euro", "euros", "pound", "pounds", "yen", "yuan",
    "second", "seconds", "minute", "minutes", "hour", "hours",
    "day", "days", "week", "weeks", "month", "months", "year", "years", "decade", "decades",
    "km", "m", "cm", "mm", "kg", "g", "mg", "lb", "lbs", "oz", "ml", "ft", "mi", "mph",
    "gb", "mb", "tb", "ghz", "mhz", "kw", "mw",
})
_NUMBER_WITH_OPTIONAL_CURRENCY_RE = re.compile(rf"(?:{NUMBER_PATTERN}|{CURRENCY_NUMBER_PATTERN})")


def word_lexical_surface(text: str) -> str:
    """Strip whitespace and surrounding quote or bracket characters."""
    return text.strip().lstrip(_OPENING_PUNCTUATION).rstrip(_CLOSING_PUNCTUATION)


def is_english_initial(surface: str) -> bool:
    """Recognize an ASCII letter followed by a period in a lexical surface."""
    return _INITIAL_RE.fullmatch(surface) is not None


def is_split_domain(
    left_word: str,
    right_word: str,
    *,
    abbreviations: tuple[str, ...] = DEFAULT_ENGLISH_ABBREVIATIONS,
    domain_suffixes: frozenset[str] = _DOMAIN_SUFFIXES,
) -> bool:
    """Recognize a domain split between its dot and a supported suffix."""
    left = word_lexical_surface(left_word)
    return (
        left.endswith(".")
        and left[:-1].replace("-", "").isalnum()
        and left.lower() not in abbreviations
        and not is_english_initial(left)
        and word_lexical_surface(right_word).rstrip(".,;:?!") in domain_suffixes
    )


def is_adjacent_number_magnitude(left_word: str, right_word: str) -> bool:
    """Recognize an uninterrupted digit-and-magnitude pair, including currency numbers."""
    return (
        _NUMBER_WITH_OPTIONAL_CURRENCY_RE.fullmatch(left_word) is not None
        and right_word.rstrip(".,!?;:\"'”’)]}—–…").casefold() in NUMBER_MAGNITUDES
    )


def is_adjacent_english_number_unit(left_word: str, right_word: str) -> bool:
    """Recognize an uninterrupted Arabic/currency number and a following English magnitude or unit."""
    return (
        _NUMBER_WITH_OPTIONAL_CURRENCY_RE.fullmatch(left_word) is not None
        and right_word.rstrip(".,!?;:\"'”’)]}—–…").casefold() in ENGLISH_NUMERIC_UNITS
    )


def is_cohesive_dot_pair(
    left_word: str,
    right_word: str,
    *,
    previous_word: str | None = None,
    domain_suffixes: frozenset[str] = _DOMAIN_SUFFIXES,
) -> bool:
    """Recognize a period-terminated token that binds tightly to the following token."""
    left = word_lexical_surface(left_word)
    right = word_lexical_surface(right_word)
    if not left or not right or not left.endswith(".") or left.endswith("..."):
        return False
    if is_split_domain(left_word, right_word, domain_suffixes=domain_suffixes):
        return True
    if left.lower() in COHESIVE_PREFIX_ABBREVIATIONS:
        return True
    if is_english_initial(left):
        if is_english_initial(right.rstrip(",;:?!")):
            return True
        prev_is_initial = (
            previous_word is not None
            and is_english_initial(word_lexical_surface(previous_word))
        )
        if left[0].isupper() and right[0].isupper() and not prev_is_initial:
            return True
    return False


def is_non_terminal_period(
    left_word: str,
    right_word: str | None = None,
    *,
    domain_suffixes: frozenset[str] = _DOMAIN_SUFFIXES,
) -> bool:
    """Return whether a trailing period on left_word is not a sentence terminator."""
    left = word_lexical_surface(left_word)
    if not left.endswith("."):
        return False
    if left.endswith("..."):
        return True
    right = word_lexical_surface(right_word) if right_word else ""
    lowered = left.lower()
    if lowered in _CONTEXTUAL_POST_ABBREVIATIONS:
        return bool(right) and not right[0].isupper()
    if lowered in NON_TERMINAL_ABBREVIATIONS:
        return True
    if _MULTI_DOT_ABBREVIATION_RE.fullmatch(left) is not None:
        return True
    if right:
        if is_english_initial(left):
            return True
        if is_split_domain(left_word, right_word or "", domain_suffixes=domain_suffixes):
            return True
    return False
