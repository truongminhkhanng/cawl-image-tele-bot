from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    value = Settings(
        bot_token="123456:test-secret-token",
        allowed_user_ids=frozenset({123}),
        data_dir=data_dir,
        download_sleep_range="2-4",
        gallery_dl_retries=4,
        max_concurrent_jobs=1,
        max_queue_size=2,
        max_queued_jobs_per_user=2,
        max_job_retries=3,
        job_retry_delay_seconds=0.01,
        cookie_max_size_bytes=2 * 1024 * 1024,
        max_job_files=100,
        max_job_total_bytes=100 * 1024 * 1024,
        min_free_disk_bytes=0,
        stale_job_hours=6,
        send_images_as_document=False,
        telegram_api_base_url="https://api.telegram.org",
        max_telegram_upload_bytes=49 * 1024 * 1024,
        log_level="INFO",
        progress_update_seconds=60,
        gallery_dl_binary="gallery-dl",
    )
    value.prepare_directories()
    return value


@pytest.fixture
def valid_cookie() -> bytes:
    return (
        b"# Netscape HTTP Cookie File\n"
        b".example.com\tTRUE\t/\tTRUE\t2147483647\tsessionid\ttest-value\n"
    )
