"""Offline regression coverage for independent review windows and durable request budgets."""

from dataclasses import replace
import json
from pathlib import Path

import pytest

from tests.orchestration.integration.offline.translation.workflow_support import Clock, OutOfRangeMeasurer, prepared, write
from translation.domain import PermanentProviderError, ProviderIdentity, ProviderResponse, ProviderStatus
from translation.interfaces import BilingualPostprocessingCommand, build_bilingual_postprocessing_handler


JUDGE_TASK = "bilingual_postprocessing_judge"
REFINER_TASK = "bilingual_postprocessing_refiner"
UNRESOLVED = {"status": "unresolved", "revisions": []}
KEEP = {"decision": "keep", "target_chunk_ids": [], "guidance": "", "reason": "Already clear."}


class ScriptedProvider:
    identity = ProviderIdentity("fake-postprocessing", "fixed", {})

    def __init__(self, *steps):
        self.steps = iter(steps)
        self.requests = []

    def translate(self, call):
        assert call.max_attempts == 1
        payload = call.request.to_dict()
        self.requests.append(payload)
        step = next(self.steps, None)
        if step is None:
            pytest.fail(f"unexpected {payload['task']} request")
        task, response = step
        assert payload["task"] == task
        if isinstance(response, BaseException):
            raise response
        return ProviderResponse(ProviderStatus.COMPLETED, response, 1)


def _judge_revise(chunk_id="k1"):
    return {
        "decision": "revise_text", "target_chunk_ids": [chunk_id],
        "guidance": "Restore the number.", "reason": "The quantity is missing.",
    }


def _refine(chinese, chunk_id="k1"):
    return {"status": "proposed", "revisions": [{"chunk_id": chunk_id, "translated_text": chinese}]}


def _handler(tmp_path, provider):
    return build_bilingual_postprocessing_handler(
        output_root=str(tmp_path / "output"), provider=provider, clock=Clock(),
        measurer_factory=lambda _: OutOfRangeMeasurer(),
    )


def _setup(tmp_path, provider, *, count=1):
    initial, command, _, workspace = prepared(tmp_path, count)
    assert initial.handle(command).status == "succeeded"
    post_command = BilingualPostprocessingCommand(
        command.asset_id, command.transcription_manifest_path, command.source_chunking_manifest_path,
        str(workspace / "translation_manifest.json"),
    )
    return _handler(tmp_path, provider), post_command, workspace


def _read(path):
    return json.loads(Path(path).read_bytes())


def _ledgers(tmp_path):
    states = ((path, _read(path)) for path in (tmp_path / "output" / "translation_checkpoints").glob("*.json"))
    return {path: data for path, data in states if data["schema_version"] == "translation.postprocessing-ledger.v2"}


def _snapshot(tmp_path):
    return {
        path: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in (tmp_path / "output").rglob("*") if path.is_file()
    }


def _fail_publication(*args, **kwargs):
    raise OSError("injected publication failure")


def _assert_initial_text_kept(workspace):
    initial = _read(workspace / "translation_result.json")
    draft = _read(workspace / "final_bilingual_draft.json")
    assert [cue["chinese_text"] for cue in draft["cues"]] == [cue["translated_text"] for cue in initial["chunks"]]
    assert draft["omitted_cues"] == []


