# EchoDrop

**All-in-one FOSS Linux desktop app (GTK4 / Libadwaita & Qt6)** that grabs music via **Parabolic / yt-dlp** or **slskd + Nicotine+**, tags it cleanly through **MusicBrainz / Picard**, and sanitizes & exports it for the **Snowsky Echo Nano** (and other budget DAPs).

Paste an album, track name, or URL → click **Auto Grab & Echo Sync** → get cleanly tagged, Echo-Nano-ready audio files in one step.

---

## Features

* **Dual Native Linux UIs (Choose GTK4 or Qt6)**
  * **GTK4 + Libadwaita** (GNOME-style) and **Qt6** (`PySide6` / `PyQt6`, KDE-style) sharing the exact same engine and config (`~/.config/echodrop/config.json`).
  * Switch anytime via `--ui gtk4`, `--ui qt6`, or the **Switch to Qt6 / Switch to GTK4** button in the header bar.
* **Switchable Download Sources**
  * **Parabolic / yt-dlp (No Torrenting / P2P):** Paste YouTube, YouTube Music, Bandcamp, SoundCloud, or search queries to extract FLAC, MP3, M4A, or Opus. The AppImage bundles `yt-dlp[default]` (`yt-dlp-ejs`) and a static **QuickJS-ng (`qjs`)** runtime so YouTube / YouTube Music JS challenges work out of the box. Also includes 1-click **Open Parabolic** and watch-folder import for Nickvision Parabolic.
  * **slskd + Nicotine+ (Soulseek):** Headless Soulseek search, lossless/slot/queue ranking, and transfer monitoring via `slskd` REST API v0, plus a bundled **Nicotine+ Bridge plugin** and completed-downloads scanner.
* **MusicBrainz Tagging (Two Engines)**
  * **Built-in MusicBrainz WS/2 + Cover Art Archive:** Uses structured Lucene queries (`release:"..." AND artist:"..."`), recording-based album fallback, and artist/tracklist mismatch protection so short album names tag accurately without popups.
  * **MusicBrainz Picard CLI (`picard -e`):** Optionally drive your installed Picard instance with automatic fallback to the built-in tagger.
* **Snowsky Echo Nano Sanitizer & Sequential Exporter**
  * Strips prepended ID3v2 / trailing ID3v1 headers from FLAC files (fixes Echo Nano missing artwork and library scan issues).
  * Strips extraneous metadata bloat (`MUSICBRAINZ_*`, comments, composer, etc.) and keeps clean core tags (`Title`, `Artist`, `Album`, `Track`, `Year`, `Genre`).
  * Normalizes fractional track numbers (`01/12` → `1`) so album tracks sort properly.
  * Converts embedded cover art to **baseline non-progressive JPEG** resized to `500×500` (configurable `300–650 px`).
  * Writes MP3 tags strictly as **ID3v2.3**.
  * Auto-detects mounted Echo Nano / microSD drives, sanitizes FAT32/exFAT filenames, copies tracks sequentially in track order with `fsync`, and optionally generates Echo Nano slash-prefixed `.m3u` playlists.

---

## Download & Run (AppImage — Recommended)

Grab the latest `EchoDrop-*-x86_64.AppImage` from the **Releases** page:

```bash
chmod +x EchoDrop-*-x86_64.AppImage

./EchoDrop-*-x86_64.AppImage                  # Auto-detect UI (GTK4 on GNOME if available, else bundled Qt6)
./EchoDrop-*-x86_64.AppImage --ui qt6         # Force self-contained Qt6 UI
./EchoDrop-*-x86_64.AppImage --ui gtk4        # Force native GTK4 / Libadwaita UI
./EchoDrop-*-x86_64.AppImage --install-nicotine-plugin  # Install bundled Nicotine+ bridge plugin
```

> **Host Requirement for Parabolic/yt-dlp mode:** Have `ffmpeg` installed on your system (`sudo apt install ffmpeg`, `sudo pacman -S ffmpeg`, or `sudo dnf install ffmpeg`). Everything else (`Python 3.12`, `PySide6`, `yt-dlp`, `yt-dlp-ejs`, `QuickJS-ng`, `mutagen`, `Pillow`, `requests`) is bundled inside the AppImage.

### Automatic Updates (AppImageUpdate / Gear Lever)

Every GitHub Release built by GitHub Actions embeds `gh-releases-zsync` update metadata directly inside the AppImage and publishes a matching `.AppImage.zsync` file.

* **Gear Lever** (recommended on Linux desktops, available on Flathub): Add the AppImage to Gear Lever and click **Check for updates** — it automatically detects and applies delta updates whenever a new release is tagged.
* **AppImageUpdate** (GUI or CLI):
  ```bash
  appimageupdatetool EchoDrop-*-x86_64.AppImage
  ```

---

## Install & Run Locally From Source

### 1. Install System Dependencies

**Ubuntu / Debian**
```bash
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 python3-pyqt6 \
  python3-mutagen python3-pil python3-requests python3-pytest \
  ffmpeg flac yt-dlp
```

**Arch Linux / EndeavourOS / CachyOS**
```bash
sudo pacman -S python-gobject gtk4 libadwaita python-pyqt6 \
  python-mutagen python-pillow python-requests python-pytest \
  ffmpeg flac yt-dlp
```

**Fedora**
```bash
sudo dnf install python3-gobject gtk4 libadwaita python3-pyqt6 \
  python3-mutagen python3-pillow python3-requests python3-pytest \
  ffmpeg flac yt-dlp
```

