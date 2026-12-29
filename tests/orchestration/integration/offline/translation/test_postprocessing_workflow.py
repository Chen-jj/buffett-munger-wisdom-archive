"""Conditional review, guardrail retries and authoritative SRT export through local stores."""

from dataclasses import replace
import json
from pathlib import Path

import pytest

from archive_core.interfaces import SourceAlignmentDTO
from archive_core.interfaces.bilingual import (
    ChunkTranslationResultDTO,
    FinalBilingualDraftDTO,
    SourceChunkPlanDTO,
)
from quality_inspection.application.inputs import load_qc_inputs
from quality_inspection.domain.redlines import evaluate_r11_severe_internal_pause
from quality_inspection.infrastructure.local import LocalQualityArtifactStore
from srt_processing.infrastructure.codec import Pysubs2SrtCodec
from srt_processing.interfaces import SrtProcessingCommand, build_srt_processing_handler
from tests.orchestration.integration.offline.translation.workflow_support import (
    Clock,
    OutOfRangeMeasurer,
    Provider,
    postprocessing_source,
    prepared,
)
from translation.domain import ProviderIdentity, ProviderResponse, ProviderStatus
from translation.interfaces import BilingualPostprocessingCommand, build_bilingual_postprocessing_handler


JUDGE = "bilingual_postprocessing_judge"
REFINER = "bilingual_postprocessing_refiner"


class ReviewProvider:
    identity = ProviderIdentity("fake-review", "fixed", {})

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def translate(self, call):
        position = len(self.calls)
        self.calls.append(call)
        if position >= len(self.responses):
            pytest.fail("unexpected postprocessing request")
        assert call.max_attempts == 1
        return ProviderResponse(ProviderStatus.COMPLETED, self.responses[position], 1)


def prepare_review(tmp_path, words, translations, *responses, frame_timestamps_us=None):
    inputs = postprocessing_source(words, frame_timestamps_us=frame_timestamps_us)
    return prepare_review_inputs(tmp_path, inputs, translations, *responses)


def prepare_review_inputs(tmp_path, inputs, translations, *responses):
    initial, command, _, workspace = prepared(
        tmp_path,
        inputs=inputs,
        provider=Provider(translations),
    )
    assert initial.handle(command).status == "succeeded"
    provider = ReviewProvider(responses)
    review = build_bilingual_postprocessing_handler(
        output_root=initial.workflow.output_root, provider=provider, clock=Clock(),
        measurer_factory=lambda _: OutOfRangeMeasurer(),
    )
    post_command = BilingualPostprocessingCommand(
        command.asset_id,
        command.transcription_manifest_path,
        command.source_chunking_manifest_path,
        str(workspace / "translation_manifest.json"),
    )
    return review, post_command, provider, workspace


def read_json(workspace, name):
    return json.loads((workspace / name).read_bytes())


def assert_initial_cues_preserved(workspace, draft):
    chunks = read_json(workspace, "source_chunks.json")["chunks"]
    translations = read_json(workspace, "translation_result.json")["chunks"]
    assert [
        (cue["word_ids"], cue["sentence_ids"], cue["english_text"], cue["chinese_text"],
         cue["initial_chunk_ids"], cue["start_ms"], cue["base_end_ms"])
        for cue in draft["cues"]
    ] == [
        (chunk["word_ids"], chunk["sentence_ids"], chunk["english_text"], translation["translated_text"],
         [chunk["id"]], chunk["start_ms"], chunk["base_end_ms"])
        for chunk, translation in zip(chunks, translations, strict=True)
    ]
    assert draft["omitted_cues"] == []


