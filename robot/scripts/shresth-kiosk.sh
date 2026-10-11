#!/bin/bash
export DISPLAY=${DISPLAY:-:0}
export WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-wayland-0}
export XDG_RUNTIME_DIR=/run/user/1000
export HOME=/home/krptech
cd /home/krptech/piebot
if [ -d venv ]; then source venv/bin/activate; fi
python3 /home/krptech/piebot/scripts/shresth-start-full.py 2>&1 | tee /tmp/shresth-boot.log

