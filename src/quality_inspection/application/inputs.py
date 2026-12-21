"""Read canonical QC evidence without applying upstream semantic mutations (ADR-0041)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Protocol

from archive_core.application import build_asset_workspace
from archive_core.domain import ArtifactType, AssetId, canonical_filename
from archive_core.interfaces.bilingual import FinalBilingualDraftDTO, StageManifestDTO, chinese_display_groups
from archive_core.interfaces.rendering import SubtitleRenderPlanDTO
from archive_core.interfaces.review import ReviewDecisionsDTO
from archive_core.interfaces.subtitles import SrtExportReportDTO
from quality_inspection.domain.models import ConfigFingerprint, CueRecord, HistorySnapshot, PreflightCueMetric, SrtCueRecord
from quality_inspection.domain.statistics import compute_distributions_and_kpis

QC_REPORT_JSON = "qc/qc_report.json"
QC_REPORT_HTML = "qc/qc_report.html"
QC_CLIPS_DIR = "qc/clips"
QC_MANIFEST = "quality_inspection_manifest.json"

_KINDS = {
    "srt_processing_manifest": ArtifactType.SRT_PROCESSING_MANIFEST,
    "english_srt": ArtifactType.ENGLISH_SRT,
    "chinese_srt": ArtifactType.CHINESE_SRT,
    "bilingual_srt": ArtifactType.BILINGUAL_SRT,
    "srt_processing_report": ArtifactType.SRT_PROCESSING_REPORT,
    "bilingual_postprocessing_manifest": ArtifactType.BILINGUAL_POSTPROCESSING_MANIFEST,
    "final_bilingual_draft": ArtifactType.FINAL_BILINGUAL_DRAFT,
    "bilingual_postprocessing_report": ArtifactType.BILINGUAL_POSTPROCESSING_REPORT,
    "translation_manifest": ArtifactType.TRANSLATION_MANIFEST,
    "translation_result": ArtifactType.TRANSLATION_RESULT,
    "source_chunking_manifest": ArtifactType.SOURCE_CHUNKING_MANIFEST,
    "source_chunks": ArtifactType.SOURCE_CHUNKS,
    "source_chunking_report": ArtifactType.SOURCE_CHUNKING_REPORT,
    "transcription_manifest": ArtifactType.TRANSCRIPTION_MANIFEST,
    "source_alignment": ArtifactType.SOURCE_ALIGNMENT,
    "media_boundary": ArtifactType.MEDIA_BOUNDARY,
    "video": ArtifactType.SOURCE_VIDEO,
}
_OPTIONAL_UPSTREAM_KINDS = {
    "transcript_fusion": ArtifactType.TRANSCRIPT_FUSION,
    "aligned_asr": ArtifactType.ALIGNED_ASR,
}
_TRACKS = ("english", "chinese", "bilingual")
_SRT_TIME = r"[0-9]{2,}:[0-5][0-9]:[0-5][0-9],[0-9]{3}"
_SRT_TIMING = re.compile(rf"({_SRT_TIME})[ \t]+-->[ \t]+({_SRT_TIME})")


class QualityInspectionInputError(ValueError):
    category = "input_invalid"


class QualityArtifactStore(Protocol):
    """Read-only capabilities required by QC input and history loading."""

    def exists(self, path: str) -> bool: ...
    def read_bytes(self, path: str) -> bytes: ...
    def read_json(self, path: str) -> dict: ...
    def size(self, path: str) -> int: ...
    def sha256(self, path: str) -> str: ...


@dataclass(frozen=True)
class QcInputs:
    workspace: Path
    video_path: str
    evidence: dict[str, dict]
    alignment_data: dict
    chunks_data: dict
    translation_data: dict
    draft_data: dict
    media_data: dict
    postprocessing_report: dict
    srt_report: dict
    source_chunking_report: dict
    srt_tracks: dict[str, tuple[SrtCueRecord, ...]]
    cues: tuple[CueRecord, ...]
    sentences: tuple[dict, ...]
    postprocessing_diffs: list[dict]
    chunking_version: str
    translation_prompt_version: str
    postprocessing_version: str
    fusion_data: dict = None  # type: ignore[assignment]
    aligned_asr_data: dict = None  # type: ignore[assignment]
    confirmed_official_drops: frozenset[str] = frozenset()
    review_decisions: ReviewDecisionsDTO | None = None
    using_reviewed_draft: bool = False

    def __post_init__(self) -> None:
        if self.fusion_data is None:
            object.__setattr__(self, "fusion_data", {})
        if self.aligned_asr_data is None:
            object.__setattr__(self, "aligned_asr_data", {})

    @property
    def duration_ms(self) -> int:
        return self.media_data["duration_ms"]


def input_artifact_paths(workspace: Path) -> dict[str, str]:
    return {name: str(workspace / canonical_filename(kind)) for name, kind in _KINDS.items()}


def resolve_qc_workspace(asset_id: str, manifest_path: str, output_root: str) -> Path:
    try:
        parts = asset_id.split(":")
        if len(parts) != 3:
            raise ValueError("asset_id must contain source, group, and item")
        asset = AssetId(*parts)
        canonical_workspace = build_asset_workspace(asset, Path(output_root).resolve())
        workspace = canonical_workspace.resolve()
        expected = workspace / canonical_filename(ArtifactType.SRT_PROCESSING_MANIFEST)
        supplied = Path(manifest_path)
        if workspace != canonical_workspace or supplied.absolute() != expected or supplied.resolve() != expected:
            raise ValueError("SRT processing manifest path is not canonical")
        return workspace
    except (AttributeError, TypeError, ValueError, OSError, RuntimeError) as error:
        raise QualityInspectionInputError(str(error)) from error


def _srt_ms(timestamp: str) -> int:
    hours, minutes, seconds, milliseconds = map(int, re.split("[:,]", timestamp))
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + milliseconds


def parse_srt_bytes(data: bytes) -> tuple[SrtCueRecord, ...]:
    """Decode sequence, timing, and text while preserving semantic violations."""
    try:
        content = data.decode("utf-8-sig").replace("\r\n", "\n").strip("\n")
    except UnicodeDecodeError as error:
        raise QualityInspectionInputError("SRT input must be UTF-8") from error
    cues = []
    for position, block in enumerate(re.split(r"\n[ \t]*\n(?:[ \t]*\n)*", content), 1):
        if not block.strip():
            continue
        lines = block.split("\n")
        index = lines[0].strip()
        timing = _SRT_TIMING.fullmatch(lines[1].strip()) if len(lines) > 1 else None
        if not index.isascii() or not index.isdecimal() or timing is None:
            raise QualityInspectionInputError(f"invalid SRT block at position {position}")
        try:
            cues.append(SrtCueRecord(int(index), _srt_ms(timing[1]), _srt_ms(timing[2]), "\n".join(lines[2:])))
        except ValueError as error:
            raise QualityInspectionInputError(f"invalid SRT index or time at position {position}") from error
    return tuple(cues)


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _rows(value: object) -> tuple[dict, ...]:
    return tuple(row for row in value if isinstance(row, dict)) if isinstance(value, (list, tuple)) else ()


def _strings(value: object) -> tuple[str, ...]:
    return tuple(item for item in value if isinstance(item, str)) if isinstance(value, (list, tuple)) else ()


def _string(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _analytical_cues(draft_data: dict) -> tuple[CueRecord, ...]:
    cues = []
    for row in _rows(draft_data.get("cues")):
        cue_id = row.get("id")
        start = row.get("start_ms")
        end = row.get("final_end_ms", row.get("end_ms"))
        base_end = row.get("base_end_ms", end)
        if isinstance(cue_id, str) and type(start) is int and type(end) is int:
            cues.append(CueRecord(
                cue_id, _strings(row.get("word_ids")), _strings(row.get("sentence_ids")),
                _string(row.get("english_text")), _string(row.get("chinese_text")),
                start, base_end if type(base_end) is int else end, end, _strings(row.get("initial_chunk_ids")),
                row.get("chinese_display_group_id"),
            ))
    records = tuple(cues)
    try:
        chinese_display_groups(records)
    except ValueError:
        return tuple(replace(cue, chinese_display_group_id=None) for cue in records)
    return records


def _summary_reports(postprocessing_report: dict, srt_report: dict) -> tuple[dict, dict]:
    windows = [{**row, "judge_decision": _object(row.get("judge_decision")) or None}
               for row in _rows(postprocessing_report.get("windows"))]
    triggers = {key: value for key, value in _object(postprocessing_report.get("trigger_counts")).items()
                if type(value) is int}
    return ({**postprocessing_report, "windows": windows, "trigger_counts": triggers},
            {**srt_report, "findings": list(_rows(srt_report.get("findings")))})


def _versions(stage_manifests: dict, chunks_data: dict, draft_data: dict) -> tuple[str, str, str]:
    chunking = _object(stage_manifests.get("source_chunking_manifest", {}).get("identity"))
    translation = _object(stage_manifests.get("translation_manifest", {}).get("identity"))
    postprocessing = _object(stage_manifests.get("bilingual_postprocessing_manifest", {}).get("identity"))
    return (
        _string(_object(chunking.get("policy")).get("version")
                or _object(chunks_data.get("policy")).get("version"), "unknown"),
        _string(translation.get("prompt_version"), "unknown"),
        _string(postprocessing.get("version") or _object(postprocessing.get("policy")).get("version")
                or _object(draft_data.get("policy")).get("version"), "unknown"),
    )


def _word_number(value: object) -> int | None:
    if isinstance(value, str) and re.fullmatch(r"w[0-9]{1,12}", value):
        return int(value[1:])
    return None


def _window_diff_rows(rows: tuple[dict, ...], translations: dict | None = None, *,
                      omitted: bool = False) -> list[dict]:
    results = []
    for row in rows:
        word_ids = list(_strings(row.get("word_ids")))
        if not word_ids:
            continue
        item_id = _string(row.get("id"))
        if translations is not None:
            chinese = translations.get(item_id)
        else:
            chinese = row.get("initial_chinese_text" if omitted else "chinese_text")
        start = row.get("start_ms")
        end = row.get("final_end_ms", row.get("end_ms", row.get("base_end_ms")))
        result = {
            "word_ids": word_ids, "english_text": _string(row.get("english_text")),
            "chinese_text": _string(chinese), "omitted": omitted,
            "start_ms": start if type(start) is int else None,
            "end_ms": end if type(end) is int else None,
        }
        if item_id:
            result["id"] = item_id
        if group_id := _string(row.get("chinese_display_group_id")):
            result["chinese_display_group_id"] = group_id
        if omitted:
            result["reason"] = _string(row.get("reason"))
        results.append(result)
    return results


def _postprocessing_diffs(chunks: dict, translation: dict, draft: dict,
                          windows: list[dict], display_merge: dict | None = None) -> list[dict]:
    merges = [
        {**merge, "window_id": merge.get("chinese_display_group_id"), "pass": 2, "triggers": ["display_merge"]}
        for group in _rows(_object(display_merge).get("groups")) if group.get("action") == "merge"
        for merge in _rows(group.get("merges"))
    ]
    if not windows and not merges:
        return []
    translations = {_string(row.get("id")): row.get("translated_text") for row in _rows(translation.get("chunks"))}
    initial = _window_diff_rows(_rows(chunks.get("chunks")), translations)
    final = _window_diff_rows(_rows(draft.get("cues"))) + _window_diff_rows(_rows(draft.get("omitted_cues")), omitted=True)

    def indexed(rows):
        entries = []
        for row in rows:
            words = [number for word_id in row["word_ids"] if (number := _word_number(word_id)) is not None]
            if words:
                entries.append((min(words), max(words), row))
        return sorted(entries, key=lambda row: row[0])

    initial, final = indexed(initial), indexed(final)
    diffs = []
    for window in (*windows, *merges):
        first = _word_number(window.get("first_word_id"))
        last = _word_number(window.get("last_word_id"))
        if first is None or last is None or last < first:
            continue
        before = [row for start, end, row in initial if start <= last and first <= end]
        after = [row for start, end, row in final if start <= last and first <= end]
        before_english = " ".join(row["english_text"] for row in before)
        shown = [row for row in after if not row["omitted"]]
        after_english = " ".join(row["english_text"] for row in shown)
        seen_groups = set()
        chinese_parts = []
        for row in shown:
            group_id = row.get("chinese_display_group_id")
            if group_id is None or group_id not in seen_groups:
                chinese_parts.append(row["chinese_text"])
                if group_id is not None:
                    seen_groups.add(group_id)
        after_chinese = "".join(chinese_parts)
        before_chinese = "".join(row["chinese_text"] for row in before)
        is_merge = window.get("pass") == 2
        if is_merge:
            before_english, before_chinese = after_english, _string(window.get("before_chinese"))
            before = []
        text_changed = (before_english, before_chinese) != (after_english, after_chinese)
        boundary_changed = (not is_merge and [(row["word_ids"], row["omitted"]) for row in before]
                            != [(row["word_ids"], row["omitted"]) for row in after])
        starts = [row["start_ms"] for row in (*before, *after) if type(row["start_ms"]) is int]
        ends = [row["end_ms"] for row in (*before, *after) if type(row["end_ms"]) is int]
        diffs.append({
            **window,
            "window_id": window.get("window_id"),
            "start_ms": min(starts, default=window.get("start_ms")),
            "end_ms": max(ends, default=window.get("end_ms")),
            "triggers": list(_strings(window.get("triggers"))),
            "retained_initial_draft": window.get("retained_initial_draft") is True,
            "before_english": before_english, "before_chinese": before_chinese,
            "after_english": after_english, "after_chinese": after_chinese,
            "before": before, "after": after, "text_changed": text_changed,
            "boundary_changed": boundary_changed, "changed": text_changed or boundary_changed or is_merge,
            "cue_ids": [row["id"] for row in after if "id" in row and not row["omitted"]],
        })
    return diffs


def _read_evidence(artifacts: QualityArtifactStore, path: str) -> dict:
    return {"path": path, "size_bytes": artifacts.size(path), "sha256": artifacts.sha256(path)}


def evidence_matches(artifacts: QualityArtifactStore, evidence: dict[str, dict]) -> bool:
    try:
        for record in evidence.values():
            path = record["path"]
            if (type(record["size_bytes"]) is not int or artifacts.size(path) != record["size_bytes"]
                    or artifacts.sha256(path) != record["sha256"]):
                return False
    except (LookupError, OSError, TypeError, ValueError):
        return False
    return True


def _verify_stage(data: dict, stage: str, asset_id: str, evidence: dict[str, dict], *,
                  required_inputs: set[str], outputs: dict[str, str], exact_inputs: bool = False) -> None:
    manifest = StageManifestDTO.from_dict(data)
    if (manifest.stage != stage or manifest.asset_id != asset_id
            or (not required_inputs <= manifest.inputs.keys())
            or (exact_inputs and manifest.inputs.keys() != required_inputs)
            or manifest.outputs.keys() != outputs.keys()):
        raise ValueError(f"{stage} manifest identity or evidence keys differ")
    for key, recorded in manifest.inputs.items():
        if recorded.to_dict() != evidence.get(key):
            raise ValueError(f"{stage} manifest input {key} differs")
    for key, recorded in manifest.outputs.items():
        if recorded.to_dict() != evidence[outputs[key]]:
            raise ValueError(f"{stage} manifest output {key} differs")


def _verify_chain(parsed: dict[str, dict], evidence: dict[str, dict], asset_id: str, *,
                  using_reviewed_draft: bool = False) -> None:
    for name, version in (
        ("final_bilingual_draft", FinalBilingualDraftDTO.schema_version),
        ("bilingual_postprocessing_report", "translation.postprocessing-report.v5"),
        ("srt_processing_report", SrtExportReportDTO.schema_version),
    ):
        if parsed[name].get("schema_version") != version:
            raise ValueError(f"{name} schema is unsupported")
    chunking_inputs = {"transcription_manifest", "source_alignment", "media_boundary", "video"}
    translation_inputs = {"transcription_manifest", "source_alignment", "source_chunking_manifest", "source_chunks"}
    postprocessing_inputs = translation_inputs | {"translation_manifest", "translation_result", "video"}
    srt_required = postprocessing_inputs | {"bilingual_postprocessing_manifest", "final_bilingual_draft",
                                            "media_boundary", "video"}
    if using_reviewed_draft:
        srt_required = srt_required | {"reviewed_bilingual_draft", "review_decisions"}
    _verify_stage(parsed["srt_processing_manifest"], "srt_export", asset_id, evidence,
                  required_inputs=srt_required,
                  outputs={**{f"{name}_srt": f"{name}_srt" for name in _TRACKS}, "report": "srt_processing_report"},
                  exact_inputs=True)
    _verify_stage(parsed["bilingual_postprocessing_manifest"], "bilingual_postprocessing", asset_id, evidence,
                  required_inputs=postprocessing_inputs,
                  outputs={"final_bilingual_draft": "final_bilingual_draft", "report": "bilingual_postprocessing_report"})
    _verify_stage(parsed["translation_manifest"], "translation", asset_id, evidence,
                  required_inputs=translation_inputs, outputs={"translation_result": "translation_result"})
    _verify_stage(parsed["source_chunking_manifest"], "source_chunking", asset_id, evidence,
                  required_inputs=chunking_inputs, outputs={"source_chunks": "source_chunks", "report": "source_chunking_report"},
                  exact_inputs=True)

    transcription = parsed["transcription_manifest"]
    record = transcription["records"]["source_alignment"]
    video_hash = evidence["video"]["sha256"]
    if (transcription.get("schema_version") != "transcription.audio-vad-asr-cache.v1"
            or transcription.get("asset") != dict(zip(("source", "group", "item"), asset_id.split(":")))
            or transcription["workflow"].get("status") != "succeeded" or record.get("status") != "succeeded"
            or any(record.get(key) != value for key, value in evidence["source_alignment"].items())
            or transcription["records"]["audio"]["provenance"]["video_sha256"] != video_hash
            or parsed["media_boundary"].get("video_sha256") != video_hash):
        raise ValueError("transcription and media evidence differ")

    # Verify optional upstream observation artifacts (transcript_fusion / aligned_asr) when recorded.
    for opt_name in ("transcript_fusion", "aligned_asr"):
        opt_record = _object(transcription.get("records")).get(opt_name)
        if isinstance(opt_record, dict) and opt_name in evidence:
            if opt_record.get("status") != "succeeded" or any(
                opt_record.get(key) != value for key, value in evidence[opt_name].items()
            ):
                raise ValueError(f"{opt_name} evidence differs from transcription manifest")

    link_specs = [
        ("source_alignment", ()), ("source_chunks", ("source_alignment",)),
        ("translation_result", ("source_alignment", "source_chunks")),
        ("final_bilingual_draft", ("source_alignment", "source_chunks", "translation_result")),
        ("source_chunking_report", ()), ("bilingual_postprocessing_report", ()), ("srt_processing_report", ()),
    ]
    if using_reviewed_draft and "reviewed_bilingual_draft" in parsed:
        link_specs.append(("reviewed_bilingual_draft", ("source_alignment", "source_chunks", "translation_result")))
    for name, links in link_specs:
        data = parsed[name]
        if data.get("asset_id", asset_id) != asset_id:
            raise ValueError(f"{name} asset identity differs")
        for link in links:
            expected = evidence[link]["sha256"]
            if data.get(f"{link}_sha256", expected) != expected:
                raise ValueError(f"{name} source fingerprint for {link} differs")
        if _object(data.get("media")).get("video_sha256", video_hash) != video_hash:
            raise ValueError(f"{name} video fingerprint differs")


def _load_fusion_review_confirmed_drops(workspace: Path, artifacts: QualityArtifactStore) -> frozenset[str]:
    """Read optional ADR-0044 pre-chunking fusion listening decisions file if present."""
    path = str(workspace / canonical_filename(ArtifactType.FUSION_REVIEW_DECISIONS))
    if not artifacts.exists(path):
        return frozenset()
    try:
        data = artifacts.read_json(path)
    except (ValueError, OSError):
        return frozenset()
    confirmed: set[str] = set()
    for item in _rows(data.get("decisions")):
        if item.get("action") == "confirm_drop" or item.get("status") in {"confirmed_drop", "pass", "waive"}:
            for key in (item.get("span_key"), item.get("item_id"), item.get("card_id")):
                if isinstance(key, str) and key:
                    confirmed.add(key)
    for key in _strings(data.get("confirmed_drop_keys")):
        confirmed.add(key)
    return frozenset(confirmed)


def load_bound_review_decisions(
    workspace: Path,
    artifacts: QualityArtifactStore,
    *,
    asset_id: str,
    final_bilingual_draft_sha256: str,
    qc_report_sha256: str | None = None,
) -> ReviewDecisionsDTO | None:
    """Load `review_decisions.json` only if it matches the workspace's bound SHA-256 chain."""
    path = str(workspace / canonical_filename(ArtifactType.REVIEW_DECISIONS))
    if not artifacts.exists(path):
        return None
    try:
        dto = ReviewDecisionsDTO.from_dict(artifacts.read_json(path))
    except (ValueError, OSError, TypeError):
        return None
    if dto.asset_id != asset_id or dto.final_bilingual_draft_sha256 != final_bilingual_draft_sha256:
        return None
    if qc_report_sha256 is not None and dto.qc_report_sha256 != qc_report_sha256:
        return None
    return dto