def test_trimmed_display_start_survives_draft_publication_and_reuse(tmp_path):
    alignment, plan = postprocessing_source((
        ("We", 0, 240, 1, 1), ("kept", 3200, 3600, 1, 1),
        ("the", 3600, 3800, 1, 1), ("shares.", 3800, 4800, 1, 1),
    ))
    chunk, = plan.chunks
    trimmed = replace(chunk, source_start_ms=chunk.start_ms, start_ms=alignment.words[1].start_ms)
    plan = replace(plan, chunks=(trimmed,))
    plan.validate_against_alignment(alignment)
    handler, command, provider, workspace = prepare_review_inputs(
        tmp_path, (alignment, plan), {"k1": "我们保留了股份"},
    )

    outcome = handler.handle(command)

    assert outcome.status == "succeeded", outcome
    draft = read_json(workspace, "final_bilingual_draft.json")
    assert_initial_cues_preserved(workspace, draft)
    assert draft["cues"][0]["start_ms"] == 3200
    assert handler.handle(command).status == "reused"
    assert handler.verify(command).status == "reused"
    assert provider.calls == []

    codec = Pysubs2SrtCodec()
    exporter = build_srt_processing_handler(output_root=handler.workflow.output_root, codec=codec, clock=Clock())
    export = exporter.handle(SrtProcessingCommand(command.asset_id, outcome.manifest_path))
    assert export.status == "succeeded"
    for path in (export.english_srt_path, export.chinese_srt_path, export.bilingual_srt_path):
        cue, = codec.decode(Path(path).read_bytes())
        assert (cue.start_ms, cue.end_ms) == (3200, 4800)


def test_non_initial_trim_survives_recut_display_merge_export_and_pause_inspection(tmp_path, monkeypatch):
    alignment, plan = postprocessing_source((
        ("Sales", 0, 500, 1, 1), ("rose", 600, 1200, 1, 1),
        ("in", 1300, 1500, 1, 2), ("our", 4700, 5000, 1, 2),
        ("new", 5100, 5500, 1, 2), ("stores", 5600, 6900, 1, 2),
        ("last", 7100, 8000, 1, 2), ("year.", 8100, 8700, 1, 3),
    ))
    first, middle, last = plan.chunks
    trimmed = replace(middle, source_start_ms=middle.start_ms, start_ms=alignment.words[3].start_ms)
    plan = replace(plan, chunks=(first, trimmed, last))
    plan.validate_against_alignment(alignment)
    judge = {
        "decision": "adjust_boundary", "target_chunk_ids": ["k3"],
        "guidance": "Keep last year together.", "reason": "The final cue is too short.",
    }
    recut = boundary_response(("w1", "w2"), ("w3", "w6"), ("w7", "w8"))
    merge = {"groups": [{
        "group_id": "g1", "action": "merge",
        "merges": [{"chunk_ids": ["c2", "c3"], "chinese_text": "去年在我们的新店", "reason": "Same sentence."}],
    }]}
    monkeypatch.setattr(OutOfRangeMeasurer, "measure_width", lambda self, text: len(text) * 5)
    handler, command, provider, _ = prepare_review_inputs(
        tmp_path, (alignment, plan), {"k1": "销售额上涨", "k2": "在我们的新店", "k3": "去年"}, judge, recut, merge,
    )

    outcome = handler.handle(command)

    assert outcome.status == "succeeded", outcome
    review, _, display = [call.request.to_dict() for call in provider.calls]
    assert review["cues"][1]["start_ms"] == 4700
    # The untrimmed pair spans 7400 ms and would exceed the 7 s display limit.
    assert display["groups"][0]["eligible_pairs"] == [["c2", "c3"]]
    assert handler.verify(command).status == "reused"

    root = handler.workflow.output_root
    exporter = build_srt_processing_handler(output_root=root, codec=Pysubs2SrtCodec(), clock=Clock())
    export = exporter.handle(SrtProcessingCommand(command.asset_id, outcome.manifest_path))
    assert export.status == "succeeded", export
    qc = load_qc_inputs(command.asset_id, export.manifest_path, LocalQualityArtifactStore(), root)
    _, left, right = qc.cues
    assert left.word_ids == ("w3", "w4", "w5", "w6") and right.word_ids == ("w7", "w8")
    assert (left.start_ms, right.start_ms) == (4700, 7100)
    assert left.chinese_display_group_id == right.chinese_display_group_id == "dg1"
    for track in ("english", "bilingual"):
        assert [(cue.start_ms, cue.end_ms) for cue in qc.srt_tracks[track]] == [(0, 1200), (4700, 6900), (7100, 8700)]
    _, chinese = qc.srt_tracks["chinese"]
    assert (chinese.start_ms, chinese.end_ms, chinese.text) == (4700, 8700, "去年在我们的新店")
    untrimmed = replace(left, start_ms=middle.start_ms)
    findings, _ = evaluate_r11_severe_internal_pause(qc.alignment_data, (untrimmed,))
    assert [finding.cue_id for finding in findings] == ["c2"]
    assert evaluate_r11_severe_internal_pause(qc.alignment_data, qc.cues) == ((), ())


