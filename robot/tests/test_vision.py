"""Vision subsystem tests: models, camera, detection, tracking, counting,
scene, pipeline, and the simulated controller.

All tests are SIMULATED / deterministic — no camera, no network, no motors.
"""

from __future__ import annotations

import numpy as np
import pytest

from app.config.models import VisionConfig
from app.controllers.registry import build_controllers
from app.perception.vision.camera import (
    PiCameraBackend,
    SimulatedCameraBackend,
    build_camera_backend,
    camera_detected,
)
from app.perception.vision.counting import ObjectCounter
from app.perception.vision.detection import ActiveDetector, MotionDetector
from app.perception.vision.models import Detection, PerceptionReport
from app.perception.vision.pipeline import VisionPipeline
from app.perception.vision.preprocess import downsample, resize, to_gray
from app.perception.vision.scene import analyze_frame
from app.perception.vision.tracking import Tracker, iou


def _frame(h: int = 60, w: int = 80) -> np.ndarray:
    y, x = np.mgrid[0:h, 0:w]
    shade = ((np.sin(x / 8.0) + 1) * 127).astype(np.uint8)
    u = ((np.cos(y / 6.0) + 1) * 127).astype(np.uint8)
    return np.stack([shade, u, (shade + u) // 2], axis=-1)


def _det(class_id="person", cx=0.5, cy=0.5, conf=0.9, track_id=None, simulated=False):
    return Detection(
        class_id=class_id, confidence=conf,
        x_min=cx - 0.1, y_min=cy - 0.1, x_max=cx + 0.1, y_max=cy + 0.1,
        track_id=track_id, simulated=simulated,
    )


# --------------------------------------------------------------------------- #
# Models / contract
# --------------------------------------------------------------------------- #


class TestPerceptionContract:
    def test_report_dict_has_documented_keys(self):
        report = PerceptionReport(simulated=True)
        data = report.to_dict()
        assert set(data) == {"objects", "obstacles", "people",
                             "tracked_objects", "scene_description", "confidence",
                             "simulated"}

    def test_to_dict_nested_detection_schema(self):
        det = _det(track_id=3, simulated=False)
        data = PerceptionReport(
            objects=[det],
            obstacles=[det],
            people=[det],
            tracked_objects=[det],
            scene_description="1 person",
            confidence=0.9,
            simulated=False,
        ).to_dict()
        out = data["objects"][0]
        assert out["class"] == "person"
        assert out["confidence"] == 0.9
        assert out["bbox"] == [0.4, 0.4, 0.6, 0.6]
        assert out["track_id"] == 3
        assert out["simulated"] is False

    def test_health_optional_and_serialized_as_None(self):
        report = PerceptionReport(simulated=True)
        assert report.health is None
        assert "health" not in report.to_dict()


# --------------------------------------------------------------------------- #
# Preprocessing (pure numpy)
# --------------------------------------------------------------------------- #


class TestPreprocess:
    def test_resize_preserves_dtype_and_channels(self):
        resized = resize(_frame(60, 80), 40, 30)
        assert resized.shape == (30, 40, 3)
        assert resized.dtype == np.uint8

    def test_to_gray_output_shape(self):
        gray = to_gray(_frame(24, 32))
        assert gray.shape == (24, 32)
        assert gray.dtype == np.uint8

    def test_downsample_bounds_the_longer_edge(self):
        small = downsample(_frame(480, 640), 320)
        assert small.shape[:2] == (240, 320)
        # Already-small frames are returned untouched, not upscaled.
        assert downsample(_frame(100, 120), 320).shape[:2] == (100, 120)
        assert downsample(_frame(100, 120), 0).shape[:2] == (100, 120)


# --------------------------------------------------------------------------- #
# Camera backends
# --------------------------------------------------------------------------- #


class TestCamera:
    def test_simulated_backend_marks_frames_simulated(self):
        backend = SimulatedCameraBackend()
        backend.open()
        backend.configure(64, 48, 10, 0)
        frame = backend.grab()
        assert frame is not None
        assert frame.array.shape == (48, 64, 3)
        assert frame.simulated is True
        backend.close()

    def test_simulated_backend_from_config_when_not_enabled(self):
        config = VisionConfig(enabled=False)
        backend = build_camera_backend(config)
        assert backend.simulated is True

    def test_camera_detection_probe_safe(self):
        # Returns a bool and never raises regardless of host.
        assert isinstance(camera_detected(), bool)

    def test_pi_backend_open_is_idempotent(self, monkeypatch):
        # Regression: build_camera_backend opens+configures; Pipeline.run()
        # also calls open(). A second Picamera2 while the first is running
        # raises "Camera in Running state trying acquire()".
        opens = []

        class _FakePicam2:
            def __init__(self, camera_num=0):
                opens.append(1)

            def close(self):
                pass

            def stop(self):
                pass

            def create_video_configuration(self, **kwargs):
                return {}

            def configure(self, config):
                pass

            def start(self):
                pass

            def set_controls(self, controls):
                pass

        import sys
        import types

        fake = types.ModuleType("picamera2")
        fake.Picamera2 = _FakePicam2
        monkeypatch.setitem(sys.modules, "picamera2", fake)
        backend = PiCameraBackend()
        backend.open()
        backend.configure(64, 48, 10, 0)
        backend.open()  # second open must NOT create another instance
        assert len(opens) == 1
        assert backend.health() == (True, 0, 0)
        backend.close()


# --------------------------------------------------------------------------- #
# Detection
# --------------------------------------------------------------------------- #


class TestDetection:
    def test_active_detector_is_simulated_and_emits_boxes(self):
        det = ActiveDetector(n_blobs=1).detect(_frame())
        assert len(det) == 1
        assert det[0].simulated is True
        assert det[0].class_id == "sim_blob"

    def test_motion_detector_no_detection_on_static_frame(self):
        detector = MotionDetector()
        frame = _frame()
        assert detector.detect(frame) == []
        assert detector.detect(frame) == []  # stable background -> no motion

    def test_motion_detector_flags_change(self):
        detector = MotionDetector(learning_rate=0.0)
        base = _frame()
        detector.detect(base)
        shifted = base.copy()
        shifted[20:30, 30:45] = 255
        detections = detector.detect(shifted)
        assert detections
        assert detections[0].simulated is False

    def test_unknown_model_raises(self):
        from app.perception.vision.detection import detector_from_config

        with pytest.raises(ValueError):
            detector_from_config("not-a-model")


# --------------------------------------------------------------------------- #
# Tracking / counting
# --------------------------------------------------------------------------- #


class TestTrackingCounting:
    def test_iou_identical_boxes_is_1(self):
        assert iou((0.1, 0.1, 0.9, 0.9), (0.1, 0.1, 0.9, 0.9)) == pytest.approx(1.0)

    def test_iou_disjoint_is_0(self):
        assert iou((0.0, 0.0, 0.1, 0.1), (0.9, 0.9, 1.0, 1.0)) == 0.0

    def test_tracker_persists_id_across_frames(self):
        tracker = Tracker(iou_threshold=0.2)
        a = _det(cx=0.5, track_id=None)
        b = _det(cx=0.51, track_id=None)
        first = tracker.update([a])
        second = tracker.update([b])
        assert first[0].track_id is not None
        assert first[0].track_id == second[0].track_id

    def test_tracker_drops_stale_tracks(self):
        tracker = Tracker(iou_threshold=0.2, max_unmatched=2)
        a = _det(cx=0.5, track_id=None)
        tracker.update([a])
        tracker.update([])  # unmatched
        tracker.update([])  # unmatched
        assert tracker.active_count() == 0

    def test_counter_counts_unique_ids_once(self):
        counter = ObjectCounter()
        d1, d2 = _det(track_id=1), _det(track_id=2)
        counter.update([d1, d2])
        counter.update([d1])  # same id already seen
        counts = counter.counts()
        assert counts.active["person"] == 1
        assert counts.seen["person"] == 2


# --------------------------------------------------------------------------- #
# Scene analysis
# --------------------------------------------------------------------------- #


class TestScene:
    def test_analyze_empty(self):
        report = analyze_frame([], ObjectCounter().counts(), simulated=True)
        assert report.objects == []
        assert report.confidence == 0.0
        assert report.scene_description == "empty scene, 0 tracked (simulated)"

    def test_analyze_empty_real_has_no_sim_tag(self):
        report = analyze_frame([], ObjectCounter().counts(), simulated=False)
        assert report.simulated is False
        assert report.scene_description == "empty scene, 0 tracked"

    def test_analyze_person_and_obstacle_split(self):
        person = _det(class_id="person", track_id=1)
        obstacle = _det(class_id="obstacle", track_id=2)
        counter = ObjectCounter()
        counter.update([person, obstacle])
        report = analyze_frame([person, obstacle], counter.counts())
        assert [d.class_id for d in report.people] == ["person"]
        assert [d.class_id for d in report.obstacles] == ["obstacle"]
        assert len(report.tracked_objects) == 2

    def test_analyze_filters_by_confidence(self):
        low = _det(conf=0.2, track_id=1)
        report = analyze_frame([low], ObjectCounter().counts(),
                               confidence_threshold=0.4)
        assert report.objects == []

    def test_report_simulated_flag_follows_detections(self):
        simulated = _det(track_id=1, simulated=True)
        real = _det(track_id=2, simulated=False)
        report = analyze_frame([simulated], ObjectCounter().counts())
        assert report.simulated is True
        report = analyze_frame([real], ObjectCounter().counts())
        assert report.simulated is False


# --------------------------------------------------------------------------- #
# Pipeline + controller
# --------------------------------------------------------------------------- #


class TestPipeline:
    def test_process_simulated_frame_end_to_end(self):
        pipeline = VisionPipeline(VisionConfig(enabled=False))
        frame = pipeline._grab()
        report = pipeline.process(frame)
        assert isinstance(report, PerceptionReport)
        # Simulated detector emits one blob; the active detector allows it.
        assert report.objects
        assert report.simulated is True
        assert report.health is not None
        pipeline.close()

    def test_run_limited_loop_closes_cleanly(self):
        pipeline = VisionPipeline(VisionConfig(enabled=False))
        reports = list(pipeline.run(limit=3))
        assert len(reports) == 3

    def test_simulated_camera_forces_simulated_detections(self):
        # A simulated camera source must never produce a 'real' labelled
        # detection, even when the detector backend is real (truthfulness).
        cfg = VisionConfig(enabled=False, detection_model="motion")
        pipeline = VisionPipeline(cfg)
        assert pipeline.simulated is True
        pipeline.open()
        for _ in range(4):
            frame = pipeline._grab()
            report = pipeline.process(frame)
            assert report.simulated is True
        pipeline.close()

    def test_controller_perceives_documented_contract(self):
        pipeline = VisionPipeline(VisionConfig(enabled=False))
        controller = _SimVisionControllerHarness(pipeline)
        data = controller.perceive()
        assert set(data) == {"objects", "obstacles", "people",
                             "tracked_objects", "scene_description", "confidence",
                             "simulated"}
        assert data["simulated"] is True
        controller.stop()

    def test_registry_builds_vision_controller(self, tmp_path):
        from app.config.loader import load_hardware_config, load_robot_config
        from app.hardware.factory import build_hardware

        cfg = load_robot_config()
        cfg.mode = "simulation"
        hw_cfg = load_hardware_config()
        hw = build_hardware(cfg, hw_cfg)
        registry = build_controllers(cfg, hw_cfg, hw, None, tmp_path)
        assert registry.vision is not None
        assert registry.vision.simulated is True
        registry.start()
        report = registry.vision.report()
        assert isinstance(report, dict)
        registry.safe_shutdown()


class _SimVisionControllerHarness:
    """Minimal harness so tests don't need the full controller surface."""

    def __init__(self, pipeline: VisionPipeline) -> None:
        from app.controllers.simulated import SimVisionController

        self._inner = SimVisionController(pipeline=pipeline)

    def perceive(self) -> dict:
        return self._inner.perceive()

    def stop(self) -> None:
        self._inner.stop()
