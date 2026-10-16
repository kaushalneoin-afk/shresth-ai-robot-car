"""Vision pipeline: the production computer-vision subsystem.

Runs capture -> preprocess -> detect -> track -> count -> scene on every
frame, emitting the structured `PerceptionReport`. Reconnect/health logic
lives at the camera layer and is surfaced in the report's `health` field.

This module contains NO motor logic — it produces data for navigation/mission
layers only (AGENTS.md safety rule).
"""

from __future__ import annotations

from app.config.models import VisionConfig
from app.perception.vision.camera import build_camera_backend
from app.perception.vision.counting import ObjectCounter
from app.perception.vision.detection import Detector, detector_from_config
from app.perception.vision.models import FrameHealth, PerceptionReport
from app.perception.vision.monitor import Monitor
from app.perception.vision.preprocess import resize
from app.perception.vision.scene import analyze_frame
from app.perception.vision.tracking import Tracker


class VisionPipeline:
    """Owns the camera backend, detector, tracker, counter, and monitor.

    `process(frame)` is the per-frame entry point; `run(limit=None)` drives a
    live loop (used by scripts/diagnostics). `close()` releases the camera.
    """

    def __init__(self, config: VisionConfig) -> None:
        self.config = config
        self._camera = build_camera_backend(config)
        self.detector: Detector = detector_from_config(
            config.detection_model,
            config.confidence_threshold,
            onnx_model_path=config.onnx_model_path,
            input_size=config.detection_input_size,
            threads=config.detection_threads,
        )
        self.tracker = Tracker()
        self.counter = ObjectCounter()
        self.monitor = Monitor()
        self._health: FrameHealth | None = None

    # -- capture helpers ---------------------------------------------------

    @property
    def simulated(self) -> bool:
        return self._camera.simulated or self.detector.simulated

    def open(self) -> None:
        self._camera.open()
        self._camera.configure(
            self.config.width,
            self.config.height,
            self.config.fps,
            self.config.exposure_us,
        )

    def close(self) -> None:
        self._camera.close()

    def health(self) -> FrameHealth:
        if self._health is not None:
            return self._health
        ok, ok_count, fail_count = self._camera.health()
        return FrameHealth(
            ok=ok,
            frames_captured=ok_count,
            frames_failed=fail_count,
            fps=round(self.monitor.fps(), 2),
            simulated=self.simulated,
        )

    def _grab(self):
        """Grab a frame, attempting reconnect on failure (bounded)."""
        frame = self._camera.grab()
        if frame is not None:
            return frame
        attempts = 0
        while attempts < max(1, self.config.reconnect_attempts):
            self._camera.reconnect()
            frame = self._camera.grab()
            if frame is not None:
                return frame
            attempts += 1
        return None

    # -- per-frame processing ----------------------------------------------

    def process(self, frame) -> PerceptionReport:
        ok, ok_count, fail_count = self._camera.health()
        health = FrameHealth(
            ok=ok or frame is not None,
            frames_captured=ok_count,
            frames_failed=fail_count,
            fps=round(self.monitor.fps(), 2),
            simulated=self.simulated,
        )
        if frame is None or not hasattr(frame, "array"):
            self._health = health
            return analyze_frame(
                [], self.counter.counts(), health=health, simulated=self.simulated
            )
        self.monitor.tick()
        resized = resize(frame.array, self.config.width, self.config.height)
        detections = self.detector.detect(resized)
        if self.simulated:
            # Truthfulness: a simulated camera source means every detection
            # derived from it is simulated, regardless of the model backend.
            for det in detections:
                det.simulated = True
        tracked = self.tracker.update(detections)
        counts = self.counter.update(tracked)
        report = analyze_frame(
            tracked,
            counts,
            confidence_threshold=self.config.confidence_threshold,
            health=health,
            simulated=self.simulated,
        )
        self._health = health
        return report

    # -- live loop ----------------------------------------------------------

    def run(self, limit: int | None = None):
        """Yield live PerceptionReports. `limit=None` runs forever."""
        if not getattr(self._camera, "_opened", False):
            self.open()
        yielded = 0
        try:
            while limit is None or yielded < limit:
                frame = self._grab()
                if frame is None:
                    yield self.process(None)
                    continue
                report = self.process(frame)
                yield report
                yielded += 1
        finally:
            self.close()


def build_pipeline(config: VisionConfig) -> VisionPipeline:
    """Entry point for scripts/controllers; mirrors hardware factory pattern."""
    return VisionPipeline(config)


__all__ = ["VisionPipeline", "build_pipeline"]
