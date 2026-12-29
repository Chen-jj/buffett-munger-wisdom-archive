"""Offline pause-lead integration through the public chunking handler."""

from dataclasses import replace
import hashlib
import json

import pytest

from archive_core.interfaces.bilingual import MediaBoundaryDTO, ReadingBudgetDTO, SourceChunkDTO, SourceChunkPlanDTO
from srt_processing.interfaces.source_chunking import SourceChunkingCommand, build_source_chunking_handler
from tests.srt_processing.test_source_chunking import Analyzer, alignment


class Stub:
    identity = {"provider": "stub", "model": "gpt-6.3-astra", "reasoning_effort": "medium", "prompt_version": "test.v1"}

    def __init__(self, action="keep", count=0, *, raw=None):
        self.calls = []
        self.action, self.count, self.raw = action, count, raw

    def decide(self, batch):
        self.calls.append(batch)
        if self.raw is not None:
            return self.raw
        return json.dumps({"decisions": [{"id": item["id"], "action": self.action,
                                          "prefix_word_count": self.count, "reason": "fixture"} for item in batch]})


def prepare(root, source):
    workspace = root / "synthetic_test_source"
    workspace.mkdir()
    (workspace / "video.mp4").write_bytes(b"media")
    sha = hashlib.sha256(b"media").hexdigest()
    path = workspace / "source_alignment.json"
    data = json.dumps(source.to_dict()).encode()
    path.write_bytes(data)
    media = workspace / "media_boundary.json"
    media.write_text(json.dumps(MediaBoundaryDTO(sha, source.audio_duration_ms, None).to_dict()))
    manifest = workspace / "transcription_manifest.json"
    manifest.write_text(json.dumps({
        "schema_version": "transcription.audio-vad-asr-cache.v1", "workflow": {"status": "succeeded"},
        "asset": {"source": "synthetic", "group": "test", "item": "source"},
        "records": {"source_alignment": {"status": "succeeded", "path": str(path), "size_bytes": len(data),
                                         "sha256": hashlib.sha256(data).hexdigest()},
                    "audio": {"provenance": {"video_sha256": sha}}},
    }))
    return SourceChunkingCommand("synthetic:test:source", str(manifest), str(media))


def run(root, command, stub, *, reused=False):
    handler = build_source_chunking_handler(output_root=str(root), analyzer=Analyzer(), preprocessor=stub)
    result = handler.handle(command)
    assert result.status == ("reused" if reused else "succeeded"), result
    if reused:
        assert result.writes == result.analyzer_calls == 0
    workspace = root / "synthetic_test_source"
    plan = SourceChunkPlanDTO.from_dict(json.loads((workspace / "source_chunks.json").read_bytes()))
    return plan, json.loads((workspace / "source_chunking_report.json").read_bytes())["pause_lead"]


@pytest.mark.parametrize("gap,k,spoken,n,candidate", [
    (2499, 1, 200, 5, False), (2500, 1, 200, 5, True), (2500, 2, 200, 5, True),
    (2500, 3, 200, 5, False), (2500, 1, 2100, 5, True), (2500, 2, 200, 3, True),
])
def test_physical_screening_includes_short_sentences_and_long_prefixes(tmp_path, gap, k, spoken, n, candidate):
    tokens = "And then we went home.".split()[:n]
    times = [(0, spoken)]
    for i in range(1, n):
        start = times[-1][1] + (gap if i == k else 0)
        times.append((start, start + 500))
    stub = Stub()
    plan, records = run(tmp_path, prepare(tmp_path, alignment([(tokens, times)])), stub)
    assert bool(stub.calls) == bool(records) == candidate
    if spoken == 200:
        assert not plan.analyzed_sentence_ids
    if candidate:
        item, = stub.calls[0]
        assert item["id"] == "s1" and item["total_words"] == n
        pause, = item["syntax_hints"]["pauses"]
        assert pause["prefix_word_count"] == k and pause["gap_ms"] == gap
        assert pause["prefix_spoken_duration_ms"] == spoken + (k - 1) * 500


