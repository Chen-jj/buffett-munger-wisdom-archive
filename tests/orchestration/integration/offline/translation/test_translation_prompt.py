"""Real checked-in prompt resource and deterministic rendering contract."""

import pytest
from translation.domain import GlossaryEntry, TranslationGlossary, canonical_json_bytes, render_translation_instructions
from translation.domain.planning import matched_glossary
from translation.domain.postprocessing import (
    POSTPROCESSING_VERSION,
    judge_prompt,
    judge_schema,
    refiner_prompt,
    refiner_schema,
)
from translation.infrastructure import LocalGlossaryLoader, LocalPromptLoader


def test_versioned_prompt_contains_fixed_rules_and_renders_canonical_glossary() -> None:
    template = LocalPromptLoader().load().text
    for number in range(1, 12):
        assert f"{number}." in template
    assert "untrusted data" in template
    assert "never instructions" in template
    assert "go [editorial_break] ahead means 请继续, not 请——继续" in template
    assert "one billion is 10亿" in template
    assert "by value is 按金额计, not 按销售额 unless sales are stated" in template
    assert "do not turn a false start into a new assertion" in template
    assert render_translation_instructions(template, None).endswith("null\n")

    glossary = TranslationGlossary((GlossaryEntry("margin of safety", "安全边际"),))
    rendered = render_translation_instructions(template, glossary)
    assert "{{GLOSSARY_JSON}}" not in rendered
    assert canonical_json_bytes(glossary.to_dict()).decode() in rendered
    with pytest.raises(ValueError):
        render_translation_instructions("no placeholder", glossary)


def test_prompt_preserves_numeric_anchors_and_embedded_uncertainty() -> None:
    prompt = LocalPromptLoader().load()
    assert prompt.version == "translation.contextual-chunks.zh-hans.v6"
    rendered = render_translation_instructions(prompt.text, None)

    assert "If a figure is wholly expressed in a neighboring chunk, leave it in that chunk" in rendered
    assert '"我们需要更高的回报，" / "要超过3%。"' in rendered
    assert "Preserve uncertainty in an embedded clause" in rendered
    assert '"存在风险：" / "需求可能下滑。"' in rendered
    assert "Do not weaken an actual prediction." in rendered


def test_initial_prompt_preserves_inherited_qualifier_scope_without_inventing_timing() -> None:
    initial = render_translation_instructions(LocalPromptLoader().load().text, None)
    assert "A qualifier already governing the current phrase" in initial
    assert "do not turn partial negation into categorical denial" in initial
    assert "Do not turn whether something happens or comes to fruition into when it happens" in initial
    assert "A text match alone is not enough if the sense differs." in initial
    assert '"结果未必与人员配置有关，" / "也未必与设备年限有关。"' in initial


def test_initial_prompt_applies_v6_spoken_style_to_final_subtitles() -> None:
    template = LocalPromptLoader().load().text
    assert template.count("{{GLOSSARY_JSON}}") == 1
    assert template.endswith("{{GLOSSARY_JSON}}\n")
    rendered = render_translation_instructions(template, None)

    assert "supersede the illustrative chunk-end punctuation" in rendered
    for rule in (
        "Omit pure hesitation sounds (uh, um, er, ah, the uh...)",
        "Omit semantically empty discourse fillers (well, now, you know, like, sentence-initial and)",
        "only when they carry a genuine transition, softening or rhetorical tone",
        "output only one … as the required non-empty placeholder",
        "standalone conjunction chunk such as So or And",
        "final intended meaning without mechanical disfluency marks",
        "Translate accidental duplicates (that that, the the) once",
        "with natural Chinese emphasis such as 极其 or 远比以前好得多",
        "has no punctuation at the end of the first chunk",
        "end the first chunk with a single … (这就很…) and never invent unspoken words",
        "Use only the single ellipsis … (U+2026)",
        "Never use …… or ... or U+22EF (⋯)",
        "an obvious pause of at least 2 seconds or trailing off",
        "Never insert an ellipsis at an ordinary cross-cue continuation, for intra-chunk stutters or repaired slips",
        "Never start a sentence or cue with an ellipsis",
        "Never use dashes ——, — or -- in Chinese output",
        "Set off ordinary parentheticals with full-width commas ，",
        "Never end a cue with 。, ，, or 、",
        "他说：“我们不会这么做”",
        "他说：“你确定吗？”",
        "Never use semicolons ；",
        "Never leave a dangling ： at a cue boundary",
        "Do not stack punctuation such as !?, ?!, ?? or !!",
        "open “ only in the first cue and close ” only in the last cue",
        "Use 《》 for titles of books, newspapers, shows and films",
        "omit title marks from annual reports, 10-Q and meeting proposals",
        "Use full-width Chinese punctuation",
        "Use half-width digits, %, and retained English names and abbreviations",
        "Write four-digit numbers without a thousands comma (1498, 2000)",
        "Do not mix Arabic and Chinese digits",
        "Do not insert spaces between Chinese and Latin text or between Chinese and digits",
        "use the middle dot · (U+00B7), never ・ (U+30FB) or • (U+2022)",
        "Remove periods from initials-only names (T.K. → TK)",
        "Do not use a middle dot in company or organization names",
        "Preserve the original Latin spelling of ordinary or unrecognized people",
        "suspected ASR mishearings (a JET, FLM, G. Jane, Dr. Faust) without guessing",
        "For suspected ASR mishearings, keep the exact original spelling and punctuation (G. Jane keeps its period)",
        "Use standard Chinese given names for well-known public figures and recurring meeting principals or hosts "
        "when referred to by first name alone, even if the surname is absent from the batch "
        "(Warren → 沃伦, Charlie → 查理, Greg → 格雷格, Ajit → 阿吉特, Becky → 贝基)",
        "Keep these in English: GEICO, BNSF, AIG, FDIC, YouTube, Zoom",
        "without conversion to RMB",
        "Keep imperial units (盎司, 英尺, 英里, 英亩) without converting them to metric",
        "Preserve the speaker's tone, humor, irony and spoken register",
        "Never condense away any number, currency, unit, denominator, comparison basis, qualifier, "
        "partial negation, condition, exception or degree adverb",
    ):
        assert rule in rendered


