#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${HOME}/.local/share/echodrop/venv"
BIN_DIR="${HOME}/.local/bin"
APPS_DIR="${HOME}/.local/share/applications"
ICONS_DIR="${HOME}/.local/share/icons/hicolor/scalable/apps"
NICOTINE_PLUGINS_DIR="${HOME}/.local/share/nicotine/plugins/echodrop_bridge"

echo "==> Installing EchoDrop from ${SCRIPT_DIR}..."
mkdir -p "${BIN_DIR}" "${APPS_DIR}" "${ICONS_DIR}"

PYTHON_BIN="${PYTHON_BIN:-/usr/bin/python3}"
if [ ! -x "${PYTHON_BIN}" ]; then
  PYTHON_BIN="$(command -v python3)"
fi

# Use --system-site-packages so system GTK4 (PyGObject) and/or PyQt6 packages are visible inside venv
"${PYTHON_BIN}" -m venv --system-site-packages "${VENV_DIR}"
"${VENV_DIR}/bin/pip" install --upgrade pip >/dev/null
"${VENV_DIR}/bin/pip" install -e "${SCRIPT_DIR}"

ln -sf "${VENV_DIR}/bin/echodrop" "${BIN_DIR}/echodrop"

# Install desktop launchers (both GTK4 and Qt6 choices) + icon
cp "${SCRIPT_DIR}/packaging/echodrop-gtk4.desktop" "${APPS_DIR}/echodrop-gtk4.desktop"
cp "${SCRIPT_DIR}/packaging/echodrop-qt6.desktop" "${APPS_DIR}/echodrop-qt6.desktop"
cp "${SCRIPT_DIR}/packaging/echodrop.svg" "${ICONS_DIR}/echodrop.svg"

# Install Nicotine+ bridge plugin
mkdir -p "${NICOTINE_PLUGINS_DIR}"
cp "${SCRIPT_DIR}/nicotine_plugin/echodrop_bridge/PLUGININFO" "${NICOTINE_PLUGINS_DIR}/PLUGININFO"
cp "${SCRIPT_DIR}/nicotine_plugin/echodrop_bridge/__init__.py" "${NICOTINE_PLUGINS_DIR}/__init__.py"

echo ""
echo "EchoDrop installed!"
echo "  Run GTK4 UI : echodrop --ui gtk4"
echo "  Run Qt6 UI  : echodrop --ui qt6"
echo "  Auto-detect : echodrop"
echo "  Nicotine+ plugin installed to: ${NICOTINE_PLUGINS_DIR}"
echo "  (Enable 'EchoDrop Bridge' in Nicotine+ → Preferences → Plugins)"
