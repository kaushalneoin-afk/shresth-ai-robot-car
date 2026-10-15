"""Host audio: ALSA device discovery shared by the status UI and the voice layer.

Kept dependency-free (stdlib only) so anything can import it without dragging
in the hardware factory. This package can hear and speak; it cannot move a
motor, and nothing here is on the safety path.
"""

from app.audio.devices import AlsaDevice, capture_devices, playback_devices

__all__ = ["AlsaDevice", "capture_devices", "playback_devices"]
