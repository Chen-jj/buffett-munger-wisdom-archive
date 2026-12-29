"""Offline tests for src/webui/ HTTP routing, Range 206 streaming, and live O1/O2/M1 persistence."""

from hashlib import sha256
import io
import json
import math
import struct
from types import SimpleNamespace
import wave

from archive_core.interfaces.review import (
    FusionReviewDecisionsDTO,
    FusionReviewItemDTO,
    FusionReviewPacketDTO,
)
from webui.infrastructure.server import _ReviewRequestHandler
from webui.interfaces import ReviewWorkbenchConfig, build_review_service


def _build_workspace(tmp_path):
    ws = tmp_path / "cnbc_2020_demo"
    (ws / "qc").mkdir(parents=True)
    draft_bytes = json.dumps({"asset_id": "cnbc:2020:demo", "cues": []}).encode("utf-8")
    (ws / "final_bilingual_draft.json").write_bytes(draft_bytes)
    (ws / "video.mp4").write_bytes(b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ")

    report = {
        "schema_version": "quality_inspection.report.v2",
        "asset_id": "cnbc:2020:demo",
        "completed_at": "2026-12-21T08:00:00Z",
        "hard_redline_passed": False,
        "gate_status": "BLOCKED",
        "unresolved_s0_count": 2,
        "redlines": {
            "R1": "PASS", "R2": "PASS", "R3": "PASS", "R4": "PASS", "R5": "PASS", "R6": "PASS", "R7": "NOT_RUN",
            "R8": "FAIL", "R9": "PASS", "R10": "PASS", "R11": "FAIL", "R12": "PASS", "R13": "PASS",
        },
        "raw_redlines": {
            "R1": "PASS", "R2": "PASS", "R3": "PASS", "R4": "PASS", "R5": "PASS", "R6": "PASS", "R7": "NOT_RUN",
            "R8": "FAIL", "R9": "PASS", "R10": "PASS", "R11": "FAIL", "R12": "PASS", "R13": "PASS",
        },
        "findings": [
            {"rule_id": "R8", "code": "zh_untranslated_ascii", "severity": "error", "cue_id": "c1",
             "start_ms": 1000, "end_ms": 3000, "reason": "未译英文 warns", "details": {"tokens": ["warns"]}},
            {"rule_id": "R11", "code": "lead_word_pause_trap", "severity": "error", "cue_id": "c2",
             "start_ms": 5000, "end_ms": 11000, "reason": "句首静音 4.5s",
             "details": {"cue_id": "c2", "pause_word_index": 0, "left_word": "And", "right_word": "then",
                         "pause_start_ms": 5200, "pause_end_ms": 9700, "gap_ms": 4500}},
        ],
        "s1_lint": {"total": 0, "hit_count": 0, "counts": {}, "hits": []},
        "kpis": {"cue_count": 4, "total_duration_ms": 60_000, "zh_comfort_duration_ratio": 96.5},
        "direct_metrics": {"D1": {"id": "D1", "key": "fusion_divergence_rate", "value": 4.04, "unit": "%", "comfort_band": [0, 6]}},
        "chunking_diagnostics": {
            "C1": {
                "id": "C1", "intra_sentence_cut_count": 3, "violating_cut_count": 1,
                "total_violations": 1, "tear_rate_pct": 33.33,
                "breakdown": {
                    "dangling_determiner": 0, "dangling_preposition": 0, "pronoun_subject_verb": 1,
                    "infinitive_to_verb": 0, "phrasal_verb_particle": 0, "proper_name_split": 0,
                    "reduplication_split": 0, "bare_conjunction_after": 0,
                },
                "samples": [
                    {"category": "pronoun_subject_verb", "chunk_id": "chunk_2", "cue_id": "c2",
                     "left_text": "And then we", "right_text": "continue", "gap_ms": 35, "start_ms": 5000},
                ],
            },
            "C2": {
                "id": "C2", "intra_sentence_cut_count": 3, "median_cut_pause_ms": 250.0,
                "pause_ge_200ms_count": 2, "pause_ge_200ms_rate_pct": 66.67,
                "pause_ge_400ms_count": 1, "pause_ge_400ms_rate_pct": 33.33,
                "hard_cut_lt_50ms_count": 1, "hard_cut_lt_50ms_rate_pct": 33.33,
            },
            "C3": {
                "id": "C3", "total_cue_count": 4, "gt_2000ms_cue_count": 3, "gt_2500ms_cue_count": 2,
                "max_internal_pause_ms": 4500, "band_2000_2500_count": 1,
                "r11_s0_cue_count": 1, "s1_mid_pause_cue_count": 1,
            },
        },
        "clips": [
            {"clip_id": "clip_01", "category": "A", "dimension": "R11", "cue_ids": ["c2"],
             "start_ms": 5000, "end_ms": 11000, "duration_ms": 6000, "output_path": "clips/clip_01_risk_R11.mp4"},
        ],
        "outcome_metrics": {"O3": {"id": "O3", "value": 96.5, "unit": "%"}},
        "health_funnel": [
            {"stage": "fusion", "title": "1. 官网稿融合", "status": "PASS", "s0_blockers": 0},
            {"stage": "chunking", "title": "2. 语义切块与时序", "status": "FAIL", "s0_blockers": 1},
            {"stage": "translation_merge", "title": "3. 翻译与合屏", "status": "FAIL", "s0_blockers": 1},
            {"stage": "rendering", "title": "4. 排版与渲染", "status": "PASS", "s0_blockers": 0},
        ],
        "review_queue": {
            "must_review": [
                {"card_id": "must_001", "queue": "must_review", "severity": "s0", "risk_score": 92.0,
                 "title": "R8 中文未译小写英文", "push_reasons": ["未译英文 warns"], "rule_ids": ["R8"],
                 "start_ms": 1000, "end_ms": 3000, "cue_ids": ["c1"], "pause_detail": None,
                 "target_cues": [{"cue_id": "c1", "start_ms": 1000, "end_ms": 3000, "chinese_text": "warns是对的", "english_text": "warns is right"}],
                 "context_before": [], "context_after": [], "upstream_evidence": {"fusion": {}, "pass1": [], "pass2": []}},
                {"card_id": "must_002", "queue": "must_review", "severity": "s0", "risk_score": 92.5,
                 "title": "R11 句内极端静音", "push_reasons": ["句首静音 4.5s"], "rule_ids": ["R11"],
                 "start_ms": 5000, "end_ms": 11000, "cue_ids": ["c2"],
                 "pause_detail": {"cue_id": "c2", "pause_word_index": 0, "left_word": "And", "right_word": "then",
                                  "pause_start_ms": 5200, "pause_end_ms": 9700, "gap_ms": 4500},
                 "target_cues": [{"cue_id": "c2", "start_ms": 5000, "end_ms": 11000, "chinese_text": "然后我们继续", "english_text": "And then we continue"}],
                 "context_before": [], "context_after": [], "upstream_evidence": {"fusion": {}, "pass1": [], "pass2": []}},
            ],
            "cat_a": [
                {"card_id": "cat_a_001", "queue": "cat_a", "severity": "s1", "risk_score": 45.0,
                 "title": "融合替换高分歧", "push_reasons": ["融合替换"], "rule_ids": [],
                 "start_ms": 15000, "end_ms": 18000, "cue_ids": ["c3"], "pause_detail": None,
                 "target_cues": [{"cue_id": "c3", "start_ms": 15000, "end_ms": 18000, "chinese_text": "测试句子", "english_text": "Test sentence"}],
                 "context_before": [], "context_after": [], "upstream_evidence": {"fusion": {}, "pass1": [], "pass2": []}},
            ],
            "cat_b": [
                {"card_id": "cat_b_001", "queue": "cat_b", "severity": "info", "risk_score": 0.0,
                 "title": "Cat-B 无偏片段 #1", "push_reasons": ["无偏抽样"], "rule_ids": [],
                 "start_ms": 20000, "end_ms": 50000, "cue_ids": ["c4"], "pause_detail": None,
                 "target_cues": [{"cue_id": "c4", "start_ms": 20000, "end_ms": 23000, "chinese_text": "这段翻译很自然", "english_text": "Very natural"}],
                 "context_before": [], "context_after": [], "upstream_evidence": {"fusion": {}, "pass1": [], "pass2": []}},
            ],
            "all_cards": [],
            "timeline_markers": [{"card_id": "must_001", "queue": "must_review", "kind": "s0", "rule_ids": ["R8"], "start_ms": 1000, "end_ms": 3000, "label": "R8"}],
        },
    }
    report["review_queue"]["all_cards"] = (
        report["review_queue"]["must_review"]
        + report["review_queue"]["cat_a"]
        + report["review_queue"]["cat_b"]
    )
    (ws / "qc" / "qc_report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    return ws, sha256(draft_bytes).hexdigest()


class _FakeSocket:
    def __init__(self, raw_request: bytes):
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *_args, **_kwargs):
        return self._rfile if "r" in mode else self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def raw_response(self) -> bytes:
        return self._wfile.getvalue()


def _dispatch(service, method: str, path: str, *, headers: dict | None = None, json_body: dict | None = None):
    body = json.dumps(json_body, ensure_ascii=False).encode("utf-8") if json_body is not None else b""
    hdrs = {"Host": "127.0.0.1", "Connection": "close", **(headers or {})}
    if json_body is not None:
        hdrs["Content-Type"] = "application/json"
        hdrs["Content-Length"] = str(len(body))
    lines = [f"{method} {path} HTTP/1.1"] + [f"{k}: {v}" for k, v in hdrs.items()]
    raw_req = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + body
    sock = _FakeSocket(raw_req)
    fake_server = SimpleNamespace(service=service)
    _ReviewRequestHandler(sock, ("127.0.0.1", 0), fake_server)
    raw_resp = sock.raw_response()
    head, _, resp_body = raw_resp.partition(b"\r\n\r\n")
    head_lines = head.decode("utf-8").split("\r\n")
    status = int(head_lines[0].split(" ", 2)[1])
    resp_headers = {}
    for line in head_lines[1:]:
        k, _, v = line.partition(":")
        resp_headers[k.strip().lower()] = v.strip()
    return status, resp_headers, resp_body


def test_webui_http_routes_range_streaming_decisions_and_persistence(tmp_path):
    ws, draft_sha = _build_workspace(tmp_path)
    apply_calls = []
    service = build_review_service(
        ReviewWorkbenchConfig(workspace=ws, host="127.0.0.1", port=0),
        apply_and_rerun=lambda *, review_decisions_path: (apply_calls.append(review_decisions_path) or {"status": "succeeded"}),
    )

    # 1. Health & static assets (index.html, styles.css, app.js)
    status, _, body = _dispatch(service, "GET", "/api/health")
    assert status == 200 and json.loads(body)["status"] == "ok"

    status, _, html = _dispatch(service, "GET", "/")
    assert status == 200 and b"QC DESK" in html and b"/static/app.js" in html and b"trim_start" in html
    assert b'id="rich-tooltip"' in html and b"data-tip=" in html
    assert b'id="chunking-drilldown-drawer" class="chunking-drawer hidden"' in html
    assert html.index(b'id="health-funnel"') < html.index(b'id="chunking-drilldown-drawer"') < html.index(b'id="workspace"')
    assert b'data-mode="pre_chunking"' in html and b'data-tip="mode_pre"' in html
    for label in ("切块前核听", "必修红线", "高危重点", "随机连播"):
        assert label.encode("utf-8") in html
    assert b"Cat-A" not in html and b"Cat-B" not in html

    status, _, js = _dispatch(service, "GET", "/static/app.js")
    assert status == 200 and b"ArrowLeft" in js and b"shiftKey" in js and b"split_at_pause" in js
    for token in (b"TOOLTIPS", b"diag_C1", b"diag_C2", b"diag_C3", b"chunking-drilldown-drawer", b"/?mode=pre_chunking"):
        assert token in js
    assert b"toggle-chunking-drilldown-btn" in js
    assert "已全量截取核听片段".encode("utf-8") in js

    # 2. HTTP Range streaming (206 Partial Content) for instant video scrubbing
    status, hdrs, chunk = _dispatch(service, "GET", "/api/media/source_video", headers={"Range": "bytes=0-9"})
    assert status == 206
    assert hdrs["content-range"] == "bytes 0-9/36"
    assert chunk == b"0123456789"

    # 3. Initial session is BLOCKED with 2 unresolved S0 blockers
    status, _, body = _dispatch(service, "GET", "/api/session")
    session = json.loads(body)
    assert status == 200
    assert session["gate"]["gate_status"] == "BLOCKED"
    assert session["gate"]["unresolved_s0_count"] == 2
    assert session["final_bilingual_draft_sha256"] == draft_sha
    report = json.loads((ws / "qc" / "qc_report.json").read_text(encoding="utf-8"))
    assert set(session["chunking_diagnostics"]) == {"C1", "C2", "C3"}
    assert session["chunking_diagnostics"] == report["chunking_diagnostics"]
    assert session["clips"] == report["clips"]
    assert session["clips"][0]["cue_ids"] == ["c2"]
    assert not session["direct_metrics"].keys() & session["chunking_diagnostics"].keys()

    # 4. Inline edit on must_001 (R8) + R11 trim_start on must_002 -> unblocks S0 and writes review_decisions.json!
    status, _, body = _dispatch(service, "POST", "/api/decisions", json_body={
        "card_id": "must_001", "status": "pass",
        "inline_edits": [{"cue_id": "c1", "before_chinese": "warns是对的", "after_chinese": "沃伦是对的"}],
    })
    assert status == 200
    assert json.loads(body)["gate"]["unresolved_s0_count"] == 1
    assert (ws / "review_decisions.json").is_file()

    status, _, body = _dispatch(service, "POST", "/api/decisions", json_body={
        "card_id": "must_002", "status": "pass",
        "r11_disposition": {"action": "trim_start", "cue_id": "c2", "pause_word_index": 0, "pause_start_ms": 5200, "pause_end_ms": 9700},
    })
    assert status == 200
    s2 = json.loads(body)
    assert s2["gate"]["unresolved_s0_count"] == 0
    assert s2["gate"]["hard_redline_passed"] is True

    # 5. Tag Cat-A and Cat-B -> live O1/O2/M1 refresh!
    _dispatch(service, "POST", "/api/decisions", json_body={"card_id": "cat_a_001", "status": "s1"})
    _, _, body = _dispatch(service, "POST", "/api/decisions", json_body={"card_id": "cat_b_001", "status": "pass"})
    s3 = json.loads(body)
    assert s3["review_metrics"]["m1"]["cat_a_hit_rate"] == 1.0
    assert s3["review_metrics"]["o1"]["keep_cue"] == 1.0
    assert s3["review_metrics"]["o1"]["one_minus_hter_zh"] == 1.0

    # 6. Signoff -> READY
    status, _, body = _dispatch(service, "POST", "/api/signoff", json_body={"signed_by": "qa", "decision": "approved"})
    assert status == 200
    signed = json.loads(body)
    assert signed["gate"]["gate_status"] == "READY"
    assert signed["signoff"]["decision"] == "approved"

    # 7. Reload session persists all decisions & signoff
    _, _, body = _dispatch(service, "GET", "/api/session")
    reloaded = json.loads(body)
    assert set(reloaded["decisions"]) == {"must_001", "must_002", "cat_a_001", "cat_b_001"}
    assert reloaded["gate"]["gate_status"] == "READY"

    # 8. Pre-chunking mode (ADR-0044 extension)
    status, _, body = _dispatch(service, "GET", "/api/session?mode=pre_chunking")
    assert status == 200 and json.loads(body)["mode"] == "pre_chunking"

    # 9. Apply-and-rerun invokes injected callback
    status, _, body = _dispatch(service, "POST", "/api/apply-and-rerun", json_body={})
    assert status == 200 and len(apply_calls) == 1
    assert json.loads(body)["apply_result"]["status"] == "succeeded"

    # 10. Invalid card returns 400
    status, _, _ = _dispatch(service, "POST", "/api/decisions", json_body={"card_id": "nonexistent", "status": "pass"})
    assert status == 400


def test_final_qc_session_defaults_without_chunking_diagnostics_or_clips(tmp_path):
    ws, _ = _build_workspace(tmp_path)
    path = ws / "qc" / "qc_report.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    report.pop("chunking_diagnostics")
    report.pop("clips")
    path.write_text(json.dumps(report), encoding="utf-8")
    service = build_review_service(ReviewWorkbenchConfig(workspace=ws))

    status, _, body = _dispatch(service, "GET", "/api/session")
    assert status == 200
    session = json.loads(body)
    assert session["chunking_diagnostics"] == {}
    assert session["clips"] == []


def _write_test_wav(path, duration_ms: int = 3000, sample_rate: int = 16000) -> None:
    nframes = int(sample_rate * duration_ms / 1000)
    samples = [
        int(12000 * math.sin(2 * math.pi * 440 * i / sample_rate))
        for i in range(nframes)
    ]
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(struct.pack(f"<{nframes}h", *samples))


def _build_pre_chunking_workspace(tmp_path, *, with_valid_wav: bool = True):
    ws = tmp_path / "cnbc_2020_prechunk_ui"
    ws.mkdir(parents=True)
    if with_valid_wav:
        _write_test_wav(ws / "audio.wav", duration_ms=3000)
    packet = FusionReviewPacketDTO(
        asset_id="cnbc:2020:prechunk_ui",
        audio_sha256="1" * 64,
        aligned_asr_sha256="2" * 64,
        transcript_fusion_sha256="3" * 64,
        mode="official",
        arbiter_enabled=True,
        audio_duration_ms=3000,
        summary={"trigger_counts": {"F1": 1, "F3": 1}},
        items=(
            FusionReviewItemDTO(
                item_id="fr001",
                span_key="asr:aw10|off:ot10|500-1200",
                trigger_codes=("F3",),
                severity="s0",
                start_ms=500,
                end_ms=1200,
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
            FusionReviewItemDTO(
                item_id="fr002",
                span_key="asr:none|off:ot20,ot21,ot22,ot23|1600-2400",
                trigger_codes=("F1",),
                severity="s0",
                start_ms=1600,
                end_ms=2400,
                asr_word_ids=(),
                official_token_ids=("ot20", "ot21", "ot22", "ot23"),
                whisper_text="",
                parakeet_text="",
                official_text="every single year since",
                recommended_action="confirm_drop",
                recommended_text="",
                arbiter_status="ok",
                context_before="we have done that",
                context_after="1965 in Omaha",
                reason="F1_large_official_drop(4w): unspoken",
            ),
        ),
    )
    (ws / "fusion_review_packet.json").write_text(json.dumps(packet.to_dict(), ensure_ascii=False), encoding="utf-8")
    return ws


def test_pre_chunking_dedicated_ui_audio_slice_and_resolved_results(tmp_path):
    ws = _build_pre_chunking_workspace(tmp_path, with_valid_wav=True)
    service = build_review_service(ReviewWorkbenchConfig(workspace=ws, mode="pre_chunking"))

    # 1. Default root serves dedicated ASR listening UI (no video/heatmap/KPI clutter)
    status, _, html = _dispatch(service, "GET", "/")
    assert status == 200
    assert "ASR 核听".encode("utf-8") in html
    assert b"/static/pre_chunking.js" in html
    assert b"/static/pre_chunking.css" in html
    assert b"<video" not in html
    assert b"TIMELINE RISK SCRUBBER" not in html
    assert b"O1 Keep" not in html

    # Explicit static assets load cleanly
    status, _, js = _dispatch(service, "GET", "/static/pre_chunking.js")
    assert status == 200 and b"/api/media/audio_slice" in js
    assert b'abstain: "Parakeet' in js
    assert b"resolveCandidateAction" in js
    assert b"delete_asr" in js
    status, _, css = _dispatch(service, "GET", "/static/pre_chunking.css")
    assert status == 200 and b".slice-deck" in css

    # 2. WAV audio slice endpoint extracts accurate PCM clip and supports Range 206
    status, hdrs, wav_body = _dispatch(service, "GET", "/api/media/audio_slice?start_ms=500&end_ms=1500")
    assert status == 200
    assert hdrs["content-type"] == "audio/wav"
    assert hdrs["x-slice-start-ms"] == "500"
    assert hdrs["x-slice-end-ms"] == "1500"
    assert hdrs["x-audio-duration-ms"] == "3000"
    with wave.open(io.BytesIO(wav_body), "rb") as sliced:
        assert sliced.getnchannels() == 1
        assert sliced.getsampwidth() == 2
        assert sliced.getframerate() == 16000
        assert sliced.getnframes() == 16000

    status, hdrs, partial = _dispatch(
        service,
        "GET",
        "/api/media/audio_slice?start_ms=500&end_ms=1500",
        headers={"Range": "bytes=0-43"},
    )
    assert status == 206
    assert hdrs["content-range"].startswith("bytes 0-43/")
    assert partial[:4] == b"RIFF" and partial[8:12] == b"WAVE"

    # Malformed slice queries return 400
    assert _dispatch(service, "GET", "/api/media/audio_slice?start_ms=500")[0] == 400
    assert _dispatch(service, "GET", "/api/media/audio_slice?start_ms=1500&end_ms=500")[0] == 400
    assert _dispatch(service, "GET", "/api/media/audio_slice?start_ms=abc&end_ms=500")[0] == 400

    # 3. Enriched pre-chunking session tracks stats, resolved_result, and confirm_drop toggle cleanup
    status, _, body = _dispatch(service, "GET", "/api/session?mode=pre_chunking")
    assert status == 200
    session = json.loads(body)
    assert session["has_qc_report"] is False
    assert session["packet_summary"]["trigger_counts"] == {"F1": 1, "F3": 1}
    assert "chunking_diagnostics" not in session and "clips" not in session
    assert session["stats"]["total_count"] == 2
    assert session["stats"]["pending_count"] == 2
    assert session["media"]["audio_slice_url_template"] == "/api/media/audio_slice?start_ms={start_ms}&end_ms={end_ms}"
    assert session["review_queue"]["all_cards"][0]["resolved_result"] is None

    # First confirm_drop on fr002 -> adds to confirmed_drop_keys
    status, _, body = _dispatch(
        service,
        "POST",
        "/api/decisions?mode=pre_chunking",
        json_body={"item_id": "fr002", "action": "confirm_drop", "note": "not spoken"},
    )
    assert status == 200
    s1 = json.loads(body)
    card2 = next(c for c in s1["review_queue"]["all_cards"] if c["item_id"] == "fr002")
    assert card2["resolved_result"]["action"] == "confirm_drop"
    assert card2["resolved_result"]["text"] == ""
    persisted = FusionReviewDecisionsDTO.from_dict(json.loads((ws / "fusion_review_decisions.json").read_text()))
    assert "asr:none|off:ot20,ot21,ot22,ot23|1600-2400" in persisted.confirmed_drop_keys

    # Re-decide fr002 to adopt_official -> removes span_key from confirmed_drop_keys!
    status, _, body = _dispatch(
        service,
        "POST",
        "/api/decisions?mode=pre_chunking",
        json_body={"item_id": "fr002", "action": "adopt_official", "note": "actually heard"},
    )
    assert status == 200
    s2 = json.loads(body)
    card2 = next(c for c in s2["review_queue"]["all_cards"] if c["item_id"] == "fr002")
    assert card2["resolved_result"]["action"] == "adopt_official"
    assert card2["resolved_result"]["text"] == "every single year since"
    assert card2["resolved_result"]["is_override"] is True
    persisted2 = FusionReviewDecisionsDTO.from_dict(json.loads((ws / "fusion_review_decisions.json").read_text()))
    assert "asr:none|off:ot20,ot21,ot22,ot23|1600-2400" not in persisted2.confirmed_drop_keys

    # Custom text decision on fr001
    status, _, body = _dispatch(
        service,
        "POST",
        "/api/decisions?mode=pre_chunking",
        json_body={"item_id": "fr001", "action": "custom_text", "custom_text": "Dr. Fauci"},
    )
    assert status == 200
    s3 = json.loads(body)
    card1 = next(c for c in s3["review_queue"]["all_cards"] if c["item_id"] == "fr001")
    assert card1["resolved_result"]["text"] == "Dr. Fauci"
    assert card1["resolved_result"]["is_override"] is True
    assert s3["stats"]["pending_count"] == 0


def test_audio_slice_handles_missing_and_corrupted_audio(tmp_path):
    ws = _build_pre_chunking_workspace(tmp_path, with_valid_wav=False)
    service = build_review_service(ReviewWorkbenchConfig(workspace=ws, mode="pre_chunking"))
    assert _dispatch(service, "GET", "/api/media/audio_slice?start_ms=0&end_ms=500")[0] == 404

    (ws / "audio.wav").write_bytes(b"NOT_A_VALID_WAV")
    assert _dispatch(service, "GET", "/api/media/audio_slice?start_ms=0&end_ms=500")[0] == 422

    # Final QC workspace still serves index.html at / and pre_chunking.html at /?mode=pre_chunking
    qc_ws, _ = _build_workspace(tmp_path)
    qc_service = build_review_service(ReviewWorkbenchConfig(workspace=qc_ws, mode="final_qc"))
    status, _, html_qc = _dispatch(qc_service, "GET", "/")
    assert status == 200 and b"QC DESK" in html_qc
    status, _, html_pre = _dispatch(qc_service, "GET", "/?mode=pre_chunking")
    assert status == 200 and b"/static/pre_chunking.js" in html_pre
