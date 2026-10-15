"""ALSA device discovery: the parser that decides whether a mic "exists".

Pinned because a wrong parse costs a working microphone: the first version
returned fragments of `arecord -l` lines instead of names, and the probe ran
without `-D`, so the Pi's default (silent) device made the live microphone
report as broken.
"""

from __future__ import annotations

import subprocess

import pytest

from app.audio.devices import capture_devices, playback_devices

CAPTURE = (
    "**** List of CAPTURE Hardware Devices ****\n"
    "card 3: Device [USB PnP Sound Device], device 0: USB Audio [USB Audio]\n"
    "  Subdevices: 1/1\n"
    "  Subdevice #0: subdevice #0\n"
    "card 4: CAMERA [USB2.0 PC CAMERA], device 0: USB Audio [USB Audio]\n"
    "  Subdevices: 1/1\n"
)
PLAYBACK = (
    "**** List of PLAYBACK Hardware Devices ****\n"
    "card 0: vc4hdmi0 [vc4-hdmi-0], device 0: MAI PCM i2s-hifi-0 "
    "[MAI PCM i2s-hifi-0]\n"
    "  Subdevices: 1/1\n"
    "card 2: Headphones [bcm2835 Headphones], device 0: bcm2835 Headphones "
    "[bcm2835 Headphones]\n"
)


def _fake_run(payloads: dict[str, str]):
    def run(command, *args, **kwargs):
        text = payloads.get(command[0], "")
        return subprocess.CompletedProcess(command, 0, stdout=text, stderr="")

    return run


def test_capture_names_and_specs(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.audio.devices as devices_mod

    monkeypatch.setattr(devices_mod.subprocess, "run", _fake_run({"arecord": CAPTURE}))
    devices = capture_devices()
    assert [d.name for d in devices] == ["USB PnP Sound Device", "USB2.0 PC CAMERA"]
    assert [d.spec for d in devices] == ["plughw:3,0", "plughw:4,0"]


def test_playback_names_and_specs(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.audio.devices as devices_mod

    monkeypatch.setattr(devices_mod.subprocess, "run", _fake_run({"aplay": PLAYBACK}))
    assert [d.spec for d in playback_devices()] == ["plughw:0,0", "plughw:2,0"]


def test_no_devices_is_an_empty_list_not_a_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.audio.devices as devices_mod

    monkeypatch.setattr(devices_mod.subprocess, "run", _fake_run({}))
    assert capture_devices() == []


def test_missing_tool_is_reported_as_no_devices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.audio.devices as devices_mod

    def raise_oserror(*_args, **_kwargs):
        raise OSError("arecord not installed")

    monkeypatch.setattr(devices_mod.subprocess, "run", raise_oserror)
    assert capture_devices() == []
