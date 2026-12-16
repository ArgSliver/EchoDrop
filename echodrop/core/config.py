"""XDG-compliant configuration management for EchoDrop."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from echodrop.core.models import SourceBackend, TaggerBackend, UIToolkit

AUDIO_EXTENSIONS = {".flac", ".mp3", ".m4a", ".ogg", ".opus", ".wav", ".aiff", ".alac", ".aac", ".wma"}


def get_config_dir() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "echodrop"


def get_cache_dir() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return base / "echodrop"


def get_config_path() -> Path:
    return get_config_dir() / "config.json"


@dataclass
class EchoDropConfig:
    """Persistent user configuration shared by both GTK4 and Qt6 UIs."""

    # UI preferences
    ui_toolkit: str = UIToolkit.AUTO.value
    source_backend: str = SourceBackend.PARABOLIC.value
    tagger_backend: str = TaggerBackend.MUSICBRAINZ_BUILTIN.value

    # Parabolic / yt-dlp settings
    parabolic_audio_format: str = "flac"  # flac, mp3, m4a, opus
    parabolic_audio_quality: str = "0"    # 0 = best
    parabolic_binary: str = "yt-dlp"
    parabolic_app_command: str = "flatpak run org.nickvision.tubeconverter"
    parabolic_watch_dir: str = str(Path.home() / "Downloads" / "Parabolic")
    parabolic_cookies_browser: str = ""   # optional: firefox, chromium, brave, etc.

    # slskd settings
    slskd_url: str = "http://127.0.0.1:5030"
    slskd_api_key: str = ""
    slskd_download_dir: str = str(Path.home() / "Downloads" / "slskd")
    slskd_prefer_lossless: bool = True
    slskd_search_timeout_sec: int = 12
    slskd_download_timeout_sec: int = 600
    slskd_max_queue_length: int = 100

    # Nicotine+ settings
    nicotine_download_dir: str = str(Path.home() / ".local" / "share" / "nicotine" / "downloads")
    nicotine_bridge_dir: str = str(get_cache_dir() / "nicotine_bridge")
    nicotine_binary: str = "nicotine"

    # MusicBrainz / Picard settings
    picard_binary: str = "picard"
    picard_timeout_sec: int = 120
    musicbrainz_user_agent: str = "EchoDrop/0.1.6 (https://github.com/ArgSliver/EchoDrop)"
    fetch_cover_art: bool = True

    # Snowsky Echo Nano sanitization settings
    echo_sanitize_enabled: bool = True
    echo_cover_size: int = 500            # 500x500 baseline JPEG (fast & safe on Echo Nano)
    echo_jpeg_quality: int = 88
    echo_strip_extra_tags: bool = True
    echo_keep_album_artist: bool = False  # Echo Nano firmware can split/misgroup when extra tags conflict
    echo_strip_id3_from_flac: bool = True
    echo_plain_track_numbers: bool = True
    echo_remove_junk_files: bool = True

    # Export settings
    staging_dir: str = str(get_cache_dir() / "staging")
    export_dir: str = str(Path.home() / "Music" / "EchoNano")
    folder_template: str = "{artist}/{album}/{track:02d} {title}"
    sequential_copy: bool = True          # Copy in strict sorted track order for FAT32/exFAT DAPs
    generate_m3u_playlist: bool = False   # Echo Nano slash-prefixed .m3u playlist

    # Recent history
    recent_queries: list[str] = field(default_factory=list)

    def save(self, path: Path | None = None) -> Path:
        target = path or get_config_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        return target

    @classmethod
    def load(cls, path: Path | None = None) -> "EchoDropConfig":
        target = path or get_config_path()
        if not target.exists():
            cfg = cls()
            return cfg
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cls()
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        return cls(**filtered)

    def add_recent_query(self, query: str) -> None:
        q = query.strip()
        if not q:
            return
        self.recent_queries = [q] + [item for item in self.recent_queries if item != q]
        self.recent_queries = self.recent_queries[:20]
