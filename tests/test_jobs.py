from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

import app.jobs as jobs_module
from app.cookies import CookieStore
from app.downloader import terminate_process
from app.jobs import JobManager, JobQueueFullError, should_retry
from app.models import DownloadResult, JobState
from app.security import UnsafeUrlError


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


@pytest.mark.asyncio
async def test_same_user_jobs_run_in_fifo_order(settings) -> None:
    bot = AsyncMock()
    store = CookieStore(settings.cookies_dir, settings.cookie_max_size_bytes)
    manager = JobManager(bot, settings, store)
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    started: list[str] = []

    async def controlled_download(runtime, _cookie_path) -> DownloadResult:
        started.append(runtime.url)
        if runtime.url.endswith("first.jpg"):
            first_started.set()
            await release_first.wait()
        return DownloadResult(0, "")

    manager._gallery.run = controlled_download  # type: ignore[method-assign]
    first = await manager.start(123, 123, "https://8.8.8.8/first.jpg", 1)
    await asyncio.wait_for(first_started.wait(), timeout=1)
    second = await manager.start(123, 123, "https://8.8.8.8/second.jpg", 2)

    assert second.task is None
    assert "1/2" in await manager.queue_text(123)

    release_first.set()
    assert first.task is not None
    await first.task
    while second.task is None:
        await asyncio.sleep(0)
    await second.task

    assert started == [first.url, second.url]
    assert await manager.queue_text(123) == "ℹ️ Hàng đợi của bạn đang trống."


@pytest.mark.asyncio
async def test_deferred_job_waits_until_status_actions_are_ready(settings) -> None:
    bot = AsyncMock()
    store = CookieStore(settings.cookies_dir, settings.cookie_max_size_bytes)
    manager = JobManager(bot, settings, store)
    downloader_started = asyncio.Event()

    async def controlled_download(_runtime, _cookie_path) -> DownloadResult:
        downloader_started.set()
        return DownloadResult(0, "")

    manager._gallery.run = controlled_download  # type: ignore[method-assign]
    runtime = await manager.start(
        123,
        123,
        "https://8.8.8.8/image.jpg",
        1,
        defer_start=True,
    )
    await asyncio.sleep(0)

    assert not downloader_started.is_set()

    runtime.ready_event.set()
    assert runtime.task is not None
    await runtime.task
    assert downloader_started.is_set()


@pytest.mark.asyncio
async def test_per_user_queue_is_bounded(settings) -> None:
    limited = replace(settings, max_queued_jobs_per_user=1)
    bot = AsyncMock()
    store = CookieStore(settings.cookies_dir, settings.cookie_max_size_bytes)
    manager = JobManager(bot, limited, store)
    active_started = asyncio.Event()

    async def blocked_download(runtime, _cookie_path) -> DownloadResult:
        active_started.set()
        await runtime.cancel_event.wait()
        return DownloadResult(1, "cancelled")

    manager._gallery.run = blocked_download  # type: ignore[method-assign]
    active = await manager.start(123, 123, "https://8.8.8.8/active.jpg", 1)
    await asyncio.wait_for(active_started.wait(), timeout=1)
    await manager.start(123, 123, "https://8.8.8.8/queued.jpg", 2)

    with pytest.raises(JobQueueFullError):
        await manager.start(123, 123, "https://8.8.8.8/rejected.jpg", 3)

    await manager.clear_queue(123)
    assert await manager.cancel(123)


@pytest.mark.asyncio
async def test_inline_cancel_removes_only_selected_queued_job(settings) -> None:
    bot = AsyncMock()
    store = CookieStore(settings.cookies_dir, settings.cookie_max_size_bytes)
    manager = JobManager(bot, settings, store)
    active_started = asyncio.Event()

    async def blocked_download(runtime, _cookie_path) -> DownloadResult:
        active_started.set()
        await runtime.cancel_event.wait()
        return DownloadResult(1, "cancelled")

    manager._gallery.run = blocked_download  # type: ignore[method-assign]
    await manager.start(123, 123, "https://8.8.8.8/active.jpg", 1)
    await asyncio.wait_for(active_started.wait(), timeout=1)
    first = await manager.start(123, 123, "https://8.8.8.8/first.jpg", 2)
    second = await manager.start(123, 123, "https://8.8.8.8/second.jpg", 3)

    assert await manager.cancel_job(123, first.job_id) == "queued"
    queue_text = await manager.queue_text(123)
    assert "1/2" in queue_text
    assert await manager.cancel_job(123, first.job_id) is None
    assert await manager.cancel_job(123, second.job_id) == "queued"
    assert await manager.cancel(123)


@pytest.mark.asyncio
async def test_status_uses_cached_temporary_size(settings) -> None:
    bot = AsyncMock()
    store = CookieStore(settings.cookies_dir, settings.cookie_max_size_bytes)
    manager = JobManager(bot, settings, store)
    active_started = asyncio.Event()

    async def blocked_download(runtime, _cookie_path) -> DownloadResult:
        runtime.stats.temporary_bytes = 3 * 1024 * 1024
        active_started.set()
        await runtime.cancel_event.wait()
        return DownloadResult(1, "cancelled")

    manager._gallery.run = blocked_download  # type: ignore[method-assign]
    await manager.start(123, 123, "https://8.8.8.8/active.jpg", 1)
    await asyncio.wait_for(active_started.wait(), timeout=1)

    assert "Dung lượng tạm: 3.0 MB" in await manager.status_text(123)
    assert await manager.cancel(123)


@pytest.mark.asyncio
async def test_job_revalidates_url_immediately_before_download(
    settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = AsyncMock()
    store = CookieStore(settings.cookies_dir, settings.cookie_max_size_bytes)
    manager = JobManager(bot, settings, store)
    manager._gallery.run = AsyncMock(return_value=DownloadResult(0, ""))  # type: ignore[method-assign]
    validate = AsyncMock(side_effect=UnsafeUrlError("DNS changed"))
    monkeypatch.setattr(jobs_module, "validate_public_url", validate)

    runtime = await manager.start(123, 123, "https://8.8.8.8/image.jpg", 1)
    assert runtime.task is not None
    await runtime.task

    validate.assert_awaited_once_with(runtime.url)
    manager._gallery.run.assert_not_awaited()  # type: ignore[attr-defined]
    assert runtime.state == JobState.FAILED
