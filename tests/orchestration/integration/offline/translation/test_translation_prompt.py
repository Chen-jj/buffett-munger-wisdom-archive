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
    assert prompt.version == "translation.contextual-chunks.zh-hans.v5"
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
