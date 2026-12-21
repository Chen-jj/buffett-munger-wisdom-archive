"""The only production cross-module composition; import public interfaces only."""

from dataclasses import asdict, is_dataclass, replace
from functools import partial
from pathlib import Path

from archive_core.application import build_asset_workspace
from archive_core.interfaces.bilingual import StageManifestDTO
from infrastructure.infrastructure.artifacts import evidence, read_json
from infrastructure.infrastructure.process import run_process
from orchestration.application.workflow import PipelineService
from orchestration.domain.models import (
    PipelineCommand, StageInspection, StageVerificationEntry, STAGES, WorkspaceVerificationSummary,
)
from .local import LocalAssetLock, LocalRunStore

from acquisition.interfaces import AcquisitionCommand, build_acquisition_handler
from media_download.interfaces import DownloadCommand, MediaDerivationCommand, build_download_handler, build_media_derivation_handler
from transcription.interfaces import (
    TranscriptionCommand,
    build_transcription_handler,
    verify_transcription,
    verify_transcription_fusion,
)
from srt_processing.interfaces.source_chunking import SourceChunkingCommand, build_source_chunking_handler, verify_source_chunking
from srt_processing.interfaces.workflow import (
    ReviewOverlayExportCommand, SrtProcessingCommand, apply_review_overlay_export,
    build_srt_processing_handler, verify_srt_export,
)
from translation.interfaces import (
    TranslationCommand, BilingualPostprocessingCommand, build_translation_handler,
    build_bilingual_postprocessing_handler,
)
from subtitle_rendering.interfaces import (
    SubtitleRenderingCommand, build_subtitle_rendering_handler, verify_subtitle_rendering,
    build_chinese_line_measurer, subtitle_rendering_profile_sha256,
    PreviewClipSpec, inspect_render_preflight, render_preview_clips, audit_rendered_media,
)
from quality_inspection.interfaces import (
    QualityInspectionCommand, QualityInspectionR7Command, build_quality_inspection_handler,
    verify_quality_inspection, refresh_quality_inspection_r7,
)
from webui.interfaces import ReviewWorkbenchConfig, build_review_server


_MARKERS = {"acquisition": "acquisition_receipt.json", "media_download": "download_manifest.json",
            "media_derivation": "media_derivation_manifest.json",
            "transcription_fusion": "transcription_manifest.json",
            "source_alignment": "transcription_manifest.json",
            "source_chunking": "source_chunking_manifest.json", "translation": "translation_manifest.json",
            "bilingual_postprocessing": "bilingual_postprocessing_manifest.json", "srt_export": "srt_processing_manifest.json",
            "quality_inspection": "quality_inspection_manifest.json",
            "subtitle_rendering": "subtitle_rendering_manifest.json"}
_PARTIAL_OUTPUTS = {"acquisition": ("meta.json", "media_ref.json"), "media_download": ("video.mp4",),
                    "media_derivation": ("video.mp4",), "source_chunking": ("source_chunks.json",),
                    "translation": ("translation_result.json",), "bilingual_postprocessing": ("final_bilingual_draft.json",),
                    "srt_export": ("english.srt", "chinese.srt", "bilingual.srt"),
                    "quality_inspection": ("qc/qc_report.json", "qc/qc_report.html"),
                    "subtitle_rendering": ("video_中文字幕.mp4",)}


def build_configured_bilingual_postprocessing_handler(*, output_root, config_path=None):
    return build_bilingual_postprocessing_handler(
        output_root=output_root, config_path=config_path,
        measurer_factory=partial(build_chinese_line_measurer, config_path=config_path, allow_download=False),
        measurer_configuration_sha256=subtitle_rendering_profile_sha256(config_path=config_path),
    )


