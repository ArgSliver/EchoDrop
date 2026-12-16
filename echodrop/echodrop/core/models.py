"""Core data models for EchoDrop."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class SourceBackend(str, Enum):
    """Download backend options."""

    PARABOLIC = "parabolic"  # Parabolic / yt-dlp (no P2P/torrenting)
    SLSKD = "slskd"          # slskd Soulseek daemon REST API
    NICOTINE = "nicotine"    # Nicotine+ bridge / completed folder watcher
    SLSKD_NICOTINE = "slskd_nicotine"  # Combined: search/grab via slskd, also watch Nicotine+


class TaggerBackend(str, Enum):
    """MusicBrainz tagging backend options."""

    MUSICBRAINZ_BUILTIN = "musicbrainz"  # Native MusicBrainz API + Cover Art Archive
    PICARD_CLI = "picard"                # Installed MusicBrainz Picard via `picard -e`
    BOTH = "picard_then_builtin"         # Try Picard CLI, fall back to built-in MusicBrainz


class UIToolkit(str, Enum):
    """Supported native Linux GUI toolkits."""

    AUTO = "auto"
    GTK4 = "gtk4"
    QT6 = "qt6"


class JobStage(str, Enum):
    """Stages of the EchoDrop pipeline."""

    QUEUED = "Queued"
    SEARCHING = "Searching"
    DOWNLOADING = "Downloading"
    TAGGING = "Tagging (MusicBrainz)"
    SANITIZING = "Sanitizing (Echo Nano)"
    EXPORTING = "Exporting"
    COMPLETED = "Completed"
    FAILED = "Failed"
    CANCELLED = "Cancelled"


@dataclass
class SearchCandidate:
    """A candidate album or track returned by a download backend."""

    id: str
    source: SourceBackend
    title: str
    artist: str = ""
    album: str = ""
    format: str = ""          # e.g., flac, mp3, opus, m4a
    bitrate_kbps: int = 0
    file_count: int = 1
    total_size_bytes: int = 0
    peer_username: str = ""   # Soulseek username when applicable
    has_free_slot: bool = True
    queue_length: int = 0
    score: float = 0.0
    url: str = ""             # For Parabolic / yt-dlp
    files: list[dict[str, Any]] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def size_mb(self) -> float:
        return self.total_size_bytes / (1024 * 1024) if self.total_size_bytes else 0.0

    @property
    def summary_label(self) -> str:
        parts = []
        if self.format:
            parts.append(self.format.upper())
        if self.bitrate_kbps:
            parts.append(f"{self.bitrate_kbps} kbps")
        if self.file_count > 1:
            parts.append(f"{self.file_count} tracks")
        if self.total_size_bytes:
            parts.append(f"{self.size_mb:.1f} MB")
        if self.peer_username:
            slot = "free slot" if self.has_free_slot else f"queue {self.queue_length}"
            parts.append(f"@{self.peer_username} ({slot})")
        return " · ".join(parts)


@dataclass
class TrackMetadata:
    """Clean normalized metadata for a single audio track."""

    title: str
    artist: str
    album: str
    track_number: int
    total_tracks: int = 0
    disc_number: int = 1
    year: str = ""
    genre: str = ""
    album_artist: str = ""
    release_mbid: str = ""
    recording_mbid: str = ""
    cover_art_bytes: bytes | None = None


@dataclass
class SanitizeReport:
    """Summary of Echo Nano sanitization performed on a file or folder."""

    files_processed: int = 0
    id3_on_flac_stripped: int = 0
    extra_tags_removed: int = 0
    track_numbers_fixed: int = 0
    covers_converted: int = 0
    junk_files_removed: int = 0
    warnings: list[str] = field(default_factory=list)


@dataclass
class ExportResult:
    """Summary of exporting sanitized files to library or Echo Nano."""

    destination_dir: Path
    exported_files: list[Path] = field(default_factory=list)
    playlist_path: Path | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class PipelineEvent:
    """Progress update emitted by the pipeline to any UI frontend."""

    job_id: str
    stage: JobStage
    progress: float          # 0.0 to 1.0
    message: str
    detail: str = ""
    cover_bytes: bytes | None = None
    export_result: ExportResult | None = None
    sanitize_report: SanitizeReport | None = None
    error: str = ""