def test_multi_pause_indices_context_and_chained_false_start(tmp_path):
    source = alignment([(["Earlier."], [(0, 1000)]),
                        (["And", "it's", "we", "went", "home."],
                         [(2000, 2200), (6300, 6500), (8550, 8750), (10249, 10500), (10500, 11000)]),
                        (["Later."], [(12000, 13000)])])
    stub = Stub("omit_prefix", 2)
    plan, records = run(tmp_path, prepare(tmp_path, source), stub)
    item, = stub.calls[0]
    assert item["indexed_sentence"] == "[0] And [PAUSE 4.10s] [1] it's [PAUSE 2.05s] [2] we [3] went [4] home."
    assert (item["prev_sentence"], item["next_sentence"]) == ("Earlier.", "Later.")
    assert item["syntax_hints"]["prefix_classes"][0] == "DISC/CONJ"
    assert [p["gap_ms"] for p in item["syntax_hints"]["pauses"]] == [4100, 2050]
    assert item["syntax_hints"]["pauses"][0]["relations_at_pause"] == ["ordinary"]
    assert not item["syntax_hints"]["pauses"][0]["inside_protected_span"]
    assert records[0]["action"] == "omit_prefix"
    assert plan.omitted_word_ranges == (("w2", "w3"),)
    assert [c.english_text for c in plan.chunks] == ["Earlier.", "we went home.", "Later."]


def lead(spoken=200):
    return alignment([(["I", "went", "back", "home."], [(0, spoken), (3500, 3800), (3800, 4100), (4100, 5000)])])


@pytest.mark.parametrize("spoken,effective", [(999, True), (1000, False)])
def test_trim_only_moves_display_start_below_one_second(tmp_path, spoken, effective):
    source = lead(spoken)
    plan, records = run(tmp_path, prepare(tmp_path, source), Stub("trim_start", 1))
    chunk, = plan.chunks
    assert records[0]["action"] == ("trim_start" if effective else "keep")
    assert chunk.english_text == source.sentences[0].text and not plan.omitted_word_ranges
    assert chunk.start_ms == (3500 if effective else 0)
    if effective:
        assert chunk.source_start_ms == 0


def test_sentence_trim_still_allows_a_second_long_pause(tmp_path):
    source = alignment([("And so we went home.".split(),
                         [(0, 200), (2700, 2900), (5400, 5600), (5600, 5900), (5900, 6200)])])
    plan, _ = run(tmp_path, prepare(tmp_path, source), Stub("trim_start", 2))
    chunk, = plan.chunks
    assert (chunk.source_start_ms, chunk.start_ms) == (0, 5400)


def non_initial_trim(*, prefix=((1000, 1500), (2999, 3498)), body=((6000, 6200), (6200, 6400), (6400, 6834)),
                     start=6000, original=None):
    times = [(0, 900), *prefix, *body, (7000, 8000)]
    source = alignment([(["word"] * len(times), times)])

    def chunk(number, words):
        return SourceChunkDTO(f"k{number}", tuple(w.id for w in words), ("s1",), " ".join(w.text for w in words),
                              words[0].start_ms, words[-1].end_ms, ReadingBudgetDTO(7, 7, 0), ())

    # Keep a following chunk in the same sentence to test the chunk-local remainder.
    middle = replace(chunk(2, source.words[1:-1]), start_ms=start,
                     source_start_ms=prefix[0][0] if original is None else original)
    plan = SourceChunkPlanDTO("synthetic:test:source", "a" * 64, MediaBoundaryDTO("b" * 64, 9000, None),
                              {"version": "test"}, Analyzer.identity,
                              (chunk(1, source.words[:1]), middle, chunk(3, source.words[-1:])), (), ())
    return source, plan


@pytest.mark.parametrize("prefix", [((2501, 3500),), ((1000, 1500), (2999, 3498))])
def test_non_initial_trim_contract_accepts_limit_values(prefix):
    source, plan = non_initial_trim(prefix=prefix)
    plan.validate_against_alignment(source)


@pytest.mark.parametrize("changes", [
    pytest.param({"prefix": ((1000, 1500), (2999, 3499))}, id="spoken-1000"),
    pytest.param({"prefix": ((1000, 1500), (3000, 3499))}, id="internal-gap-1500"),
    pytest.param({"prefix": ((2502, 3501),)}, id="pause-2499"),
    pytest.param({"prefix": ((1000, 1100), (2100, 2200), (3200, 3500))}, id="three-word-prefix"),
    pytest.param({"body": ((6000, 6400), (6400, 6834))}, id="two-words-left-in-chunk"),
    pytest.param({"body": ((6000, 6200), (6200, 6400), (6400, 6833))}, id="remaining-duration-833"),
    pytest.param({"start": 5999}, id="forged-display-start"),
    pytest.param({"original": 1001}, id="forged-source-start"),
])
def test_non_initial_trim_contract_rejects_invalid_anchors(changes):
    source, plan = non_initial_trim(**changes)
    with pytest.raises(ValueError, match="invalid trimmed .*start"):
        plan.validate_against_alignment(source)


