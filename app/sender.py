"""Telegram media consumer with retries and immediate deletion."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import FSInputFile

from app.config import Settings
from app.models import JobStats, MediaItem


LOGGER = logging.getLogger(__name__)
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


class TelegramSender:
    def __init__(self, bot: Bot, settings: Settings) -> None:
        self.bot = bot
        self.settings = settings

    async def worker(
        self,
        chat_id: int,
        queue: asyncio.Queue[MediaItem | None],
        stats: JobStats,
        delivered_keys: set[str],
    ) -> None:
        while True:
            item = await queue.get()
            try:
                if item is None:
                    return
                await self._handle_item(chat_id, item, stats, delivered_keys)
            finally:
                queue.task_done()

    async def _handle_item(
        self,
        chat_id: int,
        item: MediaItem,
        stats: JobStats,
        delivered_keys: set[str] | None = None,
    ) -> None:
        path = item.path
        size = 0
        try:
            try:
                size = path.stat().st_size
            except OSError:
                stats.failed += 1
                return
            if size > self.settings.max_telegram_upload_bytes:
                stats.failed += 1
                await self._notify(
                    chat_id,
                    f"⚠️ Không thể gửi file {path.name} vì vượt giới hạn upload "
                    "của Telegram Bot API đang cấu hình.",
                )
                return

            success = False
            for attempt in range(3):
                try:
                    await self._send_once(chat_id, item)
                    success = True
                    stats.sent += 1
                    if delivered_keys is not None and item.identity:
                        delivered_keys.add(item.identity)
                    break
                except TelegramRetryAfter as exc:
                    if attempt < 2:
                        await asyncio.sleep(float(exc.retry_after) + 0.5)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    LOGGER.warning("Upload %s thất bại lần %d: %s", path.name, attempt + 1, exc)
                    if attempt < 2:
                        await asyncio.sleep(2**attempt)
            if not success:
                stats.failed += 1
                await self._notify(chat_id, f"⚠️ Không thể gửi file {path.name} sau 3 lần thử.")
        finally:
            # Deletion happens only after success, oversize rejection, or exhausted retries.
            try:
                path.unlink(missing_ok=True)
                stats.temporary_bytes = max(0, stats.temporary_bytes - size)
            except OSError as exc:
                LOGGER.warning("Không thể xóa file đã xử lý %s: %s", path.name, exc)

    async def _send_once(self, chat_id: int, item: MediaItem) -> None:
        path = item.path
        caption = f"📥 {item.sequence} • {path.name[:120]}"
        upload = FSInputFile(path)
        suffix = path.suffix.lower()
        if suffix in IMAGE_EXTENSIONS and not self.settings.send_images_as_document:
            try:
                await self.bot.send_photo(chat_id, upload, caption=caption, request_timeout=3600)
                return
            except TelegramBadRequest:
                upload = FSInputFile(path)
        elif suffix == ".mp4":
            try:
                await self.bot.send_video(
                    chat_id,
                    upload,
                    caption=caption,
                    supports_streaming=True,
                    request_timeout=3600,
                )
                return
            except TelegramBadRequest:
                upload = FSInputFile(path)
        elif suffix == ".gif":
            try:
                await self.bot.send_animation(chat_id, upload, caption=caption, request_timeout=3600)
                return
            except TelegramBadRequest:
                upload = FSInputFile(path)
        await self.bot.send_document(chat_id, upload, caption=caption, request_timeout=3600)

    async def _notify(self, chat_id: int, text: str) -> None:
        try:
            await self.bot.send_message(chat_id, text, request_timeout=30)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.warning("Không thể gửi thông báo upload: %s", exc)
