"""ALSA device discovery (`arecord -l` / `aplay -l`).

Two consumers need exactly this and must not disagree about it: the appliance
screen (which has to say honestly whether a microphone exists) and the voice
pipeline (which has to open the right one).

The `spec` field matters more than the name. The Pi's ALSA *default* device is
not the wired microphone, so recording without `-D <spec>` returns a couple of
hundred bytes and makes a working microphone look dead.
"""

from __future__ import annotations

import logging
import re
import subprocess
from typing import NamedTuple

logger = logging.getLogger("robot.audio")

__all__ = ["AlsaDevice", "capture_devices", "playback_devices"]


class AlsaDevice(NamedTuple):
    name: str
    spec: str


_ALSA_DEVICE = re.compile(r"^card (\d+): \S+ \[(.*?)\], device (\d+):")


def capture_devices(timeout_s: float = 5.0) -> list[AlsaDevice]:
    return _devices("arecord", timeout_s)


def playback_devices(timeout_s: float = 5.0) -> list[AlsaDevice]:
    return _devices("aplay", timeout_s)


def _devices(tool: str, timeout_s: float) -> list[AlsaDevice]:
    try:
        out = subprocess.run([tool, "-l"], capture_output=True, text=True,
                             timeout=timeout_s)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.debug("%s -l failed: %s", tool, exc)
        return []
    devices: list[AlsaDevice] = []
    for line in (out.stdout or "").splitlines():
        match = _ALSA_DEVICE.match(line)
        if not match:
            continue
        card, name, device = match.group(1), match.group(2), match.group(3)
        devices.append(AlsaDevice(name=name.strip(), spec=f"plughw:{card},{device}"))
    return devices
