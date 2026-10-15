"""RealCamera: the hardware-test camera backend's frame contract.

These run on any host (picamera2 is never imported) because the honesty of the
Cameras row depends on the labels this class puts on frames, not on a sensor
being attached.
"""

from __future__ import annotations

import pytest

from app.config.models import VisionConfig
from app.hardware.real.backends import RealCamera

# Patched by dotted path: importing the multicam module at collection time
# re-enters the hardware package while it is still initialising.
_BUILD = "app.perception.vision.multicam.build_multicam_pipeline"


class _Frame:
    def __init__(self, simulated: bool, width: int = 640, height: int = 480) -> None:
        self.simulated = simulated
        self.width = width
        self.height = height
        self.array = f"pixels-{simulated}"
        self.timestamp_ms = 0


class _Pipeline:
    def __init__(self, frames: dict[str, _Frame | None],
                 statuses: dict[str, dict] | None = None) -> None:
        self._frames = frames
        self._statuses = statuses or {
            role: {"role": role, "state": "ok" if frame else "failed",
                   "detail": "" if frame else "no frame after reconnect attempts"}
            for role, frame in frames.items()
        }
        self.closed = False
        self.opened = False

    def open(self) -> None:
        self.opened = True

    def close(self) -> None:
        self.closed = True

    def grab_role_frames(self) -> dict:
        return dict(self._frames)

    def status(self) -> dict:
        return dict(self._statuses)


@pytest.fixture
def camera() -> RealCamera:
    return RealCamera(VisionConfig(), mode="hardware-test")


def test_construction_opens_nothing(camera: RealCamera) -> None:
    # Boot must never wait on libcamera: the pipeline is built on first grab.
    assert camera._pipeline is None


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


def test_close_is_safe_without_a_pipeline(camera: RealCamera) -> None:
    camera.close()
    assert camera._pipeline is None


def test_close_releases_the_pipeline(
    camera: RealCamera, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipe = _Pipeline({"human": _Frame(False)})
    monkeypatch.setattr(_BUILD,
                        lambda *a, **k: pipe)
    camera.grab()
    camera.close()
    assert pipe.closed is True
    assert camera._pipeline is None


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
