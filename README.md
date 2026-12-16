<p align="center">
  <img src="packaging/echodrop.svg" width="128" alt="EchoDrop Logo" />
</p>

<h1 align="center">EchoDrop</h1>

<p align="center">
  <strong>FOSS Linux (GTK4 &amp; Qt6) &amp; Android app that pulls music via Parabolic/yt-dlp or slskd/Nicotine+, tags cleanly with MusicBrainz/Picard, and sanitizes/exports for the Snowsky Echo Nano.</strong>
</p>

<p align="center">
  <a href="https://github.com/ArgSliver/EchoDrop/releases/latest">
    <img src="https://img.shields.io/github/v/release/ArgSliver/EchoDrop?label=Latest%20Release&style=for-the-badge" alt="Latest Release" />
  </a>
  <a href="https://apps.obtainium.imranr.dev/redirect?r=obtainium://add/https://github.com/ArgSliver/EchoDrop">
    <img src="https://img.shields.io/badge/Get%20it%20on-Obtainium-7C3AED?style=for-the-badge&logo=android&logoColor=white" alt="Get it on Obtainium" />
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-GPL--3.0-blue?style=for-the-badge" alt="GPL-3.0 License" />
  </a>
</p>

---

Paste an album, song name, or URL (YouTube Music, Bandcamp, SoundCloud, etc.) — or share straight from Android — click **Auto Grab & Echo Sync**, and get cleanly tagged, Snowsky-Echo-Nano-ready audio files in one step.

## Features

* **Linux Desktop — Choose GTK4 or Qt6**
  * **GTK4 + Libadwaita** (GNOME-style) and **Qt6** (`PySide6` / `PyQt6`, KDE-style) sharing one unified core and config (`~/.config/echodrop/config.json`).
  * Switch anytime via `--ui gtk4`, `--ui qt6`, or the **Switch to Qt6 / Switch to GTK4** button in the header bar.
* **Native Android App (Jetpack Compose Material 3)**
  * Share albums/tracks directly from YouTube Music, YouTube, Bandcamp, or SoundCloud via the **Android Share Sheet**.
  * On-device **yt-dlp + FFmpeg + QuickJS** (no PC required!) plus **slskd** LAN/Tailscale Soulseek server support.
  * Export straight to a **USB-C plugged Snowsky Echo Nano / microSD card** via Android Storage Access Framework or `/Music/EchoNano/`.
  * Seamless updates via **Obtainium**.
* **Switchable Download Backends**
  * **Parabolic / yt-dlp (No Torrenting / P2P):** Extracts FLAC, MP3, M4A, or Opus. Both the Linux AppImage and Android APK bundle **QuickJS** + `yt-dlp` JS challenge solvers so YouTube & YouTube Music links work out of the box.
  * **slskd + Nicotine+ (Soulseek):** Headless Soulseek search, lossless/free-slot ranking, and transfer monitoring via `slskd` REST API v0, plus a bundled **Nicotine+ Bridge plugin** on Linux.
* **MusicBrainz Tagging**
  * Structured Lucene WS/2 lookup (`release:"..." AND artist:"..."`), recording-based album fallback, artist/tracklist anti-mismatch protection, and Cover Art Archive artwork.
  * Linux also supports driving your installed **MusicBrainz Picard** via `picard -e`.
* **Snowsky Echo Nano Sanitizer & Sequential Exporter**
  * Strips prepended ID3v2 / trailing ID3v1 headers from FLAC files.
  * Strips metadata bloat (`MUSICBRAINZ_*`, comments, composer, etc.) and keeps clean core tags (`Title`, `Artist`, `Album`, `Track`, `Year`, `Genre`).
  * Fixes fractional track numbers (`01/12` → `1`) so album tracks play in proper order.
  * Converts embedded cover art to **baseline non-progressive JPEG** resized to `500×500` (configurable `300–650 px`).
  * Writes MP3 tags strictly as **ID3v2.3** and copies files sequentially in strict track order (`Artist/Album/01 Title.flac`).

---

## Download & Auto-Updates

### Android (via Obtainium — Recommended)

