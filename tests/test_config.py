from __future__ import annotations

from pathlib import Path

import pytest

from app.config import ConfigError, Settings


def configure_required_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("BOT_TOKEN", "123456:test-token")
    monkeypatch.setenv("ALLOWED_USER_IDS", "123")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("GALLERY_DL_RETRIES", raising=False)
    monkeypatch.delenv("MAX_QUEUED_JOBS_PER_USER", raising=False)


def test_queue_and_gallery_retry_defaults(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    configure_required_env(monkeypatch, tmp_path)

    settings = Settings.from_env()

    assert settings.gallery_dl_retries == 4
    assert settings.max_queued_jobs_per_user == 10


@pytest.mark.parametrize("value", ["-1", "21"])
def test_gallery_retry_range_is_validated(
    value: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    configure_required_env(monkeypatch, tmp_path)
    monkeypatch.setenv("GALLERY_DL_RETRIES", value)

    with pytest.raises(ConfigError):
        Settings.from_env()


def test_per_user_queue_must_be_positive(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    configure_required_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MAX_QUEUED_JOBS_PER_USER", "0")

    with pytest.raises(ConfigError):
        Settings.from_env()