def test_independent_windows_refine_in_source_order_with_original_evidence(tmp_path):
    provider = ScriptedProvider(
        (JUDGE_TASK, _judge_revise("k1")),
        (REFINER_TASK, UNRESOLVED),
        (REFINER_TASK, _refine("第一项", "k1")),
        (JUDGE_TASK, _judge_revise("k2")),
        (REFINER_TASK, _refine("第二项", "k2")),
    )
    handler, command, workspace = _setup(tmp_path, provider, count=2)
    result = handler.handle(command)
    assert (result.status, result.provider_calls) == ("succeeded", 5)

    first_judge, first_failure, first_retry, second_judge, second_refiner = provider.requests
    assert [item["cues"][0]["chunk_id"] for item in provider.requests] == ["k1", "k1", "k1", "k2", "k2"]
    assert first_judge["window_id"] != second_judge["window_id"]
    assert first_judge["readonly_context"]["next_sentences"] == [{"id": "s2", "text": "Word2."}]
    assert second_judge["readonly_context"]["previous_sentences"] == [{"id": "s1", "text": "Word1."}]
    assert second_refiner["readonly_context"] == second_judge["readonly_context"]
    initial = _read(workspace / "translation_result.json")
    assert second_refiner["cues"][0]["initial_chinese_text"] == initial["chunks"][1]["translated_text"]
    assert "第一项" not in json.dumps([second_judge, second_refiner], ensure_ascii=False)
    assert [item["previous_errors"] for item in (first_failure, first_retry, second_refiner)] == [
        [], ["explicit_unresolved"], [],
    ]

    states = _ledgers(tmp_path)
    assert len(states) == 2
    assert {state["judge_attempt"]["request"]["window_id"] for state in states.values()} == {
        first_judge["window_id"], second_judge["window_id"],
    }
    report = _read(result.report_path)
    assert [(window["first_word_id"], window["request_count"]) for window in report["windows"]] == [
        ("w1", 3), ("w2", 2),
    ]
    draft = _read(result.draft_path)
    assert [(cue["english_text"], cue["chinese_text"]) for cue in draft["cues"]] == [
        ("Word1.", "第一项"), ("Word2.", "第二项"),
    ]

    # Both edits differ and the first window succeeds without a retry. The other window's input stays identical.
    diverging_provider = ScriptedProvider(
        (JUDGE_TASK, _judge_revise("k1")),
        (REFINER_TASK, _refine("第1项", "k1")),
        (JUDGE_TASK, _judge_revise("k2")),
        (REFINER_TASK, _refine("第2项", "k2")),
    )
    independent_handler, independent_command, _ = _setup(tmp_path / "different-edits", diverging_provider, count=2)
    independent = independent_handler.handle(independent_command)
    assert (independent.status, independent.provider_calls) == ("succeeded", 4)
    assert diverging_provider.requests == [first_judge, first_failure, second_judge, second_refiner]
    assert [cue["chinese_text"] for cue in _read(independent.draft_path)["cues"]] == ["第1项", "第2项"]


@pytest.mark.parametrize(
    ("response", "error"),
    [({"decision": "keep"}, "invalid Judge response fields"),
     (PermanentProviderError("invalid provider output", code="malformed_response"), "malformed_response")],
    ids=["judge-schema", "provider-malformed-response"],
)
def test_rejected_judge_spends_one_attempt_and_publishes_initial_draft(tmp_path, response, error):
    provider = ScriptedProvider((JUDGE_TASK, response))
    handler, command, workspace = _setup(tmp_path, provider)
    result = handler.handle(command)
    assert (result.status, result.provider_calls) == ("succeeded", 1)
    report = _read(result.report_path)
    window, = report["windows"]
    assert window["judge_attempt_count"] == 1 and window["refiner_attempt_count"] == 0
    assert window["judge_decision"] is None and window["retained_initial_draft"] is True
    assert window["errors"] == [error]
    assert report["editorial_generation"] == "partial_unresolved"
    _assert_initial_text_kept(workspace)


def test_judge_provider_failure_uses_persisted_quota_on_resume(tmp_path):
    provider = ScriptedProvider((JUDGE_TASK, PermanentProviderError("backend failed", code="configuration")))
    handler, command, workspace = _setup(tmp_path, provider)
    failed = handler.handle(command)
    assert (failed.status, failed.error_category) == ("failed", "provider_failed")
    assert not (workspace / "final_bilingual_draft.json").exists()
    state, = _ledgers(tmp_path).values()
    assert state["judge_attempt"] == {
        "request": provider.requests[0], "response": None, "decision": None, "error": "provider_failed",
    }
    assert state["refiner_attempts"] == []

    resume_provider = ScriptedProvider()
    resumed = _handler(tmp_path, resume_provider).handle(command)
    assert (resumed.status, resumed.provider_calls, resumed.checkpoint_reuse_count) == ("succeeded", 0, 1)
    assert len(provider.requests) == 1 and resume_provider.requests == []
    window, = _read(resumed.report_path)["windows"]
    assert window["judge_attempt_count"] == 1 and window["refiner_attempt_count"] == 0
    assert window["retained_initial_draft"] is True and window["errors"] == ["provider_failed"]
    _assert_initial_text_kept(workspace)


