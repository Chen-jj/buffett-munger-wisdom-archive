"""Local offline Parakeet-TDT-0.6B-v2 secondary ASR arbiter powered by sherpa-onnx int8 ONNX (ADR-0044)."""

from __future__ import annotations

from hashlib import file_digest, sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
from typing import Any, Mapping
import wave

from transcription.domain.arbiter import ArbiterDecodeResult, ArbiterToken, FusionArbiterConfig
from transcription.domain.audio_asr import ProviderIdentity, VadRegion, build_asr_inference_windows


_REQUIRED_FILES = (
    "encoder.int8.onnx",
    "decoder.int8.onnx",
    "joiner.int8.onnx",
    "tokens.txt",
)

# Verified SHA-256 digests for csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8
PARAKEET_V2_INT8_SHA256: Mapping[str, str] = {
    "encoder.int8.onnx": "92a10bd9c23936ea0566c29f963bc57c2a5df4261b6a8921c39abea66557ca8b",
    "decoder.int8.onnx": "4d097bae3bac5c96018d5293ba39f1b657296102b142affda40378f38b020f41",
    "joiner.int8.onnx": "77a29f3e5ac7d37074e0af465391b80f314015d5b97f0f90c6c7767f1d56f428",
    "tokens.txt": "ec182b70dd42113aff6c5372c75cac58c952443eb22322f57bbd7f53977d497d",
}


