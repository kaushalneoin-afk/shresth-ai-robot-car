"""RealCamera: the hardware-test camera backend's frame contract.

These run on any host (picamera2 is never imported) because the honesty of the
Cameras row depends on the labels this class puts on frames, not on a sensor
being attached.

The class now owns one `FrameStream` (a single capture thread that every
consumer reads from), so these tests also pin the contract the stream relies
on: `channel(role).grab()`, opened exactly once, with the frame timestamp
carried through to `age_ms` / `stale`.
"""

from __future__ import annotations

import time

import pytest

from app.config.models import VisionConfig
from app.hardware.real.backends import RealCamera

# Patched by dotted path: importing the multicam module at collection time
# re-enters the hardware package while it is still initialising.
_BUILD = "app.perception.vision.multicam.build_multicam_pipeline"


def _now_ms() -> int:
    return int(time.monotonic() * 1000)


class _Frame:
    def __init__(self, simulated: bool, width: int = 640, height: int = 480,
                 age_ms: int = 0) -> None:
        self.simulated = simulated
        self.width = width
        self.height = height
        self.array = f"pixels-{simulated}"
        # Same clock the real Frame uses: monotonic milliseconds.
        self.timestamp_ms = _now_ms() - age_ms


class _Channel:
    def __init__(self, pipeline: _Pipeline, role: str) -> None:
        self._pipeline = pipeline
        self.role = role
        self.grabs = 0

    def grab(self) -> _Frame | None:
        self.grabs += 1
        return self._pipeline.frames[self.role]


class _Pipeline:
    def __init__(self, frames: dict[str, _Frame | None],
                 statuses: dict[str, dict] | None = None) -> None:
        self.frames = frames
        self.channels = {role: _Channel(self, role) for role in frames}
        self._statuses = statuses or {
            role: {"role": role, "state": "ok" if frame else "failed",
                   "detail": "" if frame else "no frame after reconnect attempts"}
            for role, frame in frames.items()
        }
        self.closed = False
        self.opened = False
        self.open_calls = 0

    def open(self) -> None:
        self.opened = True
        self.open_calls += 1

    def close(self) -> None:
        self.closed = True

    def channel(self, role: str) -> _Channel:
        return self.channels[role]

    def status(self) -> dict:
        return dict(self._statuses)


def _camera_with(pipe: _Pipeline, monkeypatch: pytest.MonkeyPatch,
                 **config_overrides) -> RealCamera:
    monkeypatch.setattr(_BUILD, lambda *a, **k: pipe)
    return RealCamera(VisionConfig(**config_overrides), mode="hardware-test")


@pytest.fixture
def camera() -> RealCamera:
    return RealCamera(VisionConfig(), mode="hardware-test")


def test_construction_opens_nothing(camera: RealCamera) -> None:
    # Boot must never wait on libcamera: the stream is built on first grab.
    assert camera._stream is None