class ProductionStage:
    def __init__(self, name, *, runtime=None, translation_config_path=None):
        self.name, self.runtime = name, runtime
        self.config_path = translation_config_path

    def _workspace(self, command):
        asset = command.source_asset_id if self.name in {"acquisition", "media_download"} else command.asset_id
        return build_asset_workspace(asset, Path(command.output_root).resolve())

    def _command(self, command):
        workspace = self._workspace(command)
        if self.name == "acquisition":
            return AcquisitionCommand(command.source_asset_id, command.locator)
        if self.name == "media_download":
            return DownloadCommand(command.source_asset_id, prepare_boundary=command.selection is None, height=command.download_height)
        if self.name == "media_derivation":
            return MediaDerivationCommand(command.source_asset_id, command.asset_id, command.selection.start_ms,
                                         command.selection.end_ms, command.selection.chapter_numbers)
        if self.name in {"transcription_fusion", "source_alignment"}:
            chapters = workspace / "chapters.json"
            gate_mode = "auto_apply_arbiter" if command.review_gate_mode == "auto" else "pause"
            return TranscriptionCommand(
                command.asset_id,
                str(workspace / "download_manifest.json"),
                evidence(chapters).sha256 if chapters.exists() else None,
                disable_fusion_arbiter=command.disable_fusion_arbiter,
                review_gate_mode=gate_mode,
            )
        if self.name == "source_chunking":
            return SourceChunkingCommand(command.asset_id.value, str(workspace / "transcription_manifest.json"), str(workspace / "media_boundary.json"))
        if self.name == "translation":
            return TranslationCommand(command.asset_id.value, str(workspace / "transcription_manifest.json"), str(workspace / "source_chunking_manifest.json"))
        if self.name == "bilingual_postprocessing":
            return BilingualPostprocessingCommand(command.asset_id.value, str(workspace / "transcription_manifest.json"),
                                                  str(workspace / "source_chunking_manifest.json"), str(workspace / "translation_manifest.json"))
        if self.name == "srt_export":
            return SrtProcessingCommand(command.asset_id.value, str(workspace / "bilingual_postprocessing_manifest.json"))
        if self.name == "quality_inspection":
            return QualityInspectionCommand(command.asset_id.value, str(workspace / "srt_processing_manifest.json"))
        return SubtitleRenderingCommand(command.asset_id.value, str(workspace / "srt_processing_manifest.json"))

    def _handler(self, command, process_runner=None):
        root = str(Path(command.output_root).resolve())
        if self.name == "acquisition":
            return build_acquisition_handler(output_root=root)
        if self.name == "media_download":
            return build_download_handler(
                output_root=root, process_runner=process_runner, config_path=self.config_path,
                video_cache_dir=command.video_cache_dir, disable_video_cache=command.disable_video_cache,
            )
        if self.name == "media_derivation":
            return build_media_derivation_handler(output_root=root, process_runner=process_runner)
        if self.name in {"transcription_fusion", "source_alignment"}:
            return build_transcription_handler(output_root=root, runtime=self.runtime)
        if self.name == "source_chunking":
            return build_source_chunking_handler(output_root=root, model_bundle_path=command.model_bundle_path)
        if self.name == "translation":
            return build_translation_handler(output_root=root, config_path=self.config_path)
        if self.name == "bilingual_postprocessing":
            return build_configured_bilingual_postprocessing_handler(output_root=root, config_path=self.config_path)
        if self.name == "srt_export":
            return build_srt_processing_handler(output_root=root)
        if self.name == "quality_inspection":
            runner = process_runner or run_process

            def clip_renderer(*, clips, **kwargs):
                specs = tuple(PreviewClipSpec(clip.clip_id, clip.start_ms, clip.end_ms, clip.output_filename)
                              for clip in clips)
                return render_preview_clips(clips=specs, process_runner=runner, config_path=self.config_path, **kwargs)

            return build_quality_inspection_handler(
                output_root=root, render_preflight=partial(inspect_render_preflight, config_path=self.config_path),
                clip_renderer=clip_renderer, media_auditor=audit_rendered_media,
            )
        return build_subtitle_rendering_handler(output_root=root, config_path=self.config_path,
                                                process_runner=process_runner or run_process)

    def inspect(self, command):
        workspace = self._workspace(command)
        marker = workspace / _MARKERS[self.name]
        if not marker.exists():
            partial = any((workspace / filename).exists() for filename in _PARTIAL_OUTPUTS.get(self.name, ()))
            if self.name == "quality_inspection" and not partial:
                partial = any(path.is_file() for path in (workspace / "qc/clips").rglob("*"))
            if partial:
                return StageInspection("conflict", reason="partial stage outputs without a successful manifest")
            if self.name == "media_download" and self.name in command.allowed_actions and not command.disable_video_cache:
                try:
                    cache_path = self._handler(command).inspect_cache(self._command(command))
                except Exception as error:
                    return StageInspection("conflict", reason=f"{self.name}: {error}")
                if cache_path is not None:
                    return StageInspection("absent", reason=f"local video cache hit: {cache_path}")
            return StageInspection("absent")
        try:
            if self.name == "media_download" and command.selection is None and not (workspace / "media_boundary.json").exists():
                build_download_handler(output_root=command.output_root).verify(DownloadCommand(command.source_asset_id, height=command.download_height))
                return StageInspection("absent", reason="download verified; local frame evidence pending")
            # Failed/interrupted transcription keeps its valid layered cache; execute may resume it.
            if self.name == "transcription_fusion":
                data = read_json(marker)
                records = data.get("records", {})
                if "aligned_asr" not in records:
                    return StageInspection("absent", reason="transcription_fusion retains an unfinished layered checkpoint")
            if self.name == "source_alignment" and read_json(marker).get("workflow", {}).get("status") != "succeeded":
                return StageInspection("absent", reason="source_alignment pending after transcription_fusion")
            stage_command = self._command(command)
            root = str(Path(command.output_root).resolve())
            if self.name == "transcription_fusion":
                fusion_info = verify_transcription_fusion(stage_command, output_root=root, runtime=self.runtime or {})
                return StageInspection(
                    "verified",
                    fusion_info["bindings"],
                    gate_passed=bool(fusion_info["gate_passed"]),
                    gate_reason=str(fusion_info["gate_reason"]),
                    summary={
                        "pending_review_count": fusion_info["pending_review_count"],
                        "fusion_review_packet_path": fusion_info["packet_path"],
                    },
                )
            elif self.name == "source_alignment":
                verify_transcription(stage_command, output_root=root, runtime=self.runtime or {})
            elif self.name == "source_chunking":
                result = verify_source_chunking(stage_command, output_root=root, model_bundle_path=command.model_bundle_path)
                if result.status == "failed":
                    raise ValueError(result.error_message)
            elif self.name == "srt_export":
                result = verify_srt_export(stage_command, output_root=root)
                if result.status == "failed":
                    raise ValueError(result.error_message)
            elif self.name == "quality_inspection":
                qc_result = verify_quality_inspection(stage_command, output_root=root)
                if qc_result.status == "failed":
                    raise ValueError(qc_result.error_message)
            elif self.name == "subtitle_rendering":
                result = verify_subtitle_rendering(stage_command, output_root=root, config_path=self.config_path)
                if result.status == "failed":
                    raise ValueError(result.error_message)
            else:
                result = self._handler(command).verify(stage_command)
                if getattr(result, "status", "reused") == "failed":
                    raise ValueError(result.error_message)
            # Bind all evidence, not just receipt status, for plan staleness/TOCTOU checks.
            data = read_json(marker)
            bindings = {str(marker): evidence(marker).sha256}
            if data.get("schema_version") == "pipeline.stage-manifest.v1":
                manifest = StageManifestDTO.from_dict(data)
                for item in (*manifest.inputs.values(), *manifest.outputs.values()):
                    bindings[item.path] = item.sha256
            elif self.name == "source_alignment":
                for record in data["records"].values():
                    bindings[record["path"]] = record["sha256"]
            elif self.name == "media_download":
                bindings[data["artifact"]["path"]] = data["artifact"]["checksum"]["value"]
                if command.selection is None:
                    boundary = evidence(workspace / "media_boundary.json")
                    bindings[boundary.path] = boundary.sha256
            elif self.name in {"quality_inspection", "subtitle_rendering"}:
                for item in data["inputs"].values():
                    bindings[item["path"]] = item["sha256"]
                for item in data["outputs"].values():
                    bindings[str(workspace / item["path"])] = item["sha256"]
            if self.name == "quality_inspection":
                gate_passed = bool(qc_result.hard_redline_passed)
                gate_reason = "" if gate_passed else (
                    f"quality_inspection hard redline failed; inspect {data.get('qc_report_html_path')}"
                )
                return StageInspection(
                    "verified", bindings, gate_passed=gate_passed, gate_reason=gate_reason,
                    summary={"hard_redline_passed": gate_passed,
                             "qc_report_html_path": data.get("qc_report_html_path"),
                             "redlines": qc_result.redlines, "comparison_summary": data.get("comparison_summary")},
                )
            return StageInspection("verified", bindings)
        except Exception as error:
            return StageInspection("conflict", reason=f"{self.name}: {error}")

    def run(self, command):
        stage_command = self._command(command)
        counter = {"media_download": "download_calls", "media_derivation": "media_derivation_encoding_calls",
                   "quality_inspection": "qc_clip_encoding_calls", "subtitle_rendering": "render_encoding_calls"}.get(self.name)
        counters = {counter: 0} if counter else {}

        def observed_process(argv, **options):
            if self.name == "media_download" and "--retries" in argv and "-o" in argv:
                counters["download_calls"] += 1
            if self.name == "media_derivation" and "-c:v" in argv and "-n" in argv:
                counters["media_derivation_encoding_calls"] += 1
            if self.name == "quality_inspection" and "-c:v" in argv:
                counters["qc_clip_encoding_calls"] += 1
            if self.name == "subtitle_rendering" and "-c:v" in argv and "-n" in argv:
                counters["render_encoding_calls"] += 1
            return run_process(argv, **options)

        workspace = self._workspace(command)
        before = _stage_snapshot(workspace)
        handler = self._handler(command, process_runner=observed_process)
        if self.name == "transcription_fusion":
            result = handler.execute_fusion(stage_command)
            counts = dict(handler.last_counts)
            data = {
                "status": "reused" if not any(counts.values()) else "succeeded",
                "manifest_path": result.manifest_path,
                "review_packet_path": result.review_packet_path,
                "gate_passed": result.gate_passed,
                "gate_reason": result.gate_reason,
                "pending_review_count": result.pending_review_count,
                "counts": counts,
                "cache_hits": list(result.cache_hits),
            }
        elif self.name == "source_alignment":
            result = handler.execute_source_alignment(stage_command)
            counts = dict(handler.last_counts)
            data = {
                "status": "reused" if not any(counts.values()) else "succeeded",
                "manifest_path": result.manifest_path,
                "source_alignment_path": result.source_alignment_path,
                "counts": counts,
                "cache_hits": list(result.cache_hits),
            }
        else:
            result = handler.handle(stage_command)
            if self.name == "media_download":
                data = {"status": "reused" if result.plan.action.value == "skip" else "succeeded", "manifest_path": result.manifest_path}
            else:
                data = asdict(result) if is_dataclass(result) else dict(result)
            if self.name == "translation":
                counters["provider_content_calls"] = data["attempt_count"]
            elif self.name == "bilingual_postprocessing":
                counters["provider_content_calls"] = data["provider_calls"]
            elif self.name == "source_chunking":
                counters["analyzer_calls"] = data["analyzer_calls"]
            elif self.name == "acquisition":
                counters["network_calls"] = data["network_calls"]
            data["counts"] = counters
        after = _stage_snapshot(workspace)
        changed = _changed_artifacts(before, after)
        data["observed_artifacts_changed"] = changed
        data["counts"]["artifact_files_changed"] = len(changed)
        if self.name == "media_download" and changed and data["status"] == "reused":
            data["status"] = "succeeded"  # Existing download + freshly published local frame evidence.
        return data

    def refresh_r7(self, command: PipelineCommand, *, rendered_video_path: str,
                   render_status: str = "succeeded") -> dict:
        workspace = self._workspace(command)
        marker = workspace / _MARKERS["quality_inspection"]
        manifest = read_json(marker) if marker.exists() else {}
        r7_status = manifest.get("r7_status")
        if (render_status == "reused" and r7_status in {"passed", "failed"}
                and rendered_video_path == manifest.get("rendered_video_path")):
            return {"r7_passed": r7_status == "passed", "r7_status": r7_status,
                    "redlines": manifest.get("redlines"), "hard_redline_passed": manifest.get("hard_redline_passed"),
                    "qc_report_html_path": manifest.get("qc_report_html_path"), "rendered_video_path": rendered_video_path,
                    "writes": 0, "status": "reused", "observed_artifacts_changed": []}

        before = _stage_snapshot(workspace)
        outcome = refresh_quality_inspection_r7(
            QualityInspectionR7Command(command.asset_id.value, str(workspace / "srt_processing_manifest.json"),
                                       rendered_video_path),
            output_root=str(Path(command.output_root).resolve()), media_auditor=audit_rendered_media,
        )
        return {"r7_passed": outcome.r7_status == "passed", "r7_status": outcome.r7_status,
                "redlines": outcome.redlines, "hard_redline_passed": outcome.hard_redline_passed,
                "qc_report_html_path": outcome.qc_report_html_path, "rendered_video_path": rendered_video_path,
                "writes": outcome.writes, "status": outcome.status, "error_category": outcome.error_category,
                "error_message": outcome.error_message,
                "observed_artifacts_changed": _changed_artifacts(before, _stage_snapshot(workspace))}