@pytest.mark.parametrize(
    ("interruption", "error"),
    [(KeyboardInterrupt(), "interrupted_request"),
     (PermanentProviderError("backend failed", code="configuration"), "provider_failed")],
    ids=["interruption", "provider-failure"],
)
def test_refiner_resume_preserves_attempts_and_error_history(tmp_path, interruption, error):
    provider = ScriptedProvider(
        (JUDGE_TASK, _judge_revise()), (REFINER_TASK, UNRESOLVED), (REFINER_TASK, interruption),
    )
    handler, command, workspace = _setup(tmp_path, provider)
    if isinstance(interruption, KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            handler.handle(command)
    else:
        assert handler.handle(command).error_category == "provider_failed"
    assert not (workspace / "final_bilingual_draft.json").exists()
    state, = _ledgers(tmp_path).values()
    first, second = state["refiner_attempts"]
    assert state["judge_attempt"]["decision"]["decision"] == "revise_text"
    assert first["request"] == provider.requests[1] and first["error"] == "explicit_unresolved"
    assert second == {"request": provider.requests[2], "response": None, "accepted": False,
                      "error": None if error == "interrupted_request" else error}

    resume_provider = ScriptedProvider((REFINER_TASK, UNRESOLVED))
    resumed = _handler(tmp_path, resume_provider).handle(command)
    assert (resumed.status, resumed.provider_calls) == ("succeeded", 1)
    assert len(provider.requests) == 3 and len(resume_provider.requests) == 1
    assert resume_provider.requests[0]["previous_errors"] == ["explicit_unresolved", error]
    window, = _read(resumed.report_path)["windows"]
    assert window["judge_attempt_count"] == 1 and window["refiner_attempt_count"] == 3
    assert window["retained_initial_draft"] is True
    assert window["errors"] == ["explicit_unresolved", error, "explicit_unresolved"]
    _assert_initial_text_kept(workspace)


@pytest.mark.parametrize(
    ("role", "field", "forgery"),
    [
        ("judge", "request", {"task": "other"}),
        ("judge", "decision", {"decision": "keep"}),
        ("judge", "error", "made_up"),
        ("refiner", "request", {"task": "other"}),
        ("refiner", "accepted", False),
        ("refiner", "error", "made_up"),
    ],
    ids=["judge-request", "judge-decision", "judge-error", "refiner-request", "refiner-accepted", "refiner-error"],
)
def test_tampered_ledger_fails_closed_without_calls_or_writes(tmp_path, monkeypatch, role, field, forgery):
    provider = ScriptedProvider((JUDGE_TASK, _judge_revise()), (REFINER_TASK, _refine("第一项")))
    handler, command, _ = _setup(tmp_path, provider)
    monkeypatch.setattr(handler.workflow.artifacts, "publish_json_bundle", _fail_publication)
    assert handler.handle(command).error_category == "publication_failed"
    (path, state), = _ledgers(tmp_path).items()
    attempt = state["judge_attempt"] if role == "judge" else state["refiner_attempts"][0]
    if field in {"request", "decision"}:
        attempt[field].update(forgery)
    else:
        attempt[field] = forgery
    write(path, state)
    before = _snapshot(tmp_path)

    resume_provider = ScriptedProvider()
    failed = _handler(tmp_path, resume_provider).handle(command)
    assert (failed.status, failed.error_category) == ("failed", "checkpoint_invalid")
    assert resume_provider.requests == [] and _snapshot(tmp_path) == before


def test_legacy_editorial_artifact_cannot_be_reused_as_conditional_local(tmp_path):
    provider = ScriptedProvider((JUDGE_TASK, KEEP))
    handler, command, _ = _setup(tmp_path, provider)
    result = handler.handle(command)
    assert result.status == "succeeded"
    manifest = _read(result.manifest_path)
    legacy_version = "bounded-bilingual-editorial.v4"
    draft = _read(result.draft_path)
    draft["policy"] = dict(manifest["identity"]["source_policy"], postprocessing_version=legacy_version)
    del draft["omitted_cues"]
    manifest["outputs"]["final_bilingual_draft"] = write(Path(result.draft_path), draft).to_dict()
    report = {
        "schema_version": "translation.postprocessing-report.v3", "status": "succeeded",
        "diagnostics": draft["diagnostics"], "provider_calls": 1,
        "editorial_generation": "completed", "semantic_review": "not_run",
        "batches": [{"first_word_id": "w1", "last_word_id": "w1", "request_count": 1,
                     "adopted": True, "errors": [], "retained_initial_draft": False}],
    }
    manifest["outputs"]["report"] = write(Path(result.report_path), report).to_dict()
    manifest["identity"].update(version=legacy_version, maximum_content_requests=3,
                                editorial_batch_limits={"source_words": 180, "initial_cues": 50})
    del manifest["identity"]["review_mode"]
    write(Path(result.manifest_path), manifest)
    before = _snapshot(tmp_path)

    resume_provider = ScriptedProvider()
    resumed_handler = _handler(tmp_path, resume_provider)
    assert resumed_handler.handle(command).error_category == "artifact_conflict"
    assert resumed_handler.verify(command).error_category == "artifact_conflict"
    assert resume_provider.requests == [] and _snapshot(tmp_path) == before


def test_polished_review_is_a_separate_mode_and_cannot_run_fresh(tmp_path):
    provider = ScriptedProvider((JUDGE_TASK, KEEP))
    handler, command, _ = _setup(tmp_path, provider)
    polished = replace(command, polished_review=True)
    before = _snapshot(tmp_path)
    fresh = handler.handle(polished)
    assert (fresh.status, fresh.error_category) == ("failed", "input_invalid")
    assert provider.requests == [] and _snapshot(tmp_path) == before

    result = handler.handle(command)
    assert result.status == "succeeded"
    assert _read(result.manifest_path)["identity"]["review_mode"] == "conditional_local"
    before = _snapshot(tmp_path)
    assert handler.handle(polished).error_category == "artifact_conflict"
    assert handler.verify(polished).error_category == "artifact_conflict"
    assert len(provider.requests) == 1 and _snapshot(tmp_path) == before


@pytest.mark.parametrize("accepted", [True, False], ids=["accepted-refinement", "exhausted-refinement"])
def test_publication_failure_replay_and_final_reuse_are_zero_call(tmp_path, monkeypatch, accepted):
    refinements = [(REFINER_TASK, _refine("第一项"))] if accepted else [(REFINER_TASK, UNRESOLVED)] * 3
    provider = ScriptedProvider((JUDGE_TASK, _judge_revise()), *refinements)
    handler, command, workspace = _setup(tmp_path, provider)
    monkeypatch.setattr(handler.workflow.artifacts, "publish_json_bundle", _fail_publication)
    assert handler.handle(command).error_category == "publication_failed"
    assert len(provider.requests) == 1 + len(refinements)
    assert not (workspace / "bilingual_postprocessing_manifest.json").exists()

    resume_provider = ScriptedProvider()
    resumed_handler = _handler(tmp_path, resume_provider)
    result = resumed_handler.handle(command)
    assert (result.status, result.provider_calls) == ("succeeded", 0)
    assert result.checkpoint_reuse_count >= 1
    report = _read(result.report_path)
    window, = report["windows"]
    assert window["request_count"] == len(provider.requests)
    assert window["retained_initial_draft"] is (not accepted)
    assert report["semantic_review"] == "not_run"
    if accepted:
        cue, = _read(result.draft_path)["cues"]
        assert cue["chinese_text"] == "第一项"
    else:
        assert report["editorial_generation"] == "partial_unresolved"
        _assert_initial_text_kept(workspace)

    before = _snapshot(tmp_path)
    reused = resumed_handler.handle(command)
    assert (reused.status, reused.provider_calls) == ("reused", 0)
    assert resume_provider.requests == [] and _snapshot(tmp_path) == before

    class ForbiddenProvider:
        @property
        def identity(self):
            pytest.fail("provider identity lookup on verify")

        def translate(self, call):
            pytest.fail("provider request on verify")

    verified = _handler(tmp_path, ForbiddenProvider()).verify(command)
    assert (verified.status, verified.provider_calls) == ("reused", 0)
    assert _snapshot(tmp_path) == before
