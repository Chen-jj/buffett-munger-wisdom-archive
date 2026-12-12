"""Exact font gates use byte/table/measurement fakes, never system fonts."""

from dataclasses import replace
import hashlib
from types import SimpleNamespace
from io import BytesIO
import math

import pytest

from archive_core.interfaces import RenderFontSpecDTO, RenderLineMetricsDTO
from subtitle_rendering.domain.layout import UNICODE_CLASSIFICATION_VERSION
from subtitle_rendering.infrastructure import fonts
from subtitle_rendering.infrastructure.fonts import (
    ExactFontAdapter, FontValidationError, RegexGraphemeSegmenter, validate_libass_font_selection,
)


DATA = b"ttcf-test-font-bytes"


@pytest.fixture(autouse=True)
def clear_download_disable_env(monkeypatch):
    monkeypatch.delenv("SUBTITLE_RENDERING_DISABLE_FONT_DOWNLOAD", raising=False)


def face(family="HarmonyOS Sans SC", style="Medium", postscript="HarmonyOS-Sans-SC-Medium"):
    names = [SimpleNamespace(nameID=index, toUnicode=lambda value=value: value)
             for index, value in ((1, "HarmonyOS Sans SC Medium"), (4, "HarmonyOS Sans SC Medium"),
                                  (16, family), (17, style), (6, postscript))]
    cmap = {code: f"glyph{code}" for code in (*range(32, 127), ord("中"), ord("文"))}
    return {"name": SimpleNamespace(names=names), "OS/2": SimpleNamespace(usWeightClass=500),
            "cmap": SimpleNamespace(tables=[SimpleNamespace(isUnicode=lambda: True, cmap=cmap)])}


class FakeMeasurementFont:
    def __init__(self, size, name=("HarmonyOS Sans SC", "Medium")):
        self.size, self.name = size, name

    def getname(self):
        return self.name

    def getbbox(self, text):
        return -2, -3, len(text) * self.size, self.size + 2

    def getlength(self, text):
        return len(text) * self.size - 1

    def getmetrics(self):
        return self.size, 4


@pytest.fixture
def setup_font(monkeypatch, tmp_path):
    state = SimpleNamespace(faces=[face(), face(style="Bold", postscript="HarmonyOS-Sans-SC-Bold")],
                            measurement_name=("HarmonyOS Sans SC", "Medium"), calls=[])
    font_path = tmp_path / "exact-font.ttc"
    font_path.write_bytes(DATA)
    monkeypatch.setattr(fonts, "TTCollection", lambda stream: SimpleNamespace(fonts=state.faces, close=lambda: None))
    monkeypatch.setattr(fonts.features, "check_feature", lambda name: True)
    monkeypatch.setattr(fonts.features, "version", lambda name: "test-" + name)

    def truetype(stream, size, *, index, layout_engine):
        state.calls.append((stream.getvalue(), size, index, layout_engine))
        return FakeMeasurementFont(size, state.measurement_name)

    monkeypatch.setattr(fonts.ImageFont, "truetype", truetype)
    state.spec = replace(RenderFontSpecDTO(), path=str(font_path), sha256=hashlib.sha256(DATA).hexdigest())
    return state


def test_exact_font_identity_and_measurement_are_bound_to_bytes_face_and_all_engines(setup_font):
    adapter = ExactFontAdapter(setup_font.spec, ("中文 Hello",))
    identity = adapter.identity
    assert identity.spec == setup_font.spec
    assert identity.size_bytes == len(DATA)
    assert identity.postscript_name == "HarmonyOS-Sans-SC-Medium"
    tokens = identity.measurement_adapter_version.split(";")
    assert RegexGraphemeSegmenter.version in tokens
    assert UNICODE_CLASSIFICATION_VERSION in tokens
    assert f"Pillow={fonts.PIL.__version__}" in tokens
    assert f"fontTools={fonts.fontTools.__version__}" in tokens
    assert "freetype2=test-freetype2" in tokens and "harfbuzz=test-harfbuzz" in tokens
    assert adapter.measure("中文", 30, 2, 1) == RenderLineMetricsDTO(67, 40)
    assert all(call[0] == DATA and call[2] == 0 for call in setup_font.calls)
    assert adapter.measure("中文", 30, 1.5, 0.5) == RenderLineMetricsDTO(65.5, 38.5)
    assert [call[1] for call in setup_font.calls] == [1, 30]


