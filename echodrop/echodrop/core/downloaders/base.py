"""Abstract downloader interface and shared helpers."""

from __future__ import annotations

import re
import threading
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Callable

from echodrop.core.models import SearchCandidate

ProgressCallback = Callable[[float, str], None]

URL_REGEX = re.compile(r"^https?://", re.IGNORECASE)


class CancelFlag:
    """Thread-safe cancellation token passed through pipeline steps."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        if self._event.is_set():
            raise CancelledError("Operation cancelled by user.")


class CancelledError(RuntimeError):
    """Raised when a user cancels an active job."""


class DownloaderError(RuntimeError):
    """Raised when a download backend encounters an actionable failure."""


def is_url(text: str) -> bool:
    return bool(URL_REGEX.match(text.strip()))


class BaseDownloader(ABC):
    """Common interface implemented by Parabolic/yt-dlp, slskd, and Nicotine+ backends."""

    @abstractmethod
    def health_check(self) -> tuple[bool, str]:
        """Return (is_ready, status_message) for this backend."""

    @abstractmethod
    def search(
        self,
        query: str,
        progress_cb: ProgressCallback | None = None,
        cancel_flag: CancelFlag | None = None,
    ) -> list[SearchCandidate]:
        """Search for candidate tracks or albums matching query or URL."""

    @abstractmethod
    def download(
        self,
        candidate: SearchCandidate,
        dest_dir: Path,
        progress_cb: ProgressCallback | None = None,
        cancel_flag: CancelFlag | None = None,
    ) -> list[Path]:
        """Download the selected candidate into dest_dir and return downloaded audio paths."""