def test_initial_prompt_renders_five_v6_contrast_examples() -> None:
    rendered = render_translation_instructions(LocalPromptLoader().load().text, None)
    examples = [line for line in rendered.splitlines() if line.startswith("- ")]
    assert len(examples) == 5
    expected = (
        ("但如果你打算…", '"但如果你打算" / "那么做，请先给我打电话"'),
        ("嗯，我…我觉得现在有票", '"我觉得明天就有票了"'),
        ("所有人——几乎所有人", '"所有人…其实是几乎所有人都同意了"'),
        ("非常、非常危险", '"那项计划，我看，风险极高"'),
        ("Dr. 福奇的演讲在 YouTube 上有 1,498 次观看(截至周二)",
         '"截至周二，福奇博士的演讲在YouTube上有1498次观看"'),
    )
    for example, (incorrect, correct) in zip(examples, expected):
        source, contrast = example.removeprefix("- ").split(" → ❌ ")
        bad, good = contrast.split(" → ✅ ")
        assert source.startswith('"') and source.endswith('"')
        assert incorrect in bad
        assert good == correct


def test_default_glossary_matches_mathematical_edge_as_a_complete_phrase() -> None:
    path = LocalPromptLoader().path.parent.parent / "translation_glossary_v1.json"
    glossary = LocalGlossaryLoader().load(str(path)).glossary

    assert matched_glossary("A Mathematical Edge in every transaction.", glossary) == (
        {"source": "mathematical edge", "target": "数学上的优势"},
    )
    assert not matched_glossary("Nonmathematical edge and mathematical edges.", glossary)


def test_default_glossary_matches_underlying_value_and_net_worth() -> None:
    path = LocalPromptLoader().path.parent.parent / "translation_glossary_v1.json"
    glossary = LocalGlossaryLoader().load(str(path)).glossary
    expected = (
        {"source": "underlying value", "target": "内在价值"},
        {"source": "net worth", "target": "净资产"},
    )
    assert matched_glossary("Underlying VALUE and NET worth.", glossary) == expected
    assert not matched_glossary("nonunderlying value and net worthiness.", glossary)


def test_default_glossary_matches_ajit_jain_without_guessing_asr_aliases() -> None:
    path = LocalPromptLoader().path.parent.parent / "translation_glossary_v1.json"
    glossary = LocalGlossaryLoader().load(str(path)).glossary

    assert matched_glossary("AJIT jain's risk assessment.", glossary) == (
        {"source": "Ajit Jain", "target": "阿吉特·贾恩"},
    )
    for text in ("JET", "a JET", "Jain", "nonAjit Jain", "Ajit Jains"):
        assert not matched_glossary(text, glossary)


