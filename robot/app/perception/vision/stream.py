"""Continuous latest-frame capture (the shared eyes for every fast vision tier).

Why this exists: reopening the camera for each spoken question costs seconds and
has already wedged this board when two openers raced for one USB device, so the
camera is opened once, grabbed on one background thread, and every consumer
reads the newest complete frame instead of triggering a capture.

Design rules, all enforced here:

- ONE thread, ONE pipeline. Grabs are serialised; nothing else may touch the
  backends while the stream runs.
- A frame is only ever handed out with the timestamp it was captured at, so a
  consumer can refuse a stale observation instead of announcing the past as the
  present.
- Capture pauses when nobody has looked for `idle_after_s`: this Pi is passively
  cooled and a free-running 15 fps loop is pure heat. Pausing marks the frames
  stale rather than pretending they are current.
- A failed or unavailable role yields None, never the other role's frame.
- An observer of the capture stream runs on the capture thread and must never be
  able to stop it: its exceptions are counted and logged as `observer_error`,
  deliberately not in `last_error`, because a broken model is not a dead camera
  and must not be reported as one (AGENTS.md rule 2).

Perception only: no motor path (AGENTS.md).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from app.perception.vision.multicam import ROLE_NAMES

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StreamFrame:
    """One captured frame plus the truth about when it was captured."""

    role: str
    array: object
    timestamp_ms: int
    simulated: bool
    width: int = 0
    height: int = 0

    def age_ms(self, now_ms: int | None = None) -> int:
        current = now_ms if now_ms is not None else _monotonic_ms()
        return max(0, current - self.timestamp_ms)


def _monotonic_ms() -> int:
    return int(time.monotonic() * 1000)


class FrameStream:
    """Keeps the newest valid frame for each camera role.

    `latest(role)` never blocks and never triggers a capture; it answers from
    what the background thread has already got. Callers that cannot tolerate
    staleness must check `is_fresh` and say so when it fails.
    """

    def __init__(
        self,
        pipeline,
        *,
        roles: tuple[str, ...] = ROLE_NAMES,
        cadence_s: float = 0.5,
        stale_ms: int = 1500,
        idle_after_s: float = 30.0,
        close_on_stop: bool = True,
    ) -> None:
        self.pipeline = pipeline
        self.roles = tuple(roles)
        self.cadence_s = max(0.02, float(cadence_s))
        self.stale_ms = int(stale_ms)
        self.idle_after_s = float(idle_after_s)
        self.close_on_stop = bool(close_on_stop)
        self._frames: dict[str, StreamFrame] = {}
        self._failures: dict[str, int] = {role: 0 for role in self.roles}
        self._last_used = 0.0
        self._running = False
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._grab_lock = threading.Lock()
        self._observers: list[tuple[str | None, Callable]] = []
        self._opened = False
        self.grabs = 0
        self.last_error = ""
        self.observer_error = ""

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        """Open the cameras once and begin the capture loop (idempotent)."""
        if self._running:
            return
        self.pipeline.open()
        self._opened = True
        self._running = True
        self._last_used = time.monotonic()
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="frame-stream", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(2.0, self.cadence_s * 4))
        self._thread = None
        if self._opened and self.close_on_stop:
            try:
                self.pipeline.close()
            except Exception:  # noqa: BLE001 - teardown is best effort
                pass
        self._opened = False

    @property
    def running(self) -> bool:
        return bool(self._running)

    # -- reads --------------------------------------------------------------

    def latest(self, role: str) -> StreamFrame | None:
        if role not in self.roles:
            raise KeyError(f"unknown camera role: {role}")
        self.touch()
        with self._lock:
            return self._frames.get(role)

    def age_ms(self, role: str) -> int | None:
        frame = self.latest(role)
        return None if frame is None else frame.age_ms()

    def is_fresh(self, role: str, max_age_ms: int | None = None) -> bool:
        frame = self.latest(role)
        if frame is None:
            return False
        limit = self.stale_ms if max_age_ms is None else int(max_age_ms)
        return frame.age_ms() <= limit

    def wait_for_fresh(
        self, role: str, timeout_ms: int = 1500, max_age_ms: int | None = None
    ) -> StreamFrame | None:
        """Return a fresh frame for the role, or None after a bounded wait.

        Something that must not speak about the past uses this instead of
        forcing a capture: it re-heats the loop and gives up on a deadline
        rather than holding the conversation open indefinitely.
        """
        if role not in self.roles:
            raise KeyError(f"unknown camera role: {role}")
        self.touch()
        limit = self.stale_ms if max_age_ms is None else int(max_age_ms)
        deadline = time.monotonic() + max(0, int(timeout_ms)) / 1000.0
        poll = min(0.05, max(0.005, self.cadence_s / 4.0))
        while True:
            with self._lock:
                frame = self._frames.get(role)
            if frame is not None and frame.age_ms() <= limit:
                return frame
            if time.monotonic() >= deadline:
                return None
            time.sleep(poll)

    def touch(self) -> None:
        """Mark the stream as wanted so the idle pause does not engage."""
        self._last_used = time.monotonic()

    def frames(self) -> dict[str, StreamFrame]:
        """Every cached frame, newest per role. Never triggers a capture."""
        with self._lock:
            return dict(self._frames)

    def newest_age_ms(self) -> int | None:
        """Age of the most recent frame of any role, or None if there are none."""
        with self._lock:
            frames = list(self._frames.values())
        if not frames:
            return None
        return min(frame.age_ms() for frame in frames)

    def is_stale(self, max_age_ms: int | None = None) -> bool:
        limit = self.stale_ms if max_age_ms is None else int(max_age_ms)
        age = self.newest_age_ms()
        return age is None or age > limit

    def frame_age_ms(self, role: str) -> int | None:
        """Age of the cached frame without marking the stream as wanted.

        `latest()` deliberately keeps the cameras hot; a status probe must not.
        """
        if role not in self.roles:
            raise KeyError(f"unknown camera role: {role}")
        with self._lock:
            frame = self._frames.get(role)
        return None if frame is None else frame.age_ms()

    def channel_status(self) -> dict:
        """Per-role health straight from the pipeline, capture never triggered."""
        if not self._opened:
            return {}
        try:
            return dict(self.pipeline.status())
        except Exception as exc:  # noqa: BLE001 - health reporting must not raise
            self.last_error = f"status: {exc}"
            return {}

    # -- observers ----------------------------------------------------------

    def add_observer(self, callback: Callable, *, role: str | None = None) -> None:
        """Receive every captured frame, for a model that must outlive one question.

        A finger count needs a memory of the scene, and the frames already being
        captured are the only honest source of one: paying for extra captures to
        build that memory would be heat and CPU the operator never asked for.
        `role=None` sees every role and is expected to filter.
        """
        self._observers.append((role, callback))

    def remove_observer(self, callback: Callable) -> None:
        self._observers = [(role, fn) for role, fn in self._observers if fn is not callback]

    def _notify(self, role: str, array, simulated: bool) -> None:
        for want, callback in list(self._observers):
            if want is not None and want != role:
                continue
            try:
                callback(array, simulated=simulated)
            except Exception as exc:  # noqa: BLE001 - a broken model is not a dead camera
                self.observer_error = f"{type(exc).__name__}: {exc}"
                logger.warning("frame observer on %s failed: %s", role, exc, exc_info=True)

    # -- capture ------------------------------------------------------------

    def capture_once(self) -> int:
        """Grab one frame per role, serially. Returns milliseconds spent.

        Locked, so a caller that needs pixels right now (the first grab, or one
        after the idle pause) can fill the cache without ever racing the capture
        thread for the same sensor - two concurrent openers of one USB camera
        have wedged this board.
        """
        started = time.perf_counter()
        with self._grab_lock:
            for role in self.roles:
                try:
                    frame = self.pipeline.channel(role).grab()
                except Exception as exc:  # noqa: BLE001 - one role must not kill the loop
                    frame = None
                    self.last_error = f"{role}: {exc}"
                if frame is None or getattr(frame, "array", None) is None:
                    self._failures[role] = self._failures.get(role, 0) + 1
                    continue
                stored = StreamFrame(
                    role=role,
                    array=frame.array,
                    timestamp_ms=int(getattr(frame, "timestamp_ms", _monotonic_ms())),
                    simulated=bool(getattr(frame, "simulated", False)),
                    width=int(getattr(frame, "width", 0) or 0),
                    height=int(getattr(frame, "height", 0) or 0),
                )
                with self._lock:
                    self._frames[role] = stored
                self.grabs += 1
                self._notify(role, stored.array, stored.simulated)
        return int((time.perf_counter() - started) * 1000)

    def _run(self) -> None:
        while self._running and not self._stop.is_set():
            if self.idle_after_s > 0 and (
                time.monotonic() - self._last_used > self.idle_after_s
            ):
                # Nobody is looking: keep the cameras open but stop burning a
                # core and degrees on frames nobody will read.
                self._stop.wait(self.cadence_s * 4)
                continue
            spent_ms = self.capture_once()
            pause = max(0.0, self.cadence_s * 1000.0 - spent_ms) / 1000.0
            self._stop.wait(pause if pause > 0 else 0.001)

    # -- reporting ----------------------------------------------------------

    def status(self) -> dict:
        with self._lock:
            frames = dict(self._frames)
        return {
            "running": self._running,
            "grabs": self.grabs,
            "observers": len(self._observers),
            "observer_error": self.observer_error,
            "cadence_s": self.cadence_s,
            "stale_ms": self.stale_ms,
            "idle_after_s": self.idle_after_s,
            "last_error": self.last_error,
            "roles": {
                role: {
                    "fresh": role in frames and frames[role].age_ms() <= self.stale_ms,
                    "age_ms": None if role not in frames else frames[role].age_ms(),
                    "simulated": frames[role].simulated if role in frames else None,
                    "failures": self._failures.get(role, 0),
                }
                for role in self.roles
            },
        }


def build_frame_stream(
    config,
    *,
    mode: str = "dev",
    cameras: list[dict] | None = None,
    pipeline_factory: Callable | None = None,
    cadence_s: float | None = None,
    stale_ms: int | None = None,
    idle_after_s: float | None = None,
) -> FrameStream | None:
    """Build a stream over the role-aware pipeline, or None if vision is off.

    Hardware is only opened in the real-perception modes (`hardware-test`,
    `vision-only`; see `REAL_PERCEPTION_MODES`) per AGENTS.md rule 3; elsewhere
    the pipeline it wraps is the clearly-labelled simulated source. Tunables come
    from `vision.stream_*` unless a caller overrides them.
    """
    if not getattr(config, "enabled", False):
        return None
    if pipeline_factory is None:
        from app.perception.vision.multicam import build_multicam_pipeline

        pipeline_factory = build_multicam_pipeline
    pipeline = pipeline_factory(config, cameras, mode)
    return FrameStream(
        pipeline,
        cadence_s=(
            getattr(config, "stream_cadence_s", 0.5) if cadence_s is None else cadence_s
        ),
        stale_ms=(
            getattr(config, "stream_stale_ms", 1500) if stale_ms is None else stale_ms
        ),
        idle_after_s=(
            getattr(config, "stream_idle_after_s", 30.0)
            if idle_after_s is None
            else idle_after_s
        ),
    )


__all__ = ["FrameStream", "StreamFrame", "build_frame_stream"]
