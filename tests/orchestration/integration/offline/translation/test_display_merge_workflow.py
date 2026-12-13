"""Offline Pass 2 batch recovery, manifest binding and read-only verification."""

from dataclasses import replace
import hashlib
import json
from pathlib import Path

import pytest

from archive_core.interfaces import SourceAlignmentDTO, SourceSectionDTO
from archive_core.interfaces.bilingual import FinalBilingualDraftDTO, SourceChunkPlanDTO
from tests.orchestration.integration.offline.translation.workflow_support import (
    Clock, Provider, postprocessing_source, prepared, write,
)
from translation.domain import ProviderIdentity, ProviderResponse, ProviderStatus, TransientProviderError
from translation.domain.postprocessing import Group, final_cues
from translation.interfaces import BilingualPostprocessingCommand, build_bilingual_postprocessing_handler


_PROFILE = "a" * 64


class Measurer:
    safe_width_px = 100
    identity = {"profile_sha256": _PROFILE, "font": "offline", "safe_width_px": safe_width_px}

    def measure_width(self, text):
        return len(text) * 5


class Pass2Provider:
    identity = ProviderIdentity("fake-display-merge", "fixed", {})

    def __init__(self, *, fail_at=None, replace_video=None):
        self.calls = []
        self.fail_at = fail_at
        self.replace_video = replace_video

    def translate(self, call):
        assert call.max_attempts == 1
        payload = call.request.to_dict()
        assert payload["task"] == "bilingual_display_merge"
        self.calls.append(payload)
        if len(self.calls) == self.fail_at:
            raise TransientProviderError("sample timeout", code="timeout")
        if self.replace_video is not None:
            self.replace_video.write_bytes(b"input changed after geometry measurement")
        groups = []
        for index, group in enumerate(payload["groups"]):
            merges = []
            if index == 0 or group["group_id"] == "g2":
                merges.append({
                    "chunk_ids": group["eligible_pairs"][0],
                    "chinese_text": "股价上涨了" if group["group_id"] == "g2" else "太平洋电力公司上涨了",
                    "reason": "在中文中顺说",
                })
            groups.append({"group_id": group["group_id"], "action": "merge" if merges else "keep", "merges": merges})
        return ProviderResponse(ProviderStatus.COMPLETED, {"groups": groups}, 1)


def _setup(tmp_path, count=1):
    words, chinese = [], {}
    for i in range(count):
        start = 2400 * i
        words.extend((("PacifiCorp", start, start + 1000, i + 1, 2 * i + 1),
                      ("rose.", start + 1100, start + 2200, i + 1, 2 * i + 2)))
        chinese.update({f"k{2 * i + 1}": "太平洋电力公司", f"k{2 * i + 2}": "上涨了"})
    alignment, plan = postprocessing_source(words)
    if count == 16:
        alignment = replace(alignment, sections=(SourceSectionDTO("sec1", "Morning", "s1", "s8"),
                                                 SourceSectionDTO("sec2", "Afternoon", "s9", "s16")))
    initial, command, _, workspace = prepared(tmp_path, inputs=(alignment, plan), provider=Provider(chinese))
    assert initial.handle(command).status == "succeeded"
    return BilingualPostprocessingCommand(
        command.asset_id, command.transcription_manifest_path, command.source_chunking_manifest_path,
        str(workspace / "translation_manifest.json"),
    ), workspace


def _handler(tmp_path, provider, measurer_factory, profile=_PROFILE):
    return build_bilingual_postprocessing_handler(
        output_root=str(tmp_path / "output"), provider=provider, clock=Clock(),
        measurer_factory=measurer_factory, measurer_configuration_sha256=profile,
    )


def _read(path):
    return json.loads(Path(path).read_bytes())


def _ledger_entries(tmp_path):
    return [item for path in (tmp_path / "output" / "translation_checkpoints").glob("*.json")
            if (item := _read(path))["schema_version"] == "translation.display-merge-ledger.v1"]


def _forbidden_measure(_):
    pytest.fail("read-only postprocessing instantiated the measurer")


