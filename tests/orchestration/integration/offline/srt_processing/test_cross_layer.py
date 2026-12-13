from dataclasses import replace
import hashlib
import json
from pathlib import Path
import pytest
from archive_core.interfaces.bilingual import StageManifestDTO
from srt_processing.infrastructure.codec import Pysubs2SrtCodec
from srt_processing.interfaces.workflow import verify_srt_export
from .acceptance_fakes import LocalCase


def test_real_local_adapters_bind_both_chains_and_three_srt_projections(tmp_path):
    case = LocalCase(tmp_path)
    original = case.snapshot()
    first = case.handler.handle(case.command)
    assert first.status == "succeeded", first
    codec = Pysubs2SrtCodec()
    for language in ("english","chinese","bilingual"):
        output = codec.decode((case.workspace / (language + ".srt")).read_bytes())
        assert len(output) == len(case.draft.cues)
        for projection,cue in zip(output,case.draft.cues):
            assert (projection.start_ms,projection.end_ms) == (cue.start_ms,cue.end_ms)
            expected = cue.english_text if language == "english" else cue.chinese_text if language == "chinese" else cue.chinese_text + "\n" + cue.english_text
            assert projection.text == expected
    before = case.snapshot()
    assert all(before[name] == value for name,value in original.items())
    assert case.handler.handle(case.command).status == "reused"
    assert verify_srt_export(case.command, output_root=str(case.root)).status == "reused"
    assert case.snapshot() == before


def test_merged_chinese_exports_one_window_and_bilingual_preserves_english_screens(tmp_path):
    case = LocalCase(tmp_path)
    chinese = "我们都同意按最初制定的这个长期投资计划继续买入"
    draft = replace(case.draft, cues=tuple(replace(cue, chinese_display_group_id="dg1", chinese_text=chinese)
                                          for cue in case.draft.cues))
    first, last = draft.cues
    draft_bytes = json.dumps(draft.to_dict(), ensure_ascii=False).encode()
    (case.workspace / "final_bilingual_draft.json").write_bytes(draft_bytes)
    postprocessing = case.workspace / "bilingual_postprocessing_manifest.json"
    manifest = json.loads(postprocessing.read_bytes())
    manifest["outputs"]["final_bilingual_draft"].update(size_bytes=len(draft_bytes),
                                                        sha256=hashlib.sha256(draft_bytes).hexdigest())
    postprocessing.write_text(json.dumps(manifest), encoding="utf-8")
    assert case.handler.handle(case.command).status == "succeeded"
    codec = Pysubs2SrtCodec()
    for language, expected in {
        "chinese": [(first.start_ms, last.end_ms, chinese)],
        "english": [(cue.start_ms, cue.end_ms, cue.english_text) for cue in draft.cues],
        "bilingual": [(cue.start_ms, cue.end_ms, chinese + "\n" + cue.english_text) for cue in draft.cues],
    }.items():
        track = codec.decode((case.workspace / f"{language}.srt").read_bytes())
        assert [(cue.start_ms, cue.end_ms, cue.text) for cue in track] == expected
    report = json.loads((case.workspace / "srt_processing_report.json").read_bytes())
    assert report["schema_version"] == "subtitle.export-report.v2"
    assert report["summary"]["cue_count"] == 2
    assert report["summary"]["chinese_group_count"] == 1
    reading = [(item["code"], item["cue_id"], item["start_ms"], item["end_ms"])
               for item in report["findings"] if item["code"].startswith("reading.chinese_")]
    assert reading == [(code, first.id, first.start_ms, last.end_ms)
                       for code in ("reading.chinese_cps", "reading.chinese_length")]
    srt_manifest = StageManifestDTO.from_dict(json.loads((case.workspace / "srt_processing_manifest.json").read_bytes()))
    assert srt_manifest.identity == {"codec": codec.identity, "projection": "authoritative-display-groups.v2"}
    before = case.snapshot()
    assert verify_srt_export(case.command, output_root=str(case.root)).status == "reused"
    assert case.snapshot() == before


def test_independent_local_generations_have_identical_content_artifacts(tmp_path):
    cases = [LocalCase(tmp_path / name) for name in ("first","second")]
    assert all(case.handler.handle(case.command).status == "succeeded" for case in cases)
    for name in ("english.srt","chinese.srt","bilingual.srt","srt_processing_report.json"):
        assert (cases[0].workspace / name).read_bytes() == (cases[1].workspace / name).read_bytes()


@pytest.mark.parametrize("name", ["english.srt","chinese.srt","bilingual.srt","srt_processing_report.json","srt_processing_manifest.json"])
def test_corrupted_real_artifacts_cannot_be_reused(tmp_path,name):
    case = LocalCase(tmp_path)
    assert case.handler.handle(case.command).status == "succeeded"
    (case.workspace / name).write_bytes(b"invalid")
    before = case.snapshot()
    assert case.handler.handle(case.command).status == "failed"
    assert case.snapshot() == before
