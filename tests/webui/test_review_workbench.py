"""Offline tests for src/webui/ HTTP routing, Range 206 streaming, and live O1/O2/M1 persistence."""

from hashlib import sha256
import io
import json
from types import SimpleNamespace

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
        "outcome_metrics": {"O3": {"id": "O3", "value": 96.5, "unit": "%"}},
        "health_funnel": [{"stage": "fusion", "title": "1. 官网稿融合", "status": "PASS", "s0_blockers": 0}],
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

    status, _, js = _dispatch(service, "GET", "/static/app.js")
    assert status == 200 and b"ArrowLeft" in js and b"shiftKey" in js and b"split_at_pause" in js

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
