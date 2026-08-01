from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.cookies import CookieStore
from app.jobs import JobManager
from app.models import Platform


class FakeBot:
    def __init__(self) -> None:
        self.edit_message_text = AsyncMock()


@pytest.mark.asyncio
async def test_job_directory_cleaned_when_downloader_raises(settings) -> None:
    bot = FakeBot()
    store = CookieStore(settings.cookies_dir, settings.cookie_max_size_bytes)
    manager = JobManager(bot, settings, store)  # type: ignore[arg-type]
    manager._gallery.run = AsyncMock(side_effect=RuntimeError("synthetic"))  # type: ignore[method-assign]
    runtime = await manager.start(123, 123, "https://8.8.8.8/a.jpg", 1)
    assert runtime.task is not None
    await runtime.task
    assert not runtime.job_dir.exists()


@pytest.mark.asyncio
async def test_cleanup_job_does_not_delete_cookie(settings, valid_cookie: bytes) -> None:
    bot = FakeBot()
    store = CookieStore(settings.cookies_dir, settings.cookie_max_size_bytes)
    cookie = await store.save(123, Platform.INSTAGRAM, valid_cookie)
    abandoned = settings.jobs_dir / "123" / "old-job"
    abandoned.mkdir(parents=True)
    (abandoned / "image.jpg").write_bytes(b"image")
    manager = JobManager(bot, settings, store)  # type: ignore[arg-type]
    assert await manager.cleanup_user(123) == 1
    assert cookie.exists()
    assert not abandoned.exists()
