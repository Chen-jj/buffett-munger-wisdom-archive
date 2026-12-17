"""Exercise cache configuration and receipts through the offline CLI."""

import json
from pathlib import Path

import pytest

from acquisition.infrastructure import cnbc
from acquisition.infrastructure.http import RequestsHttpClient as AcquisitionHttp
from archive_core.application import build_asset_workspace
from archive_core.domain import AssetId
from cli.interfaces import cli
from infrastructure.infrastructure.process import ProcessResult
from media_download.infrastructure.composition import LocalDownloadHandler
from media_download.infrastructure.http import RequestsHttpClient as PlaybackHttp
from orchestration.infrastructure import composition
from orchestration.interfaces import StageInspection


ASSET = AssetId("cnbc", "2000", "morning")
LOCATOR = "cnbc:2000"
YEAR_PAGE = "https://buffett.cnbc.com/2000-berkshire-hathaway-annual-meeting/"
PAGE = "https://buffett.cnbc.com/video/2000/morning.html"
PLAYBACK = "https://cdn.example.com/cnbc/video.m3u8"
PAYLOAD = b"offline downloader payload"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@pytest.fixture
def pipeline(tmp_path, monkeypatch, capsys):
    calls = {"acquisition": [], "playback": [], "download": []}
    pages = {
        YEAR_PAGE: f'<a href="{PAGE}">Morning Session</a>',
        PAGE: (FIXTURES / "acquisition_cnbc_1994_morning.html").read_text(),
    }
    playback = (FIXTURES / "media_download_cnbc_video.html").read_text()

    def acquire(self, url):
        calls["acquisition"].append(url)
        return pages[url]

    def resolve(self, url):
        calls["playback"].append(url)
        assert url == PAGE
        return playback

    def process(argv, **kwargs):
        argv = tuple(argv)
        if argv == ("yt-dlp", "--version"):
            return ProcessResult(argv, 0, "offline\n", "")
        if argv[0] == "yt-dlp":
            calls["download"].append(argv)
            assert argv[-1] == PLAYBACK
            Path(argv[argv.index("-o") + 1]).write_bytes(PAYLOAD)
            return ProcessResult(argv, 0, "", "")
        assert "-show_frames" in argv
        assert Path(argv[-1]).stat().st_size > 0
        probe = {"format": {"duration": "0.080"}, "streams": [{"width": 640, "height": 360}],
                 "frames": [{"best_effort_timestamp_time": time} for time in ("0", "0.04")]}
        return ProcessResult(argv, 0, json.dumps(probe), "")

    monkeypatch.setattr(AcquisitionHttp, "get_text", acquire)
    monkeypatch.setattr(PlaybackHttp, "get_text", resolve)
    monkeypatch.setattr(cnbc.CnbcCrawler, "_sleep", lambda self: None)
    monkeypatch.setattr(composition, "run_process", process)

    real_inspect, real_run = composition.ProductionStage.inspect, composition.ProductionStage.run

    def inspect(stage, command):
        if stage.name in {"acquisition", "media_download"}:
            return real_inspect(stage, command)
        if stage.name == "subtitle_rendering" and not (stage._workspace(command) / "video_中文字幕.mp4").exists():
            return StageInspection("absent")
        return StageInspection("verified", {stage.name: "offline-stage"})

    def run(stage, command):
        if stage.name in {"acquisition", "media_download"}:
            return real_run(stage, command)
        if stage.name == "subtitle_rendering":
            path = stage._workspace(command) / "video_中文字幕.mp4"
            path.write_bytes(b"offline render")
            (path.parent / "subtitle_rendering_manifest.json").write_text(
                json.dumps({"outputs": {"video": {"path": path.name}}})
            )
            return {"status": "succeeded", "video_path": str(path)}
        return {"status": "reused"}

    monkeypatch.setattr(composition.ProductionStage, "inspect", inspect)
    monkeypatch.setattr(composition.ProductionStage, "run", run)
    monkeypatch.setattr(composition.ProductionStage, "refresh_r7", lambda *args, **kwargs: {"status": "reused"})
    model = tmp_path / "models"
    model.mkdir()

    def invoke(subcommand, root, config, *options, exit_code=0):
        args = [subcommand, "--asset-id", ASSET.value, "--output-root", str(root),
                "--config", str(config), "--json", *options]
        if subcommand == "prepare":
            args += ["--locator", LOCATOR, "--model-bundle", str(model)]
        actual = cli.main(args)
        captured = capsys.readouterr()
        assert actual == exit_code, captured.err or captured.out
        return json.loads(captured.out)

    return invoke, calls


def _config(path, cache_line):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'download:\n  format: "full-source"\n  retries: 7\n  rate_limit: null\n{cache_line}')
    return path


def _download_stage(payload):
    return next(stage for stage in payload["stages"] if stage["stage"] == "media_download")


