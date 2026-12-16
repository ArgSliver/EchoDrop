"""Nicotine+ plugin bridging completed Soulseek downloads and search requests to EchoDrop."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path

try:
    from pynicotine.pluginsystem import BasePlugin
except ImportError:
    class BasePlugin:  # Fallback stub for linting/testing outside Nicotine+
        def __init__(self, *args, **kwargs):
            self.core = None

        def log(self, msg: str) -> None:
            pass


def _bridge_root() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return base / "echodrop" / "nicotine_bridge"


class Plugin(BasePlugin):
    """EchoDrop Bridge plugin for Nicotine+."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._stop_event = threading.Event()
        self._watcher_thread: threading.Thread | None = None

    def loaded_notification(self) -> None:
        root = _bridge_root()
        (root / "completed").mkdir(parents=True, exist_ok=True)
        (root / "requests").mkdir(parents=True, exist_ok=True)
        self._stop_event.clear()
        self._watcher_thread = threading.Thread(target=self._poll_requests, daemon=True)
        self._watcher_thread.start()
        self.log(f"EchoDrop Bridge active (bridge dir: {root})")

    def unloaded_notification(self) -> None:
        self._stop_event.set()

    def download_finished_notification(self, user: str, virtual_path: str, real_path: str) -> None:
        """Record completed downloads so EchoDrop can auto-import & sanitize them."""
        done_dir = _bridge_root() / "completed"
        done_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "id": str(uuid.uuid4()),
            "user": user,
            "virtual_path": virtual_path,
            "real_path": real_path,
            "timestamp": time.time(),
        }
        out_file = done_dir / f"done-{int(time.time() * 1000)}-{uuid.uuid4().hex[:6]}.json"
        try:
            out_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except OSError as exc:
            self.log(f"EchoDrop Bridge failed to write completion event: {exc}")

    def _poll_requests(self) -> None:
        """Poll EchoDrop search requests and trigger searches inside Nicotine+."""
        req_dir = _bridge_root() / "requests"
        while not self._stop_event.is_set():
            try:
                if req_dir.exists():
                    for req_file in sorted(req_dir.glob("search-*.json")):
                        try:
                            data = json.loads(req_file.read_text(encoding="utf-8"))
                            query = str(data.get("query") or "").strip()
                            if query and self.core is not None and hasattr(self.core, "search"):
                                self.core.search.do_search(query, mode="global")
                                self.log(f"EchoDrop Bridge triggered Nicotine+ search: {query}")
                        except Exception as exc:
                            self.log(f"EchoDrop Bridge request error: {exc}")
                        finally:
                            try:
                                req_file.unlink()
                            except OSError:
                                pass
            except Exception:
                pass
            self._stop_event.wait(2.0)
