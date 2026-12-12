"""Exact local font bytes, TTC face verification and deterministic measurements."""

from __future__ import annotations

from io import BytesIO
from functools import lru_cache
import hashlib
from http.client import HTTPException
import math
import os
from pathlib import Path
import re
import tempfile
from typing import BinaryIO, Callable, Iterable
import urllib.request

import fontTools
from fontTools.ttLib import TTCollection, TTFont, TTLibError
import PIL
from PIL import ImageFont, features
import regex
import jieba

from archive_core.interfaces import RenderFontIdentityDTO, RenderFontSpecDTO, RenderLineMetricsDTO, resolve_font_path
from subtitle_rendering.domain.layout import UNICODE_CLASSIFICATION_VERSION


class FontValidationError(ValueError):
    category = "font_invalid"


JIEBA_VERSION = "0.42.1"
JIEBA_DICTIONARY_SHA256 = "7197c3211ddd98962b036cdf40324d1ea2bfaa12bd028e68faa70111a88e12a8"
DISABLE_FONT_DOWNLOAD_ENV = "SUBTITLE_RENDERING_DISABLE_FONT_DOWNLOAD"
MAX_FONT_DOWNLOAD_BYTES = 64 * 1024 * 1024


def ensure_font_file(spec: RenderFontSpecDTO, *, allow_download: bool = True, base_dir: Path | None = None,
                     downloader: Callable[[str], bytes | BinaryIO] | None = None, timeout: float = 60.0) -> Path:
    target = resolve_font_path(spec.path, base_dir=base_dir)
    if target.is_file():
        return target
    if target.exists() or target.is_symlink():
        raise FontValidationError("The configured font path is not a regular file.")
    if not allow_download or os.environ.get(DISABLE_FONT_DOWNLOAD_ENV) == "1" or not spec.download_urls:
        raise FontValidationError("The exact local font is missing and automatic download is disabled.")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise FontValidationError("Failed to download and verify the exact configured font.") from error
    for url in spec.download_urls:
        try:
            with tempfile.TemporaryDirectory(dir=target.parent, prefix=".font-download-") as tmp_dir:
                tmp_file = Path(tmp_dir) / target.name
                response = downloader(url) if downloader is not None else urllib.request.urlopen(
                    urllib.request.Request(url, headers={"User-Agent": "buffett-munger-wisdom-archive/font-fetch"}), timeout=timeout)
                source = BytesIO(response) if isinstance(response, bytes) else response
                digest = hashlib.sha256()
                total_bytes = 0
                try:
                    with tmp_file.open("wb") as stream:
                        while chunk := source.read(1024 * 1024):
                            total_bytes += len(chunk)
                            if total_bytes > MAX_FONT_DOWNLOAD_BYTES:
                                raise ValueError("Font download exceeds the size limit.")
                            digest.update(chunk)
                            stream.write(chunk)
                        stream.flush()
                        os.fsync(stream.fileno())
                finally:
                    close = getattr(source, "close", None)
                    if close is not None:
                        close()
                if total_bytes and digest.hexdigest() == spec.sha256:
                    os.replace(tmp_file, target)
                    return target
        except (OSError, HTTPException, ValueError, TypeError):
            continue
    raise FontValidationError("Failed to download and verify the exact configured font.")


@lru_cache(maxsize=1)
def _chinese_tokenizer():
    path = Path(jieba.__file__).with_name("dict.txt")
    try:
        with path.open("rb") as stream:
            data = stream.read()
    except OSError as error:
        raise FontValidationError("The pinned Chinese lexical dictionary is unavailable.") from error
    if jieba.__version__ != JIEBA_VERSION or hashlib.sha256(data).hexdigest() != JIEBA_DICTIONARY_SHA256:
        raise FontValidationError("The pinned Chinese lexical dictionary or library differs.")
    tokenizer = jieba.Tokenizer()
    # Build from verified bytes rather than jieba's mutable on-disk cache/user dictionary.
    tokenizer.FREQ, tokenizer.total = tokenizer.gen_pfdict(BytesIO(data))
    tokenizer.initialized = True
    return tokenizer