def _stage_snapshot(workspace):
    """Observe persisted file changes; exact full-run hashes are independently checked by the runner."""
    if not workspace.exists():
        return {}
    return {str(path): (path.stat().st_size, path.stat().st_mtime_ns)
            for path in workspace.rglob("*") if path.is_file() and "pipeline_runs" not in path.relative_to(workspace).parts
            and path.name != ".pipeline.lock"}


def _changed_artifacts(before, after):
    return sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))


def inspect_workspace_stages_impl(command: PipelineCommand, *, runtime=None,
                                  translation_config_path=None) -> WorkspaceVerificationSummary:
    """Inspect all requested stages independently without acquiring locks."""
    command = replace(command, disable_video_cache=True)
    entries = []
    qc = {}
    rendered_video_path = None
    first = STAGES.index(command.start_stage) if command.start_stage is not None else 0
    for name in STAGES[first:STAGES.index(command.target_stage) + 1]:
        if name == "media_derivation" and command.selection is None:
            continue
        stage = ProductionStage(name, runtime=runtime, translation_config_path=translation_config_path)
        inspection = stage.inspect(command)
        if inspection.status == "verified" and name == "quality_inspection":
            qc = inspection.summary
        if inspection.status == "verified" and name == "subtitle_rendering":
            workspace = stage._workspace(command)
            try:
                manifest = read_json(workspace / _MARKERS[name])
                if not isinstance(manifest, dict):
                    raise ValueError("stage manifest is not a JSON object")
                rendered_video_path = str(workspace / manifest["outputs"]["video"]["path"])
            except (OSError, ValueError, KeyError, TypeError) as error:
                inspection = StageInspection("conflict", reason=f"{name}: {error}")
        entries.append(StageVerificationEntry(name, inspection.status, inspection.reason, inspection.evidence))
    return WorkspaceVerificationSummary(
        asset_id=command.asset_id.value, stages=tuple(entries),
        has_conflict=any(entry.status == "conflict" for entry in entries),
        hard_redline_passed=qc.get("hard_redline_passed"), qc_report_html_path=qc.get("qc_report_html_path"),
        redlines=qc.get("redlines"), comparison_summary=qc.get("comparison_summary"),
        rendered_video_path=rendered_video_path,
    )