@pytest.mark.parametrize(("cache_line", "relative_cache"), [
    ("  cache_dir: tapes\n", "tapes"), ("", "cache/videos"),
])
def test_cli_cache_hit_planning_and_handoff(tmp_path, pipeline, monkeypatch, cache_line, relative_cache):
    invoke, calls = pipeline
    root = tmp_path / "fresh"
    workspace = build_asset_workspace(ASSET, root)
    config = _config(tmp_path / "config" / "download.yaml", cache_line)
    cached = config.parent / relative_cache / f"{workspace.name}.mp4"
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"manually placed video")

    planned = _download_stage(invoke("prepare", root, config, "--dry-run"))
    assert planned["action"] == "execute"
    assert f"local video cache hit: {cached}" in planned["reason"]
    assert not root.exists()
    assert not any(calls.values())

    prepared = invoke("prepare", root, config)
    download = _download_stage(prepared)
    assert download["status"] == "succeeded"
    assert download["counts"]["download_calls"] == 0
    assert calls == {"acquisition": [YEAR_PAGE, PAGE], "playback": [], "download": []}
    assert (workspace / "video.mp4").samefile(cached)
    manifest = json.loads((workspace / "download_manifest.json").read_bytes())
    assert manifest["schema_version"] == "media-download.manifest.1"
    assert manifest["media"] == {"kind": "page_url", "ref_value": PAGE, "resolved_url": PAGE}
    assert manifest["download"]["downloader"] == {"name": "local-cache", "version": "1"}
    boundary = json.loads((workspace / "media_boundary.json").read_bytes())
    assert boundary["video_sha256"] == manifest["artifact"]["checksum"]["value"]

    def forbid_cache(*args, **kwargs):
        pytest.fail("render or verify inspected the video cache")

    monkeypatch.setattr(LocalDownloadHandler, "inspect_cache", forbid_cache)
    replaced = _config(tmp_path / "replaced.yaml", "  cache_dir: a-different-cache\n")
    rendered = invoke("render", root, replaced)
    assert rendered["input_identity"] == prepared["input_identity"]
    assert _download_stage(rendered)["action"] == "verify_reuse"
    assert (workspace / "video_中文字幕.mp4").is_file()

    def snapshot():
        return {path: (path.read_bytes(), path.stat().st_mtime_ns)
                for path in workspace.rglob("*") if path.is_file()}

    before = snapshot()
    disabled = _config(tmp_path / "disabled.yaml", "  cache_dir: null\n")
    verified = invoke("verify", root, disabled)
    assert _download_stage(verified)["status"] == "verified"
    assert snapshot() == before
    absent_root = tmp_path / "absent"
    absent = invoke("verify", absent_root, replaced, "--locator", LOCATOR)
    assert _download_stage(absent)["status"] == "absent"
    assert not absent_root.exists()


def test_cli_download_backfills_and_reuses_in_new_output_root(tmp_path, pipeline):
    invoke, calls = pipeline
    config = _config(tmp_path / "custom.yaml", "  cache_dir: null\n")
    cache_dir = tmp_path / "explicit"
    first, second, sample = (tmp_path / name for name in ("first", "second", "sample"))
    workspace = build_asset_workspace(ASSET, first)
    cached = cache_dir / f"{workspace.name}.mp4"
    assert not cache_dir.exists()
    options = ("--video-cache", str(cache_dir))
    initial = _download_stage(invoke("prepare", first, config, *options))
    assert initial["counts"]["download_calls"] == 1
    assert cached.samefile(workspace / "video.mp4")
    assert list(cache_dir.iterdir()) == [cached]
    assert calls["playback"] == [PAGE]
    argv, = calls["download"]
    assert argv[argv.index("-f") + 1] == "full-source"
    assert argv[argv.index("--retries") + 1] == "7"

    reused = _download_stage(invoke("prepare", second, config, *options))
    assert reused["counts"]["download_calls"] == 0
    assert (build_asset_workspace(ASSET, second) / "video.mp4").samefile(cached)
    assert len(calls["playback"]) == len(calls["download"]) == 1

    limited = _download_stage(invoke("prepare", sample, config, *options, "--download-height", "360"))
    assert limited["counts"]["download_calls"] == 1
    assert calls["download"][-1][2] == "best[ext=mp4][height=360]"
    assert (cache_dir / f"{workspace.name}_360p.mp4").samefile(build_asset_workspace(ASSET, sample) / "video.mp4")
    assert cached.samefile(workspace / "video.mp4")

    for label, expected_cache, height_option in (
        ("default-again", cached, ()),
        ("sample-again", cache_dir / f"{workspace.name}_360p.mp4", ("--download-height", "360")),
    ):
        fresh = tmp_path / label
        stage = _download_stage(invoke("prepare", fresh, config, *options, *height_option))
        assert stage["counts"]["download_calls"] == 0
        assert (build_asset_workspace(ASSET, fresh) / "video.mp4").samefile(expected_cache)
    assert len(calls["playback"]) == len(calls["download"]) == 2


@pytest.mark.parametrize("disable_by_flag", [True, False])
def test_cli_invalid_cache_blocks_before_acquisition_and_can_be_disabled(tmp_path, pipeline, disable_by_flag):
    invoke, calls = pipeline
    root = tmp_path / "fresh"
    config = _config(tmp_path / "custom.yaml", "")
    cache_dir = tmp_path / "cache" / "videos"
    cache_dir.mkdir(parents=True)
    cached = cache_dir / f"{build_asset_workspace(ASSET, root).name}.mp4"
    cached.touch()
    for options in (("--dry-run",), ()):
        blocked = invoke("prepare", root, config, *options, exit_code=3)
        plan = blocked if options else blocked["plan"]
        stage = _download_stage(plan)
        assert stage["action"] == "blocked"
        assert str(cached) in stage["reason"]
        assert not root.exists()
        assert not any(calls.values())

    before = cached.stat()
    options = ("--no-video-cache",) if disable_by_flag else ()
    if not disable_by_flag:
        _config(config, "  cache_dir: null\n")
    stage = _download_stage(invoke("prepare", root, config, *options))
    assert stage["counts"]["download_calls"] == 1
    assert cached.stat().st_mtime_ns == before.st_mtime_ns
    assert cached.stat().st_size == 0
    assert list(cache_dir.iterdir()) == [cached]
