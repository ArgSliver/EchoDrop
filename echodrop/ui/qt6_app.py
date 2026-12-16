"""Clean native Qt6 GUI frontend for EchoDrop (supports both PySide6 and PyQt6)."""

from __future__ import annotations

import sys
import threading
from pathlib import Path

try:
    from PySide6.QtCore import QObject, Qt, QTimer, Signal
    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QComboBox,
        QDialog,
        QDialogButtonBox,
        QFileDialog,
        QFormLayout,
        QGroupBox,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QListWidget,
        QListWidgetItem,
        QMainWindow,
        QMessageBox,
        QProgressBar,
        QPushButton,
        QScrollArea,
        QTabWidget,
        QTextEdit,
        QVBoxLayout,
        QWidget,
    )
    QT_BINDING = "PySide6"
except ImportError:
    from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal as Signal
    from PyQt6.QtWidgets import (
        QApplication,
        QCheckBox,
        QComboBox,
        QDialog,
        QDialogButtonBox,
        QFileDialog,
        QFormLayout,
        QGroupBox,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QListWidget,
        QListWidgetItem,
        QMainWindow,
        QMessageBox,
        QProgressBar,
        QPushButton,
        QScrollArea,
        QTabWidget,
        QTextEdit,
        QVBoxLayout,
        QWidget,
    )
    QT_BINDING = "PyQt6"

from echodrop import __app_name__, __version__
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
from echodrop.ui import is_gtk4_available, relaunch_with_toolkit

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


class PipelineSignals(QObject):
    """Thread-safe Qt signal bridge from background workers to the GUI thread."""

    event_received = Signal(object)
    search_finished = Signal(list, str)
    health_checked = Signal(bool, str)
    error_occurred = Signal(str)


