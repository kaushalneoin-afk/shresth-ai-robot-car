"""Watchdog architecture (Pi side of the safety chain).

The ESP32 stops motors on its own when it misses the heartbeat (hardware
watchdog; see docs/ESP32_PROTOCOL.md). The Pi keeps the mirror-image contract:

- `HeartbeatWatchdog`: someone must call `feed()` with every confirmed ESP32
  heartbeat. If none arrives within `timeout_s`, the watchdog fires an E-stop
  *once* (latched until `reset`).
- `CommandWatchdog`: a live command has a deadline. If it outlives its
  timeout, the Pi E-stops regardless of what the caller thinks.
- `WatchdogSuite` aggregates both so a single `tick()` checks them together.

Firing goes through the same `motor.emergency_stop(source, reason)` path that
manual E-stops use, so gate + ESP32 + state machine stay consistent.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

logger = logging.getLogger("robot.watchdog")

FailureCallback = Callable[[str], None]


@dataclass
class HeartbeatWatchdog:
    """Monitors a feed()ed heartbeat; fires once on expiry until reset."""

    timeout_s: float = 2.0
    on_expiry: FailureCallback | None = None
    name: str = "heartbeat"
    _last_feed: float = field(default_factory=time.monotonic)
    _armed: bool = False
    _fired: bool = False
    _last_check: float = 0.0

    def arm(self) -> None:
        self._armed = True
        self._fired = False
        self._last_feed = time.monotonic()
        logger.debug("watchdog %s armed (timeout %.1fs)", self.name, self.timeout_s)

    def disarm(self) -> None:
        self._armed = False
        self._fired = False

    def reset(self) -> None:
        """Re-arm without changing the armed flag and clear the fired latch."""
        self._fired = False
        self._last_feed = time.monotonic()

    def feed(self) -> None:
        if not self._armed:
            return
        self._last_feed = time.monotonic()
        if self._fired:
            logger.info("watchdog %s recovered (feed after expiry)", self.name)
            self._fired = False

    def check(self, now: float | None = None) -> bool:
        """Return True if still healthy; fire (once) and return False if expired."""
        if not self._armed:
            return True
        now = now if now is not None else time.monotonic()
        self._last_check = now
        if now - self._last_feed <= self.timeout_s:
            return True
        if not self._fired:
            self._fired = True
            reason = f"{self.name} watchdog: no heartbeat for >{self.timeout_s:.1f}s"
            logger.critical("E-STOP trigger: %s", reason)
            if self.on_expiry is not None:
                self.on_expiry(reason)
        return False

    @property
    def armed(self) -> bool:
        return self._armed

    @property
    def fired(self) -> bool:
        return self._fired


@dataclass
class CommandWatchdog:
    """Binds one live command to a deadline; fires once on expiry."""

    timeout_s: float = 10.0
    on_expiry: FailureCallback | None = None
    name: str = "command"
    _deadline: float | None = None
    _fired: bool = False

    def arm(self, timeout_s: float | None = None, issued_at: float | None = None) -> None:
        self.timeout_s = timeout_s if timeout_s is not None else self.timeout_s
        self._deadline = (issued_at if issued_at is not None else time.time()) + self.timeout_s
        self._fired = False

    def disarm(self) -> None:
        self._deadline = None
        self._fired = False

    def refresh(self, issued_at: float) -> None:
        """Re-arm for an already-approved command (idempotent within a cycle)."""
        if self._deadline is not None:
            self._deadline = issued_at + self.timeout_s

    def check(self, now: float | None = None) -> bool:
        if self._deadline is None:
            return True
        now = now if now is not None else time.time()
        if now < self._deadline:
            return True
        if not self._fired:
            self._fired = True
            reason = f"{self.name} watchdog: command exceeded {self.timeout_s:.1f}s timeout"
            logger.critical("E-STOP trigger: %s", reason)
            if self.on_expiry is not None:
                self.on_expiry(reason)
        return False

    @property
    def armed(self) -> bool:
        return self._deadline is not None

    @property
    def fired(self) -> bool:
        return self._fired


@dataclass
class WatchdogSuite:
    """Aggregates the Pi-side watchdogs; a single `tick()` checks all.

    Individual watchdogs invoke their own `on_expiry` when they fire (that is
    what triggers the E-stop). The suite only centralises the check and
    returns the names of anyone that fired this tick, for logging/tests.
    """

    heartbeat: HeartbeatWatchdog = field(default_factory=HeartbeatWatchdog)
    command: CommandWatchdog = field(default_factory=CommandWatchdog)

    def arm_all(self) -> None:
        self.heartbeat.arm()
        self.command.arm()

    def disarm_all(self) -> None:
        self.heartbeat.disarm()
        self.command.disarm()

    def tick(self, now_mono: float | None = None, now: float | None = None) -> list[str]:
        """Check every watchdog; returns the names that expired this tick."""
        reasons: list[str] = []
        if not self.heartbeat.check(now_mono):
            reasons.append(self.heartbeat.name)
        if not self.command.check(now):
            reasons.append(self.command.name)
        return reasons


__all__ = ["CommandWatchdog", "HeartbeatWatchdog", "WatchdogSuite"]
