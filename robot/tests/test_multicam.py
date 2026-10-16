"""Multi-camera architecture tests (Phase 4/5).

Covers: role selection by stable libcamera identity (never /dev/video
numbering), both-cameras-available, per-role unavailable states with no silent
substitution, one-camera-failure isolation, stale frame detection, config
validation, and legacy single-camera behavior remaining intact.

All captures are SIMULATED/deterministic unless a fake real backend is used —
no hardware, no network, no motors (AGENTS.md).
"""

from __future__ import annotations

import time

import numpy as np
import pytest

from app.config.models import CameraRoleConfig, VisionConfig
from app.perception.vision.camera import (
    Frame,
    PiCameraBackend,
    build_camera_backend,
    camera_detected,
    select_camera,
)
from app.perception.vision.multicam import (
    CameraChannel,
    MultiCameraPipeline,
    build_multicam_pipeline,
)

CAM_OV5647 = {
    "Num": 0,
    "Model": "ov5647",
    "Id": "/base/soc/i2c0mux/i2c@1/ov5647@36",
    "Location": 2,
}
CAM_USB = {
    "Num": 1,
    "Model": "USB2.0 PC CAMERA: USB2.0 PC CAM",
    "Id": "/base/scb/pcie@7d500000/pci@0,0/usb@0,0-1.4:1.0-1908:2310",
    "Location": 2,
}
BOTH = [CAM_OV5647, CAM_USB]


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #


class _FakeRealBackend:
    """Deterministic 'real' backend: real-labelled frames (simulated=False)."""

    simulated = False

    def __init__(self, *, name: str = "fake", ts_shift_ms: int = 0,
                 fail_grabs: bool = False, auto_heal: bool = True) -> None:
        self.name = name
        self._ts_shift = ts_shift_ms
        self._fail = fail_grabs
        self._auto_heal = auto_heal
        self._n = 0
        self._opened = False
        self.grab_count = 0

    def open(self) -> None:
        self._opened = True

    def configure(self, width: int, height: int, fps: int,
                  exposure_us: int) -> None:
        self.w, self.h = width, height

    def close(self) -> None:
        self._opened = False

    def grab(self, timeout_s: float = 8.0) -> Frame | None:
        self.grab_count += 1
        if self._fail:
            raise RuntimeError(f"{self.name}: fake grab failure")
        self._n += 1
        array = np.full((self.h or 480, self.w or 640, 3),
                        (self._n * 40) % 255, dtype=np.uint8)
        ts = int(time.monotonic() * 1000) - self._ts_shift
        return Frame(array, ts, simulated=False)

    def health(self) -> tuple[bool, int, int]:
        return (not self._fail, self._n, 0)

    def reconnect(self) -> bool:
        if self._auto_heal:
            self._fail = False
        self._opened = True
        return True


def _dual_config() -> VisionConfig:
    return VisionConfig(
        enabled=True,
        human_camera=CameraRoleConfig(
            enabled=True, camera_id="1908:2310", name="USB2.0 PC CAMERA",
        ),
        ground_camera=CameraRoleConfig(enabled=True, camera_id="ov5647@36"),
    )


# --------------------------------------------------------------------------- #
# Identity selection (stable, never /dev-video-numbering)
# --------------------------------------------------------------------------- #


def test_human_camera_selection_by_id():
    assert select_camera(camera_id="1908:2310", cameras=BOTH) is CAM_USB


def test_human_camera_selection_by_model_name():
    assert select_camera(name="USB2.0 PC CAMERA", cameras=BOTH) is CAM_USB


def test_ground_camera_selection_by_id():
    assert select_camera(camera_id="ov5647@36", cameras=BOTH) is CAM_OV5647


def test_ground_camera_selection_by_model_name():
    assert select_camera(name="ov5647", cameras=BOTH) is CAM_OV5647


def test_selection_is_position_agnostic_not_video_ordering():
    # Reversing enumeration order must not change identity resolution.
    assert select_camera(camera_id="ov5647@36", cameras=[CAM_USB, CAM_OV5647]) \
        is CAM_OV5647
    assert select_camera(camera_id="1908:2310", cameras=[CAM_USB, CAM_OV5647]) \
        is CAM_USB
    # Explicit index is also positional-agnostic.
    assert select_camera(camera_num=1, cameras=[CAM_USB, CAM_OV5647]) is CAM_USB


def test_explicit_identity_mismatch_returns_none_not_default():
    # A typo'd / unsatisfiable identity must resolve to None (role UNAVAILABLE),
    # never silently fall back to the default camera.
    assert select_camera(camera_id="9999:9999", cameras=BOTH) is None
    assert select_camera(camera_id="9999:9999", name="USB2.0 PC CAMERA",
                         cameras=BOTH) is None
    assert select_camera(name="nonexistent-model", cameras=BOTH) is None
    assert select_camera(camera_num=7, cameras=BOTH) is None


