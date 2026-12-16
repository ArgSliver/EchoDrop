"""Headless GUI smoke tests verifying BOTH GTK4/Libadwaita and Qt6 frontends launch cleanly."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from echodrop.ui import is_gtk4_available, is_qt6_available

REPO_ROOT = Path(__file__).resolve().parent.parent


def _env_with_pythonpath(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT)
    if extra:
        env.update(extra)
    return env


@pytest.mark.skipif(not is_qt6_available(), reason="Qt6 binding not installed")
def test_qt6_gui_launches_headlessly(tmp_path: Path) -> None:
    env = _env_with_pythonpath(
        {
            "QT_QPA_PLATFORM": "offscreen",
            "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
        }
    )
    proc = subprocess.run(
        [sys.executable, "-m", "echodrop", "--ui", "qt6", "--smoke-test"],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, f"Qt6 GUI failed: {proc.stderr}\n{proc.stdout}"


@pytest.mark.skipif(not is_gtk4_available(), reason="GTK4 not installed")
@pytest.mark.skipif(shutil.which("xvfb-run") is None, reason="xvfb-run not installed")
def test_gtk4_gui_launches_headlessly(tmp_path: Path) -> None:
    env = _env_with_pythonpath(
        {
            "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
            "GSK_RENDERER": "cairo",
            "LIBGL_ALWAYS_SOFTWARE": "1",
        }
    )
    proc = subprocess.run(
        ["xvfb-run", "-a", sys.executable, "-m", "echodrop", "--ui", "gtk4", "--smoke-test"],
        env=env,
        capture_output=True,
        text=True,
        timeout=25,
        check=False,
    )
    assert proc.returncode == 0, f"GTK4 GUI failed: {proc.stderr}\n{proc.stdout}"
