"""MusicBrainz Picard CLI automation wrapper (`picard -e`)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from echodrop.core.config import EchoDropConfig
from echodrop.core.downloaders.base import CancelFlag, ProgressCallback


class PicardError(RuntimeError):
    """Raised when Picard CLI execution fails."""


class PicardCliTagger:
    """Drives installed MusicBrainz Picard (v2.9+/v3.x) via executable `-e` commands."""

    def __init__(self, config: EchoDropConfig) -> None:
        self.config = config

    def is_available(self) -> bool:
        return bool(shutil.which(self.config.picard_binary) or shutil.which("picard"))

    def build_command(self, target_dir: Path, quit_after: bool = True) -> list[str]:
        binary = shutil.which(self.config.picard_binary) or self.config.picard_binary
        cmd = [
            binary,
            "-e",
            f"LOAD {target_dir}",
            "-e",
            "CLUSTER",
            "-e",
            "LOOKUP clustered",
            "-e",
            "SAVE_MATCHED",
            "-e",
            "REMOVE_SAVED",
            "-e",
            "SCAN",
            "-e",
            "SAVE_MATCHED",
            "-e",
            "REMOVE_SAVED",
            "-e",
            "REMOVE_EMPTY",
        ]
        if quit_after:
            cmd.extend(["-e", "QUIT force"])
        return cmd

    def tag_directory(
        self,
        target_dir: Path,
        progress_cb: ProgressCallback | None = None,
        cancel_flag: CancelFlag | None = None,
    ) -> tuple[bool, str]:
        """Run MusicBrainz Picard batch tagging against a staging directory."""
        if not self.is_available():
            return False, f"Picard binary '{self.config.picard_binary}' is not installed."
        if cancel_flag:
            cancel_flag.check()

        cmd = self.build_command(target_dir)
        if progress_cb:
            progress_cb(0.25, "Running MusicBrainz Picard batch lookup & save...")

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=max(30, int(self.config.picard_timeout_sec)),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return False, "MusicBrainz Picard timed out while tagging."
        except OSError as exc:
            return False, f"Failed to start MusicBrainz Picard: {exc}"

        if cancel_flag:
            cancel_flag.check()

        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()[-300:]
            return False, f"Picard exited with status {proc.returncode}: {err}"

        if progress_cb:
            progress_cb(1.0, "MusicBrainz Picard batch tagging complete.")
        return True, "Tagged with MusicBrainz Picard."
