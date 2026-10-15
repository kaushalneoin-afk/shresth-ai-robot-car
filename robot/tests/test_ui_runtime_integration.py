"""Runtime integration: the status board is live, and the UI can only halt.

Three properties the appliance screen depends on:
- each refresh publishes real (or explicitly simulated) values,
- a blind sonar flank reaches the screen as `degraded`, never as a pass,
- a touchscreen halt request takes effect through the deterministic path even
  while the robot has not reached READY, and no other UI request can move it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config.environment import EnvironmentConfig
from app.core.modes import RobotMode
from app.core.state import RobotState
from app.main import RobotRuntime
from app.safety.models import GateState


@pytest.fixture
def runtime(tmp_path: Path) -> RobotRuntime:
    env = EnvironmentConfig(state_dir=tmp_path / "state")
    runtime = RobotRuntime(env=env, mode=RobotMode.SIMULATION)
    # The board is asserted to show `armed`, so this fixture needs an armed
    # gate. Ask for it explicitly: a bench that has declared its drive system
    # not ready (`motion_ready: false` in its deployed config) boots disarmed,
    # and this test would then fail for reasons that have nothing to do with
    # the screen.
    runtime.config.motion_ready = True
    runtime.start()
    yield runtime
    runtime.shutdown(clean=True, reason="test teardown")


def _publish(runtime: RobotRuntime) -> dict:
    """One deterministic refresh: sample health, then push it to the board.

    The runtime gates its own refresh on wall-clock time, which unit tests do
    not have; calling the feed directly tests the mapping, not the scheduling.

    Ticks first, because the heartbeat watchdog now arms on the ESP32's first
    answer. A board published by a runtime that has never spoken to the link
    would report "watchdog not armed", which is true but is not the state these
    tests are about.
    """
    for _ in range(12):
        runtime.tick(0.05)
    runtime.health.sample()
    runtime.status_feed.refresh()
    return runtime.status.snapshot()


class TestStatusBoardIsLive:
    def test_refresh_publishes_runtime_state(self, runtime: RobotRuntime) -> None:
        snapshot = _publish(runtime)
        assert snapshot["mode"] == "simulation"
        assert snapshot["simulated"] is True
        assert snapshot["robot_state"] == "ready"
        assert snapshot["gate_state"] == GateState.ARMED.value
        assert snapshot["components"]["Sensors"]["status"] == "simulated"
        assert snapshot["metrics"]["battery_mv"]
        # Battery protection is bypassed on this bench by the operator's explicit
        # decision, so honest reporting must show it as degraded, never as a pass.
        safety = snapshot["components"]["Safety"]
        assert safety["status"] == "degraded"
        assert "BYPASSED" in safety["detail"]

    def test_watchdog_armed_state_reaches_the_screen(
        self, runtime: RobotRuntime
    ) -> None:
        assert _publish(runtime)["metrics"]["watchdog_armed"] is True

    def test_tick_updates_the_board(self, runtime: RobotRuntime) -> None:
        """The loop, not just the helper, must keep the screen current."""
        runtime.config.ui.snapshot_interval_s = 0.0  # same object the feed reads
        for _ in range(60):
            runtime.tick(0.05)
        snapshot = runtime.status.snapshot()
        assert snapshot["components"]["Sensors"]["status"] == "simulated"
        assert snapshot["metrics"]["sonar_cm"]["front_center"] is not None

    def test_blind_sonar_flank_shows_as_degraded(self, runtime: RobotRuntime) -> None:
        backend = runtime.hardware.ultrasonic
        original = backend.scan

        def blind():
            scan = original()
            scan.samples["front_left"].distance_cm = None
            return scan

        backend.scan = blind  # type: ignore[method-assign]
        snapshot = _publish(runtime)
        assert snapshot["components"]["Sensors"]["status"] == "degraded"
        assert "front_left" in snapshot["components"]["Sensors"]["detail"]
        assert snapshot["components"]["Sensors"]["simulated"] is True

    def test_failed_scan_shows_as_fail_with_the_reason(self, runtime: RobotRuntime) -> None:
        def explode():
            raise RuntimeError("sonar bus went silent")

        runtime.hardware.ultrasonic.scan = explode  # type: ignore[method-assign]
        snapshot = _publish(runtime)
        result = snapshot["components"]["Sensors"]
        assert result["status"] == "fail"
        assert "sonar bus went silent" in result["detail"]


class TestUiCommandsAreHaltOnly:
    def test_touchscreen_estop_latches_without_a_command_path(
        self, runtime: RobotRuntime
    ) -> None:
        runtime.tick(0.05)
        runtime.status.push_command({"cmd": "estop", "source": "ui"})
        runtime._handle_ui_commands()
        assert runtime.state.state is RobotState.ESTOP
        assert runtime.registry.motors.gate_state() is GateState.ESTOP
        assert "E-STOP" in runtime.last_ui_action

    def test_touchscreen_stop_is_honoured(self, runtime: RobotRuntime) -> None:
        runtime.tick(0.05)
        runtime.status.push_command({"cmd": "stop", "source": "ui"})
        runtime._handle_ui_commands()
        assert runtime.state.state is not RobotState.ESTOP
        assert "stopped" in runtime.last_ui_action.lower()

    def test_any_other_ui_request_is_ignored(self, runtime: RobotRuntime) -> None:
        runtime.tick(0.05)
        runtime.status.push_command({"cmd": "drive", "linear_mps": 0.5, "source": "ui"})
        runtime._handle_ui_commands()
        assert runtime.last_ui_action == ""
        assert runtime.state.state is RobotState.READY

    def test_estop_is_accepted_while_still_booting(self, tmp_path: Path) -> None:
        """A halt request must not wait for READY.

        Before start() the machine is BOOTING and `submit()` would refuse every
        command; the touchscreen path must brake the motors anyway.
        """
        env = EnvironmentConfig(state_dir=tmp_path / "state")
        runtime = RobotRuntime(env=env, mode=RobotMode.SIMULATION)
        try:
            assert runtime.state.state is RobotState.BOOTING
            refused = runtime.submit(kind="move", linear_mps=0.4)
            assert refused.ok is False  # proof the normal path is closed right now
            runtime._init_status_ui()
            runtime.status.push_command({"cmd": "estop", "source": "ui"})
            runtime._handle_ui_commands()
            assert runtime.registry.motors.gate_state() is GateState.ESTOP
            assert runtime.state.state is RobotState.ESTOP
        finally:
            runtime.shutdown(clean=True, reason="test teardown")


def _listener(last_bytes: int, expected_bytes: int, capture_ok=None):
    """A voice_service stand-in carrying one microphone capture record."""
    from types import SimpleNamespace

    return SimpleNamespace(
        voice=SimpleNamespace(
            mic=SimpleNamespace(last_bytes=last_bytes,
                                expected_bytes=expected_bytes,
                                last_capture_ok=capture_ok)),
        stop=lambda: None,
    )


class TestSlowProbeSafety:
    """The non-serial probes must never be able to take the board down.

    Both rules here come from bench incidents on 2026-10-12: recording the
    webcam's microphone while libcamera streamed the same USB device wedged the
    Pi, and a /dev/video* glob made 17 unrelated nodes look like 17 cameras.
    """

    def test_mic_probe_records_one_device_only(
        self, runtime: RobotRuntime, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.audio.devices import AlsaDevice
        from app.ui import feed as feed_mod

        # Measured on the Pi 2026-10-13: the appliance's own prober thread is
        # still running under this fixture, so a probe it takes during the test
        # lands in `specs_seen` too and the assertion sees two identical devices.
        # The test drives `probe_slow()` itself, so the thread is stopped first.
        runtime.status_feed.stop_prober()
        specs_seen: list[list[str]] = []
        monkeypatch.setattr(
            feed_mod, "capture_devices",
            lambda: [AlsaDevice("USB PnP Sound Device", "plughw:3,0"),
                     AlsaDevice("USB2.0 PC CAMERA", "plughw:4,0")],
        )
        monkeypatch.setattr(feed_mod, "playback_devices", lambda: [])
        monkeypatch.setattr(feed_mod, "video_devices", lambda: [])
        monkeypatch.setattr(feed_mod, "microphone_capture_ok",
                            lambda specs, **kw: specs_seen.append(list(specs)) or True)

        runtime.config.ui.mic_probe_enabled = True
        runtime.config.ui.mic_device = ""
        runtime.status_feed.probe_slow()
        assert specs_seen == [["plughw:3,0"]]

    def test_configured_mic_device_overrides_the_default(
        self, runtime: RobotRuntime, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.audio.devices import AlsaDevice
        from app.ui import feed as feed_mod

        specs_seen: list[list[str]] = []
        runtime.status_feed.stop_prober()
        monkeypatch.setattr(feed_mod, "capture_devices",
                            lambda: [AlsaDevice("Built-in", "plughw:2,0")])
        monkeypatch.setattr(feed_mod, "playback_devices", lambda: [])
        monkeypatch.setattr(feed_mod, "video_devices", lambda: [])
        monkeypatch.setattr(feed_mod, "microphone_capture_ok",
                            lambda specs, **kw: specs_seen.append(list(specs)) or True)
        runtime.config.ui.mic_probe_enabled = True
        runtime.config.ui.mic_device = "plughw:3,0"
        runtime.status_feed.probe_slow()
        assert specs_seen == [["plughw:3,0"]]

    def _stub_devices(self, runtime, feed_mod, monkeypatch, capture_ok):
        from app.audio.devices import AlsaDevice

        # The started runtime owns a background prober thread. These tests count
        # the probes made through `probe_slow()`, so the thread is stopped before
        # the device calls are stubbed - otherwise its own probe is counted too.
        runtime.status_feed.stop_prober()
        monkeypatch.setattr(
            feed_mod, "capture_devices",
            lambda: [AlsaDevice("USB PnP Sound Device", "plughw:3,0")],
        )
        monkeypatch.setattr(feed_mod, "playback_devices", lambda: [])
        monkeypatch.setattr(feed_mod, "video_devices", lambda: [])
        calls: list[list[str]] = []
        monkeypatch.setattr(feed_mod, "microphone_capture_ok",
                            lambda specs, **kw: calls.append(list(specs)) or capture_ok)
        return calls

    def test_the_listeners_own_capture_proves_the_mic_alive(
        self, runtime: RobotRuntime, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # While voice runs, the microphone is held open by the listener. A
        # second arecord would fail with "device busy" and the screen would
        # call a working microphone dead.
        from app.ui import feed as feed_mod

        calls = self._stub_devices(runtime, feed_mod, monkeypatch, True)
        runtime.voice_service = _listener(96_000, 96_000)
        runtime.status.voice_activity = "listening"
        runtime.config.ui.mic_probe_enabled = True
        runtime.status_feed.probe_slow()
        assert calls == []
        assert runtime.status.facts.mic_capture_ok is True

    def test_a_short_listener_buffer_is_not_reported_as_a_pass(
        self, runtime: RobotRuntime, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.ui import feed as feed_mod

        calls = self._stub_devices(runtime, feed_mod, monkeypatch, True)
        runtime.voice_service = _listener(256, 96_000)
        runtime.status.voice_activity = "listening"
        runtime.config.ui.mic_probe_enabled = True
        runtime.status_feed.probe_slow()
        assert calls == []
        assert runtime.status.facts.mic_capture_ok is False

    def test_a_quiet_room_is_not_reported_as_a_dead_microphone(
        self, runtime: RobotRuntime, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Energy-gated capture returns zero bytes when nobody spoke while the
        # device streamed the whole time. Byte counting alone would turn that
        # working microphone into a red row - and the robot would say so.
        from app.ui import feed as feed_mod

        calls = self._stub_devices(runtime, feed_mod, monkeypatch, True)
        runtime.voice_service = _listener(0, 96_000, capture_ok=True)
        runtime.status.voice_activity = "listening"
        runtime.config.ui.mic_probe_enabled = True
        runtime.status_feed.probe_slow()
        assert calls == []
        assert runtime.status.facts.mic_capture_ok is True

    def test_the_listeners_own_failure_verdict_outranks_a_stale_buffer(
        self, runtime: RobotRuntime, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.ui import feed as feed_mod

        calls = self._stub_devices(runtime, feed_mod, monkeypatch, True)
        runtime.voice_service = _listener(96_000, 96_000, capture_ok=False)
        runtime.status.voice_activity = "listening"
        runtime.config.ui.mic_probe_enabled = True
        runtime.status_feed.probe_slow()
        assert calls == []
        assert runtime.status.facts.mic_capture_ok is False

    def test_camera_row_names_the_sensors_not_the_video_nodes(
        self, runtime: RobotRuntime, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.ui import feed as feed_mod

        class _Cam:
            simulated = False

            def grab(self) -> dict:
                return {"ok": True, "data": {"human": "pixels"}, "source": "real",
                        "roles": {"human": {"state": "ok",
                                            "camera": {"model": "ov5647"}}}}

        monkeypatch.setattr(feed_mod, "video_devices",
                            lambda: [f"video{i}" for i in range(17)])
        runtime.registry.camera = _Cam()
        runtime.status_feed.probe_slow()
        devices = runtime.status.facts.camera_devices
        assert devices == ["human:ov5647"]
