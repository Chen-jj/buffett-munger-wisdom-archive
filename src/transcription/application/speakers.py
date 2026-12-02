"""Reuse or publish local speaker evidence tied to canonical audio and model identity."""

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Mapping, Protocol

from archive_core.domain import ArtifactType, canonical_filename
from transcription.domain.speakers import (
    SPEAKER_EVIDENCE_SCHEMA, SpeakerSegment, validate_segments,
)

from .audio_asr import (
    AudioVadAsrCacheManifest, CacheRecord, ExistingTranscriptionArtifactConflict,
    SUCCESSFUL_CACHE_STATUS, _cache_key,
)
from .ports import ChecksumService, TranscriptionArtifactStore


class SpeakerDiarizer(Protocol):
    @property
    def identity(self) -> Mapping[str, object]: ...

    def detect(self, audio_path: str, duration_ms: int) -> tuple[SpeakerSegment, ...]: ...


@dataclass(frozen=True)
class SpeakerDiarizationResult:
    segments: tuple[SpeakerSegment, ...]
    sha256: str
    cache_hit: bool


def parse_speaker_evidence(
    payload: Mapping[str, Any], record: CacheRecord, audio_sha256: str, duration_ms: int,
) -> tuple[SpeakerSegment, ...]:
    binding = record.provenance
    if (set(binding) != {"audio_sha256", "audio_duration_ms", "provider"}
            or binding["audio_sha256"] != audio_sha256
            or binding["audio_duration_ms"] != duration_ms
            or type(binding["audio_duration_ms"]) is not int
            or not isinstance(binding["provider"], Mapping)
            or not binding["provider"]
            or record.cache_key != _cache_key(SPEAKER_EVIDENCE_SCHEMA, binding)):
        raise ValueError("speaker diarization provenance does not match canonical audio and provider")
    expected = {"schema_version": SPEAKER_EVIDENCE_SCHEMA, **binding, "cache_key": record.cache_key}
    if (not isinstance(payload, Mapping) or set(payload) != {*expected, "segments"}
            or any(payload[key] != value for key, value in expected.items())
            or not isinstance(payload["segments"], list)):
        raise ValueError("speaker diarization payload does not match manifest evidence")
    return validate_segments(tuple(SpeakerSegment(**row) for row in payload["segments"]), duration_ms)


class SpeakerDiarizationService:
    def __init__(
        self, diarizer: SpeakerDiarizer, artifacts: TranscriptionArtifactStore, checksum: ChecksumService,
    ) -> None:
        self.diarizer, self.artifacts, self.checksum = diarizer, artifacts, checksum

    def execute(
        self,
        manifest: AudioVadAsrCacheManifest,
        manifest_path: str,
        audio_sha256: str,
        duration_ms: int,
        *,
        overwrite: bool,
    ) -> SpeakerDiarizationResult:
        workspace = Path(manifest_path).parent
        path = str(workspace / canonical_filename(ArtifactType.SPEAKER_DIARIZATION))
        audio_path = str(workspace / canonical_filename(ArtifactType.SOURCE_AUDIO))
        audio = manifest.records.get("audio")
        if (audio is None or audio.path != audio_path or audio.status != SUCCESSFUL_CACHE_STATUS
                or audio.sha256 != audio_sha256 or not self.artifacts.exists(audio_path)
                or self.artifacts.size(audio_path) != audio.size_bytes
                or self.checksum.sha256(audio_path) != audio_sha256):
            raise ValueError("canonical audio evidence for speaker diarization is invalid")
        binding = {"audio_sha256": audio_sha256, "audio_duration_ms": duration_ms,
                   "provider": dict(self.diarizer.identity)}
        cache_key = _cache_key(SPEAKER_EVIDENCE_SCHEMA, binding)
        record = manifest.records.get("speaker_diarization")
        if record is not None and (record.cache_key, record.provenance) == (cache_key, binding):
            try:
                if (record.path != path or record.status != SUCCESSFUL_CACHE_STATUS
                        or not self.artifacts.exists(path)
                        or self.artifacts.size(path) != record.size_bytes
                        or self.checksum.sha256(path) != record.sha256):
                    raise ValueError("speaker diarization file evidence is invalid")
                segments = parse_speaker_evidence(
                    self.artifacts.read_json(path), record, audio_sha256, duration_ms,
                )
            except (ValueError, TypeError) as error:
                if not overwrite:
                    raise ExistingTranscriptionArtifactConflict("speaker_diarization", str(error)) from error
            else:
                return SpeakerDiarizationResult(segments, record.sha256, True)
        if (record is not None or self.artifacts.exists(path)) and not overwrite:
            raise ExistingTranscriptionArtifactConflict(
                "speaker_diarization", "provider, audio or cache evidence changed",
            )
        segments = validate_segments(self.diarizer.detect(audio_path, duration_ms), duration_ms)
        if self.checksum.sha256(audio_path) != audio_sha256:
            raise ValueError("canonical audio changed during speaker diarization")
        payload = {"schema_version": SPEAKER_EVIDENCE_SCHEMA, **binding, "cache_key": cache_key,
                   "segments": [asdict(segment) for segment in segments]}
        candidate = AudioVadAsrCacheManifest.from_dict(manifest.to_dict())

        def bind(size_bytes: int, sha256: str) -> Mapping[str, object]:
            candidate.records["speaker_diarization"] = CacheRecord(path, size_bytes, sha256, cache_key,
                                                                  provenance=binding)
            return candidate.to_dict()

        _, sha256 = self.artifacts.publish_json_pair(
            path, payload, manifest_path, bind, overwrite=overwrite,
        )
        manifest.records = candidate.records
        return SpeakerDiarizationResult(segments, sha256, False)
