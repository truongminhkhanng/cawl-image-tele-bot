"""Application entry point for long polling."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.types import BotCommand

from app.cleanup import cleanup_stale_jobs
from app.config import ConfigError, Settings
from app.cookies import CookieStore
from app.handlers import build_router
from app.jobs import JobManager
from app.logging_config import configure_logging


LOGGER = logging.getLogger(__name__)


async def run() -> None:
    settings = Settings.from_env()
    configure_logging(settings.log_level, settings.bot_token)
    settings.prepare_directories()
    removed = await asyncio.to_thread(
        cleanup_stale_jobs,
        settings.jobs_dir,
        settings.stale_job_hours,
    )
    if removed:
        LOGGER.info("Đã dọn %d job cũ khi khởi động", removed)

    api = TelegramAPIServer.from_base(settings.telegram_api_base_url, is_local=False)
    session = AiohttpSession(api=api, timeout=60)
    bot = Bot(token=settings.bot_token, session=session)
    cookie_store = CookieStore(settings.cookies_dir, settings.cookie_max_size_bytes)
    manager = JobManager(bot, settings, cookie_store)
    dispatcher = Dispatcher()
    dispatcher.include_router(build_router(settings, manager, cookie_store))
    await bot.set_my_commands(
        [
            BotCommand(command="start", description="Bắt đầu"),
            BotCommand(command="help", description="Xem hướng dẫn"),
            BotCommand(command="status", description="Xem tiến độ"),
            BotCommand(command="cancel", description="Hủy job hiện tại"),
            BotCommand(command="queue", description="Xem hàng đợi URL"),
            BotCommand(command="clearqueue", description="Xóa URL đang chờ"),
            BotCommand(command="cookies", description="Xem cookie đã lưu"),
            BotCommand(command="deletecookie", description="Xóa cookie nền tảng"),
            BotCommand(command="cleanup", description="Dọn dữ liệu tạm"),
        ]
    )
    try:
        LOGGER.info("Bot bắt đầu long polling")
        await dispatcher.start_polling(bot, allowed_updates=dispatcher.resolve_used_update_types())
    finally:
        await manager.shutdown()
        await bot.session.close()


def main() -> None:
    try:
        asyncio.run(run())
    except ConfigError as exc:
        raise SystemExit(f"Lỗi cấu hình: {exc}") from exc


if __name__ == "__main__":
    main()
