#!/usr/bin/env bash
# One-time Pi provisioning for PieBot (Debian 13 / Raspberry Pi OS trixie).
# Run on the Pi as the robot user (sudo prompt will appear).
# Re-runnable and conservative: only installs what is marked optional per phase.
set -euo pipefail

echo "== PieBot Pi provisioning =="
echo "Host: $(hostname) | $(python3 --version)"

# 1. System packages
sudo apt-get update -y
sudo apt-get install -y python3-venv python3-pip git ffmpeg curl \
  python3-picamera2 python3-libcamera libcamera-tools \
  i2c-tools raspi-gpio bluez

# 2. Python venv for the app (kept separate from system packages)
mkdir -p ~/piebot-venv
python3 -m venv ~/piebot-venv
~/piebot-venv/bin/pip install --upgrade pip
~/piebot-venv/bin/pip install -r "$(dirname "$0")/../requirements-dev.txt"

# 3. ESP32 toolchain (optional; needed for flashing the ESP32)
sudo apt-get install -y esptool || echo "esptool install failed (can be installed via pip: pip install esptool)"

echo "== Done. Next steps:"
echo "   1) raspi-config: disable serial console (needed to free /dev/ttyS0 for the ESP32)"
echo "   2) attach ESP32 over UART and camera/audio devices, then re-run"
echo "      scripts/pi_check.sh to re-verify hardware."
echo "   3) install the app: git clone ... && run tests (docs/ROADMAP.md phase 2)"