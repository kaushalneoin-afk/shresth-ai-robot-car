"""Deterministic colour reading: "what colour is this?" without any model.

Colour questions have a bounded answer set and a physical ground truth, so they
are answered by histogram arithmetic in single-digit milliseconds rather than by
a vision language model that costs seconds to minutes and may name something
that is not there.

The maths is deliberately plain numpy (hue/saturation/value computed by hand):
the Pi path must not depend on OpenCV being installed, and the same numbers have
to be reproducible in a unit test on any host.

Honesty rules:
- Too few pixels in the sampled region, or a flat/exhausted image, is reported
  as `unknown` with `confident=False`. It is never guessed.
- Achromatic pixels (white / grey / black) are decided on saturation and value,
  not hue, because a low-saturation pixel's hue is noise.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# Named hue bands in degrees. Red wraps, so it is handled by the band edges.
HUE_BANDS: tuple[tuple[str, float, float], ...] = (
    ("red", 345.0, 15.0),
    ("orange", 15.0, 40.0),
    ("yellow", 40.0, 70.0),
    ("green", 70.0, 170.0),
    ("cyan", 170.0, 200.0),
    ("blue", 200.0, 260.0),
    ("purple", 260.0, 290.0),
    ("pink", 290.0, 345.0),
)

COLOUR_NAMES: tuple[str, ...] = tuple(name for name, _, _ in HUE_BANDS)

# Indoor lighting pushes "white" up to a fair saturation; these were the values
# that separated a white wall from a coloured object on the bench camera.
ACHROMATIC_SATURATION = 0.22
WHITE_VALUE = 0.62
BLACK_VALUE = 0.24


@dataclass
class ColourRead:
    """What the pixels say, with enough detail to express uncertainty."""

    name: str
    fraction: float  # share of sampled pixels agreeing, 0..1
    saturation: float
    value: float
    samples: int
    confident: bool = True
    simulated: bool = False

    def spoken(self) -> str:
        if not self.confident or self.name == "unknown":
            return "I cannot tell the colour from what I can see."
        return f"It looks {self.name}."


def hsv_channels(array):
    """Compute hue (degrees), saturation and value from a BGR(A) uint8 image.

    Channel order follows the rest of the vision package: picamera2 hands over
    XBGR8888 and OpenCV reads BGR, so index 0 is blue (`preprocess.to_gray`
    makes the same assumption).
    """
    import numpy as np

    arr = np.asarray(array)
    if arr.ndim == 3 and arr.shape[2] >= 3:
        arr = arr[:, :, :3]
    arr = arr.astype(np.float32) / 255.0
    if arr.ndim == 2:
        arr = arr[:, :, None]
    blue, green, red = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    cmax = arr.max(axis=2)
    cmin = arr.min(axis=2)
    delta = cmax - cmin

    hue = np.zeros_like(cmax)
    mask = delta > 1e-6
    # Only grey pixels have a zero denominator; substituting 1 keeps the divide
    # warning-free and the masked-out results are discarded anyway.
    safe = np.where(mask, delta, 1.0)
    idx = np.argmax(arr, axis=2)
    sector_r = mask & (idx == 2)
    sector_g = mask & (idx == 1)
    sector_b = mask & (idx == 0)
    hue[sector_r] = (60.0 * ((green - blue) / safe) % 360.0)[sector_r]
    hue[sector_g] = (60.0 * ((blue - red) / safe) + 120.0)[sector_g]
    hue[sector_b] = (60.0 * ((red - green) / safe) + 240.0)[sector_b]

    saturation = np.where(cmax > 1e-6, delta / np.maximum(cmax, 1e-6), 0.0)
    return hue, saturation, cmax


def _shifted_bands() -> tuple[tuple[str, ...], list[float]]:
    """Turn the wrap-around band table into monotonic edges for `searchsorted`.

    Red spans 345..15, so hues at or above 345 are shifted by -360 and the band
    becomes -15..15. Everything else keeps its range.
    """
    ordered: list[tuple[str, float, float]] = []
    for name, low, high in HUE_BANDS:
        ordered.append((name, low - 360.0 if low > high else low, high))
    ordered.sort(key=lambda band: band[1])
    labels = tuple(name for name, _, _ in ordered)
    edges = [band[1] for band in ordered] + [ordered[-1][2]]
    return labels, edges


BAND_LABELS, BAND_EDGES = _shifted_bands()


def _shift(hue):
    return hue - 360.0 if hue >= 345.0 else hue


def _band(hue: float) -> str:
    """Scalar band lookup (the readable definition the vector path implements)."""
    shifted = _shift(hue)
    for index in range(len(BAND_LABELS)):
        if BAND_EDGES[index] <= shifted < BAND_EDGES[index + 1]:
            return BAND_LABELS[index]
    return "unknown"


def crop(array, box: tuple[float, float, float, float] | None):
    """Take a normalized (x_min, y_min, x_max, y_max) window, or the whole frame."""
    import numpy as np

    arr = np.asarray(array)
    if box is None or arr.ndim < 2:
        return arr
    h, w = arr.shape[0], arr.shape[1]
    x_min, y_min, x_max, y_max = box
    x0, x1 = max(0, int(x_min * w)), min(w, int(math.ceil(x_max * w)))
    y0, y1 = max(0, int(y_min * h)), min(h, int(math.ceil(y_max * h)))
    if x1 <= x0 or y1 <= y0:
        return arr[0:0]
    return arr[y0:y1, x0:x1]


def dominant_colour(
    array,
    *,
    box: tuple[float, float, float, float] | None = None,
    min_pixels: int = 240,
    confidence_fraction: float = 0.35,
    simulated: bool = False,
    max_side: int = 320,
) -> ColourRead:
    """Name the most common colour of a region, or admit that it cannot.

    `confidence_fraction` is the share of sampled pixels that must agree before
    the answer is called confident; below it the scene is genuinely mixed and
    naming one hue would be a guess. `max_side` bounds the sampled resolution:
    a hue histogram does not need every pixel, and full-frame numpy HSV cost
    131 ms per 640x480 frame on the Pi against 4 ms at this size.
    """
    import numpy as np

    from app.perception.vision.preprocess import downsample

    region = downsample(crop(array, box), max_side)
    if region is None or region.size == 0:
        return ColourRead("unknown", 0.0, 0.0, 0.0, 0, False, simulated)
    hue, sat, val = hsv_channels(region)
    hue = hue.reshape(-1)
    sat = sat.reshape(-1)
    val = val.reshape(-1)
    samples = int(hue.size)
    if samples < min_pixels:
        return ColourRead("unknown", 0.0, 0.0, 0.0, samples, False, simulated)

    chromatic = sat >= ACHROMATIC_SATURATION
    counts: dict[str, int] = {}
    if chromatic.any():
        shifted = np.where(hue[chromatic] >= 345.0, hue[chromatic] - 360.0,
                           hue[chromatic])
        index = np.clip(np.searchsorted(np.asarray(BAND_EDGES), shifted,
                                        side="right") - 1,
                        0, len(BAND_LABELS) - 1)
        tally = np.bincount(index, minlength=len(BAND_LABELS))
        counts = {
            name: int(count) for name, count in zip(BAND_LABELS, tally, strict=True)
            if count
        }
    achromatic = ~chromatic
    white = int(np.count_nonzero(achromatic & (val >= WHITE_VALUE)))
    black = int(np.count_nonzero(achromatic & (val < BLACK_VALUE)))
    grey = int(np.count_nonzero(achromatic & (val >= BLACK_VALUE)
                                & (val < WHITE_VALUE)))
    for name, count in (("white", white), ("grey", grey), ("black", black)):
        if count:
            counts[name] = counts.get(name, 0) + count

    if not counts:
        return ColourRead("unknown", 0.0, 0.0, 0.0, samples, False, simulated)
    name, best = max(counts.items(), key=lambda item: item[1])
    fraction = best / samples
    mean_sat = float(sat.mean())
    mean_val = float(val.mean())
    return ColourRead(
        name=name,
        fraction=round(fraction, 4),
        saturation=round(mean_sat, 4),
        value=round(mean_val, 4),
        samples=samples,
        confident=fraction >= confidence_fraction,
        simulated=simulated,
    )


def colour_of(array, box=None, **kwargs) -> str:
    """One-word colour name, or `unknown`."""
    return dominant_colour(array, box=box, **kwargs).name


__all__ = [
    "ACHROMATIC_SATURATION",
    "COLOUR_NAMES",
    "HUE_BANDS",
    "ColourRead",
    "colour_of",
    "crop",
    "dominant_colour",
    "hsv_channels",
]
