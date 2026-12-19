"""Tests for the continuous latest-frame stream (no camera, no threads needed).

The behaviours that matter are the ones a spoken answer depends on: a frame is
never substituted from another role, staleness is measurable, and a failure on
one camera cannot stop the other.
"""

from __future__ import annotations

import time

import pytest

from app.perception.vision.stream import FrameStream, StreamFrame, build_frame_stream


class FakeFrame:
    def __init__(self, role: str, *, timestamp_ms: int | None = None) -> None:
        self.role = role
        self.array = f"{role}-pixels"
        self.timestamp_ms = timestamp_ms if timestamp_ms is not None else int(
            time.monotonic() * 1000
        )
        self.simulated = role == "ground"


class FakeChannel:
    def __init__(self, role: str, *, delivers: bool = True, raises: bool = False,
                 frames: int | None = None) -> None:
        self.role = role
        self.delivers = delivers
        self.raises = raises
        self.grabs = 0
        self.opened_while_grabbing = False
        self._frames = frames

    def grab(self):
        self.grabs += 1
        if self.raises:
            raise RuntimeError(f"{self.role} capture blew up")
        if self._frames is not None and self.grabs > self._frames:
            return None
        if not self.delivers:
            return None
        return FakeFrame(self.role)


class FakePipeline:
    def __init__(self, channels: dict[str, FakeChannel]) -> None:
        self.channels = channels
        self.open_calls = 0
        self.close_calls = 0

    def channel(self, role: str) -> FakeChannel:
        return self.channels[role]

    def open(self) -> None:
        self.open_calls += 1

    def close(self) -> None:
        self.close_calls += 1


def _stream(**overrides) -> tuple[FrameStream, FakePipeline]:
    channels = {
        "human": FakeChannel("human"),
        "ground": FakeChannel("ground"),
    }
    pipeline = FakePipeline(channels)
    kwargs = {"cadence_s": 0.05, "stale_ms": 200, "idle_after_s": 0.0}
    kwargs.update(overrides)
    return FrameStream(pipeline, **kwargs), pipeline


def test_capture_once_stores_one_latest_frame_per_role():
    stream, pipeline = _stream()

    spent = stream.capture_once()

    assert spent >= 0
    assert stream.latest("human").array == "human-pixels"
    assert stream.latest("ground").array == "ground-pixels"
    assert stream.grabs == 2
    assert pipeline.open_calls == 0  # capture never opens


class TestFrameObservers:
    """A model that must outlive one question is fed from the loop that already runs.

    The finger tier needs a memory of the empty bench to cut a hand out of a frame,
    and paying for extra captures to build it would be heat the operator never
    asked for - so it registers here instead of polling.
    """

    def test_an_observer_sees_every_frame_of_its_role(self) -> None:
        stream, _ = _stream()
        seen: list[tuple[str, bool]] = []
        stream.add_observer(
            lambda array, simulated: seen.append(("ground" in array, simulated)),
            role="ground",
        )

        stream.capture_once()

        assert seen == [(True, True)]

    def test_an_observer_that_raises_does_not_stop_the_camera(self) -> None:
        stream, _ = _stream()

        def explode(array, *, simulated):
            raise ValueError("the model is broken")

        stream.add_observer(explode, role="ground")
        stream.capture_once()

        # The camera's own error field stays clean: a broken model is not a dead
        # sensor, and must never be reported as one (AGENTS.md rule 2).
        assert stream.latest("ground") is not None
        assert stream.status()["last_error"] == ""
        assert "broken" in stream.status()["observer_error"]
        assert stream.status()["observers"] == 1

    def test_removal_stops_the_calls(self) -> None:
        stream, _ = _stream()
        calls: list[str] = []

        def watch(array, *, simulated):
            calls.append(array)

        stream.add_observer(watch)
        stream.capture_once()
        stream.remove_observer(watch)
        stream.capture_once()

        assert len(calls) == 2  # both roles, one call each, before removal


def test_a_dead_role_never_borrows_the_other_roles_frame():
    stream, _ = _stream()
    stream.pipeline.channels["ground"] = FakeChannel("ground", delivers=False)

    stream.capture_once()

    assert stream.latest("human") is not None
    assert stream.latest("ground") is None
    assert stream.status()["roles"]["ground"]["failures"] == 1
    assert stream.is_fresh("ground") is False


def test_one_raising_role_does_not_stop_the_other():
    stream, _ = _stream()
    stream.pipeline.channels["human"] = FakeChannel("human", raises=True)

    stream.capture_once()

    assert stream.latest("human") is None
    assert stream.latest("ground") is not None
    assert "blew up" in stream.last_error


def test_staleness_is_measured_from_the_capture_timestamp():
    stream, _ = _stream(stale_ms=50)
    old = StreamFrame(role="human", array="x",
                      timestamp_ms=int(time.monotonic() * 1000) - 5_000,
                      simulated=False)
    with stream._lock:
        stream._frames["human"] = old

    assert stream.is_fresh("human") is False
    assert stream.age_ms("human") >= 5_000
    assert stream.latest("human").age_ms() >= 5_000


def test_unknown_role_is_an_error_not_a_silent_none():
    stream, _ = _stream()

    with pytest.raises(KeyError):
        stream.latest("balcony")


def test_frame_carries_the_simulated_flag_from_the_camera():
    stream, _ = _stream()

    stream.capture_once()

    assert stream.latest("human").simulated is False
    assert stream.latest("ground").simulated is True
    assert stream.status()["roles"]["ground"]["simulated"] is True


def test_start_opens_once_and_stop_closes_once():
    stream, pipeline = _stream()

    stream.start()
    deadline = time.monotonic() + 2.0
    while stream.grabs < 4 and time.monotonic() < deadline:
        time.sleep(0.02)
    stream.stop()

    assert pipeline.open_calls == 1
    assert pipeline.close_calls == 1
    assert stream.running is False
    assert stream._thread is None
    assert stream.grabs >= 4