def test_real_frames_are_labelled_real(
    camera: RealCamera, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipe = _Pipeline({"human": _Frame(False), "ground": _Frame(False)})
    monkeypatch.setattr(_BUILD,
                        lambda *a, **k: pipe)
    frame = camera.grab()
    assert frame["ok"] is True
    assert frame["source"] == "real"
    assert frame["simulated"] is False
    assert set(frame["data"]) == {"human", "ground"}
    assert pipe.opened is True


def test_synthesised_frames_cannot_claim_a_live_capture(
    camera: RealCamera, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipe = _Pipeline({"human": _Frame(True), "ground": _Frame(True)})
    monkeypatch.setattr(_BUILD,
                        lambda *a, **k: pipe)
    frame = camera.grab()
    assert frame["source"] == "simulated"
    assert frame["simulated"] is True
    assert "SIMULATED" in frame["note"]


def test_a_mixed_pair_is_not_reported_as_simulated(
    camera: RealCamera, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One real sensor is enough that "no real capture" would be a lie; the
    # per-role status dict carries which one is which.
    pipe = _Pipeline({"human": _Frame(False), "ground": _Frame(True)})
    monkeypatch.setattr(_BUILD,
                        lambda *a, **k: pipe)
    frame = camera.grab()
    assert frame["source"] == "real"
    assert frame["simulated"] is False


def test_no_frame_reports_the_reason(
    camera: RealCamera, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipe = _Pipeline({"human": None, "ground": None})
    monkeypatch.setattr(_BUILD,
                        lambda *a, **k: pipe)
    frame = camera.grab()
    assert frame["ok"] is False
    assert frame["data"] is None
    assert "no frame from any camera role" in frame["error"]
    assert "human=unavailable" in frame["error"] or "human=failed" in frame["error"]


def test_pipeline_failure_is_a_frame_error_not_a_crash(
    camera: RealCamera, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(*_a, **_k):
        raise RuntimeError("libcamera refused")

    monkeypatch.setattr(_BUILD, _boom)
    frame = camera.grab()
    assert frame["ok"] is False
    assert "libcamera refused" in frame["error"]
    assert frame["source"] == "none"


def test_a_failed_open_is_not_cached_as_a_dead_camera(
    camera: RealCamera, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The stream is only published once it has started, so a transient libcamera
    # refusal is retried instead of serving "no frame" forever.
    calls = {"n": 0}
    pipe = _Pipeline({"human": _Frame(False), "ground": _Frame(False)})

    def _build(*_a, **_k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("libcamera busy")
        return pipe

    monkeypatch.setattr(_BUILD, _build)
    assert camera.grab()["ok"] is False
    assert camera.grab()["ok"] is True


def test_close_is_safe_without_a_stream(camera: RealCamera) -> None:
    camera.close()
    assert camera._stream is None


def test_close_releases_the_pipeline(
    camera: RealCamera, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipe = _Pipeline({"human": _Frame(False)})
    monkeypatch.setattr(_BUILD,
                        lambda *a, **k: pipe)
    camera.grab()
    camera.close()
    assert pipe.closed is True
    assert camera._stream is None


def test_cameras_are_opened_once_not_per_question(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    pipe = _Pipeline({"human": _Frame(False), "ground": _Frame(False)})
    camera = _camera_with(pipe, monkeypatch, stream_cadence_s=60.0)
    for _ in range(4):
        assert camera.grab()["ok"] is True
    assert pipe.open_calls == 1


def test_reading_grabs_never_reopen_or_recapture(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    # A spoken question must not wait on the sensor: once the cache holds a
    # fresh frame, further grabs read it. The slow cadence means the capture
    # thread itself is idle for the rest of the test, so the counts are stable.
    pipe = _Pipeline({"human": _Frame(False), "ground": _Frame(False)})
    camera = _camera_with(pipe, monkeypatch, stream_cadence_s=60.0)
    assert camera.grab()["ok"] is True
    time.sleep(0.05)
    before = {role: channel.grabs for role, channel in pipe.channels.items()}
    for _ in range(3):
        assert camera.grab()["ok"] is True
    assert {role: channel.grabs for role, channel in pipe.channels.items()} == before


def test_a_recovered_camera_is_believed_again(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    # A cache that is empty or too old is refreshed, so a camera that comes
    # back is trusted on the next question instead of staying "no frame".
    pipe = _Pipeline({"human": None, "ground": None})
    camera = _camera_with(pipe, monkeypatch, stream_cadence_s=60.0)
    assert camera.grab()["ok"] is False
    pipe.frames.update({"human": _Frame(False), "ground": _Frame(False)})
    frame = camera.grab()
    assert frame["ok"] is True
    assert frame["source"] == "real"


def test_a_frame_older_than_the_limit_is_marked_stale(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    # Truthfulness rule: an old observation may be handed over, but never as a
    # current one, so the flag has to travel with the pixels.
    pipe = _Pipeline({"human": _Frame(False, age_ms=5000),
                      "ground": _Frame(False, age_ms=5000)})
    camera = _camera_with(pipe, monkeypatch, stream_cadence_s=60.0)
    frame = camera.grab()
    assert frame["ok"] is True
    assert frame["stale"] is True
    assert frame["newest_frame_ms"] >= 5000


def test_a_fresh_frame_is_not_marked_stale(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    pipe = _Pipeline({"human": _Frame(False, age_ms=100)})
    camera = _camera_with(pipe, monkeypatch, stream_cadence_s=60.0)
    frame = camera.grab()
    assert frame["stale"] is False
    assert frame["age_ms"]["human"] < camera.config.stream_stale_ms


def test_statusboard_reports_a_real_frame_as_ok() -> None:
    # Guards the whole chain: the label RealCamera writes is the label the
    # evaluator reads, so the two cannot drift apart silently.
    from app.ui.preflight import OK, evaluate
    from app.ui.status import StatusBoard

    board = StatusBoard()
    board.mode = "hardware-test"
    board.simulated = False
    board.facts.camera_devices = ["video0"]
    board.facts.camera_frame_ok = True
    board.facts.camera_frame_source = "real"
    assert evaluate(board.facts)["Cameras"].status == OK
