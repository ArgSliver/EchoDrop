"""Nicotine+ integration backend (bridge plugin + completed-downloads watcher)."""

from __future__ import annotations

import json
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from echodrop.core.config import AUDIO_EXTENSIONS, EchoDropConfig
from echodrop.core.downloaders.base import (
    BaseDownloader,
    CancelFlag,
    DownloaderError,
    ProgressCallback,
)
from echodrop.core.models import SearchCandidate, SourceBackend


class NicotineDownloader(BaseDownloader):
    """Integrates with Nicotine+ via the bundled EchoDrop Bridge plugin and downloads folder.

    Workflow:
    - Lists completed albums/tracks already in Nicotine+'s download folder or reported by the
      `echodrop_bridge` Nicotine+ plugin so you can pull them in 1 click.
    - Can send a search request to a running Nicotine+ instance via the bridge directory
      (or launch Nicotine+) and wait for the finished album folder to appear cleanly.
    """

    def __init__(self, config: EchoDropConfig) -> None:
        self.config = config

    @property
    def download_dir(self) -> Path:
        return Path(self.config.nicotine_download_dir).expanduser()

    @property
    def bridge_dir(self) -> Path:
        return Path(self.config.nicotine_bridge_dir).expanduser()

    def health_check(self) -> tuple[bool, str]:
        nic_bin = shutil.which(self.config.nicotine_binary) or shutil.which("nicotine")
        dl_exists = self.download_dir.exists()
        plugin_installed = (
            Path.home() / ".local" / "share" / "nicotine" / "plugins" / "echodrop_bridge" / "__init__.py"
        ).exists()
        if not nic_bin and not dl_exists:
            return (
                False,
                "Nicotine+ binary not found and download folder does not exist yet. "
                "Install Nicotine+ or set its downloads folder in Settings.",
            )
        bridge_note = "plugin active" if plugin_installed else "folder-watch mode (install plugin for auto-triggers)"
        return True, f"Nicotine+ ready ({bridge_note})"

    def launch_nicotine(self) -> tuple[bool, str]:
        nic_bin = shutil.which(self.config.nicotine_binary) or shutil.which("nicotine")
        if not nic_bin:
            return False, f"'{self.config.nicotine_binary}' not found on PATH."
        try:
            subprocess.Popen([nic_bin], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, "Launched Nicotine+."
        except OSError as exc:
            return False, f"Failed to launch Nicotine+: {exc}"

    def send_search_request(self, query: str) -> Path:
        """Write a bridge search request file consumed by the EchoDrop Nicotine+ plugin."""
        req_dir = self.bridge_dir / "requests"
        req_dir.mkdir(parents=True, exist_ok=True)
        req_id = str(uuid.uuid4())
        req_file = req_dir / f"search-{req_id}.json"
        req_file.write_text(
            json.dumps({"id": req_id, "action": "search", "query": query.strip(), "timestamp": time.time()}),
            encoding="utf-8",
        )
        return req_file

    def read_completed_events(self) -> list[dict]:
        """Read completed-download notifications written by the Nicotine+ bridge plugin."""
        done_dir = self.bridge_dir / "completed"
        if not done_dir.exists():
            return []
        events: list[dict] = []
        for path in sorted(done_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                data["_event_file"] = str(path)
                events.append(data)
            except (OSError, json.JSONDecodeError):
                continue
        return events

    def scan_completed_downloads(self, query_filter: str = "") -> list[SearchCandidate]:
        """Scan Nicotine+'s completed downloads folder for matching album folders or files."""
        tokens = [t for t in query_filter.lower().split() if len(t) > 1]
        candidates: list[SearchCandidate] = []
        seen_paths: set[Path] = set()

        # 1. Include folders reported by the Nicotine+ plugin first
        for evt in self.read_completed_events():
            real_path = Path(str(evt.get("real_path", "")))
            folder = real_path.parent if real_path.is_file() else real_path
            if folder.exists() and folder not in seen_paths:
                seen_paths.add(folder)
                audio = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS)
                if not audio:
                    continue
                if tokens and not any(t in folder.name.lower() for t in tokens):
                    continue
                candidates.append(self._folder_to_candidate(folder, audio, peer=str(evt.get("user", "")), score=95.0))

        # 2. Scan Nicotine+'s downloads directory
        if self.download_dir.exists():
            dirs_to_check = [self.download_dir] + sorted(
                (p for p in self.download_dir.rglob("*") if p.is_dir()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for folder in dirs_to_check:
                if folder in seen_paths:
                    continue
                audio = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS)
                if not audio:
                    continue
                searchable = f"{folder.name} {' '.join(f.name for f in audio[:3])}".lower()
                if tokens and not all(t in searchable for t in tokens):
                    # Allow partial match with lower score
                    matched = sum(1 for t in tokens if t in searchable)
                    if matched == 0:
                        continue
                    score = 40.0 + (matched / len(tokens)) * 30.0
                else:
                    score = 85.0
                seen_paths.add(folder)
                candidates.append(self._folder_to_candidate(folder, audio, score=score))

        candidates.sort(key=lambda c: c.score, reverse=True)
        return candidates[:30]

    @staticmethod
    def _folder_to_candidate(folder: Path, audio: list[Path], peer: str = "", score: float = 80.0) -> SearchCandidate:
        total_size = sum(p.stat().st_size for p in audio if p.exists())
        fmt = audio[0].suffix.lstrip(".").lower() if audio else ""
        return SearchCandidate(
            id=f"nicotine-{abs(hash(str(folder)))}",
            source=SourceBackend.NICOTINE,
            title=folder.name,
            album=folder.name,
            format=fmt,
            file_count=len(audio),
            total_size_bytes=total_size,
            peer_username=peer or "Nicotine+ Local",
            has_free_slot=True,
            score=score,
            files=[{"path": str(p), "size": p.stat().st_size} for p in audio],
            raw={"local_dir": str(folder)},
        )

    def search(
        self,
        query: str,
        progress_cb: ProgressCallback | None = None,
        cancel_flag: CancelFlag | None = None,
    ) -> list[SearchCandidate]:
        if cancel_flag:
            cancel_flag.check()
        if progress_cb:
            progress_cb(0.25, f"Checking Nicotine+ downloads & sending bridge search for '{query.strip()}'...")

        if query.strip():
            self.send_search_request(query)

        results = self.scan_completed_downloads(query)
        if progress_cb:
            progress_cb(
                1.0,
                f"Found {len(results)} Nicotine+ completed folder(s). "
                "If not downloaded yet, grab it in Nicotine+ and click Search/Refresh.",
            )
        return results

    def download(
        self,
        candidate: SearchCandidate,
        dest_dir: Path,
        progress_cb: ProgressCallback | None = None,
        cancel_flag: CancelFlag | None = None,
    ) -> list[Path]:
        if cancel_flag:
            cancel_flag.check()
        local_dir = Path(str(candidate.raw.get("local_dir") or ""))
        if not local_dir.exists():
            raise DownloaderError(f"Nicotine+ folder no longer exists: {local_dir}")

        dest_dir.mkdir(parents=True, exist_ok=True)
        files = [Path(f["path"]) for f in candidate.files if Path(f["path"]).exists()]
        if not files:
            files = sorted(p for p in local_dir.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS)
        if not files:
            raise DownloaderError(f"No audio files found inside Nicotine+ folder: {local_dir}")

        staged: list[Path] = []
        for idx, src in enumerate(files, start=1):
            if cancel_flag:
                cancel_flag.check()
            target = dest_dir / src.name
            shutil.copy2(src, target)
            staged.append(target)
            if progress_cb:
                progress_cb(idx / len(files), f"Imported {idx}/{len(files)} from Nicotine+...")

        return staged
