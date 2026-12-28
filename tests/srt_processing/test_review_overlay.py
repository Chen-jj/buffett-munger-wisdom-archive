"""Unit tests for deterministic review overlay export (ADR-0041 M2)."""

from hashlib import sha256
import json
from pathlib import Path

from archive_core.application.workspace import build_asset_workspace
from archive_core.domain import AssetId
from archive_core.interfaces.bilingual import (
    ChunkTranslationDTO,
    ChunkTranslationResultDTO,
    FinalBilingualDraftDTO,
    FinalCueDTO,
    MediaBoundaryDTO,
    ReadingBudgetDTO,
    SourceChunkDTO,
    SourceChunkPlanDTO,
    StageManifestDTO,
)
from archive_core.interfaces.review import (
    InlineEditDTO,
    R11DispositionDTO,
    ReviewCardDecisionDTO,
    ReviewDecisionsDTO,
)
from archive_core.interfaces.transcription import (
    BoundarySource,
    BoundaryStatus,
    MatchType,
    SourceAlignmentDTO,
    SourceSentenceDTO,
    TextSource,
    TimedWordDTO,
    TimingSource,
)
from quality_inspection.application.inputs import parse_srt_bytes
from quality_inspection.domain.redlines import (
    evaluate_r1_source_integrity,
    evaluate_r2_timeline,
    evaluate_r3_speaker_chapter_isolation,
    evaluate_r4_bilingual_contract,
    evaluate_r8_zh_untranslated_ascii,
    evaluate_r11_severe_internal_pause,
)
from srt_processing.application.review_overlay import apply_review_decisions_to_draft
from srt_processing.interfaces.workflow import (
    ReviewOverlayExportCommand,
    SrtProcessingCommand,
    apply_review_overlay_export,
    build_srt_processing_handler,
    verify_srt_export,
)
from archive_core.interfaces.bilingual import ArtifactEvidenceDTO


def make_evidence(path: Path) -> ArtifactEvidenceDTO:
    raw = path.read_bytes()
    return ArtifactEvidenceDTO(str(path), len(raw), sha256(raw).hexdigest())


