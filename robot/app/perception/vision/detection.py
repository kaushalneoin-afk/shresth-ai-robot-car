"""Object detection abstraction for the vision pipeline.

`Detector` is the interface the scene layer consumes. Two built-ins:

- `ActiveDetector` (simulated): returns deterministic synthetic detections from
  the SIMULATED frame's moving gradient. Clearly labelled simulated.
- `MotionDetector`: a lightweight, no-model background-difference detector that
  flags regions where the (resized, gray) frame changed vs a running mean.
  This is the default "lightweight local model": pure numpy, runs comfortably
  on a Raspberry Pi, no heavy deps.

Model configuration happens in `detector_from_config`; models are swappable
without touching the pipeline. The abstraction never touches motors.
"""

from __future__ import annotations

from app.perception.vision.models import Detection


class Detector:
    """Interface. `detect(array)` returns raw detections for one frame."""

    simulated: bool = True

    def detect(self, array) -> list[Detection]:
        raise NotImplementedError

    def available(self) -> bool:
        """Whether the backing model/backend is present and usable."""
        return True


class ActiveDetector(Detector):
    """Deterministic simulated detector: emits a moving blob per frame.

    SIMULATED only — used when no camera/model is present so the full vision
    stack (tracking/counting/scene) is testable end-to-end on the dev host.
    """

    simulated = True

    def __init__(self, n_blobs: int = 1) -> None:
        self.n_blobs = n_blobs

    def detect(self, array) -> list[Detection]:
        h, w = (array.shape[0], array.shape[1]) if getattr(array, "shape", ()) else (480, 640)
        out: list[Detection] = []
        for i in range(self.n_blobs):
            cx = 0.15 + 0.7 * ((i + 0.5) / max(1, self.n_blobs))
            cy = 0.25 + 0.5 * ((i % 2) * 0.5)
            bw, bh = 0.12, 0.18
            out.append(
                Detection(
                    class_id="sim_blob",
                    confidence=0.6 + 0.05 * i,
                    x_min=max(0.0, cx - bw / 2),
                    y_min=max(0.0, cy - bh / 2),
                    x_max=min(1.0, cx + bw / 2),
                    y_max=min(1.0, cy + bh / 2),
                    simulated=True,
                )
            )
        return out


class MotionDetector(Detector):
    """Background-difference detector: flags changed regions as detection boxes.

    Lightweight and dependency-free (numpy only). Computes the absolute
    difference between a running mean gray frame and the current gray frame,
    thresholds it, then groups changed pixels into bounding boxes via a simple
    projection/row-clustering pass.
    """

    simulated = False

    def __init__(
        self,
        difference_threshold: int = 16,
        min_area_norm: float = 0.001,
        max_boxes: int = 5,
        learning_rate: float = 0.05,
    ) -> None:
        self.difference_threshold = difference_threshold
        self.min_area_norm = min_area_norm
        self.max_boxes = max_boxes
        self.learning_rate = learning_rate
        self._background = None

    def available(self) -> bool:
        return True

    def detect(self, array) -> list[Detection]:
        import numpy as np

        gray = self._gray(array)
        if self._background is None:
            self._background = gray.copy()
            return []
        diff = np.abs(gray.astype(np.int16) - self._background.astype(np.int16))
        mask = diff > self.difference_threshold
        self._background = (
            self._background * (1 - self.learning_rate) + gray * self.learning_rate
        ).astype(np.uint8)

        if not mask.any():
            return []
        rows, cols = np.where(mask)
        h, w = mask.shape
        boxes = self._cluster(rows, cols, h, w)
        detections: list[Detection] = []
        for x_min, y_min, x_max, y_max in boxes:
            area = (x_max - x_min) * (y_max - y_min)
            if area < self.min_area_norm:
                continue
            detections.append(
                Detection(
                    class_id="motion",
                    confidence=0.5,
                    x_min=x_min,
                    y_min=y_min,
                    x_max=x_max,
                    y_max=y_max,
                    simulated=False,
                )
            )
            if len(detections) >= self.max_boxes:
                break
        return detections

    def _gray(self, array):
        from app.perception.vision.preprocess import to_gray

        gray = to_gray(array)
        if gray is None or gray.size == 0:
            import numpy as np

            return np.zeros((240, 320), dtype=np.uint8)
        return gray

    def _cluster(
        self, rows, cols, h: int, w: int
    ) -> list[tuple[float, float, float, float]]:  # noqa: C901 - explicit clustering
        """Group changed pixels into normalized boxes with a row-band pass."""
        import numpy as np

        r_min, r_max = int(rows.min()), int(rows.max())
        row_counts = np.bincount(rows - r_min, minlength=(r_max - r_min + 1)).astype(np.float32)
        # smooth, then find contiguous bands above a threshold
        kernel = np.ones(3, dtype=np.float32) / 3.0
        padded = np.pad(row_counts, (1, 1), mode="edge")
        row_counts = np.convolve(padded, kernel, mode="same")[1:-1]
        threshold = max(1.0, row_counts.mean() * 0.5)

        bands: list[tuple[int, int]] = []
        start = None
        for idx, count in enumerate(row_counts):
            if count > threshold and start is None:
                start = r_min + idx
            elif count <= threshold and start is not None:
                bands.append((start, r_min + idx))
                start = None
        if start is not None:
            bands.append((start, r_max))
        if not bands:
            bands = [(r_min, r_max)]

        out: list[tuple[float, float, float, float]] = []
        for y0, y1 in bands:
            sel = (rows >= y0) & (rows <= y1)
            if not sel.any():
                continue
            xs = cols[sel]
            x_min, x_max = int(xs.min()) / w, (int(xs.max()) + 1) / w
            y_min, y_max = y0 / h, (y1 + 1) / h
            out.append((x_min, y_min, x_max, y_max))
        return out


def detector_from_config(
    model_name: str,
    confidence_threshold: float = 0.4,
    *,
    onnx_model_path: str = "",
    input_size: int = 640,
    threads: int = 2,
) -> Detector:
    """Model registry: `simulated` (default), `motion`, or `onnx`. Extensible."""
    name = (model_name or "simulated").lower()
    if name == "motion":
        return MotionDetector()
    if name == "simulated":
        return ActiveDetector(n_blobs=1)
    if name in ("onnx", "yolo", "yolo11n", "yolov8n"):
        # Imported lazily: the runtime is only present on the Pi path.
        from app.perception.vision.onnxdetect import OnnxDetector

        if not onnx_model_path:
            raise ValueError("detection_model 'onnx' needs vision.onnx_model_path")
        return OnnxDetector(
            onnx_model_path, input_size=input_size, conf_thr=confidence_threshold,
            threads=threads,
        )
    raise ValueError(f"unknown detection model: {model_name!r}")


__all__ = [
    "ActiveDetector",
    "Detector",
    "MotionDetector",
    "detector_from_config",
]