def test_legacy_default_is_camera_zero_ov5647():
    assert select_camera(cameras=BOTH) is CAM_OV5647


# --------------------------------------------------------------------------- #
# Both cameras available on a hardware host
# --------------------------------------------------------------------------- #


def test_both_cameras_available_real_frames(monkeypatch):
    import app.perception.vision.multicam as multicam_mod

    built: dict[int, int] = {}

    def _fake_pi(**kwargs):
        resolved = kwargs.get("resolved") or {}
        num = int(resolved.get("Num", -1))
        built[num] = built.get(num, 0) + 1
        return _FakeRealBackend(name=f"pi{num}")

    monkeypatch.setattr(multicam_mod, "PiCameraBackend", _fake_pi)

    pipe = build_multicam_pipeline(_dual_config(), cameras=BOTH,
                                   mode="hardware-test")
    pipe.open()
    human = pipe.grab_human()
    ground = pipe.grab_ground()
    assert human is not None and human.simulated is False
    assert ground is not None and ground.simulated is False
    status = pipe.status()
    assert status["human"]["state"] == "ok"
    assert status["ground"]["state"] == "ok"
    assert status["human"]["resolution"] == "640x480"
    assert status["ground"]["resolution"] == "640x480"
    assert status["human"]["camera"]["num"] == 1   # USB GEMBIRD resolved
    assert status["ground"]["camera"]["num"] == 0  # OV5647 resolved
    assert built.get(0) and built.get(1)
    pipe.close()


def test_dev_mode_never_opens_real_backends():
    # Regression: in dev/simulation mode the factory must produce clearly
    # labelled simulated channels even when real cameras are enumerated.
    config = _dual_config()
    pipe = MultiCameraPipeline(config, cameras=BOTH)  # default mode=dev
    assert pipe.mode == "dev"
    assert pipe.human.status()["state"] == "ok"
    assert pipe.ground.status()["state"] == "ok"
    assert pipe.human.grab().simulated is True
    assert pipe.ground.grab().simulated is True
    pipe.close()


def test_vision_only_mode_opens_real_backends(monkeypatch):
    # The more dangerous half of the same regression: real capture used to be
    # keyed on `hardware-test` alone, so a vision-only run pulled *synthetic
    # pixels* off live glass and every spoken answer described a fake scene.
    import app.perception.vision.multicam as multicam_mod

    monkeypatch.setattr(multicam_mod, "PiCameraBackend",
                        lambda **kwargs: _FakeRealBackend(
                            name=f"pi{kwargs.get('resolved', {}).get('Num', -1)}"))
    pipe = build_multicam_pipeline(_dual_config(), cameras=BOTH, mode="vision-only")
    pipe.open()
    assert pipe.human.grab().simulated is False
    assert pipe.ground.grab().simulated is False
    pipe.close()


# --------------------------------------------------------------------------- #
# One role unavailable while the other stays healthy
# --------------------------------------------------------------------------- #


def _monkey_real_pi(monkeypatch, name: str = "pi"):
    import app.perception.vision.multicam as multicam_mod

    monkeypatch.setattr(
        multicam_mod, "PiCameraBackend",
        lambda **kwargs: _FakeRealBackend(name=name),
    )


def test_human_unavailable_ground_ok(monkeypatch):
    _monkey_real_pi(monkeypatch, name="gnd")
    config = _dual_config()
    # hardware-test with only the ground camera present.
    pipe = MultiCameraPipeline(config, cameras=[CAM_OV5647], mode="hardware-test")
    pipe.open()
    assert pipe.human.status()["state"] == "unavailable"
    assert pipe.ground.status()["state"] == "ok"
    assert pipe.human.grab() is None
    assert pipe.ground.grab() is not None
    # The human channel must NOT claim to be simulated or substitute ground.
    status = pipe.status()
    assert status["human"]["simulated"] is False
    assert status["human"]["frames_ok"] == 0
    assert status["ground"]["state"] == "ok"
    pipe.close()


def test_ground_unavailable_human_ok(monkeypatch):
    _monkey_real_pi(monkeypatch, name="usb")
    config = _dual_config()
    pipe = MultiCameraPipeline(config, cameras=[CAM_USB], mode="hardware-test")
    pipe.open()
    assert pipe.ground.status()["state"] == "unavailable"
    assert pipe.human.status()["state"] == "ok"
    assert pipe.ground.grab() is None
    assert pipe.human.grab() is not None
    pipe.close()


