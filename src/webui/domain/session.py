"""Pure review session domain logic: evidence cards, decision validation, and live O1/O2/M1."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from archive_core.interfaces.review import (
    FusionReviewDecisionDTO,
    FusionReviewDecisionsDTO,
    FusionReviewPacketDTO,
    InlineEditDTO,
    R11DispositionDTO,
    ReviewCardDecisionDTO,
    ReviewDecisionsDTO,
    ReviewSignoffDTO,
    compute_review_metrics_snapshot,
)


_ENGINEERING_RULES = frozenset({"R1", "R2", "R3", "R4", "R5", "R6"})
_CONTENT_RULES = ("R8", "R9", "R10", "R11", "R12", "R13")


def parse_card_decision_payload(
    payload: Mapping[str, Any],
    *,
    card: Mapping[str, Any],
    updated_at: str,
) -> ReviewCardDecisionDTO:
    """Validate and construct a ReviewCardDecisionDTO against its target evidence card."""
    if not isinstance(payload, Mapping):
        raise ValueError("decision payload must be a JSON object")
    card_id = str(card["card_id"])
    queue = str(card.get("queue") or payload.get("queue") or "cat_a")
    cue_ids = tuple(str(cid) for cid in (card.get("cue_ids") or ()) if isinstance(cid, str))
    rule_ids = tuple(str(rid) for rid in (card.get("rule_ids") or ()) if isinstance(rid, str))

    status = str(payload.get("status") or "").strip().lower()
    if not status:
        raise ValueError("status is required (pass, s0, s1, s2, waive)")
    note = str(payload.get("note") or "")

    raw_edits = payload.get("inline_edits") or ()
    if not isinstance(raw_edits, (list, tuple)):
        raise ValueError("inline_edits must be an array")
    edits: list[InlineEditDTO] = []
    for item in raw_edits:
        if not isinstance(item, Mapping):
            raise ValueError("each inline_edit must be an object")
        edit = InlineEditDTO.from_dict(item)
        if edit.is_changed:
            edits.append(edit)

    raw_r11 = payload.get("r11_disposition")
    r11_disp = R11DispositionDTO.from_dict(raw_r11) if raw_r11 is not None else None
    if r11_disp is not None and cue_ids and r11_disp.cue_id not in cue_ids:
        raise ValueError(f"r11_disposition cue_id {r11_disp.cue_id!r} is not part of card {card_id!r}")

    return ReviewCardDecisionDTO(
        card_id=card_id,
        queue=queue,
        cue_ids=cue_ids,
        status=status,
        rule_ids=rule_ids,
        note=note,
        inline_edits=tuple(edits),
        r11_disposition=r11_disp,
        updated_at=updated_at,
    )


def compute_effective_gate(
    report: Mapping[str, Any],
    decisions_dto: ReviewDecisionsDTO,
) -> dict[str, Any]:
    """Recompute effective redlines, unresolved S0 count, and gate status (BLOCKED / REVIEW_NEEDED / READY)."""
    raw_redlines = dict(report.get("raw_redlines") or report.get("redlines") or {})
    effective_redlines = dict(raw_redlines)
    findings = report.get("findings") or ()
    cards = (report.get("review_queue") or {}).get("all_cards") or ()
    card_by_id = {str(c["card_id"]): c for c in cards if isinstance(c, Mapping) and "card_id" in c}

    resolved_targets = decisions_dto.resolved_s0_targets()
    resolved_cards = {d.card_id for d in decisions_dto.decisions if d.resolves_s0_redline}

    unresolved_s0 = 0
    for rule_id in _ENGINEERING_RULES:
        if raw_redlines.get(rule_id) == "FAIL":
            unresolved_s0 += max(1, sum(1 for f in findings if f.get("rule_id") == rule_id))
    if raw_redlines.get("R7") == "FAIL":
        unresolved_s0 += max(1, sum(1 for f in findings if f.get("rule_id") == "R7"))

    for rule_id in _CONTENT_RULES:
        rule_findings = [f for f in findings if f.get("rule_id") == rule_id]
        if not rule_findings:
            effective_redlines[rule_id] = "PASS"
            continue
        remaining = 0
        for finding in rule_findings:
            cid = finding.get("cue_id")
            details = finding.get("details") if isinstance(finding.get("details"), Mapping) else {}
            detail_cids = [c for c in (details.get("cue_ids") or ()) if isinstance(c, str)]
            matched = (
                (rule_id, cid) in resolved_targets
                or (rule_id, None) in resolved_targets
                or any((rule_id, dcid) in resolved_targets for dcid in detail_cids)
            )
            if not matched:
                for card_id_key in resolved_cards:
                    card = card_by_id.get(card_id_key)
                    if card and rule_id in (card.get("rule_ids") or ()) and (
                        cid is None or cid in (card.get("cue_ids") or ())
                    ):
                        matched = True
                        break
            if not matched:
                remaining += 1
        unresolved_s0 += remaining
        effective_redlines[rule_id] = "FAIL" if remaining > 0 else "WAIVED"

    # Also count reviewer-tagged Cat-A / Cat-B S0 that haven't been modified/waived away.
    reviewer_s0 = sum(
        1 for d in decisions_dto.decisions
        if d.queue in {"cat_a", "cat_b"} and d.status == "s0" and not d.has_subtitle_modifications
    )
    total_unresolved_s0 = unresolved_s0 + reviewer_s0

    hard_passed = "FAIL" not in effective_redlines.values() and reviewer_s0 == 0
    s1_lint_total = int((report.get("s1_lint") or {}).get("total") or 0)
    if not hard_passed:
        gate_status = "BLOCKED"
    elif decisions_dto.signoff is not None and decisions_dto.signoff.decision == "approved":
        gate_status = "READY"
    elif s1_lint_total > 0 or any(v == "WAIVED" for v in effective_redlines.values()):
        gate_status = "REVIEW_NEEDED"
    else:
        gate_status = "READY"

    return {
        "gate_status": gate_status,
        "hard_redline_passed": hard_passed,
        "unresolved_s0_count": total_unresolved_s0,
        "effective_redlines": effective_redlines,
        "raw_redlines": raw_redlines,
        "has_subtitle_modifications": decisions_dto.has_subtitle_modifications(),
    }


def apply_card_decision(
    current: ReviewDecisionsDTO,
    decision: ReviewCardDecisionDTO,
    *,
    report: Mapping[str, Any],
    updated_at: str,
) -> ReviewDecisionsDTO:
    """Upsert one card decision and recompute the O1/O2/M1 metrics snapshot."""
    existing = [item for item in current.decisions if item.card_id != decision.card_id]
    existing.append(decision)
    existing.sort(key=lambda item: item.card_id)

    cards = (report.get("review_queue") or {}).get("all_cards") or ()
    auto_s0 = [f for f in (report.get("findings") or ()) if f.get("rule_id") != "R7"]
    metrics_snapshot = compute_review_metrics_snapshot(cards, existing, auto_s0)
    return ReviewDecisionsDTO(
        asset_id=current.asset_id,
        qc_report_sha256=current.qc_report_sha256,
        final_bilingual_draft_sha256=current.final_bilingual_draft_sha256,
        decisions=tuple(existing),
        metrics_snapshot=metrics_snapshot,
        signoff=current.signoff,
        mode=current.mode,
        updated_at=updated_at,
    )


def apply_signoff(
    current: ReviewDecisionsDTO,
    *,
    signed_by: str,
    decision: str,
    note: str,
    signed_at: str,
    report: Mapping[str, Any],
) -> ReviewDecisionsDTO:
    """Attach reviewer signoff after validating that approved signoff has zero unresolved S0 blockers."""
    signoff = ReviewSignoffDTO(signed_by=signed_by, signed_at=signed_at, decision=decision, note=note)
    updated = ReviewDecisionsDTO(
        asset_id=current.asset_id,
        qc_report_sha256=current.qc_report_sha256,
        final_bilingual_draft_sha256=current.final_bilingual_draft_sha256,
        decisions=current.decisions,
        metrics_snapshot=current.metrics_snapshot,
        signoff=signoff,
        mode=current.mode,
        updated_at=signed_at,
    )
    gate = compute_effective_gate(report, updated)
    if decision == "approved" and not gate["hard_redline_passed"]:
        raise ValueError(
            f"存在 {gate['unresolved_s0_count']} 处未处置 S0 红线阻断，须修复或显式处置/豁免后才能签字放行。"
        )
    return updated


def build_session_view(
    *,
    report: Mapping[str, Any],
    decisions_dto: ReviewDecisionsDTO,
    qc_report_sha256: str,
    final_bilingual_draft_sha256: str,
    media_info: Mapping[str, Any],
    mode: str = "final_qc",
    can_apply_and_rerun: bool = False,
    can_continue_render: bool = False,
) -> dict[str, Any]:
    """Assemble the full JSON payload consumed by the broadcast-room WebUI."""
    review_queue = report.get("review_queue") or {}
    cards = review_queue.get("all_cards") or ()
    auto_s0 = [f for f in (report.get("findings") or ()) if f.get("rule_id") != "R7"]
    metrics_snapshot = compute_review_metrics_snapshot(cards, decisions_dto.decisions, auto_s0)
    gate = compute_effective_gate(report, decisions_dto)

    decision_map = {item.card_id: item.to_dict() for item in decisions_dto.decisions}

    if mode == "pre_chunking":
        # Fallback projection when switching to pre_chunking from a final_qc workspace without a packet.
        pre_cards = [
            card for card in (review_queue.get("must_review") or ())
            if "R10" in (card.get("rule_ids") or ())
        ]
        queues = {
            "must_review": pre_cards,
            "cat_a": [],
            "cat_b": [],
            "all_cards": pre_cards,
            "summary": {
                "must_review_count": len(pre_cards),
                "s0_card_count": len(pre_cards),
                "s1_lint_card_count": 0,
                "cat_a_count": 0,
                "cat_b_count": 0,
                "cat_b_total_duration_ms": 0,
            },
            "timeline_markers": [
                m for m in (review_queue.get("timeline_markers") or ())
                if "R10" in (m.get("rule_ids") or ())
            ],
        }
    else:
        queues = review_queue

    return {
        "schema_version": "webui.session.v1",
        "mode": mode,
        "supported_modes": [
            {"id": "final_qc", "label": "终审模式 (ADR-0041)", "active": True},
            {"id": "pre_chunking", "label": "切块前核听 (ADR-0044)", "active": True},
        ],
        "asset_id": report.get("asset_id", ""),
        "completed_at": report.get("completed_at"),
        "qc_report_sha256": qc_report_sha256,
        "final_bilingual_draft_sha256": final_bilingual_draft_sha256,
        "using_reviewed_draft": bool(report.get("using_reviewed_draft", False)),
        "duration_ms": (report.get("kpis") or {}).get("total_duration_ms") or 0,
        "gate": gate,
        "kpis": report.get("kpis") or {},
        "direct_metrics": report.get("direct_metrics") or {},
        "chunking_diagnostics": report.get("chunking_diagnostics") or {},
        "clips": report.get("clips") or [],
        "outcome_metrics": report.get("outcome_metrics") or {},
        "review_metrics": metrics_snapshot,
        "s1_lint": report.get("s1_lint") or {"total": 0, "hit_count": 0, "counts": {}, "hits": []},
        "health_funnel": report.get("health_funnel") or [],
        "comparison_summary": report.get("comparison_summary") or {},
        "config_fingerprint": report.get("config_fingerprint") or {},
        "review_queue": queues,
        "decisions": decision_map,
        "decisions_document": decisions_dto.to_dict(),
        "signoff": decisions_dto.signoff.to_dict() if decisions_dto.signoff else None,
        "media": dict(media_info),
        "capabilities": {
            "can_apply_and_rerun": can_apply_and_rerun,
            "can_continue_render": can_continue_render,
        },
    }


def parse_fusion_decision_payload(
    payload: Mapping[str, Any],
    *,
    packet: FusionReviewPacketDTO,
    updated_at: str,
) -> FusionReviewDecisionDTO:
    """Validate one pre-chunking listening decision against its immutable packet item."""
    if not isinstance(payload, Mapping):
        raise ValueError("decision payload must be a JSON object")
    item_id = str(payload.get("item_id") or payload.get("card_id") or "").strip()
    item = next((i for i in packet.items if i.item_id == item_id), None)
    if item is None:
        raise ValueError(f"unknown fusion review item: {item_id!r}")
    action = str(payload.get("action") or "").strip().lower()
    if not action:
        # Map quick status shortcuts if sent by generic UI controls
        status = str(payload.get("status") or "").strip().lower()
        action = {
            "pass": "keep_default",
            "waive": "confirm_drop",
            "s0": "adopt_official" if item.official_text else "adopt_whisper",
        }.get(status, "")
    if not action:
        raise ValueError("action is required for pre_chunking decision")
    custom_text = payload.get("custom_text")
    if custom_text is not None:
        custom_text = str(custom_text).strip() or None
    return FusionReviewDecisionDTO(
        item_id=item.item_id,
        span_key=item.span_key,
        action=action,
        asr_word_ids=item.asr_word_ids,
        official_token_ids=item.official_token_ids,
        custom_text=custom_text,
        note=str(payload.get("note") or ""),
        actual_listening_evidence=bool(payload.get("actual_listening_evidence", True)),
        updated_at=updated_at,
    )


def apply_fusion_decision(
    current: FusionReviewDecisionsDTO,
    decision: FusionReviewDecisionDTO,
    *,
    updated_at: str,
) -> FusionReviewDecisionsDTO:
    existing = [item for item in current.decisions if item.item_id != decision.item_id]
    existing.append(decision)
    existing.sort(key=lambda item: item.item_id)
    confirmed_set = set(current.confirmed_drop_keys)
    if decision.action == "confirm_drop":
        confirmed_set.add(decision.span_key)
    else:
        confirmed_set.discard(decision.span_key)
    for item in existing:
        if item.action == "confirm_drop":
            confirmed_set.add(item.span_key)
    confirmed = tuple(sorted(confirmed_set))
    return FusionReviewDecisionsDTO(
        asset_id=current.asset_id,
        audio_sha256=current.audio_sha256,
        aligned_asr_sha256=current.aligned_asr_sha256,
        transcript_fusion_sha256=current.transcript_fusion_sha256,
        packet_sha256=current.packet_sha256,
        decisions=tuple(existing),
        confirmed_drop_keys=confirmed,
        signoff=current.signoff,
        updated_at=updated_at,
    )


def apply_fusion_signoff(
    current: FusionReviewDecisionsDTO,
    *,
    packet: FusionReviewPacketDTO,
    signed_by: str,
    decision: str,
    note: str,
    signed_at: str,
) -> FusionReviewDecisionsDTO:
    decided_ids = {d.item_id for d in current.decisions}
    pending = sum(1 for item in packet.items if item.actual_listening_required and item.item_id not in decided_ids)
    if decision == "approved" and pending > 0:
        raise ValueError(f"尚有 {pending} 条必听切块前核听项未定标，请全部听审后再签字放行。")
    signoff = ReviewSignoffDTO(signed_by=signed_by, signed_at=signed_at, decision=decision, note=note)
    return FusionReviewDecisionsDTO(
        asset_id=current.asset_id,
        audio_sha256=current.audio_sha256,
        aligned_asr_sha256=current.aligned_asr_sha256,
        transcript_fusion_sha256=current.transcript_fusion_sha256,
        packet_sha256=current.packet_sha256,
        decisions=current.decisions,
        confirmed_drop_keys=current.confirmed_drop_keys,
        signoff=signoff,
        updated_at=signed_at,
    )


def _resolve_fusion_result(
    item: Any,
    decision: FusionReviewDecisionDTO,
) -> dict[str, Any]:
    """Compute the concrete post-review English span text for one human listening decision."""
    action = decision.action
    if action == "adopt_official":
        resolved_text = item.official_text
    elif action == "adopt_whisper":
        resolved_text = item.whisper_text
    elif action == "adopt_parakeet":
        resolved_text = item.parakeet_text or ""
    elif action == "custom_text":
        resolved_text = decision.custom_text or ""
    elif action in {"delete_asr", "confirm_drop"}:
        resolved_text = ""
    else:
        resolved_text = item.recommended_text

    is_override = (
        action != item.recommended_action
        or (
            action == "custom_text"
            and (decision.custom_text or "").strip() != (item.recommended_text or "").strip()
        )
    )
    return {
        "action": action,
        "text": resolved_text,
        "is_override": is_override,
        "note": decision.note,
        "updated_at": decision.updated_at,
    }


def build_pre_chunking_session_view(
    *,
    packet: FusionReviewPacketDTO,
    packet_sha256: str,
    decisions_dto: FusionReviewDecisionsDTO,
    media_info: Mapping[str, Any],
    can_apply_and_rerun: bool = False,
    has_qc_report: bool = False,
) -> dict[str, Any]:
    """Build standalone pre_chunking WebUI session requiring ONLY fusion_review_packet.json + audio.wav."""
    decision_obj_map = {item.item_id: item for item in decisions_dto.decisions}
    decision_map = {item.item_id: item.to_dict() for item in decisions_dto.decisions}
    cards = []
    markers = []
    trigger_counts: dict[str, int] = {}
    action_counts: dict[str, int] = {}
    for item in packet.items:
        dec_obj = decision_obj_map.get(item.item_id)
        for code in item.trigger_codes:
            trigger_counts[code] = trigger_counts.get(code, 0) + 1
        if dec_obj is not None:
            action_counts[dec_obj.action] = action_counts.get(dec_obj.action, 0) + 1
        cards.append({
            "card_id": item.item_id,
            "item_id": item.item_id,
            "span_key": item.span_key,
            "queue": "must_review",
            "severity": item.severity,
            "risk_score": 95.0 if item.severity == "s0" else 60.0,
            "title": f"{'/'.join(item.trigger_codes)} · 切块前核听",
            "push_reasons": [item.reason] if item.reason else list(item.trigger_codes),
            "reason": item.reason,
            "rule_ids": list(item.trigger_codes),
            "start_ms": item.start_ms,
            "end_ms": item.end_ms,
            "duration_ms": item.end_ms - item.start_ms,
            "actual_listening_required": item.actual_listening_required,
            "cue_ids": [],
            "asr_word_ids": list(item.asr_word_ids),
            "official_token_ids": list(item.official_token_ids),
            "candidates": {
                "whisper": item.whisper_text,
                "parakeet": item.parakeet_text,
                "official": item.official_text,
            },
            "recommended_action": item.recommended_action,
            "recommended_text": item.recommended_text,
            "arbiter_status": item.arbiter_status,
            "context_before_text": item.context_before,
            "context_after_text": item.context_after,
            "resolved_result": _resolve_fusion_result(item, dec_obj) if dec_obj is not None else None,
            "target_cues": [],
            "context_before": [],
            "context_after": [],
            "upstream_evidence": {
                "fusion": {
                    "whisper": item.whisper_text,
                    "parakeet": item.parakeet_text,
                    "official": item.official_text,
                    "arbiter_status": item.arbiter_status,
                    "trigger_codes": list(item.trigger_codes),
                },
                "pass1": [],
                "pass2": [],
            },
        })
        markers.append({
            "card_id": item.item_id,
            "queue": "must_review",
            "kind": item.severity,
            "rule_ids": list(item.trigger_codes),
            "start_ms": item.start_ms,
            "end_ms": item.end_ms,
            "label": "/".join(item.trigger_codes),
        })

    required_count = sum(1 for item in packet.items if item.actual_listening_required)
    pending_count = sum(
        1 for item in packet.items if item.actual_listening_required and item.item_id not in decision_map
    )
    gate_passed = pending_count == 0
    gate_status = (
        "READY"
        if gate_passed and (decisions_dto.signoff is not None and decisions_dto.signoff.decision == "approved" or not packet.items)
        else ("REVIEW_NEEDED" if gate_passed else "BLOCKED")
    )
    enriched_media = dict(media_info)
    if enriched_media.get("has_audio"):
        enriched_media["audio_slice_url_template"] = "/api/media/audio_slice?start_ms={start_ms}&end_ms={end_ms}"
    return {
        "schema_version": "webui.pre-chunking-session.v1",
        "mode": "pre_chunking",
        "supported_modes": [
            {"id": "pre_chunking", "label": "切块前核听 (ADR-0044)", "active": True},
            {"id": "final_qc", "label": "终审模式 (ADR-0041)", "active": has_qc_report},
        ],
        "has_qc_report": has_qc_report,
        "asset_id": packet.asset_id,
        "packet_sha256": packet_sha256,
        "packet_summary": packet.to_dict()["summary"],
        "fusion_mode": packet.mode,
        "arbiter_enabled": packet.arbiter_enabled,
        "duration_ms": packet.audio_duration_ms,
        "stats": {
            "total_count": len(packet.items),
            "required_count": required_count,
            "decided_count": len(decision_map),
            "pending_count": pending_count,
            "trigger_counts": trigger_counts,
            "action_counts": action_counts,
        },
        "gate": {
            "gate_status": gate_status,
            "hard_redline_passed": gate_passed,
            "unresolved_s0_count": pending_count,
            "effective_redlines": {"FUSION_GATE": "PASS" if gate_passed else "FAIL"},
            "raw_redlines": {"FUSION_GATE": "PASS" if not packet.items else "FAIL"},
            "has_subtitle_modifications": bool(decisions_dto.decisions),
        },
        "review_queue": {
            "must_review": cards,
            "cat_a": [],
            "cat_b": [],
            "all_cards": cards,
            "summary": {
                "must_review_count": len(cards),
                "s0_card_count": sum(1 for c in cards if c["severity"] == "s0"),
                "s1_lint_card_count": sum(1 for c in cards if c["severity"] == "s1"),
                "cat_a_count": 0,
                "cat_b_count": 0,
                "cat_b_total_duration_ms": 0,
            },
            "timeline_markers": markers,
        },
        "decisions": decision_map,
        "decisions_document": decisions_dto.to_dict(),
        "signoff": decisions_dto.signoff.to_dict() if decisions_dto.signoff else None,
        "media": enriched_media,
        "capabilities": {
            "can_apply_and_rerun": can_apply_and_rerun,
            "can_continue_render": False,
        },
    }
