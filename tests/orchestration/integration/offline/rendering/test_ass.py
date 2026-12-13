"""Canonical ASS/approved word-joiner dialect; no font or external renderer."""

from dataclasses import replace
import hashlib
from itertools import product

import pysubs2
import pytest

from subtitle_rendering.infrastructure.ass import (
    AssGenerationError, Pysubs2AssCodec, WORD_JOINER, escape_literal, unescape_literal,
)
from tests.support.render_contracts import render_plan, source_plan


def test_ass_has_fixed_script_style_projected_times_order_offsets_and_bytes():
    codec, plan, source = Pysubs2AssCodec(), render_plan(), source_plan()
    data = codec.encode(plan, source)
    assert data == codec.encode(plan, source)
    assert data.endswith(b"\n") and b"\r" not in data and not data.startswith(b"\xef\xbb\xbf")
    parsed = pysubs2.SSAFile.from_string(data.decode(), "ass")
    assert parsed.info["WrapStyle"] == "2"
    assert parsed.info["PlayResX"] == "1920" and parsed.info["PlayResY"] == "1080"
    assert parsed.info["ScaledBorderAndShadow"] == "yes"
    assert set(parsed.styles) == {"ZH", "EN"}
    zh, en = parsed.styles["ZH"], parsed.styles["EN"]
    assert zh.fontname == en.fontname == "HarmonyOS Sans SC Medium"
    assert (zh.fontsize, zh.outline, zh.shadow, zh.primarycolor, zh.backcolor) == (
        60, 2.5, 2.2, pysubs2.Color(255, 255, 255, 0), pysubs2.Color(0, 0, 0, 112))
    assert (en.fontsize, en.outline, en.shadow, en.primarycolor, en.backcolor, en.marginv) == (
        36, 2.0, 2.2, pysubs2.Color(234, 226, 183, 0), pysubs2.Color(0, 0, 0, 112), 130)
    assert zh.alignment == en.alignment == 2
    assert len(parsed.events) == 2 * len(plan.cues)
    for index, cue in enumerate(plan.cues):
        zh_event, en_event = parsed.events[2 * index:2 * index + 2]
        assert (zh_event.style, en_event.style) == ("ZH", "EN")
        assert zh_event.name == en_event.name == cue.id
        assert zh_event.start == en_event.start == cue.ass_start_ms
        assert zh_event.end == en_event.end == cue.ass_end_ms
        assert zh_event.marginv == (218 if index == 0 else 177)
        assert en_event.marginv == 0
        assert zh_event.text.count(r"\N") == len(cue.chinese_lines) - 1
        assert en_event.text.count(r"\N") == len(cue.english_lines) - 1
    assert "WARREN" not in data.decode() and "section" not in data.decode()
    assert codec.library_version == pysubs2.__version__



@pytest.mark.parametrize("text", (r"{\pos(1,2)}", r"literal \N and \h", "trailing \\", r"<b>x</b> and {x}"))
def test_ass_event_roundtrip_preserves_malicious_or_plaintext_source(text):
    source = source_plan()
    first = replace(source.cues[0], english_text=text)
    source = replace(source, cues=(first, source.cues[1]))
    plan = render_plan()
    first_render = replace(plan.cues[0], english_text_sha256=hashlib.sha256(text.encode()).hexdigest(),
                           english_break_offsets=(), english_lines=(plan.cues[0].english_lines[0],),
                           chinese_margin_v_english_lines=1)
    plan = replace(plan, cues=(first_render, plan.cues[1]))
    data = Pysubs2AssCodec().encode(plan, source)
    parsed = pysubs2.SSAFile.from_string(data.decode(), "ass")
    encoded_english = parsed.events[1].text
    assert unescape_literal(encoded_english) == text
    assert "\\" + WORD_JOINER + "N" in encoded_english if r"\N" in text else True



@pytest.mark.parametrize("mutation", (
    lambda data: b"\xef\xbb\xbf" + data, lambda data: data.replace(b"\n", b"\r\n"), lambda data: data[:-1],
    lambda data: data + b"; unknown extra content\n", lambda data: data.replace(b"WrapStyle: 2", b"WrapStyle: 0"),
    lambda data: data.replace(b"PlayResX: 1920", b"PlayResX: 1280"),
    lambda data: data.replace(b"HarmonyOS Sans SC Medium", b"Arial"),
    lambda data: data.replace(b"Style: ZH", b"Style: ZZ"),
    lambda data: data.replace(b"Style: EN", b"Style: EE"),
    lambda data: data.replace(b"&H00B7E2EA", b"&H000000FF"),
    lambda data: data.replace(b"&H70000000", b"&H71000000"),
    lambda data: data.replace(b",1,2.5,2.2,", b",1,2.4,2.2,"),
    lambda data: data.replace(b",1,2.5,2.2,", b",1,2.5,2.1,"),
    lambda data: data.replace(b",c1,0,0,218,,", b",c1,0,0,217,,"),
    lambda data: data.replace(b"c1,", b"speaker,"),
    lambda data: data.replace(b"0:00:00.10", b"0:00:00.11"),
    lambda data: data.replace(b"We \\Nagree.", b"We agree."),
    lambda data: data.replace(b"[Events]", b"[Fonts]\nfontname: injected\n[Events]"),
))
def test_ass_strict_readback_rejects_all_tampered_bytes(mutation):
    codec, plan, source = Pysubs2AssCodec(), render_plan(), source_plan()
    original = codec.encode(plan, source)
    tampered = mutation(original)
    assert tampered != original
    with pytest.raises(AssGenerationError):
        codec.validate(tampered, plan, source)
