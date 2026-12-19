"""Real hardware backends for the Pi's real-perception modes.

All classes in this package are constructed ONLY by the hardware factory, from
`hardware-test` (everything real) or `vision-only` (camera and audio real, no
ESP32 link). Every module and class here raises `HardwareUnavailableError` on
any host that is not a Linux Pi with the expected devices. None of this code has
been exercised against real hardware yet; the entire package is marked
UNVERIFIED until the hardware-test phase runs on the Pi with devices attached.

Note on wiring: the ESP32 is the ONLY device connected to motors (via 2x BTS7960)
and HC-SR04 ultrasonics. The Pi speaks UART to the ESP32 — it has no direct
GPIO to the BTS7960 control lines or ultrasonic echo lines. See docs/ESP32_PROTOCOL.md.
"""

from __future__ import annotations

from app.diagnostics.health import is_linux
from app.hardware.base import HardwareUnavailableError


def require_hardware_host(what: str) -> None:
    """Guard: real backends only on Linux. Windows dev host cannot touch pins."""
    if not is_linux():
        raise HardwareUnavailableError(
            f"{what} requires a Linux host (Raspberry Pi). This host is "
            f"non-Linux; use `dev` / `simulation` mode."
        )


def check_device(device_path: str, what: str) -> None:
    from pathlib import Path

    if not Path(device_path).exists():
        raise HardwareUnavailableError(
            f"{what}: device {device_path!r} not present. Is the ESP32 connected?"
        )
