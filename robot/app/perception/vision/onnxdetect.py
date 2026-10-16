"""Small ONNX object detector (YOLO-nano class) for the Pi's CPU-only runtime.

Why this exists: the VLM path on this board takes minutes per look, so any
question with a bounded answer set (is there a person, what objects are in
front of me) must be answered without it. This module runs a COCO-trained nano
detector through ONNX Runtime's CPUExecutionProvider, which the board can do in
under a second (measured 2026-10-16: 849-940 ms at 640 px, 4 threads).

The decode is deliberately split out as pure numpy (`decode_yolo`) so the
geometry is testable without a model file or the runtime installed.

Labels come from the model's trained class list only: an object the model does
not know is reported as "nothing recognised", never invented, and the vision
language model is not asked to fill the gap here.

Safety: perception only. Emits `Detection` records; no motor path (AGENTS.md).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.perception.vision.detection import Detector
from app.perception.vision.models import Detection

# COCO 80 in the order ultralytics exports use (index == class id).
COCO_CLASSES: tuple[str, ...] = (
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train",
    "truck", "boat", "traffic light", "fire hydrant", "stop sign",
    "parking meter", "bench", "bird", "cat", "dog", "horse", "sheep", "cow",
    "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella", "handbag",
    "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball", "kite",
    "baseball bat", "baseball glove", "skateboard", "surfboard",
    "tennis racket", "bottle", "wine glass", "cup", "fork", "knife", "spoon",
    "bowl", "banana", "apple", "sandwich", "orange", "broccoli", "carrot",
    "hot dog", "pizza", "donut", "cake", "chair", "couch", "potted plant",
    "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote",
    "keyboard", "cell phone", "microwave", "oven", "toaster", "sink",
    "refrigerator", "book", "clock", "vase", "scissors", "teddy bear",
    "hair drier", "toothbrush",
)


@dataclass(frozen=True)
class Letterbox:
    """How an image was fitted into the model's square input, in pixels."""

    scale: float
    pad_x: float
    pad_y: float
    orig_w: int
    orig_h: int


def _resize(array, width: int, height: int):
    """Bilinear resize via cv2 when present, nearest-neighbour numpy otherwise."""
    try:
        import cv2

        return cv2.resize(array, (width, height))
    except Exception:  # noqa: BLE001 - cv2 is optional on every platform
        from app.perception.vision.preprocess import resize

        return resize(array, width, height)


def letterbox(array, size: int) -> tuple[object, Letterbox]:
    """Fit an HxWx3 image into size x size with 114-grey padding, return blob.

    Returns the float32 NCHW blob in [0,1] RGB plus the geometry needed to map
    boxes back to the original image.
    """
    import numpy as np

    h, w = int(array.shape[0]), int(array.shape[1])
    scale = min(size / h, size / w)
    new_w, new_h = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    pad_x = (size - new_w) / 2.0
    pad_y = (size - new_h) / 2.0
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    top, left = int(round(pad_y)), int(round(pad_x))
    canvas[top : top + new_h, left : left + new_w] = _resize(array, new_w, new_h)
    if canvas.ndim == 3 and canvas.shape[2] == 3:
        canvas = canvas[:, :, ::-1]  # BGR(A) capture -> RGB model input
    blob = np.ascontiguousarray(canvas.transpose(2, 0, 1).astype(np.float32) / 255.0)
    return blob[None], Letterbox(scale, pad_x, pad_y, w, h)


def _to_iou_layout(arr):
    """Return detections as [anchors, 4 + classes]; handles either export."""
    import numpy as np

    arr = np.asarray(arr)
    if arr.ndim == 3:
        arr = arr[0]
    if arr.ndim != 2:
        return np.zeros((0, 0), dtype=np.float32)
    if arr.shape[0] < arr.shape[1]:
        arr = arr.T  # [classes+4, anchors] -> [anchors, classes+4]
    return arr


def _scores(arr):
    """Class scores, folding in objectness for the 85-column (v5-style) export."""
    if arr.shape[1] == 85:
        return arr[:, 5:] * arr[:, 4:5]
    return arr[:, 4:]


def _nms(boxes: list[list[float]], scores: list[float], iou_thr: float) -> list[int]:
    """Greedy score-ordered suppression; returns kept indices."""
    order = sorted(range(len(boxes)), key=lambda i: -scores[i])
    kept: list[int] = []
    for i in order:
        if any(_iou(boxes[i], boxes[j]) >= iou_thr for j in kept):
            continue
        kept.append(i)
    return kept


def _iou(a, b) -> float:
    inter = max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(
        0.0, min(a[3], b[3]) - max(a[1], b[1])
    )
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def _pixel_boxes(arr, input_size: int):
    """Return the 4 box channels in letterbox pixels.

    Ultralytics exports emit pixel coordinates, but some community ONNX files
    divide by the input size and emit 0..1 fractions of the letterboxed frame.
    Feeding those through the pixel path collapses every box to nothing, so the
    difference is detected here rather than assumed.
    """
    import numpy as np

    coords = np.asarray(arr[:, :4], dtype=np.float32)
    if input_size > 2 and float(coords.max(initial=0.0)) <= 1.5:
        return coords * float(input_size)
    return coords