def test_transient_batch_failure_resumes_without_repeating_a_cross_chapter_batch(tmp_path):
    command, workspace = _setup(tmp_path, 16)
    provider = Pass2Provider(fail_at=2)
    measured = []

    def factory(video_path):
        measured.append(video_path)
        return Measurer()

    failed = _handler(tmp_path, provider, factory).handle(command)
    assert (failed.status, failed.error_category) == ("failed", "provider_failed")
    assert measured == [str(workspace / "video.mp4")]
    first, second = provider.calls
    assert [row["group_id"] for row in first["groups"]] == [f"g{i}" for i in range(1, 16)]
    assert [row["group_id"] for row in second["groups"]] == ["g16"]
    assert first["glossary"] == [{"source": "PacifiCorp", "target": "太平洋电力公司"}]
    assert first["groups"][7]["readonly_context"] == {"prev_1": {"id": "s7", "text": "PacifiCorp rose."}, "next_1": None}
    assert first["groups"][8]["readonly_context"] == {"prev_1": None, "next_1": {"id": "s10", "text": "PacifiCorp rose."}}
    assert first["groups"][0]["cues"] == [
        {"chunk_id": "c1", "english_text": "PacifiCorp", "chinese_text": "太平洋电力公司"},
        {"chunk_id": "c2", "english_text": "rose.", "chinese_text": "上涨了"},
    ]
    ledger, = _ledger_entries(tmp_path)
    assert ledger["request"] == first
    assert not (workspace / "final_bilingual_draft.json").exists()

    resumed_provider = Pass2Provider()
    handler = _handler(tmp_path, resumed_provider, factory)
    completed = handler.handle(command)
    assert (completed.status, completed.provider_calls, completed.checkpoint_reuse_count) == ("succeeded", 1, 1)
    assert resumed_provider.calls == [second]
    assert len(_ledger_entries(tmp_path)) == 2
    assert measured == [str(workspace / "video.mp4")] * 2

    draft = FinalBilingualDraftDTO.from_dict(_read(completed.draft_path))
    alignment = SourceAlignmentDTO.from_dict(_read(workspace / "source_alignment.json"))
    source_plan = SourceChunkPlanDTO.from_dict(_read(workspace / "source_chunks.json"))
    saved = tuple(Group(cue.word_ids, cue.chinese_text, cue.initial_chunk_ids, cue.chinese_display_group_id)
                  for cue in draft.cues)
    assert final_cues(saved, alignment, source_plan.media, source_plan.policy) == draft.cues
    assert [cue.id for cue in draft.cues if cue.chinese_display_group_id is not None] == ["c1", "c2", "c31", "c32"]
    assert [cue.chinese_text for cue in draft.cues[2:4]] == ["太平洋电力公司", "上涨了"]
    report = _read(completed.report_path)
    assert report["schema_version"] == "translation.postprocessing-report.v5"
    display = report["display_merge"]
    assert {name: display[name] for name in ("candidate_group_count", "merged_group_count",
                                             "merged_pair_count", "kept_group_count",
                                             "rejected_fallback_group_count", "batch_count", "provider_calls")} == {
        "candidate_group_count": 16, "merged_group_count": 2, "merged_pair_count": 2,
        "kept_group_count": 13, "rejected_fallback_group_count": 1, "batch_count": 2, "provider_calls": 1,
    }
    assert display["groups"][1]["fallback_reason"] == "glossary_not_preserved"
    pair, = display["groups"][0]["merges"]
    assert (pair["start_ms"], pair["final_end_ms"], pair["chinese_display_group_id"]) == (0, 2200, "dg1")
    manifest = _read(completed.manifest_path)
    assert manifest["inputs"]["video"]["sha256"] == hashlib.sha256((workspace / "video.mp4").read_bytes()).hexdigest()
    assert manifest["identity"]["measurer_identity"] == Measurer.identity

    snapshot = {path: (path.read_bytes(), path.stat().st_mtime_ns)
                for path in (tmp_path / "output").rglob("*") if path.is_file()}
    verifier = _handler(tmp_path, resumed_provider, _forbidden_measure)
    assert verifier.handle(command).status == "reused"
    assert verifier.verify(command).status == "reused"
    assert _handler(tmp_path, resumed_provider, None, profile=None).verify(command).status == "reused"
    assert _handler(tmp_path, resumed_provider, _forbidden_measure, profile="b" * 64).verify(command).error_category == "artifact_conflict"
    assert resumed_provider.calls == [second]
    assert snapshot == {path: (path.read_bytes(), path.stat().st_mtime_ns)
                        for path in (tmp_path / "output").rglob("*") if path.is_file()}


def test_video_change_during_pass2_blocks_publication(tmp_path):
    command, workspace = _setup(tmp_path)
    provider = Pass2Provider(replace_video=workspace / "video.mp4")
    outcome = _handler(tmp_path, provider, lambda _: Measurer()).handle(command)
    assert outcome.error_category == "input_invalid"
    assert len(provider.calls) == 1
    assert not (workspace / "bilingual_postprocessing_manifest.json").exists()
    assert not (workspace / "final_bilingual_draft.json").exists()


def test_missing_measurer_fails_before_calling_a_provider(tmp_path):
    command, workspace = _setup(tmp_path)
    provider = Pass2Provider()
    outcome = _handler(tmp_path, provider, None).handle(command)
    assert outcome.error_category == "input_invalid"
    assert "injected Chinese line measurer factory" in outcome.error_message
    assert provider.calls == [] and not (workspace / "final_bilingual_draft.json").exists()


def test_verify_cross_checks_display_actions_even_if_report_hash_is_updated(tmp_path):
    command, _ = _setup(tmp_path)
    provider = Pass2Provider()
    outcome = _handler(tmp_path, provider, lambda _: Measurer()).handle(command)
    assert outcome.status == "succeeded"
    report, manifest = _read(outcome.report_path), _read(outcome.manifest_path)
    display = report["display_merge"]
    display["groups"][0]["action"] = "keep"
    display.update(merged_group_count=0, kept_group_count=1)
    manifest["outputs"]["report"] = write(Path(outcome.report_path), report).to_dict()
    write(Path(outcome.manifest_path), manifest)
    result = _handler(tmp_path, provider, _forbidden_measure).verify(command)
    assert result.error_category == "artifact_conflict"