def test_untriggered_draft_preserves_every_cue_and_reports_reading_warnings(tmp_path):
    words = (
        ("No.", 0, 600, 1, 1),
        ("That", 620, 820, 2, 2),
        ("seems", 880, 1100, 2, 2),
        ("reasonable.", 1140, 1620, 2, 2),
        ("We", 1640, 1950, 3, 3),
        ("changed", 2060, 2480, 3, 3),
        ("our", 2650, 2890, 3, 3),
        ("minds.", 3130, 4040, 3, 3),
        ("Right.", 4200, 5400, 4, 4),
    )
    translations = {
        "k1": "不。", "k2": "这听起来合理。", "k3": "我们经过认真考虑以后终于改变了原来的想法", "k4": "对。",
    }
    handler, command, provider, workspace = prepare_review(
        tmp_path, words, translations, frame_timestamps_us=tuple(range(0, 5400000, 40000)),
    )

    outcome = handler.handle(command)

    assert outcome.status == "succeeded" and outcome.provider_calls == 0
    assert provider.calls == []
    draft = read_json(workspace, "final_bilingual_draft.json")
    assert_initial_cues_preserved(workspace, draft)
    assert [cue["final_end_ms"] for cue in draft["cues"]] == [600, 1620, 4040, 5400]
    report = read_json(workspace, "bilingual_postprocessing_report.json")
    assert report["total_initial_chunks"] == 4 and report["triggered_chunks"] == 0
    assert report["trigger_counts"] == {} and report["windows"] == []
    assert report["editorial_generation"] == "completed" and report["semantic_review"] == "not_run"
    assert report["diagnostics"] == draft["diagnostics"]
    assert outcome.warning_count == len(report["diagnostics"]) == 5
    assert {(row["cue_id"], row["code"]) for row in report["diagnostics"]} == {
        ("c1", "minimum_duration"), ("c1", "short_gap"), ("c2", "english_cps"),
        ("c2", "short_gap"), ("c3", "chinese_length"),
    }