class RegexGraphemeSegmenter:
    version = (f"unicode-grapheme.regex-{regex.__version__}.v1+chinese-lexical.jieba-{JIEBA_VERSION}"
               f"-HMMFalse-{JIEBA_DICTIONARY_SHA256}.v1")

    def boundaries(self, text: str) -> tuple[int, ...]:
        if not isinstance(text, str):
            raise ValueError("grapheme segmentation requires text")
        return (0, *(match.end() for match in regex.finditer(r"\X", text)))

    def lexical_boundaries(self, text: str) -> tuple[int, ...]:
        if not isinstance(text, str):
            raise ValueError("Chinese lexical segmentation requires text")
        return tuple(sorted({0, len(text), *(end for _, _, end in _chinese_tokenizer().tokenize(text, HMM=False))}))


def _names(face: TTFont, name_id: int) -> frozenset[str]:
    return frozenset(record.toUnicode() for record in face["name"].names if record.nameID == name_id)


def _measurement_version() -> str:
    if not features.check_feature("raqm"):
        raise FontValidationError("The required deterministic font shaping adapter is unavailable.")
    versions = ["pillow-raqm-envelope.v1", "ass-alpha-inset-outline-shadow-one-pixel.v1",
                f"Pillow={PIL.__version__}", f"fontTools={fontTools.__version__}"]
    versions.extend(f"{name}={features.version(name)}" for name in ("freetype2", "raqm", "harfbuzz", "fribidi"))
    return ";".join((*versions, RegexGraphemeSegmenter.version, UNICODE_CLASSIFICATION_VERSION))


