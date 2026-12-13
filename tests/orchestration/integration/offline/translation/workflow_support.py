"""Current workflow with real local evidence/checkpoint/store and fake provider."""

from dataclasses import replace
import hashlib
from itertools import groupby
import json
from pathlib import Path

import pytest

from archive_core.application import build_asset_workspace
from archive_core.domain import AssetId
from archive_core.interfaces import reconstruct_sentence_text
from archive_core.interfaces.bilingual import ArtifactEvidenceDTO, StageManifestDTO
from srt_processing.domain.chunking_policy import chunking_policy
from tests.translation.chunk_support import source, output
from translation.domain import ProviderIdentity, ProviderResponse, ProviderStatus, PermanentProviderError
from translation.interfaces import TranslationCommand, build_translation_handler


def encoded(value):
    return (json.dumps(value,ensure_ascii=False,sort_keys=True,indent=2)+"\n").encode()


def write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes(encoded(value))
    return ArtifactEvidenceDTO(str(path),path.stat().st_size,hashlib.sha256(path.read_bytes()).hexdigest())


class Provider:
    identity=ProviderIdentity("fake","fake",{"policy":"fixed"})
    def __init__(self, translations=None):
        self.calls = []
        self.fail_at = None
        self.translations = translations

    def translate(self,call):
        self.calls.append(call)
        if len(self.calls)==self.fail_at:raise PermanentProviderError("secret",code="configuration")
        response = output(call.request)
        if self.translations is not None:
            for item in response["items"]:
                item["translated_text"] = self.translations[item["id"]]
        return ProviderResponse(ProviderStatus.COMPLETED, response, 1)


class Clock:
    def now_utc(self):return "2026-11-05T00:00:00Z"


class OutOfRangeMeasurer:
    safe_width_px = 100
    identity = {"font": "offline-narrow-sample", "safe_width_px": safe_width_px}

    def measure_width(self, text):
        return 126


def postprocessing_source(word_specs, *, frame_timestamps_us=None):
    """Build timed words from (text, start_ms, end_ms, sentence_number, chunk_number)."""
    alignment, plan = source(
        len(word_specs), sections=True, sentence_ids=tuple(spec[3] for spec in word_specs),
    )
    words = tuple(
        replace(word, text=text, start_ms=start, end_ms=end)
        for word, (text, start, end, _, _) in zip(alignment.words, word_specs, strict=True)
    )
    sentences = []
    for sentence in alignment.sentences:
        selected = words[int(sentence.first_word_id[1:]) - 1:int(sentence.last_word_id[1:])]
        sentences.append(replace(sentence, start_ms=selected[0].start_ms, end_ms=selected[-1].end_ms,
                                 text=reconstruct_sentence_text(selected)))
    duration = words[-1].end_ms + 500
    alignment = replace(alignment, words=words, sentences=tuple(sentences), audio_duration_ms=duration)
    chunks = []
    for chunk_number, members in groupby(zip(words, word_specs), key=lambda pair: pair[1][4]):
        selected, specs = zip(*members)
        chunks.append(replace(
            plan.chunks[0], id=f"k{chunk_number}", word_ids=tuple(word.id for word in selected),
            sentence_ids=tuple(dict.fromkeys(f"s{spec[3]}" for spec in specs)),
            english_text=reconstruct_sentence_text(selected), start_ms=selected[0].start_ms,
            base_end_ms=selected[-1].end_ms,
        ))
    return alignment, replace(plan, chunks=tuple(chunks), policy=chunking_policy(),
                              media=replace(plan.media, duration_ms=duration,
                                            frame_timestamps_us=frame_timestamps_us))


def prepared(tmp_path, count=3, *, inputs=None, provider=None):
    alignment, chunks = inputs if inputs is not None else source(count, sections=True)
    root=tmp_path/"output"
    workspace=build_asset_workspace(AssetId("synthetic","chunks","test"),root)
    src=write(workspace/"source_alignment.json",alignment.to_dict())
    chunks_data=chunks.to_dict();chunks_data["source_alignment_sha256"]=src.sha256
    video=workspace/"video.mp4";video.write_bytes(b"real-test-file-not-media")
    video_e=ArtifactEvidenceDTO(str(video),video.stat().st_size,hashlib.sha256(video.read_bytes()).hexdigest())
    chunks_data["media"]["video_sha256"]=video_e.sha256
    bound=write(workspace/"media_boundary.json",chunks_data["media"])
    trans=write(workspace/"transcription_manifest.json",{
        "schema_version":"transcription.audio-vad-asr-cache.v1",
        "asset":{"source":"synthetic","group":"chunks","item":"test"},
        "records":{"source_alignment":dict(src.to_dict(),status="succeeded",cache_key="fake",provenance={}),
                   "audio":{"provenance":{"video_sha256":video_e.sha256}}},
        "workflow":{"status":"succeeded"},
    })
    plan=write(workspace/"source_chunks.json",chunks_data)
    report=write(workspace/"source_chunking_report.json",{"status":"succeeded"})
    write(workspace/"source_chunking_manifest.json",StageManifestDTO("source_chunking","synthetic:chunks:test",
        {"transcription_manifest":trans,"source_alignment":src,"video":video_e,"media_boundary":bound},
        {"source_chunks":plan,"report":report},{"model":"fake"},"2026-11-05T00:00:00Z",{}).to_dict())
    provider = provider if provider is not None else Provider()
    handler=build_translation_handler(output_root=str(root),provider=provider,clock=Clock())
    command=TranslationCommand("synthetic:chunks:test",str(workspace/"transcription_manifest.json"),str(workspace/"source_chunking_manifest.json"))
    return handler,command,provider,workspace


def snapshot(workspace):
    return {str(p):(p.read_bytes(),p.stat().st_mtime_ns) for p in workspace.iterdir() if p.is_file()}