1. Install **[Obtainium](https://obtainium.imranr.dev/)** on your Android device.
2. Tap the **Get it on Obtainium** badge above — **or** add manually in Obtainium:
   * **App Source URL:** `https://github.com/ArgSliver/EchoDrop`
   * **APK filter regex (optional):** `EchoDrop-v.*\.apk`
   * **Version detection:** Standard GitHub Releases (`v*` tags)
3. Tap **Add** → **Install**. Whenever a new release tag is published on GitHub, Obtainium automatically notifies and updates EchoDrop in-place.

*(You can also download `EchoDrop-v<version>.apk` directly from the [GitHub Releases](https://github.com/ArgSliver/EchoDrop/releases/latest) page.)*

### Linux (AppImage with Automatic Updates)

Download `EchoDrop-*-x86_64.AppImage` from [GitHub Releases](https://github.com/ArgSliver/EchoDrop/releases/latest):

```bash
chmod +x EchoDrop-*-x86_64.AppImage

./EchoDrop-*-x86_64.AppImage                  # Auto-detect (GTK4 on GNOME if installed, else bundled Qt6)
./EchoDrop-*-x86_64.AppImage --ui qt6         # Force self-contained Qt6 UI
./EchoDrop-*-x86_64.AppImage --ui gtk4        # Force native GTK4 / Libadwaita UI
./EchoDrop-*-x86_64.AppImage --install-nicotine-plugin  # Install bundled Nicotine+ bridge plugin
```

> **Host Requirement (Linux AppImage):** Install `ffmpeg` (`sudo apt install ffmpeg`, `sudo pacman -S ffmpeg`, or `sudo dnf install ffmpeg`). Python 3.12, PySide6 Qt6, `yt-dlp`, `yt-dlp-ejs`, `QuickJS-ng`, `mutagen`, `Pillow`, and `requests` are all bundled.

**Auto-updating the Linux AppImage:** Every GitHub Release embeds `gh-releases-zsync` metadata inside the AppImage and publishes a matching `.AppImage.zsync` file:
* **Gear Lever** (Flathub): Add the AppImage in Gear Lever and enable updates — it pulls new GitHub Releases automatically.
* **AppImageUpdate CLI:** `appimageupdatetool EchoDrop-*-x86_64.AppImage`

---

## Build Locally From Source

### Linux Desktop (Python + GTK4 / Qt6)

**Install dependencies:**
```bash
# Ubuntu / Debian
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 python3-pyqt6 \
  python3-mutagen python3-pil python3-requests python3-pytest ffmpeg flac yt-dlp

# Arch Linux
sudo pacman -S python-gobject gtk4 libadwaita python-pyqt6 \
  python-mutagen python-pillow python-requests python-pytest ffmpeg flac yt-dlp

# Fedora
sudo dnf install python3-gobject gtk4 libadwaita python3-pyqt6 \
  python3-mutagen python3-pillow python3-requests python3-pytest ffmpeg flac yt-dlp
```

**Run or install locally:**
```bash
PYTHONPATH=. /usr/bin/python3 -m pytest -v         # Run Linux test suite
PYTHONPATH=. /usr/bin/python3 -m echodrop --ui gtk4
PYTHONPATH=. /usr/bin/python3 -m echodrop --ui qt6
./install.sh                                       # Install ~/.local/bin/echodrop + launchers + Nicotine+ plugin
```

**Build the Linux AppImage locally:**
```bash
sudo apt install squashfs-tools desktop-file-utils librsvg2-bin curl zsync
./scripts/build_appimage.sh
```

### Android APK (Kotlin + Jetpack Compose)

Requires **JDK 21** and the **Android SDK** (`compileSdk 35`):
```bash
cd android
./gradlew testReleaseUnitTest assembleRelease
# Output APK: android/app/build/outputs/apk/release/app-release.apk
```

To sign locally with your release keystore:
```bash
cd android
ECHODROP_VERSION="0.1.4" \
ANDROID_KEYSTORE_PATH="/path/to/echodrop-release.jks" \
ANDROID_KEYSTORE_PASSWORD="..." \
ANDROID_KEY_ALIAS="echodrop" \
ANDROID_KEY_PASSWORD="..." \
./gradlew assembleRelease
```

---

## Snowsky Echo Nano Tips

* Format your microSD card as **MBR (DOS) + FAT32** (or run **Settings → Format TF Card** twice inside the Echo Nano).
* Always **Safely Eject / Unmount** before unplugging.
* If the Echo Nano shows `File not found!` after copying new files: fully power off, remove the SD card, turn on without the card, open **File Browser**, insert the SD card, open **TF Card**, and confirm **Refresh Media Library**.
* Default folder layout is `{artist}/{album}/{track:02d} {title}` (customizable in Settings).

---

## License

GNU General Public License v3.0 or later ([LICENSE](LICENSE)).
