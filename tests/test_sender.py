from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.models import JobStats, MediaItem
from app.sender import TelegramSender


@pytest.mark.asyncio
async def test_file_deleted_only_after_success(settings, tmp_path: Path) -> None:
    media = tmp_path / "image.jpg"
    media.write_bytes(b"image")
    observed: list[bool] = []

    async def send_photo(*_args, **_kwargs) -> None:
        observed.append(media.exists())

    bot = AsyncMock()
    bot.send_photo.side_effect = send_photo
    sender = TelegramSender(bot, settings)
    stats = JobStats(temporary_bytes=len(b"image"))
    delivered: set[str] = set()
    await sender._handle_item(123, MediaItem(media, 1, "image.jpg"), stats, delivered)
    assert observed == [True]
    assert stats.sent == 1
    assert delivered == {"image.jpg"}
    assert stats.temporary_bytes == 0
    assert not media.exists()
