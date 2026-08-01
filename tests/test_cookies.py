from __future__ import annotations

import stat
import os
from pathlib import Path

import pytest

from app.cookies import CookieStore, CookieValidationError, platform_from_filename, validate_netscape_cookie
from app.models import Platform


@pytest.mark.parametrize(
    ("filename", "platform"),
    [
        ("ig.txt", Platform.INSTAGRAM),
        ("instagram.txt", Platform.INSTAGRAM),
        ("FB.TXT", Platform.FACEBOOK),
        ("facebook.txt", Platform.FACEBOOK),
        ("x.txt", Platform.TWITTER),
        ("twitter.txt", Platform.TWITTER),
    ],
)
def test_cookie_aliases(filename: str, platform: Platform) -> None:
    assert platform_from_filename(filename) is platform


def test_binary_cookie_is_rejected() -> None:
    with pytest.raises(CookieValidationError):
        validate_netscape_cookie(b"abc\x00def", 1024)


@pytest.mark.asyncio
async def test_cookie_saved_with_safe_permission(tmp_path: Path, valid_cookie: bytes) -> None:
    store = CookieStore(tmp_path / "cookies", 1024)
    path = await store.save(123, Platform.INSTAGRAM, valid_cookie)
    assert path.read_bytes() == valid_cookie
    if os.name == "nt":
        pytest.skip("Windows ACL does not expose POSIX mode 0600; production image is Linux")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