class SettingsDialog(QDialog):
    """Settings dialog for Parabolic, slskd, Nicotine+, MusicBrainz, and Snowsky Echo Nano."""

    def __init__(self, config: EchoDropConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self.setWindowTitle(f"{__app_name__} Settings")
        self.resize(620, 620)

        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)

        # Parabolic / yt-dlp
        g_para = QGroupBox("Parabolic / yt-dlp (Direct Web Audio)")
        f_para = QFormLayout(g_para)
        self.cb_format = QComboBox()
        for fmt in AUDIO_FORMAT_OPTIONS:
            self.cb_format.addItem(fmt.upper(), fmt)
        self.cb_format.setCurrentIndex(
            AUDIO_FORMAT_OPTIONS.index(config.parabolic_audio_format)
            if config.parabolic_audio_format in AUDIO_FORMAT_OPTIONS
            else 0
        )
        self.e_para_watch = QLineEdit(config.parabolic_watch_dir)
        self.e_para_cookies = QLineEdit(config.parabolic_cookies_browser)
        self.e_para_cookies.setPlaceholderText("Optional: firefox, chromium, brave...")
        f_para.addRow("Audio Format:", self.cb_format)
        f_para.addRow("Parabolic Watch Dir:", self.e_para_watch)
        f_para.addRow("Cookies Browser:", self.e_para_cookies)
        layout.addWidget(g_para)

        # slskd + Nicotine+
        g_slsk = QGroupBox("slskd + Nicotine+ (Soulseek)")
        f_slsk = QFormLayout(g_slsk)
        self.e_slskd_url = QLineEdit(config.slskd_url)
        self.e_slskd_key = QLineEdit(config.slskd_api_key)
        self.e_slskd_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.e_slskd_dir = QLineEdit(config.slskd_download_dir)
        self.chk_lossless = QCheckBox("Prefer Lossless (FLAC) results")
        self.chk_lossless.setChecked(config.slskd_prefer_lossless)
        self.e_nic_dir = QLineEdit(config.nicotine_download_dir)
        f_slsk.addRow("slskd URL:", self.e_slskd_url)
        f_slsk.addRow("slskd API Key:", self.e_slskd_key)
        f_slsk.addRow("slskd Download Dir:", self.e_slskd_dir)
        f_slsk.addRow("", self.chk_lossless)
        f_slsk.addRow("Nicotine+ Download Dir:", self.e_nic_dir)
        layout.addWidget(g_slsk)

        # MusicBrainz / Picard
        g_mb = QGroupBox("MusicBrainz / Picard Tagging")
        f_mb = QFormLayout(g_mb)
        self.cb_tagger = QComboBox()
        for val, lbl in TAGGER_OPTIONS:
            self.cb_tagger.addItem(lbl, val.value)
        tag_idx = next(
            (i for i, (v, _) in enumerate(TAGGER_OPTIONS) if v.value == config.tagger_backend),
            0,
        )
        self.cb_tagger.setCurrentIndex(tag_idx)
        self.chk_fetch_art = QCheckBox("Fetch Cover Art Archive artwork")
        self.chk_fetch_art.setChecked(config.fetch_cover_art)
        f_mb.addRow("Tagging Engine:", self.cb_tagger)
        f_mb.addRow("", self.chk_fetch_art)
        layout.addWidget(g_mb)

        # Snowsky Echo Nano Sanitizer & Export
        g_echo = QGroupBox("Snowsky Echo Nano Sanitizer & Export")
        f_echo = QFormLayout(g_echo)
        self.chk_echo_san = QCheckBox("Enable Snowsky Echo Nano Sanitizer")
        self.chk_echo_san.setChecked(config.echo_sanitize_enabled)
        self.cb_cover_size = QComboBox()
        for sz in COVER_SIZE_OPTIONS:
            self.cb_cover_size.addItem(f"{sz}×{sz} px (Baseline JPEG)", sz)
        self.cb_cover_size.setCurrentIndex(
            COVER_SIZE_OPTIONS.index(config.echo_cover_size)
            if config.echo_cover_size in COVER_SIZE_OPTIONS
            else 2
        )
        self.chk_strip_id3 = QCheckBox("Strip prepended ID3 headers from FLAC files")
        self.chk_strip_id3.setChecked(config.echo_strip_id3_from_flac)
        self.chk_strip_extra = QCheckBox("Strip extraneous metadata bloat tags")
        self.chk_strip_extra.setChecked(config.echo_strip_extra_tags)
        self.chk_plain_track = QCheckBox("Plain integer track numbers (fix 1/12 fractions)")
        self.chk_plain_track.setChecked(config.echo_plain_track_numbers)
        self.chk_keep_aa = QCheckBox("Keep Album Artist tag")
        self.chk_keep_aa.setChecked(config.echo_keep_album_artist)
        self.chk_seq_copy = QCheckBox("Sequential track-order copy (FAT32/exFAT DAPs)")
        self.chk_seq_copy.setChecked(config.sequential_copy)
        self.chk_m3u = QCheckBox("Generate Echo Nano slash-prefixed .m3u playlist")
        self.chk_m3u.setChecked(config.generate_m3u_playlist)
        self.e_export_dir = QLineEdit(config.export_dir)
        self.e_template = QLineEdit(config.folder_template)
        f_echo.addRow("", self.chk_echo_san)
        f_echo.addRow("Max Cover Art:", self.cb_cover_size)
        f_echo.addRow("", self.chk_strip_id3)
        f_echo.addRow("", self.chk_strip_extra)
        f_echo.addRow("", self.chk_plain_track)
        f_echo.addRow("", self.chk_keep_aa)
        f_echo.addRow("", self.chk_seq_copy)
        f_echo.addRow("", self.chk_m3u)
        f_echo.addRow("Export Folder:", self.e_export_dir)
        f_echo.addRow("Folder Template:", self.e_template)
        layout.addWidget(g_echo)

        scroll.setWidget(content)
        outer.addWidget(scroll)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save_and_accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

    def _save_and_accept(self) -> None:
        self.config.parabolic_audio_format = self.cb_format.currentData()
        self.config.parabolic_watch_dir = self.e_para_watch.text().strip()
        self.config.parabolic_cookies_browser = self.e_para_cookies.text().strip()
        self.config.slskd_url = self.e_slskd_url.text().strip()
        self.config.slskd_api_key = self.e_slskd_key.text().strip()
        self.config.slskd_download_dir = self.e_slskd_dir.text().strip()
        self.config.slskd_prefer_lossless = self.chk_lossless.isChecked()
        self.config.nicotine_download_dir = self.e_nic_dir.text().strip()
        self.config.tagger_backend = self.cb_tagger.currentData()
        self.config.fetch_cover_art = self.chk_fetch_art.isChecked()
        self.config.echo_sanitize_enabled = self.chk_echo_san.isChecked()
        self.config.echo_cover_size = int(self.cb_cover_size.currentData())
        self.config.echo_strip_id3_from_flac = self.chk_strip_id3.isChecked()
        self.config.echo_strip_extra_tags = self.chk_strip_extra.isChecked()
        self.config.echo_plain_track_numbers = self.chk_plain_track.isChecked()
        self.config.echo_keep_album_artist = self.chk_keep_aa.isChecked()
        self.config.sequential_copy = self.chk_seq_copy.isChecked()
        self.config.generate_m3u_playlist = self.chk_m3u.isChecked()
        self.config.export_dir = self.e_export_dir.text().strip()
        self.config.folder_template = self.e_template.text().strip()
        self.config.save()
        self.accept()