def load_qc_inputs(asset_id: str, srt_processing_manifest_path: str, artifacts: QualityArtifactStore,
                   output_root: str) -> QcInputs:
    workspace = resolve_qc_workspace(asset_id, srt_processing_manifest_path, output_root)
    paths = input_artifact_paths(workspace)
    evidence, parsed, srt_tracks = {}, {}, {}
    try:
        for name, path in paths.items():
            if Path(path).resolve() != Path(path):
                raise ValueError(f"{name} path is not canonical")
            if name == "video":
                evidence[name] = _read_evidence(artifacts, path)
                continue
            raw = artifacts.read_bytes(path)
            evidence[name] = {"path": path, "size_bytes": len(raw), "sha256": sha256(raw).hexdigest()}
            if name.endswith("_srt"):
                srt_tracks[name.removesuffix("_srt")] = parse_srt_bytes(raw)
            else:
                parsed[name] = _object(json.loads(raw))

        # Check if srt_processing_manifest references a reviewed overlay draft.
        srt_manifest_inputs = _object(parsed["srt_processing_manifest"].get("inputs"))
        using_reviewed_draft = "reviewed_bilingual_draft" in srt_manifest_inputs
        if using_reviewed_draft:
            for extra_name, kind in (
                ("reviewed_bilingual_draft", ArtifactType.REVIEWED_BILINGUAL_DRAFT),
                ("review_decisions", ArtifactType.REVIEW_DECISIONS),
            ):
                extra_path = str(workspace / canonical_filename(kind))
                if Path(extra_path).resolve() != Path(extra_path):
                    raise ValueError(f"{extra_name} path is not canonical")
                raw = artifacts.read_bytes(extra_path)
                evidence[extra_name] = {"path": extra_path, "size_bytes": len(raw), "sha256": sha256(raw).hexdigest()}
                parsed[extra_name] = _object(json.loads(raw))

        # Read-only load transcript_fusion.json & aligned_asr.json when available.
        fusion_data: dict = {}
        aligned_asr_data: dict = {}
        transcription_records = _object(parsed["transcription_manifest"].get("records"))
        for opt_name, kind in _OPTIONAL_UPSTREAM_KINDS.items():
            opt_path = str(workspace / canonical_filename(kind))
            recorded_in_manifest = opt_name in transcription_records
            if artifacts.exists(opt_path):
                if Path(opt_path).resolve() != Path(opt_path):
                    raise ValueError(f"{opt_name} path is not canonical")
                raw = artifacts.read_bytes(opt_path)
                if recorded_in_manifest:
                    evidence[opt_name] = {"path": opt_path, "size_bytes": len(raw), "sha256": sha256(raw).hexdigest()}
                data_obj = _object(json.loads(raw))
                if opt_name == "transcript_fusion":
                    fusion_data = data_obj
                else:
                    aligned_asr_data = data_obj
            elif recorded_in_manifest:
                raise ValueError(f"missing {opt_name} recorded in transcription manifest")

        _verify_chain(parsed, evidence, asset_id, using_reviewed_draft=using_reviewed_draft)

        alignment, chunks = parsed["source_alignment"], parsed["source_chunks"]
        translation, media = parsed["translation_result"], parsed["media_boundary"]
        active_draft = parsed["reviewed_bilingual_draft"] if using_reviewed_draft else parsed["final_bilingual_draft"]
        if type(media.get("duration_ms")) is not int or media["duration_ms"] <= 0:
            raise ValueError("media boundary must provide a positive duration")
        postprocessing, srt_report = _summary_reports(parsed["bilingual_postprocessing_report"], parsed["srt_processing_report"])
        chunking_version, translation_prompt_version, postprocessing_version = _versions(parsed, chunks, active_draft)
        confirmed_drops = _load_fusion_review_confirmed_drops(workspace, artifacts)
        review_decisions = load_bound_review_decisions(
            workspace,
            artifacts,
            asset_id=asset_id,
            final_bilingual_draft_sha256=evidence["final_bilingual_draft"]["sha256"],
        )
        return QcInputs(
            workspace=workspace,
            video_path=paths["video"],
            evidence=evidence,
            alignment_data=alignment,
            chunks_data=chunks,
            translation_data=translation,
            draft_data=active_draft,
            media_data=media,
            postprocessing_report=postprocessing,
            srt_report=srt_report,
            source_chunking_report=parsed["source_chunking_report"],
            srt_tracks=srt_tracks,
            cues=_analytical_cues(active_draft),
            sentences=tuple(row for row in _rows(alignment.get("sentences"))
                            if type(row.get("start_ms")) is int and type(row.get("end_ms")) is int),
            postprocessing_diffs=_postprocessing_diffs(
                chunks, translation, active_draft, postprocessing["windows"], postprocessing.get("display_merge"),
            ),
            chunking_version=chunking_version,
            translation_prompt_version=translation_prompt_version,
            postprocessing_version=postprocessing_version,
            fusion_data=fusion_data,
            aligned_asr_data=aligned_asr_data,
            confirmed_official_drops=confirmed_drops,
            review_decisions=review_decisions,
            using_reviewed_draft=using_reviewed_draft,
        )
    except QualityInspectionInputError:
        raise
    except (TypeError, ValueError, AttributeError, LookupError, OSError, RuntimeError) as error:
        raise QualityInspectionInputError(f"invalid QC inputs: {error}") from error


