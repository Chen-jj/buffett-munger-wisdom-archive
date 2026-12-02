"""CPU speaker diarization using explicitly prepared local Sherpa-ONNX models."""

from hashlib import file_digest
from importlib.metadata import version
from pathlib import Path
from typing import Mapping
import wave

from transcription.domain.speakers import SpeakerSegment, validate_segments

_PROJECTION_CONFIG = {
    "provider": "cpu",
    "threads": 2,
    "window_shift_ratio": 0.1,
    "threshold": 0.5,
    "min_duration_on": 0.3,
    "min_duration_off": 0.5,
}


def _local_model(value: object) -> Path:
    if not isinstance(value, str):
        raise ValueError("speaker diarization model must be an absolute local file path")
    path = Path(value)
    if not path.is_absolute() or not path.is_file():
        raise ValueError(f"speaker diarization model is missing: {value}")
    return path


class SherpaSpeakerDiarizer:
    def __init__(self, settings: Mapping[str, object]) -> None:
        if set(settings) != {"segmentation_model", "embedding_model"}:
            raise ValueError("speaker diarization requires segmentation_model and embedding_model")
        self.segmentation_model = _local_model(settings["segmentation_model"])
        self.embedding_model = _local_model(settings["embedding_model"])
        self.identity = self._identity()

    def _identity(self) -> dict[str, object]:
        identity: dict[str, object] = {
            "provider": "sherpa-onnx",
            "version": version("sherpa-onnx"),
            "core_version": version("sherpa-onnx-core"),
            "config": dict(_PROJECTION_CONFIG),
        }
        for key, path in (("segmentation_sha256", self.segmentation_model),
                          ("embedding_sha256", self.embedding_model)):
            with path.open("rb") as stream:
                identity[key] = file_digest(stream, "sha256").hexdigest()
        return identity

    def detect(self, audio_path: str, duration_ms: int) -> tuple[SpeakerSegment, ...]:
        import numpy as np
        import sherpa_onnx as sherpa

        policy = _PROJECTION_CONFIG
        config = sherpa.OfflineSpeakerDiarizationConfig(
            segmentation=sherpa.OfflineSpeakerSegmentationModelConfig(
                pyannote=sherpa.OfflineSpeakerSegmentationPyannoteModelConfig(
                    model=str(self.segmentation_model), window_shift_ratio=policy["window_shift_ratio"],
                ),
                num_threads=policy["threads"],
                provider=policy["provider"],
            ),
            embedding=sherpa.SpeakerEmbeddingExtractorConfig(
                model=str(self.embedding_model), num_threads=policy["threads"], provider=policy["provider"],
            ),
            clustering=sherpa.FastClusteringConfig(num_clusters=-1, threshold=policy["threshold"]),
            min_duration_on=policy["min_duration_on"],
            min_duration_off=policy["min_duration_off"],
        )
        if not config.validate():
            raise ValueError("invalid local Sherpa-ONNX speaker model configuration")
        engine = sherpa.OfflineSpeakerDiarization(config)
        with wave.open(audio_path, "rb") as source:
            if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, 16000):
                raise ValueError("speaker diarization requires canonical mono 16 kHz signed PCM")
            actual_ms = round(source.getnframes() * 1000 / source.getframerate())
            audio = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2").astype(np.float32)
        if engine.sample_rate != 16000:
            raise ValueError("configured diarizer does not use the canonical sample rate")
        audio *= 1 / 32768
        groups: dict[int, str] = {}
        segments: set[SpeakerSegment] = set()
        end_limit = min(actual_ms, duration_ms)
        rows = engine.process(audio).sort_by_start_time()
        for row in sorted(rows, key=lambda row: (row.start, row.end, row.speaker)):
            start, end = max(0, round(row.start * 1000)), min(end_limit, round(row.end * 1000))
            if start < end:
                group = groups.setdefault(row.speaker, f"spk{len(groups) + 1}")
                segments.add(SpeakerSegment(start, end, group))
        if self._identity() != self.identity:
            raise ValueError("speaker model files changed during inference")
        return validate_segments(tuple(sorted(segments)), duration_ms)
