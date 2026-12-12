"""Exercise the public R7 audit with offline ffprobe and FFmpeg responses."""

import json

import pytest

from infrastructure.infrastructure.process import ProcessResult
from subtitle_rendering.interfaces import RenderedMediaAuditResult, audit_rendered_media


SOURCE_HASH = "0a" * 32
RENDERED_HASH = "ab" * 32


@pytest.fixture
def audit_case(tmp_path):
    return AuditCase(tmp_path)


class AuditCase:
    def __init__(self, directory):
        self.source = directory / "source with spaces.mp4"
        self.rendered = directory / "rendered with spaces.mp4"
        self.calls = []
        self.source_streams = [
            {"codec_type": "video", "pix_fmt": "yuv444p", "color_range": "pc"},
            {"codec_type": "audio", "duration": "12.345678"},
            {"codec_type": "audio", "duration": "11.400000"},
        ]
        self.rendered_streams = [
            {"codec_type": "video", "pix_fmt": "yuv420p", "color_range": "tv"},
            {"codec_type": "audio", "duration": "12.345678"},
            {"codec_type": "audio", "duration": "11.4"},
        ]
        self.overrides = {}

    def probe_command(self, path):
        return ("test-ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path))

    def hash_command(self, path):
        return ("test-ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-vn", "-sn", "-dn", "-map", "0:a",
                "-c:a", "copy", "-f", "hash", "-hash", "sha256", "-")

    def run(self, argv, **kwargs):
        command = tuple(argv)
        self.calls.append(command)
        responses = {
            self.probe_command(self.source): (0, json.dumps({"streams": self.source_streams, "format": {}}), ""),
            self.probe_command(self.rendered): (0, json.dumps({"streams": self.rendered_streams, "format": {}}), ""),
            self.hash_command(self.source): (0, f"SHA256={SOURCE_HASH}\n", ""),
            self.hash_command(self.rendered): (0, f"SHA256={SOURCE_HASH.upper()}\n", ""),
        }
        assert command in responses
        response = self.overrides.get(command, responses[command])
        if isinstance(response, Exception):
            raise response
        return ProcessResult(command, *response)

    def audit(self):
        return audit_rendered_media(source_video_path=self.source, rendered_video_path=str(self.rendered),
                                    process_runner=self.run, ffprobe_executable="test-ffprobe",
                                    ffmpeg_executable="test-ffmpeg")


def assert_failed(result, *codes):
    assert result.r7_passed is False
    assert result.r7_status == "failed"
    assert {finding["code"] for finding in result.findings} == set(codes)
    for finding in result.findings:
        assert set(finding) == {"rule_id", "code", "severity", "cue_id", "start_ms", "end_ms", "reason"}
        assert finding["rule_id"] == "R7"
        assert finding["severity"] == "error"
        assert finding["cue_id"] is finding["start_ms"] is finding["end_ms"] is None
        assert isinstance(finding["reason"], str) and finding["reason"]


def test_audit_passes_limited_range_yuv420p_with_all_audio_streams_preserved(audit_case):
    result = audit_case.audit()

    assert result == RenderedMediaAuditResult(
        True, "passed", (), "tv", "yuv420p", True, True, SOURCE_HASH, SOURCE_HASH, str(audit_case.rendered),
    )
    assert audit_case.calls == [audit_case.probe_command(audit_case.source), audit_case.probe_command(audit_case.rendered),
                                audit_case.hash_command(audit_case.source), audit_case.hash_command(audit_case.rendered)]
    assert list(audit_case.source.parent.iterdir()) == []


@pytest.mark.parametrize(("field", "value", "code"), [
    ("color_range", "pc", "color_range"), ("color_range", None, "color_range"),
    ("pix_fmt", "yuv444p", "pixel_format"), ("pix_fmt", None, "pixel_format"),
])
def test_audit_reports_rendered_video_format_anomalies(audit_case, field, value, code):
    audit_case.rendered_streams[0][field] = value

    result = audit_case.audit()

    assert_failed(result, code)
    assert getattr(result, code) == value
    assert result.audio_hash_match is result.audio_duration_match is True


def test_audit_reports_audio_hash_mismatch(audit_case):
    audit_case.overrides[audit_case.hash_command(audit_case.rendered)] = (0, f"SHA256={RENDERED_HASH}", "")

    result = audit_case.audit()

    assert_failed(result, "audio_hash_mismatch")
    assert result.audio_hash_match is False
    assert result.audio_duration_match is True
    assert (result.source_audio_sha256, result.rendered_audio_sha256) == (SOURCE_HASH, RENDERED_HASH)


@pytest.mark.parametrize("duration", ["11.400001", "N/A", "NaN", None])
def test_audit_reports_missing_or_mismatched_duration_in_any_audio_stream(audit_case, duration):
    stream = audit_case.rendered_streams[-1]
    if duration is None:
        stream.pop("duration")
    else:
        stream["duration"] = duration

    result = audit_case.audit()

    assert_failed(result, "audio_duration")
    assert result.audio_hash_match is True
    assert result.audio_duration_match is False


@pytest.mark.parametrize("remaining_count", [0, 1])
def test_audit_reports_audio_stream_count_mismatch(audit_case, remaining_count):
    del audit_case.rendered_streams[1 + remaining_count:]

    result = audit_case.audit()

    assert_failed(result, "audio_stream_count")
    assert result.audio_hash_match is result.audio_duration_match is False
    assert result.source_audio_sha256 is result.rendered_audio_sha256 is None
    assert all(command[0] == "test-ffprobe" for command in audit_case.calls)


def test_audit_passes_silent_media_without_hashing(audit_case):
    del audit_case.source_streams[1:]
    del audit_case.rendered_streams[1:]

    result = audit_case.audit()

    assert result == RenderedMediaAuditResult(
        True, "passed", (), "tv", "yuv420p", None, None, None, None, str(audit_case.rendered),
    )
    assert len(audit_case.calls) == 2
    assert all(command[0] == "test-ffprobe" for command in audit_case.calls)


@pytest.mark.parametrize("response", [FileNotFoundError("ffprobe"), ValueError("embedded null byte"),
                                      (2, "", "probe failed"), (0, "bad JSON", ""),
                                      (0, '{"streams":[null],"format":{}}', "")])
def test_audit_reports_probe_failures(audit_case, response):
    audit_case.overrides[audit_case.probe_command(audit_case.source)] = response

    result = audit_case.audit()

    assert_failed(result, "probe_failed")
    assert result.rendered_video_path == str(audit_case.rendered)
    assert all(command[0] == "test-ffprobe" for command in audit_case.calls)


def test_audit_reports_absent_rendered_video_stream(audit_case):
    audit_case.rendered_streams.pop(0)

    result = audit_case.audit()

    assert_failed(result, "video_stream_missing")
    assert result.color_range is result.pixel_format is None


@pytest.mark.parametrize("response", [(1, "", "hash failed"), (124, b"", b"hash timed out"),
                                      (0, f"SHA256={RENDERED_HASH[:-1]}", "")])
def test_audit_reports_hash_execution_or_parse_failure(audit_case, response):
    audit_case.overrides[audit_case.hash_command(audit_case.rendered)] = response

    result = audit_case.audit()

    assert_failed(result, "audio_hash_failed")
    assert result.audio_hash_match is False
    assert result.audio_duration_match is True
    assert result.source_audio_sha256 == SOURCE_HASH
    assert result.rendered_audio_sha256 is None
