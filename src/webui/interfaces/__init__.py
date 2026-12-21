"""Public entry points and protocols for the local interactive review WebUI (ADR-0041)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from webui.application.ports import ApplyAndRerunPort, ContinueRenderPort
from webui.application.service import ReviewWorkbenchService
from webui.infrastructure.server import ReviewHttpServer, create_review_http_server
from webui.infrastructure.store import LocalReviewWorkspaceStore, SystemClock


__all__ = [
    "ApplyAndRerunPort",
    "ContinueRenderPort",
    "ReviewWorkbenchConfig",
    "ReviewWorkbenchService",
    "build_review_service",
    "build_review_server",
]


@dataclass(frozen=True)
class ReviewWorkbenchConfig:
    workspace: str | Path
    host: str = "127.0.0.1"
    port: int = 8765
    mode: str = "final_qc"
    media_fallback_workspace: str | Path | None = None


def build_review_service(
    config: ReviewWorkbenchConfig,
    *,
    apply_and_rerun: ApplyAndRerunPort | None = None,
    continue_render: ContinueRenderPort | None = None,
) -> ReviewWorkbenchService:
    store = LocalReviewWorkspaceStore(
        config.workspace,
        media_fallback_workspace=config.media_fallback_workspace,
    )
    return ReviewWorkbenchService(
        store=store,
        clock=SystemClock(),
        apply_and_rerun=apply_and_rerun,
        continue_render=continue_render,
        default_mode=config.mode,
    )


def build_review_server(
    config: ReviewWorkbenchConfig,
    *,
    apply_and_rerun: ApplyAndRerunPort | None = None,
    continue_render: ContinueRenderPort | None = None,
) -> ReviewHttpServer:
    service = build_review_service(
        config,
        apply_and_rerun=apply_and_rerun,
        continue_render=continue_render,
    )
    return create_review_http_server(service=service, host=config.host, port=config.port)
