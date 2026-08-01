"""Streaming gallery-dl producer and safe direct-media fallback."""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import os
import re
import shutil
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

import aiofiles
import aiohttp

from app.cleanup import MEDIA_EXTENSIONS, directory_usage, validate_downloaded_file, wait_for_stable_file
from app.config import Settings
from app.models import DownloadResult, JobRuntime, MediaItem
from app.security import UnsafeUrlError, redact_text, redact_url, validate_public_url


LOGGER = logging.getLogger(__name__)
FILE_EVENT_PREFIX = "__GDL_FILE__"
DIRECT_NAME_PATTERN = re.compile(r"[^A-Za-z0-9._-]+")
STORAGE_SCAN_INTERVAL_SECONDS = 2.0
STORAGE_MONITOR_TICK_SECONDS = 0.5


class DownloadLimitError(RuntimeError):
    """Raised when a configured job storage limit is exceeded."""


def parse_file_event(line: str, job_dir: Path) -> Path | None:
    """Parse only the dedicated gallery-dl completion event."""
    if not line.startswith(FILE_EVENT_PREFIX):
        return None
    raw_path = line[len(FILE_EVENT_PREFIX):].strip()
    if not raw_path:
        return None
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = job_dir / candidate
    return validate_downloaded_file(candidate, job_dir)


async def terminate_process(process: asyncio.subprocess.Process, timeout: float = 5.0) -> None:
    """Terminate, reap, and if necessary kill a child process."""
    if process.returncode is not None:
        await process.wait()
        return
    try:
        process.terminate()
    except ProcessLookupError:
        await process.wait()
        return
    try:
        await asyncio.wait_for(process.wait(), timeout=timeout)
    except TimeoutError:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        await process.wait()


