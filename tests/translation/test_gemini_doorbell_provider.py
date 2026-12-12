import json
from pathlib import Path

import pytest

from infrastructure.infrastructure.process import ProcessResult
from tests.translation.provider_config_support import _config
from translation.domain import PermanentProviderError, ProviderCall, RevisionRequest
from translation.infrastructure import build_translation_provider
from translation.infrastructure.gemini_doorbell import GeminiDoorbellTranslationProvider


_CALL = ProviderCall("Evaluate the subtitle.", RevisionRequest({"task": "judge", "text": "Dialogue"}),
                     {"type": "object"}, 1)


def _build(monkeypatch, replies):
    calls = []
    replies = iter(replies)

    def run(command, **kwargs):
        if command[-1] == "--version":
            return ProcessResult(tuple(command), 0, "gemini-doorbell 0.1.3\n", "")
        schema = Path(command[command.index("--response-schema") + 1])
        assert json.loads(schema.read_text()) == {"type": "object"}
        calls.append((command, kwargs["stdin_text"]))
        code, response = next(replies)
        return ProcessResult(tuple(command), code, json.dumps(response), "")

    monkeypatch.setattr("translation.infrastructure.composition.GeminiDoorbellTranslationProvider",
                        lambda **kwargs: GeminiDoorbellTranslationProvider(process_runner=run, **kwargs))
    config = _config(provider="gemini-doorbell")
    config["translation"]["gemini_doorbell"] = {
        "executable": "gemini-doorbell", "model": "hydrogen", "thinking": "medium", "timeout_seconds": 120,
    }
    return build_translation_provider(config), calls


def test_timeout_uses_the_original_token_and_never_resends_the_prompt(monkeypatch):
    provider, calls = _build(monkeypatch, [
        (1, {"error": {"code": "timeout", "resume_token": "local-token"}}),
        (0, {"data": {"decision": "keep"}, "response": "unparsed text",
             "model": "hydrogen", "thinking": "medium"}),
    ])

    assert provider.translate(_CALL).output == {"decision": "keep"}
    assert provider.identity.provider == "gemini-doorbell"
    first, resumed = calls
    assert first[1] == f"{_CALL.instructions}\n\n{_CALL.request.canonical_json()}"
    assert resumed == ([*first[0], "--resume", "local-token"], "")
    assert not Path(first[0][first[0].index("--response-schema") + 1]).exists()


@pytest.mark.parametrize(("status", "reply", "expected"), [
    (1, {"error": {"code": "invalid_response_json", "resume_token": "local-token"}}, "malformed_response"),
    (1, {"error": {"code": "timeout"}}, "timeout"),
    (0, {"data": {}, "model": "neon", "thinking": "medium"}, "model_mismatch"),
])
def test_doorbell_failure_does_not_reissue_a_model_request(monkeypatch, status, reply, expected):
    provider, calls = _build(monkeypatch, [(status, reply)])
    with pytest.raises(PermanentProviderError) as error:
        provider.translate(_CALL)
    assert error.value.code == expected
    assert "local-token" not in str(error.value)
    assert len(calls) == 1
