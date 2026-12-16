"""Parabolic / yt-dlp downloader backend (direct HTTP audio, no torrenting or P2P).

Nickvision Parabolic is a Linux frontend for yt-dlp. This backend:
1. Uses yt-dlp directly (the same engine as Parabolic) to search and download
   single tracks or full album playlists from YouTube, YouTube Music, Bandcamp,
   SoundCloud, etc. in FLAC, MP3, M4A, or Opus.
2. Can also launch the installed Parabolic GUI app and scan Parabolic's download
   directory so files saved in Parabolic flow straight into MusicBrainz + Echo Nano.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from echodrop.core.config import AUDIO_EXTENSIONS, EchoDropConfig
from echodrop.core.downloaders.base import (
    BaseDownloader,
    CancelFlag,
    DownloaderError,
    ProgressCallback,
    is_url,
)
from echodrop.core.models import SearchCandidate, SourceBackend

PERCENT_RE = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")
ITEM_RE = re.compile(r"\[download\]\s+Downloading\s+item\s+(\d+)\s+of\s+(\d+)")
MPREB_BROWSE_RE = re.compile(r"music\.youtube\.com/browse/(MPREb_[A-Za-z0-9_-]+)", re.IGNORECASE)
OLAK_PLAYLIST_RE = re.compile(r"OLAK5uy_[A-Za-z0-9_-]{20,}")


def _resolve_ytm_album_url(url: str) -> str:
    """Resolve YouTube Music /browse/MPREb_... album links to /playlist?list=OLAK5uy_..."""
    trimmed = url.strip()
    m = MPREB_BROWSE_RE.search(trimmed)
    if not m:
        return trimmed
    browse_id = m.group(1)
    try:
        import requests

        resp = requests.post(
            "https://music.youtube.com/youtubei/v1/browse?prettyPrint=false",
            json={
                "context": {
                    "client": {
                        "clientName": "WEB_REMIX",
                        "clientVersion": "1.20260101.01.00",
                        "hl": "en",
                        "gl": "US",
                    }
                },
                "browseId": browse_id,
            },
            headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
                "Origin": "https://music.youtube.com",
                "Referer": "https://music.youtube.com/",
            },
            timeout=12,
        )
        if resp.ok:
            hit = OLAK_PLAYLIST_RE.search(resp.text)
            if hit:
                return f"https://music.youtube.com/playlist?list={hit.group(0)}"
    except Exception:
        pass
    return trimmed


def _is_radio_mix_watch_url(url: str) -> bool:
    """Detect YouTube / YT Music single-track links with an auto-generated Mix/Radio list=RD..."""
    parsed = urlparse(url.strip())
    if "watch" not in parsed.path:
        return False
    params = parse_qs(parsed.query)
    lists = params.get("list") or []
    return any(lst.startswith(("RD", "LM")) for lst in lists)


def _is_album_or_playlist_url(url: str) -> bool:
    parsed = urlparse(url.strip())
    if "/playlist" in parsed.path or "/browse/" in parsed.path or "/album/" in parsed.path:
        return True
    params = parse_qs(parsed.query)
    lists = params.get("list") or []
    return any(lst and not lst.startswith(("RD", "LM")) for lst in lists)


class ParabolicDownloader(BaseDownloader):
    """Download music via yt-dlp (Parabolic's engine) or ingest from Parabolic's folder."""

    def __init__(self, config: EchoDropConfig) -> None:
        self.config = config

    def _resolve_ytdlp_cmd(self) -> list[str] | None:
        """Resolve yt-dlp command safely (avoids broken pip shebangs inside mounted AppImages)."""
        appdir = os.environ.get("ECHODROP_APPDIR") or os.environ.get("APPDIR")
        if appdir:
            bundled_py = Path(appdir) / "usr" / "python" / "bin" / "python3"
            if bundled_py.is_file():
                return [str(bundled_py), "-I", "-m", "yt_dlp"]

        # If running from a Python env that already has yt_dlp installed, prefer python -m yt_dlp
        if self.config.parabolic_binary == "yt-dlp" and importlib.util.find_spec("yt_dlp") is not None:
            return [sys.executable, "-m", "yt_dlp"]

        binary = shutil.which(self.config.parabolic_binary) or shutil.which("yt-dlp")
        if binary:
            return [binary]
        return None

    def _resolve_ffmpeg(self) -> str | None:
        return shutil.which("ffmpeg")

    def _js_runtime_args(self) -> list[str]:
        """Enable JS runtimes for yt-dlp-ejs YouTube / YouTube Music challenge solving."""
        args: list[str] = ["--js-runtimes", "deno", "--js-runtimes", "node", "--js-runtimes", "bun"]
        appdir = os.environ.get("ECHODROP_APPDIR") or os.environ.get("APPDIR")
        bundled_qjs = Path(appdir) / "usr" / "bin" / "qjs" if appdir else None
        if bundled_qjs and bundled_qjs.is_file():
            args.extend(["--js-runtimes", f"quickjs:{bundled_qjs}"])
        else:
            args.extend(["--js-runtimes", "quickjs"])
        return args

    def health_check(self) -> tuple[bool, str]:
        ytdlp = self._resolve_ytdlp_cmd()
        ffmpeg = self._resolve_ffmpeg()
        if not ytdlp:
            return (
                False,
                "yt-dlp not found. Install yt-dlp (e.g. pip install yt-dlp or apt/pacman) to use Parabolic mode.",
            )
        if not ffmpeg:
            return (
                False,
                "ffmpeg not found. Install ffmpeg so audio can be extracted cleanly to FLAC/MP3.",
            )
        return True, f"Ready (yt-dlp + ffmpeg · output: {self.config.parabolic_audio_format.upper()})"

    def launch_parabolic_app(self, url: str = "") -> tuple[bool, str]:
        """Launch Nickvision Parabolic desktop app if installed."""
        cmd = shlex.split(self.config.parabolic_app_command)
        if not cmd:
            return False, "No Parabolic launch command configured."
        if shutil.which(cmd[0]) is None:
            return False, f"Command '{cmd[0]}' not found. Install Parabolic via Flathub or set its path in Settings."
        if url:
            cmd.append(url)
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, "Launched Parabolic."
        except OSError as exc:
            return False, f"Failed to launch Parabolic: {exc}"

    def scan_parabolic_watch_dir(self) -> list[Path]:
        """List folders or standalone audio files present in Parabolic's download directory."""
        watch_dir = Path(self.config.parabolic_watch_dir).expanduser()
        if not watch_dir.exists():
            return []
        found: list[Path] = []
        for entry in sorted(watch_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if entry.is_dir():
                if any(f.suffix.lower() in AUDIO_EXTENSIONS for f in entry.rglob("*") if f.is_file()):
                    found.append(entry)
            elif entry.is_file() and entry.suffix.lower() in AUDIO_EXTENSIONS:
                found.append(entry)
        return found

    def build_search_command(self, query: str, limit: int = 8) -> list[str]:
        ytdlp_cmd = self._resolve_ytdlp_cmd() or [self.config.parabolic_binary]
        target = query.strip()
        cmd = [
            *ytdlp_cmd,
            *self._js_runtime_args(),
            "--flat-playlist",
            "--dump-json",
            "--no-warnings",
            "--ignore-errors",
        ]
        if is_url(target):
            if _is_radio_mix_watch_url(target):
                cmd.append("--no-playlist")
        else:
            target = f"ytsearch{limit}:{target}"
        if self.config.parabolic_cookies_browser:
            cmd.extend(["--cookies-from-browser", self.config.parabolic_cookies_browser])
        cmd.append(target)
        return cmd

    def build_download_command(self, url: str, dest_dir: Path, is_playlist: bool | None = None) -> list[str]:
        ytdlp_cmd = self._resolve_ytdlp_cmd() or [self.config.parabolic_binary]
        fmt = (self.config.parabolic_audio_format or "flac").lower()
        quality = str(self.config.parabolic_audio_quality or "0")
        output_template = str(dest_dir / "%(playlist_index|01)02d - %(title).160B.%(ext)s")
        cmd = [
            *ytdlp_cmd,
            *self._js_runtime_args(),
            "--newline",
            "--no-warnings",
            "--ignore-errors",
            "--concurrent-fragments",
            "4",
            "--retries",
            "5",
            "--fragment-retries",
            "5",
            "--retry-sleep",
            "exp=1:8",
            "-f",
            "bestaudio/best",
            "--extract-audio",
            "--audio-format",
            fmt,
            "--audio-quality",
            quality,
            "--add-metadata",
            "--embed-thumbnail",
            "--convert-thumbnails",
            "jpg",
            "--output",
            output_template,
        ]
        if is_playlist is True or (is_playlist is None and _is_album_or_playlist_url(url)):
            cmd.append("--yes-playlist")
        elif is_playlist is False or _is_radio_mix_watch_url(url):
            cmd.append("--no-playlist")
        if self.config.parabolic_cookies_browser:
            cmd.extend(["--cookies-from-browser", self.config.parabolic_cookies_browser])
        cmd.append(url)
        return cmd

    @staticmethod
    def parse_search_json_lines(stdout: str, original_query: str) -> list[SearchCandidate]:
        entries: list[dict[str, Any]] = []
        for line in stdout.splitlines():
            line = line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue

        if not entries:
            return []

        # If the user pasted a direct playlist / album URL with multiple entries, return one album candidate
        if is_url(original_query) and len(entries) > 1:
            raw_pl = str(entries[0].get("playlist_title") or entries[0].get("album") or "Playlist / Album")
            playlist_title = re.sub(r"^(?:Album|EP|Single)\s*[-–—:]\s*", "", raw_pl, flags=re.IGNORECASE).strip() or raw_pl
            artist = entries[0].get("playlist_uploader") or entries[0].get("uploader") or entries[0].get("channel") or ""
            return [
                SearchCandidate(
                    id=f"parabolic-playlist-{entries[0].get('playlist_id', 'url')}",
                    source=SourceBackend.PARABOLIC,
                    title=playlist_title,
                    artist=str(artist),
                    album=playlist_title,
                    format="web-audio",
                    file_count=len(entries),
                    score=100.0,
                    url=original_query.strip(),
                    raw={"entries": entries},
                )
            ]

        candidates: list[SearchCandidate] = []
        for idx, item in enumerate(entries):
            url = item.get("webpage_url") or item.get("url") or ""
            if url and not url.startswith("http") and item.get("id"):
                url = f"https://www.youtube.com/watch?v={item['id']}"
            title = str(item.get("title") or item.get("track") or "Untitled")
            artist = str(item.get("artist") or item.get("uploader") or item.get("channel") or "")
            album = str(item.get("album") or "")
            duration = item.get("duration") or 0
            label_title = f"{title} ({int(duration // 60)}:{int(duration % 60):02d})" if duration else title
            candidates.append(
                SearchCandidate(
                    id=f"parabolic-{item.get('id', idx)}",
                    source=SourceBackend.PARABOLIC,
                    title=label_title,
                    artist=artist,
                    album=album,
                    format="web-audio",
                    file_count=1,
                    score=max(10.0, 95.0 - idx * 5.0),
                    url=url or original_query.strip(),
                    raw=item,
                )
            )
        return candidates

    def search(
        self,
        query: str,
        progress_cb: ProgressCallback | None = None,
        cancel_flag: CancelFlag | None = None,
    ) -> list[SearchCandidate]:
        ok, msg = self.health_check()
        if not ok:
            raise DownloaderError(msg)
        if cancel_flag:
            cancel_flag.check()
        resolved_query = _resolve_ytm_album_url(query) if is_url(query) else query
        if progress_cb:
            progress_cb(0.15, f"Querying Parabolic/yt-dlp for '{resolved_query.strip()}'...")

        cmd = self.build_search_command(resolved_query)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=45,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise DownloaderError("yt-dlp search timed out after 45 seconds.") from exc
        except OSError as exc:
            raise DownloaderError(f"Failed to run yt-dlp: {exc}") from exc

        if cancel_flag:
            cancel_flag.check()

        candidates = self.parse_search_json_lines(proc.stdout, resolved_query)
        if not candidates and is_url(resolved_query):
            # Fallback: URL may still be downloadable even if flat-playlist returned nothing
            candidates = [
                SearchCandidate(
                    id="parabolic-direct-url",
                    source=SourceBackend.PARABOLIC,
                    title=resolved_query.strip(),
                    format=self.config.parabolic_audio_format,
                    url=resolved_query.strip(),
                    score=100.0,
                )
            ]

        if progress_cb:
            progress_cb(1.0, f"Found {len(candidates)} Parabolic/yt-dlp result(s).")
        return candidates

    def download(
        self,
        candidate: SearchCandidate,
        dest_dir: Path,
        progress_cb: ProgressCallback | None = None,
        cancel_flag: CancelFlag | None = None,
    ) -> list[Path]:
        ok, msg = self.health_check()
        if not ok:
            raise DownloaderError(msg)
        if not candidate.url:
            raise DownloaderError("Selected Parabolic candidate has no URL.")

        dest_dir.mkdir(parents=True, exist_ok=True)
        resolved_url = _resolve_ytm_album_url(candidate.url)
        is_pl = (candidate.file_count > 1) or _is_album_or_playlist_url(resolved_url)
        cmd = self.build_download_command(resolved_url, dest_dir, is_playlist=is_pl)
        if progress_cb:
            progress_cb(0.05, f"Downloading audio via Parabolic/yt-dlp ({self.config.parabolic_audio_format.upper()})...")

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        output_tail: list[str] = []
        current_item = 1
        total_items = max(1, candidate.file_count)
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                if cancel_flag and cancel_flag.is_cancelled:
                    proc.terminate()
                    proc.wait(timeout=5)
                    cancel_flag.check()
                stripped = line.strip()
                if stripped:
                    output_tail.append(stripped)
                    output_tail = output_tail[-25:]
                    item_m = ITEM_RE.search(stripped)
                    if item_m:
                        current_item = int(item_m.group(1))
                        total_items = max(1, int(item_m.group(2)))
                        if progress_cb:
                            base = (current_item - 1) / total_items
                            progress_cb(min(0.95, 0.05 + base * 0.88), f"Downloading track {current_item}/{total_items}...")
                        continue
                    match = PERCENT_RE.search(stripped)
                    if match and progress_cb:
                        pct = float(match.group(1)) / 100.0
                        overall = ((current_item - 1) + pct) / total_items
                        prefix = f"Track {current_item}/{total_items} · " if total_items > 1 else ""
                        progress_cb(min(0.95, 0.05 + overall * 0.88), f"{prefix}Downloading: {match.group(1)}%")
                    elif stripped.startswith("[ExtractAudio]") and progress_cb:
                        prefix = f"Track {current_item}/{total_items} · " if total_items > 1 else ""
                        progress_cb(min(0.96, 0.05 + (current_item / total_items) * 0.88), f"{prefix}Extracting audio...")
            ret = proc.wait()
        finally:
            proc.stdout.close()

        audio_files = sorted(
            p for p in dest_dir.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS
        )
        if not audio_files:
            tail = "\n".join(output_tail[-6:])
            hint = ""
            if "403" in tail or "Sign in" in tail:
                hint = (
                    "\nTip: If YouTube is blocking/throttling this request, open Settings → Parabolic "
                    "and set 'Cookies Browser' to your browser (e.g. firefox, chromium, brave)."
                )
            raise DownloaderError(f"yt-dlp exited with code {ret}:\n{tail}{hint}")

        if progress_cb:
            note = f"Downloaded {len(audio_files)} audio file(s)."
            if ret != 0:
                note += " (Some unavailable tracks were skipped.)"
            progress_cb(1.0, note)
        return audio_files
