"""Strict translation provider configuration and production composition."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import math
from pathlib import Path
from typing import Any

from translation.application import TranslationProvider

from .codex_cli import CodexCliChatGPTTranslationProvider
from .gemini_cli import GEMINI_MODEL, GeminiCliTranslationProvider
from .gemini_doorbell import GeminiDoorbellTranslationProvider
from .openai_responses import OpenAIResponsesTranslationProvider


_CODEX_PROVIDER = "codex-cli-chatgpt"
_OPENAI_PROVIDER = "openai-responses"
_GEMINI_PROVIDER = "gemini-api-cli"
_DOORBELL_PROVIDER = "gemini-doorbell"
_MODEL = "gpt-6.3-astra"
_REASONING_EFFORT = "medium"
_TIMEOUT_SECONDS = 1800
_MAX_OUTPUT_TOKENS = 128_000
_API_KEY_ENV = "OPENAI_API_KEY"


class TranslationConfigError(ValueError):
    """Raised before provider construction when translation config is invalid."""


@dataclass(frozen=True)
class CodexCliTranslationConfig:
    executable: str
    model: str
    reasoning_effort: str
    timeout_seconds: float


@dataclass(frozen=True)
class OpenAITranslationConfig:
    api_key_env: str
    model: str
    reasoning_effort: str
    max_output_tokens: int
    timeout_seconds: float


@dataclass(frozen=True)
class GeminiCliTranslationConfig:
    executable: str
    model: str
    timeout_seconds: float


@dataclass(frozen=True)
class GeminiDoorbellTranslationConfig:
    executable: str
    model: str
    thinking: str
    timeout_seconds: float


@dataclass(frozen=True)
class TranslationProviderConfig:
    provider: str
    codex_cli: CodexCliTranslationConfig
    openai: OpenAITranslationConfig
    gemini_cli: GeminiCliTranslationConfig | None = None
    gemini_doorbell: GeminiDoorbellTranslationConfig | None = None


def _exact_mapping(
    value: object,
    *,
    fields: frozenset[str],
    location: str,
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TranslationConfigError(f"{location} must be a mapping")
    if any(not isinstance(key, str) for key in value) or set(value) != fields:
        raise TranslationConfigError(f"{location} has invalid fields")
    return value


def _fixed_string(value: object, *, expected: str, location: str) -> str:
    if value != expected or not isinstance(value, str):
        raise TranslationConfigError(f"{location} must be {expected!r}")
    return value


def _fixed_number(value: object, *, expected: int, location: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value != expected
    ):
        raise TranslationConfigError(f"{location} must be {expected}")
    return float(value)


def _cli_executable(value: object, *, name: str, location: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or any(character.isspace() or character in "'\";|&$`" for character in value)
        or Path(value).name != name
    ):
        raise TranslationConfigError(
            f"{location} must be one {name} name or path"
        )
    return value


def parse_translation_config(config: Mapping[str, Any]) -> TranslationProviderConfig:
    """Validate the complete translation block without reading credentials."""

    if not isinstance(config, Mapping):
        raise TranslationConfigError("config root must be a mapping")
    raw_translation = config.get("translation")
    fields = frozenset({"provider", "codex_cli", "openai"})
    if isinstance(raw_translation, Mapping):
        fields |= {"gemini_cli", "gemini_doorbell"} & raw_translation.keys()
    translation = _exact_mapping(
        raw_translation,
        fields=fields,
        location="translation",
    )
    provider = translation["provider"]
    if not isinstance(provider, str) or provider not in {
        _CODEX_PROVIDER, _OPENAI_PROVIDER, _GEMINI_PROVIDER, _DOORBELL_PROVIDER,
    }:
        raise TranslationConfigError(
            "translation.provider must be 'codex-cli-chatgpt', 'openai-responses', "
            "'gemini-api-cli', or 'gemini-doorbell'"
        )

    codex = _exact_mapping(
        translation["codex_cli"],
        fields=frozenset(
            {"executable", "model", "reasoning_effort", "timeout_seconds"}
        ),
        location="translation.codex_cli",
    )
    openai = _exact_mapping(
        translation["openai"],
        fields=frozenset(
            {
                "api_key_env",
                "model",
                "reasoning_effort",
                "max_output_tokens",
                "timeout_seconds",
            }
        ),
        location="translation.openai",
    )

    codex_config = CodexCliTranslationConfig(
        executable=_cli_executable(
            codex["executable"], name="codex", location="translation.codex_cli.executable"
        ),
        model=_fixed_string(
            codex["model"],
            expected=_MODEL,
            location="translation.codex_cli.model",
        ),
        reasoning_effort=_fixed_string(
            codex["reasoning_effort"],
            expected=_REASONING_EFFORT,
            location="translation.codex_cli.reasoning_effort",
        ),
        timeout_seconds=_fixed_number(
            codex["timeout_seconds"],
            expected=_TIMEOUT_SECONDS,
            location="translation.codex_cli.timeout_seconds",
        ),
    )
    openai_config = OpenAITranslationConfig(
        api_key_env=_fixed_string(
            openai["api_key_env"],
            expected=_API_KEY_ENV,
            location="translation.openai.api_key_env",
        ),
        model=_fixed_string(
            openai["model"],
            expected=_MODEL,
            location="translation.openai.model",
        ),
        reasoning_effort=_fixed_string(
            openai["reasoning_effort"],
            expected=_REASONING_EFFORT,
            location="translation.openai.reasoning_effort",
        ),
        max_output_tokens=int(
            _fixed_number(
                openai["max_output_tokens"],
                expected=_MAX_OUTPUT_TOKENS,
                location="translation.openai.max_output_tokens",
            )
        ),
        timeout_seconds=_fixed_number(
            openai["timeout_seconds"],
            expected=_TIMEOUT_SECONDS,
            location="translation.openai.timeout_seconds",
        ),
    )
    gemini_config = None
    if "gemini_cli" in translation or provider == _GEMINI_PROVIDER:
        gemini = _exact_mapping(
            translation.get("gemini_cli"),
            fields=frozenset({"executable", "model", "timeout_seconds"}),
            location="translation.gemini_cli",
        )
        gemini_config = GeminiCliTranslationConfig(
            executable=_cli_executable(
                gemini["executable"], name="gemini-api", location="translation.gemini_cli.executable"
            ),
            model=_fixed_string(
                gemini["model"], expected=GEMINI_MODEL, location="translation.gemini_cli.model"
            ),
            timeout_seconds=_fixed_number(
                gemini["timeout_seconds"], expected=_TIMEOUT_SECONDS,
                location="translation.gemini_cli.timeout_seconds",
            ),
        )
    doorbell_config = None
    if "gemini_doorbell" in translation or provider == _DOORBELL_PROVIDER:
        location = "translation.gemini_doorbell"
        doorbell = _exact_mapping(
            translation.get("gemini_doorbell"),
            fields=frozenset({"executable", "model", "thinking", "timeout_seconds"}),
            location=location,
        )
        model, thinking, timeout = doorbell["model"], doorbell["thinking"], doorbell["timeout_seconds"]
        if not isinstance(model, str) or model not in ("hydrogen", "neon", "carbon"):
            raise TranslationConfigError(f"{location}.model must be hydrogen, neon or carbon")
        if not isinstance(thinking, str) or thinking not in ("low", "medium", "high", "deep"):
            raise TranslationConfigError(f"{location}.thinking must be low, medium, high or deep")
        if type(timeout) not in (float, int) or not 0 < timeout <= 3600:
            raise TranslationConfigError(f"{location}.timeout_seconds must be in (0, 3600]")
        doorbell_config = GeminiDoorbellTranslationConfig(
            _cli_executable(doorbell["executable"], name="gemini-doorbell", location=f"{location}.executable"),
            model, thinking, float(timeout),
        )
    return TranslationProviderConfig(provider, codex_config, openai_config, gemini_config, doorbell_config)


def build_translation_provider(
    config: Mapping[str, Any],
    *,
    codex_provider_factory: Callable[..., TranslationProvider] = (
        CodexCliChatGPTTranslationProvider
    ),
    openai_provider_factory: Callable[[], TranslationProvider] = (
        OpenAIResponsesTranslationProvider
    ),
) -> TranslationProvider:
    """Construct exactly the explicitly selected production provider."""

    parsed = parse_translation_config(config)
    if parsed.provider == _CODEX_PROVIDER:
        return codex_provider_factory(
            executable=parsed.codex_cli.executable,
            timeout_seconds=parsed.codex_cli.timeout_seconds,
        )
    if parsed.provider == _GEMINI_PROVIDER:
        assert parsed.gemini_cli is not None
        return GeminiCliTranslationProvider(
            executable=parsed.gemini_cli.executable,
            model=parsed.gemini_cli.model,
            timeout_seconds=parsed.gemini_cli.timeout_seconds,
        )
    if parsed.provider == _DOORBELL_PROVIDER:
        doorbell = parsed.gemini_doorbell
        assert doorbell is not None
        return GeminiDoorbellTranslationProvider(
            executable=doorbell.executable, model=doorbell.model,
            thinking=doorbell.thinking, timeout_seconds=doorbell.timeout_seconds,
        )
    return openai_provider_factory()