def resolve_default_parakeet_model_dir() -> Path:
    env_dir = os.environ.get("PARAKEET_MODEL_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    # Walk upward from this file to locate repo cache/models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "cache" / "models" / "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"
        if candidate.is_dir():
            return candidate
    return here.parents[3] / "cache" / "models" / "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"


def reconstruct_word_tokens(
    subword_tokens: list[str],
    timestamps_sec: list[float],
    *,
    window_start_ms: int,
    window_end_ms: int,
) -> tuple[ArbiterToken, ...]:
    """Reconstruct word-level tokens and monotonic source-timeline timestamps from sherpa-onnx subwords."""
    if not subword_tokens:
        return ()
    word_groups: list[tuple[str, float, float]] = []
    current_text = ""
    current_start: float | None = None
    current_end: float = 0.0

    pending_space = False
    for idx, piece in enumerate(subword_tokens):
        ts = float(timestamps_sec[idx]) if idx < len(timestamps_sec) else current_end
        next_ts = float(timestamps_sec[idx + 1]) if idx + 1 < len(timestamps_sec) else ts + 0.08
        starts_new = pending_space or piece.startswith((" ", "\u2581")) or not current_text
        stripped = piece.lstrip(" \u2581")
        if not stripped:
            pending_space = True
            continue
        pending_space = False
        # Also split if a currency symbol starts after an alphanumeric word (e.g. "than" + "$150")
        if (
            not starts_new
            and current_text
            and stripped[0] in ("$", "£", "€")
            and current_text[-1].isalnum()
        ):
            starts_new = True
        # Attach standalone trailing punctuation to current word instead of creating an orphan punctuation token
        if starts_new and current_text and all(not ch.isalnum() and ch not in ("$", "£", "€") for ch in stripped):
            current_text += stripped
            current_end = max(current_end, next_ts)
            continue
        if starts_new and current_text:
            word_groups.append((current_text, current_start or 0.0, max(current_end, ts)))
            current_text = stripped
            current_start = ts
            current_end = max(ts + 0.04, next_ts)
        else:
            if not current_text:
                current_start = ts
            current_text += stripped
            current_end = max(current_end, ts + 0.04, next_ts)
    if current_text:
        word_groups.append((current_text, current_start or 0.0, max(current_end, (current_start or 0.0) + 0.04)))

    result: list[ArbiterToken] = []
    previous_end = window_start_ms
    for idx, (text, s_sec, e_sec) in enumerate(word_groups):
        if not any(ch.isalnum() for ch in text):
            continue
        start_ms = window_start_ms + max(0, round(s_sec * 1000))
        end_ms = window_start_ms + max(1, round(e_sec * 1000))
        if start_ms < previous_end:
            start_ms = previous_end
        max_end = max(start_ms + 1, window_end_ms - max(0, len(word_groups) - idx - 1))
        end_ms = min(max_end, max(start_ms + 1, end_ms))
        if end_ms > window_end_ms:
            end_ms = window_end_ms
        if start_ms >= end_ms:
            continue
        result.append(ArbiterToken(text=text, start_ms=start_ms, end_ms=end_ms))
        previous_end = end_ms
    return tuple(result)


class ParakeetTdtArbiter:
    """Offline CPU int8 Parakeet-TDT-0.6B-v2 secondary ASR arbiter with SHA-256 verification and disk cache."""

    def __init__(
        self,
        config: FusionArbiterConfig | None = None,
        *,
        cache_dir: str | Path | None = None,
        verify_known_sha256: bool = True,
    ) -> None:
        self.config = config or FusionArbiterConfig()
        self.model_dir = (
            Path(self.config.model_dir).resolve()
            if self.config.model_dir
            else resolve_default_parakeet_model_dir()
        )
        self.cache_dir = Path(cache_dir).resolve() if cache_dir is not None else None
        self.verify_known_sha256 = verify_known_sha256
        self._recognizer: Any | None = None
        self._model_digests: dict[str, str] | None = None
        self._memory_cache: dict[str, ArbiterDecodeResult] = {}
        self._identity: ProviderIdentity | None = None

    def _compute_digests(self) -> dict[str, str]:
        if self._model_digests is not None:
            return dict(self._model_digests)
        digests: dict[str, str] = {}
        for filename in _REQUIRED_FILES:
            path = self.model_dir / filename
            if not path.is_file():
                raise FileNotFoundError(
                    f"Parakeet-TDT-0.6B-v2 model file missing: {path}"
                )
            with path.open("rb") as stream:
                digest = file_digest(stream, "sha256").hexdigest()
            expected = PARAKEET_V2_INT8_SHA256.get(filename)
            if self.verify_known_sha256 and expected is not None and digest != expected:
                raise ValueError(
                    f"Parakeet model SHA-256 mismatch for {filename}: expected {expected}, got {digest}"
                )
            digests[filename] = digest
        self._model_digests = digests
        return dict(digests)

    @property
    def model_fingerprint(self) -> str:
        digests = self._compute_digests()
        payload = json.dumps(digests, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return sha256(payload).hexdigest()[:16]

    @property
    def identity(self) -> ProviderIdentity:
        if self._identity is None:
            try:
                sherpa_ver = version("sherpa-onnx")
            except Exception:
                sherpa_ver = "unknown"
            self._identity = ProviderIdentity(
                name=f"sherpa-onnx:{self.config.model_id}",
                version=f"{sherpa_ver}:{self.model_fingerprint}",
            )
        return self._identity

    def _load_recognizer(self) -> Any:
        if self._recognizer is not None:
            return self._recognizer
        self._compute_digests()
        import sherpa_onnx

        self._recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=str(self.model_dir / "encoder.int8.onnx"),
            decoder=str(self.model_dir / "decoder.int8.onnx"),
            joiner=str(self.model_dir / "joiner.int8.onnx"),
            tokens=str(self.model_dir / "tokens.txt"),
            num_threads=self.config.num_threads,
            provider="cpu",
            model_type="nemo_transducer",
        )
        return self._recognizer

    def _window_cache_key(self, audio_sha256: str, start_ms: int, end_ms: int) -> str:
        raw = f"tokv2:{audio_sha256}:{start_ms}:{end_ms}:{self.config.model_id}:{self.model_fingerprint}"
        return sha256(raw.encode("utf-8")).hexdigest()

    def _read_disk_cache(self, key: str) -> ArbiterDecodeResult | None:
        if self.cache_dir is None:
            return None
        path = self.cache_dir / f"{key}.json"
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            tokens = tuple(
                ArbiterToken(item["text"], item["start_ms"], item["end_ms"])
                for item in data.get("tokens", ())
            )
            return ArbiterDecodeResult(text=str(data.get("text") or ""), tokens=tokens, cache_hit=True)
        except Exception:
            return None

    def _write_disk_cache(self, key: str, result: ArbiterDecodeResult) -> None:
        if self.cache_dir is None:
            return
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            path = self.cache_dir / f"{key}.json"
            payload = {
                "text": result.text,
                "tokens": [
                    {"text": t.text, "start_ms": t.start_ms, "end_ms": t.end_ms}
                    for t in result.tokens
                ],
            }
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    @staticmethod
    def _read_pcm_float32(audio_path: str, start_ms: int, end_ms: int) -> Any:
        import numpy as np

        with wave.open(audio_path, "rb") as source:
            if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, 16000):
                raise ValueError("Parakeet arbiter requires canonical mono 16 kHz signed PCM WAV audio")
            total = source.getnframes()
            f0 = max(0, min(total, start_ms * 16))
            f1 = max(f0, min(total, end_ms * 16))
            if f1 <= f0:
                return np.zeros(0, dtype=np.float32)
            source.setpos(f0)
            raw = source.readframes(f1 - f0)
        return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0

    def transcribe_window(
        self,
        audio_path: str,
        start_ms: int,
        end_ms: int,
        *,
        audio_sha256: str,
    ) -> ArbiterDecodeResult:
        if end_ms <= start_ms:
            return ArbiterDecodeResult(text="", tokens=(), cache_hit=False)
        key = self._window_cache_key(audio_sha256, start_ms, end_ms)
        if key in self._memory_cache:
            cached = self._memory_cache[key]
            return ArbiterDecodeResult(text=cached.text, tokens=cached.tokens, cache_hit=True)
        disk_cached = self._read_disk_cache(key)
        if disk_cached is not None:
            self._memory_cache[key] = disk_cached
            return disk_cached

        # FastConformer-TDT self-attention is quadratic in frame length: chunk any >20s window
        # into bounded <=20s slices so memory stays O(1) and long unaligned gaps never OOM.
        max_chunk_ms = 20_000
        if end_ms - start_ms > max_chunk_ms:
            all_tokens: list[ArbiterToken] = []
            all_texts: list[str] = []
            previous_end = start_ms
            for sub_start in range(start_ms, end_ms, max_chunk_ms):
                sub_end = min(end_ms, sub_start + max_chunk_ms)
                sub_res = self.transcribe_window(
                    audio_path, sub_start, sub_end, audio_sha256=audio_sha256
                )
                if sub_res.text:
                    all_texts.append(sub_res.text)
                for token in sub_res.tokens:
                    s = max(previous_end, token.start_ms)
                    e = max(s + 1, min(end_ms, token.end_ms))
                    if s >= e:
                        continue
                    all_tokens.append(ArbiterToken(text=token.text, start_ms=s, end_ms=e))
                    previous_end = e
            result = ArbiterDecodeResult(
                text=" ".join(all_texts).strip(),
                tokens=tuple(all_tokens),
                cache_hit=False,
            )
            self._memory_cache[key] = result
            self._write_disk_cache(key, result)
            return result

        samples = self._read_pcm_float32(audio_path, start_ms, end_ms)
        if len(samples) < 320:
            return ArbiterDecodeResult(text="", tokens=(), cache_hit=False)
        recognizer = self._load_recognizer()
        stream = recognizer.create_stream()
        stream.accept_waveform(16000, samples)
        recognizer.decode_stream(stream)
        res = stream.result
        tokens = reconstruct_word_tokens(
            list(res.tokens),
            list(res.timestamps),
            window_start_ms=start_ms,
            window_end_ms=end_ms,
        )
        result = ArbiterDecodeResult(text=res.text.strip(), tokens=tokens, cache_hit=False)
        self._memory_cache[key] = result
        self._write_disk_cache(key, result)
        return result

    def transcribe_full(
        self,
        audio_path: str,
        *,
        audio_sha256: str,
        duration_ms: int,
        vad_regions: tuple[VadRegion, ...] = (),
    ) -> tuple[ArbiterToken, ...]:
        """Decode full audio in natural-pause non-overlapping chunks (10-20s) for CPU speed and bounded memory."""
        if vad_regions:
            windows = build_asr_inference_windows(
                vad_regions,
                duration_ms=duration_ms,
                padding_ms=200,
                target_min_ms=10_000,
                target_max_ms=18_000,
                hard_max_ms=20_000,
            )
            bounds = tuple((w.start_ms, w.end_ms) for w in windows)
        else:
            step = 18_000
            bounds = tuple(
                (start, min(duration_ms, start + step))
                for start in range(0, duration_ms, step)
                if start < duration_ms
            )

        all_tokens: list[ArbiterToken] = []
        previous_end = 0
        for start_ms, end_ms in bounds:
            decoded = self.transcribe_window(
                audio_path, start_ms, end_ms, audio_sha256=audio_sha256
            )
            for token in decoded.tokens:
                s = max(previous_end, token.start_ms)
                e = max(s + 1, min(duration_ms, token.end_ms))
                if s >= e:
                    continue
                all_tokens.append(ArbiterToken(text=token.text, start_ms=s, end_ms=e))
                previous_end = e
        return tuple(all_tokens)
