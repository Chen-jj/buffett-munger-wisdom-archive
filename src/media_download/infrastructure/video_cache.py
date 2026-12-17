"""Filesystem storage for source videos shared across output roots."""

from __future__ import annotations

from dataclasses import dataclass
import errno
import os
from pathlib import Path
from shutil import copyfileobj
import stat
from uuid import uuid4

from archive_core.application import build_asset_workspace
from archive_core.domain import AssetId
from media_download.application.ports import InvalidVideoCacheError


_LINK_FALLBACK_ERRORS = {
    errno.EXDEV, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.EPERM, errno.EMLINK,
}
_READ_PERMISSIONS = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH


@dataclass(frozen=True)
class LocalVideoCacheDirectory:
    root: Path

    def find(self, asset_id: AssetId, height: int | None) -> str | None:
        path = self._path_for(asset_id, height)
        try:
            path.lstat()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise InvalidVideoCacheError(f"invalid local video cache {path}: {exc}") from exc
        _readable_video(path)
        return str(path)

    def materialize(self, cache_path: str, output_path: str) -> None:
        source = _readable_video(Path(cache_path))
        _publish_video(source, Path(output_path))

    def backfill(self, asset_id: AssetId, height: int | None, output_path: str) -> None:
        source = _readable_video(Path(output_path))
        _publish_video(source, self._path_for(asset_id, height))

    def _path_for(self, asset_id: AssetId, height: int | None) -> Path:
        name = build_asset_workspace(asset_id, Path(".")).name
        suffix = "" if height is None else f"_{height}p"
        return self.root.resolve() / f"{name}{suffix}.mp4"


def _readable_video(path: Path) -> Path:
    """Resolve manual symlinks so publication links the underlying file."""

    try:
        source = path.resolve(strict=True)
        info = source.stat()
        if not stat.S_ISREG(info.st_mode):
            raise InvalidVideoCacheError(f"invalid local video cache {path}: not a regular file")
        if info.st_size == 0:
            raise InvalidVideoCacheError(f"invalid local video cache {path}: empty file")
        if not info.st_mode & _READ_PERMISSIONS:
            raise InvalidVideoCacheError(f"invalid local video cache {path}: no read permission")
        with source.open("rb"):
            return source
    except (OSError, RuntimeError) as exc:
        raise InvalidVideoCacheError(f"invalid local video cache {path}: {exc}") from exc


def _publish_video(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    staged_created = False
    try:
        try:
            os.link(source, staged)
            staged_created = True
        except OSError as exc:
            if exc.errno not in _LINK_FALLBACK_ERRORS:
                raise
            with source.open("rb") as incoming, staged.open("xb") as outgoing:
                staged_created = True
                copyfileobj(incoming, outgoing)
        os.replace(staged, target)
    finally:
        if staged_created:
            staged.unlink(missing_ok=True)
