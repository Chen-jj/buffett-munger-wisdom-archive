"""Conditional bilingual review with durable request budgets and final publication."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path

from archive_core.application import build_asset_workspace
from archive_core.domain import ArtifactType, canonical_filename
from archive_core.interfaces.bilingual import ChunkTranslationResultDTO, FinalBilingualDraftDTO, StageManifestDTO
from translation.domain import (
    ProviderCall, ProviderError, ProviderResponse, ProviderStatus, RevisionRequest,
    canonical_json_bytes, canonical_json_sha256,
)
from translation.domain.planning import TERM_MATCH_VERSION
from translation.domain.postprocessing import (
    Group, PERMISSION_ADJUST_BOUNDARY, PERMISSION_OMIT, PERMISSION_REVISE_NEXT_TEXT,
    PERMISSION_REVISE_TEXT, POSTPROCESSING_VERSION, REVIEW_MODE_CONDITIONAL_LOCAL, REVIEW_MODE_POLISHED_FULL,
    build_judge_payload, build_refiner_payload, direct_omit_window, final_cues, judge_prompt, judge_schema,
    omitted_cues, parse_and_validate_refiner_output, parse_judge_decision, plan_postprocessing_scope,
    postprocessing_policy_spec, refiner_mode_for_decision, refiner_prompt, refiner_schema, trial,
)
from .workflow import (
    TranslationArtifactConflict, TranslationCheckpointError, TranslationInputError,
    TranslationProviderFailure, TranslationPublicationError, evidence, load_source_inputs,
    parse_asset, verify_evidence,
)


_LEDGER_SCHEMA = "translation.postprocessing-ledger.v2"
_JUDGE_MAX_ATTEMPTS = 1
_REFINER_MAX_ATTEMPTS = 3
_NO_RESPONSE_ERRORS = (None, "provider_failed", "provider_noncompleted", "malformed_response")


@dataclass(frozen=True)
class PostprocessingRunResult:
    status: str
    draft_path: str
    report_path: str
    manifest_path: str
    cue_count: int
    warning_count: int
    provider_calls: int
    checkpoint_reuse_count: int


def _prompt_fingerprints():
    text = frozenset({PERMISSION_REVISE_TEXT})
    boundary = text | {PERMISSION_ADJUST_BOUNDARY}
    omit = frozenset({PERMISSION_OMIT, PERMISSION_REVISE_NEXT_TEXT})
    judge = {
        "+".join(sorted(permissions)): canonical_json_sha256({
            "prompt": judge_prompt(permissions), "schema": judge_schema(permissions),
        })
        for permissions in (text, boundary, omit, text | omit, boundary | omit)
    }
    refiner = {
        name: canonical_json_sha256({
            "prompt": refiner_prompt(mode, allow_omit=allow_omit), "schema": refiner_schema(mode),
        })
        for name, mode, allow_omit in (
            ("revise_text", PERMISSION_REVISE_TEXT, False),
            ("adjust_boundary_no_omit", PERMISSION_ADJUST_BOUNDARY, False),
            ("adjust_boundary_with_omit", PERMISSION_ADJUST_BOUNDARY, True),
        )
    }
    return judge, refiner


def _validate_request_record(record, fields, payload, role):
    if not isinstance(record, dict) or set(record) != fields:
        raise TranslationCheckpointError(f"{role} attempt record invalid")
    try:
        matches = canonical_json_sha256(record["request"]) == canonical_json_sha256(payload)
    except ValueError as error:
        raise TranslationCheckpointError(f"invalid persisted {role} request") from error
    if not matches:
        raise TranslationCheckpointError(f"{role} request/permission history differs")


def _evaluate_judge(output, window, groups):
    try:
        return parse_judge_decision(output, window, groups), None
    except ValueError as error:
        return None, str(error)


def _evaluate_refiner(output, window, decision, groups, alignment, chunks):
    try:
        proposal = parse_and_validate_refiner_output(
            output, window, decision, groups, alignment=alignment, chunks=chunks,
        )
        return (None, "explicit_unresolved") if proposal is None else (proposal, None)
    except ValueError as error:
        return None, str(error)


class BilingualPostprocessingWorkflow:
    def __init__(self, *, provider, artifacts, checksum, checkpoints, glossaries, clock,
                 output_root="output", default_glossary_path=None):
        self.provider, self.artifacts, self.checksum = provider, artifacts, checksum
        self.checkpoints, self.glossaries, self.clock = checkpoints, glossaries, clock
        self.output_root = output_root
        self.default_glossary_path = default_glossary_path

    def verify(self, **arguments):
        arguments["overwrite"] = False
        return self.execute(**arguments, _verify=True)

    def execute(self, *, asset_id, transcription_manifest_path, source_chunking_manifest_path,
                translation_manifest_path, glossary_path=None, overwrite=False,
                polished_review: bool = False, _verify=False):
        if not isinstance(overwrite, bool):
            raise TranslationInputError("overwrite must be boolean")
        if not isinstance(polished_review, bool):
            raise TranslationInputError("polished_review must be boolean")
        review_mode = REVIEW_MODE_POLISHED_FULL if polished_review else REVIEW_MODE_CONDITIONAL_LOCAL
        policy_spec = postprocessing_policy_spec(review_mode=review_mode)
        workspace = build_asset_workspace(parse_asset(asset_id), self.output_root).absolute()
        alignment, chunks, inputs = load_source_inputs(
            asset_id, workspace, transcription_manifest_path, source_chunking_manifest_path,
            self.artifacts, self.checksum,
        )
        try:
            if Path(translation_manifest_path) != workspace / canonical_filename(ArtifactType.TRANSLATION_MANIFEST):
                raise ValueError("translation manifest path is not canonical")
            manifest = StageManifestDTO.from_dict(self.artifacts.read_json(translation_manifest_path))
            if (manifest.stage != "translation" or manifest.asset_id != asset_id
                    or manifest.inputs != inputs or set(manifest.outputs) != {"translation_result"}):
                raise ValueError("translation chain mismatch")
            item = manifest.outputs["translation_result"]
            verify_evidence(item, self.artifacts, self.checksum,
                            str(workspace / canonical_filename(ArtifactType.TRANSLATION_RESULT)))
            translated = ChunkTranslationResultDTO.from_dict(self.artifacts.read_json(item.path))
            translated.validate_against_inputs(alignment, chunks)
            if translated.source_chunks_sha256 != inputs["source_chunks"].sha256:
                raise ValueError("translation source chunks fingerprint mismatch")
            inputs = dict(inputs, translation_manifest=evidence(
                translation_manifest_path, self.artifacts, self.checksum,
            ), translation_result=item)
        except TranslationInputError:
            raise
        except Exception as error:
            raise TranslationInputError("postprocessing inputs invalid") from error

        paths = {
            "final_bilingual_draft": str(workspace / canonical_filename(ArtifactType.FINAL_BILINGUAL_DRAFT)),
            "report": str(workspace / canonical_filename(ArtifactType.BILINGUAL_POSTPROCESSING_REPORT)),
        }
        final_manifest = str(workspace / canonical_filename(ArtifactType.BILINGUAL_POSTPROCESSING_MANIFEST))
        occupied = [self.artifacts.exists(path) for path in (*paths.values(), final_manifest)]
        reuse = not overwrite and any(occupied)
        if reuse and not all(occupied):
            raise TranslationArtifactConflict("incomplete postprocessing output set")
        if not reuse:
            if polished_review:
                raise TranslationInputError("polished_review mode is reserved for P2 and not implemented in Stage 1")
            if _verify:
                raise TranslationArtifactConflict("verified postprocessing outputs are missing")

        try:
            glossary_path = glossary_path or self.default_glossary_path
            resource = self.glossaries.load(glossary_path) if glossary_path else None
            judge_fingerprints, refiner_fingerprints = _prompt_fingerprints()
            source_policy = chunks.to_dict()["policy"]
            identity = {
                "version": POSTPROCESSING_VERSION,
                "review_mode": review_mode,
                "policy": policy_spec,
                "judge_prompts": judge_fingerprints,
                "refiner_prompts": refiner_fingerprints,
                "provider": None if _verify else self.provider.identity.to_dict(),
                "configuration_sha256": getattr(self.provider, "configuration_sha256", None),
                "source_policy": source_policy,
                "judge_max_attempts": _JUDGE_MAX_ATTEMPTS,
                "refiner_max_attempts": _REFINER_MAX_ATTEMPTS,
                "glossary_sha256": resource.sha256 if resource else None,
                "term_match_version": TERM_MATCH_VERSION,
                "media": chunks.media.to_dict(),
            }
        except ProviderError as error:
            raise TranslationProviderFailure(f"postprocessing provider configuration failed ({error.code})") from error
        except Exception as error:
            raise TranslationInputError("postprocessing configuration invalid") from error

        if reuse:
            try:
                current = StageManifestDTO.from_dict(self.artifacts.read_json(final_manifest))
                if _verify:
                    identity["provider"] = current.identity["provider"]
                draft = FinalBilingualDraftDTO.from_dict(self.artifacts.read_json(paths["final_bilingual_draft"]))
                draft.validate_against_inputs(alignment, chunks, translated)
                if draft.translation_result_sha256 != inputs["translation_result"].sha256:
                    raise ValueError("final draft initial translation fingerprint differs")
                if dict(draft.policy) != dict(chunks.policy, **policy_spec):
                    raise ValueError("final draft policy differs")
                saved_groups = tuple(Group(cue.word_ids, cue.chinese_text, cue.initial_chunk_ids) for cue in draft.cues)
                if final_cues(saved_groups, alignment, chunks.media, chunks.policy) != draft.cues:
                    raise ValueError("final timing is not the exact authoritative rule projection")
                expected_diagnostics = self._diagnostics(saved_groups, alignment, chunks)
                if canonical_json_sha256(expected_diagnostics) != canonical_json_sha256(draft.diagnostics):
                    raise ValueError("final diagnostics do not match mechanical re-scan")
                outputs = {key: evidence(path, self.artifacts, self.checksum) for key, path in paths.items()}
                if (current.stage != "bilingual_postprocessing" or current.asset_id != asset_id
                        or current.inputs != inputs or current.outputs != outputs
                        or canonical_json_sha256(current.identity) != canonical_json_sha256(identity)):
                    raise ValueError("postprocessing identity differs")
                report = self.artifacts.read_json(paths["report"])
                if (report["status"] != "succeeded" or report["diagnostics"] != draft.to_dict()["diagnostics"]
                        or report.get("review_mode") != review_mode):
                    raise ValueError("postprocessing report differs")
            except Exception as error:
                raise TranslationArtifactConflict("postprocessing reuse verification failed") from error
            return PostprocessingRunResult(
                "reused", paths["final_bilingual_draft"], paths["report"], final_manifest,
                len(draft.cues), len(draft.diagnostics), 0, 0,
            )

        initial_groups = tuple(
            Group(chunk.word_ids, text.translated_text, (chunk.id,))
            for chunk, text in zip(chunks.chunks, translated.chunks, strict=True)
        )
        glossary = resource.glossary if resource else None
        try:
            trial(initial_groups, alignment, chunks.media, chunks.policy)
            plan = plan_postprocessing_scope(initial_groups, alignment, chunks, glossary=glossary, review_mode=review_mode)
        except ValueError as error:
            raise TranslationInputError("source timing/grouping is invalid") from error

        calls, reused, next_chunk = 0, 0, 0
        final_groups, all_omitted, window_reports = [], [], []
        input_evidence = {key: value.to_dict() for key, value in inputs.items()}
        for window in plan.windows:
            key = canonical_json_sha256({
                "inputs": input_evidence, "identity": identity, "window_id": window.window_id,
                "window_words": window.word_ids, "triggers": window.triggers,
                "permissions": sorted(window.permissions),
            })
            state = self._load_ledger(key)
            saved_count = int(state["judge_attempt"] is not None) + len(state["refiner_attempts"])
            decision, judge_error = self._judge(state, window, initial_groups, alignment, chunks, glossary)
            mode = refiner_mode_for_decision(window, decision) if decision is not None else None
            errors = [judge_error] if judge_error is not None else []
            replacement = None
            if mode is not None:
                replacement, errors = self._refine(state, window, decision, mode, initial_groups, alignment, chunks, glossary)
            else:
                if state["refiner_attempts"]:
                    raise TranslationCheckpointError("Refiner attempts require a Judge decision authorizing refinement")
                if decision is not None and decision.decision == PERMISSION_OMIT:
                    replacement = direct_omit_window(window, decision, initial_groups, alignment)

            retained = replacement is None and (decision is None or mode is not None)
            groups, omitted = replacement if replacement is not None else (
                initial_groups[window.first_chunk:window.last_chunk + 1], (),
            )
            final_groups.extend(initial_groups[next_chunk:window.first_chunk])
            final_groups.extend(groups)
            all_omitted.extend(omitted)
            next_chunk = window.last_chunk + 1

            refiner_attempts = len(state["refiner_attempts"])
            request_count = _JUDGE_MAX_ATTEMPTS + refiner_attempts
            window_calls = request_count - saved_count
            calls += window_calls
            reused += int(window_calls == 0)
            window_reports.append({
                "window_id": window.window_id, "first_word_id": window.word_ids[0],
                "last_word_id": window.word_ids[-1], "triggers": list(window.triggers),
                "permissions": sorted(window.permissions), "judge_attempt_count": _JUDGE_MAX_ATTEMPTS,
                "judge_decision": decision.to_dict() if decision is not None else None,
                "refiner_attempt_count": refiner_attempts, "request_count": request_count,
                "errors": errors, "retained_initial_draft": retained,
            })
        final_groups.extend(initial_groups[next_chunk:])

        cues = final_cues(final_groups, alignment, chunks.media, chunks.policy)
        diagnostics = self._diagnostics(final_groups, alignment, chunks)
        draft = FinalBilingualDraftDTO(
            asset_id, inputs["source_alignment"].sha256, inputs["source_chunks"].sha256,
            inputs["translation_result"].sha256, chunks.media, dict(source_policy, **policy_spec),
            cues, translated.section_titles, diagnostics, omitted_cues=omitted_cues(all_omitted),
        )
        draft.validate_against_inputs(alignment, chunks, translated)
        draft_data = draft.to_dict()
        trigger_counts = Counter(trigger["code"] for row in plan.chunk_reports for trigger in row["triggers"])
        report = {
            "schema_version": "translation.postprocessing-report.v4", "status": "succeeded",
            "review_mode": review_mode, "total_initial_chunks": len(initial_groups),
            "triggered_chunks": sum(bool(row["triggers"]) for row in plan.chunk_reports),
            "trigger_counts": dict(sorted(trigger_counts.items())), "windows": window_reports,
            "diagnostics": draft_data["diagnostics"], "provider_calls": calls,
            "editorial_generation": "partial_unresolved"
            if any(window["retained_initial_draft"] for window in window_reports) else "completed",
            "semantic_review": "not_run",
        }
        for item in inputs.values():
            verify_evidence(item, self.artifacts, self.checksum)

        def factory(outputs):
            return StageManifestDTO(
                "bilingual_postprocessing", asset_id, inputs, outputs, identity, self.clock.now_utc(),
                {"provider_calls": calls, "checkpoint_reuse_count": reused},
            ).to_dict()

        try:
            self.artifacts.publish_json_bundle(
                {paths["final_bilingual_draft"]: draft_data, paths["report"]: report}, final_manifest, factory,
                output_names={path: key for key, path in paths.items()}, overwrite=overwrite,
            )
        except Exception as error:
            raise TranslationPublicationError("postprocessing publication failed") from error
        return PostprocessingRunResult(
            "succeeded", paths["final_bilingual_draft"], paths["report"], final_manifest,
            len(cues), len(diagnostics), calls, reused,
        )

    def _load_ledger(self, key):
        if not self.checkpoints.exists(key):
            return {
                "schema_version": _LEDGER_SCHEMA, "key": key, "judge_attempt": None, "refiner_attempts": [],
            }
        try:
            state = dict(self.checkpoints.read(key))
            if (set(state) != {"schema_version", "key", "judge_attempt", "refiner_attempts"}
                    or state["schema_version"] != _LEDGER_SCHEMA or state["key"] != key
                    or not isinstance(state["refiner_attempts"], list)
                    or len(state["refiner_attempts"]) > _REFINER_MAX_ATTEMPTS
                    or state["judge_attempt"] is None and state["refiner_attempts"]):
                raise ValueError("invalid persistent request ledger")
        except Exception as error:
            raise TranslationCheckpointError("postprocessing request ledger invalid") from error
        return state

    def _judge(self, state, window, groups, alignment, chunks, glossary):
        payload = build_judge_payload(window, groups, alignment, chunks, glossary)
        record = state["judge_attempt"]
        if record is not None:
            _validate_request_record(record, {"request", "response", "decision", "error"}, payload, "Judge")
            if record["response"] is None:
                if record["decision"] is not None or record["error"] not in _NO_RESPONSE_ERRORS:
                    raise TranslationCheckpointError("Judge interrupted request record invalid")
                return None, record["error"] or "interrupted_request"
            decision, error = _evaluate_judge(record["response"], window, groups)
            expected = decision.to_dict() if decision is not None else None
            try:
                matches = canonical_json_bytes(record["decision"]) == canonical_json_bytes(expected)
            except ValueError as invalid:
                raise TranslationCheckpointError("invalid persisted Judge decision") from invalid
            if not matches or record["error"] != error:
                raise TranslationCheckpointError("Judge decision/error history differs")
            return decision, error

        record = {"request": payload, "response": None, "decision": None, "error": None}
        state["judge_attempt"] = record
        call = ProviderCall(judge_prompt(window.permissions), RevisionRequest(payload), judge_schema(window.permissions), 1)
        self._request(state, record, call, "Judge")
        decision, error = (
            _evaluate_judge(record["response"], window, groups)
            if record["response"] is not None else (None, record["error"])
        )
        record["decision"] = decision.to_dict() if decision is not None else None
        record["error"] = error
        self._save(state)
        return decision, error

    def _refine(self, state, window, decision, mode, groups, alignment, chunks, glossary):
        attempts, errors = state["refiner_attempts"], []
        for number, record in enumerate(attempts, 1):
            payload = build_refiner_payload(window, decision, groups, alignment, chunks, glossary, errors)
            _validate_request_record(record, {"request", "response", "accepted", "error"}, payload, "Refiner")
            if not isinstance(record["accepted"], bool):
                raise TranslationCheckpointError("Refiner acceptance must be boolean")
            if record["response"] is None:
                if record["accepted"] or record["error"] not in _NO_RESPONSE_ERRORS:
                    raise TranslationCheckpointError("Refiner interrupted request record invalid")
                errors.append(record["error"] or "interrupted_request")
                continue
            proposal, error = _evaluate_refiner(record["response"], window, decision, groups, alignment, chunks)
            if record["accepted"] != (proposal is not None) or record["error"] != error:
                raise TranslationCheckpointError("Refiner acceptance/error history differs")
            if proposal is not None:
                if number != len(attempts):
                    raise TranslationCheckpointError("requests after accepted refinement are invalid")
                return proposal, errors
            errors.append(error)

        while len(attempts) < _REFINER_MAX_ATTEMPTS:
            payload = build_refiner_payload(window, decision, groups, alignment, chunks, glossary, errors)
            record = {"request": payload, "response": None, "accepted": False, "error": None}
            attempts.append(record)
            call = ProviderCall(
                refiner_prompt(mode, allow_omit=window.has_omit_permission),
                RevisionRequest(payload), refiner_schema(mode), 1,
            )
            self._request(state, record, call, "Refiner")
            proposal, error = (
                _evaluate_refiner(record["response"], window, decision, groups, alignment, chunks)
                if record["response"] is not None else (None, record["error"])
            )
            record["accepted"] = proposal is not None
            record["error"] = error
            self._save(state)
            if proposal is not None:
                return proposal, errors
            errors.append(error)
        return None, errors

    def _request(self, state, record, call, role):
        self._save(state)  # Debit the allowance before a request can reach the provider.
        try:
            response = self.provider.translate(call)
        except ProviderError as error:
            if error.code == "malformed_response":
                record["error"] = "malformed_response"
                return
            record["error"] = "provider_failed"
            self._save(state)
            raise TranslationProviderFailure(f"{role} provider failed ({error.code}); request allowance retained") from error
        except Exception as error:
            record["error"] = "provider_failed"
            self._save(state)
            raise TranslationProviderFailure(f"{role} provider failed; request allowance retained") from error
        if not isinstance(response, ProviderResponse) or response.status != ProviderStatus.COMPLETED:
            record["error"] = "provider_noncompleted"
            self._save(state)
            raise TranslationProviderFailure(f"{role} provider did not complete; request allowance retained")
        try:
            record["response"] = json.loads(canonical_json_bytes(response.output))
        except ValueError:
            record["error"] = "malformed_response"

    @staticmethod
    def _diagnostics(groups, alignment, chunks):
        return tuple({
            "severity": "warning", "code": code, "cue_id": f"c{i}",
            "word_ids": list(row["group"].word_ids), "start_ms": row["start_ms"],
            "base_end_ms": row["base_end_ms"], "final_end_ms": row["final_end_ms"],
        } for i, row in enumerate(trial(groups, alignment, chunks.media, chunks.policy), 1) for code in row["issues"])

    def _save(self, state):
        try:
            self.checkpoints.write(state["key"], state, overwrite=True)
        except Exception as error:
            raise TranslationCheckpointError("request allowance could not be persisted") from error