@pytest.mark.parametrize("mutation", (
    lambda state: setattr(state, "spec", replace(state.spec, sha256="0" * 64)),
    lambda state: setattr(state, "spec", replace(state.spec, face_index=2)),
    lambda state: setattr(state, "spec", replace(state.spec, family="Other")),
    lambda state: setattr(state, "spec", replace(state.spec, style="Bold")),
    lambda state: state.faces.append(face(style="Heavy")),
    lambda state: setattr(state, "measurement_name", ("HarmonyOS Sans SC", "Bold")),
    lambda state: state.faces[0]["name"].names.pop(),
    lambda state: state.faces[0]["name"].names.append(SimpleNamespace(nameID=6, toUnicode=lambda: "OtherPS")),
    lambda state: state.faces[0]["cmap"].tables[0].cmap.update({ord("中"): ".notdef"}),
))
def test_font_fingerprint_family_style_face_uniqueness_and_glyph_failures(setup_font, mutation):
    mutation(setup_font)
    with pytest.raises(FontValidationError):
        ExactFontAdapter(setup_font.spec, ("中文",))


def test_font_missing_file_is_controlled(setup_font, monkeypatch):
    def missing(path):
        raise FileNotFoundError()

    monkeypatch.setattr(fonts.Path, "read_bytes", missing)
    with pytest.raises(FontValidationError, match="could not be verified"):
        ExactFontAdapter(setup_font.spec, ("中文",))


def test_invalid_font_binary_is_controlled(setup_font, monkeypatch):
    def invalid(stream):
        raise fonts.TTLibError("bad font")

    monkeypatch.setattr(fonts, "TTCollection", invalid)
    with pytest.raises(FontValidationError):
        ExactFontAdapter(setup_font.spec, ("中文",))


def test_missing_shaper_cannot_silently_select_a_different_measurement_engine(setup_font, monkeypatch):
    monkeypatch.setattr(fonts.features, "check_feature", lambda name: False)
    with pytest.raises(FontValidationError, match="shaping"):
        ExactFontAdapter(setup_font.spec, ("中文",))


@pytest.mark.parametrize("text", ("emoji😀", "e\u0301", "\u2060", "\u200d", "缺"))
def test_authoritative_missing_codepoints_including_ignorable_controls_are_not_exempt(setup_font, text):
    with pytest.raises(FontValidationError, match="glyph"):
        ExactFontAdapter(setup_font.spec, (text,))


@pytest.mark.parametrize("args", (("中", True, 2, 1), ("中", 30, -1, 1), ("中", 30, 2, math.inf), ("中", 30, True, 1), ("中", 30, math.nan, 1), ("", 30, 2, 1)))
def test_measurement_parameters_are_strict(setup_font, args):
    adapter = ExactFontAdapter(setup_font.spec, ("中",))
    with pytest.raises(FontValidationError):
        adapter.measure(*args)


from tests.support.render_fonts import selection


@pytest.mark.parametrize("index", (-1, 0))
def test_libass_exact_file_and_unique_postscript_face_mapping(setup_font, index):
    adapter = ExactFontAdapter(setup_font.spec, ("中文",))
    validate_libass_font_selection(selection(adapter.identity, index), adapter.identity)


def test_merely_loading_a_font_named_fallback_does_not_mean_it_was_selected(setup_font):
    identity = ExactFontAdapter(setup_font.spec, ("中文",)).identity
    validate_libass_font_selection("Loading font file '/font/CJKSymbolsFallback.ttc'\n" + selection(identity), identity)


@pytest.mark.parametrize("mutation", (
    lambda text: "", lambda text: text.replace("500", "700"), lambda text: text.replace(", 500, 0)", ", 500, 1)"),
    lambda text: text.replace("exact-font.ttc", "other-font.ttc"),
    lambda text: text.replace("-1, HarmonyOS-Sans-SC-Medium", "1, HarmonyOS-Sans-SC-Medium"),
    lambda text: text.replace("HarmonyOS-Sans-SC-Medium", "HarmonyOS-Sans-SC-Bold"),
    lambda text: text.replace("fontselect:", "fontselect: unknown dialect"),
    lambda text: text + "\nGlyph 0x123 not found, selecting one more font",
    lambda text: text + "\nfailed to find any fallback with glyph 0x123",
    lambda text: text + "\nfontselect: unknown",
))
def test_actual_missing_unknown_or_different_font_evidence_is_rejected(setup_font, mutation):
    identity = ExactFontAdapter(setup_font.spec, ("中文",)).identity
    with pytest.raises(FontValidationError):
        validate_libass_font_selection(mutation(selection(identity)), identity)



@pytest.mark.parametrize("change", ("version", "dictionary"))
def test_changed_pinned_chinese_lexical_identity_fails_instead_of_falling_back(monkeypatch, change):
    fonts._chinese_tokenizer.cache_clear()
    if change == "version":
        monkeypatch.setattr(fonts.jieba, "__version__", "changed")
    else:
        monkeypatch.setattr(fonts, "JIEBA_DICTIONARY_SHA256", "0" * 64)
    with pytest.raises(FontValidationError, match="pinned Chinese lexical"):
        fonts.RegexGraphemeSegmenter().lexical_boundaries("价值")
    fonts._chinese_tokenizer.cache_clear()