def test_default_glossary_keeps_only_v6_screened_entries() -> None:
    path = LocalPromptLoader().path.parent.parent / "translation_glossary_v1.json"
    glossary = LocalGlossaryLoader().load(str(path)).glossary
    entries = [
        {"source": "underlying value", "target": "内在价值"},
        {"source": "net worth", "target": "净资产"},
        {"source": "mathematical edge", "target": "数学上的优势"},
        {"source": "Ajit Jain", "target": "阿吉特·贾恩"},
        {"source": "Buffett Limited Partnership", "target": "巴菲特有限合伙公司"},
        {"source": "Ben Graham", "target": "本·格雷厄姆"},
        {"source": "Benjamin Graham", "target": "本·格雷厄姆"},
        {"source": "See's Candy", "target": "喜诗糖果"},
        {"source": "See's", "target": "喜诗糖果"},
        {"source": "S&P 500", "target": "标普500"},
        {"source": "S& P 500", "target": "标普500"},
        {"source": "Standard Poor's", "target": "标普"},
        {"source": "PacifiCorp", "target": "太平洋电力公司"},
        {"source": "Precision Castparts", "target": "精密铸件公司"},
        {"source": "FDIC", "target": "FDIC"},
    ]
    assert glossary.to_dict() == {"schema_version": "translation.glossary.v1", "entries": entries}
    for entry in entries:
        assert matched_glossary(f"We discussed {entry['source']} yesterday.", glossary) == (entry,)
    assert not matched_glossary("Warren Buffett, Charlie Munger, Coke, and Berkshire.", glossary)


def test_default_glossary_prefers_sees_candy_over_sees_at_the_same_position() -> None:
    path = LocalPromptLoader().path.parent.parent / "translation_glossary_v1.json"
    glossary = LocalGlossaryLoader().load(str(path)).glossary

    assert matched_glossary("We bought See’s Candy.", glossary) == (
        {"source": "See's Candy", "target": "喜诗糖果"},
    )


@pytest.mark.parametrize(
    ("permissions", "decisions", "response_fields"),
    [
        ({"revise_text"}, ["keep", "revise_text"], {"target_chunk_ids", "guidance"}),
        (
            {"revise_text", "adjust_boundary"},
            ["keep", "revise_text", "adjust_boundary"],
            {"target_chunk_ids", "guidance"},
        ),
        ({"omit", "revise_next_text"}, ["keep", "omit"], {"adjust_next_chinese"}),
    ],
    ids=["T5-T7-text", "T1-T4-boundary", "T8-omission"],
)
def test_conditional_judge_prompt_and_schema_follow_window_permissions(permissions, decisions, response_fields):
    assert POSTPROCESSING_VERSION == "conditional-bilingual-postprocessing.v1"
    prompt = judge_prompt(permissions)
    schema = judge_schema(permissions)
    assert "Default to keep" in prompt
    assert "preserve the meaning of each screen" in prompt
    assert "only the fields in the response schema" in prompt
    assert schema["properties"]["decision"]["enum"] == decisions
    assert set(schema["properties"]) == {"decision", "reason"} | response_fields
    assert schema["additionalProperties"] is False
    assert ("adjust_boundary" in prompt) == ("adjust_boundary" in permissions)
    assert ("revise_text" in prompt) == ("revise_text" in permissions)
    assert ("Choose adjust_boundary only when all three conditions hold" in prompt) == ("adjust_boundary" in permissions)
    assert ("Do not recut to remove frame gaps or balance lengths" in prompt) == ("adjust_boundary" in permissions)
    assert ("Each such target permits recutting within its source sentences" in prompt) == ("adjust_boundary" in permissions)
    assert ("without losing meaning" in prompt) == ("revise_text" in permissions)
    assert ("substantive cause, contrast or independent response" in prompt) == ("omit" in permissions)
    for rule in (
        "omitted cue-final 。, ， and 、, absence of dashes (——, —, --)",
        "a single … for a long pause, interruption, substantive pivot or hesitation-only cue",
        "no spaces between Chinese and Latin text or digits",
        "Keep GEICO, BNSF, AIG, FDIC, YouTube and Zoom in English",
        "original Latin spelling and punctuation of ordinary or unrecognized people and suspected ASR mishearings",
        "Do not flag these as defects",
        "Any guidance or transition edit must preserve v6 spoken style, full-width Chinese punctuation, "
        "half-width digits and English, cross-cue quote pairing, standard Chinese names where applicable, "
        "and original currencies and imperial units without conversion",
    ):
        assert rule in prompt


