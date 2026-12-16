#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
VERSION="${APPIMAGE_VERSION:-0.1.8}"
VERSION="${VERSION#v}"
ARCH="x86_64"

BUILD_DIR="${ROOT_DIR}/build_appimage"
APPDIR="${BUILD_DIR}/EchoDrop.AppDir"
DIST_DIR="${ROOT_DIR}/dist"
CACHE_DIR="${BUILD_DIR}/downloads"
OUTPUT_APPIMAGE="${DIST_DIR}/EchoDrop-${VERSION}-${ARCH}.AppImage"

PYTHON_STANDALONE_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20261211/cpython-3.12.16%2B20261211-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
QJS_URL="https://github.com/quickjs-ng/quickjs/releases/download/v0.18.0/qjs-linux-x86_64"
APPIMAGETOOL_URL="https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage"

mkdir -p "${BUILD_DIR}" "${DIST_DIR}" "${CACHE_DIR}"
rm -rf "${APPDIR}"
mkdir -p "${APPDIR}/usr/bin" "${APPDIR}/usr/share/echodrop" "${APPDIR}/usr/share/applications" "${APPDIR}/usr/share/icons/hicolor/256x256/apps" "${APPDIR}/usr/share/icons/hicolor/scalable/apps"

echo "==> [1/6] Downloading portable Python 3.12 runtime & static QuickJS-ng (for yt-dlp YouTube JS challenges)..."
PYTHON_TAR="${CACHE_DIR}/python-standalone.tar.gz"
if [ ! -f "${PYTHON_TAR}" ]; then
  curl -fL --retry 3 -o "${PYTHON_TAR}" "${PYTHON_STANDALONE_URL}"
fi
tar -xzf "${PYTHON_TAR}" -C "${APPDIR}/usr"

QJS_BIN="${CACHE_DIR}/qjs-linux-x86_64"
if [ ! -f "${QJS_BIN}" ]; then
  curl -fL --retry 3 -o "${QJS_BIN}" "${QJS_URL}"
fi
cp "${QJS_BIN}" "${APPDIR}/usr/bin/qjs"
chmod +x "${APPDIR}/usr/bin/qjs"

PYBIN="${APPDIR}/usr/python/bin/python3"
echo "    Bundled Python: $("${PYBIN}" --version)"
echo "    Bundled QuickJS-ng: $("${APPDIR}/usr/bin/qjs" --version)"

echo "==> [2/6] Installing Qt6 (PySide6-Essentials), yt-dlp[default], mutagen, Pillow, requests, and EchoDrop..."
"${PYBIN}" -m pip install --no-cache-dir --upgrade pip >/dev/null
"${PYBIN}" -m pip install --no-cache-dir \
  "PySide6-Essentials>=6.7.0,<6.11" \
  "mutagen>=1.47.0" \
  "Pillow>=10.0.0" \
  "requests>=2.31.0" \
  "yt-dlp[default]>=2025.1.0"
"${PYBIN}" -m pip install --no-cache-dir --no-deps "${ROOT_DIR}"

echo "==> [3/6] Staging pure-Python deps & Nicotine+ plugin for GTK4 host-bridge mode..."
mkdir -p "${APPDIR}/usr/share/echodrop/src" "${APPDIR}/usr/share/echodrop/puredeps"
cp -r "${ROOT_DIR}/echodrop" "${APPDIR}/usr/share/echodrop/src/"
cp -r "${ROOT_DIR}/nicotine_plugin" "${APPDIR}/usr/share/echodrop/"
"${PYBIN}" -m pip install --no-cache-dir --target "${APPDIR}/usr/share/echodrop/puredeps" \
  "mutagen>=1.47.0" "requests>=2.31.0"

echo "==> [4/6] Rewriting portable script shebangs & trimming caches..."
for script in "${APPDIR}/usr/python/bin/"*; do
  if [ -f "${script}" ] && head -n 1 "${script}" 2>/dev/null | grep -q "^#!.*python"; then
    sed -i '1s|^#!.*python.*|#!/usr/bin/env python3|' "${script}"
  fi
done
rm -rf \
  "${APPDIR}/usr/python/lib/python3.12/test" \
  "${APPDIR}/usr/python/lib/python3.12/idlelib" \
  "${APPDIR}/usr/python/lib/python3.12/tkinter" \
  "${APPDIR}/usr/python/lib/python3.12/ensurepip" \
  "${APPDIR}/usr/python/lib/python3.12/site-packages/pip" \
  "${APPDIR}/usr/python/lib/python3.12/site-packages/pip-"*.dist-info \
  "${APPDIR}/usr/python/include"
find "${APPDIR}/usr" -type d -name "__pycache__" -prune -exec rm -rf {} + 2>/dev/null || true

echo "==> [5/6] Creating desktop metadata, icons, and smart AppRun..."
cp "${ROOT_DIR}/packaging/echodrop.svg" "${APPDIR}/echodrop.svg"
cp "${ROOT_DIR}/packaging/echodrop.svg" "${APPDIR}/usr/share/icons/hicolor/scalable/apps/echodrop.svg"
rsvg-convert -w 256 -h 256 "${ROOT_DIR}/packaging/echodrop.svg" -o "${APPDIR}/echodrop.png"
cp "${APPDIR}/echodrop.png" "${APPDIR}/usr/share/icons/hicolor/256x256/apps/echodrop.png"
ln -sf "echodrop.png" "${APPDIR}/.DirIcon"

