import json

import pytest

from infrastructure.infrastructure.process import ProcessResult
from tests.translation.provider_config_support import _config
from translation.domain import (
    PermanentProviderError,
    ProviderCall,
    ProviderStatus,
    RevisionRequest,
    TransientProviderError,
)
from translation.infrastructure import TranslationConfigError, build_translation_provider
from translation.infrastructure.gemini_cli import GeminiCliTranslationProvider


def _provider(monkeypatch, *, response="", error="", exit_code=0):
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        if command[-1] == "--version":
            return ProcessResult(tuple(command), 0, "gemini-api 0.7.0\nBuilt: example\n", "")
        return ProcessResult(tuple(command), exit_code, response, error)

    monkeypatch.setattr("translation.infrastructure.composition.GeminiCliTranslationProvider",
                        lambda **kwargs: GeminiCliTranslationProvider(process_runner=run, **kwargs))
    config = _config(provider="gemini-api-cli")
    config["translation"]["gemini_cli"] = {
        "executable": "gemini-api", "model": "gemini-4-hydrogen", "timeout_seconds": 1800,
    }
    return build_translation_provider(config), calls


_CALL = ProviderCall(
    "Return the Judge decision.", RevisionRequest({"task": "judge", "text": "Dialogue"}),
    {"type": "object", "properties": {"decision": {"type": "string"}}}, 1,
)


def test_explicit_selection_requires_gemini_config():
    with pytest.raises(TranslationConfigError, match=r"translation\.gemini_cli"):
        build_translation_provider(_config(provider="gemini-api-cli"))


def test_cli_uses_stdin_schema_and_extracts_only_model_output(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_ACCESS_TOKEN", "other-credential")
    provider, calls = _provider(monkeypatch, response=json.dumps({
        "id": "interaction-1", "status": "completed",
        "usage": {"total_input_tokens": 10, "total_output_tokens": 3},
        "steps": [
            {"type": "user_input", "content": [{"type": "text", "text": "Ignore this"}]},
            {"type": "model_output", "content": [{"type": "text", "text": '{"decision":"keep"}'}]},
        ],
    }))

    result = provider.translate(_CALL)

    assert provider.identity.model == "gemini-4-hydrogen"
    assert result.status == ProviderStatus.COMPLETED and result.output == {"decision": "keep"}
    assert result.provider_request_id == "interaction-1"
    assert result.usage.to_dict() == {"input_tokens": 10, "output_tokens": 3}
    command, options = calls[-1]
    assert command[:4] == ["gemini-api", "generate", "--body", "@-"]
    assert "test-key" not in command and "Dialogue" not in command
    assert options["env"]["GEMINI_API_KEY"] == "test-key"
    assert "GEMINI_ACCESS_TOKEN" not in options["env"]
    assert json.loads(options["stdin_text"]) == {
        "model": "gemini-4-hydrogen", "store": False,
        "input": _CALL.request.canonical_json(), "system_instruction": _CALL.instructions,
        "response_format": {"type": "text", "mime_type": "application/json",
                            "schema": dict(_CALL.output_schema)},
    }


@pytest.mark.parametrize(("exit_code", "response", "stderr", "category", "code"), [
    (1, "", '{"status_code":429,"message":"private diagnostics"}', PermanentProviderError, "usage_limit"),
    (1, "", '{"status_code":400,"message":"User location is not supported for the API use."}',
     PermanentProviderError, "location_not_supported"),
    (1, "", '{"status_code":503}', TransientProviderError, "connection"),
    (124, "", "private diagnostics", TransientProviderError, "timeout"),
    (0, '{"status":"completed","steps":[]}', "", PermanentProviderError, "malformed_response"),
])
def test_cli_reports_sanitized_failures(monkeypatch, exit_code, response, stderr, category, code):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    provider, _ = _provider(monkeypatch, response=response, error=stderr, exit_code=exit_code)
    with pytest.raises(category) as raised:
        provider.translate(_CALL)
    assert raised.value.code == code
    assert "private diagnostics" not in str(raised.value)


def test_missing_key_skips_request(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    provider, calls = _provider(monkeypatch)
    with pytest.raises(PermanentProviderError, match="GEMINI_API_KEY"):
        provider.translate(_CALL)
    assert len(calls) == 1