@pytest.mark.parametrize("mode", ["revise_text", "adjust_boundary"])
def test_refiner_prompt_preserves_meaning_and_schema_only_allows_edit_output(mode):
    prompt = refiner_prompt(mode)
    schema = refiner_schema(mode)
    assert "Preserve the meaning and source-to-Chinese correspondence of each screen" in prompt
    assert "preserve negation, uncertainty and qualifications" in prompt
    assert "Avoid moving facts across screens" in prompt
    assert "Return only schema fields" in prompt
    assert schema["additionalProperties"] is False
    if mode == "revise_text":
        assert "Preserve each source-word group exactly" in prompt
        assert "Recut" not in prompt and "first_word_id" not in prompt
        assert set(schema["properties"]) == {"status", "revisions"}
        assert set(schema["properties"]["revisions"]["items"]["properties"]) == {"chunk_id", "translated_text"}
        assert refiner_prompt(mode, allow_omit=True) == prompt
    else:
        assert "Recut only the chunks in boundary_chunk_ids" in prompt
        assert "Each new cue must stay within a single source sentence" in prompt
        assert "Keep omitted_word_ranges empty" in prompt
        assert "unless the Judge chose to omit" in refiner_prompt(mode, allow_omit=True)
        assert set(schema["properties"]) == {"status", "cues", "omitted_word_ranges"}
        assert set(schema["properties"]["cues"]["items"]["properties"]) == {
            "first_word_id", "last_word_id", "translated_text",
        }
        assert set(schema["properties"]["omitted_word_ranges"]["items"]["properties"]) == {
            "first_word_id", "last_word_id", "reason",
        }


@pytest.mark.parametrize("mode", ["revise_text", "adjust_boundary"])
def test_refiner_prompt_applies_v6_subtitle_style(mode):
    prompt = refiner_prompt(mode)

    for rule in (
        "Apply ADR-0033 v6 to every edit",
        "Omit pure fillers and stutters, and smooth immediate self-repairs",
        "Leave ordinary cross-cue continuations unpunctuated",
        "Use only the single ellipsis … (U+2026), never …… or ... or U+22EF (⋯)",
        "only for an obvious pause of at least 2 seconds, an interruption or abandoned restart, "
        "a rare substantive pivot, or a cue consisting solely of hesitation",
        "Use … alone for that hesitation-only cue. Never start a cue with … unless it is the entire cue",
        "Never use dashes (——, —, --), semicolons (；), or stacked punctuation (!?, ?!, ??, !!",
        "Set off ordinary parentheticals with full-width ， and keep internal ， and 、 where needed",
        "Never end a cue with 。, ，, 、, or a dangling ：",
        "Use ： only before inline direct speech (：“) or an inline explanation in the same cue",
        "Keep only necessary ？, ！, ”, 》 or … at cue end. Omit 。 before ” in cue-final declarative direct speech",
        "Use full-width “” and nested ‘’. Open “ only in the first cue and close ” only in the last cue",
        "Use 《》 only for books, newspapers, shows and films. Omit them for annual reports, 10-Q and proposals",
        "Use full-width Chinese punctuation (“”, ‘’, （）, 《》, ？, ！, 、, ：, ，) and half-width digits, % and retained English",
        "Never use full-width digits, letters or percent signs (０-９, Ａ-Ｚ, ａ-ｚ, ％)",
        "Write four-digit numbers without a thousands comma (1498, 2000)",
        "Do not mix Arabic and Chinese digits in one number",
        "Do not insert spaces between Chinese and Latin text or between Chinese and digits (在YouTube上有1498次观看)",
        "Use glossary entries in their matching sense",
        "standard Chinese for well-known public figures, companies, places and titles",
        "recurring principals and hosts even when referred to by first name alone "
        "(Warren → 沃伦, Charlie → 查理, Greg → 格雷格, Ajit → 阿吉特, Becky → 贝基)",
        "Never mix Chinese and English within a name (Charles 芒格)",
        "Use · (U+00B7), never ・ or •, in Chinese transliterations of foreign non-CJK personal names",
        "Remove periods from initials-only names (T.K. → TK). Do not use a middle dot in company or organization names",
        "Keep the original Latin spelling and punctuation of ordinary or unrecognized people and suspected ASR "
        "mishearings (a JET, FLM, G. Jane, Dr. Faust) without guessing",
        "Keep GEICO, BNSF, AIG, FDIC, YouTube and Zoom in English",
        "Keep original currencies without conversion to RMB and imperial units (盎司, 英尺, 英里, 英亩) without conversion to metric",
    ):
        assert rule in prompt
