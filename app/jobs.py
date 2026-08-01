"""Per-user job lifecycle and producer-consumer orchestration."""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
import uuid
from collections import deque
from urllib.parse import urlsplit

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.cleanup import remove_job_directory
from app.config import Settings
from app.cookies import CookieStore, platform_from_hostname
from app.downloader import DirectMediaDownloader, GalleryDownloader, looks_like_direct_media, terminate_process
from app.models import DownloadResult, JobRuntime, JobState
from app.security import UnsafeUrlError, validate_public_url
from app.sender import TelegramSender


LOGGER = logging.getLogger(__name__)


class JobQueueFullError(RuntimeError):
    pass


class DiskSpaceError(RuntimeError):
    pass


def human_size(value: int) -> str:
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def human_duration(seconds: int) -> str:
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} giờ {minutes} phút {seconds} giây"
    if minutes:
        return f"{minutes} phút {seconds} giây"
    return f"{seconds} giây"


def classify_error(result: DownloadResult) -> str:
    if result.limit_error:
        return f"⚠️ {result.limit_error}"
    error = result.stderr.lower()
    if "429" in error or "rate limit" in error or "too many requests" in error:
        return "⚠️ Website đang giới hạn tần suất (HTTP 429). Hãy thử lại sau."
    if "403" in error or "forbidden" in error:
        return "⚠️ Website từ chối truy cập (HTTP 403). Cookie có thể thiếu hoặc đã hết hạn."
    if any(word in error for word in ("login", "authentication", "cookie", "private")):
        return "⚠️ Nội dung cần đăng nhập. Hãy gửi file cookie đúng nền tảng rồi thử lại."
    if "timed out" in error or "timeout" in error:
        return "⚠️ Kết nối tới website bị quá thời gian. Hãy thử lại sau."
    if any(word in error for word in ("dns", "name resolution", "resolve host")):
        return "⚠️ Không thể phân giải DNS của website."
    if result.unsupported:
        return no_media_message()
    return "⚠️ gallery-dl không thể hoàn tất URL này. Hãy kiểm tra URL/cookie và thử lại."


def should_retry(result: DownloadResult) -> bool:
    """Retry process/network failures, but stop on permanent or safety errors."""
    if result.return_code == 0 or result.limit_error or result.unsupported:
        return False
    error = result.stderr.lower()
    permanent_markers = (
        "http 400",
        "http 404",
        "not found",
        "không trả về ảnh hoặc video",
        "quá nhiều chuyển hướng",
        "gallery-dl executable not found",
    )
    return not any(marker in error for marker in permanent_markers)


def no_media_message() -> str:
    return (
        "⚠️ Không tìm thấy media có thể tải.\n\n"
        "Nguyên nhân có thể là:\n"
        "• URL không được gallery-dl hỗ trợ\n"
        "• Nội dung riêng tư\n"
        "• Cookie thiếu hoặc hết hạn\n"
        "• Website vừa thay đổi cấu trúc"
    )


def cancel_keyboard(job_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🛑 Hủy", callback_data=f"cancel_job:{job_id}")]
        ]
    )


