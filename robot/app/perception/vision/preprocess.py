"""Image preprocessing for the vision pipeline (pure numpy, Pi-friendly)."""

from __future__ import annotations


def resize(frame, width: int, height: int):
    """Resize an HxWx3 uint8 frame to (height, width) via nearest sampling.

    No OpenCV dependency on the Pi path; keeps the preprocessor testable on
    the dev host. Returns a copy; frames are never mutated in place.
    """
    import numpy as np

    if frame is None or frame.size == 0:
        return frame
    src_h, src_w = frame.shape[0], frame.shape[1]
    if src_w == width and src_h == height:
        return np.ascontiguousarray(frame)
    rows = (np.linspace(0, src_h - 1, height).astype(np.int64)).clip(0, src_h - 1)
    cols = (np.linspace(0, src_w - 1, width).astype(np.int64)).clip(0, src_w - 1)
    return np.ascontiguousarray(frame[rows[:, None], cols])


def downsample(frame, max_side: int):
    """Shrink so the longer edge is at most `max_side`, keeping the aspect.

    Colour and silhouette questions do not need every pixel: sampling a
    640x480 frame at 320x240 costs a quarter of the work and the answer is the
    same. Returns the input unchanged when it is already small enough.
    """
    import numpy as np

    if frame is None or max_side <= 0:
        return frame
    arr = np.asarray(frame)
    if arr.ndim < 2:
        return frame
    src_h, src_w = arr.shape[0], arr.shape[1]
    longest = max(src_h, src_w)
    if longest <= max_side:
        return arr
    scale = max_side / float(longest)
    return resize(arr, max(1, int(round(src_w * scale))), max(1, int(round(src_h * scale))))


def to_gray(frame):
    """Luma approximation: (R*0.299 + G*0.587 + B*0.114), uint8 HxW."""
    import numpy as np

    if frame is None or frame.size == 0:
        return frame
    if frame.ndim == 3 and frame.shape[2] >= 3:
        b = frame[..., 0].astype(np.int16)
        g = frame[..., 1].astype(np.int16)
        r = frame[..., 2].astype(np.int16)
        gray = (0.114 * b + 0.587 * g + 0.299 * r).clip(0, 255).astype(np.uint8)
        return gray
    return frame


def normalize_uint8(frame, out_range: tuple[int, int] = (0, 255)) -> object:
    """Rescale to [0,255] uint8 (for float/16bit inputs or contrast stretch)."""
    import numpy as np

    if frame is None or frame.size == 0:
        return frame
    low, high = out_range
    arr = frame.astype(np.float32)
    mn, mx = float(arr.min()), float(arr.max())
    if mx - mn < 1e-6:
        arr = np.full_like(arr, low)
    else:
        arr = (arr - mn) * (high - low) / (mx - mn) + low
    return arr.clip(low, high).astype(np.uint8)


__all__ = ["downsample", "normalize_uint8", "resize", "to_gray"]