@pytest.mark.parametrize(
    ("decision", "adjust_next_chinese"),
    [("keep", False), ("omit", False), ("omit", True)],
    ids=["causal-keep", "direct-omit", "omit-and-revise-next"],
)
def test_hesitation_decision_controls_refinement_and_srt_projection(tmp_path, decision, adjust_next_chinese):
    keep = decision == "keep"
    next_words = ("We", "cut", "costs.") if keep else ("Let's", "move", "on.")
    next_chinese = "我们削减了成本。" if keep else "所以我们进入下个话题。"
    words = (
        ("Sales", 0, 500, 1, 1), ("fell.", 510, 1200, 1, 1),
        ("So", 1400, 1640, 2, 2),
        (next_words[0], 4001, 4350, 3, 3), (next_words[1], 4510, 4810, 3, 3),
        (next_words[2], 5000, 5400, 3, 3),
    )
    reason = "Links the decline in sales to the cost cut." if keep else "Filler before a topic transition."
    judge = {"decision": decision, "adjust_next_chinese": adjust_next_chinese, "reason": reason}
    revised = "接下来谈下个话题。"
    responses = [judge]
    if adjust_next_chinese:
        responses.append({"status": "proposed", "revisions": [{"chunk_id": "k3", "translated_text": revised}]})
    handler, command, provider, workspace = prepare_review(
        tmp_path, words, {"k1": "销量下滑了。", "k2": "所以", "k3": next_chinese}, *responses,
    )

    outcome = handler.handle(command)

    assert outcome.status == "succeeded" and outcome.provider_calls == len(responses)
    requests = [call.request.to_dict() for call in provider.calls]
    assert [request["task"] for request in requests] == ([JUDGE, REFINER] if adjust_next_chinese else [JUDGE])
    assert requests[0]["triggers"] == [
        {"code": "T8", "chunk_id": "k2", "base_duration_ms": 240, "silence_gap_ms": 2361},
    ]
    if adjust_next_chinese:
        assert requests[1]["mode"] == "revise_text"
        assert [cue["chunk_id"] for cue in requests[1]["cues"]] == ["k3"]
        assert "words" not in requests[1]
    report = read_json(workspace, "bilingual_postprocessing_report.json")
    window, = report["windows"]
    assert window["judge_decision"]["decision"] == decision
    assert window["judge_attempt_count"] == 1 and window["refiner_attempt_count"] == int(adjust_next_chinese)
    assert window["retained_initial_draft"] is False and window["errors"] == []
    assert report["editorial_generation"] == "completed"

    draft_data = read_json(workspace, "final_bilingual_draft.json")
    if keep:
        assert_initial_cues_preserved(workspace, draft_data)
    else:
        assert draft_data["omitted_cues"] == [{
            "word_ids": ["w3"],
            "sentence_ids": ["s2"],
            "english_text": "So",
            "initial_chinese_text": "所以",
            "initial_chunk_ids": ["k2"],
            "start_ms": 1400,
            "end_ms": 1640,
            "reason": reason,
        }]
    draft = FinalBilingualDraftDTO.from_dict(draft_data)
    draft.validate_against_inputs(
        SourceAlignmentDTO.from_dict(read_json(workspace, "source_alignment.json")),
        SourceChunkPlanDTO.from_dict(read_json(workspace, "source_chunks.json")),
        ChunkTranslationResultDTO.from_dict(read_json(workspace, "translation_result.json")),
    )

    codec = Pysubs2SrtCodec()
    exporter = build_srt_processing_handler(output_root=handler.workflow.output_root, codec=codec, clock=Clock())
    export = exporter.handle(SrtProcessingCommand(command.asset_id, outcome.manifest_path))

    assert export.status == "succeeded" and export.cue_count == (3 if keep else 2)
    expected = [(0, 1200, "Sales fell.", "销量下滑了。")]
    if keep:
        expected.append((1400, 1640, "So", "所以"))
    expected.append((4001, 5400, " ".join(next_words), revised if adjust_next_chinese else next_chinese))
    for path, expected_text in (
        (export.english_srt_path, [en for _, _, en, _ in expected]),
        (export.chinese_srt_path, [zh for _, _, _, zh in expected]),
        (export.bilingual_srt_path, [f"{zh}\n{en}" for _, _, en, zh in expected]),
    ):
        cues = codec.decode(Path(path).read_bytes())
        assert [cue.text for cue in cues] == expected_text
        assert [(cue.start_ms, cue.end_ms) for cue in cues] == [(start, end) for start, end, _, _ in expected]


def test_text_only_window_rejects_judge_boundary_request_without_retry(tmp_path):
    judge = {
        "decision": "adjust_boundary", "target_chunk_ids": ["k1"],
        "guidance": "Try a new cut.", "reason": "A signal needs review.",
    }
    handler, command, provider, workspace = prepare_review(
        tmp_path, (("COVID-19.", 0, 1200, 1, 1),), {"k1": "新冠。"}, judge,
    )

    outcome = handler.handle(command)

    assert outcome.status == "succeeded" and outcome.provider_calls == 1
    call, = provider.calls
    request = call.request.to_dict()
    assert request["task"] == JUDGE and request["permissions"] == ["revise_text"]
    assert "words" not in request
    report = read_json(workspace, "bilingual_postprocessing_report.json")
    window, = report["windows"]
    assert window["triggers"] == ["T6"]
    assert window["judge_attempt_count"] == 1 and window["refiner_attempt_count"] == 0
    assert window["judge_decision"] is None and window["errors"] == ["unauthorized Judge decision"]
    assert window["retained_initial_draft"] is True and report["editorial_generation"] == "partial_unresolved"
    assert_initial_cues_preserved(workspace, read_json(workspace, "final_bilingual_draft.json"))


def boundary_response(*ranges):
    return {
        "status": "proposed",
        "cues": [
            {"first_word_id": first, "last_word_id": last, "translated_text": "修订稿"}
            for first, last in ranges
        ],
        "omitted_word_ranges": [],
    }


