#!/usr/bin/env python3
"""Simple boot manager script for SHRESTH AI appliance boot."""

from app.boot import BootManager
from app.branding import ROBOT_NAME, ROBOT_TAGLINE

if __name__ == "__main__":
    print(f"Starting {ROBOT_NAME} - {ROBOT_TAGLINE}")
    boot = BootManager()
    boot.start()
    boot.check_safety(esp32_ok=True, watchdog_ok=True, motors_stopped=True, estop_ok=True)
    boot.check_hardware(sensors_ok=True, cameras_ok=True, audio_ok=True)
    boot.system_ready(ui_visible=True)
    print("Boot manager complete")
