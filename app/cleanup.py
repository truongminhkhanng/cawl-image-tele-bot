"""Conservative filesystem cleanup helpers."""

from __future__ import annotations

import asyncio
import os
import shutil
import time
from pathlib import Path

from app.security import is_path_within


MEDIA_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp", ".tif", ".tiff", ".heic",
    ".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v", ".flv", ".ts",
    ".mp3", ".m4a", ".ogg", ".wav", ".flac", ".opus",
}
IGNORED_EXTENSIONS = {".part", ".tmp", ".json", ".ytdl"}


class UnsafePathError(ValueError):
    """Raised when a path escapes an authorized root."""


def validate_downloaded_file(path: Path, job_dir: Path) -> Path:
    """Resolve and validate a completed media file emitted by gallery-dl."""
    root = job_dir.resolve()
    if path.is_symlink():
        raise UnsafePathError("Symbolic link is not accepted")
    try:
        resolved = path.resolve(strict=True)
    except (FileNotFoundError, OSError) as exc:
        raise UnsafePathError("Downloaded path does not exist") from exc
    if not is_path_within(resolved, root):
        raise UnsafePathError("Downloaded path escaped the job directory")
    if not resolved.is_file() or resolved.suffix.lower() in IGNORED_EXTENSIONS:
        raise UnsafePathError("Downloaded path is not a completed media file")
    if resolved.suffix.lower() not in MEDIA_EXTENSIONS:
        raise UnsafePathError("Downloaded file type is not allowed")
    return resolved


async def wait_for_stable_file(path: Path, checks: int = 2, delay: float = 0.2) -> int:
    """Wait until a completed file size remains unchanged."""
    previous = -1
    for _ in range(checks + 1):
        stat = await asyncio.to_thread(path.stat)
        if stat.st_size == previous:
            return stat.st_size
        previous = stat.st_size
        await asyncio.sleep(delay)
    raise OSError("File size did not stabilize")


def directory_usage(root: Path) -> tuple[int, int]:
    """Count regular files and bytes without following symlinks."""
    count = 0
    size = 0
    if not root.exists() or root.is_symlink():
        return count, size
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [name for name in dirs if not (Path(current) / name).is_symlink()]
        for name in files:
            path = Path(current) / name
            try:
                stat = path.stat(follow_symlinks=False)
            except (FileNotFoundError, OSError):
                continue
            count += 1
            size += stat.st_size
    return count, size


def remove_job_directory(job_dir: Path, jobs_root: Path) -> None:
    """Remove one confined job directory without following symlinks."""
    root = jobs_root.resolve()
    candidate = job_dir.absolute()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise UnsafePathError("Refusing to clean outside jobs root") from exc
    if candidate == root:
        raise UnsafePathError("Refusing to clean outside jobs root")
    if job_dir.is_symlink():
        job_dir.unlink(missing_ok=True)
        return
    if job_dir.exists() and not is_path_within(job_dir, root):
        raise UnsafePathError("Refusing to clean a directory that resolves outside jobs root")
    if job_dir.exists() and not job_dir.is_dir():
        job_dir.unlink(missing_ok=True)
    elif job_dir.exists():
        shutil.rmtree(job_dir)
    parent = job_dir.parent
    if is_path_within(parent, root):
        try:
            parent.rmdir()
        except OSError:
            pass


def cleanup_stale_jobs(jobs_root: Path, stale_hours: float) -> int:
    """Delete stale job directories at startup, never following symlinks."""
    root = jobs_root.resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    threshold = time.time() - stale_hours * 3600
    removed = 0
    for user_dir in root.iterdir():
        if user_dir.is_symlink():
            user_dir.unlink(missing_ok=True)
            removed += 1
            continue
        if not user_dir.is_dir():
            continue
        for job_dir in user_dir.iterdir():
            try:
                modified = job_dir.stat(follow_symlinks=False).st_mtime
            except OSError:
                continue
            if modified < threshold:
                remove_job_directory(job_dir, root)
                removed += 1
    return removed