@pytest.mark.parametrize(
    ("words", "ranges", "error"),
    [
        pytest.param(
            tuple(
                (word, index * 600, index * 600 + 500, 1, 1 if index < 5 else 2)
                for index, word in enumerate(
                    "We considered several plausible alternatives before reaching our investment decision.".split()
                )
            ),
            (("w1", "w10"),),
            "boundary change worsens English length above 84",
            id="english-length",
        ),
        pytest.param(
            (("Investors", 0, 3500, 1, 1), ("wait.", 3601, 7100, 1, 2)),
            (("w1", "w2"),),
            "boundary change worsens base duration above 7000",
            id="base-duration",
        ),
        pytest.param(
            (("We", 0, 400, 1, 1), ("can", 400, 1200, 1, 1), ("wait.", 1250, 2450, 1, 2)),
            (("w1", "w1"), ("w2", "w3")),
            "boundary change worsens short intra-sentence fragments",
            id="short-fragment",
        ),
    ],
)
def test_boundary_guardrail_errors_are_retried_then_preserve_the_initial_draft(tmp_path, words, ranges, error):
    judge = {
        "decision": "adjust_boundary", "target_chunk_ids": ["k1", "k2"],
        "guidance": "Use a natural cut.", "reason": "The Chinese exceeds the capacity.",
    }
    plan = boundary_response(*ranges)
    handler, command, provider, workspace = prepare_review(
        tmp_path, words, {"k1": "长" * 33, "k2": "等待。"}, judge, plan, plan, plan,
    )

    assert_rejected_refinements(handler, command, provider, workspace, "adjust_boundary", error)


def test_text_only_refinement_cannot_change_source_word_ids(tmp_path):
    judge = {
        "decision": "revise_text", "target_chunk_ids": ["k1"],
        "guidance": "Review the explicit numeric signal.", "reason": "Check the source name.",
    }
    revision = {
        "status": "proposed",
        "revisions": [{"chunk_id": "k1", "translated_text": "新冠。", "word_ids": ["w2"]}],
    }
    handler, command, provider, workspace = prepare_review(
        tmp_path, (("COVID-19.", 0, 1200, 1, 1),), {"k1": "新冠。"}, judge, revision, revision, revision,
    )

    assert_rejected_refinements(handler, command, provider, workspace, "revise_text", "invalid text revision fields")


def assert_rejected_refinements(handler, command, provider, workspace, mode, error):
    outcome = handler.handle(command)

    assert outcome.status == "succeeded" and outcome.provider_calls == 4
    requests = [call.request.to_dict() for call in provider.calls]
    assert [request["task"] for request in requests] == [JUDGE, REFINER, REFINER, REFINER]
    assert [request["mode"] for request in requests[1:]] == [mode] * 3
    assert [request["previous_errors"] for request in requests[1:]] == [[], [error], [error, error]]
    report = read_json(workspace, "bilingual_postprocessing_report.json")
    window, = report["windows"]
    assert window["judge_attempt_count"] == 1 and window["refiner_attempt_count"] == 3
    assert window["request_count"] == 4 and window["errors"] == [error] * 3
    assert window["retained_initial_draft"] is True
    assert report["editorial_generation"] == "partial_unresolved" and report["semantic_review"] == "not_run"
    assert_initial_cues_preserved(workspace, read_json(workspace, "final_bilingual_draft.json"))


def test_legal_boundary_revision_rebuilds_english_and_timing_from_source_words(tmp_path):
    words = (("Keep", 0, 650, 1, 1), ("going.", 750, 2350, 1, 2))
    judge = {
        "decision": "adjust_boundary", "target_chunk_ids": ["k1", "k2"],
        "guidance": "Join the phrase.", "reason": "The original sentence starts with a short fragment.",
    }
    handler, command, provider, workspace = prepare_review(
        tmp_path, words, {"k1": "继续", "k2": "走。"}, judge, boundary_response(("w1", "w2")),
    )

    outcome = handler.handle(command)

    assert outcome.status == "succeeded" and outcome.provider_calls == 2 and outcome.cue_count == 1
    judge_request, refiner_request = [call.request.to_dict() for call in provider.calls]
    assert [cue["chunk_id"] for cue in judge_request["cues"]] == ["k1", "k2"]
    assert [cue["chunk_id"] for cue in refiner_request["cues"]] == ["k1", "k2"]
    assert refiner_request["mode"] == "adjust_boundary"
    draft = read_json(workspace, "final_bilingual_draft.json")
    cue, = draft["cues"]
    assert cue["word_ids"] == ["w1", "w2"] and cue["initial_chunk_ids"] == ["k1", "k2"]
    assert (cue["english_text"], cue["chinese_text"]) == ("Keep going.", "修订稿")
    assert (cue["start_ms"], cue["base_end_ms"], cue["final_end_ms"]) == (0, 2350, 2350)
    report = read_json(workspace, "bilingual_postprocessing_report.json")
    window, = report["windows"]
    assert window["triggers"] == ["T3"] and window["retained_initial_draft"] is False
    assert report["editorial_generation"] == "completed"