def test_one_camera_failure_isolated_from_other():
    config = _dual_config()
    usb_backend = _FakeRealBackend(name="usb", fail_grabs=True, auto_heal=False)
    ground_backend = _FakeRealBackend(name="gnd")
    human = CameraChannel("human", config.human_camera, backend=usb_backend,
                          simulated=False, resolved=CAM_USB)
    ground = CameraChannel("ground", config.ground_camera,
                           backend=ground_backend, simulated=False,
                           resolved=CAM_OV5647)
    human.open()
    ground.open()

    assert human.grab() is None
    assert human.status()["state"] == "failed"
    assert human.status()["frames_failed"] >= 1
    assert human.status()["frames_ok"] == 0

    frame = ground.grab()
    assert frame is not None
    assert frame.simulated is False
    assert ground.status()["state"] == "ok"
    assert ground_backend.grab_count >= 1  # failure did not leak across roles


def test_no_channel_cross_substitution_on_failure():
    config = _dual_config()
    pipe = MultiCameraPipeline(config, cameras=BOTH, mode="hardware-test")
    pipe.channels["human"] = CameraChannel(
        "human", config.human_camera,
        backend=_FakeRealBackend(fail_grabs=True, auto_heal=False),
        simulated=False, resolved=CAM_USB)
    pipe.channels["ground"] = CameraChannel(
        "ground", config.ground_camera, backend=_FakeRealBackend(name="gnd"),
        simulated=False, resolved=CAM_OV5647)
    pipe.open()

    assert pipe.human.grab() is None
    ground_frame = pipe.ground.grab()
    assert ground_frame is not None
    assert pipe.status()["human"]["state"] == "failed"
    assert pipe.status()["ground"]["state"] == "ok"
    assert pipe.status()["ground"]["frames_ok"] == 1


# --------------------------------------------------------------------------- #
# Stale frames and disabled / simulated states
# --------------------------------------------------------------------------- #


def test_stale_frame_detected():
    config = VisionConfig(
        enabled=True,
        ground_camera=CameraRoleConfig(enabled=True, camera_id="ov5647",
                                       stale_frame_ms=1000),
    )
    backend = _FakeRealBackend(name="gnd", ts_shift_ms=5000)
    channel = CameraChannel("ground", config.ground_camera, backend=backend,
                            simulated=False, resolved=CAM_OV5647)
    channel.open()
    channel.grab()
    assert channel.status()["state"] == "stale"
    assert channel.status()["ok"] is False
    assert channel.status()["last_frame_age_ms"] is not None


def test_fresh_frame_reports_ok():
    config = VisionConfig(
        enabled=True,
        human_camera=CameraRoleConfig(enabled=True, camera_id="1908:2310"),
    )
    channel = CameraChannel("human", config.human_camera,
                            backend=_FakeRealBackend(name="usb"),
                            simulated=False, resolved=CAM_USB)
    channel.open()
    frame = channel.grab()
    assert frame is not None
    assert channel.status()["state"] == "ok"


def test_disabled_role_reports_disabled():
    config = VisionConfig(enabled=True)  # neither role enabled
    pipe = MultiCameraPipeline(config, cameras=BOTH)
    pipe.open()
    assert pipe.human.status()["state"] == "disabled"
    assert pipe.ground.status()["state"] == "disabled"
    assert pipe.human.grab() is None
    assert pipe.ground.grab() is None


def test_no_camera_host_uses_labelled_simulation():
    config = _dual_config()
    pipe = MultiCameraPipeline(config, cameras=[])  # dev/no-camera host
    pipe.open()
    assert pipe.human.status()["state"] == "ok"
    assert pipe.ground.status()["state"] == "ok"
    assert pipe.human.grab().simulated is True
    assert pipe.ground.grab().simulated is True


# --------------------------------------------------------------------------- #
# Configuration validation
# --------------------------------------------------------------------------- #


def test_role_config_validation_rejects_bad_values():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        CameraRoleConfig(enabled=True, fps=-1)
    with pytest.raises(ValidationError):
        CameraRoleConfig(enabled=True, fps=0)
    with pytest.raises(ValidationError):
        CameraRoleConfig(enabled=True, width=0)
    with pytest.raises(ValidationError):
        CameraRoleConfig(enabled=True, height=-2)
    with pytest.raises(ValidationError):
        CameraRoleConfig(enabled=True, camera_num=-1)
    with pytest.raises(ValidationError):
        CameraRoleConfig(enabled=True, stale_frame_ms=0)
    with pytest.raises(ValidationError):
        CameraRoleConfig(enabled=True, exposure_us=-5)


def test_role_config_accepts_valid_values():
    cfg = CameraRoleConfig(enabled=True, camera_id="ov5647", camera_num=0)
    assert cfg.camera_id == "ov5647"
    assert cfg.camera_num == 0
    assert cfg.enabled is True
    assert cfg.width == 640 and cfg.height == 480 and cfg.fps == 15


