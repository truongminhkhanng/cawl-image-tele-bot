"""Environment-backed application configuration."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path


class ConfigError(ValueError):
    """Raised when application configuration is invalid."""


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ConfigError(f"Biến môi trường {name} là bắt buộc.")
    return value


def _positive_int(name: str, default: int) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} phải là số nguyên.") from exc
    if value <= 0:
        raise ConfigError(f"{name} phải lớn hơn 0.")
    return value


def _nonnegative_int(name: str, default: int) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} phải là số nguyên.") from exc
    if value < 0:
        raise ConfigError(f"{name} phải lớn hơn hoặc bằng 0.")
    return value


def _positive_float(name: str, default: float, *, allow_zero: bool = False) -> float:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} phải là số.") from exc
    if value < 0 or (not allow_zero and value == 0):
        raise ConfigError(f"{name} phải {'lớn hơn hoặc bằng' if allow_zero else 'lớn hơn'} 0.")
    return value


def _boolean(name: str, default: bool) -> bool:
    raw = os.getenv(name, str(default).lower()).strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} phải là true hoặc false.")


def _allowed_users() -> frozenset[int]:
    raw = _required("ALLOWED_USER_IDS")
    try:
        users = frozenset(int(item.strip()) for item in raw.split(",") if item.strip())
    except ValueError as exc:
        raise ConfigError("ALLOWED_USER_IDS phải là danh sách số, phân cách bằng dấu phẩy.") from exc
    if not users or any(user_id <= 0 for user_id in users):
        raise ConfigError("ALLOWED_USER_IDS phải chứa ít nhất một Telegram user ID hợp lệ.")
    return users


def _sleep_range() -> str:
    raw = os.getenv("DOWNLOAD_SLEEP_RANGE", "2-4").strip()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)", raw)
    if not match:
        raise ConfigError("DOWNLOAD_SLEEP_RANGE phải có dạng min-max, ví dụ 2-4.")
    minimum, maximum = (float(part) for part in match.groups())
    if minimum < 0 or maximum < minimum:
        raise ConfigError("DOWNLOAD_SLEEP_RANGE không hợp lệ.")
    return raw


@dataclass(frozen=True, slots=True)
class Settings:
    """Validated runtime settings."""

    bot_token: str
    allowed_user_ids: frozenset[int]
    data_dir: Path
    download_sleep_range: str
    gallery_dl_retries: int
    max_concurrent_jobs: int
    max_queue_size: int
    max_queued_jobs_per_user: int
    max_job_retries: int
    job_retry_delay_seconds: float
    cookie_max_size_bytes: int
    max_job_files: int
    max_job_total_bytes: int
    min_free_disk_bytes: int
    stale_job_hours: float
    send_images_as_document: bool
    telegram_api_base_url: str
    max_telegram_upload_bytes: int
    log_level: str
    progress_update_seconds: float
    gallery_dl_binary: str = "gallery-dl"

    @property
    def jobs_dir(self) -> Path:
        return self.data_dir / "jobs"

    @property
    def cookies_dir(self) -> Path:
        return self.data_dir / "cookies"

    @property
    def gallery_dl_config(self) -> Path:
        return Path(__file__).resolve().parent.parent / "gallery-dl.conf"

    @classmethod
    def from_env(cls) -> "Settings":
        token = _required("BOT_TOKEN")
        max_job_retries = _nonnegative_int("MAX_JOB_RETRIES", 3)
        if max_job_retries > 10:
            raise ConfigError("MAX_JOB_RETRIES không được lớn hơn 10 để tránh job chạy mất kiểm soát.")
        gallery_dl_retries = _nonnegative_int("GALLERY_DL_RETRIES", 4)
        if gallery_dl_retries > 20:
            raise ConfigError("GALLERY_DL_RETRIES không được lớn hơn 20.")
        api_base = os.getenv("TELEGRAM_API_BASE_URL", "https://api.telegram.org").strip().rstrip("/")
        if not api_base.startswith(("http://", "https://")):
            raise ConfigError("TELEGRAM_API_BASE_URL phải là URL HTTP hoặc HTTPS.")
        log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper()
        if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ConfigError("LOG_LEVEL không hợp lệ.")

        return cls(
            bot_token=token,
            allowed_user_ids=_allowed_users(),
            data_dir=Path(os.getenv("DATA_DIR", "/data")).expanduser().resolve(),
            download_sleep_range=_sleep_range(),
            gallery_dl_retries=gallery_dl_retries,
            max_concurrent_jobs=_positive_int("MAX_CONCURRENT_JOBS", 1),
            max_queue_size=_positive_int("MAX_QUEUE_SIZE", 10),
            max_queued_jobs_per_user=_positive_int("MAX_QUEUED_JOBS_PER_USER", 10),
            max_job_retries=max_job_retries,
            job_retry_delay_seconds=_positive_float("JOB_RETRY_DELAY_SECONDS", 15),
            cookie_max_size_bytes=int(_positive_float("COOKIE_MAX_SIZE_MB", 2) * 1024 * 1024),
            max_job_files=_positive_int("MAX_JOB_FILES", 5000),
            max_job_total_bytes=int(_positive_float("MAX_JOB_TOTAL_GB", 10) * 1024**3),
            min_free_disk_bytes=int(_positive_float("MIN_FREE_DISK_GB", 2, allow_zero=True) * 1024**3),
            stale_job_hours=_positive_float("STALE_JOB_HOURS", 6),
            send_images_as_document=_boolean("SEND_IMAGES_AS_DOCUMENT", False),
            telegram_api_base_url=api_base,
            max_telegram_upload_bytes=int(_positive_float("MAX_TELEGRAM_UPLOAD_MB", 49) * 1024 * 1024),
            log_level=log_level,
            progress_update_seconds=_positive_float("PROGRESS_UPDATE_SECONDS", 10),
            gallery_dl_binary=os.getenv("GALLERY_DL_BINARY", "gallery-dl").strip() or "gallery-dl",
        )

    def prepare_directories(self) -> None:
        """Create private writable data directories."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.cookies_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        for directory in (self.jobs_dir, self.cookies_dir):
            directory.chmod(0o700)