class JobManager:
    def __init__(self, bot: Bot, settings: Settings, cookie_store: CookieStore) -> None:
        self.bot = bot
        self.settings = settings
        self.cookie_store = cookie_store
        self._jobs: dict[int, JobRuntime] = {}
        self._pending: dict[int, deque[JobRuntime]] = {}
        self._lock = asyncio.Lock()
        self._shutting_down = False
        self._semaphore = asyncio.Semaphore(settings.max_concurrent_jobs)
        self._gallery = GalleryDownloader(settings)
        self._direct = DirectMediaDownloader(settings)
        self._sender = TelegramSender(bot, settings)

    async def start(
        self,
        user_id: int,
        chat_id: int,
        url: str,
        status_message_id: int,
        *,
        defer_start: bool = False,
    ) -> JobRuntime:
        free = await asyncio.to_thread(lambda: shutil.disk_usage(self.settings.data_dir).free)
        if free < self.settings.min_free_disk_bytes:
            raise DiskSpaceError("Insufficient free disk")
        async with self._lock:
            current = self._jobs.get(user_id)
            if current is not None and (current.task is None or not current.task.done()):
                pending = self._pending.setdefault(user_id, deque())
                if len(pending) >= self.settings.max_queued_jobs_per_user:
                    raise JobQueueFullError("User queue is full")
                runtime = self._new_runtime(user_id, chat_id, url, status_message_id)
                runtime.metadata["queued_position"] = len(pending) + 1
                runtime.metadata["was_queued"] = True
                pending.append(runtime)
            else:
                runtime = self._new_runtime(user_id, chat_id, url, status_message_id)
                self._jobs[user_id] = runtime
                runtime.task = asyncio.create_task(
                    self._run(runtime),
                    name=f"job-{runtime.job_id}",
                )
        if not defer_start:
            runtime.ready_event.set()
        return runtime

    def _new_runtime(
        self,
        user_id: int,
        chat_id: int,
        url: str,
        status_message_id: int,
    ) -> JobRuntime:
        job_id = uuid.uuid4().hex
        job_dir = self.settings.jobs_dir / str(user_id) / job_id
        return JobRuntime(
            job_id=job_id,
            user_id=user_id,
            chat_id=chat_id,
            url=url,
            job_dir=job_dir,
            status_message_id=status_message_id,
            max_attempts=self.settings.max_job_retries + 1,
        )

    async def get(self, user_id: int) -> JobRuntime | None:
        async with self._lock:
            runtime = self._jobs.get(user_id)
            if runtime is None or runtime.task is None or runtime.task.done():
                return None
            return runtime

    async def cancel(self, user_id: int) -> bool:
        runtime = await self.get(user_id)
        if runtime is None:
            return False
        await self._cancel_runtime(runtime)
        return True

    async def cancel_job(self, user_id: int, job_id: str) -> str | None:
        """Cancel one active or queued job selected by its inline button."""
        active: JobRuntime | None = None
        queued: JobRuntime | None = None
        async with self._lock:
            current = self._jobs.get(user_id)
            if current is not None and current.job_id == job_id:
                active = current
            else:
                pending = self._pending.get(user_id)
                if pending is not None:
                    for index, candidate in enumerate(pending):
                        if candidate.job_id == job_id:
                            queued = candidate
                            del pending[index]
                            queued.state = JobState.CANCELLED
                            break
                    if not pending:
                        self._pending.pop(user_id, None)
        if active is not None:
            await self._cancel_runtime(active)
            return "active"
        if queued is not None:
            await self._edit_status(queued, "🛑 Đã xóa URL này khỏi hàng đợi.")
            await self._remove_actions(queued)
            return "queued"
        return None

    async def _cancel_runtime(self, runtime: JobRuntime) -> None:
        runtime.state = JobState.CANCELLING
        runtime.user_cancelled = True
        runtime.cancel_event.set()
        runtime.ready_event.set()
        if runtime.task is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(runtime.task), timeout=10)
        except TimeoutError:
            runtime.task.cancel()
            await asyncio.gather(runtime.task, return_exceptions=True)

    async def shutdown(self) -> None:
        async with self._lock:
            self._shutting_down = True
            jobs = [runtime for runtime in self._jobs.values() if runtime.task and not runtime.task.done()]
            queued = [runtime for values in self._pending.values() for runtime in values]
            self._pending.clear()
        for runtime in queued:
            runtime.state = JobState.CANCELLED
        for runtime in jobs:
            runtime.user_cancelled = True
            runtime.cancel_event.set()
            runtime.ready_event.set()
        tasks = [runtime.task for runtime in jobs if runtime.task is not None]
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=10)
            for task in pending:
                task.cancel()
            await asyncio.gather(*done, *pending, return_exceptions=True)

    async def queue_text(self, user_id: int) -> str:
        async with self._lock:
            active = self._jobs.get(user_id)
            pending = list(self._pending.get(user_id, ()))
        lines = ["📋 Hàng đợi của bạn", ""]
        if active is not None and active.task is not None and not active.task.done():
            host = urlsplit(active.url).hostname or "website"
            lines.append(f"▶️ Đang chạy: {host}")
        if pending:
            for position, runtime in enumerate(pending, start=1):
                host = urlsplit(runtime.url).hostname or "website"
                lines.append(f"{position}. {host}")
        if len(lines) == 2:
            return "ℹ️ Hàng đợi của bạn đang trống."
        lines.extend(("", f"Đang chờ: {len(pending)}/{self.settings.max_queued_jobs_per_user}"))
        return "\n".join(lines)

    async def clear_queue(self, user_id: int) -> int:
        async with self._lock:
            queued = list(self._pending.pop(user_id, ()))
            for runtime in queued:
                runtime.state = JobState.CANCELLED
        for runtime in queued:
            await self._edit_status(runtime, "🛑 Đã xóa URL này khỏi hàng đợi.")
            await self._remove_actions(runtime)
        return len(queued)

    async def cleanup_user(self, user_id: int) -> int:
        runtime = await self.get(user_id)
        active_dir = runtime.job_dir.resolve() if runtime else None
        user_dir = self.settings.jobs_dir / str(user_id)
        if not user_dir.exists() or user_dir.is_symlink():
            if user_dir.is_symlink():
                user_dir.unlink(missing_ok=True)
            return 0
        removed = 0
        for path in list(user_dir.iterdir()):
            if active_dir is not None and path.resolve() == active_dir:
                continue
            await asyncio.to_thread(remove_job_directory, path, self.settings.jobs_dir)
            removed += 1
        return removed

    async def status_text(self, user_id: int) -> str:
        runtime = await self.get(user_id)
        if runtime is None:
            return "ℹ️ Bạn không có job nào đang chạy."
        waiting = runtime.queue.qsize() if runtime.queue is not None else 0
        if runtime.state == JobState.QUEUED:
            state = "đang chờ tới lượt"
        elif runtime.state == JobState.RETRY_WAIT:
            state = "đang chờ thử lại"
        elif runtime.state == JobState.CANCELLING:
            state = "đang hủy"
        else:
            state = "đang xử lý"
        retry_line = ""
        if runtime.retry_at is not None:
            remaining = max(0, int(runtime.retry_at - time.monotonic() + 0.999))
            retry_line = f"\nThử lại sau: {remaining} giây"
        error_line = ""
        if runtime.state == JobState.RETRY_WAIT and runtime.last_error:
            error_line = f"\nLỗi gần nhất: {runtime.last_error.splitlines()[0]}"
        host = urlsplit(runtime.url).hostname or "website"
        return (
            f"📥 Job {state}\n\n"
            f"Nguồn: {host}\n"
            f"Lần thử: {max(1, runtime.attempt)}/{runtime.max_attempts}{retry_line}{error_line}\n"
            f"Đã tải: {runtime.stats.downloaded}\n"
            f"Đã gửi: {runtime.stats.sent}\n"
            f"Đang chờ gửi: {waiting}\n"
            f"Lỗi: {runtime.stats.failed}\n"
            f"Đã tránh gửi trùng: {runtime.stats.duplicate_skipped}\n"
            f"Dung lượng tạm: {human_size(runtime.stats.temporary_bytes)}"
        )

    async def _run(self, runtime: JobRuntime) -> None:
        sender_task: asyncio.Task[None] | None = None
        progress_task: asyncio.Task[None] | None = None
        result = DownloadResult(1, "Job chưa chạy")
        fatal_error: str | None = None
        try:
            await runtime.ready_event.wait()
            if runtime.cancel_event.is_set() and runtime.user_cancelled:
                runtime.state = JobState.CANCELLED
                return
            if runtime.metadata.pop("was_queued", False):
                runtime.metadata.pop("queued_position", None)
                await self._edit_status(
                    runtime,
                    "▶️ URL đã đến lượt xử lý. Bot đang bắt đầu tải media.",
                )
            runtime.job_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
            runtime.job_dir.parent.chmod(0o700)
            runtime.queue = asyncio.Queue(maxsize=self.settings.max_queue_size)
            sender_task = asyncio.create_task(
                self._sender.worker(
                    runtime.chat_id,
                    runtime.queue,
                    runtime.stats,
                    runtime.delivered_keys,
                ),
                name=f"sender-{runtime.job_id}",
            )
            progress_task = asyncio.create_task(
                self._progress_loop(runtime),
                name=f"progress-{runtime.job_id}",
            )
            for attempt in range(1, runtime.max_attempts + 1):
                if runtime.user_cancelled:
                    break
                if sender_task.done():
                    raise RuntimeError("Sender worker stopped unexpectedly")
                runtime.attempt = attempt
                runtime.retry_at = None
                runtime.state = JobState.QUEUED
                result = await self._execute_attempt(runtime)
                runtime.last_error = classify_error(result) if result.return_code else None

                if not await self._wait_for_queue(runtime, sender_task):
                    break
                if runtime.user_cancelled:
                    break
                if result.return_code == 0:
                    runtime.state = JobState.COMPLETED
                    break
                if attempt >= runtime.max_attempts:
                    runtime.metadata["retry_stopped_reason"] = "Đã hết số lần thử."
                    runtime.state = JobState.FAILED
                    break
                if not should_retry(result):
                    runtime.metadata["retry_stopped_reason"] = (
                        "Lỗi này không thể khắc phục an toàn bằng cách thử lại."
                    )
                    runtime.state = JobState.FAILED
                    break
                if not await self._reset_for_retry(runtime):
                    message = "Không thể dọn dữ liệu của lần thử trước; đã dừng để bảo vệ VPS."
                    result = DownloadResult(1, message, message)
                    runtime.last_error = classify_error(result)
                    runtime.state = JobState.FAILED
                    break
                if not await self._wait_before_retry(runtime, result):
                    break

            if runtime.user_cancelled:
                runtime.state = JobState.CANCELLED
                sender_task.cancel()
            else:
                runtime.retry_at = None
                await runtime.queue.put(None)
                await sender_task
                if runtime.state not in {JobState.COMPLETED, JobState.FAILED}:
                    runtime.state = JobState.COMPLETED if result.return_code == 0 else JobState.FAILED
        except asyncio.CancelledError:
            runtime.cancel_event.set()
            runtime.state = JobState.CANCELLED
        except Exception:
            runtime.state = JobState.FAILED
            fatal_error = "⚠️ Job gặp lỗi nội bộ và đã được dọn an toàn."
            LOGGER.exception("Job %s thất bại", runtime.job_id)
        finally:
            runtime.cancel_event.set()
            if runtime.process is not None:
                try:
                    await terminate_process(runtime.process)
                except Exception:
                    LOGGER.exception("Không thể dừng subprocess của job %s", runtime.job_id)
                runtime.process = None
            for task in (progress_task, sender_task):
                if task is not None and not task.done():
                    task.cancel()
            await asyncio.gather(
                *(task for task in (progress_task, sender_task) if task is not None),
                return_exceptions=True,
            )
            cleanup_ok = False
            for attempt in range(3):
                try:
                    await asyncio.to_thread(remove_job_directory, runtime.job_dir, self.settings.jobs_dir)
                    cleanup_ok = True
                    break
                except Exception:
                    if attempt == 2:
                        LOGGER.exception("Không thể cleanup job %s", runtime.job_id)
                    else:
                        await asyncio.sleep(0.2)
            try:
                await self._publish_final(runtime, result, fatal_error, cleanup_ok)
            finally:
                try:
                    await self._remove_actions(runtime)
                finally:
                    async with self._lock:
                        if self._jobs.get(runtime.user_id) is runtime:
                            self._jobs.pop(runtime.user_id, None)
                            pending = self._pending.get(runtime.user_id)
                            if pending and not self._shutting_down:
                                next_runtime = pending.popleft()
                                if not pending:
                                    self._pending.pop(runtime.user_id, None)
                                self._jobs[runtime.user_id] = next_runtime
                                next_runtime.task = asyncio.create_task(
                                    self._run(next_runtime),
                                    name=f"job-{next_runtime.job_id}",
                                )

    async def _execute_attempt(self, runtime: JobRuntime) -> DownloadResult:
        """Run one full gallery/direct attempt with the newest user cookie."""
        acquired = await self._acquire_job_slot(runtime)
        if not acquired:
            return DownloadResult(1, "cancelled")
        try:
            runtime.state = JobState.RUNNING
            try:
                await asyncio.wait_for(validate_public_url(runtime.url), timeout=15)
            except (UnsafeUrlError, TimeoutError) as exc:
                LOGGER.warning("URL job không còn vượt qua kiểm tra an toàn: %s", exc)
                message = "URL không còn vượt qua kiểm tra mạng an toàn."
                return DownloadResult(1, message, message)
            platform = platform_from_hostname(urlsplit(runtime.url).hostname)
            cookie_path = self.cookie_store.existing_path(runtime.user_id, platform)
            downloaded_before = runtime.stats.downloaded
            try:
                result = await self._gallery.run(runtime, cookie_path)
            except FileNotFoundError:
                LOGGER.exception("Không tìm thấy gallery-dl")
                return DownloadResult(127, "gallery-dl executable not found")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.exception("Downloader lỗi ở lần thử %d", runtime.attempt)
                return DownloadResult(1, f"downloader error: {exc.__class__.__name__}")

            if (
                result.unsupported
                and runtime.stats.downloaded == downloaded_before
                and not runtime.cancel_event.is_set()
                and looks_like_direct_media(runtime.url)
            ):
                try:
                    return await self._direct.run(runtime)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    LOGGER.exception("Direct downloader lỗi ở lần thử %d", runtime.attempt)
                    return DownloadResult(1, f"direct downloader error: {exc.__class__.__name__}")
            return result
        finally:
            self._semaphore.release()

    async def _acquire_job_slot(self, runtime: JobRuntime) -> bool:
        """Acquire process capacity without making queued cancellation wait."""
        while not runtime.user_cancelled:
            try:
                await asyncio.wait_for(self._semaphore.acquire(), timeout=0.25)
                return True
            except TimeoutError:
                continue
        return False

    async def _wait_for_queue(
        self,
        runtime: JobRuntime,
        sender_task: asyncio.Task[None],
    ) -> bool:
        """Drain an attempt, but let user cancellation interrupt immediately."""
        assert runtime.queue is not None
        join_task = asyncio.create_task(runtime.queue.join())
        try:
            while not join_task.done():
                await asyncio.wait({join_task}, timeout=0.25)
                if runtime.user_cancelled:
                    return False
                if sender_task.done():
                    exception = sender_task.exception()
                    if exception is not None:
                        raise exception
                    raise RuntimeError("Sender worker stopped before queue was drained")
            await join_task
            return True
        finally:
            if not join_task.done():
                join_task.cancel()
                await asyncio.gather(join_task, return_exceptions=True)

    async def _reset_for_retry(self, runtime: JobRuntime) -> bool:
        """Delete every residue from the failed attempt, then recreate an empty root."""
        for attempt in range(3):
            try:
                await asyncio.to_thread(
                    remove_job_directory,
                    runtime.job_dir,
                    self.settings.jobs_dir,
                )
                free = await asyncio.to_thread(
                    lambda: shutil.disk_usage(self.settings.data_dir).free
                )
                if free < self.settings.min_free_disk_bytes:
                    return False
                runtime.job_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
                runtime.job_dir.parent.chmod(0o700)
                runtime.stats.temporary_bytes = 0
                return True
            except Exception:
                if attempt == 2:
                    LOGGER.exception("Không thể reset job %s trước khi retry", runtime.job_id)
                    return False
                await asyncio.sleep(0.2)
        return False

    async def _wait_before_retry(
        self,
        runtime: JobRuntime,
        result: DownloadResult,
    ) -> bool:
        delay = self.settings.job_retry_delay_seconds
        runtime.state = JobState.RETRY_WAIT
        runtime.retry_at = time.monotonic() + delay
        next_attempt = runtime.attempt + 1
        reason = classify_error(result).splitlines()[0]
        await self._edit_status(
            runtime,
            "🔁 Lượt tải chưa thành công\n\n"
            f"Lần thử: {runtime.attempt}/{runtime.max_attempts}\n"
            f"Lý do: {reason}\n"
            f"Sẽ thử lần {next_attempt}/{runtime.max_attempts} sau {delay:g} giây.\n\n"
            "Bạn có thể gửi cookie mới nếu lỗi đăng nhập, hoặc dùng /cancel để dừng ngay.\n"
            "🧹 Dữ liệu tải dở của lượt vừa rồi đã được xóa.",
        )
        try:
            await asyncio.wait_for(runtime.cancel_event.wait(), timeout=delay)
        except TimeoutError:
            runtime.retry_at = None
            return True
        runtime.retry_at = None
        return not runtime.user_cancelled

    async def _progress_loop(self, runtime: JobRuntime) -> None:
        while True:
            await asyncio.sleep(self.settings.progress_update_seconds)
            text = await self.status_text(runtime.user_id)
            await self._edit_status(runtime, text)

    async def _publish_final(
        self,
        runtime: JobRuntime,
        result: DownloadResult,
        fatal_error: str | None,
        cleanup_ok: bool,
    ) -> None:
        cleanup_text = (
            "🧹 Dữ liệu tạm đã được xóa khỏi VPS."
            if cleanup_ok
            else "⚠️ Không thể dọn hết dữ liệu tạm; hãy dùng /cleanup và kiểm tra VPS."
        )
        attempts_text = f"Đã chạy: {max(1, runtime.attempt)}/{runtime.max_attempts} lượt"
        duplicate_text = (
            f"\nĐã tránh gửi trùng: {runtime.stats.duplicate_skipped}"
            if runtime.stats.duplicate_skipped
            else ""
        )
        if runtime.state == JobState.CANCELLED:
            text = f"🛑 Đã hủy job.\n{attempts_text}\n{cleanup_text}"
        elif fatal_error:
            text = fatal_error + "\n" + attempts_text + "\n" + cleanup_text
        elif runtime.stats.downloaded == 0 and result.return_code == 0:
            text = no_media_message() + "\n\n" + attempts_text + "\n" + cleanup_text
        elif result.return_code != 0:
            stop_reason = runtime.metadata.get("retry_stopped_reason", "Phiên đã kết thúc.")
            if runtime.stats.downloaded:
                text = (
                    f"{classify_error(result)}\n\n"
                    f"{attempts_text}\n"
                    f"{stop_reason}\n"
                    f"Đã tải: {runtime.stats.downloaded}\n"
                    f"Đã gửi: {runtime.stats.sent}\n"
                    f"Lỗi upload: {runtime.stats.failed}"
                    f"{duplicate_text}\n"
                    f"{cleanup_text}"
                )
            else:
                text = (
                    f"{classify_error(result)}\n\n"
                    f"{attempts_text}\n"
                    f"{stop_reason}\n"
                    f"{cleanup_text}"
                )
        else:
            text = (
                "✅ Hoàn tất\n\n"
                f"{attempts_text}\n"
                f"Đã tải: {runtime.stats.downloaded}\n"
                f"Đã gửi: {runtime.stats.sent}\n"
                f"Lỗi: {runtime.stats.failed}"
                f"{duplicate_text}\n"
                f"Thời gian: {human_duration(runtime.stats.elapsed_seconds)}\n"
                f"{cleanup_text}"
            )
        await self._edit_status(runtime, text)

    async def _edit_status(self, runtime: JobRuntime, text: str) -> None:
        try:
            await self.bot.edit_message_text(
                text=text,
                chat_id=runtime.chat_id,
                message_id=runtime.status_message_id,
                reply_markup=cancel_keyboard(runtime.job_id),
                request_timeout=15,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.debug("Không thể cập nhật trạng thái job: %s", exc)

    async def _remove_actions(self, runtime: JobRuntime) -> None:
        try:
            await self.bot.edit_message_reply_markup(
                chat_id=runtime.chat_id,
                message_id=runtime.status_message_id,
                reply_markup=None,
                request_timeout=15,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.debug("Không thể xóa nút thao tác job: %s", exc)
