"""Current final-draft/report contracts replace the historical proportional plan schema."""
from dataclasses import replace
from decimal import Decimal
import json
import pytest
from archive_core.interfaces.bilingual import FinalBilingualDraftDTO, FinalCueDTO
from archive_core.interfaces.subtitle_text import normalized_chinese_numbers, v6_style_violation_codes
from archive_core.interfaces.subtitles import SrtExportReportDTO
from tests.support.current_bilingual import source_plan


def report():
    return SrtExportReportDTO(source_plan().asset_id, "succeeded", (),
                              {"cue_count": 2, "chinese_group_count": 2, "warning_count": 0})


@pytest.mark.parametrize("factory", [source_plan, report])
def test_public_subtitle_artifacts_round_trip_through_json(factory):
    value = factory()
    assert type(value).from_dict(json.loads(json.dumps(value.to_dict(), ensure_ascii=False))) == value


@pytest.mark.parametrize("factory", [source_plan, report])
@pytest.mark.parametrize("operation", ["missing", "extra", "old_version"])
def test_unknown_schema_missing_and_extra_top_level_fields_fail(factory, operation):
    data = factory().to_dict()
    if operation == "missing":
        data.pop("schema_version")
    elif operation == "extra":
        data["legacy"] = True
    else:
        data["schema_version"] = "subtitle.plan.v1"
    with pytest.raises(ValueError):
        type(factory()).from_dict(data)


@pytest.mark.parametrize("field,value", [("english_text", ""), ("chinese_text", ""), ("start_ms", True),
    ("base_end_ms", -1), ("final_end_ms", 0), ("word_ids", ()), ("initial_chunk_ids", ())])
def test_final_cue_rejects_invalid_content_and_timing(field, value):
    with pytest.raises(ValueError):
        replace(source_plan().cues[0], **{field: value})


@pytest.mark.parametrize("change", [lambda d: d["cues"][0].update(fragments=[]),
    lambda d: d["cues"][0].update(timing_adjustment={}), lambda d: d["cues"][0].update(english_lines=["line"]),
    lambda d: d.update(rules={}), lambda d: d.update(source_language="en")])
def test_old_proportional_fields_are_not_current_schema(change):
    data = source_plan().to_dict()
    change(data)
    with pytest.raises(ValueError):
        FinalBilingualDraftDTO.from_dict(data)


@pytest.mark.parametrize("change", [lambda d: d.update(status="failed"), lambda d: d["summary"].update(warning_count=1),
    lambda d: d["summary"].update(cue_count=True), lambda d: d.update(semantic_review="pass")])
def test_success_report_does_not_forge_counts_or_quality(change):
    data = report().to_dict()
    change(data)
    with pytest.raises(ValueError):
        SrtExportReportDTO.from_dict(data)


def test_report_cross_checks_authoritative_asset_and_cue_count():
    report().validate_against_draft(source_plan())
    with pytest.raises(ValueError):
        report().validate_against_draft(replace(source_plan(), asset_id="other:test:id"))


def test_chinese_reading_warnings_use_group_head_and_full_window():
    draft = source_plan()
    first, last = tuple(replace(cue, chinese_display_group_id="dg1", chinese_text="中文")
                        for cue in draft.cues)
    draft = replace(draft, cues=(first, last))
    findings = tuple({"code": code, "severity": "warning", "cue_id": first.id,
                      "start_ms": first.start_ms, "end_ms": last.end_ms, "observed": {}}
                     for code in ("reading.chinese_cps", "reading.chinese_length"))
    value = replace(report(), findings=findings,
                    summary={"cue_count": 2, "chinese_group_count": 1, "warning_count": 2})
    value.validate_against_draft(draft)
    for changes in ({"cue_id": last.id}, {"end_ms": first.end_ms}):
        with pytest.raises(ValueError, match="warning location"):
            replace(value, findings=({**findings[0], **changes}, findings[1])).validate_against_draft(draft)
    with pytest.raises(ValueError, match="invalid current"):
        SrtExportReportDTO.from_dict({**value.to_dict(), "schema_version": "subtitle.export-report.v1"})


def test_readonly_identity_and_logical_text_have_no_visual_or_semantic_claims():
    data = source_plan().to_dict()
    assert "english_lines" not in data["cues"][0]
    assert "semantic_pass" not in data
    with pytest.raises(TypeError):
        source_plan().policy["version"] = "rewritten"


def test_shared_number_parser_normalizes_magnitude_sign_and_percentage():
    assert normalized_chinese_numbers("390万股和百分之十点五，刚好零下五度") == {
        (Decimal("3900000"), False), (Decimal("10.5"), True), (Decimal("-5"), False),
    }
    assert normalized_chinese_numbers("三百九十万股，占10.5％") == {
        (Decimal("3900000"), False), (Decimal("10.5"), True),
    }
    assert not normalized_chinese_numbers("疫情让几家店关门")


def test_shared_v6_style_scanner_preserves_inline_tokens_and_detects_open_quote_context():
    text = "他说“用401(k)买1,000股，再看看10-Q"
    assert v6_style_violation_codes((text, "后来同意”")) == ((), ())
    assert v6_style_violation_codes((text,)) == (("unclosed_cross_cue_quote",),)
    assert v6_style_violation_codes((text,), check_cross_cue_quotes=False) == ((),)
    assert v6_style_violation_codes(("…继续；",)) == (("bad_ellipsis", "semicolon_used"),)
