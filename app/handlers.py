"""Aiogram command, URL, and cookie upload handlers."""

from __future__ import annotations

import asyncio
import io
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    Message,
    TelegramObject,
)

from app.config import Settings
from app.cookies import CookieStore, CookieValidationError, platform_from_filename
from app.jobs import DiskSpaceError, JobManager, JobQueueFullError, cancel_keyboard
from app.models import Platform
from app.security import UnsafeUrlError, extract_first_url, validate_public_url


LOGGER = logging.getLogger(__name__)


class LimitedBytesIO(io.BytesIO):
    """Reject oversized downloads when Telegram omits file-size metadata."""

    def __init__(self, limit: int) -> None:
        super().__init__()
        self.limit = limit

    def write(self, data: bytes) -> int:
        if self.tell() + len(data) > self.limit:
            raise CookieValidationError("File cookie vượt quá giới hạn dung lượng.")
        return super().write(data)

START_TEXT = (
    "👋 Bot tải media cá nhân bằng gallery-dl.\n\n"
    "Gửi một URL HTTP/HTTPS của bài đăng, profile hoặc gallery; bot sẽ gửi từng file "
    "ngay khi tải xong. Gửi ig.txt, fb.txt hoặc x.txt để cập nhật cookie riêng.\n"
    "Dùng /help để xem hướng dẫn và /cancel để hủy job."
)

HELP_TEXT = (
    "📖 Hướng dẫn\n\n"
    "• Gửi một URL mỗi tin nhắn. Bot luôn thử gallery-dl trước.\n"
    "• URL bài đăng chỉ tải media của bài đó; URL profile/gallery tải nội dung mà extractor trả về.\n"
    "• Cookie hỗ trợ: ig.txt/instagram.txt, fb.txt/facebook.txt, x.txt/twitter.txt. "
    "File phải theo định dạng Mozilla/Netscape cookies.txt.\n"
    "• /status — xem tiến độ job hiện tại\n"
    "• /cancel — dừng tải và xóa dữ liệu tạm\n"
    "• /queue — xem các URL đang chạy/chờ\n"
    "• /clearqueue — xóa các URL đang chờ, không hủy job hiện tại\n"
    "• /cookies — xem cookie nào đã lưu (không hiển thị nội dung)\n"
    "• /deletecookie instagram|facebook|twitter — xóa cookie\n"
    "• /cleanup — dọn các job tạm đã kết thúc/bỏ dở\n\n"
    "Nếu lượt tải lỗi, bot dọn dữ liệu dở trước khi thử lại. Các file đã gửi thành công "
    "sẽ không bị gửi trùng. Dùng /cancel để dừng cả lúc đang chờ retry.\n\n"
    "Chỉ tải nội dung công khai hoặc nội dung bạn có quyền truy cập và lưu trữ."
)


def retry_policy_text(settings: Settings) -> str:
    if settings.max_job_retries == 0:
        return "Bot hiện không tự động thử lại job lỗi."
    return (
        f"Bot tự thử lại tối đa {settings.max_job_retries} lần sau lượt đầu, "
        f"mỗi lần cách {settings.job_retry_delay_seconds:g} giây."
    )


class AccessMiddleware(BaseMiddleware):
    """Reject every update from users outside the configured allowlist."""

    def __init__(self, allowed_user_ids: frozenset[int]) -> None:
        self.allowed_user_ids = allowed_user_ids

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = getattr(event, "from_user", None)
        if user is None or user.id not in self.allowed_user_ids:
            if isinstance(event, Message):
                await event.answer("⛔ Bot này là bot cá nhân và không phục vụ công khai.")
            elif isinstance(event, CallbackQuery):
                await event.answer("⛔ Bạn không có quyền dùng bot này.", show_alert=True)
            return None
        return await handler(event, data)


