"""Clean native GTK4 + Libadwaita GUI frontend for EchoDrop."""

from __future__ import annotations

import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
try:
    gi.require_version("Adw", "1")
    from gi.repository import Adw
    HAS_ADW = True
except (ValueError, ImportError):
    Adw = None
    HAS_ADW = False

from gi.repository import Gio, GLib, Gtk

from echodrop import __app_id__, __app_name__, __version__
from echodrop.core.config import EchoDropConfig
from echodrop.core.downloaders.base import CancelFlag
from echodrop.core.exporter import MountedDevice, detect_removable_mounts
from echodrop.core.models import (
    JobStage,
    PipelineEvent,
    SearchCandidate,
    SourceBackend,
    TaggerBackend,
    UIToolkit,
)
from echodrop.core.pipeline import EchoDropPipeline
from echodrop.ui import is_qt6_available, relaunch_with_toolkit

SOURCE_OPTIONS = [
    (SourceBackend.PARABOLIC, "Parabolic / yt-dlp (No Torrent)"),
    (SourceBackend.SLSKD_NICOTINE, "slskd + Nicotine+ (Soulseek)"),
    (SourceBackend.SLSKD, "slskd Only (Headless Soulseek)"),
    (SourceBackend.NICOTINE, "Nicotine+ Only (Local / Plugin)"),
]

TAGGER_OPTIONS = [
    (TaggerBackend.MUSICBRAINZ_BUILTIN, "Built-in MusicBrainz + Cover Art Archive"),
    (TaggerBackend.PICARD_CLI, "MusicBrainz Picard CLI (picard -e)"),
    (TaggerBackend.BOTH, "Picard CLI → Built-in MusicBrainz Fallback"),
]

AUDIO_FORMAT_OPTIONS = ["flac", "mp3", "m4a", "opus"]
COVER_SIZE_OPTIONS = [300, 400, 500, 600, 650]


def _make_base_app_class():
    return Adw.Application if HAS_ADW else Gtk.Application


