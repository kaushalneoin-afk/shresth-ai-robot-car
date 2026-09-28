#!/usr/bin/env bash
# Read-only inspection requiring sudo. Run with --sudo.
set +e

echo "===== [A] DMESG FULL FILTER (uart/usb/camera) ====="
dmesg 2>/dev/null | grep -iE 'uvcvideo|unicam|camera|csi|cp210|ch34x|ftdi|cdc_acm|ttyS0|ttyAMA|registering.*serial|credir|brcmf' | tail -40

echo "===== [B] KERNEL MODULES (camera/usb/gpio) ====="
cat /proc/modules | grep -iE 'unicam|bcm2835|uvc|videobuf|libcamera' 

echo "===== [C] MEDIA DEVICE NODES (root view) ====="
command -v v4l2-ctl >/dev/null && v4l2-ctl --list-devices
command -v media-ctl >/dev/null && media-ctl -p | head -40

echo "===== [D] USB TREE DETAIL ====="
lsusb -t
for d in /sys/bus/usb/devices/*/idVendor; do
  [ -e "$d" ] && { v=$(cat "$d"); p=$(cat "${d%idVendor}idProduct"); n=$(cat "${d%idVendor}product" 2>/dev/null); echo "$v:$p ${n}"; }
done

echo "===== [E] SERIAL ACCESS TEST ====="
(timeout 3 cat /dev/ttyS0 >/dev/null 2>&1 && echo "ttyS0 readable") || echo "ttyS0 not readable without listeners"
ls -la /dev/ttyS0 /dev/serial0 /dev/serial1 2>/dev/null

echo "===== [F] LOGIND / USER GROUPS ====="
getent group dialout video gpio i2c spi | grep -E 'dialout|video|gpio|i2c|spi'
groups krptech

echo "===== [G] RTC / POWER ====="
cat /sys/class/power_supply/*/type 2>/dev/null
ls /sys/class/power_supply/ 2>/dev/null

echo "===== [H] FIRMWARE CMDLINE CONSOLE ====="
cat /proc/cmdline; echo

echo "===== [I] NVIDIA GPU? NO — GPU-MEM ====="
cat /proc/meminfo | grep -E 'MemTotal|MemFree'

echo "===== DONE ====="