def build_pipeline_handler(*, runtime=None, translation_config_path=None):
    return PipelineService(stages={name: ProductionStage(name, runtime=runtime,
                                                         translation_config_path=translation_config_path) for name in STAGES},
                           store=LocalRunStore(), lock=LocalAssetLock())


def build_review_workbench_impl(
    *,
    asset_id,
    output_root,
    host: str = "127.0.0.1",
    port: int = 8765,
    mode: str = "final_qc",
    translation_config_path=None,
    media_fallback_workspace=None,
):
    """Assemble the local review WebUI server with injected overlay-export/QC/render callbacks."""
    root = str(Path(output_root).resolve())
    workspace = build_asset_workspace(asset_id, Path(root))
    postprocess_manifest = str(workspace / "bilingual_postprocessing_manifest.json")
    srt_manifest = str(workspace / "srt_processing_manifest.json")

    def apply_and_rerun(*, review_decisions_path: str) -> dict:
        if mode == "pre_chunking":
            chapters = workspace / "chapters.json"
            download_manifest = workspace / "download_manifest.json"
            if not download_manifest.is_file():
                return {"status": "reused", "modified": False, "message": "缺少 download_manifest.json，仅保留切块前核听裁决落盘"}
            handler = build_transcription_handler(output_root=root)
            outcome = handler.execute_source_alignment(
                TranscriptionCommand(
                    asset_id=asset_id,
                    download_manifest_path=str(download_manifest),
                    chapters_sha256=evidence(chapters).sha256 if chapters.exists() else None,
                    overwrite=True,
                )
            )
            return {
                "status": "succeeded",
                "modified": True,
                "source_alignment_path": outcome.source_alignment_path,
                "manifest_path": outcome.manifest_path,
            }
        if not Path(postprocess_manifest).is_file():
            return {"status": "reused", "modified": False, "message": "缺少后处理清单，仅保留裁决落盘"}
        overlay_outcome = apply_review_overlay_export(
            ReviewOverlayExportCommand(
                asset_id=asset_id.value,
                bilingual_postprocessing_manifest_path=postprocess_manifest,
                review_decisions_path=review_decisions_path,
                overwrite=True,
            ),
            output_root=root,
        )
        if overlay_outcome.status == "failed":
            raise RuntimeError(overlay_outcome.error_message or "review overlay export failed")
        if overlay_outcome.writes == 0:
            verified = verify_quality_inspection(
                QualityInspectionCommand(asset_id.value, srt_manifest),
                output_root=root,
            )
            return {
                "status": "reused",
                "modified": False,
                "hard_redline_passed": verified.hard_redline_passed,
                "gate_status": verified.gate_status,
                "message": "纯豁免放行，未改字幕不重导出 SRT",
            }
        qc_handler = build_quality_inspection_handler(
            output_root=root,
            render_preflight=partial(inspect_render_preflight, config_path=translation_config_path),
            media_auditor=audit_rendered_media,
        )
        qc_outcome = qc_handler.handle(
            QualityInspectionCommand(asset_id.value, srt_manifest, overwrite=True, render_clips=False)
        )
        if qc_outcome.status == "failed":
            raise RuntimeError(qc_outcome.error_message or "QC rerun failed")
        return {
            "status": qc_outcome.status,
            "modified": True,
            "srt_writes": overlay_outcome.writes,
            "qc_writes": qc_outcome.writes,
            "hard_redline_passed": qc_outcome.hard_redline_passed,
            "gate_status": qc_outcome.gate_status,
            "redlines": qc_outcome.redlines,
        }

    def continue_render() -> dict:
        from .local import load_latest_run_identity_from_store
        identity = load_latest_run_identity_from_store(asset_id, root)
        locator = identity.locator if identity is not None else "local:review"
        source_asset = identity.source_asset_id if identity is not None else asset_id
        command = PipelineCommand(
            asset_id=asset_id,
            source_asset_id=source_asset,
            locator=locator,
            output_root=root,
            selection=identity.selection if identity is not None else None,
            target_stage="subtitle_rendering",
            allowed_actions=("subtitle_rendering",),
            max_stage_executions=1,
            model_bundle_path=identity.model_bundle_path if identity is not None else None,
            download_height=identity.download_height if identity is not None else None,
        )
        handler = build_pipeline_handler(translation_config_path=translation_config_path)
        return handler.run_asset(command)

    config = ReviewWorkbenchConfig(
        workspace=workspace,
        host=host,
        port=port,
        mode=mode,
        media_fallback_workspace=media_fallback_workspace,
    )
    can_apply = (
        (workspace / "download_manifest.json").is_file()
        if mode == "pre_chunking"
        else Path(postprocess_manifest).is_file()
    )
    can_render = Path(postprocess_manifest).is_file() and mode != "pre_chunking"
    return build_review_server(
        config,
        apply_and_rerun=apply_and_rerun if can_apply else None,
        continue_render=continue_render if can_render else None,
    )