*(Optional companion apps: **Parabolic** via Flathub `flatpak install flathub org.nickvision.tubeconverter`, **slskd**, **Nicotine+**, and **MusicBrainz Picard**.)*

### 2. Run Directly Without Installing
```bash
PYTHONPATH=. /usr/bin/python3 -m echodrop --ui gtk4
# or
PYTHONPATH=. /usr/bin/python3 -m echodrop --ui qt6
```

### 3. Install Locally (`~/.local/bin/echodrop` + Desktop Launchers + Nicotine+ Plugin)
```bash
chmod +x install.sh
./install.sh

echodrop --ui gtk4
echodrop --ui qt6
echodrop --ui qt6 --save-ui   # Save preferred UI as default
```

### 4. Run Tests
```bash
PYTHONPATH=. /usr/bin/python3 -m pytest -v
```

---

## Build the AppImage Locally

Install packaging tools (`squashfs-tools`, `desktop-file-utils`, `librsvg2-bin`, `curl`, and optionally `zsync` if embedding auto-update metadata):

```bash
# Ubuntu / Debian
sudo apt install squashfs-tools desktop-file-utils librsvg2-bin curl zsync

# Build x86_64 AppImage into dist/
chmod +x scripts/build_appimage.sh
./scripts/build_appimage.sh
```

To embed GitHub Releases auto-update metadata in a local build too:
```bash
GITHUB_REPOSITORY="YOUR_GITHUB_USER/echodrop" APPIMAGE_VERSION="0.1.3" ./scripts/build_appimage.sh
```

Outputs are written to `dist/`:
* `dist/EchoDrop-<version>-x86_64.AppImage`
* `dist/EchoDrop-<version>-x86_64.AppImage.zsync` *(when `GITHUB_REPOSITORY` or `APPIMAGE_UPDATE_INFO` is set)*
* `dist/SHA256SUMS.txt`

---

## Automated GitHub Releases (CI/CD)

This repository includes two GitHub Actions workflows under `.github/workflows/`:

1. **[ci.yml](.github/workflows/ci.yml)** — Runs the full `pytest` suite (including FLAC/MP3 binary sanitizer tests and headless GTK4 & Qt6 UI smoke tests) on every push and pull request.
2. **[release-appimage.yml](.github/workflows/release-appimage.yml)** — Triggered whenever you push a version tag (`v*`, e.g. `v0.1.3` or `v0.2.0`) or manually via **Actions → Build & Release Auto-Updating AppImage → Run workflow**:
   * Runs the full test suite
   * Builds `EchoDrop-<version>-x86_64.AppImage` with embedded `gh-releases-zsync` auto-update metadata pointing to your repo's `latest` release
   * Smoke-tests the built AppImage (GTK4, Qt6, `--list-toolkits`, `--install-nicotine-plugin`)
   * Publishes a GitHub Release with the `.AppImage`, `.AppImage.zsync`, and `SHA256SUMS.txt` so users with Gear Lever or AppImageUpdate auto-update automatically

---

## Headless CLI Usage

```bash
# Grab via Parabolic/yt-dlp, tag via MusicBrainz, sanitize & export to Echo Nano
echodrop --source parabolic --grab "Artist Name - Album Title" --export-dir /run/media/$USER/ECHO_NANO/Music

# Tag & Echo-Nano-sanitize an existing local album folder
echodrop --sanitize-local ~/Downloads/MyAlbum --export-dir /run/media/$USER/ECHO_NANO/Music
```

---

## Snowsky Echo Nano Tips

* Format your microSD card as **MBR (DOS) + FAT32** (or format it twice inside the Echo Nano's **Settings → Format TF Card**).
* Always **Safely Eject / Unmount** on Linux before unplugging.
* If the Echo Nano shows `File not found!` after adding new music to an SD card: power it completely off, remove the SD card, turn it back on, open **File Browser**, hot-insert the SD card, open **TF Card**, and confirm **Refresh Media Library**.
* By default, EchoDrop exports to `{artist}/{album}/{track:02d} {title}` — you can customize this anytime in **Settings → Folder Template**.

---

## Project Structure

```text
echodrop/
├── .github/workflows/
│   ├── ci.yml                     # Automated pytest + GTK4/Qt6 smoke tests
│   └── release-appimage.yml       # Auto-updating AppImage + .zsync GitHub Releases
├── echodrop/
│   ├── __main__.py                # CLI & GUI toolkit launcher
│   ├── core/
│   │   ├── config.py              # XDG config (~/.config/echodrop/config.json)
│   │   ├── models.py              # Pipeline models & enums
│   │   ├── pipeline.py            # End-to-end orchestrator
│   │   ├── sanitizer.py           # Snowsky Echo Nano metadata & baseline JPEG sanitizer
│   │   ├── exporter.py            # FAT-safe sequential track exporter & mount detector
│   │   ├── downloaders/           # parabolic.py (yt-dlp + QuickJS), slskd.py, nicotine.py
│   │   └── taggers/               # musicbrainz.py (Lucene WS/2 + CAA), picard.py (`picard -e`)
│   └── ui/
│       ├── gtk4_app.py            # Native GTK4 + Libadwaita GUI
│       └── qt6_app.py             # Native Qt6 (PySide6 / PyQt6) GUI
├── nicotine_plugin/
│   └── echodrop_bridge/           # Official Nicotine+ bridge plugin
├── packaging/                     # .desktop files & SVG icon
├── scripts/
│   └── build_appimage.sh          # Reproducible x86_64 AppImage + zsync builder
├── tests/                         # Full pytest suite
└── install.sh                     # Local Linux user installer
```

---

## License

GNU General Public License v3.0 or later ([LICENSE](LICENSE)).
