"""Private per-user Netscape cookie storage."""

from __future__ import annotations

import asyncio
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.models import Platform
from app.security import is_path_within


COOKIE_ALIASES: dict[str, Platform] = {
    "ig.txt": Platform.INSTAGRAM,
    "instagram.txt": Platform.INSTAGRAM,
    "fb.txt": Platform.FACEBOOK,
    "facebook.txt": Platform.FACEBOOK,
    "x.txt": Platform.TWITTER,
    "twitter.txt": Platform.TWITTER,
}


class CookieValidationError(ValueError):
    """Raised for unsafe or malformed cookie uploads."""


@dataclass(frozen=True, slots=True)
class CookieInfo:
    platform: Platform
    updated_at: datetime
    size: int


def platform_from_filename(filename: str) -> Platform | None:
    return COOKIE_ALIASES.get(Path(filename).name.lower())


def platform_from_hostname(hostname: str | None) -> Platform | None:
    host = (hostname or "").rstrip(".").lower()
    if host in {"instagram.com", "www.instagram.com"} or host.endswith(".instagram.com"):
        return Platform.INSTAGRAM
    if host in {"facebook.com", "www.facebook.com", "m.facebook.com", "fb.watch"} or host.endswith(".facebook.com"):
        return Platform.FACEBOOK
    if host in {"x.com", "www.x.com", "twitter.com", "www.twitter.com"} or host.endswith((".x.com", ".twitter.com")):
        return Platform.TWITTER
    return None


def validate_netscape_cookie(data: bytes, max_size: int) -> None:
    """Validate a small Mozilla/Netscape cookies.txt payload."""
    if not data:
        raise CookieValidationError("File cookie trống.")
    if len(data) > max_size:
        raise CookieValidationError("File cookie vượt quá giới hạn dung lượng.")
    if b"\x00" in data:
        raise CookieValidationError("File cookie không phải file text hợp lệ.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CookieValidationError("File cookie phải là text UTF-8.") from exc

    valid_rows = 0
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip("\r\n")
        if not line or (line.startswith("#") and not line.startswith("#HttpOnly_")):
            continue
        fields = line.split("\t")
        if len(fields) != 7:
            raise CookieValidationError(f"Dòng cookie {line_number} không có đúng 7 trường.")
        domain, include_subdomains, path, secure, expires, name, _value = fields
        normalized_domain = domain.removeprefix("#HttpOnly_")
        if not normalized_domain or not path or not name:
            raise CookieValidationError(f"Dòng cookie {line_number} thiếu trường bắt buộc.")
        if include_subdomains.upper() not in {"TRUE", "FALSE"} or secure.upper() not in {"TRUE", "FALSE"}:
            raise CookieValidationError(f"Dòng cookie {line_number} có trường boolean không hợp lệ.")
        try:
            int(expires)
        except ValueError as exc:
            raise CookieValidationError(f"Dòng cookie {line_number} có thời hạn không hợp lệ.") from exc
        valid_rows += 1
    if valid_rows == 0:
        raise CookieValidationError("Không tìm thấy dòng cookie Netscape hợp lệ.")


class CookieStore:
    def __init__(self, root: Path, max_size: int) -> None:
        self.root = root.resolve()
        self.max_size = max_size
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def user_dir(self, user_id: int) -> Path:
        if user_id <= 0:
            raise ValueError("Invalid Telegram user ID")
        directory = self.root / str(user_id)
        if not is_path_within(directory, self.root):
            raise ValueError("Unsafe cookie directory")
        return directory

    def path_for(self, user_id: int, platform: Platform) -> Path:
        return self.user_dir(user_id) / f"{platform.value}.txt"

    async def save(self, user_id: int, platform: Platform, data: bytes) -> Path:
        validate_netscape_cookie(data, self.max_size)
        return await asyncio.to_thread(self._save_sync, user_id, platform, data)

    def _save_sync(self, user_id: int, platform: Platform, data: bytes) -> Path:
        directory = self.user_dir(user_id)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)
        destination = self.path_for(user_id, platform)
        temp_path: Path | None = None
        try:
            fd, raw_path = tempfile.mkstemp(prefix=".cookie-", suffix=".tmp", dir=directory)
            temp_path = Path(raw_path)
            os.chmod(temp_path, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, destination)
            destination.chmod(0o600)
            return destination
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    def existing_path(self, user_id: int, platform: Platform | None) -> Path | None:
        if platform is None:
            return None
        path = self.path_for(user_id, platform)
        if path.is_file() and not path.is_symlink() and is_path_within(path, self.root):
            return path
        return None

    async def list(self, user_id: int) -> list[CookieInfo]:
        return await asyncio.to_thread(self._list_sync, user_id)

    def _list_sync(self, user_id: int) -> list[CookieInfo]:
        result: list[CookieInfo] = []
        for platform in Platform:
            path = self.existing_path(user_id, platform)
            if path is None:
                continue
            stat = path.stat(follow_symlinks=False)
            result.append(
                CookieInfo(
                    platform=platform,
                    updated_at=datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc),
                    size=stat.st_size,
                )
            )
        return result

    async def delete(self, user_id: int, platform: Platform) -> bool:
        path = self.path_for(user_id, platform)
        if path.is_symlink() or not is_path_within(path, self.root):
            return False
        existed = path.is_file()
        path.unlink(missing_ok=True)
        return existed
