"""slskd REST API v0 downloader backend for Soulseek."""

from __future__ import annotations

import shutil
import time
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

from echodrop.core.config import AUDIO_EXTENSIONS, EchoDropConfig
from echodrop.core.downloaders.base import (
    BaseDownloader,
    CancelFlag,
    DownloaderError,
    ProgressCallback,
)
from echodrop.core.models import SearchCandidate, SourceBackend

FORMAT_WEIGHTS = {
    "flac": 100,
    "alac": 95,
    "wav": 90,
    "aiff": 88,
    "mp3": 60,
    "m4a": 55,
    "aac": 52,
    "opus": 50,
    "ogg": 48,
}


def _split_remote_path(remote_path: str) -> tuple[str, str]:
    """Split a Soulseek Windows-style path into (parent_dir, filename)."""
    normalized = remote_path.replace("/", "\\")
    if "\\" not in normalized:
        return "", normalized
    parent, name = normalized.rsplit("\\", 1)
    return parent, name


def _last_folder_name(remote_dir: str) -> str:
    parts = [p for p in remote_dir.replace("/", "\\").split("\\") if p]
    return parts[-1] if parts else ""


class SlskdDownloader(BaseDownloader):
    """Client for slskd REST API v0 (search, smart album ranking, download & poll)."""

    def __init__(self, config: EchoDropConfig, session: requests.Session | None = None) -> None:
        self.config = config
        self.session = session or requests.Session()

    @property
    def base_url(self) -> str:
        return self.config.slskd_url.rstrip("/")

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self.config.slskd_api_key:
            headers["X-API-Key"] = self.config.slskd_api_key
        return headers

    def health_check(self) -> tuple[bool, str]:
        try:
            resp = self.session.get(
                f"{self.base_url}/api/v0/application",
                headers=self._headers(),
                timeout=5,
            )
            if resp.status_code == 401:
                return False, "slskd rejected API key (HTTP 401). Check your slskd API key in Settings."
            resp.raise_for_status()
            data = resp.json()
        except requests.RequestException as exc:
            return False, f"Cannot reach slskd at {self.base_url}: {exc}"

        server = data.get("server") or {}
        if server.get("isConnected") is False:
            return False, "slskd is running, but not connected to the Soulseek network."
        version = (data.get("version") or {}).get("current", "")
        return True, f"Connected to slskd {version}".strip()

    @staticmethod
    def rank_responses(
        responses: list[dict[str, Any]],
        query: str,
        prefer_lossless: bool = True,
        max_queue_length: int = 100,
    ) -> list[SearchCandidate]:
        """Group peer files into album folders and rank best Soulseek candidates."""
        query_tokens = [tok for tok in query.lower().split() if len(tok) > 1]
        candidates: list[SearchCandidate] = []

        for resp in responses:
            username = str(resp.get("username") or "")
            if not username:
                continue
            has_free_slot = bool(resp.get("hasFreeUploadSlot", False))
            queue_length = int(resp.get("queueLength") or 0)
            upload_speed = int(resp.get("uploadSpeed") or 0)
            if queue_length > max_queue_length and not has_free_slot:
                continue

            files = resp.get("files") or []
            grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for item in files:
                fname = str(item.get("filename") or "")
                ext = Path(fname.replace("\\", "/")).suffix.lower()
                if ext not in AUDIO_EXTENSIONS:
                    continue
                parent_dir, _ = _split_remote_path(fname)
                grouped[parent_dir].append(item)

            for remote_dir, dir_files in grouped.items():
                if not dir_files:
                    continue
                ext_counts: dict[str, int] = defaultdict(int)
                bitrates: list[int] = []
                total_size = 0
                for f in dir_files:
                    ext = Path(str(f.get("filename", "")).replace("\\", "/")).suffix.lower().lstrip(".")
                    ext_counts[ext] += 1
                    total_size += int(f.get("size") or 0)
                    br = int(f.get("bitRate") or 0)
                    if br:
                        bitrates.append(br)

                primary_fmt = max(ext_counts.items(), key=lambda kv: kv[1])[0]
                avg_bitrate = int(sum(bitrates) / len(bitrates)) if bitrates else 0
                folder_label = _last_folder_name(remote_dir) or Path(dir_files[0]["filename"].replace("\\", "/")).stem

                # Scoring heuristic
                fmt_score = FORMAT_WEIGHTS.get(primary_fmt, 30)
                if not prefer_lossless and primary_fmt == "mp3" and avg_bitrate >= 256:
                    fmt_score = 95
                elif primary_fmt == "mp3" and avg_bitrate >= 320:
                    fmt_score += 20
                elif primary_fmt == "mp3" and 0 < avg_bitrate < 192:
                    fmt_score -= 20

                slot_score = 25.0 if has_free_slot else max(0.0, 15.0 - queue_length * 0.3)
                speed_score = min(15.0, upload_speed / 100_000.0)
                searchable = f"{remote_dir} {dir_files[0].get('filename', '')}".lower()
                matched_tokens = sum(1 for tok in query_tokens if tok in searchable)
                token_score = (matched_tokens / max(1, len(query_tokens))) * 30.0
                # Mild preference for multi-track folders when searching albums
                album_bonus = min(15.0, len(dir_files) * 1.5) if len(dir_files) > 1 else 0.0

                total_score = fmt_score + slot_score + speed_score + token_score + album_bonus
                candidates.append(
                    SearchCandidate(
                        id=f"slskd-{username}-{abs(hash(remote_dir))}",
                        source=SourceBackend.SLSKD,
                        title=folder_label,
                        album=folder_label,
                        format=primary_fmt,
                        bitrate_kbps=avg_bitrate,
                        file_count=len(dir_files),
                        total_size_bytes=total_size,
                        peer_username=username,
                        has_free_slot=has_free_slot,
                        queue_length=queue_length,
                        score=round(total_score, 2),
                        files=[
                            {"filename": str(f["filename"]), "size": int(f.get("size") or 0)}
                            for f in sorted(dir_files, key=lambda x: str(x.get("filename", "")))
                        ],
                        raw={"remote_dir": remote_dir, "upload_speed": upload_speed},
                    )
                )

        candidates.sort(key=lambda c: c.score, reverse=True)
        return candidates[:40]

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

        search_id = str(uuid.uuid4())
        payload = {"id": search_id, "searchText": query.strip()}
        if progress_cb:
            progress_cb(0.05, f"Broadcasting Soulseek search via slskd: '{query.strip()}'...")

        try:
            resp = self.session.post(
                f"{self.base_url}/api/v0/searches",
                headers=self._headers(),
                json=payload,
                timeout=10,
            )
            resp.raise_for_status()
            created = resp.json()
            search_id = str(created.get("id") or search_id)
        except requests.RequestException as exc:
            raise DownloaderError(f"Failed to start slskd search: {exc}") from exc

        timeout = max(4, int(self.config.slskd_search_timeout_sec))
        start = time.monotonic()
        try:
            while True:
                if cancel_flag:
                    cancel_flag.check()
                elapsed = time.monotonic() - start
                if elapsed >= timeout:
                    break
                status_resp = self.session.get(
                    f"{self.base_url}/api/v0/searches/{search_id}",
                    headers=self._headers(),
                    timeout=10,
                )
                status_resp.raise_for_status()
                state = status_resp.json()
                response_count = int(state.get("responseCount") or 0)
                if progress_cb:
                    progress_cb(
                        min(0.85, 0.1 + (elapsed / timeout) * 0.75),
                        f"Searching Soulseek... ({response_count} peer responses)",
                    )
                if state.get("isComplete"):
                    break
                time.sleep(0.6 if elapsed < 3.0 else 1.5)

            res_resp = self.session.get(
                f"{self.base_url}/api/v0/searches/{search_id}/responses",
                headers=self._headers(),
                timeout=15,
            )
            res_resp.raise_for_status()
            responses = res_resp.json()
        except requests.RequestException as exc:
            raise DownloaderError(f"Error polling slskd search: {exc}") from exc
        finally:
            # Always clean up completed search in slskd
            try:
                self.session.delete(
                    f"{self.base_url}/api/v0/searches/{search_id}",
                    headers=self._headers(),
                    timeout=5,
                )
            except requests.RequestException:
                pass

        ranked = self.rank_responses(
            responses,
            query=query,
            prefer_lossless=self.config.slskd_prefer_lossless,
            max_queue_length=self.config.slskd_max_queue_length,
        )
        if progress_cb:
            progress_cb(1.0, f"Found {len(ranked)} ranked Soulseek release(s).")
        return ranked

    def _locate_downloaded_files(self, candidate: SearchCandidate) -> list[Path]:
        """Locate files downloaded by slskd inside slskd_download_dir."""
        dl_root = Path(self.config.slskd_download_dir).expanduser()
        if not dl_root.exists():
            return []

        remote_dir = str(candidate.raw.get("remote_dir") or "")
        folder_name = _last_folder_name(remote_dir)
        expected_names = {_split_remote_path(f["filename"])[1] for f in candidate.files}

        # Fast path: slskd places downloaded folders under <downloadDir>/<last_folder_name>/
        if folder_name:
            direct = dl_root / folder_name
            if direct.is_dir():
                matches = [
                    p for p in sorted(direct.iterdir())
                    if p.is_file() and (p.name in expected_names or p.suffix.lower() in AUDIO_EXTENSIONS)
                ]
                if matches:
                    return matches

        # Fallback: search by exact filenames inside downloadDir
        found: list[Path] = []
        for path in dl_root.rglob("*"):
            if path.is_file() and path.name in expected_names:
                found.append(path)
        return sorted(found)

    def download(
        self,
        candidate: SearchCandidate,
        dest_dir: Path,
        progress_cb: ProgressCallback | None = None,
        cancel_flag: CancelFlag | None = None,
    ) -> list[Path]:
        if not candidate.peer_username or not candidate.files:
            raise DownloaderError("Invalid slskd candidate: missing peer username or file list.")

        encoded_user = quote(candidate.peer_username, safe="")
        if progress_cb:
            progress_cb(0.05, f"Queueing {len(candidate.files)} file(s) from @{candidate.peer_username}...")

        try:
            resp = self.session.post(
                f"{self.base_url}/api/v0/transfers/downloads/{encoded_user}",
                headers=self._headers(),
                json=candidate.files,
                timeout=15,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            raise DownloaderError(f"Failed to enqueue download in slskd: {exc}") from exc

        wanted = {f["filename"] for f in candidate.files}
        timeout = max(30, int(self.config.slskd_download_timeout_sec))
        start = time.monotonic()

        while True:
            if cancel_flag:
                cancel_flag.check()
            if time.monotonic() - start > timeout:
                raise DownloaderError("Timed out waiting for slskd downloads to complete.")

            try:
                dl_resp = self.session.get(
                    f"{self.base_url}/api/v0/transfers/downloads/{encoded_user}",
                    headers=self._headers(),
                    timeout=10,
                )
                dl_resp.raise_for_status()
                user_transfers = dl_resp.json()
            except requests.RequestException as exc:
                raise DownloaderError(f"Lost connection to slskd while monitoring download: {exc}") from exc

            # Flatten directories -> files
            all_files: list[dict[str, Any]] = []
            directories = user_transfers.get("directories") if isinstance(user_transfers, dict) else []
            for d in directories or []:
                all_files.extend(d.get("files") or [])

            tracked = [f for f in all_files if f.get("filename") in wanted]
            if not tracked:
                time.sleep(1.5)
                continue

            succeeded = 0
            failed: list[str] = []
            pct_sum = 0.0
            for item in tracked:
                state = str(item.get("state") or "")
                pct = float(item.get("percentComplete") or 0.0)
                if "Succeeded" in state:
                    succeeded += 1
                    pct_sum += 100.0
                elif any(err in state for err in ("Rejected", "TimedOut", "Errored", "Cancelled", "Aborted")):
                    failed.append(f"{_split_remote_path(item['filename'])[1]} ({state})")
                else:
                    pct_sum += pct

            overall = (pct_sum / (len(wanted) * 100.0)) if wanted else 0.0
            if progress_cb:
                progress_cb(
                    min(0.95, 0.05 + overall * 0.90),
                    f"Downloading from @{candidate.peer_username}: {succeeded}/{len(wanted)} done ({overall * 100:.0f}%)",
                )

            if failed and (succeeded + len(failed) >= len(wanted)):
                if succeeded == 0:
                    raise DownloaderError(f"Soulseek peer rejected/failed download: {', '.join(failed[:3])}")
                break

            if succeeded >= len(wanted):
                break

            time.sleep(1.5)

        dest_dir.mkdir(parents=True, exist_ok=True)
        local_files = self._locate_downloaded_files(candidate)
        if not local_files:
            raise DownloaderError(
                f"slskd completed the transfer, but files were not found under '{self.config.slskd_download_dir}'. "
                "Verify 'slskd Download Directory' in Settings."
            )

        staged: list[Path] = []
        for src in local_files:
            target = dest_dir / src.name
            shutil.copy2(src, target)
            staged.append(target)

        if progress_cb:
            progress_cb(1.0, f"Staged {len(staged)} file(s) from slskd.")
        return staged
