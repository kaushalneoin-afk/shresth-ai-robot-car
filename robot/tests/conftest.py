"""Isolation every test needs, whether or not it asks for it.

The running robot serves its status feed on `$XDG_RUNTIME_DIR/shresth-status
.sock`, and on the Pi that is `/run/user/1000` - the same directory an SSH
pytest session sees. Measured on the bench: running the suite as `krptech`
started a test runtime that unlinked the live appliance's socket, so the
touchscreen went blind and was pointed at a test process. Every runtime is
therefore pinned to a per-test path here.

`ROBOT_MODE`, the state dir and the UART port are pinned for the same class of
reason. A test must never be able to open `/dev/ttyACM0`: the ESP32 resets on
port open, so a stray test would brake a running robot. And the appliance keeps
its mission memory in the repo's `state/` directory, which on the Pi is the
live robot's - a test must not write there either.
"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolated_appliance(tmp_path: object, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PIEBOT_STATUS_SOCKET", f"{tmp_path}/test-status.sock")
    monkeypatch.setenv("ROBOT_STATE_DIR", f"{tmp_path}/state")
    monkeypatch.setenv("ROBOT_MODE", "dev")
    monkeypatch.delenv("PIEBOT_UART_PORT", raising=False)