def decode_yolo(
    raw,
    box: Letterbox,
    *,
    conf_thr: float = 0.35,
    iou_thr: float = 0.45,
    class_names: tuple[str, ...] = COCO_CLASSES,
    max_detections: int = 20,
    input_size: int = 640,
) -> list[Detection]:
    """Turn one raw model output into normalized `Detection` records.

    Accepts `[1, 4+nc, anchors]`, `[1, anchors, 4+nc]`, the 85-column
    objectness export, and pixel or 0..1 box channels. Boxes are
    un-letterboxed and clipped to the frame, so callers get coordinates in the
    original image's 0..1 space.
    """
    import numpy as np

    arr = _to_iou_layout(raw)
    if arr.shape[0] == 0 or arr.shape[1] < 5:
        return []
    scores = np.asarray(_scores(arr), dtype=np.float32)
    coords = _pixel_boxes(arr, input_size)
    best = scores.max(axis=1)
    candidates = np.nonzero(best > conf_thr)[0]
    if candidates.size == 0:
        return []
    # Keep the strongest few before the (python) suppression loop.
    candidates = candidates[np.argsort(-best[candidates])[: 4 * max_detections]]
    boxes: list[list[float]] = []
    for i in candidates:
        cx, cy, w, h = (float(coords[i, j]) for j in range(4))
        x0 = (cx - w / 2.0 - box.pad_x) / box.scale
        y0 = (cy - h / 2.0 - box.pad_y) / box.scale
        x1 = (cx + w / 2.0 - box.pad_x) / box.scale
        y1 = (cy + h / 2.0 - box.pad_y) / box.scale
        boxes.append([x0, y0, x1, y1])
    kept = _nms(boxes, [float(best[int(i)]) for i in candidates], iou_thr)
    out: list[Detection] = []
    for k in kept[:max_detections]:
        i = int(candidates[k])
        x0, y0, x1, y1 = boxes[k]
        cls = int(scores[i].argmax())
        out.append(
            Detection(
                class_id=(
                    class_names[cls] if cls < len(class_names) else f"class_{cls}"
                ),
                confidence=round(float(best[i]), 4),
                x_min=_clip01(x0 / box.orig_w),
                y_min=_clip01(y0 / box.orig_h),
                x_max=_clip01(x1 / box.orig_w),
                y_max=_clip01(y1 / box.orig_h),
                simulated=False,
            )
        )
    return out


def _clip01(value: float) -> float:
    return 0.0 if value < 0.0 else (1.0 if value > 1.0 else round(value, 6))


class OnnxDetector(Detector):
    """YOLO-nano detector on ONNX Runtime's CPU provider, loaded on first use.

    The session is built lazily and kept: model loading is the expensive part
    (hundreds of ms to seconds), and a continuous vision loop must not pay it
    per question.
    """

    simulated = False

    def __init__(
        self,
        model_path: str | Path,
        *,
        input_size: int = 640,
        conf_thr: float = 0.35,
        iou_thr: float = 0.45,
        threads: int = 1,
        class_names: tuple[str, ...] = COCO_CLASSES,
    ) -> None:
        self.model_path = str(Path(model_path).expanduser())
        self.input_size = int(input_size)
        self.conf_thr = float(conf_thr)
        self.iou_thr = float(iou_thr)
        self.threads = int(threads)
        self.class_names = tuple(class_names)
        self._session = None
        self._feed_name = ""
        self.load_time_s: float | None = None
        self.last_infer_ms: float = 0.0

    # -- runtime ------------------------------------------------------------

    def load_error(self) -> str:
        """Why this model cannot run yet, or "" when it can. Never loads anything.

        `available()` alone cannot tell an operator what to fix: a missing file
        and an unimportable runtime look identical from a boolean, and the status
        screen shows the sentence.
        """
        error = self._session_error()
        if error:
            return error
        if not Path(self.model_path).exists():
            return f"onnx model not found: {self.model_path}"
        return ""

    def available(self) -> bool:
        return not self.load_error()

    def _session_error(self) -> str | None:
        try:
            import onnxruntime  # noqa: F401
        except Exception as exc:  # noqa: BLE001 - optional dependency
            return f"onnxruntime not importable: {exc}"
        return None

    def load(self):
        """Create (once) and return the inference session."""
        if self._session is not None:
            return self._session
        error = self._session_error()
        if error is not None:
            raise RuntimeError(error)
        if not Path(self.model_path).exists():
            raise FileNotFoundError(f"onnx model not found: {self.model_path}")
        import time

        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = self.threads
        options.inter_op_num_threads = 1
        options.log_severity_level = 3
        started = time.perf_counter()
        self._session = ort.InferenceSession(
            self.model_path, options, providers=["CPUExecutionProvider"]
        )
        self.load_time_s = round(time.perf_counter() - started, 3)
        self._feed_name = self._session.get_inputs()[0].name
        fixed = self._session.get_inputs()[0].shape
        # A static-axis export pins the input size; honour it over config.
        if len(fixed) == 4 and isinstance(fixed[2], int) and fixed[2] > 0:
            self.input_size = int(fixed[2])
        return self._session

    def close(self) -> None:
        self._session = None

    # -- Detector contract ---------------------------------------------------

    def detect(self, array) -> list[Detection]:
        if array is None or getattr(array, "size", 0) == 0:
            return []
        import time

        session = self.load()
        blob, box = letterbox(array, self.input_size)
        started = time.perf_counter()
        raw = session.run(None, {self._feed_name: blob})[0]
        self.last_infer_ms = round((time.perf_counter() - started) * 1000.0, 1)
        return decode_yolo(
            raw,
            box,
            conf_thr=self.conf_thr,
            iou_thr=self.iou_thr,
            class_names=self.class_names,
            input_size=self.input_size,
        )


__all__ = [
    "COCO_CLASSES",
    "Letterbox",
    "OnnxDetector",
    "decode_yolo",
    "letterbox",
]
