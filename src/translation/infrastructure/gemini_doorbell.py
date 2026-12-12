"""Adapter for Gemini's desktop client through the Doorbell CLI."""

from __future__ import annotations

from collections.abc import Callable
import json
import re
from tempfile import NamedTemporaryFile

from infrastructure.infrastructure.process import ProcessResult, run_process
from translation.domain import (
    PermanentProviderError, ProviderCall, ProviderIdentity, ProviderResponse,
    ProviderStatus, canonical_json_bytes,
)


def _envelope(result: ProcessResult) -> dict:
    if result.returncode == 124:
        return {"error": {"code": "timeout"}}
    try:
        value = json.loads(result.stdout)
    except (ValueError, TypeError):
        value = None
    if not isinstance(value, dict):
        raise PermanentProviderError("Doorbell did not return a JSON envelope", code="cli_failed")
    return value


class GeminiDoorbellTranslationProvider:
    def __init__(
        self, *, executable: str, model: str, thinking: str, timeout_seconds: float,
        process_runner: Callable[..., ProcessResult] = run_process,
    ) -> None:
        self._executable = executable
        self._model = model
        self._thinking = thinking
        self._timeout = timeout_seconds
        self._run = process_runner
        result = self._run([executable, "--version"], timeout=10)
        version = re.fullmatch(r"gemini-doorbell (\d+)\.(\d+)\.(\d+)\s*", result.stdout) if result.ok else None
        if version is None or tuple(map(int, version.groups())) < (0, 1, 3):
            raise PermanentProviderError("Gemini Doorbell 0.1.3 or newer is required", code="configuration")
        self.identity = ProviderIdentity("gemini-doorbell", f"gemini-4-{model}", {
            "adapter_protocol": "translation.gemini-doorbell.v1",
            "cli_version": version[0].strip(),
            "thinking": thinking,
            "response_schema_validation": "doorbell",
        })

    def translate(self, call: ProviderCall) -> ProviderResponse:
        prompt = f"{call.instructions}\n\n{call.request.canonical_json()}"
        with NamedTemporaryFile(suffix=".json") as schema:
            schema.write(canonical_json_bytes(call.output_schema))
            schema.flush()
            command = [
                self._executable, "--no-config", "--json", "--response-schema", schema.name,
                "--expect-model", self._model, "--expect-thinking", self._thinking,
                "--timeout", str(self._timeout),
            ]
            result = self._run(command, stdin_text=prompt, timeout=self._timeout + 10)
            value = _envelope(result)
            error = value.get("error")
            if not result.ok and isinstance(error, dict) and error.get("code") == "timeout":
                token = error.get("resume_token")
                if isinstance(token, str) and token:
                    result = self._run(
                        [*command, "--resume", token], stdin_text="", timeout=self._timeout + 10,
                    )
                    value = _envelope(result)
                    error = value.get("error")

        if not result.ok:
            upstream_code = error.get("code") if isinstance(error, dict) else None
            if upstream_code in ("invalid_response_json", "response_schema_mismatch"):
                raise PermanentProviderError("Doorbell rejected the structured reply", code="malformed_response")
            if upstream_code == "timeout":
                raise PermanentProviderError("Doorbell could not confirm the original reply", code="timeout")
            code = upstream_code if upstream_code in (
                "model_mismatch", "thinking_mismatch", "automatic_model_selection", "request_in_progress",
                "client_profile_unavailable", "client_rejected_request", "local_access_denied",
                "prompt_too_large", "response_contract_mismatch",
            ) else "cli_failed"
            raise PermanentProviderError("Gemini Doorbell request failed", code=code)
        if value.get("model") != self._model or value.get("thinking") != self._thinking:
            raise PermanentProviderError("Doorbell returned different model settings", code="model_mismatch")
        if not isinstance(value.get("data"), dict):
            raise PermanentProviderError("Doorbell omitted the validated object", code="malformed_response")
        return ProviderResponse(ProviderStatus.COMPLETED, value["data"], 1)
