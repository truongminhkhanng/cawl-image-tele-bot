from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.cookies import CookieStore
from app.downloader import terminate_process
from app.jobs import JobManager, should_retry
from app.models import DownloadResult, JobState


class FakeProcess:
    def __init__(self) -> None:
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 0

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    async def wait(self) -> int:
        return self.returncode or 0


@pytest.mark.asyncio
async def test_cancel_stops_mock_subprocess(settings, tmp_path: Path) -> None:
    bot = AsyncMock()
    store = CookieStore(settings.cookies_dir, settings.cookie_max_size_bytes)
    manager = JobManager(bot, settings, store)
    process = FakeProcess()
    process_created = asyncio.Event()

    async def mocked_download(runtime, _cookie_path) -> DownloadResult:
        runtime.process = process
        process_created.set()
        try:
            await runtime.cancel_event.wait()
            return DownloadResult(1, "cancelled")
        finally:
            await terminate_process(process)  # type: ignore[arg-type]
            runtime.process = None

    manager._gallery.run = mocked_download  # type: ignore[method-assign]
    runtime = await manager.start(123, 123, "https://8.8.8.8/a.jpg", 1)
    await asyncio.wait_for(process_created.wait(), timeout=2)
    assert await manager.cancel(123)
    assert process.terminated
    assert runtime.task is not None
    assert runtime.task.done()


@pytest.mark.asyncio
async def test_failed_job_retries_three_more_times_then_cleans(settings) -> None:
    bot = AsyncMock()
    store = CookieStore(settings.cookies_dir, settings.cookie_max_size_bytes)
    manager = JobManager(bot, settings, store)
    calls = 0

    async def always_fails(runtime, _cookie_path) -> DownloadResult:
        nonlocal calls
        calls += 1
        # Every new attempt must start from an empty directory.
        assert list(runtime.job_dir.iterdir()) == []
        (runtime.job_dir / f"attempt-{calls}.part").write_bytes(b"partial")
        return DownloadResult(1, "network timeout")

    manager._gallery.run = always_fails  # type: ignore[method-assign]
    runtime = await manager.start(123, 123, "https://8.8.8.8/a.jpg", 1)
    assert runtime.task is not None
    await runtime.task

    assert calls == 4
    assert runtime.attempt == 4
    assert runtime.state == JobState.FAILED
    assert not runtime.job_dir.exists()
    final_text = bot.edit_message_text.call_args.kwargs["text"]
    assert "4/4" in final_text
    assert "Dữ liệu tạm đã được xóa" in final_text


@pytest.mark.asyncio
async def test_cancel_during_retry_wait_prevents_next_attempt(settings) -> None:
    long_wait_settings = replace(settings, job_retry_delay_seconds=2)
    bot = AsyncMock()
    store = CookieStore(settings.cookies_dir, settings.cookie_max_size_bytes)
    manager = JobManager(bot, long_wait_settings, store)
    calls = 0
    waiting = asyncio.Event()

    async def fails_once(runtime, _cookie_path) -> DownloadResult:
        nonlocal calls
        calls += 1
        waiting.set()
        return DownloadResult(1, "network timeout")

    manager._gallery.run = fails_once  # type: ignore[method-assign]
    runtime = await manager.start(123, 123, "https://8.8.8.8/a.jpg", 1)
    await asyncio.wait_for(waiting.wait(), timeout=1)
    while runtime.state != JobState.RETRY_WAIT:
        await asyncio.sleep(0)

    assert await manager.cancel(123)
    assert calls == 1
    assert runtime.state == JobState.CANCELLED
    assert not runtime.job_dir.exists()


def test_retry_policy_skips_permanent_and_safety_errors() -> None:
    assert should_retry(DownloadResult(1, "network timeout"))
    assert should_retry(DownloadResult(1, "HTTP 429"))
    assert not should_retry(DownloadResult(1, "Unsupported URL"))
    assert not should_retry(DownloadResult(1, "HTTP 404"))
    assert not should_retry(DownloadResult(1, "disk full", "VPS thiếu dung lượng"))


@pytest.mark.asyncio
async def test_retry_wait_releases_global_download_slot(settings) -> None:
    retry_settings = replace(settings, job_retry_delay_seconds=0.5)
    bot = AsyncMock()
    store = CookieStore(settings.cookies_dir, settings.cookie_max_size_bytes)
    manager = JobManager(bot, retry_settings, store)
    first_calls = 0
    second_ran = asyncio.Event()

    async def controlled_download(runtime, _cookie_path) -> DownloadResult:
        nonlocal first_calls
        if runtime.user_id == 123:
            first_calls += 1
            if first_calls == 1:
                return DownloadResult(1, "network timeout")
            return DownloadResult(0, "")
        second_ran.set()
        return DownloadResult(0, "")

    manager._gallery.run = controlled_download  # type: ignore[method-assign]
    first = await manager.start(123, 123, "https://8.8.8.8/a.jpg", 1)
    while first.state != JobState.RETRY_WAIT:
        await asyncio.sleep(0)
    second = await manager.start(456, 456, "https://8.8.8.8/b.jpg", 2)

    await asyncio.wait_for(second_ran.wait(), timeout=0.25)
    assert second.task is not None
    await second.task
    assert first.task is not None
    await first.task
