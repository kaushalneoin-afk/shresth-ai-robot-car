#!/bin/bash
# SHRESTH AI appliance screen (the boot UI + face on the 7" panel).
#
# This process is a DISPLAY ONLY. It never opens /dev/ttyACM0 and never touches
# GPIO: it reads the robot service over its status socket and can send halt
# requests back. If the robot service is not answering, the screen says so -
# there is no local fallback that could paint a green checkmark.
set -u

export HOME="${HOME:-/home/krptech}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/1000}"
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"
export PYTHONPATH="/home/krptech/piebot${PYTHONPATH:+:$PYTHONPATH}"

cd /home/krptech/piebot || exit 1
[ -d venv ] && . venv/bin/activate

exec python3 /home/krptech/piebot/scripts/shresth-start-full.py \
    --socket "${XDG_RUNTIME_DIR}/shresth-status.sock"
