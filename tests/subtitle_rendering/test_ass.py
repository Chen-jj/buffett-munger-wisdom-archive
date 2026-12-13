"""Canonical ASS/approved word-joiner dialect; no font or external renderer."""

from itertools import product

import pysubs2
import pytest

from archive_core.interfaces.rendering import chinese_margin_v
from subtitle_rendering.infrastructure.ass import (
    AssGenerationError, Pysubs2AssCodec, WORD_JOINER, escape_literal, unescape_literal,
)
from tests.support.render_layout import display_merge_plan


@pytest.mark.parametrize("text", (
    r"{\pos(1,2)}", r"\N", r"\n", r"\h", "\\", r"\\N", r"{} {{}} \{x\}",
    r"<b>not HTML</b>", r"{\fs1\c&H0000FF&}attack", "slash\\" + WORD_JOINER + "N",
    "中文与Latin 123", "emoji👩\u200d💻", "e\u0301",
))
def test_literal_dialect_is_reversible_and_does_not_double_backslashes(text):
    encoded = escape_literal(text)
    assert unescape_literal(encoded) == text
    assert encoded.count(WORD_JOINER) == text.count(WORD_JOINER) + text.count("\\")


def test_escape_survives_independent_libass_text_grammar_not_only_our_inverse():
    # Mirror ass_get_next_char's renderer grammar, not the adapter's inverse grammar.
    # The selected corpus contains no source WORD JOINER, only inserted display controls.
    def displayed(encoded):
        output, position = [], 0
        while position < len(encoded):
            character = encoded[position]
            if character == "{" and "}" in encoded[position:]:
                position = encoded.index("}", position) + 1
                continue
            if character == "\\" and position + 1 < len(encoded):
                following = encoded[position + 1]
                if following in "Nnh{}":
                    output.append({"N": "\n", "n": "\n", "h": "\u00a0", "{": "{", "}": "}"}[following])
                    position += 2
                    continue
            if character != WORD_JOINER:
                output.append(character)
            position += 1
        return "".join(output)

    for characters in product("\\{}NnhA", repeat=4):
        source = "".join(characters)
        assert displayed(escape_literal(source)) == source
    assert displayed(r"\{}N") != r"\N"  # The rejected empty-override proposal really loses the slash.
    assert displayed(r"\\N") != r"\N"  # Doubling the slash still triggers a renderer newline.


@pytest.mark.parametrize("text", (r"\N", r"\n", r"\h", r"\x", "\\", "{x}", "text\nnext", "\x00"))
def test_uncontrolled_body_syntax_is_rejected(text):
    with pytest.raises(AssGenerationError):
        unescape_literal(text)


@pytest.mark.parametrize("text", ("\n", "\r", "\t", "\x00"))
def test_raw_source_control_characters_cannot_enter_ass(text):
    with pytest.raises(AssGenerationError):
        escape_literal(text)


def test_shared_chinese_is_one_continuous_ass_event_with_a_fixed_two_line_margin():
    plan, source = display_merge_plan()
    codec = Pysubs2AssCodec()
    data = codec.encode(plan, source)
    codec.validate(data, plan, source)
    parsed = pysubs2.SSAFile.from_string(data.decode(), "ass")
    events = parsed.events
    assert [(event.style, event.name, event.start, event.end) for event in events] == [
        ("ZH", "c1", 100, 2130), ("EN", "c1", 100, 1220), ("EN", "c2", 1300, 2130),
    ]
    assert (events[0].text, events[0].marginv) == ("同意", chinese_margin_v(plan.scaled_style, 2))
    assert events[1].text.count(r"\N") == 1
    assert events[2].text == "Yes"
    events[0].marginv = chinese_margin_v(plan.scaled_style, 1)
    with pytest.raises(AssGenerationError):
        codec.validate(parsed.to_string("ass").encode(), plan, source)


@pytest.mark.parametrize("window, expected", (
    ((1200, 1500), [("ZH", 0, 300), ("EN", 0, 20), ("EN", 100, 300)]),
    ((1230, 1290), [("ZH", 0, 60)]),
    ((1350, 2400), [("ZH", 0, 780), ("EN", 0, 780)]),
))
def test_clip_intersects_the_group_and_preserves_margin_even_without_two_line_english(window, expected):
    plan, source = display_merge_plan()
    data = Pysubs2AssCodec().encode_clip(plan, source, *window)
    events = pysubs2.SSAFile.from_string(data.decode(), "ass").events
    assert [(event.style, event.start, event.end) for event in events] == expected
    assert events[0].marginv == chinese_margin_v(plan.scaled_style, 2)