class EchoDropGtkWindow:
    """Main GTK4 / Libadwaita window for EchoDrop."""

    def __init__(self, app: Gtk.Application, config: EchoDropConfig) -> None:
        self.app = app
        self.config = config
        self.pipeline = EchoDropPipeline(config)
        self.candidates: list[SearchCandidate] = []
        self.mounted_devices: list[MountedDevice] = []
        self.cancel_flag: CancelFlag | None = None
        self.busy = False

        win_title = f"{__app_name__} v{__version__} (GTK4)"
        if HAS_ADW:
            self.window = Adw.ApplicationWindow(application=app, title=win_title)
        else:
            self.window = Gtk.ApplicationWindow(application=app, title=win_title)

        self.window.set_default_size(940, 720)
        self._build_ui()
        self._refresh_mounts()
        self._refresh_source_status()
        self._refresh_watch_folders()

    def _build_ui(self) -> None:
        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        # HeaderBar
        header = Adw.HeaderBar() if HAS_ADW else Gtk.HeaderBar()

        # View switcher in center
        self.stack = Adw.ViewStack() if HAS_ADW else Gtk.Stack()
        if HAS_ADW:
            switcher = Adw.ViewSwitcher()
            switcher.set_stack(self.stack)
            switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)
            header.set_title_widget(switcher)
        else:
            switcher = Gtk.StackSwitcher()
            switcher.set_stack(self.stack)
            header.set_title_widget(switcher)

        # Left: Switch to Qt6 button
        qt_btn = Gtk.Button(label="Switch to Qt6")
        qt_btn.set_tooltip_text("Save preference and launch EchoDrop with Qt6")
        qt_btn.connect("clicked", self._on_switch_to_qt6)
        header.pack_start(qt_btn)

        # Right: Settings button
        settings_btn = Gtk.Button(icon_name="emblem-system-symbolic")
        settings_btn.set_tooltip_text("Preferences (Parabolic, slskd, Nicotine+, MusicBrainz, Echo Nano)")
        settings_btn.connect("clicked", self._on_open_settings)
        header.pack_end(settings_btn)

        # Toast overlay if Adwaita is available
        if HAS_ADW:
            self.toast_overlay = Adw.ToastOverlay()
            toolbar_view = Adw.ToolbarView()
            toolbar_view.add_top_bar(header)
            toolbar_view.set_content(self.stack)
            self.toast_overlay.set_child(toolbar_view)
            self.window.set_content(self.toast_overlay)
        else:
            self.toast_overlay = None
            root_box.append(header)
            self.stack.set_vexpand(True)
            root_box.append(self.stack)
            self.window.set_child(root_box)

        # Page 1: Grab & Sync
        grab_page = self._build_grab_page()
        if HAS_ADW:
            p1 = self.stack.add_titled(grab_page, "grab", "Grab & Sync")
            p1.set_icon_name("folder-download-symbolic")
        else:
            self.stack.add_titled(grab_page, "grab", "Grab & Sync")

        # Page 2: Local & Watch Folders
        local_page = self._build_local_page()
        if HAS_ADW:
            p2 = self.stack.add_titled(local_page, "local", "Local / Watch")
            p2.set_icon_name("folder-music-symbolic")
        else:
            self.stack.add_titled(local_page, "local", "Local / Watch")

    def _build_grab_page(self) -> Gtk.Widget:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.set_margin_top(16)
        outer.set_margin_bottom(16)
        outer.set_margin_start(18)
        outer.set_margin_end(18)

        # Row 1: Source Selector + Health badge + Helper buttons
        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        src_lbl = Gtk.Label(label="Source:")
        src_lbl.add_css_class("heading")
        top_row.append(src_lbl)

        src_labels = [label for _, label in SOURCE_OPTIONS]
        self.source_dropdown = Gtk.DropDown.new_from_strings(src_labels)
        current_idx = next(
            (i for i, (val, _) in enumerate(SOURCE_OPTIONS) if val.value == self.config.source_backend),
            0,
        )
        self.source_dropdown.set_selected(current_idx)
        self.source_dropdown.connect("notify::selected", self._on_source_changed)
        top_row.append(self.source_dropdown)

        self.companion_btn = Gtk.Button(label="Open Parabolic")
        self.companion_btn.connect("clicked", self._on_launch_companion)
        top_row.append(self.companion_btn)

        self.health_label = Gtk.Label(label="Checking backend...")
        self.health_label.set_hexpand(True)
        self.health_label.set_xalign(1.0)
        self.health_label.add_css_class("dim-label")
        top_row.append(self.health_label)
        outer.append(top_row)

        # Row 2: Search / Paste bar
        search_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.query_entry = Gtk.Entry()
        self.query_entry.set_hexpand(True)
        self.query_entry.set_placeholder_text("Paste album/song name or URL (YouTube, Bandcamp, SoundCloud)...")
        self.query_entry.connect("activate", lambda _e: self._on_search_clicked())
        search_row.append(self.query_entry)

        self.search_btn = Gtk.Button(label="Search")
        self.search_btn.connect("clicked", lambda _b: self._on_search_clicked())
        search_row.append(self.search_btn)

        self.auto_btn = Gtk.Button(label="Auto Grab & Echo Sync")
        self.auto_btn.add_css_class("suggested-action")
        self.auto_btn.connect("clicked", lambda _b: self._on_auto_grab_clicked())
        search_row.append(self.auto_btn)
        outer.append(search_row)

        # Row 3: Export Target (Library / Mounted Snowsky Echo Nano)
        dest_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        dest_lbl = Gtk.Label(label="Export To:")
        dest_lbl.add_css_class("heading")
        dest_row.append(dest_lbl)

        self.dest_dropdown = Gtk.DropDown.new_from_strings([self.config.export_dir])
        self.dest_dropdown.set_hexpand(True)
        dest_row.append(self.dest_dropdown)

        refresh_drives_btn = Gtk.Button(label="Detect Echo Nano")
        refresh_drives_btn.connect("clicked", lambda _b: self._refresh_mounts(notify=True))
        dest_row.append(refresh_drives_btn)

        self.echo_badge = Gtk.Label(label="Echo Nano Sanitizer: ON (500px Baseline JPG)")
        self.echo_badge.add_css_class("dim-label")
        dest_row.append(self.echo_badge)
        outer.append(dest_row)

        # Results List
        res_frame = Gtk.Frame(label="Search Results")
        res_frame.set_vexpand(True)
        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_min_content_height(240)
        self.results_listbox = Gtk.ListBox()
        self.results_listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.results_listbox.add_css_class("boxed-list")
        scroll.set_child(self.results_listbox)
        res_frame.set_child(scroll)
        outer.append(res_frame)

        # Pipeline Progress + Cancel + Log
        prog_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        status_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.stage_label = Gtk.Label(label="Idle — ready to paste an album or song.")
        self.stage_label.set_xalign(0.0)
        self.stage_label.set_hexpand(True)
        status_row.append(self.stage_label)

        self.cancel_btn = Gtk.Button(label="Cancel")
        self.cancel_btn.add_css_class("destructive-action")
        self.cancel_btn.set_sensitive(False)
        self.cancel_btn.connect("clicked", self._on_cancel_clicked)
        status_row.append(self.cancel_btn)
        prog_box.append(status_row)

        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.set_fraction(0.0)
        prog_box.append(self.progress_bar)

        log_expander = Gtk.Expander(label="Pipeline Activity Log")
        log_scroll = Gtk.ScrolledWindow()
        log_scroll.set_min_content_height(110)
        self.log_view = Gtk.TextView()
        self.log_view.set_editable(False)
        self.log_view.set_monospace(True)
        self.log_buffer = self.log_view.get_buffer()
        log_scroll.set_child(self.log_view)
        log_expander.set_child(log_scroll)
        prog_box.append(log_expander)

        outer.append(prog_box)
        self._update_echo_badge()
        return outer

    def _build_local_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(18)
        box.set_margin_end(18)

        intro = Gtk.Label(
            label="Process any local album folder, Parabolic download, or Nicotine+ completed folder "
            "through MusicBrainz → Echo Nano Sanitizer → Clean Export."
        )
        intro.set_wrap(True)
        intro.set_xalign(0.0)
        box.append(intro)

        # Manual path row
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.local_path_entry = Gtk.Entry()
        self.local_path_entry.set_hexpand(True)
        self.local_path_entry.set_placeholder_text("/path/to/album/folder or audio file")
        row.append(self.local_path_entry)

        browse_btn = Gtk.Button(label="Browse Folder…")
        browse_btn.connect("clicked", self._on_browse_local_folder)
        row.append(browse_btn)

        process_btn = Gtk.Button(label="Tag, Sanitize & Export")
        process_btn.add_css_class("suggested-action")
        process_btn.connect("clicked", self._on_process_local_clicked)
        row.append(process_btn)
        box.append(row)

        # Watch folders scanner
        watch_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        w_lbl = Gtk.Label(label="Ready Downloads (Parabolic & Nicotine+ Folders)")
        w_lbl.add_css_class("heading")
        w_lbl.set_hexpand(True)
        w_lbl.set_xalign(0.0)
        watch_header.append(w_lbl)

        rescan_btn = Gtk.Button(label="Refresh Folders")
        rescan_btn.connect("clicked", lambda _b: self._refresh_watch_folders())
        watch_header.append(rescan_btn)
        box.append(watch_header)

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        self.watch_listbox = Gtk.ListBox()
        self.watch_listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        self.watch_listbox.add_css_class("boxed-list")
        scroll.set_child(self.watch_listbox)
        box.append(scroll)
        return box

    # ---------- Helpers ----------

    def _toast(self, message: str) -> None:
        if self.toast_overlay is not None and HAS_ADW:
            self.toast_overlay.add_toast(Adw.Toast.new(message))
        self._append_log(message)

    def _append_log(self, line: str) -> None:
        end_iter = self.log_buffer.get_end_iter()
        self.log_buffer.insert(end_iter, line + "\n")

    def _selected_source(self) -> SourceBackend:
        idx = self.source_dropdown.get_selected()
        if 0 <= idx < len(SOURCE_OPTIONS):
            return SOURCE_OPTIONS[idx][0]
        return SourceBackend.PARABOLIC

    def _selected_destination(self) -> Path:
        idx = self.dest_dropdown.get_selected()
        if idx == 0:
            return Path(self.config.export_dir).expanduser()
        dev_idx = idx - 1
        if 0 <= dev_idx < len(self.mounted_devices):
            return self.mounted_devices[dev_idx].mount_point / "Music"
        return Path(self.config.export_dir).expanduser()

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.search_btn.set_sensitive(not busy)
        self.auto_btn.set_sensitive(not busy)
        self.cancel_btn.set_sensitive(busy)

    def _update_echo_badge(self) -> None:
        if self.config.echo_sanitize_enabled:
            self.echo_badge.set_text(f"Echo Nano Sanitizer: ON ({self.config.echo_cover_size}px Baseline JPG)")
        else:
            self.echo_badge.set_text("Echo Nano Sanitizer: OFF")

    def _refresh_mounts(self, notify: bool = False) -> None:
        self.mounted_devices = detect_removable_mounts()
        labels = [f"Library Folder: {self.config.export_dir}"]
        for dev in self.mounted_devices:
            labels.append(dev.display_name)
        self.dest_dropdown.set_model(Gtk.StringList.new(labels))
        self.dest_dropdown.set_selected(0)
        if notify:
            if self.mounted_devices:
                self._toast(f"Detected {len(self.mounted_devices)} removable drive(s).")
            else:
                self._toast("No removable Echo Nano / SD card mount found under /run/media or /media.")

    def _refresh_source_status(self) -> None:
        source = self._selected_source()
        if source == SourceBackend.PARABOLIC:
            self.companion_btn.set_label("Open Parabolic")
        else:
            self.companion_btn.set_label("Open Nicotine+")
        self.health_label.set_text("Checking backend...")

        def worker() -> None:
            ok, msg = self.pipeline.check_source_health(source)
            prefix = "● " if ok else "○ "
            GLib.idle_add(self.health_label.set_text, f"{prefix}{msg}")

        threading.Thread(target=worker, daemon=True).start()

    def _refresh_watch_folders(self) -> None:
        while (child := self.watch_listbox.get_first_child()) is not None:
            self.watch_listbox.remove(child)

        items: list[tuple[str, Path]] = []
        for p in self.pipeline.parabolic.scan_parabolic_watch_dir():
            items.append(("Parabolic", p))
        for cand in self.pipeline.nicotine.scan_completed_downloads():
            local_dir = Path(str(cand.raw.get("local_dir", "")))
            if local_dir.exists():
                items.append(("Nicotine+", local_dir))

        if not items:
            empty_row = Gtk.Label(
                label="No completed audio folders found in Parabolic or Nicotine+ watch directories yet."
            )
            empty_row.set_margin_top(16)
            empty_row.set_margin_bottom(16)
            empty_row.add_css_class("dim-label")
            self.watch_listbox.append(empty_row)
            return

        for tag, path in items[:25]:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.set_margin_top(8)
            row.set_margin_bottom(8)
            row.set_margin_start(12)
            row.set_margin_end(12)

            info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            info.set_hexpand(True)
            title = Gtk.Label(label=f"[{tag}] {path.name}")
            title.set_xalign(0.0)
            title.add_css_class("heading")
            sub = Gtk.Label(label=str(path))
            sub.set_xalign(0.0)
            sub.add_css_class("dim-label")
            info.append(title)
            info.append(sub)
            row.append(info)

            btn = Gtk.Button(label="Echo Sync")
            btn.add_css_class("suggested-action")
            btn.connect("clicked", lambda _b, p=path: self._run_local_pipeline(p))
            row.append(btn)
            self.watch_listbox.append(row)

    def _populate_results(self, candidates: list[SearchCandidate]) -> None:
        self.candidates = candidates
        while (child := self.results_listbox.get_first_child()) is not None:
            self.results_listbox.remove(child)

        if not candidates:
            lbl = Gtk.Label(label="No matches found. Try refining the query or switching source.")
            lbl.set_margin_top(20)
            lbl.set_margin_bottom(20)
            lbl.add_css_class("dim-label")
            self.results_listbox.append(lbl)
            return

        for cand in candidates:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.set_margin_top(8)
            row.set_margin_bottom(8)
            row.set_margin_start(12)
            row.set_margin_end(12)

            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text_box.set_hexpand(True)
            title = Gtk.Label(label=cand.title)
            title.set_xalign(0.0)
            title.add_css_class("heading")
            subtitle_parts = [p for p in (cand.artist, cand.summary_label) if p]
            sub = Gtk.Label(label=" — ".join(subtitle_parts) or cand.source.value)
            sub.set_xalign(0.0)
            sub.add_css_class("dim-label")
            text_box.append(title)
            text_box.append(sub)
            row.append(text_box)

            grab_btn = Gtk.Button(label="Download & Echo Sync")
            grab_btn.add_css_class("suggested-action")
            grab_btn.connect("clicked", lambda _b, c=cand: self._run_candidate_pipeline(c))
            row.append(grab_btn)
            self.results_listbox.append(row)

    # ---------- Events & Actions ----------

    def _on_source_changed(self, _dd, _pspec) -> None:
        source = self._selected_source()
        self.config.source_backend = source.value
        self.config.save()
        self._refresh_source_status()

    def _on_launch_companion(self, _btn) -> None:
        source = self._selected_source()
        if source == SourceBackend.PARABOLIC:
            ok, msg = self.pipeline.parabolic.launch_parabolic_app(self.query_entry.get_text().strip())
        else:
            ok, msg = self.pipeline.nicotine.launch_nicotine()
        self._toast(msg)

    def _on_switch_to_qt6(self, _btn) -> None:
        if not is_qt6_available():
            self._toast("Qt6 is not installed (install python3-pyqt6 or PySide6).")
            return
        self.config.ui_toolkit = UIToolkit.QT6.value
        self.config.save()
        relaunch_with_toolkit(UIToolkit.QT6)
        self.app.quit()

    def _on_cancel_clicked(self, _btn) -> None:
        if self.cancel_flag:
            self.cancel_flag.cancel()
            self._append_log("Cancellation requested...")

    def _handle_pipeline_event(self, event: PipelineEvent) -> None:
        self.stage_label.set_text(f"[{event.stage.value}] {event.message}")
        self.progress_bar.set_fraction(max(0.0, min(1.0, event.progress)))
        self._append_log(f"[{event.stage.value}] {event.message}")
        if event.stage in (JobStage.COMPLETED, JobStage.FAILED, JobStage.CANCELLED):
            self._set_busy(False)
            self._toast(event.message)

    def _on_search_clicked(self) -> None:
        query = self.query_entry.get_text().strip()
        if not query or self.busy:
            return
        source = self._selected_source()
        self.config.add_recent_query(query)
        self.config.save()
        self._set_busy(True)
        self.cancel_flag = CancelFlag()

        def worker() -> None:
            try:
                results = self.pipeline.search(
                    query,
                    source=source,
                    event_cb=lambda evt: GLib.idle_add(self._handle_pipeline_event, evt),
                    cancel_flag=self.cancel_flag,
                )
                GLib.idle_add(self._populate_results, results)
                GLib.idle_add(self._set_busy, False)
                GLib.idle_add(self.stage_label.set_text, f"Found {len(results)} result(s) for '{query}'.")
            except Exception as exc:
                GLib.idle_add(self._set_busy, False)
                GLib.idle_add(self._toast, f"Search failed: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    def _on_auto_grab_clicked(self) -> None:
        query = self.query_entry.get_text().strip()
        if not query or self.busy:
            return
        source = self._selected_source()
        dest = self._selected_destination()
        self.config.add_recent_query(query)
        self.config.save()
        self._set_busy(True)
        self.cancel_flag = CancelFlag()

        def worker() -> None:
            try:
                results = self.pipeline.search(
                    query,
                    source=source,
                    event_cb=lambda evt: GLib.idle_add(self._handle_pipeline_event, evt),
                    cancel_flag=self.cancel_flag,
                )
                GLib.idle_add(self._populate_results, results)
                if not results:
                    GLib.idle_add(self._set_busy, False)
                    GLib.idle_add(self._toast, f"No results found for '{query}'.")
                    return
                best = results[0]
                self.pipeline.run_for_candidate(
                    best,
                    query_hint=query,
                    destination_root=dest,
                    event_cb=lambda evt: GLib.idle_add(self._handle_pipeline_event, evt),
                    cancel_flag=self.cancel_flag,
                )
            except Exception as exc:
                GLib.idle_add(self._set_busy, False)
                GLib.idle_add(self._toast, f"Auto grab failed: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    def _run_candidate_pipeline(self, candidate: SearchCandidate) -> None:
        if self.busy:
            return
        query = self.query_entry.get_text().strip()
        dest = self._selected_destination()
        self._set_busy(True)
        self.cancel_flag = CancelFlag()

        def worker() -> None:
            self.pipeline.run_for_candidate(
                candidate,
                query_hint=query or candidate.album or candidate.title,
                destination_root=dest,
                event_cb=lambda evt: GLib.idle_add(self._handle_pipeline_event, evt),
                cancel_flag=self.cancel_flag,
            )

        threading.Thread(target=worker, daemon=True).start()

    def _on_browse_local_folder(self, _btn) -> None:
        dialog = Gtk.FileDialog(title="Select Album Folder")

        def on_done(dlg, res) -> None:
            try:
                folder = dlg.select_folder_finish(res)
                if folder and folder.get_path():
                    self.local_path_entry.set_text(folder.get_path())
            except Exception:
                pass

        dialog.select_folder(self.window, None, on_done)

    def _on_process_local_clicked(self, _btn) -> None:
        raw = self.local_path_entry.get_text().strip()
        if not raw:
            self._toast("Choose a local album folder or audio file first.")
            return
        self._run_local_pipeline(Path(raw).expanduser())

    def _run_local_pipeline(self, path: Path) -> None:
        if self.busy:
            return
        dest = self._selected_destination()
        self._set_busy(True)
        self.cancel_flag = CancelFlag()
        self.stack.set_visible_child_name("grab")

        def worker() -> None:
            self.pipeline.process_local_path(
                path,
                destination_root=dest,
                event_cb=lambda evt: GLib.idle_add(self._handle_pipeline_event, evt),
                cancel_flag=self.cancel_flag,
            )

        threading.Thread(target=worker, daemon=True).start()

    # ---------- Preferences Window ----------

    def _on_open_settings(self, _btn) -> None:
        win = Gtk.Window(title=f"{__app_name__} Settings", transient_for=self.window, modal=True)
        win.set_default_size(640, 620)

        scroll = Gtk.ScrolledWindow()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(18)
        box.set_margin_end(18)

        def add_section(title_text: str) -> None:
            lbl = Gtk.Label(label=title_text)
            lbl.set_xalign(0.0)
            lbl.add_css_class("title-4")
            lbl.set_margin_top(8)
            box.append(lbl)

        def add_entry(label_text: str, value: str, secret: bool = False) -> Gtk.Entry:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            lbl = Gtk.Label(label=label_text)
            lbl.set_width_chars(24)
            lbl.set_xalign(0.0)
            entry = Gtk.PasswordEntry() if secret else Gtk.Entry()
            entry.set_hexpand(True)
            entry.set_text(value)
            row.append(lbl)
            row.append(entry)
            box.append(row)
            return entry

        def add_switch(label_text: str, active: bool) -> Gtk.Switch:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            lbl = Gtk.Label(label=label_text)
            lbl.set_hexpand(True)
            lbl.set_xalign(0.0)
            sw = Gtk.Switch()
            sw.set_active(active)
            sw.set_valign(Gtk.Align.CENTER)
            row.append(lbl)
            row.append(sw)
            box.append(row)
            return sw

        add_section("Parabolic / yt-dlp")
        fmt_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        fmt_lbl = Gtk.Label(label="Audio Format")
        fmt_lbl.set_width_chars(24)
        fmt_lbl.set_xalign(0.0)
        fmt_dd = Gtk.DropDown.new_from_strings([f.upper() for f in AUDIO_FORMAT_OPTIONS])
        fmt_dd.set_selected(
            AUDIO_FORMAT_OPTIONS.index(self.config.parabolic_audio_format)
            if self.config.parabolic_audio_format in AUDIO_FORMAT_OPTIONS
            else 0
        )
        fmt_row.append(fmt_lbl)
        fmt_row.append(fmt_dd)
        box.append(fmt_row)
        e_parabolic_watch = add_entry("Parabolic Watch Dir", self.config.parabolic_watch_dir)
        e_parabolic_cookies = add_entry("Cookies Browser (opt.)", self.config.parabolic_cookies_browser)

        add_section("slskd + Nicotine+")
        e_slskd_url = add_entry("slskd URL", self.config.slskd_url)
        e_slskd_key = add_entry("slskd API Key", self.config.slskd_api_key, secret=True)
        e_slskd_dir = add_entry("slskd Download Dir", self.config.slskd_download_dir)
        sw_lossless = add_switch("Prefer Lossless (FLAC) on Soulseek", self.config.slskd_prefer_lossless)
        e_nic_dir = add_entry("Nicotine+ Download Dir", self.config.nicotine_download_dir)

        add_section("MusicBrainz / Picard")
        tag_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        tag_lbl = Gtk.Label(label="Tagging Engine")
        tag_lbl.set_width_chars(24)
        tag_lbl.set_xalign(0.0)
        tag_dd = Gtk.DropDown.new_from_strings([lbl for _, lbl in TAGGER_OPTIONS])
        tag_idx = next(
            (i for i, (val, _) in enumerate(TAGGER_OPTIONS) if val.value == self.config.tagger_backend),
            0,
        )
        tag_dd.set_selected(tag_idx)
        tag_row.append(tag_lbl)
        tag_row.append(tag_dd)
        box.append(tag_row)
        sw_fetch_art = add_switch("Fetch Cover Art Archive artwork", self.config.fetch_cover_art)

        add_section("Snowsky Echo Nano Sanitizer & Export")
        sw_echo_san = add_switch("Enable Snowsky Echo Nano Sanitizer", self.config.echo_sanitize_enabled)
        cov_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        cov_lbl = Gtk.Label(label="Max Baseline JPEG Size")
        cov_lbl.set_width_chars(24)
        cov_lbl.set_xalign(0.0)
        cov_dd = Gtk.DropDown.new_from_strings([f"{s}×{s} px" for s in COVER_SIZE_OPTIONS])
        cov_dd.set_selected(
            COVER_SIZE_OPTIONS.index(self.config.echo_cover_size)
            if self.config.echo_cover_size in COVER_SIZE_OPTIONS
            else 2
        )
        cov_row.append(cov_lbl)
        cov_row.append(cov_dd)
        box.append(cov_row)
        sw_strip_id3 = add_switch("Strip prepended ID3 tags from FLAC", self.config.echo_strip_id3_from_flac)
        sw_strip_extra = add_switch("Strip extra metadata bloat tags", self.config.echo_strip_extra_tags)
        sw_plain_track = add_switch("Plain integer track numbers (fix 1/12)", self.config.echo_plain_track_numbers)
        sw_keep_aa = add_switch("Keep Album Artist tag", self.config.echo_keep_album_artist)
        sw_seq_copy = add_switch("Sequential track-order copy (FAT32/exFAT)", self.config.sequential_copy)
        sw_m3u = add_switch("Generate Echo Nano slash-prefixed .m3u", self.config.generate_m3u_playlist)
        e_export_dir = add_entry("Default Export Folder", self.config.export_dir)
        e_template = add_entry("Folder Template", self.config.folder_template)

        # Save / Cancel buttons
        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_row.set_halign(Gtk.Align.END)
        btn_row.set_margin_top(12)
        cancel_b = Gtk.Button(label="Cancel")
        cancel_b.connect("clicked", lambda _b: win.close())
        save_b = Gtk.Button(label="Save Settings")
        save_b.add_css_class("suggested-action")

        def on_save(_b) -> None:
            self.config.parabolic_audio_format = AUDIO_FORMAT_OPTIONS[fmt_dd.get_selected()]
            self.config.parabolic_watch_dir = e_parabolic_watch.get_text().strip()
            self.config.parabolic_cookies_browser = e_parabolic_cookies.get_text().strip()
            self.config.slskd_url = e_slskd_url.get_text().strip()
            self.config.slskd_api_key = e_slskd_key.get_text().strip()
            self.config.slskd_download_dir = e_slskd_dir.get_text().strip()
            self.config.slskd_prefer_lossless = sw_lossless.get_active()
            self.config.nicotine_download_dir = e_nic_dir.get_text().strip()
            self.config.tagger_backend = TAGGER_OPTIONS[tag_dd.get_selected()][0].value
            self.config.fetch_cover_art = sw_fetch_art.get_active()
            self.config.echo_sanitize_enabled = sw_echo_san.get_active()
            self.config.echo_cover_size = COVER_SIZE_OPTIONS[cov_dd.get_selected()]
            self.config.echo_strip_id3_from_flac = sw_strip_id3.get_active()
            self.config.echo_strip_extra_tags = sw_strip_extra.get_active()
            self.config.echo_plain_track_numbers = sw_plain_track.get_active()
            self.config.echo_keep_album_artist = sw_keep_aa.get_active()
            self.config.sequential_copy = sw_seq_copy.get_active()
            self.config.generate_m3u_playlist = sw_m3u.get_active()
            self.config.export_dir = e_export_dir.get_text().strip()
            self.config.folder_template = e_template.get_text().strip()
            self.config.save()
            self._update_echo_badge()
            self._refresh_mounts()
            self._refresh_source_status()
            self._refresh_watch_folders()
            win.close()
            self._toast("Settings saved.")

        save_b.connect("clicked", on_save)
        btn_row.append(cancel_b)
        btn_row.append(save_b)
        box.append(btn_row)

        scroll.set_child(box)
        win.set_child(scroll)
        win.present()


def run_gtk4_app(config: EchoDropConfig, smoke_test: bool = False) -> int:
    """Launch the GTK4 + Libadwaita EchoDrop application."""
    BaseApp = _make_base_app_class()

    class EchoDropGtkApp(BaseApp):
        def __init__(self) -> None:
            super().__init__(application_id=__app_id__, flags=Gio.ApplicationFlags.NON_UNIQUE)
            self.main_win: EchoDropGtkWindow | None = None

        def do_activate(self) -> None:
            if self.main_win is None:
                self.main_win = EchoDropGtkWindow(self, config)
            self.main_win.window.present()
            if smoke_test:
                GLib.timeout_add(300, self.quit)

    app = EchoDropGtkApp()
    return app.run(None)