def build_router(settings: Settings, manager: JobManager, cookie_store: CookieStore) -> Router:
    router = Router(name="gallery-bot")
    router.message.outer_middleware(AccessMiddleware(settings.allowed_user_ids))
    router.callback_query.outer_middleware(AccessMiddleware(settings.allowed_user_ids))

    @router.message(Command("start"))
    async def start_handler(message: Message) -> None:
        await message.answer(START_TEXT + "\n\n" + retry_policy_text(settings))

    @router.message(Command("help"))
    async def help_handler(message: Message) -> None:
        await message.answer(HELP_TEXT + "\n\n" + retry_policy_text(settings))

    @router.message(Command("status"))
    async def status_handler(message: Message) -> None:
        assert message.from_user is not None
        await message.answer(await manager.status_text(message.from_user.id))

    @router.message(Command("cancel"))
    async def cancel_handler(message: Message) -> None:
        assert message.from_user is not None
        if await manager.cancel(message.from_user.id):
            await message.answer(
                "🛑 Đã hủy job hiện tại và xóa dữ liệu tạm. "
                "URL tiếp theo trong hàng đợi sẽ tự chạy."
            )
        else:
            await message.answer("ℹ️ Bạn không có job nào đang chạy.")

    @router.message(Command("queue"))
    async def queue_handler(message: Message) -> None:
        assert message.from_user is not None
        await message.answer(await manager.queue_text(message.from_user.id))

    @router.message(Command("clearqueue"))
    async def clear_queue_handler(message: Message) -> None:
        assert message.from_user is not None
        removed = await manager.clear_queue(message.from_user.id)
        await message.answer(
            f"🧹 Đã xóa {removed} URL đang chờ. Job hiện tại không bị ảnh hưởng."
        )

    @router.callback_query(F.data.startswith("cancel_job:"))
    async def cancel_job_callback(callback: CallbackQuery) -> None:
        assert callback.from_user is not None
        job_id = (callback.data or "").partition(":")[2]
        await callback.answer("Đang xử lý yêu cầu hủy…")
        outcome = await manager.cancel_job(callback.from_user.id, job_id)
        if outcome is None and isinstance(callback.message, Message):
            await callback.message.answer("ℹ️ Job này đã kết thúc hoặc không còn trong hàng đợi.")

    @router.message(Command("cookies"))
    async def cookies_handler(message: Message) -> None:
        assert message.from_user is not None
        entries = await cookie_store.list(message.from_user.id)
        if not entries:
            await message.answer("ℹ️ Bạn chưa lưu cookie cho nền tảng nào.")
            return
        lines = ["🍪 Cookie đã lưu (không hiển thị nội dung):", ""]
        for entry in entries:
            updated = entry.updated_at.strftime("%Y-%m-%d %H:%M UTC")
            lines.append(f"• {entry.platform.display_name}: {entry.size} byte, cập nhật {updated}")
        await message.answer("\n".join(lines))

    @router.message(Command("deletecookie"))
    async def delete_cookie_handler(message: Message) -> None:
        assert message.from_user is not None
        parts = (message.text or "").split(maxsplit=1)
        aliases = {
            "instagram": Platform.INSTAGRAM,
            "facebook": Platform.FACEBOOK,
            "twitter": Platform.TWITTER,
            "x": Platform.TWITTER,
        }
        platform = aliases.get(parts[1].strip().lower()) if len(parts) == 2 else None
        if platform is None:
            await message.answer("Cách dùng: /deletecookie instagram|facebook|twitter")
            return
        deleted = await cookie_store.delete(message.from_user.id, platform)
        if deleted:
            await message.answer(f"✅ Đã xóa cookie {platform.display_name}.")
        else:
            await message.answer(f"ℹ️ Chưa có cookie {platform.display_name} để xóa.")

    @router.message(Command("cleanup"))
    async def cleanup_handler(message: Message) -> None:
        assert message.from_user is not None
        removed = await manager.cleanup_user(message.from_user.id)
        await message.answer(f"🧹 Đã dọn {removed} thư mục job tạm của bạn.")

    @router.message(F.document)
    async def document_handler(message: Message, bot: Bot) -> None:
        assert message.from_user is not None
        assert message.document is not None
        filename = message.document.file_name or ""
        platform = platform_from_filename(filename)
        if platform is None:
            await message.answer(
                "⚠️ Chỉ nhận cookie tên ig.txt, instagram.txt, fb.txt, facebook.txt, x.txt hoặc twitter.txt."
            )
            return
        size = message.document.file_size
        if size is not None and size > settings.cookie_max_size_bytes:
            await message.answer("⚠️ File cookie vượt quá giới hạn dung lượng cho phép.")
            return
        buffer = LimitedBytesIO(settings.cookie_max_size_bytes)
        try:
            await bot.download(message.document, destination=buffer)
            data = buffer.getvalue()
            await cookie_store.save(message.from_user.id, platform, data)
        except CookieValidationError as exc:
            await message.answer(f"⚠️ Cookie không hợp lệ: {exc}")
            return
        except Exception:
            LOGGER.exception("Không thể nhận cookie cho user %d", message.from_user.id)
            await message.answer("⚠️ Không thể lưu cookie. Hãy kiểm tra file rồi thử lại.")
            return
        finally:
            buffer.close()
        await message.answer(
            f"✅ Đã cập nhật cookie {platform.display_name}.\n"
            "Cookie được lưu riêng và không hiển thị trong log."
        )

    @router.message(F.text)
    async def url_handler(message: Message) -> None:
        assert message.from_user is not None
        url = extract_first_url(message.text or "")
        if url is None:
            await message.answer("⚠️ Không tìm thấy URL HTTP/HTTPS hợp lệ trong tin nhắn.")
            return
        try:
            await asyncio.wait_for(validate_public_url(url), timeout=15)
        except UnsafeUrlError as exc:
            await message.answer(f"⛔ URL bị từ chối: {exc}")
            return
        except TimeoutError:
            await message.answer("⚠️ Kiểm tra DNS quá thời gian. Hãy thử lại sau.")
            return

        status = await message.answer(
            "⏳ Đã nhận URL.\n"
            "Bot đang bắt đầu tải và sẽ gửi từng file ngay khi tải xong.\n"
            + retry_policy_text(settings)
        )
        try:
            runtime = await manager.start(
                user_id=message.from_user.id,
                chat_id=message.chat.id,
                url=url,
                status_message_id=status.message_id,
                defer_start=True,
            )
            markup = cancel_keyboard(runtime.job_id)
            try:
                if runtime.task is None:
                    position = runtime.metadata.get("queued_position", 1)
                    await status.edit_text(
                        "📋 Đã thêm URL vào hàng đợi.\n\n"
                        f"Vị trí chờ hiện tại: {position}\n"
                        "Dùng /queue để xem hoặc /clearqueue để xóa các URL đang chờ.",
                        reply_markup=markup,
                    )
                else:
                    await status.edit_reply_markup(reply_markup=markup)
            finally:
                runtime.ready_event.set()
        except JobQueueFullError:
            await status.edit_text(
                "⚠️ Hàng đợi của bạn đã đầy. Hãy dùng /queue hoặc /clearqueue trước."
            )
        except DiskSpaceError:
            await status.edit_text("⚠️ VPS không còn đủ dung lượng trống. Hãy dọn ổ đĩa rồi thử lại.")

    return router
