"""Deterministic review overlay: immutable final_bilingual_draft + review_decisions -> reviewed draft & 3 SRTs."""

from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
from typing import Any

from archive_core.domain import ArtifactType, canonical_filename
from archive_core.interfaces.bilingual import (
    ArtifactEvidenceDTO,
    ChunkTranslationResultDTO,
    FinalBilingualDraftDTO,
    FinalCueDTO,
    OmittedCueDTO,
    SourceChunkPlanDTO,
    StageManifestDTO,
    chinese_display_groups,
)
from archive_core.interfaces.bilingual_timing import maximum_extension_ms
from archive_core.interfaces.review import R11DispositionDTO, ReviewDecisionsDTO
from archive_core.interfaces.transcription import SourceAlignmentDTO, reconstruct_sentence_text

from .inputs import SubtitleInputError, load_subtitle_inputs
from .ports import SrtCue
from .source_chunking import metadata_bytes
from .workflow import SrtProcessingRunResult, SrtProcessingWorkflowError, export_report


@dataclass(frozen=True)
class ReviewOverlayResult:
    draft: FinalBilingualDraftDTO
    modified: bool
    summary: dict[str, Any]


def _default_split_chinese(text: str) -> tuple[str, str]:
    """Split Chinese text cleanly at a natural punctuation mark or midpoint when custom split text is omitted."""
    cleaned = text.strip()
    if len(cleaned) <= 1:
        return cleaned, cleaned
    for sep in ("，", "。", "？", "！", "；", "、", " "):
        idx = cleaned.find(sep)
        if 0 < idx < len(cleaned) - 1:
            left = cleaned[:idx].strip()
            right = cleaned[idx + 1:].strip()
            if left and right:
                return left, right
    mid = max(1, len(cleaned) // 2)
    return cleaned[:mid].strip() or cleaned, cleaned[mid:].strip() or cleaned


def _sentence_ids_for_words(word_ids: tuple[str, ...], sentence_by_word: dict[str, str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(sentence_by_word[wid] for wid in word_ids if wid in sentence_by_word))


def _initial_chunks_for_words(word_ids: tuple[str, ...], chunks: SourceChunkPlanDTO) -> tuple[str, ...]:
    word_set = set(word_ids)
    return tuple(chunk.id for chunk in chunks.chunks if word_set.intersection(chunk.word_ids))


def apply_review_decisions_to_draft(
    draft: FinalBilingualDraftDTO,
    alignment: SourceAlignmentDTO,
    chunks: SourceChunkPlanDTO,
    translation: ChunkTranslationResultDTO,
    decisions: ReviewDecisionsDTO,
    *,
    base_draft_sha256: str,
    review_decisions_sha256: str,
) -> ReviewOverlayResult:
    """Purely overlay inline text edits and R11 actions onto an immutable final draft.

    - Pure waive/pass/tagging decisions return `modified=False` with zero changes.
    - Guarantees R1-R4 & `FinalBilingualDraftDTO.validate_against_inputs` invariants.
    """
    if not decisions.has_subtitle_modifications():
        return ReviewOverlayResult(
            draft=draft,
            modified=False,
            summary={"applied": False, "inline_edits_applied": 0, "r11_actions_applied": 0},
        )

    words_by_id = {w.id: w for w in alignment.words}
    word_positions = {w.id: idx for idx, w in enumerate(alignment.words)}
    sentence_by_word: dict[str, str] = {}
    for sentence in alignment.sentences:
        first = word_positions[sentence.first_word_id]
        last = word_positions[sentence.last_word_id]
        for w in alignment.words[first:last + 1]:
            sentence_by_word[w.id] = sentence.id

    # 1. Collect inline Chinese text edits (propagating to whole Chinese display group so R4 holds).
    cue_to_group = {cue.id: cue.chinese_display_group_id for cue in draft.cues}
    zh_overrides_by_cue: dict[str, str] = {}
    zh_overrides_by_group: dict[str, str] = {}
    for item in decisions.decisions:
        for edit in item.inline_edits:
            if not edit.is_changed:
                continue
            cleaned = edit.after_chinese.strip()
            gid = edit.display_group_id or cue_to_group.get(edit.cue_id)
            if gid is not None:
                zh_overrides_by_group[gid] = cleaned
            else:
                zh_overrides_by_cue[edit.cue_id] = cleaned

    # 2. Collect non-waive R11 dispositions keyed by cue_id.
    r11_by_cue: dict[str, R11DispositionDTO] = {}
    for item in decisions.decisions:
        disp = item.r11_disposition
        if disp is not None and disp.modifies_subtitles:
            r11_by_cue[disp.cue_id] = disp

    # Any display group touched by an R11 structural action must dissolve cleanly.
    dissolved_groups: set[str] = {
        gid for cid in r11_by_cue if (gid := cue_to_group.get(cid)) is not None
    }

    inline_edits_applied = 0
    r11_actions_applied = 0
    raw_cues: list[dict[str, Any]] = []
    omitted: list[OmittedCueDTO] = list(draft.omitted_cues)

    for cue in draft.cues:
        gid = cue.chinese_display_group_id
        chinese_text = cue.chinese_text
        if gid is not None and gid in zh_overrides_by_group:
            if zh_overrides_by_group[gid] != chinese_text:
                chinese_text = zh_overrides_by_group[gid]
                inline_edits_applied += 1
        elif cue.id in zh_overrides_by_cue:
            if zh_overrides_by_cue[cue.id] != chinese_text:
                chinese_text = zh_overrides_by_cue[cue.id]
                inline_edits_applied += 1

        effective_gid = None if (gid is not None and gid in dissolved_groups) else gid
        disp = r11_by_cue.get(cue.id)
        if disp is None:
            raw_cues.append({
                "word_ids": cue.word_ids,
                "sentence_ids": cue.sentence_ids,
                "english_text": cue.english_text,
                "chinese_text": chinese_text,
                "start_ms": cue.start_ms,
                "base_end_ms": cue.base_end_ms,
                "final_end_ms": cue.final_end_ms,
                "initial_chunk_ids": cue.initial_chunk_ids,
                "old_group_id": effective_gid,
            })
            continue

        r11_actions_applied += 1
        if disp.action == "omit":
            omitted.append(OmittedCueDTO(
                word_ids=cue.word_ids,
                sentence_ids=cue.sentence_ids,
                english_text=cue.english_text,
                initial_chinese_text=chinese_text,
                initial_chunk_ids=cue.initial_chunk_ids,
                start_ms=cue.start_ms,
                end_ms=cue.base_end_ms,
                reason="review_r11_omit",
            ))
            continue

        cut = (disp.pause_word_index or 0) + 1
        if not (0 < cut < len(cue.word_ids)):
            raise ValueError(f"R11 {disp.action} on {cue.id} has invalid pause_word_index {disp.pause_word_index}")

        left_wids = cue.word_ids[:cut]
        right_wids = cue.word_ids[cut:]
        left_words = tuple(words_by_id[wid] for wid in left_wids)
        right_words = tuple(words_by_id[wid] for wid in right_wids)

        if disp.action == "trim_start":
            omitted.append(OmittedCueDTO(
                word_ids=left_wids,
                sentence_ids=_sentence_ids_for_words(left_wids, sentence_by_word),
                english_text=reconstruct_sentence_text(left_words),
                initial_chinese_text=chinese_text,
                initial_chunk_ids=_initial_chunks_for_words(left_wids, chunks),
                start_ms=left_words[0].start_ms,
                end_ms=left_words[-1].end_ms,
                reason="review_r11_trim_start",
            ))
            raw_cues.append({
                "word_ids": right_wids,
                "sentence_ids": _sentence_ids_for_words(right_wids, sentence_by_word),
                "english_text": reconstruct_sentence_text(right_words),
                "chinese_text": chinese_text,
                "start_ms": right_words[0].start_ms,
                "base_end_ms": right_words[-1].end_ms,
                "final_end_ms": max(right_words[-1].end_ms, cue.final_end_ms),
                "initial_chunk_ids": _initial_chunks_for_words(right_wids, chunks),
                "old_group_id": None,
            })
        elif disp.action == "split_at_pause":
            default_left, default_right = _default_split_chinese(chinese_text)
            left_zh = disp.split_chinese_left or default_left
            right_zh = disp.split_chinese_right or default_right
            raw_cues.append({
                "word_ids": left_wids,
                "sentence_ids": _sentence_ids_for_words(left_wids, sentence_by_word),
                "english_text": reconstruct_sentence_text(left_words),
                "chinese_text": left_zh,
                "start_ms": left_words[0].start_ms,
                "base_end_ms": left_words[-1].end_ms,
                "final_end_ms": left_words[-1].end_ms,
                "initial_chunk_ids": _initial_chunks_for_words(left_wids, chunks),
                "old_group_id": None,
            })
            raw_cues.append({
                "word_ids": right_wids,
                "sentence_ids": _sentence_ids_for_words(right_wids, sentence_by_word),
                "english_text": reconstruct_sentence_text(right_words),
                "chinese_text": right_zh,
                "start_ms": right_words[0].start_ms,
                "base_end_ms": right_words[-1].end_ms,
                "final_end_ms": max(right_words[-1].end_ms, cue.final_end_ms),
                "initial_chunk_ids": _initial_chunks_for_words(right_wids, chunks),
                "old_group_id": None,
            })

    # 3. Clamp final_end_ms against media & frame gap boundaries, and renumber c1..cN & dg1..dgM.
    # Re-assign contiguous display group IDs only for runs of >= 2 consecutive cues sharing old_group_id
    # with identical text, adjacent word_ids, and <= 7000ms span.
    new_group_ids: list[str | None] = [None] * len(raw_cues)
    next_dg = 1
    idx = 0
    while idx < len(raw_cues):
        old_gid = raw_cues[idx]["old_group_id"]
        if old_gid is None:
            idx += 1
            continue
        end = idx + 1
        while end < len(raw_cues) and raw_cues[end]["old_group_id"] == old_gid:
            end += 1
        run = raw_cues[idx:end]
        if (len(run) >= 2
                and all(row["chinese_text"] == run[0]["chinese_text"] for row in run[1:])
                and all(int(run[k + 1]["word_ids"][0][1:]) == int(run[k]["word_ids"][-1][1:]) + 1 for k in range(len(run) - 1))
                and run[-1]["final_end_ms"] - run[0]["start_ms"] <= 7000):
            assigned = f"dg{next_dg}"
            next_dg += 1
            for k in range(idx, end):
                new_group_ids[k] = assigned
        idx = end

    final_cues: list[FinalCueDTO] = []
    for pos, row in enumerate(raw_cues):
        next_start = raw_cues[pos + 1]["start_ms"] if pos + 1 < len(raw_cues) else None
        max_ext = maximum_extension_ms(draft.media, row["start_ms"], row["base_end_ms"], next_start)
        clamped_end = min(row["final_end_ms"], row["base_end_ms"] + max_ext)
        clamped_end = max(row["base_end_ms"], clamped_end)
        final_cues.append(FinalCueDTO(
            id=f"c{pos + 1}",
            word_ids=row["word_ids"],
            sentence_ids=row["sentence_ids"],
            english_text=row["english_text"],
            chinese_text=row["chinese_text"],
            start_ms=row["start_ms"],
            base_end_ms=row["base_end_ms"],
            final_end_ms=clamped_end,
            initial_chunk_ids=row["initial_chunk_ids"],
            chinese_display_group_id=new_group_ids[pos],
        ))

    sorted_omitted = tuple(sorted(omitted, key=lambda item: int(item.word_ids[0][1:])))
    updated_policy = {
        **dict(draft.policy),
        "review_overlay": {
            "version": "review-overlay.v1",
            "base_final_bilingual_draft_sha256": base_draft_sha256,
            "review_decisions_sha256": review_decisions_sha256,
        },
    }
    updated_diagnostics = (
        *draft.diagnostics,
        {
            "event": "review_overlay_applied",
            "inline_edits_applied": inline_edits_applied,
            "r11_actions_applied": r11_actions_applied,
            "base_final_bilingual_draft_sha256": base_draft_sha256,
            "review_decisions_sha256": review_decisions_sha256,
        },
    )
    reviewed = FinalBilingualDraftDTO(
        asset_id=draft.asset_id,
        source_alignment_sha256=draft.source_alignment_sha256,
        source_chunks_sha256=draft.source_chunks_sha256,
        translation_result_sha256=draft.translation_result_sha256,
        media=draft.media,
        policy=updated_policy,
        cues=tuple(final_cues),
        section_titles=draft.section_titles,
        diagnostics=updated_diagnostics,
        omitted_cues=sorted_omitted,
    )
    reviewed.validate_against_inputs(alignment, chunks, translation)
    return ReviewOverlayResult(
        draft=reviewed,
        modified=True,
        summary={
            "applied": True,
            "inline_edits_applied": inline_edits_applied,
            "r11_actions_applied": r11_actions_applied,
            "cue_count": len(final_cues),
            "omitted_count": len(sorted_omitted),
        },
    )


class ReviewOverlayExportWorkflow:
    """Export 3 SRTs from immutable final_bilingual_draft + review_decisions without mutating upstream draft."""

    def __init__(self, *, artifacts, codec, clock, output_root: str = "output") -> None:
        self.artifacts = artifacts
        self.codec = codec
        self.clock = clock
        self.output_root = output_root

    def execute(
        self,
        *,
        asset_id: str,
        bilingual_postprocessing_manifest_path: str,
        review_decisions_path: str | None = None,
        overwrite: bool = True,
    ) -> SrtProcessingRunResult:
        inputs = load_subtitle_inputs(
            asset_id=asset_id,
            bilingual_postprocessing_manifest_path=bilingual_postprocessing_manifest_path,
            artifacts=self.artifacts,
            output_root=self.output_root,
        )
        decisions_path = review_decisions_path or str(
            inputs.workspace / canonical_filename(ArtifactType.REVIEW_DECISIONS)
        )
        if Path(decisions_path).resolve() != (inputs.workspace / canonical_filename(ArtifactType.REVIEW_DECISIONS)).resolve():
            raise SubtitleInputError("review_decisions_path must be the canonical workspace review_decisions.json")

        raw_decisions = self.artifacts.read_bytes(decisions_path)
        decisions_sha = hashlib.sha256(raw_decisions).hexdigest()
        decisions_evidence = ArtifactEvidenceDTO(decisions_path, len(raw_decisions), decisions_sha)
        decisions = ReviewDecisionsDTO.from_dict(json.loads(raw_decisions))
        base_draft_sha = inputs.evidence["final_bilingual_draft"].sha256
        if decisions.asset_id != asset_id or decisions.final_bilingual_draft_sha256 != base_draft_sha:
            raise SubtitleInputError("review_decisions.json does not bind the current final_bilingual_draft")

        paths = {
            name: str(inputs.workspace / canonical_filename(kind))
            for name, kind in {
                "reviewed_draft": ArtifactType.REVIEWED_BILINGUAL_DRAFT,
                "english_srt": ArtifactType.ENGLISH_SRT,
                "chinese_srt": ArtifactType.CHINESE_SRT,
                "bilingual_srt": ArtifactType.BILINGUAL_SRT,
                "report": ArtifactType.SRT_PROCESSING_REPORT,
                "manifest": ArtifactType.SRT_PROCESSING_MANIFEST,
            }.items()
        }

        overlay = apply_review_decisions_to_draft(
            inputs.draft,
            inputs.alignment,
            inputs.chunks,
            inputs.translation,
            decisions,
            base_draft_sha256=base_draft_sha,
            review_decisions_sha256=decisions_sha,
        )
        if not overlay.modified:
            # Pure waive/tagging: never mutate or re-export SRTs.
            report = export_report(inputs.draft)
            return SrtProcessingRunResult(
                status="reused",
                plan_path=inputs.evidence["final_bilingual_draft"].path,
                manifest_path=paths["manifest"],
                report_path=paths["report"],
                english_srt_path=paths["english_srt"],
                chinese_srt_path=paths["chinese_srt"],
                bilingual_srt_path=paths["bilingual_srt"],
                cue_count=len(inputs.draft.cues),
                warning_count=report["summary"]["warning_count"],
                writes=0,
            )

        reviewed_draft = overlay.draft
        reviewed_bytes = metadata_bytes(reviewed_draft.to_dict())
        reviewed_sha = hashlib.sha256(reviewed_bytes).hexdigest()
        reviewed_evidence = ArtifactEvidenceDTO(paths["reviewed_draft"], len(reviewed_bytes), reviewed_sha)

        report = export_report(reviewed_draft)
        payloads: dict[str, bytes] = {}
        for name in ("english", "chinese", "bilingual"):
            data = self.codec.encode(reviewed_draft, name)
            if name == "chinese":
                expected = tuple(
                    SrtCue(position, group[0].start_ms, group[-1].end_ms, group[0].chinese_text)
                    for position, group in enumerate(chinese_display_groups(reviewed_draft.cues), 1)
                )
            else:
                expected = tuple(
                    SrtCue(
                        position, cue.start_ms, cue.end_ms,
                        cue.english_text if name == "english" else cue.chinese_text + "\n" + cue.english_text,
                    )
                    for position, cue in enumerate(reviewed_draft.cues, 1)
                )
            if self.codec.decode(data) != expected:
                raise SrtProcessingWorkflowError("codec did not preserve reviewed authoritative text and timing")
            payloads[name + "_srt"] = data
        payloads["report"] = metadata_bytes(report)

        staged_reviewed = self.artifacts.stage_bytes(paths["reviewed_draft"], reviewed_bytes)
        if self.artifacts.read_bytes(staged_reviewed) != reviewed_bytes:
            raise ValueError("staged reviewed_bilingual_draft bytes changed")
        self.artifacts.publish(staged_reviewed, paths["reviewed_draft"], overwrite=overwrite)

        staged = {name: self.artifacts.stage_bytes(paths[name], data) for name, data in payloads.items()}
        for name, data in payloads.items():
            if self.artifacts.read_bytes(staged[name]) != data:
                raise ValueError("staged SRT bytes changed")
        for ev in inputs.evidence.values():
            if self.artifacts.size(ev.path) != ev.size_bytes or self.artifacts.sha256(ev.path) != ev.sha256:
                raise SubtitleInputError("input changed during reviewed export")

        manifest_inputs = {
            **dict(inputs.evidence),
            "reviewed_bilingual_draft": reviewed_evidence,
            "review_decisions": decisions_evidence,
        }
        outputs = {
            name: ArtifactEvidenceDTO(paths[name], len(data), hashlib.sha256(data).hexdigest())
            for name, data in payloads.items()
        }
        identity = {
            "codec": dict(self.codec.identity),
            "projection": "authoritative-display-groups.v2+review-overlay.v1",
            "review_decisions_sha256": decisions_sha,
        }
        writes = 6
        manifest = StageManifestDTO(
            stage="srt_export",
            asset_id=asset_id,
            inputs=manifest_inputs,
            outputs=outputs,
            identity=identity,
            completed_at=self.clock.now_utc(),
            execution={"writes": writes},
        )
        for name in payloads:
            self.artifacts.publish(staged[name], paths[name], overwrite=overwrite)
        manifest_bytes = metadata_bytes(manifest.to_dict())
        staged_manifest = self.artifacts.stage_bytes(paths["manifest"], manifest_bytes)
        if self.artifacts.read_bytes(staged_manifest) != manifest_bytes:
            raise ValueError("staged SRT manifest bytes changed")
        self.artifacts.publish(staged_manifest, paths["manifest"], overwrite=overwrite)

        return SrtProcessingRunResult(
            status="succeeded",
            plan_path=paths["reviewed_draft"],
            manifest_path=paths["manifest"],
            report_path=paths["report"],
            english_srt_path=paths["english_srt"],
            chinese_srt_path=paths["chinese_srt"],
            bilingual_srt_path=paths["bilingual_srt"],
            cue_count=len(reviewed_draft.cues),
            warning_count=report["summary"]["warning_count"],
            writes=writes,
        )
