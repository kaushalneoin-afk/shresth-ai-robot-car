#!/bin/bash
# SHRESTH AI Boot Splash Script
#
# Displays the SHRESTH AI logo on a pure black background during early boot,
# before the main application UI appears. Replaces the normal Raspberry Pi
# desktop experience.
#
# This script is executed by shresth-core.service before the main application
# starts. It runs on the Linux framebuffer (no desktop environment required).

set -u

export HOME="${HOME:-/home/krptech}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/1000}"
export PYTHONPATH="/home/krptech/piebot${PYTHONPATH:+:$PYTHONPATH}"

cd /home/krptech/piebot || exit 1

# Activate virtual environment if present
[ -d venv ] && . venv/bin/activate

# Show the boot splash using Python
exec python3 -m app.boot.splash \
    --logo /home/krptech/piebot/robot/assets/branding/shresth_logo.png \
    --display 3 \
    --wait-for-ui \
    --ui-timeout 30
