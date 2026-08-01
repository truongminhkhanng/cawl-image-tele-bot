from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

import app.downloader as downloader_module
from app.cleanup import UnsafePathError
from app.downloader import (
    FILE_EVENT_PREFIX,
    DirectMediaDownloader,
    GalleryDownloader,
    parse_file_event,
)
from app.models import JobRuntime


def test_parser_only_accepts_dedicated_prefix(tmp_path: Path) -> None:
    job = tmp_path / "job"
    job.mkdir()
    media = job / "image.jpg"
    media.write_bytes(b"image")
    assert parse_file_event(str(media), job) is None
    assert parse_file_event(f"downloaded {media}", job) is None
    assert parse_file_event(f"{FILE_EVENT_PREFIX}{media}", job) == media.resolve()


def test_gallery_path_outside_job_is_rejected(tmp_path: Path) -> None:
    job = tmp_path / "job"
    job.mkdir()
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"image")
    with pytest.raises(UnsafePathError):
        parse_file_event(f"{FILE_EVENT_PREFIX}{outside}", job)


def test_symlink_escape_is_rejected(tmp_path: Path) -> None:
    job = tmp_path / "job"
    job.mkdir()
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"image")
    link = job / "link.jpg"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("Symlink creation is not available on this platform")
    with pytest.raises(UnsafePathError):
        parse_file_event(f"{FILE_EVENT_PREFIX}{link}", job)


def test_gallery_command_uses_separate_safe_arguments(settings) -> None:
    runtime = JobRuntime(
        "job-id",
        123,
        123,
        "https://example.com/post?a=1&b=2",
        settings.jobs_dir / "123" / "job-id",
        1,
    )
    command = GalleryDownloader(settings).build_command(runtime, None)
    assert "--config-ignore" in command
    assert "--config" in command
    assert command[command.index("--sleep") + 1] == "2-4"
    assert command[command.index("--retries") + 1] == "4"
    assert command[-1] == runtime.url
    assert f"after:{FILE_EVENT_PREFIX}{{_path}}" in command


@pytest.mark.asyncio
async def test_retry_download_does_not_enqueue_already_delivered_media(
    settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job_dir = settings.jobs_dir / "123" / "job-id"
    job_dir.mkdir(parents=True)
    media = job_dir / "image.jpg"
    media.write_bytes(b"image")
    runtime = JobRuntime("job-id", 123, 123, "https://example.com/post", job_dir, 1)
    runtime.queue = asyncio.Queue()
    runtime.delivered_keys.add("image.jpg")

    async def stdout_lines():
        yield f"{FILE_EVENT_PREFIX}{media}\n".encode()

    class StderrReader:
        async def read(self, _size: int) -> bytes:
            return b""

    class FakeProcess:
        def __init__(self) -> None:
            self.stdout = stdout_lines()
            self.stderr = StderrReader()
            self.returncode: int | None = None

        async def wait(self) -> int:
            self.returncode = 1
            return 1

    process = FakeProcess()

    async def fake_spawn(*_args, **_kwargs):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    await GalleryDownloader(settings).run(runtime, None)

    assert runtime.queue.empty()
    assert runtime.stats.duplicate_skipped == 1
    assert not media.exists()


@pytest.mark.asyncio
async def test_storage_tree_is_not_rescanned_on_every_monitor_tick(
    settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job_dir = settings.jobs_dir / "123" / "job-id"
    job_dir.mkdir(parents=True)
    runtime = JobRuntime("job-id", 123, 123, "https://example.com/post", job_dir, 1)
    runtime.queue = asyncio.Queue()
    scans = 0

    async def empty_stdout():
        if False:
            yield b""

    class StderrReader:
        async def read(self, _size: int) -> bytes:
            return b""

    class SlowProcess:
        def __init__(self) -> None:
            self.stdout = empty_stdout()
            self.stderr = StderrReader()
            self.returncode: int | None = None

        async def wait(self) -> int:
            await asyncio.sleep(0.7)
            self.returncode = 0
            return 0

    async def fake_spawn(*_args, **_kwargs):
        return SlowProcess()

    def counted_usage(_path: Path) -> tuple[int, int]:
        nonlocal scans
        scans += 1
        return 0, 0

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    monkeypatch.setattr(downloader_module, "directory_usage", counted_usage)

    result = await GalleryDownloader(settings).run(runtime, None)

    assert result.return_code == 0
    assert scans == 1


@pytest.mark.asyncio
async def test_direct_download_enqueues_atomic_file_without_stability_delay(
    settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = b"direct-image"
    job_dir = settings.jobs_dir / "123" / "job-id"
    job_dir.mkdir(parents=True)
    runtime = JobRuntime("job-id", 123, 123, "https://example.com/image.jpg", job_dir, 1)
    runtime.queue = asyncio.Queue()

    class Content:
        async def iter_chunked(self, _size: int):
            yield payload

    class Response:
        status = 200
        headers = {"Content-Type": "image/jpeg"}
        content_length = len(payload)
        content = Content()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class Session:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def get(self, *_args, **_kwargs):
            return Response()

    monkeypatch.setattr(downloader_module.aiohttp, "ClientSession", Session)
    monkeypatch.setattr(downloader_module, "validate_public_url", AsyncMock())
    monkeypatch.setattr(
        downloader_module,
        "wait_for_stable_file",
        AsyncMock(side_effect=AssertionError("atomic direct file must not be polled")),
    )

    result = await DirectMediaDownloader(settings).run(runtime)
    item = runtime.queue.get_nowait()

    assert result.return_code == 0
    assert item.path.read_bytes() == payload
    assert runtime.stats.downloaded == 1
    assert runtime.stats.downloaded_bytes == len(payload)