def test_single_chunk_t3_target_recuts_source_sentence_and_exports_all_srts(tmp_path):
    words = (
        ("We", 0, 500, 1, 1), ("can", 600, 1100, 1, 2), ("wait", 1200, 2300, 1, 2),
        ("until", 2400, 2800, 1, 3), ("tomorrow.", 2900, 3700, 1, 3),
    )
    judge = {
        "decision": "adjust_boundary", "target_chunk_ids": ["k1"],
        "guidance": "Move 'can' into the first cue.", "reason": "The sentence starts with a short fragment.",
    }
    recut = {
        "status": "proposed",
        "cues": [
            {"first_word_id": "w1", "last_word_id": "w2", "translated_text": "我们可以"},
            {"first_word_id": "w3", "last_word_id": "w3", "translated_text": "等"},
            {"first_word_id": "w4", "last_word_id": "w5", "translated_text": "到明天。"},
        ],
        "omitted_word_ranges": [],
    }
    handler, command, provider, workspace = prepare_review(
        tmp_path, words, {"k1": "我们", "k2": "可以等", "k3": "到明天。"}, judge, recut,
    )

    outcome = handler.handle(command)

    assert outcome.status == "succeeded" and outcome.provider_calls == 2
    judge_request, refiner_request = [call.request.to_dict() for call in provider.calls]
    assert judge_request["triggers"] == [
        {"code": "T3", "chunk_id": "k1", "base_duration_ms": 500, "split_sentence_ids": ["s1"]},
    ]
    assert refiner_request["judge_decision"]["target_chunk_ids"] == ["k1"]
    assert refiner_request["boundary_chunk_ids"] == ["k1", "k2", "k3"]
    report = read_json(workspace, "bilingual_postprocessing_report.json")
    window, = report["windows"]
    assert window["refiner_attempt_count"] == 1
    assert window["retained_initial_draft"] is False and window["errors"] == []

    draft = read_json(workspace, "final_bilingual_draft.json")
    alignment = read_json(workspace, "source_alignment.json")
    assert [wid for cue in draft["cues"] for wid in cue["word_ids"]] == [word["id"] for word in alignment["words"]]
    assert [cue["word_ids"] for cue in draft["cues"]] == [["w1", "w2"], ["w3"], ["w4", "w5"]]
    assert [cue["initial_chunk_ids"] for cue in draft["cues"]] == [["k1", "k2"], ["k2"], ["k3"]]
    assert draft["omitted_cues"] == []
    expected = [(0, 1100, "We can", "我们可以"), (1200, 2300, "wait", "等"), (2400, 3700, "until tomorrow.", "到明天。")]
    assert [(cue["start_ms"], cue["final_end_ms"], cue["english_text"], cue["chinese_text"])
            for cue in draft["cues"]] == expected

    codec = Pysubs2SrtCodec()
    exporter = build_srt_processing_handler(output_root=handler.workflow.output_root, codec=codec, clock=Clock())
    export = exporter.handle(SrtProcessingCommand(command.asset_id, outcome.manifest_path))

    assert export.status == "succeeded" and export.cue_count == 3
    for path, expected_text in (
        (export.english_srt_path, [en for _, _, en, _ in expected]),
        (export.chinese_srt_path, [zh for _, _, _, zh in expected]),
        (export.bilingual_srt_path, [f"{zh}\n{en}" for _, _, en, zh in expected]),
    ):
        cues = codec.decode(Path(path).read_bytes())
        assert [cue.text for cue in cues] == expected_text
        assert [(cue.start_ms, cue.end_ms) for cue in cues] == [(start, end) for start, end, _, _ in expected]