def test_role_config_defaults_disabled_and_identity_empty():
    cfg = CameraRoleConfig()
    assert cfg.enabled is False
    assert cfg.camera_id == ""
    assert cfg.name == ""
    assert cfg.camera_num is None


# --------------------------------------------------------------------------- #
# Legacy single-camera behavior intact (OV5647 default / simulated fallback)
# --------------------------------------------------------------------------- #


def test_legacy_single_camera_backend_still_simulated():
    backend = build_camera_backend(VisionConfig(enabled=True))
    assert backend is not None
    frame = backend.grab()
    assert frame.simulated is True  # no camera on the test host
    backend.close()


def test_legacy_disabled_still_simulated():
    backend = build_camera_backend(VisionConfig(enabled=False))
    assert backend.simulated is True
    backend.close()


def test_camera_detected_still_bool():
    assert isinstance(camera_detected(), bool)


def test_pi_backend_default_targets_camera_zero():
    # Legacy PiCameraBackend keeps the default camera (0 = OV5647 on the Pi).
    backend = PiCameraBackend()
    assert backend._camera_num is None
    assert select_camera(cameras=BOTH)["Num"] == 0


# --------------------------------------------------------------------------- #
# Bounded capture (a wedged stream must never hang the perception loop)
# --------------------------------------------------------------------------- #


class _FastPicam2:
    def create_video_configuration(self, **kwargs):
        return {}

    def capture_array(self, *args):
        return np.full((48, 64, 4), 200, dtype=np.uint8)


class _StalledPicam2:
    """capture_array that never returns (simulates a wedged stream)."""

    def create_video_configuration(self, **kwargs):
        return {}

    def capture_array(self, *args):
        time.sleep(30)
        return np.zeros((48, 64, 3), dtype=np.uint8)


def test_pi_backend_grab_bounded_on_wedged_stream():
    backend = PiCameraBackend()
    backend._picam2 = _StalledPicam2()
    started = time.monotonic()
    frame = backend.grab(timeout_s=0.3)
    elapsed = time.monotonic() - started
    assert frame is None
    assert elapsed < 3.0  # bounded, not a hang
    ok, captured, failed = backend.health()
    assert ok is False and failed == 1
    backend._picam2 = None


def test_pi_backend_grab_fast_stream_returns_frame():
    backend = PiCameraBackend()
    backend._picam2 = _FastPicam2()
    frame = backend.grab(timeout_s=2.0)
    assert frame is not None
    assert frame.simulated is False
    assert frame.width == 64 and frame.height == 48
    ok, captured, failed = backend.health()
    assert ok is True and captured == 1
    backend._picam2 = None


class _ControlRejectingPicam2:
    """Rejects the FrameDurationLimits control like a UVC camera may."""

    def __init__(self):
        self.started = False
        self.last_cfg = None

    def create_video_configuration(self, **kwargs):
        if "controls" in kwargs:
            raise RuntimeError(
                "Control FrameDurationLimits is not advertised by libcamera"
            )
        self.last_cfg = kwargs
        return kwargs

    def configure(self, cfg):
        self.configured = cfg

    def stop(self):
        pass

    def start(self):
        self.started = True

    def set_controls(self, controls):
        raise RuntimeError("ExposureTime not advertised")


def test_pi_backend_configure_falls_back_without_fps_control():
    fake = _ControlRejectingPicam2()
    backend = PiCameraBackend()
    backend._picam2 = fake
    backend.configure(320, 240, 15, 0)  # must not hard-fail on missing control
    assert fake.started is True
    assert "controls" not in fake.last_cfg
    assert backend._cfg_size == (320, 240)
    fake.started = False
    backend.configure(320, 240, 15, 100)  # unsupported exposure must also pass
    assert fake.started is True
    backend._picam2 = None


def test_pi_backend_reconnect_bounded_on_wedged_device(monkeypatch):
    backend = PiCameraBackend()
    backend._picam2 = _StalledPicam2()

    def _stuck_close():
        time.sleep(30)

    monkeypatch.setattr(backend, "close", _stuck_close)
    started = time.monotonic()
    result = backend.reconnect(timeout_s=0.3)
    elapsed = time.monotonic() - started
    assert result is False
    assert elapsed < 3.0  # bounded, not a hang
    backend._picam2 = None


def test_legacy_pipeline_contract_unaffected_by_role_fields():
    from app.perception.vision.pipeline import VisionPipeline

    pipeline = VisionPipeline(VisionConfig(enabled=False))
    report = pipeline.process(pipeline._grab())
    assert report.simulated is True
    pipeline.close()
