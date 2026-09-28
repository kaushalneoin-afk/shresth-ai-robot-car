"""Tests for the Pi-side watchdogs: heartbeat, command timeout, suite."""

from __future__ import annotations

import time

from app.core.watchdog import CommandWatchdog, HeartbeatWatchdog, WatchdogSuite


class TestHeartbeatWatchdog:
    def test_armed_but_fed_stays_healthy(self) -> None:
        wd = HeartbeatWatchdog(timeout_s=5.0)
        wd.arm()
        wd.feed()
        assert wd.check()
        assert not wd.fired

    def test_expiry_fires_once(self) -> None:
        fired: list[str] = []
        wd = HeartbeatWatchdog(timeout_s=0.1, name="esp32-heartbeat", on_expiry=fired.append)
        wd.arm()
        wd._last_feed = time.monotonic() - 1.0  # force expiry
        assert not wd.check()
        assert wd.fired
        assert fired == ["esp32-heartbeat watchdog: no heartbeat for >0.1s"]
        assert not wd.check()  # still unhealthy, but expiry callback fires once
        assert len(fired) == 1

    def test_feed_after_expiry_recovers(self) -> None:
        wd = HeartbeatWatchdog(timeout_s=0.1)
        wd.arm()
        wd._last_feed = time.monotonic() - 1.0
        assert not wd.check()
        wd.feed()  # recovery clears the latch
        assert not wd.fired
        assert wd.check()

    def test_disarmed_never_fires(self) -> None:
        wd = HeartbeatWatchdog(timeout_s=0.0)
        assert wd.check()
        wd.arm()
        wd.disarm()
        assert wd.check()

    def test_reset_clears_latch_without_disarming(self) -> None:
        wd = HeartbeatWatchdog(timeout_s=0.1)
        wd.arm()
        wd._last_feed = time.monotonic() - 1.0
        assert not wd.check()
        wd.reset()
        assert not wd.fired
        assert wd.check()


class TestCommandWatchdog:
    def test_armed_command_with_deadline(self) -> None:
        wd = CommandWatchdog(timeout_s=10.0)
        wd.arm(timeout_s=10.0, issued_at=time.time())
        assert wd.armed
        assert wd.check()

    def test_expired_command_fires_estop(self) -> None:
        fired: list[str] = []
        wd = CommandWatchdog(timeout_s=1.0, on_expiry=fired.append)
        wd.arm(timeout_s=1.0, issued_at=time.time() - 5.0)
        assert not wd.check()
        assert wd.fired
        assert len(fired) == 1

    def test_disarm_clears(self) -> None:
        wd = CommandWatchdog(timeout_s=1.0)
        wd.arm(timeout_s=1.0, issued_at=time.time())
        wd.disarm()
        assert not wd.armed
        assert wd.check()

    def test_refresh_extends_deadline(self) -> None:
        wd = CommandWatchdog(timeout_s=10.0)
        wd.arm(timeout_s=10.0, issued_at=time.time() - 9.0)
        wd.refresh(issued_at=time.time())
        assert wd.check()


class TestWatchdogSuite:
    def test_tick_returns_expired_names(self) -> None:
        suite = WatchdogSuite()
        suite.heartbeat = HeartbeatWatchdog(timeout_s=0.1, name="esp32-heartbeat")
        suite.command = CommandWatchdog(timeout_s=0.1, name="command")
        suite.heartbeat.arm()
        suite.command.arm(timeout_s=0.1, issued_at=time.time() - 5.0)
        suite.heartbeat._last_feed = time.monotonic() - 5.0

        expired = suite.tick()
        assert set(expired) == {"esp32-heartbeat", "command"}

        # Watchdogs stay expired until fed/disarmed, so the names are reported
        # on every tick; the one-shot expiry *callback* does not re-fire.
        suite.heartbeat.feed()
        suite.command.disarm()
        assert suite.tick() == []

    def test_healthy_suite_returns_empty(self) -> None:
        suite = WatchdogSuite()
        suite.heartbeat.arm()
        suite.heartbeat.feed()
        assert suite.tick() == []
