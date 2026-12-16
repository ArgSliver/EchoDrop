"""Clean folder organizer, Snowsky Echo Nano mount detector, and sequential track exporter."""

from __future__ import annotations

import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from echodrop.core.config import AUDIO_EXTENSIONS, EchoDropConfig
from echodrop.core.downloaders.base import CancelFlag, ProgressCallback
from echodrop.core.models import ExportResult
from echodrop.core.sanitizer import parse_plain_track_number
from echodrop.core.taggers.musicbrainz import extract_basic_tags

FAT_ILLEGAL_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
MULTI_SPACE_RE = re.compile(r"\s+")
DAP_HINTS = ("echo", "snowsky", "fiio", "dap", "music", "nano")


@dataclass
class MountedDevice:
    """Represents a mounted removable drive / Snowsky Echo Nano SD card."""

    label: str
    mount_point: Path
    fs_type: str
    is_likely_echo: bool = False

    @property
    def display_name(self) -> str:
        badge = " ★ Echo Nano" if self.is_likely_echo else ""
        return f"{self.label} ({self.mount_point}){badge}"


def sanitize_fat_component(name: str, fallback: str = "Unknown") -> str:
    """Make a path segment safe for FAT32/exFAT SD cards used by Snowsky Echo Nano."""
    cleaned = FAT_ILLEGAL_RE.sub("_", name or "")
    cleaned = MULTI_SPACE_RE.sub(" ", cleaned).strip(" .")
    if not cleaned:
        return fallback
    return cleaned[:120]


def detect_removable_mounts() -> list[MountedDevice]:
    """Inspect /proc/mounts for removable media mounts (/run/media, /media, /mnt)."""
    mounts: list[MountedDevice] = []
    proc_mounts = Path("/proc/mounts")
    if not proc_mounts.exists():
        return mounts

    prefixes = ("/run/media/", "/media/", "/mnt/")
    try:
        lines = proc_mounts.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return mounts

    seen: set[Path] = set()
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        mp_raw = parts[1].replace("\\040", " ")
        fs_type = parts[2]
        if not mp_raw.startswith(prefixes):
            continue
        mp = Path(mp_raw)
        if mp in seen or not mp.is_dir() or not os.access(mp, os.W_OK):
            continue
        seen.add(mp)
        label = mp.name or str(mp)
        likely = any(hint in label.lower() for hint in DAP_HINTS) or fs_type in ("vfat", "exfat", "fuseblk")
        mounts.append(
            MountedDevice(
                label=label,
                mount_point=mp,
                fs_type=fs_type,
                is_likely_echo=any(hint in label.lower() for hint in ("echo", "snowsky", "fiio")),
            )
        )

    mounts.sort(key=lambda m: (not m.is_likely_echo, m.label.lower()))
    return mounts


class EchoNanoExporter:
    """Exports tagged & sanitized audio cleanly in strict track order."""

    def __init__(self, config: EchoDropConfig) -> None:
        self.config = config

    def _build_relative_path(self, tags: dict[str, str], ext: str, fallback_idx: int) -> Path:
        artist = sanitize_fat_component(tags.get("artist") or "", "Unknown Artist")
        album = sanitize_fat_component(tags.get("album") or "", "Singles")
        title = sanitize_fat_component(tags.get("title") or "", f"Track {fallback_idx:02d}")
        track_num, _ = parse_plain_track_number(tags.get("track"), fallback=fallback_idx)

        template = self.config.folder_template or "{artist}/{album}/{track:02d} {title}"
        try:
            rel_str = template.format(artist=artist, album=album, track=track_num, title=title)
        except Exception:
            rel_str = f"{artist}/{album}/{track_num:02d} {title}"

        parts = [sanitize_fat_component(p) for p in rel_str.replace("\\", "/").split("/") if p.strip()]
        if not parts:
            parts = [artist, album, f"{track_num:02d} {title}"]
        parts[-1] = f"{parts[-1]}{ext.lower()}"
        return Path(*parts)

    def export_files(
        self,
        source_files: list[Path],
        destination_root: Path | None = None,
        progress_cb: ProgressCallback | None = None,
        cancel_flag: CancelFlag | None = None,
    ) -> ExportResult:
        dest_root = (destination_root or Path(self.config.export_dir)).expanduser()
        dest_root.mkdir(parents=True, exist_ok=True)
        result = ExportResult(destination_dir=dest_root)

        audio_files = [p for p in source_files if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS]
        if not audio_files:
            result.warnings.append("No audio files to export.")
            return result

        # Collect tags and sort strictly by (album, track_number, title)
        planned: list[tuple[int, str, Path, Path]] = []
        for idx, src in enumerate(audio_files, start=1):
            tags = extract_basic_tags(src)
            track_num, _ = parse_plain_track_number(tags.get("track"), fallback=idx)
            rel_path = self._build_relative_path(tags, src.suffix, fallback_idx=idx)
            planned.append((track_num, tags.get("title", src.stem).lower(), src, dest_root / rel_path))

        planned.sort(key=lambda item: (item[3].parent.as_posix().lower(), item[0], item[1]))

        # Write strictly sequentially with monotonic mtimes so FAT32/exFAT directory order matches album order
        base_mtime = time.time()
        total = len(planned)
        for idx, (_, _, src, target) in enumerate(planned, start=1):
            if cancel_flag:
                cancel_flag.check()
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
            if self.config.sequential_copy:
                # Monotonic timestamps (2-second FAT resolution) + fsync for clean DAP ordering
                ts = base_mtime + idx * 2
                os.utime(target, (ts, ts))
                try:
                    with open(target, "rb") as fh:
                        os.fsync(fh.fileno())
                except OSError:
                    pass
            result.exported_files.append(target)
            if progress_cb:
                progress_cb(idx / total, f"Exported {idx}/{total}: {target.name}")

        # Optional Echo Nano slash-prefixed .m3u playlist
        if self.config.generate_m3u_playlist and result.exported_files:
            album_dir = result.exported_files[0].parent
            playlist_name = f"{sanitize_fat_component(album_dir.name, 'Playlist')}.m3u"
            playlist_path = dest_root / playlist_name
            lines = ["#EXTM3U"]
            for exported in result.exported_files:
                rel_posix = exported.relative_to(dest_root).as_posix()
                lines.append(f"/{rel_posix}")
            playlist_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            result.playlist_path = playlist_path

        return result
