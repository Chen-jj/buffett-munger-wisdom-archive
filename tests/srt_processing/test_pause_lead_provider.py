"""Offline Codex invocation contract, with no executable or login required."""

import json
from pathlib import Path

import pytest

from infrastructure.infrastructure.process import ProcessResult
from srt_processing.infrastructure import pause_lead


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setattr(pause_lead.shutil, "which", lambda name: "/bin/codex")
    monkeypatch.setenv("OPENAI_API_KEY", "excluded")
    return pause_lead.CodexPauseLeadPreprocessor()


def test_batch_uses_chatgpt_stdin_and_strict_index_only_schema(provider, monkeypatch):
    batch = ({"id": "s1", "indexed_sentence": "[0] We [PAUSE 3.00s] [1] left."},)
    output = '{"decisions":[{"id":"s1","action":"keep","prefix_word_count":0,"reason":"complete"}]}'
    calls = []

    def run(command, **options):
        calls.append(command[1])
        assert "OPENAI_API_KEY" not in options["env"]
        if command[1:] == ("login", "status"):
            return ProcessResult(command, 0, "", "Logged in using ChatGPT\n")

        def flag(name):
            return command[command.index(name) + 1]

        assert command[-2:] == ("--json", "-")
        assert {"--ephemeral", "--ignore-user-config", "--skip-git-repo-check"} <= set(command)
        assert flag("--model") == provider.identity["model"] == "gpt-6.3-astra"
        assert provider.identity["provider"] == "codex-cli-chatgpt"
        assert provider.identity["reasoning_effort"] == "medium"
        assert 'model_reasoning_effort="medium"' in command
        assert 'forced_login_method="chatgpt"' in command
        assert flag("--sandbox") == "read-only"
        assert Path(flag("--cd")) == options["cwd"]
        assert not list(options["cwd"].iterdir())
        assert json.loads(options["stdin_text"].splitlines()[-1]) == list(batch)
        schema = json.loads(Path(flag("--output-schema")).read_text())
        item = schema["properties"]["decisions"]["items"]
        assert schema["required"] == ["decisions"]
        assert schema["additionalProperties"] is item["additionalProperties"] is False
        fields = item["properties"]
        assert set(item["required"]) == set(fields) == {"id", "action", "prefix_word_count", "reason"}
        assert fields["id"]["enum"] == ["s1"]
        assert set(fields["action"]["enum"]) == {"keep", "trim_start", "omit_prefix", "omit_sentence"}
        assert fields["prefix_word_count"] == {"type": "integer", "enum": [0, 1, 2]}
        Path(flag("--output-last-message")).write_text(output)
        return ProcessResult(command, 0, "event stream", "")

    monkeypatch.setattr(pause_lead, "run_process", run)
    assert provider.decide(batch) == output
    assert calls == ["login", "exec"]


@pytest.mark.parametrize("status", ["Logged in using an API key", "Logged in using ChatGPT\nunknown"])
def test_non_chatgpt_or_ambiguous_login_never_sends_data(provider, monkeypatch, status):
    def run(command, **options):
        assert command[1:] == ("login", "status")
        assert "stdin_text" not in options
        return ProcessResult(command, 0, status, "")

    monkeypatch.setattr(pause_lead, "run_process", run)
    with pytest.raises(RuntimeError, match="ChatGPT login"):
        provider.decide(({"id": "s1"},))


def test_provider_failure_does_not_echo_private_diagnostics(provider, monkeypatch):
    def run(command, **options):
        if command[1] == "login":
            return ProcessResult(command, 0, "Logged in using ChatGPT", "")
        return ProcessResult(command, 124, "", "sensitive detail")

    monkeypatch.setattr(pause_lead, "run_process", run)
    with pytest.raises(RuntimeError, match="exit 124") as failure:
        provider.decide(({"id": "s1"},))
    assert "sensitive" not in str(failure.value)
