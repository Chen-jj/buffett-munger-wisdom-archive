"""Public JSON contracts shared by acquisition and transcription consumers."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
import re
from typing import Any, Iterable, Iterator, Mapping, Sequence


STRUCTURED_TRANSCRIPT_SCHEMA_VERSION = "acquisition.transcript.v2"
SOURCE_ALIGNMENT_SCHEMA_VERSION = "transcription.source-alignment.v2"

_TIMED_WORD_ID_RE = re.compile(r"^w[1-9][0-9]*$")
_SOURCE_SENTENCE_ID_RE = re.compile(r"^s[1-9][0-9]*$")
_SPEAKER_GROUP_RE = re.compile(r"^spk[1-9][0-9]*$")
_SOURCE_SECTION_ID_RE = re.compile(r"^sec[1-9][0-9]*$")
_SPACE_BEFORE_PUNCTUATION_RE = re.compile(r"\s+([,.;:?!%\)\]\}])")
_SPACE_AFTER_OPENING_PUNCTUATION_RE = re.compile(r"([\(\[\{])\s+")


def _require_non_empty_string(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value


def _require_integer(value: object, field_name: str, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        qualifier = "non-negative" if minimum == 0 else f">= {minimum}"
        raise ValueError(f"{field_name} must be an integer {qualifier}")
    return value


def _require_sequence(value: object, field_name: str) -> Sequence[object]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ValueError(f"{field_name} must be an array")
    return value


def _string_tuple(values: object, field_name: str) -> tuple[str, ...]:
    items = _require_sequence(values, field_name)
    result = tuple(
        _require_non_empty_string(item, f"{field_name} item") for item in items
    )
    if len(result) != len(set(result)):
        raise ValueError(f"{field_name} must not contain duplicate IDs")
    return result


def timed_word_id(position: int) -> str:
    """Return the stable ID for a timed word at a one-based document position."""

    _require_integer(position, "position", minimum=1)
    return f"w{position}"


def source_sentence_id(position: int) -> str:
    """Return the stable ID for a sentence at a one-based document position."""

    _require_integer(position, "position", minimum=1)
    return f"s{position}"


def normalize_spoken_text(text: str) -> str:
    """Normalize whitespace and spacing around attached punctuation."""

    _require_non_empty_string(text, "text")
    normalized = " ".join(text.split())
    normalized = _SPACE_BEFORE_PUNCTUATION_RE.sub(r"\1", normalized)
    return _SPACE_AFTER_OPENING_PUNCTUATION_RE.sub(r"\1", normalized)


class SpeakerLabelSource(str, Enum):
    EXPLICIT = "explicit"
    INHERITED = "inherited"
    ACOUSTIC = "acoustic"


def chapter_speaker_labels(
    paragraphs: Iterable[tuple[str | None, SpeakerLabelSource | None]],
) -> Iterator[tuple[str | None, SpeakerLabelSource | None]]:
    """Carry the last explicit speaker forward through one chapter."""
    speaker = None
    for label, source in paragraphs:
        if label is not None and source is not SpeakerLabelSource.INHERITED:
            speaker = label
            yield speaker, SpeakerLabelSource.EXPLICIT
        else:
            yield speaker, SpeakerLabelSource.INHERITED if speaker is not None else None


def _validate_speaker_label_source(
    label: str | None, source: SpeakerLabelSource | None
) -> None:
    if source is not None and (label is None or not isinstance(source, SpeakerLabelSource)):
        raise ValueError("speaker_label_source must be a SpeakerLabelSource for a known speaker")


@dataclass(frozen=True)
class TranscriptParagraphDTO:
    text: str
    speaker_label: str | None = None
    stage_directions: tuple[str, ...] = field(default_factory=tuple)
    speaker_label_source: SpeakerLabelSource | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or (self.text and not self.text.strip()):
            raise ValueError("text must be a string containing spoken text or empty")
        if self.speaker_label is not None:
            _require_non_empty_string(self.speaker_label, "speaker_label")
        _validate_speaker_label_source(self.speaker_label, self.speaker_label_source)
        if self.speaker_label_source is SpeakerLabelSource.ACOUSTIC:
            raise ValueError("structured transcript paragraphs require official speaker evidence")
        object.__setattr__(self, "stage_directions", tuple(self.stage_directions))
        if not all(
            isinstance(direction, str) and bool(direction.strip())
            for direction in self.stage_directions
        ):
            raise ValueError("stage_directions must contain non-empty strings")
        if not self.text and not self.stage_directions:
            raise ValueError("paragraph must contain text or stage_directions")

    def to_dict(self) -> dict[str, Any]:
        data = {
            "speaker_label": self.speaker_label,
            "text": self.text,
            "stage_directions": list(self.stage_directions),
        }
        if self.speaker_label_source is not None:
            data["speaker_label_source"] = self.speaker_label_source.value
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TranscriptParagraphDTO":
        speaker_label = data.get("speaker_label")
        speaker_label_source = data.get("speaker_label_source")
        if speaker_label is not None and not isinstance(speaker_label, str):
            raise ValueError("speaker_label must be a non-empty string or null")
        text = data.get("text")
        if not isinstance(text, str):
            raise ValueError("text must be a string")
        stage_directions = _require_sequence(
            data.get("stage_directions", []), "stage_directions"
        )
        return cls(
            text=text,
            speaker_label=speaker_label,
            stage_directions=tuple(stage_directions),
            speaker_label_source=(
                SpeakerLabelSource(speaker_label_source) if speaker_label_source is not None else None
            ),
        )


@dataclass(frozen=True)
class TranscriptChapterDTO:
    number: int
    title: str
    paragraphs: tuple[TranscriptParagraphDTO, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        _require_integer(self.number, "number", minimum=0)
        if not isinstance(self.title, str):
            raise ValueError("title must be a string")
        object.__setattr__(self, "paragraphs", tuple(self.paragraphs))
        if not all(
            isinstance(paragraph, TranscriptParagraphDTO)
            for paragraph in self.paragraphs
        ):
            raise ValueError("paragraphs must contain TranscriptParagraphDTO values")

    def to_dict(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "title": self.title,
            "paragraphs": [paragraph.to_dict() for paragraph in self.paragraphs],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TranscriptChapterDTO":
        number = data.get("number")
        title = data.get("title")
        if not isinstance(title, str):
            raise ValueError("title must be a string")
        paragraphs = _require_sequence(data.get("paragraphs", []), "paragraphs")
        if not all(isinstance(item, Mapping) for item in paragraphs):
            raise ValueError("paragraphs must contain objects")
        return cls(
            number=_require_integer(number, "number", minimum=0),
            title=title,
            paragraphs=tuple(
                TranscriptParagraphDTO.from_dict(item) for item in paragraphs
            ),
        )


@dataclass(frozen=True)
class StructuredTranscriptDTO:
    language: str
    chapters: tuple[TranscriptChapterDTO, ...] = field(default_factory=tuple)
    schema_version: str = STRUCTURED_TRANSCRIPT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != STRUCTURED_TRANSCRIPT_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported structured transcript schema: {self.schema_version}"
            )
        if self.language != "en":
            raise ValueError("language must be en")
        object.__setattr__(self, "chapters", tuple(self.chapters))
        if not all(isinstance(chapter, TranscriptChapterDTO) for chapter in self.chapters):
            raise ValueError("chapters must contain TranscriptChapterDTO values")

    def with_chapter_speaker_labels(self) -> "StructuredTranscriptDTO":
        """Carry explicitly attributed paragraphs forward within each chapter."""
        chapters = []
        for chapter in self.chapters:
            labels = chapter_speaker_labels(
                (p.speaker_label, p.speaker_label_source) for p in chapter.paragraphs
            )
            paragraphs = tuple(
                replace(paragraph, speaker_label=speaker, speaker_label_source=source)
                for paragraph, (speaker, source) in zip(chapter.paragraphs, labels, strict=True)
            )
            chapters.append(replace(chapter, paragraphs=paragraphs))
        return replace(self, chapters=tuple(chapters))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "language": self.language,
            "chapters": [chapter.to_dict() for chapter in self.chapters],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "StructuredTranscriptDTO":
        schema_version = data.get("schema_version")
        if schema_version != STRUCTURED_TRANSCRIPT_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported structured transcript schema: {schema_version}"
            )
        language = data.get("language")
        if not isinstance(language, str):
            raise ValueError("language must be en")
        chapters = _require_sequence(data.get("chapters", []), "chapters")
        if not all(isinstance(item, Mapping) for item in chapters):
            raise ValueError("chapters must contain objects")
        return cls(
            schema_version=schema_version,
            language=language,
            chapters=tuple(TranscriptChapterDTO.from_dict(item) for item in chapters),
        )


class MatchType(str, Enum):
    EXACT = "exact"
    NORMALIZED_EXACT = "normalized_exact"
    SUBSTITUTION = "substitution"
    ONE_TO_MANY = "one_to_many"
    MANY_TO_ONE = "many_to_one"
    MANY_TO_MANY = "many_to_many"
    ASR_ONLY = "asr_only"
    OFFICIAL_ONLY = "official_only"


class TextSource(str, Enum):
    ASR = "asr"
    OFFICIAL_TRANSCRIPT = "official_transcript"
    MIXED = "mixed"
    HUMAN_VERIFIED = "human_verified"


class TimingSource(str, Enum):
    ACOUSTIC_ALIGNMENT = "acoustic_alignment"
    INTERPOLATED = "interpolated"
    MERGED_ACOUSTIC_ALIGNMENT = "merged_acoustic_alignment"


class BoundarySource(str, Enum):
    FUSED_PUNCTUATION = "fused_punctuation"
    SPEAKER_CHANGE = "speaker_change"
    DOCUMENT_END = "document_end"
    DOCUMENT_SECTION_CHANGE = "document_section_change"


class BoundaryStatus(str, Enum):
    VERIFIED = "verified"
    INFERRED = "inferred"
    FALLBACK = "fallback"


@dataclass(frozen=True)
class TimedWordDTO:
    id: str
    text: str
    start_ms: int
    end_ms: int
    asr_word_ids: tuple[str, ...]
    official_token_ids: tuple[str, ...]
    match_type: MatchType
    text_source: TextSource
    timing_source: TimingSource

    def __post_init__(self) -> None:
        _require_non_empty_string(self.id, "id")
        if _TIMED_WORD_ID_RE.fullmatch(self.id) is None:
            raise ValueError("timed word id must use the format w<one-based position>")
        _require_non_empty_string(self.text, "text")
        if not any(character.isalnum() for character in self.text):
            raise ValueError("word text must contain spoken content")
        _require_integer(self.start_ms, "start_ms", minimum=0)
        _require_integer(self.end_ms, "end_ms", minimum=0)
        if self.end_ms <= self.start_ms:
            raise ValueError("word time range must satisfy start_ms < end_ms")
        object.__setattr__(
            self, "asr_word_ids", _string_tuple(self.asr_word_ids, "asr_word_ids")
        )
        object.__setattr__(
            self,
            "official_token_ids",
            _string_tuple(self.official_token_ids, "official_token_ids"),
        )
        if not isinstance(self.match_type, MatchType):
            raise ValueError("match_type must be a MatchType")
        if not isinstance(self.text_source, TextSource):
            raise ValueError("text_source must be a TextSource")
        if not isinstance(self.timing_source, TimingSource):
            raise ValueError("timing_source must be a TimingSource")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "text": self.text,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "asr_word_ids": list(self.asr_word_ids),
            "official_token_ids": list(self.official_token_ids),
            "match_type": self.match_type.value,
            "text_source": self.text_source.value,
            "timing_source": self.timing_source.value,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TimedWordDTO":
        return cls(
            id=data.get("id"),
            text=data.get("text"),
            start_ms=data.get("start_ms"),
            end_ms=data.get("end_ms"),
            asr_word_ids=_string_tuple(data.get("asr_word_ids", []), "asr_word_ids"),
            official_token_ids=_string_tuple(
                data.get("official_token_ids", []), "official_token_ids"
            ),
            match_type=MatchType(data.get("match_type")),
            text_source=TextSource(data.get("text_source")),
            timing_source=TimingSource(data.get("timing_source")),
        )


@dataclass(frozen=True)
class SourceSentenceDTO:
    id: str
    first_word_id: str
    last_word_id: str
    start_ms: int
    end_ms: int
    text: str
    speaker_label: str | None
    text_source: TextSource
    boundary_source: BoundarySource
    boundary_status: BoundaryStatus
    speaker_label_source: SpeakerLabelSource | None = None
    speaker_group: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty_string(self.id, "id")
        if _SOURCE_SENTENCE_ID_RE.fullmatch(self.id) is None:
            raise ValueError("sentence id must use the format s<one-based position>")
        _require_non_empty_string(self.first_word_id, "first_word_id")
        if _TIMED_WORD_ID_RE.fullmatch(self.first_word_id) is None:
            raise ValueError("first_word_id must identify a timed word")
        _require_non_empty_string(self.last_word_id, "last_word_id")
        if _TIMED_WORD_ID_RE.fullmatch(self.last_word_id) is None:
            raise ValueError("last_word_id must identify a timed word")
        _require_integer(self.start_ms, "start_ms", minimum=0)
        _require_integer(self.end_ms, "end_ms", minimum=0)
        if self.end_ms <= self.start_ms:
            raise ValueError("sentence time range must satisfy start_ms < end_ms")
        _require_non_empty_string(self.text, "text")
        if self.speaker_label is not None:
            _require_non_empty_string(self.speaker_label, "speaker_label")
        _validate_speaker_label_source(self.speaker_label, self.speaker_label_source)
        if self.speaker_group is not None and (
            not isinstance(self.speaker_group, str)
            or _SPEAKER_GROUP_RE.fullmatch(self.speaker_group) is None
        ):
            raise ValueError("speaker_group must use the asset-local spk<one-based position> format")
        if self.speaker_label_source is SpeakerLabelSource.ACOUSTIC and self.speaker_group is None:
            raise ValueError("an acoustic speaker label requires a speaker group")
        if not isinstance(self.text_source, TextSource):
            raise ValueError("text_source must be a TextSource")
        if not isinstance(self.boundary_source, BoundarySource):
            raise ValueError("boundary_source must be a BoundarySource")
        if not isinstance(self.boundary_status, BoundaryStatus):
            raise ValueError("boundary_status must be a BoundaryStatus")

    def to_dict(self) -> dict[str, Any]:
        data = {
            "id": self.id,
            "first_word_id": self.first_word_id,
            "last_word_id": self.last_word_id,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "text": self.text,
            "speaker_label": self.speaker_label,
            "text_source": self.text_source.value,
            "boundary_source": self.boundary_source.value,
            "boundary_status": self.boundary_status.value,
        }
        if self.speaker_label_source is not None:
            data["speaker_label_source"] = self.speaker_label_source.value
        if self.speaker_group is not None:
            data["speaker_group"] = self.speaker_group
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SourceSentenceDTO":
        speaker_label = data.get("speaker_label")
        speaker_label_source = data.get("speaker_label_source")
        if speaker_label is not None and not isinstance(speaker_label, str):
            raise ValueError("speaker_label must be a non-empty string or null")
        return cls(
            id=data.get("id"),
            first_word_id=data.get("first_word_id"),
            last_word_id=data.get("last_word_id"),
            start_ms=data.get("start_ms"),
            end_ms=data.get("end_ms"),
            text=data.get("text"),
            speaker_label=speaker_label,
            text_source=TextSource(data.get("text_source")),
            boundary_source=BoundarySource(data.get("boundary_source")),
            boundary_status=BoundaryStatus(data.get("boundary_status")),
            speaker_group=data.get("speaker_group"),
            speaker_label_source=(
                SpeakerLabelSource(speaker_label_source) if speaker_label_source is not None else None
            ),
        )


def reconstruct_sentence_text(words: Sequence[TimedWordDTO]) -> str:
    if not words:
        raise ValueError("a sentence must reference at least one timed word")
    return normalize_spoken_text(" ".join(word.text for word in words))


@dataclass(frozen=True)
class SourceSectionDTO:
    id: str
    title: str
    first_sentence_id: str
    last_sentence_id: str

    def __post_init__(self) -> None:
        _require_non_empty_string(self.id, "id")
        if _SOURCE_SECTION_ID_RE.fullmatch(self.id) is None:
            raise ValueError("section id must use the format sec<one-based position>")
        if not isinstance(self.title, str):
            raise ValueError("title must be a string")
        _require_non_empty_string(self.first_sentence_id, "first_sentence_id")
        if _SOURCE_SENTENCE_ID_RE.fullmatch(self.first_sentence_id) is None:
            raise ValueError("first_sentence_id must identify a source sentence")
        _require_non_empty_string(self.last_sentence_id, "last_sentence_id")
        if _SOURCE_SENTENCE_ID_RE.fullmatch(self.last_sentence_id) is None:
            raise ValueError("last_sentence_id must identify a source sentence")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "first_sentence_id": self.first_sentence_id,
            "last_sentence_id": self.last_sentence_id,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SourceSectionDTO":
        return cls(
            id=data.get("id"),
            title=data.get("title"),
            first_sentence_id=data.get("first_sentence_id"),
            last_sentence_id=data.get("last_sentence_id"),
        )


@dataclass(frozen=True)
class EditorialBreakDTO:
    """Untimed source annotation, never an additional spoken word."""

    id: str
    after_word_id: str
    official_token_ids: tuple[str, ...]
    source: str = "cnbc"
    kind: str = "editorial_break"
    policy_version: str = "cnbc-editorial-break.v1"
    migrated_from_excluded: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or re.fullmatch(r"e[1-9][0-9]*", self.id) is None:
            raise ValueError("annotation id must use e1..eN")
        if not isinstance(self.after_word_id, str) or _TIMED_WORD_ID_RE.fullmatch(self.after_word_id) is None:
            raise ValueError("annotation must reference a word")
        tokens = _string_tuple(self.official_token_ids, "official_token_ids")
        if not tokens or any(re.fullmatch(r"ot[1-9][0-9]*", token) is None for token in tokens):
            raise ValueError("annotation must carry official token provenance")
        object.__setattr__(self, "official_token_ids", tokens)
        if not isinstance(self.migrated_from_excluded, bool):
            raise ValueError("migrated_from_excluded must be a bool")
        is_v1 = (self.source, self.kind, self.policy_version) == ("cnbc", "editorial_break", "cnbc-editorial-break.v1")
        is_v2 = (
            isinstance(self.source, str)
            and bool(self.source.strip())
            and self.kind == "editorial_break"
            and self.policy_version == "editorial-break.v2"
        )
        if not (is_v1 or is_v2):
            raise ValueError("unsupported editorial annotation policy")

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "after_word_id": self.after_word_id,
            "official_token_ids": list(self.official_token_ids),
            "source": self.source,
            "kind": self.kind,
            "policy_version": self.policy_version,
        }
        if self.migrated_from_excluded:
            data["migrated_from_excluded"] = True
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "EditorialBreakDTO":
        base_fields = {"id", "after_word_id", "official_token_ids", "source", "kind", "policy_version"}
        allowed_fields = base_fields | {"migrated_from_excluded"}
        if not isinstance(data, Mapping) or not base_fields <= set(data) or not set(data) <= allowed_fields:
            raise ValueError("editorial annotation has missing or unknown fields")
        return cls(**data)


@dataclass(frozen=True)
class SourceAlignmentDTO:
    language: str
    audio_duration_ms: int
    words: tuple[TimedWordDTO, ...]
    sentences: tuple[SourceSentenceDTO, ...]
    sections: tuple[SourceSectionDTO, ...]
    annotations: tuple[EditorialBreakDTO, ...] = field(default_factory=tuple)
    schema_version: str = SOURCE_ALIGNMENT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != SOURCE_ALIGNMENT_SCHEMA_VERSION:
            raise ValueError(f"unsupported source alignment schema: {self.schema_version}")
        if self.language != "en":
            raise ValueError("language must be en")
        _require_integer(self.audio_duration_ms, "audio_duration_ms", minimum=0)
        object.__setattr__(self, "words", tuple(self.words))
        object.__setattr__(self, "sentences", tuple(self.sentences))
        object.__setattr__(self, "sections", tuple(self.sections))
        if not all(isinstance(word, TimedWordDTO) for word in self.words):
            raise ValueError("words must contain TimedWordDTO values")
        if not all(isinstance(sentence, SourceSentenceDTO) for sentence in self.sentences):
            raise ValueError("sentences must contain SourceSentenceDTO values")
        if not all(isinstance(section, SourceSectionDTO) for section in self.sections):
            raise ValueError("sections must contain SourceSectionDTO values")
        self._validate_timeline_and_ids()
        self._validate_sentence_coverage()
        self._validate_section_coverage()
        object.__setattr__(self, "annotations", tuple(self.annotations))
        word_map = {word.id: word for word in self.words}
        previous_position = 0
        for position, annotation in enumerate(self.annotations, 1):
            if not isinstance(annotation, EditorialBreakDTO) or annotation.id != f"e{position}":
                raise ValueError("annotations must use e1..eN in order")
            word = word_map.get(annotation.after_word_id)
            if word is None or (
                not annotation.migrated_from_excluded
                and not set(annotation.official_token_ids) <= set(word.official_token_ids)
            ):
                raise ValueError("annotation provenance must belong to its source word")
            current_position = int(word.id[1:])
            if current_position < previous_position:
                raise ValueError("annotations must follow source word order")
            previous_position = current_position

    def _validate_timeline_and_ids(self) -> None:
        previous_end_ms = 0
        for position, word in enumerate(self.words, start=1):
            if word.id != timed_word_id(position):
                raise ValueError("timed word IDs must be w1..wN in document order")
            if word.start_ms < previous_end_ms:
                raise ValueError("timed words must not overlap or move backward")
            if word.end_ms > self.audio_duration_ms:
                raise ValueError("word end_ms must not exceed audio_duration_ms")
            previous_end_ms = word.end_ms

        for position, sentence in enumerate(self.sentences, start=1):
            if sentence.id != source_sentence_id(position):
                raise ValueError("sentence IDs must be s1..sN in document order")
            if sentence.end_ms > self.audio_duration_ms:
                raise ValueError("sentence end_ms must not exceed audio_duration_ms")

    def _validate_sentence_coverage(self) -> None:
        word_positions = {word.id: position for position, word in enumerate(self.words)}
        next_position = 0
        for sentence in self.sentences:
            try:
                first_position = word_positions[sentence.first_word_id]
                last_position = word_positions[sentence.last_word_id]
            except KeyError as error:
                raise ValueError("sentence word range must reference existing words") from error
            if first_position != next_position or last_position < first_position:
                raise ValueError(
                    "sentences must cover consecutive words once in document order"
                )
            referenced_words = self.words[first_position : last_position + 1]
            first_word = referenced_words[0]
            last_word = referenced_words[-1]
            if sentence.start_ms != first_word.start_ms:
                raise ValueError("sentence start_ms must equal its first word start_ms")
            if sentence.end_ms != last_word.end_ms:
                raise ValueError("sentence end_ms must equal its last word end_ms")
            if normalize_spoken_text(sentence.text) != reconstruct_sentence_text(
                referenced_words
            ):
                raise ValueError("sentence text must be reconstructable from its words")
            next_position = last_position + 1

        if next_position != len(self.words):
            raise ValueError("every timed word must belong to exactly one sentence")

    def _validate_section_coverage(self) -> None:
        if not self.sections:
            return

        sentence_positions = {
            sentence.id: position for position, sentence in enumerate(self.sentences)
        }
        next_position = 0
        for position, section in enumerate(self.sections, start=1):
            if section.id != f"sec{position}":
                raise ValueError("section IDs must be sec1..secN in document order")
            try:
                first_position = sentence_positions[section.first_sentence_id]
                last_position = sentence_positions[section.last_sentence_id]
            except KeyError as error:
                raise ValueError(
                    "section sentence range must reference existing sentences"
                ) from error
            if first_position != next_position or last_position < first_position:
                raise ValueError(
                    "sections must cover consecutive sentences once in document order"
                )
            next_position = last_position + 1

        if next_position != len(self.sentences):
            raise ValueError("non-empty sections must cover every sentence exactly once")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "language": self.language,
            "audio_duration_ms": self.audio_duration_ms,
            "words": [word.to_dict() for word in self.words],
            "sentences": [sentence.to_dict() for sentence in self.sentences],
            "sections": [section.to_dict() for section in self.sections],
            "annotations": [annotation.to_dict() for annotation in self.annotations],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SourceAlignmentDTO":
        if not isinstance(data, Mapping) or set(data) != {"schema_version", "language", "audio_duration_ms", "words", "sentences", "sections", "annotations"}:
            raise ValueError("source alignment has missing or unknown fields")
        schema_version = data.get("schema_version")
        if schema_version != SOURCE_ALIGNMENT_SCHEMA_VERSION:
            raise ValueError(f"unsupported source alignment schema: {schema_version}")
        language = data.get("language")
        if not isinstance(language, str):
            raise ValueError("language must be en")
        words = _require_sequence(data.get("words", []), "words")
        sentences = _require_sequence(data.get("sentences", []), "sentences")
        sections = _require_sequence(data.get("sections"), "sections")
        if not all(isinstance(item, Mapping) for item in words):
            raise ValueError("words must contain objects")
        if not all(isinstance(item, Mapping) for item in sentences):
            raise ValueError("sentences must contain objects")
        if not all(isinstance(item, Mapping) for item in sections):
            raise ValueError("sections must contain objects")
        return cls(
            schema_version=schema_version,
            language=language,
            audio_duration_ms=data.get("audio_duration_ms"),
            words=tuple(TimedWordDTO.from_dict(item) for item in words),
            sentences=tuple(SourceSentenceDTO.from_dict(item) for item in sentences),
            sections=tuple(SourceSectionDTO.from_dict(item) for item in sections),
            annotations=tuple(EditorialBreakDTO.from_dict(item) for item in _require_sequence(data["annotations"], "annotations")),
        )
