"""Bake the SHRESTH face rig from the operator's reference portrait.

Three artifacts land in `assets/face`:

* `shresth.face.png` - the warp texture. It is the reference crop, pixel for
  pixel, with no grade, no beautification and no re-render. Identity accuracy
  comes from there being nothing between his face and the screen.
The rig carries no background plate: `app.ui.facegrid` renders the head with an
alpha channel, so a head turn reveals the kiosk's own backdrop rather than a
reconstruction of his, and a turn can never ghost the neutral head.
* `shresth.rig.json` - the measured landmarks and the swept silhouette, in
  *reference photograph* pixels. `app.ui.facegrid` rebases them into the crop on
  load, so the crop can move without re-measuring a face.
* `shresth.bust.png` - his neck-down-to-shoulders jacket, as a static plate with
  an alpha channel, plus the rectangle of the reference it came from. The kiosk
  draws it behind the warped head at the head's own scale, which is what lets
  the face fill the panel without the torso paying per-frame warp cost.

Landmarks here were measured by sweeping the head silhouette, locating the iris
discs, and drawing every point back onto the full-resolution photo for
verification; the draw-back is what makes them trustworthy, not the numbers.

Run from `robot/`:  python3 scripts/bake_face_rig.py
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw

SOURCE = "shresth.reference.png"
# x0, y0, x1, y1 in reference-photo pixels. Chrome-free: the greeting bubble
# ends at x=490 and the status pill starts at x=1085.
CROP = (560, 0, 1060, 755)


# Where the head stops participating in expression: the scalp above the hairline
# and the neck below the jaw are held still so the silhouette cannot breathe.
PIN_ABOVE = 150.0
PIN_BELOW = 668.0
NECK_FADE_ROWS = 90     # the matte dissolves over the last rows of the crop

LANDMARKS: dict[str, object] = {
    "midline_x": 812,
    # Both eyes were read off the reference at 8x with a 10 px grid: pupil centre,
    # the limbal ring's extent, the two canthi and the highest/lowest point of each
    # lash line. The pupils sit 720 and 888, i.e. 13-14 px left of where the first
    # pass had them, which is what made the two eyes rotate in opposite directions
    # inside their own sockets.
    "pupil_L": [720, 313],
    "pupil_R": [888, 313],
    # Measured off the limbal ring: 42 px across on both eyes, and 9 px of it is
    # hidden by the lids, which is the normal human clip and not a defect.
    "iris_r": 21,
    "eyeL": {"outer": [683, 316], "inner": [762, 318], "upper": [718, 298],
             "lower": [724, 332]},
    "eyeR": {"outer": [930, 318], "inner": [843, 317], "upper": [888, 298],
             "lower": [890, 330]},
    "browL": {"tail": [668, 276], "mid": [730, 258], "head": [792, 266]},
    "browR": {"head": [855, 270], "mid": [910, 257], "tail": [978, 278]},
    "nose": {"bridge": [812, 335], "tip": [805, 408], "base": [805, 422],
             "alarL": [745, 415], "alarR": [852, 415]},
    "mouth": {"cornerL": [749, 477], "cornerR": [865, 476], "line": [807, 477],
              "upper_top": [800, 457], "lower_bottom": [803, 503]},
    "chin": [807, 610],
    "crown": [812, 28],
}


LID_SAMPLES = 9        # must match app.ui.facegrid.LID_SAMPLES
LID_SEARCH = 9         # px around the coarse guess the true line may live in

# The shoulders, baked as a second, static plate that the kiosk draws behind the
# warped head. The head mesh only has to cover what can move; a torso does not,
# so paying per-frame warp cost for 1200x190 px of jacket buys nothing.
#
# The reference is a styled mock, so its own interface is baked into its pixels:
# the greeting bubble ends at x=490, the status pill starts at x=1085, the nav
# bar's top edge is y=777 and its home button glow reaches up to y=740. This
# band is the rectangle that is his jacket and nothing else, and its bottom edge
# is placed so it falls off the panel's lower edge rather than across it.
BUST_BAND = (250, 555, 1450, 745)
BUST_EDGE_COLS = 34    # columns at each side used to learn the backdrop colour
BUST_TOL = 34.0        # rgb drift from the backdrop before a pixel counts as him
BUST_SMOOTH = 15       # rows the shoulder outline is medianed over
BUST_FADE_ROWS = 6     # the plate's bottom edge is tucked under the nav bar, softly


def _arc(p0, apex, p2, n: int = LID_SAMPLES) -> np.ndarray:
    """The coarse three-point lid the trace starts from: a parabola through apex."""
    p0 = np.asarray(p0, dtype=np.float64)
    p2 = np.asarray(p2, dtype=np.float64)
    control = 2.0 * np.asarray(apex, dtype=np.float64) - (p0 + p2) / 2.0
    t = np.linspace(0.0, 1.0, n)[:, None]
    return (1 - t) ** 2 * p0 + 2 * (1 - t) * t * control + t ** 2 * p2


def _first_darkening(col: np.ndarray) -> int:
    """Where skin stops being skin, walking from the bright side inward.

    Both lid lines are the first strong darkening after the cheek or brow skin,
    and the darkest pixel in a window is not usable here: the iris is darker
    than a lash, so a plain argmin slides the margin down onto the limbus.
    """
    peak = np.maximum.accumulate(col)
    drop = np.nonzero(col < 0.62 * peak)[0]
    return int(drop[0]) if len(drop) else int(np.argmin(col))


def trace_lids(rgb: np.ndarray, eye: dict) -> dict[str, list[list[float]]]:
    """Follow each lash line across the photo, one point per mesh sample.

    A parabola through corner-apex-corner floats several pixels above his real
    lid in between, and every pixel of that overshoot is lid skin and lid
    shadow. That overshoot is what put a hard dark ring around both eyes and
    made them read as drawn on rather than grown.
    """
    lum = rgb @ np.array([0.299, 0.587, 0.114])
    h, w = lum.shape
    traced: dict[str, list[list[float]]] = {}
    for key, name, from_below in (("upper", "lid_up", False), ("lower", "lid_dn", True)):
        coarse = _arc(eye["outer"], eye[key], eye["inner"])
        ys = np.empty(LID_SAMPLES, dtype=np.float64)
        for i, (x, y) in enumerate(coarse):
            xi = int(np.clip(round(x), 0, w - 1))
            lo = max(0, int(y) - LID_SEARCH)
            hi = min(h, int(y) + LID_SEARCH + 1)
            col = lum[lo:hi, xi]
            if from_below:
                j = len(col) - 1 - _first_darkening(col[::-1])
            else:
                j = _first_darkening(col)
            ys[i] = float(lo + j)
        # The canthi are where two lids already meet, so the trace is trusted in
        # between them and the measured corners are kept.
        interior = ys[1:-1]
        med = np.array([np.median(interior[max(0, k - 1):k + 2])
                        for k in range(len(interior))])
        ys[1:-1] = 0.5 * med + 0.5 * interior
        pts = [[float(coarse[i, 0]), float(ys[i])] for i in range(LID_SAMPLES)]
        pts[0] = [float(coarse[0, 0]), float(coarse[0, 1])]
        pts[-1] = [float(coarse[-1, 0]), float(coarse[-1, 1])]
        traced[name] = [[round(v, 1) for v in p] for p in pts]
    return traced


def draw_traces(rgb: np.ndarray, lm: dict, target: Path) -> None:
    big = Image.fromarray(rgb).resize((rgb.shape[1] * 4, rgb.shape[0] * 4), Image.LANCZOS)
    d = ImageDraw.Draw(big)
    for name, colour in (("lid_up", (255, 40, 40)), ("lid_dn", (40, 255, 40))):
        for eye in ("eyeL", "eyeR"):
            pts = [(x * 4, y * 4) for x, y in lm[eye][name]]
            d.line(pts, fill=colour, width=3)
            for p in pts:
                d.ellipse([p[0] - 5, p[1] - 5, p[0] + 5, p[1] + 5], outline=colour, width=2)
    big.crop((CROP[0] * 4, 250 * 4, CROP[2] * 4, 380 * 4)).save(target)


def head_mask(rgb: np.ndarray, grow: int = 13) -> np.ndarray:
    """The subject, as a solid mask. The reference background is cold blue; skin,
    hair and beard are all warmer than it, so one colour test separates them."""
    wb = rgb[..., 0].astype(np.int16) - rgb[..., 2].astype(np.int16)
    mask = (wb > -45).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    if count > 1:
        best = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        mask = (labels == best).astype(np.uint8)
    if grow:
        mask = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (grow, grow)))
    return mask


def sweep_silhouette(mask: np.ndarray, step: int = 10) -> list[list[int]]:
    """(y, left, right) rows measured off the subject mask, not typed by hand.

    The mesh has to cover the head edge to edge: a silhouette that is a few
    pixels narrow anywhere along the scalp shows as a hard cut. Flyaway hairs
    are opened away first so one stray strand cannot drag a row's extent out
    into the background.
    """
    solid = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))
    ys = np.nonzero(solid.any(axis=1))[0]
    rows: list[list[int]] = []
    for y in range(int(ys.min()), int(ys.max()) + 1, step):
        xs = np.nonzero(solid[y])[0]
        if len(xs) == 0:
            continue
        rows.append([int(y), int(xs.min()), int(xs.max())])
    rows.append([int(ys.max()), rows[-1][1], rows[-1][2]])
    # Median the extents so the wavy hair outline does not stair the lattice.
    arr = np.array(rows, dtype=np.float64)
    for i in range(arr.shape[0]):
        lo, hi = max(0, i - 2), min(arr.shape[0], i + 3)
        arr[i, 1] = np.median(arr[lo:hi, 1])
        arr[i, 2] = np.median(arr[lo:hi, 2])
    return [[int(r[0]), int(r[1]), int(r[2])] for r in arr]


def bust_matte(band: np.ndarray) -> np.ndarray:
    """His jacket, found by walking each row inward from the backdrop.

    No colour rule can do this. The suit's cyan trim is the same hue as the
    bokeh behind him, and the bokeh is bright in the middle and dark in the
    corners, so brightness separates them neither way. What *is* clean is the
    boundary: a smooth backdrop meeting a dark jacket. So each row is followed
    inward from both edges until the colour stops drifting with the backdrop,
    and the reference tracks itself along the row so a gradient is not read as
    an edge. The result is a solid span per row, which also means the trim lines
    inside the jacket cannot punch holes in it.
    """
    h, w = band.shape[:2]
    smooth = cv2.bilateralFilter(band, 0, 24, 18).astype(np.int16)

    def walk(row, step):
        """The column the subject starts at, walking in from one edge.

        The reference tracks the row as it goes, so a backdrop that gradients
        is not read as an edge. It stops tracking the moment the subject begins,
        because the jacket is otherwise the same colour as the shadowed backdrop
        two rows up.
        """
        ref = np.median(row[:BUST_EDGE_COLS] if step > 0 else row[-BUST_EDGE_COLS:], axis=0)
        i = 0 if step > 0 else w - 1
        while 0 <= i + step < w:
            i += step
            if np.abs(row[i] - ref).sum() > BUST_TOL * 3:
                return i
            ref = 0.8 * ref + 0.2 * row[i]
        return i

    edges = np.array([[walk(smooth[y], 1), walk(smooth[y], -1)] for y in range(h)],
                     dtype=np.float64)
    # The mock paints a decorative glow arc out in the backdrop, and on the rows
    # it crosses, the walk stops on the arc instead of on the shoulder. The
    # shoulder itself is a smooth slope, so the median over a window of rows
    # drops the arc rows and keeps the slope - the same trick the head sweep
    # uses on his hair.
    half = BUST_SMOOTH // 2
    for i in range(h):
        lo, hi = max(0, i - half), min(h, i + half + 1)
        edges[i] = np.median(edges[lo:hi], axis=0)
    mask = np.zeros((h, w), np.uint8)
    for y in range(h):
        left, right = int(edges[y, 0]), int(edges[y, 1])
        if right > left:
            mask[y, left:right + 1] = 1
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    if count > 1:
        best = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        mask = (labels == best).astype(np.uint8)
    return mask


def bake(source: Path, out_dir: Path) -> None:
    rgb = np.asarray(Image.open(source).convert("RGB"))
    x0, y0, x1, y1 = CROP
    crop = rgb[y0:y1, x0:x1]
    mask = head_mask(crop)
    # The rig file stores source-photo pixels; the sweep runs on the crop.
    silhouette = [[y, left + x0, right + x0] for y, left, right in sweep_silhouette(mask)]

    # The alpha channel is the subject itself, measured rather than swept: the
    # mesh outline is a coarse polygon, and a face whose hairline is straight
    # chords between lattice rows reads as a cut-out however good the skin is.
    # Carrying the matte through the same warp as the colour keeps the real,
    # wispy hairline on screen and makes it turn with the head.
    matte = head_mask(crop, grow=0)
    matte = cv2.morphologyEx(matte, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    # His collar is the same cold navy as the backdrop, so no colour test can
    # separate them and the matte stops at the neck. Dissolving the last rows
    # reads as a portrait vignette; a hard row of pixels reads as a chopped head.
    fade = np.ones((crop.shape[0], 1), np.float32)
    ramp = np.linspace(1.0, 0.0, NECK_FADE_ROWS)[:, None]
    fade[-NECK_FADE_ROWS:] = ramp
    fade[-NECK_FADE_ROWS // 2:] = 0.0
    matte = (matte * fade).astype(np.uint8)
    matte = cv2.GaussianBlur(matte * 255, (0, 0), 1.1)
    Image.fromarray(np.dstack([crop, matte])).save(out_dir / "shresth.face.png")

    lm = json.loads(json.dumps(LANDMARKS))
    for name in ("eyeL", "eyeR"):
        lm[name].update(trace_lids(rgb, LANDMARKS[name]))
    draw_traces(rgb, lm, out_dir / "lid-trace.png")

    # The shoulders ride behind the warped head at the same source-to-screen
    # scale, so the neck's faded edge lands on his own collar instead of on a
    # painted line. Its rect is stored in reference-photo pixels for the same
    # reason the landmarks are: the crop can then move without re-baking this.
    bx0, by0, bx1, by1 = BUST_BAND
    band = rgb[by0:by1, bx0:bx1]
    band_mask = cv2.GaussianBlur(bust_matte(band) * 255, (0, 0), 1.2)
    # The plate's bottom row is a cut through the middle of his chest, because
    # everything under it in the reference is the mock's own nav bar. It lands
    # under the kiosk's bar; the ramp keeps a hard line from printing through
    # the glass.
    ramp = np.linspace(1.0, 0.0, BUST_FADE_ROWS + 1)[1:, None]
    band_mask[-BUST_FADE_ROWS:] = (band_mask[-BUST_FADE_ROWS:] * ramp).astype(np.uint8)
    Image.fromarray(np.dstack([band, band_mask])).save(out_dir / "shresth.bust.png")

    rig = {
        "crop": [x0, y0, x1, y1],
        "pin": [PIN_ABOVE, PIN_BELOW],
        "landmarks": {**lm, "silhouette": silhouette},
        "bust": {
            "texture": "shresth.bust.png",
            "rect": [bx0, by0, bx1, by1],
            "width": int(bx1 - bx0),
            "height": int(by1 - by0),
        },
        "baked": {
            "scale": 1.0,
            "texture": "shresth.face.png",
            "width": int(x1 - x0),
            "height": int(y1 - y0),
        },
    }
    (out_dir / "shresth.rig.json").write_text(json.dumps(rig, indent=2) + "\n", encoding="utf-8")
    print(f"baked {x1 - x0}x{y1 - y0} texture, {len(silhouette)} silhouette rows "
          f"y={silhouette[0][0]}..{silhouette[-1][0]}, "
          f"head mask covers {100.0 * mask.mean():.1f}%")
    print(f"baked {bx1 - bx0}x{by1 - by0} bust plate y={by0}..{by1}, "
          f"jacket covers {100.0 * (band_mask > 127).mean():.1f}%")


def main() -> None:
    here = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default=str(here / "assets/face" / SOURCE))
    ap.add_argument("--out", default=str(here / "assets/face"))
    ap.add_argument("--verify", default="", help="write a landmark draw-back here")
    a = ap.parse_args()
    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    bake(Path(a.source), out_dir)
    if a.verify:
        verify(Path(a.source), Path(a.verify))


def verify(source: Path, target: Path) -> None:
    """Draw every measured landmark back onto the photo at 3x, the only way a
    5-pixel error is visible."""
    im = Image.open(source).convert("RGB")
    pts: list[tuple[tuple[int, int], tuple[int, int, int]]] = []
    for key in ("pupil_L", "pupil_R", "chin", "crown"):
        pts.append((tuple(LANDMARKS[key]), (0, 255, 0)))
    for name in ("eyeL", "eyeR"):
        for v in LANDMARKS[name].values():  # type: ignore[union-attr]
            pts.append((tuple(v), (255, 255, 0)))
    for name in ("browL", "browR"):
        for v in LANDMARKS[name].values():  # type: ignore[union-attr]
            pts.append((tuple(v), (255, 0, 255)))
    for group in ("nose", "mouth"):
        for v in LANDMARKS[group].values():  # type: ignore[union-attr]
            pts.append((tuple(v), (0, 255, 255)))
    big = im.resize((im.width * 3, im.height * 3), Image.LANCZOS)
    d = ImageDraw.Draw(big)
    for (x, y), colour in pts:
        X, Y = x * 3, y * 3
        d.ellipse([X - 9, Y - 9, X + 9, Y + 9], outline=colour, width=2)
    d.line([LANDMARKS["midline_x"] * 3, 0, LANDMARKS["midline_x"] * 3, 760 * 3],
           fill=(255, 0, 255), width=2)
    big.crop((CROP[0] * 3, 0, CROP[2] * 3, 700 * 3)).save(target)
    print("verify ->", target)


if __name__ == "__main__":
    main()