def compute_history_snapshot_from_workspace(workspace: Path, asset_id: str,
                                            artifacts: QualityArtifactStore) -> HistorySnapshot | None:
    """Measure an archived workspace using its existing artifacts and reports."""
    try:
        workspace = Path(workspace).resolve()
        paths = input_artifact_paths(workspace)

        def read(name):
            path = paths[name]
            if not artifacts.exists(path):
                return {}
            data = artifacts.read_json(path)
            if not isinstance(data, dict):
                raise ValueError(f"{name} must be a JSON object")
            return data

        draft = read("final_bilingual_draft")
        if draft.get("asset_id") != asset_id:
            return None
        media = read("media_boundary") or _object(draft.get("media"))
        if type(media.get("duration_ms")) is not int or media["duration_ms"] <= 0:
            return None
        chunks = read("source_chunks")
        postprocessing, srt_report = _summary_reports(read("bilingual_postprocessing_report"), read("srt_processing_report"))
        stages = {name: read(name) for name in ("srt_processing_manifest", "bilingual_postprocessing_manifest",
                                                "translation_manifest", "source_chunking_manifest")}
        if any(data.get("asset_id", asset_id) != asset_id for data in (chunks, postprocessing, srt_report, *stages.values())):
            return None
        fusion_path = str(workspace / canonical_filename(ArtifactType.TRANSCRIPT_FUSION))
        fusion_data = artifacts.read_json(fusion_path) if artifacts.exists(fusion_path) else {}
        profile, metrics = _historical_layout(workspace, asset_id, artifacts)
        statistics = compute_distributions_and_kpis(
            _analytical_cues(draft), media, metrics, postprocessing, srt_report,
            fusion_data=fusion_data, initial_chunk_count=len(_rows(chunks.get("chunks"))),
        )
        completed_at = next((value for stage in stages.values()
                             if isinstance(value := stage.get("completed_at"), str)), None)
        fingerprint = ConfigFingerprint(*_versions(stages, chunks, draft), profile)
        return HistorySnapshot(workspace.name, str(workspace), completed_at, asdict(fingerprint),
                               statistics["kpis"], statistics["distributions"])
    except (TypeError, ValueError, AttributeError, LookupError, OSError, RuntimeError):
        return None


def _historical_layout(workspace: Path, asset_id: str, artifacts: QualityArtifactStore) -> tuple[dict, tuple[PreflightCueMetric, ...]]:
    path = str(workspace / canonical_filename(ArtifactType.SUBTITLE_RENDER_PLAN))
    if not artifacts.exists(path):
        return {}, ()
    try:
        plan = SubtitleRenderPlanDTO.from_dict(artifacts.read_json(path))
    except (TypeError, ValueError, AttributeError, LookupError, OSError):
        return {}, ()
    if plan.asset_id != asset_id:
        return {}, ()
    metrics = tuple(PreflightCueMetric(
        cue.id, cue.start_ms, cue.end_ms, cue.ass_start_ms, cue.ass_end_ms,
        len(cue.chinese_lines), len(cue.english_lines),
        max(line.width for line in cue.chinese_lines), max(line.width for line in cue.english_lines),
        cue.expected_bounds.bottom - cue.expected_bounds.top, plan.safe_area.contains(cue.expected_bounds),
    ) for cue in plan.cues)
    return {"profile_sha256": plan.profile_sha256, "profile": plan.profile.to_dict()}, metrics