class EchoDropQtWindow(QMainWindow):
    """Main Qt6 window for EchoDrop."""

    def __init__(self, config: EchoDropConfig) -> None:
        super().__init__()
        self.config = config
        self.pipeline = EchoDropPipeline(config)
        self.signals = PipelineSignals()
        self.candidates: list[SearchCandidate] = []
        self.mounted_devices: list[MountedDevice] = []
        self.cancel_flag: CancelFlag | None = None
        self.busy = False

        self.setWindowTitle(f"{__app_name__} v{__version__} (Qt6)")
        self.resize(960, 720)
        self._connect_signals()
        self._build_ui()
        self._refresh_mounts()
        self._refresh_source_status()
        self._refresh_watch_folders()

    def _connect_signals(self) -> None:
        self.signals.event_received.connect(self._on_pipeline_event)
        self.signals.search_finished.connect(self._on_search_finished)
        self.signals.health_checked.connect(self._on_health_checked)
        self.signals.error_occurred.connect(self._on_worker_error)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # Top bar: Title + Toolkit Switch + Settings
        header = QHBoxLayout()
        title = QLabel(f"<b>{__app_name__}</b> — Music Grabber, MusicBrainz Tagger & Echo Nano Exporter")
        header.addWidget(title, 1)

        btn_gtk = QPushButton("Switch to GTK4")
        btn_gtk.setToolTip("Save preference and relaunch EchoDrop with GTK4 / Libadwaita")
        btn_gtk.clicked.connect(self._on_switch_to_gtk4)
        header.addWidget(btn_gtk)

        btn_settings = QPushButton("Settings")
        btn_settings.clicked.connect(self._on_open_settings)
        header.addWidget(btn_settings)
        root.addLayout(header)

        # Tabs
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_grab_tab(), "Grab && Sync")
        self.tabs.addTab(self._build_local_tab(), "Local / Watch Folders")
        root.addWidget(self.tabs, 1)

        # Bottom Progress + Log
        status_row = QHBoxLayout()
        self.lbl_stage = QLabel("Idle — paste an album, song, or URL above.")
        status_row.addWidget(self.lbl_stage, 1)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)
        status_row.addWidget(self.btn_cancel)
        root.addLayout(status_row)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        root.addWidget(self.progress)

        self.log_box = QTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumHeight(120)
        self.log_box.setPlaceholderText("Pipeline log...")
        root.addWidget(self.log_box)

    def _build_grab_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setSpacing(10)

        # Source Row
        src_row = QHBoxLayout()
        src_row.addWidget(QLabel("<b>Source:</b>"))
        self.cb_source = QComboBox()
        for val, lbl in SOURCE_OPTIONS:
            self.cb_source.addItem(lbl, val)
        cur_idx = next(
            (i for i, (v, _) in enumerate(SOURCE_OPTIONS) if v.value == self.config.source_backend),
            0,
        )
        self.cb_source.setCurrentIndex(cur_idx)
        self.cb_source.currentIndexChanged.connect(self._on_source_changed)
        src_row.addWidget(self.cb_source)

        self.btn_companion = QPushButton("Open Parabolic")
        self.btn_companion.clicked.connect(self._on_launch_companion)
        src_row.addWidget(self.btn_companion)

        self.lbl_health = QLabel("Checking backend...")
        self.lbl_health.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        src_row.addWidget(self.lbl_health, 1)
        lay.addLayout(src_row)

        # Query Row
        q_row = QHBoxLayout()
        self.e_query = QLineEdit()
        self.e_query.setPlaceholderText("Paste album/song name or URL (YouTube, Bandcamp, SoundCloud)...")
        self.e_query.returnPressed.connect(self._on_search_clicked)
        q_row.addWidget(self.e_query, 1)

        self.btn_search = QPushButton("Search")
        self.btn_search.clicked.connect(self._on_search_clicked)
        q_row.addWidget(self.btn_search)

        self.btn_auto = QPushButton("Auto Grab && Echo Sync")
        self.btn_auto.setDefault(True)
        self.btn_auto.clicked.connect(self._on_auto_grab_clicked)
        q_row.addWidget(self.btn_auto)
        lay.addLayout(q_row)

        # Export Target Row
        dest_row = QHBoxLayout()
        dest_row.addWidget(QLabel("<b>Export To:</b>"))
        self.cb_dest = QComboBox()
        dest_row.addWidget(self.cb_dest, 1)

        btn_drives = QPushButton("Detect Echo Nano")
        btn_drives.clicked.connect(lambda: self._refresh_mounts(notify=True))
        dest_row.addWidget(btn_drives)

        self.lbl_echo_badge = QLabel()
        dest_row.addWidget(self.lbl_echo_badge)
        lay.addLayout(dest_row)

        # Results list + Grab selected button
        self.list_results = QListWidget()
        self.list_results.itemDoubleClicked.connect(self._on_grab_selected_clicked)
        lay.addWidget(self.list_results, 1)

        action_row = QHBoxLayout()
        action_row.addWidget(QLabel("Tip: Double-click a result or click below to Download → Tag → Sanitize → Export."))
        self.btn_grab_selected = QPushButton("Download Selected && Echo Sync")
        self.btn_grab_selected.setEnabled(False)
        self.btn_grab_selected.clicked.connect(self._on_grab_selected_clicked)
        action_row.addWidget(self.btn_grab_selected)
        lay.addLayout(action_row)

        self._update_echo_badge()
        return page

    def _build_local_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setSpacing(10)

        lay.addWidget(
            QLabel(
                "Tag via MusicBrainz, sanitize for Snowsky Echo Nano, and export any local album folder, "
                "Parabolic download, or Nicotine+ completed folder."
            )
        )

        row = QHBoxLayout()
        self.e_local_path = QLineEdit()
        self.e_local_path.setPlaceholderText("/path/to/album/folder or audio file")
        row.addWidget(self.e_local_path, 1)

        btn_browse = QPushButton("Browse Folder…")
        btn_browse.clicked.connect(self._on_browse_local)
        row.addWidget(btn_browse)

        btn_proc = QPushButton("Tag, Sanitize && Export")
        btn_proc.clicked.connect(self._on_process_local)
        row.addWidget(btn_proc)
        lay.addLayout(row)

        w_head = QHBoxLayout()
        w_head.addWidget(QLabel("<b>Ready Downloads (Parabolic &amp; Nicotine+ Watch Folders)</b>"), 1)
        btn_rescan = QPushButton("Refresh Folders")
        btn_rescan.clicked.connect(self._refresh_watch_folders)
        w_head.addWidget(btn_rescan)
        lay.addLayout(w_head)

        self.list_watch = QListWidget()
        self.list_watch.itemDoubleClicked.connect(self._on_watch_item_activated)
        lay.addWidget(self.list_watch, 1)

        btn_sync_watch = QPushButton("Echo Sync Selected Watch Folder")
        btn_sync_watch.clicked.connect(self._on_watch_item_activated)
        lay.addWidget(btn_sync_watch, alignment=Qt.AlignmentFlag.AlignRight)
        return page

    # ---------- Helpers ----------

    def _selected_source(self) -> SourceBackend:
        return self.cb_source.currentData()

    def _selected_destination(self) -> Path:
        data = self.cb_dest.currentData()
        if isinstance(data, Path):
            return data
        return Path(self.config.export_dir).expanduser()

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.btn_search.setEnabled(not busy)
        self.btn_auto.setEnabled(not busy)
        self.btn_grab_selected.setEnabled((not busy) and bool(self.candidates))
        self.btn_cancel.setEnabled(busy)

    def _update_echo_badge(self) -> None:
        if self.config.echo_sanitize_enabled:
            self.lbl_echo_badge.setText(f"Echo Sanitizer: ON ({self.config.echo_cover_size}px JPG)")
        else:
            self.lbl_echo_badge.setText("Echo Sanitizer: OFF")

    def _refresh_mounts(self, notify: bool = False) -> None:
        self.mounted_devices = detect_removable_mounts()
        self.cb_dest.clear()
        self.cb_dest.addItem(f"Library: {self.config.export_dir}", Path(self.config.export_dir).expanduser())
        for dev in self.mounted_devices:
            self.cb_dest.addItem(dev.display_name, dev.mount_point / "Music")
        if notify:
            msg = (
                f"Detected {len(self.mounted_devices)} removable mount(s)."
                if self.mounted_devices
                else "No removable Echo Nano / SD card mount detected."
            )
            self.log_box.append(msg)

    def _refresh_source_status(self) -> None:
        source = self._selected_source()
        self.btn_companion.setText("Open Parabolic" if source == SourceBackend.PARABOLIC else "Open Nicotine+")
        self.lbl_health.setText("Checking backend...")

        def worker() -> None:
            ok, msg = self.pipeline.check_source_health(source)
            self.signals.health_checked.emit(ok, msg)

        threading.Thread(target=worker, daemon=True).start()

    def _refresh_watch_folders(self) -> None:
        self.list_watch.clear()
        items: list[tuple[str, Path]] = []
        for p in self.pipeline.parabolic.scan_parabolic_watch_dir():
            items.append(("Parabolic", p))
        for cand in self.pipeline.nicotine.scan_completed_downloads():
            local_dir = Path(str(cand.raw.get("local_dir", "")))
            if local_dir.exists():
                items.append(("Nicotine+", local_dir))

        for tag, path in items[:30]:
            item = QListWidgetItem(f"[{tag}] {path.name} — {path}")
            item.setData(Qt.ItemDataRole.UserRole, path)
            self.list_watch.addItem(item)

    # ---------- Slots ----------

    def _on_health_checked(self, ok: bool, msg: str) -> None:
        prefix = "● " if ok else "○ "
        self.lbl_health.setText(f"{prefix}{msg}")

    def _on_source_changed(self) -> None:
        self.config.source_backend = self._selected_source().value
        self.config.save()
        self._refresh_source_status()

    def _on_launch_companion(self) -> None:
        source = self._selected_source()
        if source == SourceBackend.PARABOLIC:
            _, msg = self.pipeline.parabolic.launch_parabolic_app(self.e_query.text().strip())
        else:
            _, msg = self.pipeline.nicotine.launch_nicotine()
        self.log_box.append(msg)

    def _on_switch_to_gtk4(self) -> None:
        if not is_gtk4_available():
            QMessageBox.warning(
                self,
                "GTK4 Unavailable",
                "GTK4/PyGObject is not installed. Install python3-gi, gir1.2-gtk-4.0, and gir1.2-adw-1.",
            )
            return
        self.config.ui_toolkit = UIToolkit.GTK4.value
        self.config.save()
        relaunch_with_toolkit(UIToolkit.GTK4)
        QApplication.quit()

    def _on_open_settings(self) -> None:
        dlg = SettingsDialog(self.config, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._update_echo_badge()
            self._refresh_mounts()
            self._refresh_source_status()
            self._refresh_watch_folders()
            self.log_box.append("Settings saved.")

    def _on_cancel_clicked(self) -> None:
        if self.cancel_flag:
            self.cancel_flag.cancel()
            self.log_box.append("Cancellation requested...")

    def _on_pipeline_event(self, event: PipelineEvent) -> None:
        self.lbl_stage.setText(f"[{event.stage.value}] {event.message}")
        self.progress.setValue(int(max(0.0, min(1.0, event.progress)) * 100))
        self.log_box.append(f"[{event.stage.value}] {event.message}")
        if event.stage in (JobStage.COMPLETED, JobStage.FAILED, JobStage.CANCELLED):
            self._set_busy(False)

    def _on_worker_error(self, message: str) -> None:
        self._set_busy(False)
        self.lbl_stage.setText(f"Error: {message}")
        self.log_box.append(f"[ERROR] {message}")

    def _on_search_finished(self, results: list[SearchCandidate], query: str) -> None:
        self.candidates = results
        self.list_results.clear()
        for cand in results:
            sub = " — ".join(p for p in (cand.artist, cand.summary_label) if p)
            label = f"{cand.title}   ({sub})" if sub else cand.title
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, cand)
            self.list_results.addItem(item)
        if results:
            self.list_results.setCurrentRow(0)
        self.lbl_stage.setText(f"Found {len(results)} result(s) for '{query}'.")
        self._set_busy(False)

    def _on_search_clicked(self) -> None:
        query = self.e_query.text().strip()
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
                    event_cb=self.signals.event_received.emit,
                    cancel_flag=self.cancel_flag,
                )
                self.signals.search_finished.emit(results, query)
            except Exception as exc:
                self.signals.error_occurred.emit(str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_auto_grab_clicked(self) -> None:
        query = self.e_query.text().strip()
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
                    event_cb=self.signals.event_received.emit,
                    cancel_flag=self.cancel_flag,
                )
                self.signals.search_finished.emit(results, query)
                if not results:
                    self.signals.error_occurred.emit(f"No results found for '{query}'.")
                    return
                self._run_candidate_sync(results[0], query, dest)
            except Exception as exc:
                self.signals.error_occurred.emit(str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _run_candidate_sync(self, cand: SearchCandidate, query: str, dest: Path) -> None:
        self.pipeline.run_for_candidate(
            cand,
            query_hint=query or cand.album or cand.title,
            destination_root=dest,
            event_cb=self.signals.event_received.emit,
            cancel_flag=self.cancel_flag,
        )

    def _on_grab_selected_clicked(self) -> None:
        if self.busy:
            return
        item = self.list_results.currentItem()
        if item is None:
            return
        cand: SearchCandidate = item.data(Qt.ItemDataRole.UserRole)
        query = self.e_query.text().strip()
        dest = self._selected_destination()
        self._set_busy(True)
        self.cancel_flag = CancelFlag()
        threading.Thread(
            target=self._run_candidate_sync,
            args=(cand, query, dest),
            daemon=True,
        ).start()

    def _on_browse_local(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Album Folder")
        if folder:
            self.e_local_path.setText(folder)

    def _on_process_local(self) -> None:
        raw = self.e_local_path.text().strip()
        if not raw:
            return
        self._run_local_path(Path(raw).expanduser())

    def _on_watch_item_activated(self) -> None:
        item = self.list_watch.currentItem()
        if item is None:
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(path, Path):
            self._run_local_path(path)

    def _run_local_path(self, path: Path) -> None:
        if self.busy:
            return
        dest = self._selected_destination()
        self._set_busy(True)
        self.cancel_flag = CancelFlag()
        self.tabs.setCurrentIndex(0)

        def worker() -> None:
            self.pipeline.process_local_path(
                path,
                destination_root=dest,
                event_cb=self.signals.event_received.emit,
                cancel_flag=self.cancel_flag,
            )

        threading.Thread(target=worker, daemon=True).start()


def run_qt6_app(config: EchoDropConfig, smoke_test: bool = False) -> int:
    """Launch the Qt6 EchoDrop application."""
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName(__app_name__)
    win = EchoDropQtWindow(config)
    win.show()
    if smoke_test:
        QTimer.singleShot(300, app.quit)
    return int(app.exec())
