#!/usr/bin/env bash
# SHRESTH AI (PieBot) — Clean Linux Uninstaller
set -Eeuo pipefail

if [ "${EUID:-$(id -u)}" -eq 0 ]; then
  INSTALL_DIR="/opt/shresth-ai"
  BIN_DIR="/usr/local/bin"
else
  INSTALL_DIR="${HOME}/.local/share/shresth-ai"
  BIN_DIR="${HOME}/.local/bin"
fi

if [ "${EUID:-$(id -u)}" -eq 0 ] && command -v systemctl >/dev/null 2>&1; then
  for svc in shresth-core.service shresth-robot.service shresth-kiosk.service shresth-vision.service shresth-boot-splash.service; do
    if systemctl list-unit-files | grep -q "^${svc}"; then
      systemctl disable --now "$svc" 2>/dev/null || true
      rm -f "/etc/systemd/system/${svc}"
    fi
  done
  systemctl daemon-reload 2>/dev/null || true
fi

rm -f "$BIN_DIR/shresth" "$BIN_DIR/piebot"
rm -rf "$INSTALL_DIR"
printf "\033[1;32m[shresth-ai]\033[0m Uninstalled cleanly.\n"
