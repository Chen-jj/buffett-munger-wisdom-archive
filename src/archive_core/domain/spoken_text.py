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

_OPENING_PUNCTUATION = "\"'\u201c\u2018([{"
_CLOSING_PUNCTUATION = "\"'\u201d\u2019)]}"
_DOMAIN_SUFFIXES = frozenset({"com", "edu", "gov", "int", "mil", "net", "org"})
_INITIAL_RE = re.compile(r"^[A-Za-z]\.$")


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
) -> bool:
    """Recognize a domain split between its dot and a supported suffix."""
    left = word_lexical_surface(left_word)
    return (
        left.endswith(".")
        and left[:-1].replace("-", "").isalnum()
        and left.lower() not in abbreviations
        and not is_english_initial(left)
        and word_lexical_surface(right_word).rstrip(".,;:?!") in _DOMAIN_SUFFIXES
    )