cat > "${APPDIR}/echodrop.desktop" <<'EOF'
[Desktop Entry]
Name=EchoDrop
Comment=Pull music via Parabolic/yt-dlp or slskd+Nicotine+, tag with MusicBrainz, sanitize for Snowsky Echo Nano
Exec=AppRun
Icon=echodrop
Terminal=false
Type=Application
Categories=AudioVideo;Audio;Music;
Keywords=music;soulseek;slskd;nicotine;parabolic;yt-dlp;musicbrainz;picard;snowsky;echo;
EOF
cp "${APPDIR}/echodrop.desktop" "${APPDIR}/usr/share/applications/echodrop.desktop"

cat > "${APPDIR}/AppRun" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail

HERE="$(dirname "$(readlink -f "$0")")"
export ECHODROP_APPDIR="${HERE}"
export PATH="${HERE}/usr/bin:${HERE}/usr/python/bin:${PATH}"

# Determine requested UI toolkit from CLI args or saved config
UI_REQ=""
prev=""
for arg in "$@"; do
  if [ "${prev}" = "--ui" ]; then
    UI_REQ="${arg}"
    break
  fi
  case "${arg}" in
    --ui=*)
      UI_REQ="${arg#--ui=}"
      break
      ;;
  esac
  prev="${arg}"
done

if [ -z "${UI_REQ}" ]; then
  CFG_FILE="${XDG_CONFIG_HOME:-$HOME/.config}/echodrop/config.json"
  if [ -f "${CFG_FILE}" ]; then
    UI_REQ="$("${HERE}/usr/python/bin/python3" -c '
import json, sys
try:
    print(json.load(open(sys.argv[1])).get("ui_toolkit", "auto"))
except Exception:
    print("auto")
' "${CFG_FILE}" 2>/dev/null || echo "auto")"
  else
    UI_REQ="auto"
  fi
fi

want_gtk4=0
if [ "${UI_REQ}" = "gtk4" ]; then
  want_gtk4=1
elif [ "${UI_REQ}" = "auto" ]; then
  desktop_lc="$(echo "${XDG_CURRENT_DESKTOP:-}" | tr '[:upper:]' '[:lower:]')"
  case "${desktop_lc}" in
    *kde*|*plasma*|*lxqt*) want_gtk4=0 ;;
    *gnome*|*cinnamon*|*pantheon*|*budgie*|*cosmic*|*xfce*) want_gtk4=1 ;;
    *) want_gtk4=0 ;;
  esac
fi

# For GTK4 mode, use host /usr/bin/python3 (system GTK4/Libadwaita) + AppImage's bundled pure-Python deps
if [ "${want_gtk4}" = "1" ] && [ -x "/usr/bin/python3" ]; then
  if /usr/bin/python3 -c "import gi, PIL; gi.require_version('Gtk', '4.0'); from gi.repository import Gtk" >/dev/null 2>&1; then
    export PYTHONPATH="${HERE}/usr/share/echodrop/src:${HERE}/usr/share/echodrop/puredeps${PYTHONPATH:+:${PYTHONPATH}}"
    exec /usr/bin/python3 -m echodrop "$@"
  fi
fi

# Default / Qt6 mode: 100% self-contained bundled Python 3.12 + PySide6 + yt-dlp + mutagen + Pillow
export PYTHONNOUSERSITE=1
export QT_AUTO_SCREEN_SCALE_FACTOR=1
exec "${HERE}/usr/python/bin/python3" -I -m echodrop "$@"
EOF
chmod +x "${APPDIR}/AppRun"

echo "==> [6/6] Packaging ${OUTPUT_APPIMAGE} with appimagetool..."
APPIMAGETOOL="${CACHE_DIR}/appimagetool-x86_64.AppImage"
if [ ! -f "${APPIMAGETOOL}" ]; then
  curl -fL --retry 3 -o "${APPIMAGETOOL}" "${APPIMAGETOOL_URL}"
  chmod +x "${APPIMAGETOOL}"
fi

UPDATE_ARGS=()
if [ -n "${APPIMAGE_UPDATE_INFO:-}" ]; then
  UPDATE_ARGS=(-u "${APPIMAGE_UPDATE_INFO}")
elif [ -n "${GITHUB_REPOSITORY:-}" ]; then
  GH_OWNER="${GITHUB_REPOSITORY%%/*}"
  GH_REPO="${GITHUB_REPOSITORY#*/}"
  UPDATE_ARGS=(-u "gh-releases-zsync|${GH_OWNER}|${GH_REPO}|latest|EchoDrop-*${ARCH}.AppImage.zsync")
fi

if [ "${#UPDATE_ARGS[@]}" -gt 0 ]; then
  echo "    Embedding AppImage auto-update info: ${UPDATE_ARGS[1]}"
fi

# Run from DIST_DIR so appimagetool writes the companion .zsync file alongside the AppImage
(
  cd "${DIST_DIR}"
  ARCH="${ARCH}" "${APPIMAGETOOL}" --appimage-extract-and-run --no-appstream "${UPDATE_ARGS[@]}" "${APPDIR}" "${OUTPUT_APPIMAGE}"
)
chmod +x "${OUTPUT_APPIMAGE}"

(
  cd "${DIST_DIR}"
  sha256sum "$(basename "${OUTPUT_APPIMAGE}")" > SHA256SUMS.txt
)

echo ""
echo "Built AppImage successfully:"
ls -lh "${DIST_DIR}"/EchoDrop-"${VERSION}"-"${ARCH}".AppImage* "${DIST_DIR}/SHA256SUMS.txt"
