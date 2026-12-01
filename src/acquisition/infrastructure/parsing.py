"""Shared parser building blocks for acquisition crawlers."""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
import re
from typing import Any

from archive_core.interfaces import StructuredTranscriptDTO, chapter_speaker_labels

from acquisition.domain import (
    Chapter,
    SourceMetadata,
    Transcript,
    TranscriptParagraph,
)


_CNBC_MISDECODED_PUNCTUATION = {
    mark.encode("utf-8").decode("latin-1"): mark for mark in "–—‘’…"
}
_STAGE_DIRECTION_RE = re.compile(r"\[([^\[\]]+)\]|\(([^()]+)\)")
_RELIABLE_STAGE_DIRECTIONS = {
    "applause",
    "audience applauds",
    "audience laughs",
    "break",
    "cheering",
    "crosstalk",
    "inaudible",
    "laughter",
    "music",
    "pause",
    "recess",
    "recording plays",
    "video plays",
}


@dataclass(frozen=True)
class HtmlParseKit:
    """Small BeautifulSoup boundary kept out of crawler orchestration."""

    def soup(self, html: str):
        try:
            from bs4 import BeautifulSoup
        except ImportError as exc:
            raise RuntimeError(
                "beautifulsoup4 is required for acquisition HTML parsing"
            ) from exc
        return BeautifulSoup(html, "html.parser")


@dataclass(frozen=True)
class TranscriptNormalizer:
    """Normalize CNBC-style transcript DOM into source-neutral chapters."""

    def from_cnbc_soup(self, soup) -> Transcript:
        body = soup.find("div", class_="Transcript-transcriptBody")
        if body is None:
            return Transcript()

        chapters: list[Chapter] = []
        for chapter_div in body.find_all("div", class_="Chapter-chapter"):
            title_div = chapter_div.find("div", class_="Chapter-chapterTitle")
            title_text = title_div.get_text(" ", strip=True) if title_div else ""
            number, title = _parse_chapter_title(title_text)
            paragraphs = []
            for paragraph_div in chapter_div.find_all(
                "div", class_="ChapterParagraph-chapterParagraph"
            ):
                paragraph = paragraph_div.find("p")
                if paragraph is None:
                    continue
                text = paragraph.get_text(" ", strip=True)
                if text:
                    paragraphs.append(_parse_cnbc_paragraph(text))
            labels = chapter_speaker_labels((p.speaker_label, None) for p in paragraphs)
            labeled_paragraphs = tuple(
                replace(p, speaker_label=label, speaker_label_source=source.value if source else None)
                for p, (label, source) in zip(paragraphs, labels, strict=True)
            )
            chapters.append(Chapter(number=number, title=title, paragraphs=labeled_paragraphs))
        return Transcript(chapters=tuple(chapters))


@dataclass(frozen=True)
class MetadataExtractor:
    """Extract source metadata without exposing provider page structures."""

    schema_version: str = "acquisition.source-metadata.v1"

    def cnbc(self, soup) -> SourceMetadata:
        raw_metadata = self._cnbc_raw_metadata(soup)
        return SourceMetadata(
            schema_version=self.schema_version,
            title=_string_or_none(raw_metadata.get("title")),
            video_id=_string_or_none(raw_metadata.get("id")),
            raw_metadata=raw_metadata,
        )

    def html_title(self, soup, *, video_id: str | None = None) -> SourceMetadata:
        title = soup.find("title")
        title_text = title.get_text(" ", strip=True) if title else None
        return SourceMetadata(
            schema_version=self.schema_version,
            title=title_text,
            video_id=video_id,
            raw_metadata={},
        )

    def _cnbc_raw_metadata(self, soup) -> dict[str, Any]:
        decoder = json.JSONDecoder()
        for script in soup.find_all("script"):
            text = script.string or script.get_text() or ""
            marker_index = text.find("__CNBC_META_DATA")
            if marker_index < 0:
                continue
            equals_index = text.find("=", marker_index)
            if equals_index < 0:
                continue
            payload = text[equals_index + 1 :].lstrip()
            try:
                data, _ = decoder.raw_decode(payload)
            except json.JSONDecodeError:
                return {}
            return data if isinstance(data, dict) else {}
        return {}


def _parse_chapter_title(title_text: str) -> tuple[int, str]:
    match = re.match(r"^(\d+)\s*\.\s*(.+)$", title_text)
    if not match:
        return 0, title_text
    return int(match.group(1)), match.group(2).strip()


def _repair_cnbc_punctuation(text: str) -> str:
    for damaged, mark in _CNBC_MISDECODED_PUNCTUATION.items():
        text = text.replace(damaged, mark)
    return text


def repair_cnbc_structured_transcript(
    transcript: StructuredTranscriptDTO,
) -> StructuredTranscriptDTO:
    """Repair only the spoken text of an existing CNBC transcript."""
    chapters = []
    for chapter in transcript.chapters:
        paragraphs = tuple(
            replace(paragraph, text=_repair_cnbc_punctuation(paragraph.text))
            for paragraph in chapter.paragraphs
        )
        chapters.append(replace(chapter, paragraphs=paragraphs))
    return replace(transcript, chapters=tuple(chapters))


def _parse_cnbc_paragraph(text: str) -> TranscriptParagraph:
    text = _repair_cnbc_punctuation(text)
    speaker_label, spoken_text = _split_cnbc_speaker(text)
    spoken_text, stage_directions = _extract_stage_directions(spoken_text)
    return TranscriptParagraph(
        text=spoken_text,
        speaker_label=speaker_label,
        stage_directions=stage_directions,
    )


def _split_cnbc_speaker(text: str) -> tuple[str | None, str]:
    candidate, separator, remainder = text.partition(":")
    label = candidate.strip()
    if not separator or not _is_reliable_cnbc_speaker_label(label):
        return None, text
    return label, remainder.strip()


def _is_reliable_cnbc_speaker_label(value: str) -> bool:
    if not value or len(value) > 80 or value != value.upper():
        return False
    if not any(character.isalpha() for character in value):
        return False
    return all(
        character.isalnum() or character in " .,'’-&/"
        for character in value
    )


def _extract_stage_directions(text: str) -> tuple[str, tuple[str, ...]]:
    directions: list[str] = []

    def record_direction(match: re.Match[str]) -> str:
        direction = (match.group(1) or match.group(2)).strip()
        if not _is_reliable_stage_direction(direction):
            return match.group(0)
        directions.append(direction)
        return " "

    spoken_text = _STAGE_DIRECTION_RE.sub(record_direction, text)
    return " ".join(spoken_text.split()), tuple(directions)


def _is_reliable_stage_direction(value: str) -> bool:
    # CNBC flattens annotations into paragraph text, so extraction stays
    # deliberately narrow rather than treating every spoken aside as metadata.
    normalized = value.casefold().strip().rstrip(".!?").strip()
    return normalized in _RELIABLE_STAGE_DIRECTIONS


def _string_or_none(value: object) -> str | None:
    if value is None:
        return None
    return str(value)