class ExactFontAdapter:
    def __init__(self, spec: RenderFontSpecDTO, texts: Iterable[str], *, allow_download: bool = True,
                 base_dir: Path | None = None, downloader=None) -> None:
        if not isinstance(spec, RenderFontSpecDTO):
            raise FontValidationError("An exact font specification is required.")
        self._fonts: dict[int, ImageFont.FreeTypeFont] = {}
        try:
            self.resolved_path = ensure_font_file(spec, allow_download=allow_download, base_dir=base_dir, downloader=downloader)
            self._data = self.resolved_path.read_bytes()
            if not self._data or hashlib.sha256(self._data).hexdigest() != spec.sha256:
                raise FontValidationError("The exact font file fingerprint does not match.")
            if self._data[:4] == b"ttcf":
                collection = TTCollection(BytesIO(self._data))
                faces = collection.fonts
            else:
                collection = None
                faces = [TTFont(BytesIO(self._data))]
            try:
                if spec.face_index >= len(faces):
                    raise FontValidationError("The configured font face does not exist.")
                face = faces[spec.face_index]
                families = _names(face, 16) or _names(face, 1)
                styles = _names(face, 17) or _names(face, 2)
                if spec.family not in families or spec.style not in styles:
                    raise FontValidationError("The exact font face family or style does not match.")
                if spec.ass_fontname not in (_names(face, 1) | _names(face, 4) | _names(face, 16)):
                    raise FontValidationError("The exact font ASS name does not match.")
                if "OS/2" not in face or face["OS/2"].usWeightClass != spec.weight:
                    raise FontValidationError("The exact font weight does not match.")
                postscript_names = _names(face, 6)
                if len(postscript_names) != 1:
                    raise FontValidationError("The exact font face has no unique PostScript identity.")
                postscript_name = next(iter(postscript_names))
                if [index for index, item in enumerate(faces) if postscript_name in _names(item, 6)] != [spec.face_index]:
                    raise FontValidationError("The PostScript name does not uniquely identify the configured face.")
                self._glyphs = {codepoint for table in face["cmap"].tables if table.isUnicode()
                                for codepoint, glyph in table.cmap.items() if glyph != ".notdef"}
            finally:
                if collection is not None:
                    collection.close()
                else:
                    faces[0].close()
            self.identity = RenderFontIdentityDTO(spec, len(self._data), _measurement_version(), postscript_name)
            self.validate_glyphs(texts)
            # Force the exact bytes/face through the measurement engine now, not at first cue.
            self._font(1)
        except FontValidationError:
            raise
        except (OSError, ValueError, KeyError, IndexError, TypeError, TTLibError) as error:
            raise FontValidationError("The exact local font could not be verified.") from error

    def validate_glyphs(self, texts: Iterable[str]) -> None:
        for text in texts:
            if not isinstance(text, str):
                raise FontValidationError("Glyph validation requires authoritative text.")
            if any(ord(character) not in self._glyphs for character in text):
                raise FontValidationError("The exact font face lacks an authoritative text glyph.")

    def _font(self, size: int) -> ImageFont.FreeTypeFont:
        if size not in self._fonts:
            font = ImageFont.truetype(BytesIO(self._data), size, index=self.identity.spec.face_index,
                                      layout_engine=ImageFont.Layout.RAQM)
            if font.getname() != (self.identity.spec.family, self.identity.spec.style):
                raise FontValidationError("The measurement engine selected a different font face.")
            self._fonts[size] = font
        return self._fonts[size]

    def measure(self, text: str, font_size: int, outline_width: int | float, shadow: int | float) -> RenderLineMetricsDTO:
        if type(font_size) is not int or font_size < 1:
            raise FontValidationError("Invalid fixed font measurement parameters.")
        for value in (outline_width, shadow):
            if type(value) not in (int, float) or (type(value) is float and not math.isfinite(value)) or value < 0:
                raise FontValidationError("Invalid fixed font measurement parameters.")
        if not isinstance(text, str) or not text.strip():
            raise FontValidationError("Font measurement requires a non-empty logical line.")
        self.validate_glyphs((text,))
        try:
            font = self._font(font_size)
            left, top, right, bottom = font.getbbox(text)
            ascent, descent = font.getmetrics()
            allowance = 2 * outline_width + shadow
            return RenderLineMetricsDTO(max(font.getlength(text), right) - min(0, left) + allowance,
                                        max(font_size, ascent + descent, bottom - top) + allowance)
        except (OSError, ValueError) as error:
            raise FontValidationError("The exact font measurement failed.") from error


_FONT_SELECTION = re.compile(r"fontselect: \((.+), (-?\d+), (-?\d+)\) -> (.+), (-?\d+), ([^\r\n]+)$")


def validate_libass_font_selection(stderr: str, identity: RenderFontIdentityDTO, *, base_dir: Path | None = None) -> None:
    """CoreText's -1 face is accepted only with the independently unique PS mapping."""
    selections = [line for line in stderr.splitlines() if "fontselect:" in line]
    if not selections:
        raise FontValidationError("The actual renderer supplied no exact font selection evidence.")
    if re.search(r"failed to find.*fallback|selecting.*fallback|glyph .* not found", stderr, re.IGNORECASE):
        raise FontValidationError("The actual renderer reported font fallback or a missing glyph.")
    expected_path = resolve_font_path(identity.spec.path, base_dir=base_dir).resolve()
    loaded_paths = {Path(path).resolve() for path in re.findall(r"Loading font file '(.+)'", stderr)}
    for line in selections:
        match = _FONT_SELECTION.search(line)
        if match is None:
            raise FontValidationError("The actual font selection evidence is not recognized.")
        family, weight, italic, target, index, postscript_name = match.groups()
        if (family != identity.spec.ass_fontname or int(weight) not in (400, identity.spec.weight) or italic != "0"
                or not (Path(target).resolve() == expected_path
                        or (target == identity.postscript_name and expected_path in loaded_paths))
                or int(index) not in (-1, identity.spec.face_index)
                or postscript_name != identity.postscript_name):
            raise FontValidationError("The actual renderer selected a different exact font face.")
