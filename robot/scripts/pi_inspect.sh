#!/usr/bin/env bash
# Read-only inspection of the Pi robot target. Run without sudo.
set +e

echo "===== [1] BOARD/OS ====="
cat /proc/device-tree/model; echo
cat /etc/os-release | grep -E "PRETTY_NAME|VERSION="
uname -a
echo "Revision: $(grep -i revision /proc/cpuinfo | sort -u)"

echo "===== [2] SERIAL LINKS ====="
ls -la /dev/serial* 2>/dev/null
echo "--- ttyS0/ttyAMA ---"
ls -la /dev/ttyS0 /dev/ttyAMA0 /dev/ttyAMA1 2>/dev/null

echo "===== [3] BOOT CONFIG (non-comment) ====="
for f in /boot/firmware/config.txt /boot/config.txt; do
  [ -f "$f" ] && { echo "### $f"; grep -v -E '^#|^$' "$f"; }
done
echo "--- cmdline.txt ---"
for f in /boot/firmware/cmdline.txt /boot/cmdline.txt; do
  [ -f "$f" ] && { echo "### $f"; cat "$f"; echo; }
done

echo "===== [4] DEVICE TREE ALIASES ====="
cat /proc/device-tree/aliases/serial* 2>/dev/null; echo
ls /proc/device-tree/aliases/ 2>/dev/null | grep -iE 'serial|i2c|spi|gpio|mmc'

echo "===== [5] I2C/SPI/GPIO ====="
ls -la /dev/i2c* 2>/dev/null
ls -la /dev/spidev* 2>/dev/null
command -v i2cdetect >/dev/null && i2cdetect -l 2>/dev/null
echo "--- GPIO chardev ---"
ls -la /dev/gpiochip* 2>/dev/null

echo "===== [6] KERNEL DMESG (read-only parts) ====="
dmesg 2>/dev/null | grep -iE 'uart|serial|ttyS0|ttyAMA' | tail -15
dmesg 2>/dev/null | grep -iE 'usb|cp210|ch34x|ftdi|cdc_acm' | tail -15

echo "===== [7] GETTY / SERIAL CONSUMERS ====="
ps aux | grep -E 'getty|minicom|picocom|python.*serial|pigpiod' | grep -v grep

echo "===== [8] CAMERA (userspace) ====="
ls -la /dev/media* /dev/video* 2>/dev/null | head -25
command -v media-ctl >/dev/null && { echo "--- media-ctl ---"; media-ctl -p 2>/dev/null | head -30; }
command -v v4l2-ctl >/dev/null && { echo "--- v4l2 ---"; v4l2-ctl --list-devices 2>/dev/null; }

echo "===== [9] PYTHON / PACKAGES ====="
python3 --version
python3 -m pip --version 2>&1
python3 -m pip list 2>/dev/null | grep -iE 'picamera|opencv|numpy|pyserial|torch|transformers|ollama|fastapi|uvicorn|gpio|adafruit|flask'
command -v pip3 && command -v pip3 >/dev/null

echo "===== [10] OLLAMA ====="
command -v ollama && ollama --version 2>&1
ollama list 2>/dev/null
curl -s --max-time 5 http://localhost:11434/api/version 2>/dev/null || echo "no ollama on localhost:11434"

echo "===== [11] DISPLAY / DRM ====="
for f in /sys/class/drm/card*-*/status; do
  [ -e "$f" ] && echo "$f = $(cat "$f")"
done
command -v xrandr >/dev/null && { DISPLAY=:0 xrandr 2>/dev/null | head -15; }

echo "===== [12] RESOURCES / DISK ====="
free -h
df -h / | tail -1
echo "load: $(cat /proc/loadavg)"

echo "===== [13] RUNNING SERVICES (robot-ish) ====="
systemctl list-units --type=service --state=running --no-pager 2>/dev/null | grep -iE 'robot|ros|pie|auto' || echo "(none)"

echo "===== [14] PATHS USED BY TOOLS ====="
for t in git esptool platformio arduino-cli python3 ffmpeg opencv_version; do
  p=$(command -v "$t" 2>/dev/null) && echo "$t -> $p" || echo "$t -> MISSING"
done

echo "===== [15] BLUETOOTH STATE ====="
hciconfig -a 2>/dev/null | grep -E 'hci|State' | head -4

echo "===== DONE ====="