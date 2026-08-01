"""URL validation, path confinement, and secret redaction."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import socket
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


MAX_URL_LENGTH = 4096
URL_PATTERN = re.compile(r"https?://[^\s<>\]\[\"']+", re.IGNORECASE)
SENSITIVE_QUERY_PATTERN = re.compile(r"(?i)(token|key|secret|auth|session|signature|sig)=([^&\s]+)")
COOKIE_HEADER_PATTERN = re.compile(r"(?i)\b(cookie|set-cookie|authorization)\s*[:=]\s*[^\r\n]*")


class UnsafeUrlError(ValueError):
    """Raised when a URL can reach a non-public destination."""


def extract_first_url(text: str) -> str | None:
    """Return the first HTTP(S) URL in text, trimming common punctuation."""
    match = URL_PATTERN.search(text)
    if not match:
        return None
    return match.group(0).rstrip(".,;:!?)】}")


def _is_public_ip(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    return address.is_global


def validate_url_syntax(url: str) -> tuple[str, int]:
    """Validate URL syntax and literal hosts before DNS resolution."""
    if len(url) > MAX_URL_LENGTH:
        raise UnsafeUrlError("URL quá dài.")
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise UnsafeUrlError("Chỉ chấp nhận URL HTTP hoặc HTTPS.")
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeUrlError("URL chứa thông tin đăng nhập không được chấp nhận.")
    hostname = parsed.hostname
    if not hostname:
        raise UnsafeUrlError("URL không có hostname hợp lệ.")
    hostname = hostname.rstrip(".").lower()
    if hostname == "localhost" or hostname.endswith(".localhost"):
        raise UnsafeUrlError("Không được truy cập localhost.")
    try:
        literal = ipaddress.ip_address(hostname.split("%", 1)[0])
    except ValueError:
        literal = None
    if literal is not None and not literal.is_global:
        raise UnsafeUrlError("Địa chỉ mạng nội bộ hoặc đặc biệt không được chấp nhận.")
    try:
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    except ValueError as exc:
        raise UnsafeUrlError("Cổng trong URL không hợp lệ.") from exc
    return hostname, port


async def resolve_public_addresses(hostname: str, port: int) -> tuple[str, ...]:
    """Resolve a hostname and reject every non-public answer."""
    loop = asyncio.get_running_loop()
    try:
        results = await loop.getaddrinfo(
            hostname,
            port,
            family=socket.AF_UNSPEC,
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        raise UnsafeUrlError("Không thể phân giải DNS của URL.") from exc
    addresses = tuple(dict.fromkeys(result[4][0] for result in results))
    if not addresses:
        raise UnsafeUrlError("Hostname không có địa chỉ IP.")
    if any(not _is_public_ip(address) for address in addresses):
        raise UnsafeUrlError("DNS trả về địa chỉ mạng nội bộ hoặc đặc biệt.")
    return addresses


async def validate_public_url(url: str) -> str:
    """Perform SSRF checks before and after DNS resolution."""
    hostname, port = validate_url_syntax(url)
    await resolve_public_addresses(hostname, port)
    return url


def redact_url(url: str) -> str:
    """Remove credentials, query, and fragments from a URL before logging."""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or "invalid-host"
        if parsed.port:
            host = f"{host}:{parsed.port}"
        return urlunsplit((parsed.scheme, host, parsed.path, "", ""))
    except (TypeError, ValueError):
        return "<url-không-hợp-lệ>"


def is_path_within(path: Path, root: Path) -> bool:
    """Return whether a resolved path is strictly contained by a root."""
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return path.resolve() != root.resolve()


def redact_text(value: str, secrets: tuple[str, ...] = ()) -> str:
    """Best-effort redaction for server log messages."""
    redacted = value
    for secret in secrets:
        if secret:
            redacted = redacted.replace(secret, "<redacted>")
    redacted = SENSITIVE_QUERY_PATTERN.sub(lambda m: f"{m.group(1)}=<redacted>", redacted)
    redacted = COOKIE_HEADER_PATTERN.sub(lambda m: f"{m.group(1)}: <redacted>", redacted)
    redacted = re.sub(r"(https?://[^\s?#]+)\?[^\s]+", r"\1?<redacted>", redacted)
    return redacted


class RedactingFilter(logging.Filter):
    """Redact registered secrets without mutating application state."""

    def __init__(self, secrets: tuple[str, ...] = ()) -> None:
        super().__init__()
        self.secrets = secrets

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        record.msg = redact_text(message, self.secrets)
        record.args = ()
        return True
