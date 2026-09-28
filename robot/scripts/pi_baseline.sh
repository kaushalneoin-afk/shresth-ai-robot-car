#!/usr/bin/env bash
# pie_baseline.sh — capture hardware truth from the Pi for HARDWARE_BASELINE.md.
# Run on the Pi itself (or via scripts/sshpi.py). Every line is a fact;
# update docs/HARDWARE_BASELINE.md from its output. Never guess.

set -u

echo "== identity =="
cat /proc/device-tree/model 2>/dev/null; echo
hostname
uname -m

echo "== serial UARTs =="
ls -l /dev/serial* 2>/dev/null || echo "no serial adapters"
ls -l /dev/ttyS0 /dev/ttyAMA0 2>/dev/null || true

echo "== usb =="
lsusb

echo "== gpio =="
ls /dev/gpiochip* 2>/dev/null || echo "no gpiochip"

echo "== i2c =="
ls /dev/i2c* 2>/dev/null || echo "no i2c"

echo "== power =="
ls /sys/class/power_supply 2>/dev/null || echo "no power supply nodes"

echo "== audio =="
aplay -l 2>/dev/null | head -8 || echo "no aplay"

echo "== display =="
for f in /sys/class/drm/card*/card*-HDMI-A-1/status; do
  [ -r "$f" ] && printf "%s: " "$(basename "$(dirname "$f")")" && cat "$f"
done

echo "== camera =="
ls /sys/bus/i2c/devices/*/name 2>/dev/null | grep -i -E 'ov5647|imx|camera' || echo "no camera chip on i2c"
ls /dev/video* 2>/dev/null || echo "no /dev/video*"

echo "== input =="
ls /dev/input/ 2>/dev/null || true

echo "== cpu =="
grep -m1 "Model name\|model name" /proc/cpuinfo 2>/dev/null || true
cat /proc/device-tree/model 2>/dev/null; echo

echo "== done =="