class GalleryDownloader:
    """Run gallery-dl and enqueue each completed file immediately."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def build_command(self, runtime: JobRuntime, cookie_path: Path | None) -> list[str]:
        command = [
            self.settings.gallery_dl_binary,
            "--config-ignore",
            "--config",
            str(self.settings.gallery_dl_config),
            "--no-input",
            "--destination",
            str(runtime.job_dir),
            "--sleep",
            self.settings.download_sleep_range,
            "--retries",
            str(self.settings.gallery_dl_retries),
            "--http-timeout",
            "30",
            "--restrict-filenames",
            "unix",
            "--no-colors",
            "--Print",
            f"after:{FILE_EVENT_PREFIX}{{_path}}",
        ]
        if cookie_path is not None:
            command.extend(("--cookies", str(cookie_path)))
        command.append(runtime.url)
        return command

    async def run(self, runtime: JobRuntime, cookie_path: Path | None) -> DownloadResult:
        if runtime.queue is None:
            raise RuntimeError("Job queue is not initialized")
        command = self.build_command(runtime, cookie_path)
        LOGGER.info("Khởi chạy gallery-dl cho %s", redact_url(runtime.url))
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=runtime.job_dir,
            env={
                "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
                "LANG": os.environ.get("LANG", "C.UTF-8"),
                "LC_ALL": os.environ.get("LC_ALL", "C.UTF-8"),
                "XDG_CACHE_HOME": str(runtime.job_dir / ".cache"),
            },
        )
        runtime.process = process
        stderr_buffer = bytearray()
        limit_error: list[str] = []

        async def read_stdout() -> None:
            assert process.stdout is not None
            async for raw_line in process.stdout:
                line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                try:
                    path = parse_file_event(line, runtime.job_dir)
                except (ValueError, OSError) as exc:
                    LOGGER.warning("Bỏ qua đường dẫn output không an toàn: %s", exc)
                    continue
                if path is None:
                    continue
                if runtime.cancel_event.is_set():
                    # Leave the file for final cleanup instead of blocking on
                    # a full queue after user cancellation or a hard limit.
                    continue
                try:
                    size = await wait_for_stable_file(path)
                except OSError as exc:
                    LOGGER.warning("File chưa ổn định, bỏ qua %s: %s", path.name, exc)
                    continue
                identity = path.resolve().relative_to(runtime.job_dir.resolve()).as_posix()
                if identity in runtime.delivered_keys:
                    runtime.stats.duplicate_skipped += 1
                    path.unlink(missing_ok=True)
                    continue
                runtime.stats.downloaded += 1
                runtime.stats.downloaded_bytes += size
                if runtime.stats.downloaded > self.settings.max_job_files:
                    limit_error.append("Job vượt quá số file cho phép.")
                    runtime.cancel_event.set()
                    continue
                if runtime.stats.downloaded_bytes > self.settings.max_job_total_bytes:
                    limit_error.append("Job vượt quá tổng dung lượng cho phép.")
                    runtime.cancel_event.set()
                    continue
                sequence = runtime.media_sequences.setdefault(
                    identity,
                    len(runtime.media_sequences) + 1,
                )
                await runtime.queue.put(
                    MediaItem(path=path, sequence=sequence, identity=identity)
                )

        async def read_stderr() -> None:
            assert process.stderr is not None
            while chunk := await process.stderr.read(8192):
                stderr_buffer.extend(chunk)
                if len(stderr_buffer) > 65536:
                    del stderr_buffer[:-65536]

        async def monitor() -> None:
            next_storage_scan = 0.0
            while process.returncode is None:
                if runtime.cancel_event.is_set():
                    await terminate_process(process)
                    return
                free_bytes = await asyncio.to_thread(lambda: shutil.disk_usage(runtime.job_dir).free)
                if free_bytes < self.settings.min_free_disk_bytes:
                    limit_error.append("VPS không còn đủ dung lượng trống an toàn.")
                now = asyncio.get_running_loop().time()
                if not limit_error and now >= next_storage_scan:
                    file_count, total_size = await asyncio.to_thread(
                        directory_usage,
                        runtime.job_dir,
                    )
                    runtime.stats.temporary_bytes = total_size
                    next_storage_scan = (
                        asyncio.get_running_loop().time()
                        + STORAGE_SCAN_INTERVAL_SECONDS
                    )
                    if file_count > self.settings.max_job_files:
                        limit_error.append("Job vượt quá số file cho phép.")
                    elif total_size > self.settings.max_job_total_bytes:
                        limit_error.append("Job vượt quá tổng dung lượng cho phép.")
                if limit_error:
                    runtime.cancel_event.set()
                    await terminate_process(process)
                    return
                try:
                    await asyncio.wait_for(
                        runtime.cancel_event.wait(),
                        timeout=STORAGE_MONITOR_TICK_SECONDS,
                    )
                except TimeoutError:
                    continue

        stdout_task = asyncio.create_task(read_stdout(), name=f"stdout-{runtime.job_id}")
        stderr_task = asyncio.create_task(read_stderr(), name=f"stderr-{runtime.job_id}")
        monitor_task = asyncio.create_task(monitor(), name=f"monitor-{runtime.job_id}")
        try:
            return_code = await process.wait()
            await asyncio.gather(stdout_task, stderr_task)
        except asyncio.CancelledError:
            runtime.cancel_event.set()
            await terminate_process(process)
            raise
        finally:
            monitor_task.cancel()
            await asyncio.gather(monitor_task, return_exceptions=True)
            for task in (stdout_task, stderr_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
            runtime.process = None
        safe_stderr = redact_text(stderr_buffer.decode("utf-8", errors="replace"))
        if safe_stderr:
            # Keep detailed text in memory for classification, but never emit
            # extractor stderr because upstream libraries may include secrets.
            LOGGER.warning("gallery-dl kết thúc với mã %d", return_code)
        return DownloadResult(
            return_code=return_code,
            stderr=safe_stderr,
            limit_error=limit_error[0] if limit_error else None,
        )


def looks_like_direct_media(url: str) -> bool:
    """Only permit fallback for URLs whose path names an allowed media type."""
    suffix = Path(unquote(urlsplit(url).path)).suffix.lower()
    return suffix in MEDIA_EXTENSIONS


def _direct_filename(url: str, content_type: str) -> str:
    raw_name = Path(unquote(urlsplit(url).path)).name
    name = DIRECT_NAME_PATTERN.sub("_", raw_name).strip("._")[:180]
    if not name or Path(name).suffix.lower() not in MEDIA_EXTENSIONS:
        extension = mimetypes.guess_extension(content_type.split(";", 1)[0].strip()) or ".bin"
        name = f"direct{extension}"
    return name


class DirectMediaDownloader:
    """SSRF-checked streaming HTTP fallback for obvious direct media URLs."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def run(self, runtime: JobRuntime) -> DownloadResult:
        if runtime.queue is None:
            raise RuntimeError("Job queue is not initialized")
        timeout = aiohttp.ClientTimeout(total=300, connect=30, sock_read=60)
        current_url = runtime.url
        if runtime.stats.downloaded + 1 > self.settings.max_job_files:
            message = "Job vượt quá số file cho phép."
            return DownloadResult(1, message, message)
        try:
            async with aiohttp.ClientSession(timeout=timeout, auto_decompress=False) as session:
                for redirect_count in range(6):
                    await validate_public_url(current_url)
                    async with session.get(current_url, allow_redirects=False) as response:
                        if response.status in {301, 302, 303, 307, 308}:
                            if redirect_count >= 5 or "Location" not in response.headers:
                                return DownloadResult(1, "Quá nhiều chuyển hướng HTTP.")
                            current_url = urljoin(current_url, response.headers["Location"])
                            continue
                        if response.status != 200:
                            return DownloadResult(1, f"HTTP {response.status}")
                        content_type = response.headers.get("Content-Type", "").lower()
                        if not content_type.startswith(("image/", "video/")):
                            return DownloadResult(1, "Direct URL không trả về ảnh hoặc video.")
                        remaining = self.settings.max_job_total_bytes - runtime.stats.downloaded_bytes
                        content_length = response.content_length
                        if content_length is not None and content_length > remaining:
                            return DownloadResult(1, "File trực tiếp vượt quá giới hạn job.", "Job vượt quá tổng dung lượng cho phép.")
                        filename = _direct_filename(current_url, content_type)
                        final_path = runtime.job_dir / filename
                        if final_path.exists():
                            final_path = runtime.job_dir / f"direct-{runtime.job_id[:8]}-{filename}"
                        part_path = final_path.with_suffix(final_path.suffix + ".part")
                        total = 0
                        try:
                            async with aiofiles.open(part_path, "xb") as handle:
                                async for chunk in response.content.iter_chunked(256 * 1024):
                                    if runtime.cancel_event.is_set():
                                        raise asyncio.CancelledError
                                    total += len(chunk)
                                    if total > remaining:
                                        raise DownloadLimitError("Job vượt quá tổng dung lượng cho phép.")
                                    await handle.write(chunk)
                                    if total % (4 * 1024 * 1024) < len(chunk):
                                        free = await asyncio.to_thread(
                                            lambda: shutil.disk_usage(runtime.job_dir).free
                                        )
                                        if free < self.settings.min_free_disk_bytes:
                                            raise DownloadLimitError(
                                                "VPS không còn đủ dung lượng trống an toàn."
                                            )
                                await handle.flush()
                            part_path.replace(final_path)
                        finally:
                            part_path.unlink(missing_ok=True)
                        validated = validate_downloaded_file(final_path, runtime.job_dir)
                        identity = validated.resolve().relative_to(runtime.job_dir.resolve()).as_posix()
                        if identity in runtime.delivered_keys:
                            runtime.stats.duplicate_skipped += 1
                            validated.unlink(missing_ok=True)
                            return DownloadResult(0, "")
                        runtime.stats.downloaded += 1
                        # The stream is closed and the .part file has already
                        # been atomically renamed, so another stability poll
                        # would only delay enqueueing the completed file.
                        runtime.stats.downloaded_bytes += total
                        runtime.stats.temporary_bytes += total
                        sequence = runtime.media_sequences.setdefault(
                            identity,
                            len(runtime.media_sequences) + 1,
                        )
                        await runtime.queue.put(MediaItem(validated, sequence, identity))
                        return DownloadResult(0, "")
                return DownloadResult(1, "Quá nhiều chuyển hướng HTTP.")
        except asyncio.CancelledError:
            raise
        except DownloadLimitError as exc:
            return DownloadResult(1, str(exc), str(exc))
        except (aiohttp.ClientError, TimeoutError, UnsafeUrlError, OSError) as exc:
            return DownloadResult(1, redact_text(str(exc)))
