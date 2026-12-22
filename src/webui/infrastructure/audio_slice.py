"""Pure standard-library PCM WAV slicing for focused per-item ASR audio playback."""

from __future__ import annotations

import io
from pathlib import Path
import wave


class InvalidAudioSliceError(ValueError):
    """Raised when requested audio slice bounds are malformed."""


class UnsupportedAudioFormatError(ValueError):
    """Raised when source audio cannot be sliced as PCM WAV."""


def extract_wav_slice(
    audio_path: Path,
    *,
    start_ms: int,
    end_ms: int,
    max_duration_ms: int = 120_000,
) -> tuple[bytes, dict[str, int]]:
    """Slice `[start_ms, end_ms]` from a PCM WAV file in O(slice_len) time and memory."""
    if isinstance(start_ms, bool) or isinstance(end_ms, bool):
        raise InvalidAudioSliceError("start_ms and end_ms must be integers")
    if start_ms < 0 or end_ms <= start_ms:
        raise InvalidAudioSliceError("slice requires 0 <= start_ms < end_ms")
    if max_duration_ms <= 0:
        raise InvalidAudioSliceError("max_duration_ms must be positive")

    try:
        with wave.open(str(audio_path), "rb") as src:
            nchannels = src.getnchannels()
            sampwidth = src.getsampwidth()
            framerate = src.getframerate()
            nframes = src.getnframes()
            if framerate <= 0 or nframes <= 0 or nchannels <= 0 or sampwidth <= 0:
                raise UnsupportedAudioFormatError("invalid WAV parameters")

            total_ms = max(1, round((nframes * 1000) / framerate))
            clamped_start = max(0, min(start_ms, max(0, total_ms - 1)))
            clamped_end = max(clamped_start + 1, min(end_ms, total_ms))
            if clamped_end - clamped_start > max_duration_ms:
                clamped_end = min(total_ms, clamped_start + max_duration_ms)

            start_frame = min(nframes - 1, (clamped_start * framerate) // 1000)
            end_frame = min(nframes, max(start_frame + 1, (clamped_end * framerate + 999) // 1000))
            src.setpos(start_frame)
            frames = src.readframes(end_frame - start_frame)
    except (wave.Error, EOFError) as error:
        raise UnsupportedAudioFormatError(f"audio file is not a readable PCM WAV: {error}") from error

    buf = io.BytesIO()
    with wave.open(buf, "wb") as dst:
        dst.setnchannels(nchannels)
        dst.setsampwidth(sampwidth)
        dst.setframerate(framerate)
        dst.writeframes(frames)

    actual_start_ms = round((start_frame * 1000) / framerate)
    actual_end_ms = round((end_frame * 1000) / framerate)
    return buf.getvalue(), {
        "start_ms": actual_start_ms,
        "end_ms": max(actual_start_ms + 1, actual_end_ms),
        "total_ms": total_ms,
        "sample_rate": framerate,
    }
