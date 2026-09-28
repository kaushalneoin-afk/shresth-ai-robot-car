"""Camera perception scaffolding.

Real capture (via picamera2/libcamera) is part of the hardware-test phase;
the interface already returns well-labelled frames so downstream vision code
can be developed against the simulation backend today.
"""

from __future__ import annotations

from app.hardware.base import Camera


class CameraPerception:
    def __init__(self, camera: Camera) -> None:
        self.camera = camera

    def grab(self) -> dict:
        frame = self.camera.grab()
        frame.setdefault("perception", "camera")
        return frame

    def close(self) -> None:
        self.camera.close()
