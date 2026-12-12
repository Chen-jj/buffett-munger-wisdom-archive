"""Google Gemini API CLI adapter for the shared translation request contract."""

from __future__ import annotations

from collections.abc import Callable
import json
import os
import re

from infrastructure.infrastructure.process import ProcessResult, run_process
from translation.domain import (
    PermanentProviderError,
    ProviderCall,
    ProviderIdentity,
    ProviderResponse,
    ProviderStatus,
    ProviderUsage,
    TransientProviderError,
    canonical_json_bytes,
)


GEMINI_MODEL = "gemini-4-hydrogen"
_API_KEY_ENV = "GEMINI_API_KEY"
_API_REVISION = "2026-05-20"


def _cli_error(result: ProcessResult) -> Exception:
    if result.returncode == 124:
        return TransientProviderError("Gemini API CLI request timed out", code="timeout")
    if result.returncode == 127:
        return PermanentProviderError("Gemini API CLI executable was not found", code="configuration")
    try:
        diagnostic = json.loads(result.stderr)
    except (json.JSONDecodeError, UnicodeDecodeError):
        diagnostic = None
    if not isinstance(diagnostic, dict):
        diagnostic = {}
    status = diagnostic.get("status_code")
    error_type = diagnostic.get("error_type")
    if status == 400 and diagnostic.get("message") == "User location is not supported for the API use.":
        return PermanentProviderError(
            "Gemini API does not support the request location", code="location_not_supported"
        )
    if error_type == "billing_disabled":
        return PermanentProviderError("Gemini API project billing is disabled", code="billing_disabled")
    if result.returncode == 3 or status in (401, 403) or error_type == "authentication_error":
        return PermanentProviderError("Gemini API key was rejected", code="authentication")
    if status == 429:
        return PermanentProviderError("Gemini API project usage limit reached", code="usage_limit")
    if status == 404:
        return PermanentProviderError("Gemini API model is unavailable", code="model_unavailable")
    if error_type == "connection_error" or status == 408 or (type(status) is int and 500 <= status <= 599):
        return TransientProviderError("Gemini API is temporarily unavailable", code="connection")
    code = "configuration" if result.returncode == 2 or status == 400 else "cli_failed"
    return PermanentProviderError("Gemini API CLI request failed", code=code)


def _response(stdout: str) -> ProviderResponse:
    try:
        interaction = json.loads(stdout)
        status = interaction["status"]
        request_id = interaction.get("id") or None
        usage_data = interaction.get("usage") or {}
        input_tokens = usage_data.get("total_input_tokens")
        output_tokens = usage_data.get("total_output_tokens")
        usage = None
        if input_tokens is not None and output_tokens is not None:
            usage = ProviderUsage(input_tokens, output_tokens)
        if status in ("incomplete", "budget_exceeded", "requires_continuation"):
            return ProviderResponse(ProviderStatus.INCOMPLETE, None, 1, usage, request_id)
        if status != "completed":
            raise ValueError("unexpected interaction status")
        output = json.loads("".join(
            part["text"]
            for step in interaction["steps"] if step["type"] == "model_output"
            for part in step["content"] if part["type"] == "text"
        ))
        if not isinstance(output, dict):
            raise ValueError("structured output must be an object")
        return ProviderResponse(ProviderStatus.COMPLETED, output, 1, usage, request_id)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise PermanentProviderError(
            "Gemini API CLI returned an invalid interaction or JSON result",
            code="malformed_response",
        ) from None


class GeminiCliTranslationProvider:
    def __init__(
        self,
        *,
        executable: str,
        model: str,
        timeout_seconds: float,
        process_runner: Callable[..., ProcessResult] = run_process,
    ) -> None:
        self._executable = executable
        self._timeout_seconds = timeout_seconds
        self._process_runner = process_runner
        result = process_runner([executable, "--version"], timeout=10)
        version = result.stdout.partition("\n")[0] if result.ok else ""
        if not re.fullmatch(r"gemini-api [0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?", version):
            raise PermanentProviderError(
                "Gemini API CLI is missing or could not report its version", code="configuration"
            )
        self.identity = ProviderIdentity(
            provider="gemini-api-cli",
            model=model,
            generation_parameters={
                "adapter_protocol": "translation.gemini-api-cli.v1",
                "gemini_cli_version": version,
                "api_revision": _API_REVISION,
                "structured_output": True,
                "store": False,
            },
        )

    def translate(self, call: ProviderCall) -> ProviderResponse:
        environment = dict(os.environ)
        if not environment.get(_API_KEY_ENV, "").strip():
            raise PermanentProviderError("Set GEMINI_API_KEY for Gemini API CLI", code="authentication")
        environment.pop("GEMINI_ACCESS_TOKEN", None)
        environment.pop("GEMINI_USER_PROJECT", None)
        body = {
            "model": self.identity.model,
            "system_instruction": call.instructions,
            "input": call.request.canonical_json(),
            "response_format": {
                "type": "text", "mime_type": "application/json", "schema": call.output_schema,
            },
            "store": False,
        }
        result = self._process_runner(
            [self._executable, "generate", "--body", "@-", "--no-interactive", "--no-keyring",
             "--stream=false", "--auto-continue=false", "--no-retries", "--agent-mode",
             "--output-format", "json", "--api-version", "v1beta", "--api-revision", _API_REVISION,
             "--server-url", "https://generativelanguage.googleapis.com"],
            stdin_text=canonical_json_bytes(body).decode("utf-8"),
            env=environment,
            timeout=self._timeout_seconds,
        )
        if not result.ok:
            raise _cli_error(result)
        return _response(result.stdout)
