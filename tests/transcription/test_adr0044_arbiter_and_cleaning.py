"""Comprehensive offline tests for ADR-0044: natural-pause VAD, generic cleaning, editorial-break.v2,
Parakeet-TDT arbiter protocol, normalized phoneme guardrail, inflated-neighbor re-alignment,
no-transcript diagnostics, two-stage gate, and standalone pre_chunking WebUI."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

import pytest

from archive_core.application import build_asset_workspace
from archive_core.domain import AssetId
from archive_core.interfaces import (
    EditorialBreakDTO,
    FusionReviewDecisionDTO,
    FusionReviewDecisionsDTO,
    FusionReviewItemDTO,
    FusionReviewPacketDTO,
    MatchType,
    SourceAlignmentDTO,
    SourceSentenceDTO,
    StructuredTranscriptDTO,
    TextSource,
    TimedWordDTO,
    TimingSource,
    TranscriptChapterDTO,
    TranscriptParagraphDTO,
    BoundarySource,
    BoundaryStatus,
)
from transcription.application import (
    AudioVadAsrCacheManifest,
    CacheRecord,
    ForcedAlignmentResult,
    OfficialTranscriptInput,
    TranscriptFusionService,
    TranscriptionWorkflowEventRecorder,
)
from transcription.application.fusion_review import apply_fusion_review_decisions
from transcription.application.sentences import recover_sentences
from transcription.domain import (
    AlignedAsrArtifact,
    AlignedAsrWord,
    AlignmentTimingSource,
    ForcedAlignmentConfig,
    IgnoredContentKind,
    InterpolationPolicy,
    MatchingPolicy,
    NormalizationPolicy,
    OfficialAlignmentConfig,
    OfficialTranscriptToken,
    ProviderIdentity,
    SentenceBoundaryPolicy,
    VadRegion,
    build_official_tokens,
    tokenize_surface_text,
)
from transcription.domain.arbiter import (
    ArbiterDecodeResult,
    ArbiterStatus,
    ArbiterToken,
    FusionArbiterConfig,
    detect_no_transcript_anomalies,
    detect_no_transcript_divergences,
    expand_inflated_neighbors,
    extract_anchored_conflict_substring,
    is_high_risk_fact_flip,
    resolve_three_tier_word_timing,
)
from transcription.domain.audio_asr import (
    build_asr_inference_windows,
    stitch_overlap_segment_text,
)
from transcription.domain.editorial import (
    EDITORIAL_POLICY_VERSION,
    EditorialPunctuationRestoration,
    separate_editorial_breaks,
)
from transcription.domain.fusion import ExcludedOfficialTokens, TranscriptFusionArtifact, spoken_equivalence_units
from transcription.domain.phonemes import (
    evaluate_proper_noun_phoneme_guardrail,
    normalized_span_phoneme_distance,
)
from transcription.infrastructure.parakeet_arbiter import reconstruct_word_tokens
from webui.interfaces import ReviewWorkbenchConfig, build_review_service


# --- 1. Natural-pause non-overlapping ASR/VAD segmentation ---

def test_natural_pause_windows_enforce_non_overlap_and_three_tier_fallbacks():
    # Regions with natural pauses >= 400ms and one continuous 25s speech region
    regions = (
        VadRegion("vr1", 1_000, 6_000),
        VadRegion("vr2", 6_200, 12_500),  # 200ms gap -> packed together (~11.5s)
        VadRegion("vr3", 13_100, 19_000),  # 600ms natural pause -> starts new window
        VadRegion("vr4", 20_000, 45_000),  # 25s continuous speech -> hits >20s fallback!
    )
    # Tier 2 RMS probe returns 37_500ms inside [36_000, 40_000]
    windows = build_asr_inference_windows(
        regions,
        duration_ms=50_000,
        padding_ms=250,
        rms_energy_probe=lambda s, e: (s + e) // 2,
    )
    assert len(windows) >= 4
    for prev, nxt in zip(windows, windows[1:]):
        assert prev.end_ms <= nxt.start_ms, "bilateral clamped padding must never overlap"
    for window in windows:
        assert window.end_ms - window.start_ms <= 20_000
    assert any(w.split_tier == "tier2_rms_valley" and w.forced_split_end for w in windows)

    # Without RMS probe -> falls back to Tier 3 overlap decode with monotonic assigned bounds
    windows_t3 = build_asr_inference_windows(
        (VadRegion("vr1", 0, 26_000),),
        duration_ms=30_000,
        padding_ms=250,
        rms_energy_probe=None,
    )
    assert len(windows_t3) == 2
    assert windows_t3[0].end_ms <= windows_t3[1].start_ms
    assert windows_t3[0].split_tier == "tier3_overlap"
    assert windows_t3[1].decode_start_ms < windows_t3[1].start_ms

    # Standalone space tokens before digits/currency/names must start new words (sherpa-onnx Parakeet BPE format).
    toks_space = reconstruct_word_tokens(
        [" In", " ", "2008", " ", "and", " ", "$", "150", " million"],
        [0.1, 0.2, 0.25, 0.5, 0.55, 0.7, 0.75, 0.8, 1.1],
        window_start_ms=1_000,
        window_end_ms=3_000,
    )
    assert [t.text for t in toks_space] == ["In", "2008", "and", "$150", "million"]

    # Word-level overlap stitching removes duplicated words cleanly
    stitched = stitch_overlap_segment_text("We have always believed in long term", "in long term compounding of capital.")
    assert stitched == "compounding of capital."


def test_forced_split_boundary_suppresses_fake_period_in_no_transcript_mode():
    words = (
        TimedWordDTO("w1", "We", 0, 300, ("aw1",), (), MatchType.ASR_ONLY, TextSource.ASR, TimingSource.ACOUSTIC_ALIGNMENT),
        TimedWordDTO("w2", "think.", 310, 700, ("aw2",), (), MatchType.ASR_ONLY, TextSource.ASR, TimingSource.ACOUSTIC_ALIGNMENT),
        TimedWordDTO("w3", "that", 750, 1000, ("aw3",), (), MatchType.ASR_ONLY, TextSource.ASR, TimingSource.ACOUSTIC_ALIGNMENT),
        TimedWordDTO("w4", "works.", 1050, 1500, ("aw4",), (), MatchType.ASR_ONLY, TextSource.ASR, TimingSource.ACOUSTIC_ALIGNMENT),
    )
    aligned = tuple(
        AlignedAsrWord(f"aw{i}", f"rw{i}", "seg1" if i <= 2 else "seg2", w.text, w.start_ms, w.end_ms, 0.9, AlignmentTimingSource.ACOUSTIC_ALIGNMENT)
        for i, w in enumerate(words, start=1)
    )
    plan = recover_sentences(
        words,
        aligned,
        (),
        detector_boundaries=(1, 3),
        policy=SentenceBoundaryPolicy(),
        forced_split_asr_word_ids=frozenset({"aw2"}),
    )
    assert len(plan.sentences) == 1
    assert plan.sentences[0].first_word_id == "w1" and plan.sentences[0].last_word_id == "w4"


# --- 2. Generic Tokenization, Cleaning & Spoken-Form Equivalence ---

def test_tokenization_preserves_decades_ordinals_and_leading_dot_decimals():
    assert tokenize_surface_text("Since the 1790s. On the 3rd, he batted .406.") == (
        "Since", "the", "1790s.", "On", "the", "3rd,", "he", "batted", ".406.",
    )
    assert tokenize_surface_text("In the 1920's, the 21st century.") == (
        "In", "the", "1920's,", "the", "21st", "century.",
    )


def test_spoken_equivalence_and_generic_official_cleaning():
    assert spoken_equivalence_units(("$1.5", "million")) == spoken_equivalence_units(("one", "point", "five", "million", "dollars"))
    assert spoken_equivalence_units(("2020",)) == spoken_equivalence_units(("twenty", "twenty"))
    assert spoken_equivalence_units(("2020",)) == spoken_equivalence_units(("two", "thousand", "twenty"))
    assert spoken_equivalence_units(("3%",)) == spoken_equivalence_units(("three", "percent"))
    assert spoken_equivalence_units(("3rd",)) == spoken_equivalence_units(("third",))
    assert spoken_equivalence_units(("it'll",)) == spoken_equivalence_units(("it", "will"))
    assert spoken_equivalence_units(("okay",)) == spoken_equivalence_units(("OK",))

    transcript = StructuredTranscriptDTO(
        "en",
        (TranscriptChapterDTO(1, "", (TranscriptParagraphDTO('>' + "' " + 'U. S. 10- Q in D. C. "" i. e. good.'),)),),
    )
    tokens, _ = build_official_tokens(transcript, NormalizationPolicy())
    texts = [t.text for t in tokens]
    assert "U.S." in texts
    assert "10-Q" in texts
    assert "D.C." in texts
    assert "i.e." in texts
    assert all(">" not in t and '""' not in t for t in texts)


def test_two_stage_parenthetical_aside_tagging_and_unclosed_safety():
    # Balanced <=15-word aside is tagged; list markers (1)/(a)/(i) are NOT tagged; unclosed paren does not swallow paragraph.
    transcript = StructuredTranscriptDTO(
        "en",
        (
            TranscriptChapterDTO(
                1, "",
                (
                    TranscriptParagraphDTO("Point (1) from (economist John Maynard) Keynes."),
                    TranscriptParagraphDTO("Unclosed (paren should never swallow the rest of the spoken words."),
                ),
            ),
        ),
    )
    tokens, _ = build_official_tokens(transcript, NormalizationPolicy())
    aside_texts = [t.text for t in tokens if t.candidate_aside]
    non_aside_texts = [t.text for t in tokens if not t.candidate_aside]
    assert aside_texts == ["(economist", "John", "Maynard)"]
    assert "(1)" in non_aside_texts
    assert "Keynes." in non_aside_texts
    assert "swallow" in non_aside_texts


# --- 3. editorial-break.v2 punctuation preservation & excluded migration ---

def test_editorial_break_v2_restores_asr_punctuation_and_supports_migrated_excluded():
    words = (
        TimedWordDTO("w1", "today—", 100, 500, ("aw1",), ("ot1",), MatchType.NORMALIZED_EXACT, TextSource.OFFICIAL_TRANSCRIPT, TimingSource.ACOUSTIC_ALIGNMENT),
        TimedWordDTO("w2", "You", 900, 1100, ("aw2",), ("ot2",), MatchType.EXACT, TextSource.OFFICIAL_TRANSCRIPT, TimingSource.ACOUSTIC_ALIGNMENT),
        TimedWordDTO("w3", "really.", 1150, 1500, ("aw3",), ("ot3",), MatchType.EXACT, TextSource.OFFICIAL_TRANSCRIPT, TimingSource.ACOUSTIC_ALIGNMENT),
    )
    aligned = (
        AlignedAsrWord("aw1", "rw1", "seg1", "today.", 100, 500, 0.9, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),
        AlignedAsrWord("aw2", "rw2", "seg1", "You", 900, 1100, 0.9, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),
        AlignedAsrWord("aw3", "rw3", "seg1", "really.", 1150, 1500, 0.9, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),
    )
    tokens = (
        OfficialTranscriptToken("ot1", "today—", ("today",), 1, 1, 1, None),
        OfficialTranscriptToken("ot2", "You", ("you",), 1, 1, 1, None),
        OfficialTranscriptToken("ot3", "really.", ("really",), 1, 1, 1, None),
        OfficialTranscriptToken("ot4", "dropped—", ("dropped",), 1, 1, 1, None),
    )
    excluded = (ExcludedOfficialTokens(("ot4",), "unspoken", left_anchor_id="aw3"),)
    restorations: list[EditorialPunctuationRestoration] = []

    projected, annotations = separate_editorial_breaks(
        words, tokens, source="generic_podcast", aligned_words=aligned,
        excluded_official=excluded, restorations_out=restorations,
    )
    assert projected[0].text == "today."
    assert len(restorations) == 1 and restorations[0].restored_punctuation == "."
    assert len(annotations) == 2
    assert annotations[0].policy_version == EDITORIAL_POLICY_VERSION
    assert annotations[1].migrated_from_excluded is True
    assert annotations[1].after_word_id == "w3" and annotations[1].official_token_ids == ("ot4",)

    # SourceAlignmentDTO must accept migrated_from_excluded=True even though ot4 is excluded from w3.official_token_ids!
    dto = SourceAlignmentDTO(
        language="en",
        audio_duration_ms=2_000,
        words=projected,
        sentences=(
            SourceSentenceDTO("s1", "w1", "w1", 100, 500, "today.", None, TextSource.OFFICIAL_TRANSCRIPT, BoundarySource.FUSED_PUNCTUATION, BoundaryStatus.VERIFIED),
            SourceSentenceDTO("s2", "w2", "w3", 900, 1500, "You really.", None, TextSource.OFFICIAL_TRANSCRIPT, BoundarySource.DOCUMENT_END, BoundaryStatus.INFERRED),
        ),
        sections=(),
        annotations=annotations,
    )
    assert SourceAlignmentDTO.from_dict(dto.to_dict()) == dto


# --- 4. Word-Anchor Extraction & Normalized Phoneme Proper-Noun Guardrail ---

def test_word_anchor_extraction_and_abstain_on_mismatch():
    left = (
        AlignedAsrWord("aw1", "rw1", "seg1", "we", 1000, 1200, 0.9, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),
        AlignedAsrWord("aw2", "rw2", "seg1", "saw", 1220, 1500, 0.9, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),
    )
    right = (
        AlignedAsrWord("aw4", "rw4", "seg1", "at", 2000, 2150, 0.9, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),
        AlignedAsrWord("aw5", "rw5", "seg1", "noon", 2160, 2500, 0.9, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),
    )
    decode = ArbiterDecodeResult(
        text="we saw Dr. Fauci at noon",
        tokens=(
            ArbiterToken("we", 1000, 1200),
            ArbiterToken("saw", 1220, 1500),
            ArbiterToken("Dr.", 1520, 1700),
            ArbiterToken("Fauci", 1710, 1980),
            ArbiterToken("at", 2000, 2150),
            ArbiterToken("noon", 2160, 2500),
        ),
    )
    ext = extract_anchored_conflict_substring(decode, left_anchors=left, right_anchors=right)
    assert ext.status is ArbiterStatus.OK
    assert ext.extracted_text == "Dr. Fauci"

    # Anchor mismatch -> ABSTAIN (never blind crop)
    bad_decode = ArbiterDecodeResult(text="completely different words", tokens=(ArbiterToken("completely", 1000, 1500),))
    bad_ext = extract_anchored_conflict_substring(bad_decode, left_anchors=left, right_anchors=right)
    assert bad_ext.status is ArbiterStatus.ABSTAIN


def test_phoneme_guardrail_protects_acronyms_and_oov_proper_nouns_not_lowercase_words():
    # All-caps acronym homophone: GAAP vs gap -> preserve_official
    g_gaap = evaluate_proper_noun_phoneme_guardrail("GAAP", "gap")
    assert g_gaap.eligible is True and g_gaap.action == "preserve_official"

    # OOV / near-homophone capitalized proper nouns default to official spelling (no human review spam!)
    for off, asr in (
        ("Fauci", "Faust"),
        ("Marmon", "Barman"),
        ("PacifiCorp", "Pacific"),
        ("Jaksich", "Jackson"),
        ("Jaksich.", "Jaskier."),  # adjacent phoneme transposition (Damerau-Levenshtein)
        ("Q,", "queue,"),          # single-letter initial / filing pronunciation
        ("Marc", "Mark"),
    ):
        res = evaluate_proper_noun_phoneme_guardrail(off, asr)
        assert res.eligible is True and res.action == "preserve_official"

    # Multi-word proper-noun span distance handles single-letter initials cleanly
    span_dist = normalized_span_phoneme_distance(("Ajit", "Jain,"), ("G.", "Jane"))
    assert span_dist is not None and span_dist <= 0.65
    span_dist_p = normalized_span_phoneme_distance(("Ajit", "Jain,"), ("A", "G", "Jane,"))
    assert span_dist_p is not None and span_dist_p <= 0.65

    # Wildly divergent proper noun must still escalate (safety valve preserved)
    div = evaluate_proper_noun_phoneme_guardrail("Bookworm", "putting")
    assert div.eligible is True and div.action == "escalate_review"

    # Lowercase common words MUST NEVER be protected!
    for off, asr in (("debt", "dead"), ("makes", "takes"), ("two", "to"), ("there", "their")):
        res = evaluate_proper_noun_phoneme_guardrail(off, asr)
        assert res.eligible is False and res.action == "none"

    # F2 fact flips detected cleanly & standard ITN formatting equivalences do not false-trigger F2
    assert is_high_risk_fact_flip(("inflationary",), ("deflationary",))[0] is True
    assert is_high_risk_fact_flip(("not", "good"), ("good",))[0] is True
    assert is_high_risk_fact_flip(("$10", "million"), ("$10", "billion"))[0] is True
    assert is_high_risk_fact_flip(("$1.5", "million"), ("one", "point", "five", "million", "dollars"))[0] is False
    assert is_high_risk_fact_flip(("$1,000",), ("thousand", "dollars"))[0] is False
    assert is_high_risk_fact_flip(("9", "1/2"), ("nine", "and", "a", "half"))[0] is False
    from transcription.domain.arbiter import is_spoken_equivalent
    assert is_spoken_equivalent(("$150",), ("150",)) is True
    assert is_spoken_equivalent(("2009,",), ("09,",)) is True


# --- 5. Inflated-neighbor expansion & 3-tier timing fallback ---

def test_inflated_neighbor_expansion_and_three_tier_timing():
    aligned = (
        AlignedAsrWord("aw1", "rw1", "seg1", "well", 0, 400, 0.95, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),
        AlignedAsrWord("aw2", "rw2", "seg1", "when", 400, 5_400, 0.65, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),  # 5s inflated!
        AlignedAsrWord("aw3", "rw3", "seg1", "next", 5_400, 5_800, 0.92, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),
    )
    expanded = expand_inflated_neighbors(aligned, 1, 2, audio_duration_ms=10_000)
    assert expanded.left_absorbed_indices == (1,)
    assert expanded.outer_start_ms == 400 and expanded.outer_end_ms == 5_400

    # Tier 3 proportional interpolation guarantees monotonic strict bounds
    alloc = resolve_three_tier_word_timing(
        ("when", "we", "look", "at", "long", "term", "value"),
        bound_start_ms=400,
        bound_end_ms=5_400,
        audio_duration_ms=10_000,
    )
    assert len(alloc) == 7
    assert all(a.timing_source is TimingSource.INTERPOLATED for a in alloc)
    assert alloc[0].start_ms == 400 and alloc[-1].end_ms == 5_400
    assert all(a.end_ms <= b.start_ms and a.start_ms < a.end_ms for a, b in zip(alloc, alloc[1:]))


# --- 6. Arbiter=ON bypasses Wav2Vec2 CTC multi-window scoring completely ---

class _MemoryStore:
    def __init__(self):
        self.files: dict[str, bytes] = {}

    def exists(self, path: str) -> bool:
        return path in self.files

    def size(self, path: str) -> int:
        return len(self.files[path])

    def read_json(self, path: str):
        return json.loads(self.files[path].decode("utf-8"))

    def write_json(self, path: str, data, *, overwrite: bool) -> str:
        self.files[path] = json.dumps(data).encode("utf-8")
        return path

    def write_text(self, path: str, text: str, *, overwrite: bool) -> str:
        self.files[path] = text.encode("utf-8")
        return path

    def sha256(self, path: str) -> str:
        return sha256(self.files[path]).hexdigest()


class _ForbidCtcScoringAligner:
    @property
    def identity(self) -> ProviderIdentity:
        return ProviderIdentity("whisperx", "test")

    def align_official(self, *args, **kwargs):
        raise AssertionError("must not call align_official")

    def align_official_window(self, audio_path, tokens, start_ms, end_ms, config):
        # Timestamp alignment only -> allowed!
        step = max(1, (end_ms - start_ms) // max(1, len(tokens)))
        from transcription.domain import OfficialAlignmentCandidate
        return tuple(
            OfficialAlignmentCandidate(t.id, t.text, start_ms + i * step, start_ms + (i + 1) * step, 0.9)
            for i, t in enumerate(tokens)
        )

    def score_candidates(self, *args, **kwargs):
        raise AssertionError("ADR-0044 B4 violation: arbiter=ON must completely bypass Wav2Vec2 CTC text scoring!")


class _FakeParakeetArbiter:
    def __init__(self, window_reply: tuple[ArbiterToken, ...], full_reply: tuple[ArbiterToken, ...] = ()):
        self.window_reply = window_reply
        self.full_reply = full_reply
        self.window_calls = 0

    @property
    def identity(self) -> ProviderIdentity:
        return ProviderIdentity("sherpa-onnx:parakeet-tdt-0.6b-v2", "2.0.3:test")

    def transcribe_window(self, audio_path, start_ms, end_ms, *, audio_sha256):
        self.window_calls += 1
        return ArbiterDecodeResult(
            text=" ".join(t.text for t in self.window_reply),
            tokens=self.window_reply,
        )

    def transcribe_full(self, audio_path, *, audio_sha256, duration_ms, vad_regions=()):
        return self.full_reply


def test_arbiter_on_bypasses_ctc_scoring_and_resolves_conflict_plus_retires_aside(tmp_path: Path):
    store = _MemoryStore()
    asset_id = AssetId("cnbc", "2020", "arbiter_demo")
    ws = build_asset_workspace(asset_id, tmp_path)
    audio_path = str(ws / "audio.wav")
    aligned_path = str(ws / "aligned_asr.json")
    chapters_path = str(ws / "chapters.json")
    manifest_path = str(ws / "transcription_manifest.json")

    store.files[audio_path] = b"RIFF0000WAVE"
    audio_sha = store.sha256(audio_path)

    aligned_artifact = AlignedAsrArtifact(
        audio_sha256=audio_sha,
        raw_asr_sha256="a" * 64,
        audio_duration_ms=5_000,
        provider=ProviderIdentity("whisperx", "test"),
        config=ForcedAlignmentConfig("wav2vec2", "v1", "cpu", InterpolationPolicy("v1")),
        words=(
            AlignedAsrWord("aw1", "rw1", "seg1", "We", 100, 300, 0.9, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),
            AlignedAsrWord("aw2", "rw2", "seg1", "respect", 320, 600, 0.9, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),
            AlignedAsrWord("aw3", "rw3", "seg1", "Cain", 650, 950, 0.85, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),
            AlignedAsrWord("aw4", "rw4", "seg1", "very", 1000, 1200, 0.9, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),
            AlignedAsrWord("aw5", "rw5", "seg1", "much.", 1250, 1600, 0.9, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),
        ),
        cache_key="aligned-key",
    )
    store.write_json(aligned_path, aligned_artifact.to_dict(), overwrite=True)
    transcript = StructuredTranscriptDTO(
        "en",
        (TranscriptChapterDTO(1, "", (TranscriptParagraphDTO("We respect (economist John Maynard) Keynes very much."),)),),
    )
    store.write_json(chapters_path, transcript.to_dict(), overwrite=True)

    manifest = AudioVadAsrCacheManifest(
        asset_id=asset_id,
        records={
            "audio": CacheRecord(audio_path, store.size(audio_path), audio_sha, "audio-key"),
            "aligned_asr": CacheRecord(aligned_path, store.size(aligned_path), store.sha256(aligned_path), "aligned-key"),
        },
    )
    store.write_json(manifest_path, manifest.to_dict(), overwrite=True)

    parakeet = _FakeParakeetArbiter(
        window_reply=(
            ArbiterToken("We", 100, 300),
            ArbiterToken("respect", 320, 600),
            ArbiterToken("Keynes", 650, 950),
            ArbiterToken("very", 1000, 1200),
            ArbiterToken("much.", 1250, 1600),
        )
    )
    events = TranscriptionWorkflowEventRecorder(asset_id.value)
    service = TranscriptFusionService(
        checksum=store,
        artifacts=store,
        events=events,
        official_aligner=_ForbidCtcScoringAligner(),
        arbiter=parakeet,
        arbiter_config=FusionArbiterConfig(enabled=True),
        output_root=str(tmp_path),
    )

    result = service.execute(
        ForcedAlignmentResult(aligned_path, manifest_path, aligned_artifact, cache_hit=False),
        official=OfficialTranscriptInput(chapters_path, store.sha256(chapters_path), transcript),
        official_alignment_config=OfficialAlignmentConfig("wav2vec2", "v1", "cpu"),
    )

    assert parakeet.window_calls == 1
    assert [w.text for w in result.words] == ["We", "respect", "Keynes", "very", "much."]
    assert any(i.kind is IgnoredContentKind.EDITORIAL_ASIDE and "economist" in i.text for i in result.artifact.ignored_content)
    assert result.artifact.excluded_official == ()
    assert result.review_packet is not None and result.review_packet_path is not None


@pytest.mark.parametrize(
    ("asr_tokens", "parakeet_tokens", "official_text", "expect_review"),
    [
        # Parakeet-stream rescue on single-word OOV surname (Whisper wildly off, Parakeet near-homophone)
        (
            ("Thank", "you", "Mr.", "Dex.", "Now", "next"),
            ("Thank", "you", "Mr.", "Jackson.", "Now", "next"),
            "Thank you Mr. Jaksich. Now next",
            False,
        ),
        # Multi-word unequal-length proper noun rescued via Parakeet core surname match (no middle-name veto)
        (
            ("book.", "John", "Calvert", "describes", "it."),
            ("book.", "John", "Calverth", "describes", "it."),
            "book. John Kenneth Galbraith describes it.",
            False,
        ),
        # Multi-word proper noun with single-letter initial (G. Jane / A G Jane, -> Ajit Jain,)
        (
            ("next", "year.", "G.", "Jane", "also", "leads"),
            ("next", "year.", "A", "G", "Jane,", "also", "leads"),
            "next year. Ajit Jain, also leads",
            False,
        ),
        # Safety valve preserved: wildly divergent proper-noun mismatch MUST still escalate to human review
        (
            ("about", "just", "putting", "in", "Omaha."),
            ("completely", "unmatched", "anchors"),
            "about just put in, Bookworm in Omaha.",
            True,
        ),
    ],
)
def test_proper_noun_guardrail_uses_parakeet_stream_and_multiword_span_without_bypassing_divergent(
    tmp_path: Path, asr_tokens, parakeet_tokens, official_text, expect_review
):
    store = _MemoryStore()
    asset_id = AssetId("cnbc", "2020", "guardrail_multi")
    ws = build_asset_workspace(asset_id, tmp_path)
    audio_path = str(ws / "audio.wav")
    aligned_path = str(ws / "aligned_asr.json")
    chapters_path = str(ws / "chapters.json")
    manifest_path = str(ws / "transcription_manifest.json")

    store.files[audio_path] = b"RIFF0000WAVE"
    audio_sha = store.sha256(audio_path)

    aligned_words = tuple(
        AlignedAsrWord(
            f"aw{idx}", f"rw{idx}", "seg1", text,
            idx * 300, idx * 300 + 250, 0.9, AlignmentTimingSource.ACOUSTIC_ALIGNMENT,
        )
        for idx, text in enumerate(asr_tokens, start=1)
    )
    aligned_artifact = AlignedAsrArtifact(
        audio_sha256=audio_sha,
        raw_asr_sha256="b" * 64,
        audio_duration_ms=5_000,
        provider=ProviderIdentity("whisperx", "test"),
        config=ForcedAlignmentConfig("wav2vec2", "v1", "cpu", InterpolationPolicy("v1")),
        words=aligned_words,
        cache_key="aligned-key-g",
    )
    store.write_json(aligned_path, aligned_artifact.to_dict(), overwrite=True)
    transcript = StructuredTranscriptDTO(
        "en",
        (TranscriptChapterDTO(1, "", (TranscriptParagraphDTO(official_text),)),),
    )
    store.write_json(chapters_path, transcript.to_dict(), overwrite=True)
    manifest = AudioVadAsrCacheManifest(
        asset_id=asset_id,
        records={
            "audio": CacheRecord(audio_path, store.size(audio_path), audio_sha, "audio-key"),
            "aligned_asr": CacheRecord(aligned_path, store.size(aligned_path), store.sha256(aligned_path), "aligned-key-g"),
        },
    )
    store.write_json(manifest_path, manifest.to_dict(), overwrite=True)

    parakeet = _FakeParakeetArbiter(
        window_reply=tuple(
            ArbiterToken(tok, idx * 300, idx * 300 + 250)
            for idx, tok in enumerate(parakeet_tokens, start=1)
        )
    )
    service = TranscriptFusionService(
        checksum=store,
        artifacts=store,
        events=TranscriptionWorkflowEventRecorder(asset_id.value),
        official_aligner=_ForbidCtcScoringAligner(),
        arbiter=parakeet,
        arbiter_config=FusionArbiterConfig(enabled=True),
        output_root=str(tmp_path),
    )
    result = service.execute(
        ForcedAlignmentResult(aligned_path, manifest_path, aligned_artifact, cache_hit=False),
        official=OfficialTranscriptInput(chapters_path, store.sha256(chapters_path), transcript),
        official_alignment_config=OfficialAlignmentConfig("wav2vec2", "v1", "cpu"),
    )
    assert " ".join(w.text for w in result.words) == official_text
    assert bool(result.review_packet and result.review_packet.items) is expect_review


# --- 7. No-transcript diagnostics & subword token reconstruction ---

def test_no_transcript_structural_anomalies_and_dual_asr_divergences():
    words = (
        AlignedAsrWord("aw1", "rw1", "seg1", "The", 0, 200, 0.9, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),
        AlignedAsrWord("aw2", "rw2", "seg1", "policy", 210, 500, 0.9, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),
        AlignedAsrWord("aw3", "rw3", "seg1", "is", 510, 650, 0.9, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),
        AlignedAsrWord("aw4", "rw4", "seg1", "inflationary", 660, 1200, 0.9, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),
        AlignedAsrWord("aw5", "rw5", "seg1", "now", 1250, 3200, 0.7, AlignmentTimingSource.ACOUSTIC_ALIGNMENT),  # 1950ms inflated!
    )
    vad = (VadRegion("vr1", 0, 3_500),)
    anomalies = detect_no_transcript_anomalies(words, vad)
    assert any(a.trigger_code == "F5" and "aw5" in a.asr_word_ids for a in anomalies)

    p_toks = (
        ArbiterToken("The", 0, 200),
        ArbiterToken("policy", 210, 500),
        ArbiterToken("is", 510, 650),
        ArbiterToken("deflationary", 660, 1200),
        ArbiterToken("now", 1250, 1600),
    )
    divs = detect_no_transcript_divergences(words, p_toks, vad_regions=vad)
    assert any("F2" in d.trigger_codes for d in divs)
    assert any("F5" in d.trigger_codes for d in divs)

    # Verify sherpa-onnx subword token reconstruction
    reconstructed = reconstruct_word_tokens(
        [" It", " doesn", "'", "t", " work", "."],
        [0.1, 0.2, 0.3, 0.35, 0.5, 0.7],
        window_start_ms=1000,
        window_end_ms=2000,
    )
    assert [t.text for t in reconstructed] == ["It", "doesn't", "work."]


@pytest.mark.parametrize("official_only", [False, True])
def test_reviewed_expansion_keeps_each_source_anchor_once(official_only):
    asr_ids, official_ids = ((), ("ot1",)) if official_only else (("aw1",), ())
    match = MatchType.OFFICIAL_ONLY if official_only else MatchType.ASR_ONLY
    source = TextSource.OFFICIAL_TRANSCRIPT if official_only else TextSource.ASR
    word = TimedWordDTO("w1", "earlier", 100, 500, asr_ids, official_ids, match, source,
                        TimingSource.ACOUSTIC_ALIGNMENT)
    item = FusionReviewItemDTO("fr001", "source-span", ("F3",), "s1", 100, 500,
                              asr_word_ids=asr_ids, official_token_ids=official_ids,
                              parakeet_text="before then")
    packet = FusionReviewPacketDTO("cnbc:2020:sample", "1" * 64, "2" * 64, "3" * 64,
                                   "official", True, 600, (item,))
    decision = FusionReviewDecisionDTO(item.item_id, item.span_key, "adopt_parakeet",
                                       asr_word_ids=asr_ids, official_token_ids=official_ids)
    decisions = FusionReviewDecisionsDTO(packet.asset_id, packet.audio_sha256, packet.aligned_asr_sha256,
                                          packet.transcript_fusion_sha256, "4" * 64, (decision,))

    words, _, _, applied = apply_fusion_review_decisions(
        (word,), aligned_words=(), official_tokens=(), excluded_official=(), excluded_asr=(),
        packet=packet, decisions=decisions, audio_path="unused.wav", audio_duration_ms=600,
    )

    rewritten, = words
    assert (rewritten.text, rewritten.asr_word_ids, rewritten.official_token_ids) == (
        "before then", asr_ids, official_ids,
    )
    assert rewritten.match_type is match
    assert rewritten.text_source is TextSource.HUMAN_VERIFIED
    TranscriptFusionArtifact._validate_mapping_cardinality(rewritten)
    assert applied == ((item, decision),)


# --- 8. Standalone WebUI pre_chunking session without qc_report.json or final_bilingual_draft.json ---

def test_webui_pre_chunking_runs_standalone_with_only_packet_and_audio(tmp_path: Path):
    ws = tmp_path / "cnbc_2020_prechunk"
    ws.mkdir(parents=True)
    (ws / "audio.wav").write_bytes(b"RIFF0000WAVE")
    packet = FusionReviewPacketDTO(
        asset_id="cnbc:2020:prechunk",
        audio_sha256="1" * 64,
        aligned_asr_sha256="2" * 64,
        transcript_fusion_sha256="3" * 64,
        mode="official",
        arbiter_enabled=True,
        audio_duration_ms=60_000,
        items=(
            FusionReviewItemDTO(
                item_id="fr001",
                span_key="asr:aw10|off:ot10|1000-1500",
                trigger_codes=("F3",),
                severity="s0",
                start_ms=1000,
                end_ms=1500,
                asr_word_ids=("aw10",),
                official_token_ids=("ot10",),
                whisper_text="Faust",
                parakeet_text="Fauci",
                official_text="Fauci",
                recommended_action="adopt_official",
                recommended_text="Fauci",
                arbiter_status="ok",
                context_before="like Dr.",
                context_after="said today",
                reason="F3_oov_proper_noun",
            ),
        ),
    )
    (ws / "fusion_review_packet.json").write_text(json.dumps(packet.to_dict()), encoding="utf-8")

    # Notice: NO qc/qc_report.json and NO final_bilingual_draft.json exist in ws!
    rerun_calls = []
    service = build_review_service(
        ReviewWorkbenchConfig(workspace=ws, mode="pre_chunking"),
        apply_and_rerun=lambda *, review_decisions_path: (rerun_calls.append(review_decisions_path) or {"status": "succeeded"}),
    )
    session = service.get_session(mode="pre_chunking")
    assert session["mode"] == "pre_chunking"
    assert session["gate"]["gate_status"] == "BLOCKED"
    assert session["gate"]["unresolved_s0_count"] == 1
    assert session["media"]["has_audio"] is True

    # Save decision -> writes fusion_review_decisions.json and unblocks gate
    updated = service.save_decision({"item_id": "fr001", "action": "adopt_official", "note": "heard Fauci"}, mode="pre_chunking")
    assert updated["gate"]["unresolved_s0_count"] == 0
    assert (ws / "fusion_review_decisions.json").is_file()
    persisted = FusionReviewDecisionsDTO.from_dict(json.loads((ws / "fusion_review_decisions.json").read_text()))
    assert persisted.decisions[0].action == "adopt_official"
    assert persisted.decisions[0].actual_listening_evidence is True

    # Signoff -> READY, apply_and_rerun invokes callback
    signed = service.save_signoff({"signed_by": "qa", "decision": "approved"}, mode="pre_chunking")
    assert signed["gate"]["gate_status"] == "READY"
    applied = service.apply_and_rerun(mode="pre_chunking")
    assert applied["apply_result"]["status"] == "succeeded" and len(rerun_calls) == 1
