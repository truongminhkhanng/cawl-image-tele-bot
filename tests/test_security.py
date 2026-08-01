from __future__ import annotations

import logging

import pytest

from app.security import RedactingFilter, UnsafeUrlError, validate_public_url, validate_url_syntax


@pytest.mark.parametrize(
    "url",
    ["http://localhost/test", "http://sub.localhost/test", "http://127.0.0.1/test", "http://[::1]/test"],
)
def test_localhost_is_rejected(url: str) -> None:
    with pytest.raises(UnsafeUrlError):
        validate_url_syntax(url)


@pytest.mark.parametrize(
    "url",
    ["http://10.0.0.1/a", "http://192.168.1.1/a", "http://172.16.0.1/a", "http://169.254.169.254/latest"],
)
def test_private_ip_is_rejected(url: str) -> None:
    with pytest.raises(UnsafeUrlError):
        validate_url_syntax(url)


@pytest.mark.asyncio
async def test_public_url_is_accepted() -> None:
    assert await validate_public_url("https://8.8.8.8/image.jpg") == "https://8.8.8.8/image.jpg"


def test_logs_redact_token_cookie_and_query() -> None:
    token = "123456:test-secret-token"
    cookie = "sessionid=extremely-secret"
    record = logging.LogRecord(
        "test",
        logging.INFO,
        __file__,
        1,
        f"token={token} Cookie: {cookie} https://example.com/a?token=url-secret",
        (),
        None,
    )
    assert RedactingFilter((token, cookie)).filter(record)
    output = record.getMessage()
    assert token not in output
    assert cookie not in output
    assert "url-secret" not in output