def download_spec(**changes):
    return replace(RenderFontSpecDTO(), path="fonts/HarmonyOS_Sans_SC_Medium.ttf",
                   sha256=hashlib.sha256(DATA).hexdigest(), **changes)


def test_relative_font_resolution_and_verified_download(tmp_path):
    spec = download_spec()
    calls = []

    def downloader(url):
        calls.append(url)
        return BytesIO(DATA)

    target = fonts.ensure_font_file(spec, base_dir=tmp_path, downloader=downloader)
    assert target == tmp_path / spec.path
    assert target.read_bytes() == DATA
    assert calls == [spec.download_urls[0]]
    assert not list(target.parent.glob(".font-download-*"))
    assert fonts.ensure_font_file(spec, base_dir=tmp_path, downloader=lambda _: pytest.fail("downloaded existing font")) == target


def test_download_primary_failure_uses_backup(tmp_path):
    spec = download_spec()
    calls = []

    def downloader(url):
        calls.append(url)
        if len(calls) == 1:
            raise OSError("unavailable")
        return DATA

    target = fonts.ensure_font_file(spec, base_dir=tmp_path, downloader=downloader)
    assert target.read_bytes() == DATA
    assert calls == list(spec.download_urls)
    assert not list(target.parent.glob(".font-download-*"))


@pytest.mark.parametrize("failure", ("mismatch", "exception", "empty", "oversize"))
def test_failed_downloads_leave_no_target_or_temporary_files(tmp_path, monkeypatch, failure):
    spec = download_spec()
    if failure == "oversize":
        monkeypatch.setattr(fonts, "MAX_FONT_DOWNLOAD_BYTES", len(DATA) - 1)

    def downloader(url):
        if failure == "exception":
            raise OSError("unavailable")
        return {"mismatch": b"wrong bytes", "empty": b"", "oversize": DATA}[failure]

    with pytest.raises(FontValidationError, match="Failed to download"):
        fonts.ensure_font_file(spec, base_dir=tmp_path, downloader=downloader)
    target = tmp_path / spec.path
    assert not target.exists()
    assert not list(target.parent.glob(".font-download-*"))


@pytest.mark.parametrize("disabled", ("argument", "environment", "no_urls"))
def test_disabled_download_never_calls_network(tmp_path, monkeypatch, disabled):
    spec = download_spec(download_urls=() if disabled == "no_urls" else RenderFontSpecDTO().download_urls)
    if disabled == "environment":
        monkeypatch.setenv(fonts.DISABLE_FONT_DOWNLOAD_ENV, "1")
    monkeypatch.setattr(fonts.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("network used"))
    with pytest.raises(FontValidationError, match="automatic download is disabled"):
        fonts.ensure_font_file(spec, base_dir=tmp_path, allow_download=disabled != "argument",
                               downloader=lambda url: pytest.fail("downloader used"))
    with pytest.raises(FontValidationError, match="automatic download is disabled"):
        fonts.ensure_font_file(spec, base_dir=tmp_path, allow_download=disabled != "argument")


@pytest.mark.parametrize("missing", (False, True))
def test_exact_font_rejects_wrong_or_missing_weight_table(setup_font, missing):
    if missing:
        del setup_font.faces[0]["OS/2"]
    else:
        setup_font.faces[0]["OS/2"].usWeightClass = 400
    with pytest.raises(FontValidationError):
        ExactFontAdapter(setup_font.spec, ("中文",))


@pytest.mark.parametrize("weight", (400, 500))
def test_libass_accepts_configured_and_regular_weight(setup_font, weight):
    identity = ExactFontAdapter(setup_font.spec, ("中文",)).identity
    validate_libass_font_selection(selection(identity, weight=weight), identity)


def test_libass_memory_font_requires_matching_load_path(setup_font):
    identity = ExactFontAdapter(setup_font.spec, ("中文",)).identity
    evidence = selection(identity, memory=True)
    validate_libass_font_selection(evidence, identity)
    with pytest.raises(FontValidationError):
        validate_libass_font_selection(evidence.split("\n", 1)[1], identity)
    with pytest.raises(FontValidationError):
        validate_libass_font_selection(evidence.replace("exact-font.ttc", "other-font.ttc"), identity)


@pytest.mark.parametrize("weight", (300, 700))
def test_libass_rejects_other_weights(setup_font, weight):
    identity = ExactFontAdapter(setup_font.spec, ("中文",)).identity
    with pytest.raises(FontValidationError):
        validate_libass_font_selection(selection(identity, weight=weight), identity)


def test_libass_rejects_wrong_ass_font_name(setup_font):
    identity = ExactFontAdapter(setup_font.spec, ("中文",)).identity
    with pytest.raises(FontValidationError):
        validate_libass_font_selection(selection(identity).replace(identity.spec.ass_fontname, "Other"), identity)
