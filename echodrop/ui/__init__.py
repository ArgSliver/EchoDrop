"""UI toolkit discovery and launcher helpers (GTK4/Libadwaita and Qt6)."""

from __future__ import annotations

import os
import subprocess
import sys

from echodrop.core.models import UIToolkit


def _host_python_has_gtk4() -> bool:
    """Check if the host system's /usr/bin/python3 has GTK4 + Pillow (used inside AppImage)."""
    host_py = "/usr/bin/python3"
    if not os.path.exists(host_py):
        return False
    try:
        res = subprocess.run(
            [
                host_py,
                "-c",
                "import gi, PIL; gi.require_version('Gtk', '4.0'); from gi.repository import Gtk",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
        return res.returncode == 0
    except Exception:
        return False


def is_gtk4_available() -> bool:
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk  # noqa: F401

        return True
    except Exception:
        if os.environ.get("APPIMAGE") or os.environ.get("ECHODROP_APPDIR"):
            return _host_python_has_gtk4()
        return False


def is_qt6_available() -> bool:
    for mod in ("PySide6.QtWidgets", "PyQt6.QtWidgets"):
        try:
            __import__(mod)
            return True
        except Exception:
            continue
    # Inside an AppImage, Qt6 (PySide6) is bundled inside the AppDir Python runtime
    appdir = os.environ.get("ECHODROP_APPDIR") or os.environ.get("APPDIR")
    if appdir and os.path.exists(os.path.join(appdir, "usr", "python", "bin", "python3")):
        return True
    return False


def available_toolkits() -> list[UIToolkit]:
    found: list[UIToolkit] = []
    if is_gtk4_available():
        found.append(UIToolkit.GTK4)
    if is_qt6_available():
        found.append(UIToolkit.QT6)
    return found


def detect_preferred_toolkit(configured: str = "auto") -> UIToolkit:
    """Resolve user preference or desktop environment default."""
    pref = (configured or "auto").lower()
    if pref == "gtk4" and is_gtk4_available():
        return UIToolkit.GTK4
    if pref == "qt6" and is_qt6_available():
        return UIToolkit.QT6

    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    kde_hint = any(k in desktop for k in ("kde", "plasma", "lxqt"))
    order = (UIToolkit.QT6, UIToolkit.GTK4) if kde_hint else (UIToolkit.GTK4, UIToolkit.QT6)
    for tk in order:
        if tk == UIToolkit.GTK4 and is_gtk4_available():
            return UIToolkit.GTK4
        if tk == UIToolkit.QT6 and is_qt6_available():
            return UIToolkit.QT6

    raise RuntimeError(
        "No supported GUI toolkit found. Install GTK4 (python3-gi + gir1.2-gtk-4.0 + gir1.2-adw-1) "
        "or Qt6 (python3-pyqt6 / PySide6)."
    )


def relaunch_with_toolkit(toolkit: UIToolkit) -> None:
    """Spawn a new EchoDrop process using the requested UI toolkit."""
    appimage = os.environ.get("APPIMAGE")
    if appimage and os.path.exists(appimage):
        subprocess.Popen([appimage, "--ui", toolkit.value])
        return
    subprocess.Popen([sys.executable, "-m", "echodrop", "--ui", toolkit.value])