def test_stop_is_safe_before_start_and_double_start_is_a_noop():
    stream, pipeline = _stream()

    stream.stop()
    stream.start()
    stream.start()

    assert pipeline.open_calls == 1
    stream.stop()


def test_idle_pause_stops_grabbing_without_stopping_the_stream():
    stream, pipeline = _stream(idle_after_s=0.1)

    stream.start()
    time.sleep(0.5)
    paused_at = stream.grabs
    time.sleep(0.4)
    stream.stop()

    assert paused_at >= 1
    assert stream.grabs <= paused_at + 2  # at most one straggler cycle
    assert pipeline.close_calls == 1


def test_reading_a_frame_keeps_the_stream_wanted():
    stream, _ = _stream(idle_after_s=0.2)

    stream.touch()
    time.sleep(0.15)
    stream.touch()
    time.sleep(0.15)

    assert stream._last_used > time.monotonic() - 0.2


def test_status_reports_every_role_even_before_the_first_frame():
    stream, _ = _stream()

    status = stream.status()

    assert status["running"] is False
    assert set(status["roles"]) == {"human", "ground"}
    assert status["roles"]["human"]["age_ms"] is None
    assert status["roles"]["human"]["fresh"] is False


def test_build_returns_nothing_when_vision_is_disabled():
    from app.config.models import VisionConfig

    assert build_frame_stream(VisionConfig(enabled=False), mode="dev") is None


def test_build_wraps_the_pipeline_the_factory_made():
    from app.config.models import VisionConfig

    built: list = []

    def factory(config, cameras, mode):
        built.append((config, cameras, mode))
        return FakePipeline({"human": FakeChannel("human"),
                             "ground": FakeChannel("ground")})

    stream = build_frame_stream(VisionConfig(enabled=True), mode="dev",
                                cameras=[{"Num": 0}], pipeline_factory=factory)

    assert isinstance(stream, FrameStream)
    assert built[0][2] == "dev"
    stream.capture_once()
    assert stream.latest("human") is not None


def test_build_takes_its_tunables_from_config():
    from app.config.models import VisionConfig

    stream = build_frame_stream(
        VisionConfig(enabled=True, stream_cadence_s=0.25, stream_stale_ms=900,
                     stream_idle_after_s=12.0),
        mode="dev",
        pipeline_factory=lambda c, cam, mode: FakePipeline(
            {"human": FakeChannel("human"), "ground": FakeChannel("ground")}),
    )

    assert (stream.cadence_s, stream.stale_ms, stream.idle_after_s) == (0.25, 900, 12.0)


def test_reading_the_cache_never_grabs_from_the_camera():
    # This is the whole point of the shared stream: a question reads pixels that
    # are already here, so no consumer triggers a capture of its own.
    stream, pipeline = _stream()
    stream.capture_once()
    before = {role: channel.grabs for role, channel in pipeline.channels.items()}

    for _ in range(5):
        assert stream.latest("human") is not None
        assert stream.frames()
        assert stream.age_ms("ground") is not None

    assert {role: channel.grabs for role, channel in pipeline.channels.items()} == before


def test_an_empty_or_aged_cache_reports_stale():
    stream, _ = _stream()
    assert stream.is_stale() is True
    assert stream.newest_age_ms() is None

    stream.capture_once()
    assert stream.is_stale() is False
    assert stream.newest_age_ms() < stream.stale_ms


def test_wait_for_fresh_returns_the_frames_the_loop_produced():
    stream, _ = _stream(cadence_s=0.02)

    stream.start()
    try:
        frame = stream.wait_for_fresh("human", timeout_ms=2000)
    finally:
        stream.stop()

    assert isinstance(frame, StreamFrame)
    assert frame.role == "human"
    assert frame.age_ms() <= stream.stale_ms


def test_wait_for_fresh_gives_up_on_a_dead_camera_instead_of_hanging():
    stream, _ = _stream(cadence_s=0.02)
    stream.pipeline.channels["human"] = FakeChannel("human", delivers=False)

    stream.start()
    started = time.monotonic()
    try:
        assert stream.wait_for_fresh("human", timeout_ms=200) is None
    finally:
        stream.stop()

    assert time.monotonic() - started < 1.0


def test_a_direct_fill_never_races_the_capture_thread():
    # Two threads opening the same sensor have wedged this board before, so the
    # fill a caller does on behalf of a question is locked against the loop.
    overlapping = {"active": 0, "max_active": 0}

    class _WatchingChannel(FakeChannel):
        def grab(self):
            overlapping["active"] += 1
            overlapping["max_active"] = max(overlapping["max_active"],
                                            overlapping["active"])
            time.sleep(0.02)
            try:
                return super().grab()
            finally:
                overlapping["active"] -= 1

    stream, _ = _stream(cadence_s=0.02)
    for role in ("human", "ground"):
        stream.pipeline.channels[role] = _WatchingChannel(role)

    stream.start()
    deadline = time.monotonic() + 0.6
    while time.monotonic() < deadline:
        stream.capture_once()
    stream.stop()

    assert stream.grabs >= 2
    assert overlapping["max_active"] == 1


def test_channel_status_is_health_only_and_never_grabs():
    stream, pipeline = _stream()
    pipeline.status = lambda: {"human": {"state": "ok"}}

    assert stream.channel_status() == {}  # not opened yet: no claims to make
    stream.start()
    try:
        before = pipeline.channels["human"].grabs
        assert stream.channel_status() == {"human": {"state": "ok"}}
        assert pipeline.channels["human"].grabs == before
    finally:
        stream.stop()
