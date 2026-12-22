"""Application service orchestrating interactive review state and injected handoff callbacks."""

from __future__ import annotations

from collections.abc import Mapping
from threading import RLock
from typing import Any

from archive_core.interfaces.review import (
    FusionReviewDecisionsDTO,
    FusionReviewPacketDTO,
    ReviewDecisionsDTO,
)
from webui.domain.session import (
    apply_card_decision,
    apply_fusion_decision,
    apply_fusion_signoff,
    apply_signoff,
    build_pre_chunking_session_view,
    build_session_view,
    compute_effective_gate,
    parse_card_decision_payload,
    parse_fusion_decision_payload,
)

from .ports import ApplyAndRerunPort, ClockPort, ContinueRenderPort, ReviewWorkspaceStore


class ReviewWorkbenchService:
    """Thread-safe local review workbench use-case handler (supports final_qc and standalone pre_chunking)."""

    def __init__(
        self,
        *,
        store: ReviewWorkspaceStore,
        clock: ClockPort,
        apply_and_rerun: ApplyAndRerunPort | None = None,
        continue_render: ContinueRenderPort | None = None,
        default_mode: str = "final_qc",
    ) -> None:
        self._store = store
        self._clock = clock
        self._apply_and_rerun = apply_and_rerun
        self._continue_render = continue_render
        self._default_mode = default_mode
        self._lock = RLock()

    @property
    def default_mode(self) -> str:
        return self._default_mode

    def _effective_mode(self, mode: str | None) -> str:
        return mode or self._default_mode

    def _load_bound_state(self) -> tuple[dict[str, Any], str, str, ReviewDecisionsDTO]:
        report, report_sha = self._store.load_qc_report()
        draft_sha = self._store.final_bilingual_draft_sha256()
        asset_id = str(report.get("asset_id") or "")
        raw = self._store.load_review_decisions_json()
        dto: ReviewDecisionsDTO | None = None
        if raw is not None:
            try:
                candidate = ReviewDecisionsDTO.from_dict(raw)
                if (candidate.asset_id == asset_id
                        and candidate.final_bilingual_draft_sha256 == draft_sha
                        and candidate.qc_report_sha256 == report_sha):
                    dto = candidate
            except (ValueError, TypeError):
                dto = None
        if dto is None:
            dto = ReviewDecisionsDTO(
                asset_id=asset_id,
                qc_report_sha256=report_sha,
                final_bilingual_draft_sha256=draft_sha,
                mode=self._default_mode,
                updated_at=self._clock.now_utc(),
            )
        return report, report_sha, draft_sha, dto

    def _load_pre_chunking_state(self) -> tuple[FusionReviewPacketDTO, str, FusionReviewDecisionsDTO]:
        raw_packet, packet_sha = self._store.load_fusion_review_packet()
        packet = FusionReviewPacketDTO.from_dict(raw_packet)
        raw_dec = self._store.load_fusion_review_decisions_json()
        dto: FusionReviewDecisionsDTO | None = None
        if raw_dec is not None:
            try:
                candidate = FusionReviewDecisionsDTO.from_dict(raw_dec)
                if (
                    candidate.asset_id == packet.asset_id
                    and candidate.packet_sha256 == packet_sha
                    and candidate.aligned_asr_sha256 == packet.aligned_asr_sha256
                ):
                    dto = candidate
            except (ValueError, TypeError):
                dto = None
        if dto is None:
            dto = FusionReviewDecisionsDTO(
                asset_id=packet.asset_id,
                audio_sha256=packet.audio_sha256,
                aligned_asr_sha256=packet.aligned_asr_sha256,
                transcript_fusion_sha256=packet.transcript_fusion_sha256,
                packet_sha256=packet_sha,
                updated_at=self._clock.now_utc(),
            )
        return packet, packet_sha, dto

    def _try_load_pre_chunking_state(self) -> tuple[FusionReviewPacketDTO, str, FusionReviewDecisionsDTO] | None:
        try:
            return self._load_pre_chunking_state()
        except FileNotFoundError:
            return None

    def get_session(self, *, mode: str | None = None) -> dict[str, Any]:
        with self._lock:
            selected = self._effective_mode(mode)
            if selected == "pre_chunking":
                pre = self._try_load_pre_chunking_state()
                if pre is not None:
                    packet, packet_sha, dto = pre
                    return build_pre_chunking_session_view(
                        packet=packet,
                        packet_sha256=packet_sha,
                        decisions_dto=dto,
                        media_info=self._store.media_info(),
                        can_apply_and_rerun=self._apply_and_rerun is not None,
                        has_qc_report=self._store.has_qc_report(),
                    )
            report, report_sha, draft_sha, dto = self._load_bound_state()
            return build_session_view(
                report=report,
                decisions_dto=dto,
                qc_report_sha256=report_sha,
                final_bilingual_draft_sha256=draft_sha,
                media_info=self._store.media_info(),
                mode=selected,
                can_apply_and_rerun=self._apply_and_rerun is not None,
                can_continue_render=self._continue_render is not None,
            )

    def save_decision(self, payload: Mapping[str, Any], *, mode: str | None = None) -> dict[str, Any]:
        with self._lock:
            selected = self._effective_mode(mode)
            if selected == "pre_chunking":
                pre = self._try_load_pre_chunking_state()
                if pre is not None:
                    packet, packet_sha, current = pre
                    now = self._clock.now_utc()
                    decision = parse_fusion_decision_payload(payload, packet=packet, updated_at=now)
                    updated = apply_fusion_decision(current, decision, updated_at=now)
                    saved_path = self._store.save_fusion_review_decisions_json(updated.to_dict())
                    session = build_pre_chunking_session_view(
                        packet=packet,
                        packet_sha256=packet_sha,
                        decisions_dto=updated,
                        media_info=self._store.media_info(),
                        can_apply_and_rerun=self._apply_and_rerun is not None,
                        has_qc_report=self._store.has_qc_report(),
                    )
                    session["saved_path"] = saved_path
                    return session

            report, report_sha, draft_sha, current = self._load_bound_state()
            card_id = str(payload.get("card_id") or "")
            all_cards = (report.get("review_queue") or {}).get("all_cards") or ()
            card = next((c for c in all_cards if str(c.get("card_id")) == card_id), None)
            if card is None:
                raise ValueError(f"unknown review card: {card_id!r}")
            now = self._clock.now_utc()
            decision = parse_card_decision_payload(payload, card=card, updated_at=now)
            updated = apply_card_decision(current, decision, report=report, updated_at=now)
            saved_path = self._store.save_review_decisions_json(updated.to_dict())
            session = build_session_view(
                report=report,
                decisions_dto=updated,
                qc_report_sha256=report_sha,
                final_bilingual_draft_sha256=draft_sha,
                media_info=self._store.media_info(),
                mode=selected,
                can_apply_and_rerun=self._apply_and_rerun is not None,
                can_continue_render=self._continue_render is not None,
            )
            session["saved_path"] = saved_path
            return session

    def save_signoff(self, payload: Mapping[str, Any], *, mode: str | None = None) -> dict[str, Any]:
        with self._lock:
            selected = self._effective_mode(mode)
            signed_by = str(payload.get("signed_by") or "reviewer").strip() or "reviewer"
            decision = str(payload.get("decision") or "approved").strip().lower()
            note = str(payload.get("note") or "")
            if selected == "pre_chunking":
                pre = self._try_load_pre_chunking_state()
                if pre is not None:
                    packet, packet_sha, current = pre
                    updated = apply_fusion_signoff(
                        current,
                        packet=packet,
                        signed_by=signed_by,
                        decision=decision,
                        note=note,
                        signed_at=self._clock.now_utc(),
                    )
                    saved_path = self._store.save_fusion_review_decisions_json(updated.to_dict())
                    session = build_pre_chunking_session_view(
                        packet=packet,
                        packet_sha256=packet_sha,
                        decisions_dto=updated,
                        media_info=self._store.media_info(),
                        can_apply_and_rerun=self._apply_and_rerun is not None,
                        has_qc_report=self._store.has_qc_report(),
                    )
                    session["saved_path"] = saved_path
                    return session

            report, report_sha, draft_sha, current = self._load_bound_state()
            updated = apply_signoff(
                current,
                signed_by=signed_by,
                decision=decision,
                note=note,
                signed_at=self._clock.now_utc(),
                report=report,
            )
            saved_path = self._store.save_review_decisions_json(updated.to_dict())
            session = build_session_view(
                report=report,
                decisions_dto=updated,
                qc_report_sha256=report_sha,
                final_bilingual_draft_sha256=draft_sha,
                media_info=self._store.media_info(),
                mode=selected,
                can_apply_and_rerun=self._apply_and_rerun is not None,
                can_continue_render=self._continue_render is not None,
            )
            session["saved_path"] = saved_path
            return session

    def apply_and_rerun(self, *, mode: str | None = None) -> dict[str, Any]:
        with self._lock:
            if self._apply_and_rerun is None:
                raise RuntimeError("当前会话为只读回放或未注入续跑回调，无法在本地应用修订。")
            selected = self._effective_mode(mode)
            if selected == "pre_chunking":
                pre = self._try_load_pre_chunking_state()
                if pre is not None:
                    _, _, current = pre
                    saved_path = self._store.save_fusion_review_decisions_json(current.to_dict())
                    callback_result = self._apply_and_rerun(review_decisions_path=saved_path)
                    session = self.get_session(mode=selected)
                    session["apply_result"] = callback_result
                    return session
            report, report_sha, draft_sha, current = self._load_bound_state()
            saved_path = self._store.save_review_decisions_json(current.to_dict())
            callback_result = self._apply_and_rerun(review_decisions_path=saved_path)
            session = self.get_session(mode=selected)
            session["apply_result"] = callback_result
            return session

    def continue_render(self) -> dict[str, Any]:
        with self._lock:
            if self._continue_render is None:
                raise RuntimeError("当前会话未注入烧录续跑回调。")
            report, _, _, current = self._load_bound_state()
            gate = compute_effective_gate(report, current)
            if not gate["hard_redline_passed"]:
                raise ValueError(f"尚有 {gate['unresolved_s0_count']} 处未处置 S0 红线，无法触发全片烧录。")
            return self._continue_render()

    def resolve_media_path(self, kind: str, name: str | None = None) -> str | None:
        return self._store.resolve_media_path(kind, name)
