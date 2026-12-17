"""Explicit production download assembly and read-only completion verification."""

from dataclasses import replace
from pathlib import Path

from archive_core.application import build_asset_workspace
from archive_core.interfaces.bilingual import MediaBoundaryDTO
from infrastructure.infrastructure.artifacts import read_json, write_json
from infrastructure.infrastructure.config import default_config_path, load_yaml_config
from infrastructure.infrastructure.process import run_process
from .media_boundary import probe_video_boundary
from media_download.application import DownloadAssetVideoService
from media_download.domain import DownloadPolicy, MediaRef, DownloadInput
from .artifacts import LocalDownloadArtifactStore
from .checksum import Sha256ChecksumCalculator
from .resolver import build_default_resolver_registry
from .video_cache import LocalVideoCacheDirectory
from .yt_dlp import YtDlpDownloader


class LocalDownloadHandler:
    def __init__(self, *, output_root, service=None, process_runner=None,
                 config_path=None, video_cache_dir=None, disable_video_cache=False):
        self.root = str(Path(output_root).resolve())
        self.process = process_runner or run_process
        self.config_path = Path(config_path) if config_path is not None else default_config_path()
        self.video_cache_dir = video_cache_dir
        self.disable_video_cache = disable_video_cache
        self.service = service or DownloadAssetVideoService(
            build_default_resolver_registry(), YtDlpDownloader(process_runner=self.process),
            Sha256ChecksumCalculator(), LocalDownloadArtifactStore(), self.root)

    def _download_config(self):
        config = load_yaml_config(self.config_path).get("download", {})
        if not isinstance(config, dict):
            raise ValueError("download configuration must be a mapping")
        return config

    def _video_cache(self, config):
        if self.disable_video_cache:
            return None
        if self.video_cache_dir is not None:
            return LocalVideoCacheDirectory(Path(self.video_cache_dir))
        cache_dir = config.get("cache_dir", "cache/videos")
        if cache_dir is None:
            return None
        if not isinstance(cache_dir, str) or not cache_dir.strip():
            raise ValueError("download.cache_dir must be a non-empty path or null")
        return LocalVideoCacheDirectory(self.config_path.resolve().parent / cache_dir)

    def inspect_cache(self, command):
        if self.disable_video_cache:
            return None
        config = self._download_config() if self.video_cache_dir is None else {}
        cache = self._video_cache(config)
        return cache.find(command.asset_id, command.height) if cache is not None else None

    def verify(self, command):
        workspace = build_asset_workspace(command.asset_id, self.root)
        source = DownloadInput(command.asset_id, MediaRef.from_dict(read_json(workspace / "media_ref.json")))
        artifact = self.service._validate_existing_artifact(source, str(workspace / "video.mp4"), str(workspace / "download_manifest.json"))
        if command.height is not None and artifact.format_selector != f"best[ext=mp4][height={command.height}]":
            raise ValueError("downloaded media selector changed")
        if command.prepare_boundary:
            boundary = MediaBoundaryDTO.from_dict(read_json(workspace / "media_boundary.json"))
            if boundary.video_sha256 != artifact.checksum_value:
                raise ValueError("media boundary belongs to another video")
        return artifact

    def handle(self, command):
        config = self._download_config()
        defaults = DownloadPolicy()
        selector = config.get("format", defaults.format_selector) if command.height is None else f"best[ext=mp4][height={command.height}]"
        service = replace(self.service, video_cache=self._video_cache(config))
        result = service.execute_asset(command.asset_id, DownloadPolicy(
            format_selector=selector, fallback_format="", retries=config.get("retries", defaults.retries),
            rate_limit=config.get("rate_limit"), height=command.height))
        if command.prepare_boundary:
            workspace = build_asset_workspace(command.asset_id, self.root)
            boundary_path = workspace / "media_boundary.json"
            if not boundary_path.exists():
                boundary, _ = probe_video_boundary(workspace / "video.mp4", self.process)
                write_json(boundary_path, boundary.to_dict())
        self.verify(command)
        return result
