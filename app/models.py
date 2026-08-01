"""Shared domain models."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class Platform(str, Enum):
    INSTAGRAM = "instagram"
    FACEBOOK = "facebook"
    TWITTER = "twitter"

    @property
    def display_name(self) -> str:
        return {
            Platform.INSTAGRAM: "Instagram",
            Platform.FACEBOOK: "Facebook",
            Platform.TWITTER: "X/Twitter",
        }[self]


class JobState(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    RETRY_WAIT = "retry_wait"
    CANCELLING = "cancelling"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(slots=True)
class JobStats:
    downloaded: int = 0
    sent: int = 0
    failed: int = 0
    downloaded_bytes: int = 0
    temporary_bytes: int = 0
    duplicate_skipped: int = 0
    started_at: float = field(default_factory=time.monotonic)

    @property
    def elapsed_seconds(self) -> int:
        return max(0, int(time.monotonic() - self.started_at))


@dataclass(frozen=True, slots=True)
class MediaItem:
    path: Path
    sequence: int
    identity: str = ""


@dataclass(slots=True)
class DownloadResult:
    return_code: int
    stderr: str
    limit_error: str | None = None

    @property
    def unsupported(self) -> bool:
        lowered = self.stderr.lower()
        return "unsupported url" in lowered or "no suitable extractor" in lowered


@dataclass(slots=True)
class JobRuntime:
    job_id: str
    user_id: int
    chat_id: int
    url: str
    job_dir: Path
    status_message_id: int
    attempt: int = 0
    max_attempts: int = 1
    retry_at: float | None = None
    stats: JobStats = field(default_factory=JobStats)
    state: JobState = JobState.QUEUED
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    ready_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    process: asyncio.subprocess.Process | None = None
    queue: asyncio.Queue[MediaItem | None] | None = None
    last_error: str | None = None
    user_cancelled: bool = False
    delivered_keys: set[str] = field(default_factory=set)
    media_sequences: dict[str, int] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