@pytest.mark.parametrize("action,count", [("omit_prefix", 1), ("trim_start", 1), ("omit_sentence", 0)])
def test_fragment_can_only_be_omitted_as_a_whole(tmp_path, action, count):
    source = alignment([(["Uh", "well", "um."], [(0, 200), (2900, 3100), (3100, 3300)]),
                        (["Finished."], [(4500, 5700)])])
    plan, records = run(tmp_path, prepare(tmp_path, source), Stub(action, count))
    omit = action == "omit_sentence"
    assert records[0]["action"] == (action if omit else "keep")
    assert plan.omitted_word_ranges == ((("w1", "w2", "w3"),) if omit else ())
    assert [c.english_text for c in plan.chunks] == (["Finished."] if omit else ["Uh well um.", "Finished."])


@pytest.mark.parametrize("stub", [
    Stub("omit_sentence"), Stub("omit_prefix", 3), Stub("trim_start", 0), Stub(raw="{"),
    Stub(raw=json.dumps({"decisions": [{"id": "s9", "action": "omit_prefix", "prefix_word_count": 1, "reason": "x"}]})),
])
def test_invalid_actions_or_provider_output_warn_and_keep(tmp_path, stub):
    source = lead()
    plan, records = run(tmp_path, prepare(tmp_path, source), stub)
    assert records[0]["action"] == "keep" and records[0]["warning"]
    assert not plan.omitted_word_ranges
    assert plan.chunks[0].english_text == source.sentences[0].text and plan.chunks[0].start_ms == 0


def test_trim_cannot_delay_the_subject_past_a_second_shorter_pause(tmp_path):
    source = alignment([(["But", "she", "came", "back", "later."],
                         [(0, 200), (3100, 3300), (5000, 5400), (5400, 5800), (5800, 6300)])])
    plan, records = run(tmp_path, prepare(tmp_path, source), Stub("trim_start", 2))
    assert records[0]["action"] == "keep" and records[0]["warning"] == "pause_lead.guard"
    assert plan.chunks[0].start_ms == 0
    assert not plan.omitted_word_ranges


@pytest.mark.parametrize("action,text", [("omit_prefix", "And they went home."), ("trim_start", "I went back home.")])
def test_preprocessing_releases_seven_second_budget_before_dp(tmp_path, action, text):
    source = alignment([(text.split(), [(0, 500), (5000, 6000), (6000, 7000), (7000, 8500)])])
    command = prepare(tmp_path, source)
    baseline, _ = run(tmp_path, command, Stub())
    assert len(baseline.chunks) == 2
    stub = Stub(action, 1)
    stub.identity = {**stub.identity, "prompt_version": "test.v2"}
    plan, _ = run(tmp_path, replace(command, overwrite=True), stub)
    chunk, = plan.chunks
    assert (chunk.start_ms, chunk.base_end_ms) == (5000, 8500)
    assert chunk.english_text == ("they went home." if action == "omit_prefix" else text)
    assert plan.omitted_word_ranges == ((("w1",),) if action == "omit_prefix" else ())


def test_fresh_handlers_reuse_stage_and_sentence_cache_without_mutating_alignment(tmp_path):
    command = prepare(tmp_path, lead())
    workspace = tmp_path / "synthetic_test_source"
    path = workspace / "source_alignment.json"
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    stub = Stub("trim_start", 1)
    plan, records = run(tmp_path, command, stub)
    assert len(stub.calls) == 1
    manifest_path = workspace / "source_chunking_manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    assert manifest["identity"]["pause_lead"] == stub.identity
    assert manifest["identity"]["pause_cache_keys"] == [records[0]["cache_key"]]
    assert manifest["execution"]["preprocessor_calls"] == 1
    for overwrite in (False, True):
        cold = Stub()
        again, _ = run(tmp_path, replace(command, overwrite=overwrite), cold, reused=not overwrite)
        assert not cold.calls and again == plan
        assert hashlib.sha256(path.read_bytes()).hexdigest() == before == plan.source_alignment_sha256
    execution = json.loads(manifest_path.read_bytes())["execution"]
    assert execution["preprocessor_calls"] == 0 and execution["pause_cache_hits"] == 1


def test_unique_candidates_are_batched_by_24_and_reports_stay_in_source_order(tmp_path):
    specs = []
    for i in range(25):
        start = i * 5000
        specs.append((["Page", str(i + 1)], [(start, start + 250), (start + 3000, start + 4000)]))
    stub = Stub()
    _, records = run(tmp_path, prepare(tmp_path, alignment(specs)), stub)
    assert sorted(map(len, stub.calls)) == [1, 24]
    assert [row["id"] for row in records] == [f"s{i + 1}" for i in range(25)]
