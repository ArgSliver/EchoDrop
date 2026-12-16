"""CLI and GUI entry point for EchoDrop (choose GTK4 or Qt6, or run headless)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from echodrop import __app_name__, __version__
from echodrop.core.config import EchoDropConfig
from echodrop.core.models import JobStage, SourceBackend, UIToolkit
from echodrop.core.pipeline import EchoDropPipeline
from echodrop.ui import available_toolkits, detect_preferred_toolkit


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="echodrop",
        description=f"{__app_name__} v{__version__} — Parabolic/yt-dlp or slskd+Nicotine+ → MusicBrainz → Snowsky Echo Nano",
    )
    parser.add_argument(
        "--ui",
        choices=["auto", "gtk4", "qt6"],
        default=None,
        help="Choose GUI toolkit (gtk4, qt6, or auto). Saved if --save-ui is passed.",
    )
    parser.add_argument(
        "--save-ui",
        action="store_true",
        help="Persist the chosen --ui toolkit as your default.",
    )
    parser.add_argument(
        "--list-toolkits",
        action="store_true",
        help="Print installed GUI toolkits and exit.",
    )
    parser.add_argument(
        "--source",
        choices=[s.value for s in SourceBackend],
        default=None,
        help="Override active download source backend.",
    )
    parser.add_argument(
        "--grab",
        metavar="QUERY_OR_URL",
        default=None,
        help="Headless CLI mode: search, download top match, MusicBrainz tag, Echo Nano sanitize & export.",
    )
    parser.add_argument(
        "--sanitize-local",
        metavar="PATH",
        default=None,
        help="Headless CLI mode: MusicBrainz tag, Echo Nano sanitize, and export a local folder or file.",
    )
    parser.add_argument(
        "--export-dir",
        metavar="DIR",
        default=None,
        help="Override export destination directory (e.g. /run/media/$USER/ECHO_NANO/Music).",
    )
    parser.add_argument(
        "--install-nicotine-plugin",
        action="store_true",
        help="Install the bundled EchoDrop Bridge plugin into ~/.local/share/nicotine/plugins/.",
    )
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    return parser


def _install_nicotine_plugin() -> int:
    import os
    import shutil

    candidates = []
    appdir = os.environ.get("ECHODROP_APPDIR") or os.environ.get("APPDIR")
    if appdir:
        candidates.append(Path(appdir) / "usr" / "share" / "echodrop" / "nicotine_plugin" / "echodrop_bridge")
    candidates.append(Path(__file__).resolve().parent.parent / "nicotine_plugin" / "echodrop_bridge")

    src = next((p for p in candidates if p.is_dir()), None)
    if src is None:
        print("Bundled Nicotine+ plugin directory not found.", file=sys.stderr)
        return 1

    dest = Path.home() / ".local" / "share" / "nicotine" / "plugins" / "echodrop_bridge"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest)
    print(f"Installed EchoDrop Bridge plugin to: {dest}")
    print("Restart Nicotine+ and enable 'EchoDrop Bridge' under Preferences -> Plugins.")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = EchoDropConfig.load()

    if args.install_nicotine_plugin:
        return _install_nicotine_plugin()

    if args.list_toolkits:
        found = [t.value for t in available_toolkits()]
        print("Available GUI toolkits:", ", ".join(found) if found else "none")
        return 0

    if args.source:
        config.source_backend = args.source
    if args.export_dir:
        config.export_dir = args.export_dir

    # Headless CLI workflows
    if args.sanitize_local:
        pipeline = EchoDropPipeline(config)
        evt = pipeline.process_local_path(
            Path(args.sanitize_local).expanduser(),
            destination_root=Path(config.export_dir).expanduser(),
            event_cb=lambda e: print(f"[{e.stage.value}] ({int(e.progress * 100)}%) {e.message}"),
        )
        return 0 if evt.stage == JobStage.COMPLETED else 1

    if args.grab:
        pipeline = EchoDropPipeline(config)
        source = SourceBackend(config.source_backend)
        results = pipeline.search(
            args.grab,
            source=source,
            event_cb=lambda e: print(f"[{e.stage.value}] ({int(e.progress * 100)}%) {e.message}"),
        )
        if not results:
            print(f"No results found for '{args.grab}'.", file=sys.stderr)
            return 1
        evt = pipeline.run_for_candidate(
            results[0],
            query_hint=args.grab,
            destination_root=Path(config.export_dir).expanduser(),
            event_cb=lambda e: print(f"[{e.stage.value}] ({int(e.progress * 100)}%) {e.message}"),
        )
        return 0 if evt.stage == JobStage.COMPLETED else 1

    # Launch chosen GUI toolkit (GTK4 or Qt6)
    requested = args.ui or config.ui_toolkit
    if args.ui and args.save_ui:
        config.ui_toolkit = args.ui
        config.save()

    toolkit = detect_preferred_toolkit(requested)
    if toolkit == UIToolkit.GTK4:
        try:
            from echodrop.ui.gtk4_app import run_gtk4_app

            return run_gtk4_app(config, smoke_test=args.smoke_test)
        except ImportError:
            # Running inside bundled AppImage Python without host GTK4 bindings; fall back to bundled Qt6
            pass

    from echodrop.ui.qt6_app import run_qt6_app

    return run_qt6_app(config, smoke_test=args.smoke_test)


if __name__ == "__main__":
    raise SystemExit(main())