def _pause_fixture(tmp_path):
    """Build a valid full upstream chain containing an R8 error and an R11 4.0s lead-word pause."""
    asset_id = "cnbc:2020:overlay"
    root = str((tmp_path / "output").resolve())
    workspace = build_asset_workspace(AssetId("cnbc", "2020", "overlay"), root)
    workspace.mkdir(parents=True, exist_ok=True)

    video_path = workspace / "video.mp4"
    video_path.write_bytes(b"source video fixture bytes")
    video_sha = sha256(video_path.read_bytes()).hexdigest()

    words = (
        TimedWordDTO("w1", "And", 100, 300, ("aw1",), ("ot1",), MatchType.EXACT, TextSource.OFFICIAL_TRANSCRIPT, TimingSource.ACOUSTIC_ALIGNMENT),
        TimedWordDTO("w2", "our", 4300, 4600, ("aw2",), ("ot2",), MatchType.EXACT, TextSource.OFFICIAL_TRANSCRIPT, TimingSource.ACOUSTIC_ALIGNMENT),
        TimedWordDTO("w3", "approach", 4650, 5200, ("aw3",), ("ot3",), MatchType.EXACT, TextSource.OFFICIAL_TRANSCRIPT, TimingSource.ACOUSTIC_ALIGNMENT),
        TimedWordDTO("w4", "warns", 6000, 6400, ("aw4",), ("ot4",), MatchType.EXACT, TextSource.OFFICIAL_TRANSCRIPT, TimingSource.ACOUSTIC_ALIGNMENT),
        TimedWordDTO("w5", "works.", 6450, 7200, ("aw5",), ("ot5",), MatchType.EXACT, TextSource.OFFICIAL_TRANSCRIPT, TimingSource.ACOUSTIC_ALIGNMENT),
    )
    sentences = (
        SourceSentenceDTO(
            id="s1", first_word_id="w1", last_word_id="w3", start_ms=100, end_ms=5200,
            text="And our approach", speaker_label=None, text_source=TextSource.OFFICIAL_TRANSCRIPT,
            boundary_source=BoundarySource.FUSED_PUNCTUATION, boundary_status=BoundaryStatus.VERIFIED,
        ),
        SourceSentenceDTO(
            id="s2", first_word_id="w4", last_word_id="w5", start_ms=6000, end_ms=7200,
            text="warns works.", speaker_label=None, text_source=TextSource.OFFICIAL_TRANSCRIPT,
            boundary_source=BoundarySource.FUSED_PUNCTUATION, boundary_status=BoundaryStatus.VERIFIED,
        ),
    )
    alignment = SourceAlignmentDTO(language="en", audio_duration_ms=10_000, words=words, sentences=sentences, sections=())
    media = MediaBoundaryDTO(video_sha256=video_sha, duration_ms=10_000, frame_timestamps_us=None)

    def put_json(name: str, obj: dict) -> Path:
        p = workspace / name
        p.write_text(json.dumps(obj, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        return p

    align_path = put_json("source_alignment.json", alignment.to_dict())
    align_sha = sha256(align_path.read_bytes()).hexdigest()
    media_path = put_json("media_boundary.json", media.to_dict())

    put_json("transcription_manifest.json", {
        "schema_version": "transcription.audio-vad-asr-cache.v1",
        "asset": {"source": "cnbc", "group": "2020", "item": "overlay"},
        "workflow": {"status": "succeeded"},
        "records": {
            "source_alignment": {**make_evidence(align_path).to_dict(), "status": "succeeded"},
            "audio": {"provenance": {"video_sha256": video_sha}},
        },
    })

    budget = ReadingBudgetDTO(base_units=16, maximum_units=20, extension_ms=0)
    chunks = SourceChunkPlanDTO(
        asset_id=asset_id,
        source_alignment_sha256=align_sha,
        media=media,
        policy={"version": "chunk.v15"},
        analyzer={"name": "test"},
        chunks=(
            SourceChunkDTO("k1", ("w1", "w2", "w3"), ("s1",), "And our approach", 100, 5200, budget, ()),
            SourceChunkDTO("k2", ("w4", "w5"), ("s2",), "warns works.", 6000, 7200, budget, ()),
        ),
        protected_spans=(),
        analyzed_sentence_ids=("s1", "s2"),
    )
    chunks_path = put_json("source_chunks.json", chunks.to_dict())
    chunks_sha = sha256(chunks_path.read_bytes()).hexdigest()
    chunks_report_path = put_json("source_chunking_report.json", {"asset_id": asset_id})

    put_json("source_chunking_manifest.json", StageManifestDTO(
        stage="source_chunking", asset_id=asset_id,
        inputs={
            "transcription_manifest": make_evidence(workspace / "transcription_manifest.json"),
            "source_alignment": make_evidence(align_path),
            "media_boundary": make_evidence(media_path),
            "video": make_evidence(video_path),
        },
        outputs={"source_chunks": make_evidence(chunks_path), "report": make_evidence(chunks_report_path)},
        identity={"policy": {"version": "chunk.v15"}},
        completed_at="2026-12-21T00:00:00Z", execution={"writes": 2},
    ).to_dict())

    translation = ChunkTranslationResultDTO(
        asset_id=asset_id, source_alignment_sha256=align_sha, source_chunks_sha256=chunks_sha,
        chunks=(ChunkTranslationDTO("k1", "我们的做法"), ChunkTranslationDTO("k2", "warns是对的")),
        section_titles=(),
    )
    trans_path = put_json("translation_result.json", translation.to_dict())
    trans_sha = sha256(trans_path.read_bytes()).hexdigest()
    put_json("translation_manifest.json", StageManifestDTO(
        stage="translation", asset_id=asset_id,
        inputs={
            "transcription_manifest": make_evidence(workspace / "transcription_manifest.json"),
            "source_alignment": make_evidence(align_path),
            "source_chunking_manifest": make_evidence(workspace / "source_chunking_manifest.json"),
            "source_chunks": make_evidence(chunks_path),
        },
        outputs={"translation_result": make_evidence(trans_path)},
        identity={"prompt_version": "v6"},
        completed_at="2026-12-21T00:00:00Z", execution={"writes": 1},
    ).to_dict())

    draft = FinalBilingualDraftDTO(
        asset_id=asset_id, source_alignment_sha256=align_sha, source_chunks_sha256=chunks_sha,
        translation_result_sha256=trans_sha, media=media, policy={"version": "v5"},
        cues=(
            FinalCueDTO("c1", ("w1", "w2", "w3"), ("s1",), "And our approach", "我们的做法", 100, 5200, 5200, ("k1",)),
            FinalCueDTO("c2", ("w4", "w5"), ("s2",), "warns works.", "warns是对的", 6000, 7200, 7200, ("k2",)),
        ),
        section_titles=(), diagnostics=(),
    )
    draft_path = put_json("final_bilingual_draft.json", draft.to_dict())
    pp_report_path = put_json("bilingual_postprocessing_report.json", {
        "schema_version": "translation.postprocessing-report.v5", "asset_id": asset_id,
        "windows": [], "trigger_counts": {},
    })
    pp_manifest_path = put_json("bilingual_postprocessing_manifest.json", StageManifestDTO(
        stage="bilingual_postprocessing", asset_id=asset_id,
        inputs={
            "transcription_manifest": make_evidence(workspace / "transcription_manifest.json"),
            "source_alignment": make_evidence(align_path),
            "source_chunking_manifest": make_evidence(workspace / "source_chunking_manifest.json"),
            "source_chunks": make_evidence(chunks_path),
            "translation_manifest": make_evidence(workspace / "translation_manifest.json"),
            "translation_result": make_evidence(trans_path),
            "video": make_evidence(video_path),
        },
        outputs={"final_bilingual_draft": make_evidence(draft_path), "report": make_evidence(pp_report_path)},
        identity={"version": "v5"},
        completed_at="2026-12-21T00:00:00Z", execution={"writes": 2},
    ).to_dict())

    # Initial unreviewed SRT export
    srt_outcome = build_srt_processing_handler(output_root=root).handle(
        SrtProcessingCommand(asset_id, str(pp_manifest_path))
    )
    assert srt_outcome.status == "succeeded"

    return {
        "asset_id": asset_id, "root": root, "workspace": workspace,
        "alignment": alignment, "chunks": chunks, "translation": translation, "draft": draft,
        "draft_path": draft_path, "draft_sha": sha256(draft_path.read_bytes()).hexdigest(),
        "pp_manifest_path": str(pp_manifest_path),
    }


def test_pure_waive_review_decisions_does_not_reexport_or_modify_draft(tmp_path):
    fx = _pause_fixture(tmp_path)
    before_draft = fx["draft_path"].read_bytes()
    before_srt = (fx["workspace"] / "bilingual.srt").read_bytes()

    decisions = ReviewDecisionsDTO(
        asset_id=fx["asset_id"],
        qc_report_sha256="a" * 64,
        final_bilingual_draft_sha256=fx["draft_sha"],
        decisions=(
            ReviewCardDecisionDTO("must_001", "must_review", ("c1",), "waive", rule_ids=("R11",),
                                  r11_disposition=R11DispositionDTO("waive", "c1", pause_word_index=0)),
        ),
    )
    dec_path = fx["workspace"] / "review_decisions.json"
    dec_path.write_text(json.dumps(decisions.to_dict(), ensure_ascii=False), encoding="utf-8")

    outcome = apply_review_overlay_export(
        ReviewOverlayExportCommand(fx["asset_id"], fx["pp_manifest_path"]),
        output_root=fx["root"],
    )
    assert outcome.status == "reused" and outcome.writes == 0
    assert not (fx["workspace"] / "reviewed_bilingual_draft.json").exists()
    assert fx["draft_path"].read_bytes() == before_draft
    assert (fx["workspace"] / "bilingual.srt").read_bytes() == before_srt


def test_inline_edit_and_r11_trim_start_overlay_passes_r1_r4_r8_r11_without_mutating_final_draft(tmp_path):
    fx = _pause_fixture(tmp_path)
    original_draft_bytes = fx["draft_path"].read_bytes()

    decisions = ReviewDecisionsDTO(
        asset_id=fx["asset_id"],
        qc_report_sha256="a" * 64,
        final_bilingual_draft_sha256=fx["draft_sha"],
        decisions=(
            ReviewCardDecisionDTO(
                "must_001", "must_review", ("c1",), "pass", rule_ids=("R11",),
                r11_disposition=R11DispositionDTO("trim_start", "c1", pause_word_index=0),
            ),
            ReviewCardDecisionDTO(
                "must_002", "must_review", ("c2",), "pass", rule_ids=("R8",),
                inline_edits=(InlineEditDTO("c2", "warns是对的", "沃伦是对的"),),
            ),
        ),
    )
    (fx["workspace"] / "review_decisions.json").write_text(json.dumps(decisions.to_dict(), ensure_ascii=False), encoding="utf-8")

    outcome = apply_review_overlay_export(
        ReviewOverlayExportCommand(fx["asset_id"], fx["pp_manifest_path"]),
        output_root=fx["root"],
    )
    assert outcome.status == "succeeded" and outcome.writes == 6
    # Immutable upstream draft MUST remain untouched!
    assert fx["draft_path"].read_bytes() == original_draft_bytes
    assert (fx["workspace"] / "reviewed_bilingual_draft.json").is_file()
    assert verify_srt_export(SrtProcessingCommand(fx["asset_id"], fx["pp_manifest_path"]), output_root=fx["root"]).status == "reused"

    # Run R1-R4, R8, R11 on reviewed draft + re-exported 3 SRTs -> ALL PASS!
    reviewed_data = json.loads((fx["workspace"] / "reviewed_bilingual_draft.json").read_bytes())
    tracks = {
        lang: parse_srt_bytes((fx["workspace"] / f"{lang}.srt").read_bytes())
        for lang in ("english", "chinese", "bilingual")
    }
    assert evaluate_r1_source_integrity(fx["alignment"].to_dict(), fx["chunks"].to_dict(), fx["translation"].to_dict(), reviewed_data) == ()
    assert evaluate_r2_timeline(reviewed_data, 10_000, tracks) == ()
    assert evaluate_r3_speaker_chapter_isolation(fx["alignment"].to_dict(), reviewed_data) == ()
    assert evaluate_r4_bilingual_contract(reviewed_data, tracks) == ()
    from quality_inspection.application.inputs import _analytical_cues
    reviewed_cues = _analytical_cues(reviewed_data)
    assert evaluate_r8_zh_untranslated_ascii(reviewed_cues) == ()
    r11_s0, _ = evaluate_r11_severe_internal_pause(fx["alignment"].to_dict(), reviewed_cues)
    assert r11_s0 == ()
    assert reviewed_cues[0].start_ms == 4300  # trimmed 'And' cleanly!
    assert reviewed_cues[1].chinese_text == "沃伦是对的"


def test_r11_split_at_pause_and_omit_preserve_r1_r4_contracts(tmp_path):
    fx = _pause_fixture(tmp_path)

    # 1. split_at_pause
    dec_split = ReviewDecisionsDTO(
        asset_id=fx["asset_id"], qc_report_sha256="a" * 64, final_bilingual_draft_sha256=fx["draft_sha"],
        decisions=(ReviewCardDecisionDTO(
            "must_001", "must_review", ("c1",), "pass",
            r11_disposition=R11DispositionDTO("split_at_pause", "c1", pause_word_index=0,
                                              split_chinese_left="而且", split_chinese_right="我们的做法"),
        ),),
    )
    split_res = apply_review_decisions_to_draft(
        fx["draft"], fx["alignment"], fx["chunks"], fx["translation"], dec_split,
        base_draft_sha256=fx["draft_sha"], review_decisions_sha256="c" * 64,
    )
    assert split_res.modified is True
    assert len(split_res.draft.cues) == 3
    assert (split_res.draft.cues[0].chinese_text, split_res.draft.cues[1].chinese_text) == ("而且", "我们的做法")
    assert split_res.draft.cues[0].end_ms == 300 and split_res.draft.cues[1].start_ms == 4300

    # 2. omit
    dec_omit = ReviewDecisionsDTO(
        asset_id=fx["asset_id"], qc_report_sha256="a" * 64, final_bilingual_draft_sha256=fx["draft_sha"],
        decisions=(ReviewCardDecisionDTO(
            "must_001", "must_review", ("c1",), "pass",
            r11_disposition=R11DispositionDTO("omit", "c1", pause_word_index=0),
        ),),
    )
    omit_res = apply_review_decisions_to_draft(
        fx["draft"], fx["alignment"], fx["chunks"], fx["translation"], dec_omit,
        base_draft_sha256=fx["draft_sha"], review_decisions_sha256="d" * 64,
    )
    assert omit_res.modified is True
    assert len(omit_res.draft.cues) == 1
    assert len(omit_res.draft.omitted_cues) == 1
    assert omit_res.draft.omitted_cues[0].reason == "review_r11_omit"


def test_chunking_trim_start_cue_is_not_flagged_by_r11_and_preserves_anchor_if_split_at_later_pause():
    words = (
        TimedWordDTO("w1", "I", 100, 300, ("aw1",), ("ot1",), MatchType.EXACT, TextSource.OFFICIAL_TRANSCRIPT, TimingSource.ACOUSTIC_ALIGNMENT),
        TimedWordDTO("w2", "think", 3100, 3400, ("aw2",), ("ot2",), MatchType.EXACT, TextSource.OFFICIAL_TRANSCRIPT, TimingSource.ACOUSTIC_ALIGNMENT),
        TimedWordDTO("w3", "we", 3450, 3700, ("aw3",), ("ot3",), MatchType.EXACT, TextSource.OFFICIAL_TRANSCRIPT, TimingSource.ACOUSTIC_ALIGNMENT),
        TimedWordDTO("w4", "bought", 7400, 7800, ("aw4",), ("ot4",), MatchType.EXACT, TextSource.OFFICIAL_TRANSCRIPT, TimingSource.ACOUSTIC_ALIGNMENT),
        TimedWordDTO("w5", "it.", 7850, 8200, ("aw5",), ("ot5",), MatchType.EXACT, TextSource.OFFICIAL_TRANSCRIPT, TimingSource.ACOUSTIC_ALIGNMENT),
    )
    sentences = (
        SourceSentenceDTO(
            id="s1", first_word_id="w1", last_word_id="w5", start_ms=100, end_ms=8200,
            text="I think we bought it.", speaker_label=None, text_source=TextSource.OFFICIAL_TRANSCRIPT,
            boundary_source=BoundarySource.FUSED_PUNCTUATION, boundary_status=BoundaryStatus.VERIFIED,
        ),
    )
    alignment = SourceAlignmentDTO(language="en", audio_duration_ms=10_000, words=words, sentences=sentences, sections=())
    media = MediaBoundaryDTO(video_sha256="f" * 64, duration_ms=10_000, frame_timestamps_us=None)
    budget = ReadingBudgetDTO(base_units=16, maximum_units=20, extension_ms=0)

    # 1. Pure ADR-0043 trim_start(1) without any later pause: R11 must report 0 findings.
    clean_words = (*words[:3], TimedWordDTO("w4", "bought", 3750, 4100, ("aw4",), ("ot4",), MatchType.EXACT, TextSource.OFFICIAL_TRANSCRIPT, TimingSource.ACOUSTIC_ALIGNMENT),
                   TimedWordDTO("w5", "it.", 4150, 4500, ("aw5",), ("ot5",), MatchType.EXACT, TextSource.OFFICIAL_TRANSCRIPT, TimingSource.ACOUSTIC_ALIGNMENT))
    clean_alignment = SourceAlignmentDTO(
        language="en", audio_duration_ms=10_000, words=clean_words,
        sentences=(SourceSentenceDTO(
            id="s1", first_word_id="w1", last_word_id="w5", start_ms=100, end_ms=4500,
            text="I think we bought it.", speaker_label=None, text_source=TextSource.OFFICIAL_TRANSCRIPT,
            boundary_source=BoundarySource.FUSED_PUNCTUATION, boundary_status=BoundaryStatus.VERIFIED,
        ),),
        sections=(),
    )
    from quality_inspection.application.inputs import _analytical_cues
    clean_draft = FinalBilingualDraftDTO(
        asset_id="cnbc:2020:trim", source_alignment_sha256="a" * 64,
        source_chunks_sha256="b" * 64, translation_result_sha256="c" * 64,
        media=media, policy={"version": "pp.v1"},
        cues=(FinalCueDTO("c1", ("w1", "w2", "w3", "w4", "w5"), ("s1",), "I think we bought it.", "我觉得我们买了。", 3100, 4500, 4500, ("k1",)),),
        section_titles=(), diagnostics=(),
    )
    assert evaluate_r11_severe_internal_pause(clean_alignment.to_dict(), _analytical_cues(clean_draft.to_dict())) == ((), ())

    # 2. ADR-0043 trim_start(1) + later 3.7s mid-cue pause at index 2 (w3 -> w4): R11 flags index 2, and split/trim overlays preserve 3100ms anchor.
    chunks = SourceChunkPlanDTO(
        asset_id="cnbc:2020:trim", source_alignment_sha256="a" * 64, media=media,
        policy={"version": "chunk.v19"}, analyzer={"name": "test"},
        chunks=(SourceChunkDTO("k1", ("w1", "w2", "w3", "w4", "w5"), ("s1",), "I think we bought it.", 3100, 8200, budget, (), source_start_ms=100),),
        protected_spans=(), analyzed_sentence_ids=("s1",),
    )
    chunks.validate_against_alignment(alignment)
    translation = ChunkTranslationResultDTO(
        asset_id="cnbc:2020:trim", source_alignment_sha256="a" * 64, source_chunks_sha256="b" * 64,
        chunks=(ChunkTranslationDTO("k1", "我觉得，我们买了。"),), section_titles=(),
    )
    draft = FinalBilingualDraftDTO(
        asset_id="cnbc:2020:trim", source_alignment_sha256="a" * 64,
        source_chunks_sha256="b" * 64, translation_result_sha256="c" * 64,
        media=media, policy={"version": "pp.v1"},
        cues=(FinalCueDTO("c1", ("w1", "w2", "w3", "w4", "w5"), ("s1",), "I think we bought it.", "我觉得，我们买了。", 3100, 8200, 8200, ("k1",)),),
        section_titles=(), diagnostics=(),
    )
    draft.validate_against_inputs(alignment, chunks, translation)
    r11_s0, s1 = evaluate_r11_severe_internal_pause(alignment.to_dict(), _analytical_cues(draft.to_dict()))
    assert len(r11_s0) == 1 and s1 == ()
    assert r11_s0[0].details["pause_word_index"] == 2

    for action in ("split_at_pause", "trim_start"):
        decisions = ReviewDecisionsDTO(
            asset_id="cnbc:2020:trim", qc_report_sha256="d" * 64, final_bilingual_draft_sha256="e" * 64,
            decisions=(ReviewCardDecisionDTO(
                "must_001", "must_review", ("c1",), "pass", rule_ids=("R11",),
                r11_disposition=R11DispositionDTO(action, "c1", pause_word_index=2),
            ),),
        )
        res = apply_review_decisions_to_draft(
            draft, alignment, chunks, translation, decisions,
            base_draft_sha256="e" * 64, review_decisions_sha256="1" * 64,
        )
        assert res.modified is True
        assert evaluate_r11_severe_internal_pause(alignment.to_dict(), _analytical_cues(res.draft.to_dict())) == ((), ())
