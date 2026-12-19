"""A landmark-driven 2.5D mesh rig for the kiosk portrait.

This is the module that decides whether the screen shows an animated person or a
photograph with a sticker on it. The difference is structural:

* the face is a triangulated mesh registered to measured landmarks, so a
  blendshape moves *skin* - when the jaw drops the cheeks, the beard line and the
  neck all travel together instead of a rectangle sliding over a static picture;
* depth comes from a dome fitted to the measured silhouette, so a head turn is a
  real perspective rotation of the mesh rather than a horizontal slide;
* the eyelid is its own patch of the subject's *own forehead skin* that travels
  down over the eyeball, and the eyeball is its own layer, so the eye can close
  to a line and look somewhere without the iris sliding across unmoved skin.

Everything here is numpy. No pygame. That is deliberate twice over: the rig can
be unit-tested on a host with no display, and the per-frame cost is measurable
rather than hidden inside a GPU call the Pi does not have.

The geometry is authored in *source photograph* pixels in `shresth.rig.json` and
rebased into the baked asset on load, because the landmarks were measured against
the uncropped photo and the crop is a build parameter, not a fact about his face.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from scipy.spatial import Delaunay

# Half the interpupillary distance is the natural unit for this face: every
# falloff radius below has to scale with the head, not with the asset's pixel
# size, so the same rig survives a re-bake at a different height.

# Perspective distance in source pixels. Chosen so a 25 degree turn still keeps
# the near cheek from ballooning: too small and head motion looks like a
# fisheye, too large and it reads as a flat slide.
CAMERA_F_SOURCES = 2600.0

MAX_JAW_DEGREES = 15.0
MAX_BROW_LIFT = 14.0
MAX_SMILE_PX = 26.0
MAX_PUCKER = 0.55
GAZE_TRAVEL = 0.42     # fraction of the iris radius the iris may slide
# A blink is the two lids meeting, so the lower lid rides the whole remaining gap
# from CLOSURE_TRAVEL to the lower lash line - a couple of pixels, which is all a
# real lower lid contributes. Riding less left a sliver of iris under a shut lid.
BLINK_LIFT = 1.0
# ...but it does not ride in proportion to the upper lid. A real lower lid barely
# moves until the eye is nearly shut, and a linear ride turns a half-blink into a
# squint. The exponent is the curve's back-loading, not a tuned look.
BLINK_LIFT_CURVE = 3.0
# Lip levers, in the same source-pixel space as every other displacement here.
MAX_SPREAD_PX = 9.0        # lateral travel of the mouth corners for /i:/ and /s/
LIP_SQUEEZE = 0.10         # how much of the lip's height a spread flattens out of it
LIP_CLOSE_SQUEEZE = 0.16   # the pressure of two lips pressed together
MAX_LIP_LIFT = 0.075       # lower lip rise, as a fraction of the eye unit, for /f/ /v/
LIP_LOWER_ERASE = 0.45     # aperture a lifted lower lip removes from a given jaw
SPREAD_SHALLOW = 0.42      # aperture a fully stretched mouth loses to its own width
PUCKER_SHALLOW = 0.30      # aperture a fully rounded mouth loses to its own depth
# A mouth is a hole before it is a set of teeth. The old painter filled the cavity
# with near-black and laid a full-width band of flat white over it, which read as a
# grey rectangle: the rectangle came from the band having a flat bottom edge and
# square ends, and the grey from every tooth carrying the same value. So the row is
# built as a shape here - arced, inset from the corners, feathered at the biting
# edge, one subtly different tone per tooth - and everything is a fraction of the
# aperture so it scales with the jaw instead of becoming a fixed sticker.
TEETH_MIN_WIDTH = 6.0      # px of aperture before a tooth row is worth drawing
UPPER_REACH = 0.085        # aperture height the upper row hangs at the corners
UPPER_ARC = 1.45           # ...and how much longer the central teeth look
UPPER_FEATHER = 0.040      # softness of the biting edge
UPPER_INSET = 0.155        # teeth do not reach the corners of a mouth
UPPER_INSET_SPAN = 0.145
UPPER_EDGE_SHADE = 0.26    # the biting edge is in shadow; the crown is not
LOWER_REACH = 0.055        # the lower row, which only a wide mouth uncovers
LOWER_ARC = 0.85
LOWER_FROM = 0.34          # aperture below which the lower lip hides the lower row
LOWER_SHADE = 0.34         # ...and it sits in that lip's shadow
LOWER_COUNT = 5            # the lower arch is narrower than the upper
LOWER_SPAN_U = 0.56
TOOTH_COUNT = 6            # incisors and canines across the visible span
TOOTH_SPAN_U = 0.68        # fraction of the mouth the visible row occupies
TOOTH_SEAM_DEPTH = 0.55    # how much of a tooth's own edge is in shadow
# Enamel is not white. It is a warm off-white, and every tooth in the arch is a
# slightly different value and a slightly different length - the centrals are the
# longest and the brightest, the canines shorter and warmer. A row that hands all
# six the same number reads as one flat stripe however thin the seams are drawn.
ENAMEL = np.array([0.795, 0.745, 0.675], dtype=np.float32)
TOOTH_TONE = np.array([0.88, 0.95, 1.0, 1.0, 0.95, 0.88], dtype=np.float32)
TOOTH_LENGTH = np.array([0.62, 0.84, 1.0, 0.98, 0.84, 0.62], dtype=np.float32)
GUM_REACH = 0.045          # the strip of gum a wide opening uncovers above the row
GUM_FEATHER = 0.030
GUM_FROM = 0.46            # aperture below which the upper lip keeps the gum covered
GUM_TONE = np.array([0.36, 0.165, 0.150], dtype=np.float32)
# The cavity in three bands rather than one flat value: the palate just inside the
# upper lip, the throat behind it, and the tongue on the floor. All three are warm -
# a mouth with no red in it reads as a painted-on void.
# The middle band is the one that was wrong. Measured off the panel at the widest
# viseme the cavity sat at 7 luma across its middle third, which is the black hole
# the brief calls out: a real open mouth has its darkest point *behind* the teeth and
# warms back toward the floor, so the throat is a deep brown-red rather than near
# black, it bottoms out later, and the tongue starts rising to meet it.
PALATE_TONE = np.array([0.235, 0.105, 0.095], dtype=np.float32)
THROAT_TONE = np.array([0.078, 0.045, 0.048], dtype=np.float32)
THROAT_DEPTH = 0.62        # aperture fraction where the cavity is darkest
TONGUE_REACH = 0.42        # the warm mass at the bottom of the cavity
TONGUE_TONE = np.array([0.400, 0.150, 0.125], dtype=np.float32)
TONGUE_FROM = 0.26         # aperture below which the floor is all shadow
MOUTH_EDGE_FEATHER = 0.85  # px of softness on the aperture's own rim
# -- the closed eye -------------------------------------------------------- #
# Two lids slid together is not a closed eye. The bands carry their own source with
# them - the upper band drags the lash line and the lid crease down across the face
# it covers, the lower band drags the under-eye ring up to the seam - and between
# them they leave the warped open eye showing through. Both defects are the same
# defect: the closed state was being assembled from open-eye pixels.
#
# So the closed eye gets its own skin: the source texture with the eye region
# inpainted away, so the colour that flows into the aperture is the surrounding
# skin's own gradient rather than anything lifted off the lid. The ramp starts
# before the lids meet so the swap is finished at full closure rather than arriving
# on the last frame of the blink.
LID_SHUT_FROM = 0.50
LID_SHUT_TO = 0.92
CLOSED_MEDIAN = 31         # px: wider than the iris, so the eye is what gets erased
# The median erases the eye but keeps the soft shadow of the socket it sat in, which
# measured eighteen pixels across and sixty points down against the skin around it.
# The seal paints that substitute straight onto the closed lid, so the socket came
# back as a bruise in the middle of a shut eye. A blur wider than the shadow and
# much narrower than the face's own lighting gradient takes the shadow out and leaves
# the form; it is done once at load, not per frame.
CLOSED_SMOOTH = 14.0       # px: takes the median's plateaus and the socket out
CLOSED_SEAL_PX = 4.5       # how far past the lower margin the seal reaches
CLOSED_FEATHER = 5.0       # px of blur on the seal's edge, so it melts in
# The crescent the travelling lid drags down lands 16-18 px above its own closure
# line, so the state that replaces it has to cover a lid's height, not a seam.
CLOSED_REACH_PX = 20.0
LASH_INK = np.array([0.155, 0.085, 0.070], dtype=np.float32)
LASH_STRENGTH = 0.40       # a closed eye's lash line is a hint, not a stroke
LASH_BLUR = 1.6            # px of feather on it
_LUMA = np.array([0.299, 0.587, 0.114], dtype=np.float32)


def _smoothstep(edge0: float, edge1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _rebase(values: Any, crop: list[float], scale: float) -> Any:
    """Source-photo pixel coordinates -> baked-asset pixel coordinates."""
    if (isinstance(values, (list, tuple)) and len(values) == 2
            and all(isinstance(v, (int, float)) for v in values)):
        return [(values[0] - crop[0]) * scale, (values[1] - crop[1]) * scale]
    if (isinstance(values, (list, tuple)) and len(values) == 3
            and all(isinstance(v, (int, float)) for v in values)):
        # A silhouette row is (y, left, right): all three shift, but the two
        # horizontal ones shift by the crop's x and the first by its y.
        return [(values[0] - crop[1]) * scale,
                (values[1] - crop[0]) * scale,
                (values[2] - crop[0]) * scale]
    if isinstance(values, dict):
        return {k: _rebase(v, crop, scale) for k, v in values.items()}
    if isinstance(values, list):
        return [_rebase(v, crop, scale) for v in values]
    return values


@dataclass
class FaceModel:
    """Measured facial geometry of one specific person, in asset pixels."""

    mid: float
    crown: tuple[float, float]
    chin: tuple[float, float]
    pupils: list[tuple[float, float]]
    iris_r: float
    eyes: list[dict[str, tuple[float, float]]]
    brows: list[dict[str, tuple[float, float]]]
    nose: dict[str, tuple[float, float]]
    mouth: dict[str, tuple[float, float]]
    silhouette: list[tuple[float, float, float]]   # (y, left, right) top to bottom
    pin_above: float                                # scalp: no expression here
    pin_below: float                                # below the jaw: neck stays put
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def eye_unit(self) -> float:
        return abs(self.pupils[1][0] - self.pupils[0][0]) / 2.0

    def widths_at(self, ys: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Vectorised (left, right) at an array of heights. The lattice is swept
        a few hundred vertices at a time and the per-vertex form is the hot path
        of the whole renderer."""
        if not hasattr(self, "_rows"):
            arr = np.array(self.silhouette, dtype=np.float64)
            self._rows = (arr[:, 0], arr[:, 1], arr[:, 2])
        y = np.clip(ys, self._rows[0][0], self._rows[0][-1])
        return (np.interp(y, self._rows[0], self._rows[1]),
                np.interp(y, self._rows[0], self._rows[2]))

    def width_at(self, y: float) -> tuple[float, float, float]:
        """Interpolated (left, right, half_width) of the head at height `y`."""
        left, right = (v.item() for v in self.widths_at(np.asarray([float(y)])))
        return float(left), float(right), (right - left) / 2.0

    @classmethod
    def from_json(cls, text: dict[str, Any], scale: float) -> FaceModel:
        crop = list(text["crop"])
        lm = _rebase(text["landmarks"], crop, scale)
        lm["midline_x"] = (float(text["landmarks"]["midline_x"]) - crop[0]) * scale
        pin = [float(v) for v in text.get("pin", (0.0, 1e9))]
        return cls(
            mid=float(lm["midline_x"]),
            crown=tuple(lm["crown"]),
            chin=tuple(lm["chin"]),
            pupils=[tuple(p) for p in (lm["pupil_L"], lm["pupil_R"])],
            iris_r=float(text["landmarks"]["iris_r"]) * scale,
            eyes=[lm["eyeL"], lm["eyeR"]],
            brows=[lm["browL"], lm["browR"]],
            nose=lm["nose"],
            mouth=lm["mouth"],
            silhouette=[tuple(row) for row in lm["silhouette"]],
            pin_above=(pin[0] - crop[1]) * scale,
            pin_below=(pin[1] - crop[1]) * scale,
            raw=lm,
        )


def load_face_model(rig_path: str | Path) -> FaceModel:
    path = Path(rig_path)
    text = json.loads((path / "shresth.rig.json").read_text(encoding="utf-8"))
    scale = float(text["baked"]["scale"])
    model = FaceModel.from_json(text, scale)
    model.raw["_texture"] = str(path / text["baked"]["texture"])
    model.raw["_size"] = [int(text["baked"]["width"]), int(text["baked"]["height"])]
    return model


# --------------------------------------------------------------------------- #
# Lattice
# --------------------------------------------------------------------------- #

def _row_ys(m: FaceModel) -> list[tuple[float, int]]:
    """(y, column count) down the face. Denser where expression actually happens.

    Rows are placed on the measured feature lines rather than evenly, because a
    lattice that does not have a vertex on the lip line cannot open a mouth
    without smearing across it.
    """
    return [
        (m.crown[1], 7),
        (m.crown[1] + 60, 9),
        (m.brows[0]["mid"][1] - 55, 11),
        (m.brows[0]["mid"][1] - 22, 13),
        (m.brows[0]["mid"][1], 13),
        (m.eyes[0]["upper"][1] - 8, 13),
        (m.eyes[0]["upper"][1], 15),
        (m.pupils[0][1], 15),
        (m.eyes[0]["lower"][1], 15),
        (m.eyes[0]["lower"][1] + 16, 13),
        (m.nose["bridge"][1] + 45, 13),
        (m.nose["tip"][1], 13),
        (m.nose["base"][1], 13),
        (m.mouth["upper_top"][1], 13),
        (m.mouth["line"][1], 15),
        (m.mouth["lower_bottom"][1], 13),
        (m.chin[1] - 22, 11),
        (m.chin[1], 9),
        (m.chin[1] + 20, 9),
        (m.pin_below, 7),
        (m.pin_below + (m.silhouette[-1][0] - m.pin_below) * 0.45, 9),
        (m.silhouette[-1][0] - 2.0, 13),
    ]


def _feature_points(m: FaceModel) -> list[tuple[float, float]]:
    """Landmarks that must exist as real vertices, not be interpolated through."""
    pts: list[tuple[float, float]] = []
    pts.extend([tuple(m.crown), tuple(m.chin)])
    for eye in m.eyes:
        for v in eye.values():
            # A traced lid is a run of points, a canthus is one.
            if len(v) and isinstance(v[0], (list, tuple)):
                pts.extend(tuple(p) for p in v)
            else:
                pts.append(tuple(v))
    for brow in m.brows:
        pts.extend([tuple(v) for v in brow.values()])
    pts.extend([tuple(v) for v in m.nose.values()])
    pts.extend([tuple(v) for v in m.mouth.values()])
    for pupil in m.pupils:
        r = m.iris_r
        for a in np.arange(0.0, 2 * math.pi, math.pi / 3):
            pts.append((pupil[0] + r * math.cos(a), pupil[1] + r * math.sin(a)))
    return pts


def build_lattice(m: FaceModel) -> tuple[np.ndarray, np.ndarray]:
    """Vertices plus a boolean "pinned" mask.

    Pinned means the vertex is on the scalp, the neck below the jaw, or the outer
    silhouette edge, and therefore never moves. Everything the expressions do is
    carried by the unpinned interior, which is why the head keeps its shape.
    """
    pts: list[tuple[float, float]] = []
    for y, count in _row_ys(m):
        left, right, half = m.width_at(y)
        inset = half * 0.055
        span = (right - inset) - (left + inset)
        for i in range(count):
            t = i / (count - 1)
            pts.append((left + inset + span * t, y))
    pts.extend(_feature_points(m))

    arr = np.array(pts, dtype=np.float64)
    # Merge points that landed on each other, or Delaunay produces degenerate
    # slivers whose affine inverse is singular and whose warp divides by zero.
    keep: list[int] = []
    index_of: dict[tuple[int, int], int] = {}
    for i in range(arr.shape[0]):
        key = (round(arr[i, 0] * 2), round(arr[i, 1] * 2))
        if key in index_of:
            continue
        index_of[key] = len(keep)
        keep.append(i)
    arr = arr[keep]

    pinned = np.zeros(arr.shape[0], dtype=bool)
    pinned |= arr[:, 1] <= m.pin_above
    pinned |= arr[:, 1] >= m.pin_below
    for i in range(arr.shape[0]):
        left, right, _half = m.width_at(arr[i, 1])
        if arr[i, 0] <= left + 3.0 or arr[i, 0] >= right - 3.0:
            pinned[i] = True
    return arr, pinned


def dome_depth(m: FaceModel, xy: np.ndarray) -> np.ndarray:
    """Apparent front-to-back depth of each vertex, in source pixels.

    An ellipsoid through the measured silhouette plus a nose ridge. It is a model
    of *this* head, not a scan of it: the only thing it has to get right is that
    the centre of the face is nearer the camera than the ears, which is what makes
    a turn look like volume instead of a sliding cut-out.
    """
    face_top = m.brows[0]["mid"][1] - 150.0
    face_bottom = m.chin[1] + 40.0
    cy = (face_top + face_bottom) / 2.0
    by = (face_bottom - face_top) / 2.0
    left, right = m.widths_at(xy[:, 1])
    half = np.maximum(1.0, (right - left) / 2.0)
    u = (xy[:, 0] - m.mid) / half
    v = (xy[:, 1] - cy) / by
    r2 = u * u + v * v
    z = np.where(r2 < 1.0, half * 0.42 * np.sqrt(np.clip(1.0 - r2, 0.0, 1.0)), 0.0)
    # Nose ridge: a soft crest from the bridge down past the tip.
    base = np.array(m.nose["base"])
    alar_l, alar_r = np.array(m.nose["alarL"]), np.array(m.nose["alarR"])
    nose_half = max(1.0, (alar_r[0] - alar_l[0]) / 2.0)
    along = _smoothstep(m.nose["bridge"][1], base[1], xy[:, 1])
    across = _smoothstep(nose_half * 1.15, 0.0, np.abs(xy[:, 0] - m.mid))
    band = (xy[:, 1] >= m.nose["bridge"][1]) & (xy[:, 1] <= base[1] + 25.0)
    return z + np.where(band, nose_half * 0.62 * along * across, 0.0)


def build_mesh(xy: np.ndarray, m: FaceModel) -> np.ndarray:
    """Delaunay triangles, with the ones outside the head silhouette dropped."""
    tri = Delaunay(xy)
    out: list[tuple[int, int, int]] = []
    for simplex in tri.simplices:
        a, b, c = xy[simplex]
        cx, cy = (a[0] + b[0] + c[0]) / 3.0, (a[1] + b[1] + c[1]) / 3.0
        left, right, _half = m.width_at(cy)
        if cx < left or cx > right or cy < m.crown[1] or cy > m.silhouette[-1][0]:
            continue
        # Reject slivers: an inverted or needle-thin triangle has an ill-conditioned
        # inverse affine, which is how a single black hairline appears mid-blink.
        e1, e2 = b - a, c - a
        area = abs(e1[0] * e2[1] - e1[1] * e2[0]) / 2.0
        longest = max(np.linalg.norm(e1), np.linalg.norm(e2), np.linalg.norm(c - b))
        if area < 6.0 or longest <= 0 or area / (longest * longest) < 0.012:
            continue
        out.append((int(simplex[0]), int(simplex[1]), int(simplex[2])))
    return np.array(out, dtype=np.int32)


# --------------------------------------------------------------------------- #
# Blendshapes
# --------------------------------------------------------------------------- #

@dataclass
class Pose:
    """Every deformable parameter of one frame, in 0..1 unless named otherwise.

    Kept as a plain data holder rather than a class per expression so the head's
    animation clock can lerp whole poses, and so a test can assert one lever at a
    time without mocking a hierarchy.
    """

    jaw: float = 0.0
    blink_left: float = 0.0
    blink_right: float = 0.0
    smile: float = 0.0
    brow: float = 0.0
    pucker: float = 0.0
    # The three levers a loudness-only mouth cannot make. `spread` draws the lips
    # back toward the ears (/i:/, /s/), `close` presses the two lips together
    # (/m/, /b/, /p/ - a sound with no opening at all), `lower` lifts the lower lip
    # toward the upper teeth (/f/, /v/). Without them /see/ and /so/ are the same
    # face, which is why an envelope-driven mouth reads as a metronome.
    spread: float = 0.0
    close: float = 0.0
    lower: float = 0.0
    gaze: tuple[float, float] = (0.0, 0.0)
    yaw: float = 0.0      # degrees
    pitch: float = 0.0    # degrees
    roll: float = 0.0     # degrees

    def blended(self, other: Pose, t: float) -> Pose:
        t = float(np.clip(t, 0.0, 1.0))

        def pair(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
            return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)

        return Pose(
            jaw=self.jaw + (other.jaw - self.jaw) * t,
            blink_left=self.blink_left + (other.blink_left - self.blink_left) * t,
            blink_right=self.blink_right + (other.blink_right - self.blink_right) * t,
            smile=self.smile + (other.smile - self.smile) * t,
            brow=self.brow + (other.brow - self.brow) * t,
            pucker=self.pucker + (other.pucker - self.pucker) * t,
            spread=self.spread + (other.spread - self.spread) * t,
            close=self.close + (other.close - self.close) * t,
            lower=self.lower + (other.lower - self.lower) * t,
            gaze=pair(self.gaze, other.gaze),
            yaw=self.yaw + (other.yaw - self.yaw) * t,
            pitch=self.pitch + (other.pitch - self.pitch) * t,
            roll=self.roll + (other.roll - self.roll) * t,
        )


def mouth_aperture(pose: Pose) -> float:
    """How far apart the lips actually are, from every lever that changes it.

    This used to be `pose.jaw`, which made the opening a loudness meter: every
    sound of the same volume produced the same hole. The lips are the other half
    of the aperture, so a pressed `close` erases an opening outright, a lifted
    `lower` takes the bottom lip out of the way, and both `spread` and `pucker`
    make a shallower one - a stretched mouth is wide and thin, a rounded one is
    small and deep. Returns 0..1; 0 means the cavity must not be drawn at all.
    """
    opening = pose.jaw * max(0.0, 1.0 - pose.close) - LIP_LOWER_ERASE * pose.lower
    opening *= 1.0 - SPREAD_SHALLOW * pose.spread - PUCKER_SHALLOW * pose.pucker
    return float(np.clip(opening, 0.0, 1.0))


def _falloff(xy: np.ndarray, centre: tuple[float, float], radius: float) -> np.ndarray:
    d = np.hypot(xy[:, 0] - centre[0], xy[:, 1] - centre[1]) / radius
    return np.clip(1.0 - d, 0.0, 1.0) ** 2


def deform(m: FaceModel, xy: np.ndarray, z: np.ndarray, pinned: np.ndarray,
           pose: Pose) -> np.ndarray:
    """Apply the expression blendshapes in the head's own frame.

    Returns displaced (x, y, z). Rotation and projection happen afterwards, so a
    head turn carries the expression with it instead of flattening it.
    """
    out = np.column_stack([xy, z]).astype(np.float64)
    unit = m.eye_unit
    movable = (~pinned).astype(np.float64)

    # Jaw: a hinge through the ear line. Everything under the nose rotates about
    # it, weighted by how far below it the vertex is, so the chin swings and the
    # cheeks stretch - and the scalp, which is pinned, does not care.
    if pose.jaw > 0.0:
        hinge_y = m.pupils[0][1] + unit * 0.35
        hinge = np.array([m.mid, hinge_y, 0.0])
        weight = _smoothstep(m.nose["base"][1] - 10.0, m.chin[1] + 25.0, xy[:, 1])
        weight *= movable
        theta = math.radians(MAX_JAW_DEGREES * pose.jaw)
        dy = xy[:, 1] - hinge[1]
        dz = out[:, 2]
        # Rotating in the y/z plane about the ear axis: down and slightly back,
        # which is what a mandible actually does.
        out[:, 1] += (dy * (math.cos(theta) - 1.0) + dz * math.sin(theta)) * weight
        out[:, 2] += (-dy * math.sin(theta)) * weight
        # The lips part because the jaw drops; the upper lip barely moves.
        out[:, 1] += pose.jaw * unit * 0.10 * _smoothstep(
            m.mouth["upper_top"][1], m.mouth["lower_bottom"][1] + 20.0, xy[:, 1]) * movable

    if pose.smile > 0.0:
        for side, corner in enumerate((m.mouth["cornerL"], m.mouth["cornerR"])):
            f = _falloff(xy, corner, unit * 1.9) * movable
            direction = 1.0 if side else -1.0
            out[:, 0] += direction * pose.smile * MAX_SMILE_PX * f * 0.75
            out[:, 1] -= pose.smile * MAX_SMILE_PX * f
            # The cheek lift is what separates a smile from a stretched mouth.
        cheek_l = (m.pupils[0][0] + unit * 0.55, m.eyes[0]["lower"][1] + unit * 0.55)
        cheek_r = (m.pupils[1][0] - unit * 0.55, m.eyes[1]["lower"][1] + unit * 0.55)
        for centre in (cheek_l, cheek_r):
            out[:, 1] -= (pose.smile * MAX_SMILE_PX * 0.35
                          * _falloff(xy, centre, unit * 1.1) * movable)

    if pose.spread > 0.0:
        # /i:/ and /s/ pull the corners toward the ears with the zygomaticus, and
        # the same muscle flattens the lips against the teeth. Without this lever
        # every loud sound of the same amplitude is the same face.
        for side, corner in enumerate((m.mouth["cornerL"], m.mouth["cornerR"])):
            direction = 1.0 if side else -1.0
            f = _falloff(xy, corner, unit * 1.20) * movable
            out[:, 0] += direction * pose.spread * MAX_SPREAD_PX * f
            out[:, 1] -= pose.spread * MAX_SPREAD_PX * 0.35 * f
            # The rest of the lip line rides toward the mid-height of the mouth by
            # how far it sits from it, which is the squeeze, not a shift.
            out[:, 1] += ((m.mouth["line"][1] - xy[:, 1]) * pose.spread
                          * LIP_SQUEEZE * f)

    if pose.close > 0.0:
        # Two lips pressed together: the wet line disappears and the lips flatten
        # back, so /m/ is not merely "jaw at zero" but an actively sealed mouth
        # with visible pressure. A held /m/ and a silent rest must look different.
        f = _falloff(xy, (m.mid, m.mouth["line"][1]), unit * 0.95) * movable
        both = ((xy[:, 1] >= m.mouth["upper_top"][1])
                & (xy[:, 1] <= m.mouth["lower_bottom"][1]))
        squeeze = ((m.mouth["line"][1] - xy[:, 1]) * pose.close
                   * LIP_CLOSE_SQUEEZE * f * both.astype(np.float64))
        out[:, 1] += squeeze
        out[:, 2] -= pose.close * unit * 0.07 * f

    if pose.lower > 0.0:
        # /f/ and /v/ are made by the lower lip rising and rolling in under the
        # upper teeth. The exposure comes from the lip getting out of the way, so
        # this lever must move the lower lip without opening the jaw.
        anchor = (m.mid, m.mouth["lower_bottom"][1])
        f = _falloff(xy, anchor, unit * 0.80) * movable
        out[:, 1] -= pose.lower * MAX_LIP_LIFT * unit * f
        out[:, 2] += pose.lower * unit * 0.06 * f

    if pose.pucker > 0.0:
        centre = (m.mid, m.mouth["line"][1])
        f = _falloff(xy, centre, unit * 1.15) * movable
        out[:, 0] += (m.mid - xy[:, 0]) * pose.pucker * MAX_PUCKER * f
        out[:, 2] += pose.pucker * unit * 0.30 * f
        out[:, 1] += (m.mouth["line"][1] - xy[:, 1]) * pose.pucker * MAX_PUCKER * 0.55 * f

    if pose.brow != 0.0:
        for brow in m.brows:
            anchor = (sum(p[0] for p in brow.values()) / len(brow),
                      min(p[1] for p in brow.values()))
            f = _falloff(xy, anchor, unit * 1.25) * movable
            out[:, 1] -= pose.brow * MAX_BROW_LIFT * f
            out[:, 2] += pose.brow * unit * 0.06 * f
    return out


NECK_FALLOFF = 46.0    # source px over which the shoulders stop following the head


def project(m: FaceModel, xyz: np.ndarray, pose: Pose) -> np.ndarray:
    """Rotate the head about its neck and put a camera in front of it.

    Every vertex rotates, including the pinned ones: `pinned` means "expression
    cannot move this", not "this is glued to the frame". The renderer composites
    the head over the kiosk's own backdrop with an alpha channel, so the
    silhouette is free to turn without ghosting the neutral head behind it.

    Rotation fades out through the neck. A skull turns on a spine; a torso does
    not turn with it, and a collar that shears 20 px on a 14 degree glance is the
    one thing that would give the whole effect away.
    """
    pivot_y = m.chin[1] + (m.pin_below - m.chin[1]) * 0.85
    pivot = np.array([m.mid, pivot_y, 0.0])
    local = xyz - pivot
    yaw, pitch, roll = (math.radians(getattr(pose, a)) for a in ("yaw", "pitch", "roll"))

    cy, sy = math.cos(yaw), math.sin(yaw)
    x = local[:, 0] * cy - local[:, 2] * sy
    zz = local[:, 0] * sy + local[:, 2] * cy
    cp, sp = math.cos(pitch), math.sin(pitch)
    y = local[:, 1] * cp - zz * sp
    z = local[:, 1] * sp + zz * cp
    cr, sr = math.cos(roll), math.sin(roll)
    xr = x * cr - y * sr
    yr = x * sr + y * cr

    w = _smoothstep(pivot_y + NECK_FALLOFF, pivot_y - NECK_FALLOFF, xyz[:, 1])
    moved = np.where(w[:, None] > 0.0, np.column_stack([xr, yr]), local[:, :2])
    scale = CAMERA_F_SOURCES / (CAMERA_F_SOURCES + np.where(w > 0.0, z, local[:, 2]))
    return np.column_stack([pivot[0] + moved[:, 0] * scale, pivot[1] + moved[:, 1] * scale])


# --------------------------------------------------------------------------- #
# Ocular and oral construction
# --------------------------------------------------------------------------- #

LID_SAMPLES = 9
LID_BAND_ROWS = 5
LID_GATHER = 0.45      # how much lid skin a blink may unfold, vs the aperture
LID_SEAM = 2.0         # px the travelling lid overlaps the lash line, to hide it
# Where the two lids meet, as a fraction of the traced aperture measured from the
# upper lash line. The upper lid does almost all of a blink's work, so this sits on
# the lower lid line and only the last sliver is left for it to finish. Stopping the
# upper lid short instead - at four fifths - handed the rest to the lower lid, and
# the only skin below a lower lash line in this photograph is his under-eye ring:
# the ride painted that ring inside the closed eye as a dark arc.
CLOSURE_TRAVEL = 0.94
# The idle opening, as a slice of the iris radius. The traced lash line is the
# photograph's own lid, and this photograph caught him resting: it sits about a
# quarter of the way down the iris, which at the size the panel now draws the
# face reads as permanently heavy. The aperture therefore opens by this much at
# rest, and the globe rides up by exactly the same amount - the photograph has no
# iris above the lid line to reveal, so sampling the uncovered band where the lid
# used to be paints a stripe of eyelid inside the eye. Riding the globe with the
# margin makes the new band a continuation of the iris instead, and keeps the lid
# clearing the same slice of it it always did.
LID_RAISE = 0.15
GLOBE_RIDE = 1.0
# How far down the globe the lid's shade reaches, and how dark it gets. Measured
# against the margin column by column rather than against its average, because a
# shade anchored to the average lay straight across the pupil - and a shadowed
# pupil is what reads as a sleepy eye no matter where the lid actually is.
LID_SHADE_REACH = 0.55   # of the globe radius, from the margin down
LID_SHADE = 0.13
# How much the matte is pushed toward opaque once, at build time. It used to be a
# per-frame multiply over every pixel of the head.
ALPHA_GAIN = 1.15


def _lid(eye: dict, key: str, p0: np.ndarray, apex, p2: np.ndarray) -> np.ndarray:
    """The lid margin: the traced lash line if the bake measured one.

    The three-point arc below is a fallback for a rig baked without traces. It
    cannot be trusted as the primary: a parabola through the corners and the
    apex overshoots a real eyelid between those three points, and the overshoot
    is lid skin painted inside the eye.
    """
    traced = eye.get(key)
    if traced is not None and len(traced) == LID_SAMPLES:
        return np.asarray(traced, dtype=np.float64)
    return _bezier(p0, np.asarray(apex, dtype=np.float64), p2)


def _bezier(p0: np.ndarray, apex: np.ndarray, p2: np.ndarray,
            n: int = LID_SAMPLES) -> np.ndarray:
    """A quadratic through two corners and the apex it must pass through.

    The control point is solved for rather than guessed, so the lid curve sits on
    the measured lash line instead of approximating it.
    """
    control = 2.0 * apex - (p0 + p2) / 2.0
    t = np.linspace(0.0, 1.0, n)[:, None]
    return (1 - t) ** 2 * p0 + 2 * (1 - t) * t * control + t ** 2 * p2


# One lid band is a strip of skin between two margin polylines. It is drawn as two
# triangles per pair of adjacent samples, and those indices are the whole geometry.
_CORNERS = np.array(((0, 0), (0, 1), (-1, 1), (-1, 0)), dtype=np.intp)
_TRIS = np.array(((0, 1, 2), (0, 2, 3)), dtype=np.intp)


def _polygon_pixels(shape_hw: tuple[int, int],
                    poly: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The panel pixels inside a polygon, gathered over its own bounding box.

    A full-canvas mask costs an allocation and a sweep of every pixel of the head
    to find the few thousand of an eye. The box is where they are.
    """
    height, width = shape_hw
    empty = (np.zeros(0, np.int32), np.zeros(0, np.int32))
    if poly.shape[0] < 3:
        return empty
    pts = np.round(poly).astype(np.int32)
    x0 = max(int(pts[:, 0].min()), 0)
    x1 = min(int(pts[:, 0].max()) + 1, width)
    y0 = max(int(pts[:, 1].min()), 0)
    y1 = min(int(pts[:, 1].max()) + 1, height)
    if x1 <= x0 or y1 <= y0:
        return empty
    mask = np.zeros((y1 - y0, x1 - x0), dtype=np.uint8)
    cv2.fillPoly(mask, [pts - np.array([x0, y0], dtype=np.int32)], 1)
    ys, xs = np.nonzero(mask)
    return ys + y0, xs + x0


def _roi(points: np.ndarray, width: int, height: int,
         pad: float) -> tuple[int, int, int, int]:
    """A padded bounding box of `points`, clipped to the canvas."""
    return (max(0, int(math.floor(points[:, 0].min() - pad))),
            max(0, int(math.floor(points[:, 1].min() - pad))),
            min(width, int(math.ceil(points[:, 0].max() + pad)) + 1),
            min(height, int(math.ceil(points[:, 1].max() + pad)) + 1))


def _tooth_pattern(u: np.ndarray, span: float, count: int,
                   lean: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per-pixel (value, edge shading, length) for one row of teeth.

    `u` is the pixel's position across its own scanline. Three things are folded
    out of it, and all three are what a row of teeth is rather than a band of
    white: the arch is only so wide, so the span fades to nothing toward the
    corners; each tooth is a convex surface, so it is brightest on its own centre
    line and falls away toward both gaps; and no two teeth are the same value or
    the same length, so the biting edge is a profile rather than a straight line.

    `lean` is how far the arch has been pulled toward the corners by a stretched
    mouth, which is why /i:/ and /a/ do not wear the same row.
    """
    half = 0.5 * span * (1.0 + lean)
    local = np.clip((u - (0.5 - half)) / (2.0 * half), 0.0, 1.0)
    along = local * count
    idx = np.clip(along.astype(np.int32), 0, count - 1)
    within = along - idx
    # Both profiles are sampled at the tooth centres rather than indexed, so a
    # five-tooth lower arch still gets the same symmetric fade to the canines that
    # the six-tooth upper one does.
    grid = (np.arange(count) + 0.5) / count
    axis = np.linspace(0.0, 1.0, TOOTH_TONE.size)
    tone = np.interp(grid, axis, TOOTH_TONE)
    length = 0.62 + 0.38 * np.interp(grid, axis, TOOTH_LENGTH)
    gap = np.minimum(within, 1.0 - within)
    edge = 1.0 - TOOTH_SEAM_DEPTH * np.exp(-(gap * count * 6.7) ** 2)
    edge *= 0.86 + 0.14 * np.sin(np.pi * within)
    return ((tone[idx] * edge).astype(np.float32),
            length[idx].astype(np.float32),
            local.astype(np.float32))


def _sample(img: np.ndarray, u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Bilinear, clamped to the edge pixels."""
    h, w = img.shape[:2]
    u = np.clip(u, 0.0, w - 1.0)
    v = np.clip(v, 0.0, h - 1.0)
    u0 = np.floor(u).astype(np.int32)
    v0 = np.floor(v).astype(np.int32)
    u1 = np.minimum(u0 + 1, w - 1)
    v1 = np.minimum(v0 + 1, h - 1)
    fu = (u - u0)[..., None]
    fv = (v - v0)[..., None]
    a = img[v0, u0] * (1.0 - fu) + img[v0, u1] * fu
    b = img[v1, u0] * (1.0 - fu) + img[v1, u1] * fu
    return a * (1.0 - fv) + b * fv


def _rasterize(canvas: np.ndarray, img: np.ndarray, src: np.ndarray,
               dst: np.ndarray, alpha: float = 1.0) -> None:
    """Paint many triangles of `img` onto `canvas` in one pass.

    Backward (destination -> source) is the only version that cannot leave holes:
    every output pixel is accounted for, while a forward walk drops pixels exactly
    when a triangle shrinks, which is what a closing eyelid does.

    The triangles are batched rather than looped because a lid band is a
    hundred-odd pixels of skin and a Pi 4 spent two thirds of a blink's frame time
    in the Python-level overhead of one call per triangle.
    """
    e1 = dst[:, 1, :] - dst[:, 0, :]
    e2 = dst[:, 2, :] - dst[:, 0, :]
    det = (e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0]).astype(np.float32)
    live = np.abs(det) > 1e-6
    if not live.any():
        return
    src, dst, det = src[live], dst[live], det[live]
    e1, e2 = e1[live], e2[live]
    height, width = canvas.shape[:2]
    x0 = np.clip(np.floor(dst[:, :, 0].min(axis=1)).astype(np.int32), 0, width - 1)
    y0 = np.clip(np.floor(dst[:, :, 1].min(axis=1)).astype(np.int32), 0, height - 1)
    x1 = np.clip(np.ceil(dst[:, :, 0].max(axis=1)).astype(np.int32) + 1, 0, width)
    y1 = np.clip(np.ceil(dst[:, :, 1].max(axis=1)).astype(np.int32) + 1, 0, height)
    keep = (x1 > x0) & (y1 > y0)
    if not keep.any():
        return
    if not keep.all():
        src, dst, det = src[keep], dst[keep], det[keep]
        e1, e2 = e1[keep], e2[keep]
        x0, y0, x1, y1 = x0[keep], y0[keep], x1[keep], y1[keep]
    # One shared window, sized to the widest triangle: each is solved from its own
    # corner, so the extra columns of the narrower ones are simply masked off below.
    rows = int((y1 - y0).max())
    cols = int((x1 - x0).max())
    gy, gx = np.mgrid[0:rows, 0:cols]
    gx = gx.astype(np.float32)[None]
    gy = gy.astype(np.float32)[None]
    px = gx + x0[:, None, None] - dst[:, 0, 0][:, None, None]
    py = gy + y0[:, None, None] - dst[:, 0, 1][:, None, None]
    inv = (1.0 / det)[:, None, None]
    a = (px * e2[:, None, None, 1] - py * e2[:, None, None, 0]) * inv
    b = (py * e1[:, None, None, 0] - px * e1[:, None, None, 1]) * inv
    inside = (a >= -1e-6) & (b >= -1e-6) & (a + b <= 1.0 + 1e-6)
    inside &= (gx < (x1 - x0)[:, None, None]) & (gy < (y1 - y0)[:, None, None])
    if not inside.any():
        return
    f1 = src[:, 1, :] - src[:, 0, :]
    f2 = src[:, 2, :] - src[:, 0, :]
    u = src[:, 0, 0][:, None, None] + a * f1[:, 0][:, None, None] \
        + b * f2[:, 0][:, None, None]
    v = src[:, 0, 1][:, None, None] + a * f1[:, 1][:, None, None] \
        + b * f2[:, 1][:, None, None]
    ys = (y0[:, None, None] + gy).astype(np.intp)[inside]
    xs = (x0[:, None, None] + gx).astype(np.intp)[inside]
    colour = _sample(img, u[inside], v[inside])
    if alpha >= 1.0:
        canvas[ys, xs, :3] = np.rint(colour)
    else:
        current = canvas[ys, xs, :3].astype(np.float32)
        canvas[ys, xs, :3] = np.rint(current + (colour - current) * alpha)


def _band_triangles(src_band: np.ndarray,
                    dst_band: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """A lid band's quads, split into triangles: (2 per column pair, 3, 2)."""
    nc, cols = _CORNERS.shape[0], dst_band.shape[1] - 1
    corner_r = _CORNERS[:, 0] % dst_band.shape[0]
    corner_c = _CORNERS[:, 1]
    quad = np.arange(cols)[:, None, None]
    idx_r = np.broadcast_to(corner_r[None, :, None], (cols, nc, 1))
    idx_c = corner_c[None, :, None] + quad
    pick_d = dst_band[idx_r, idx_c][:, :, 0, :]
    pick_s = src_band[idx_r, idx_c][:, :, 0, :]
    return (pick_s[:, _TRIS].reshape(-1, 3, 2),
            pick_d[:, _TRIS].reshape(-1, 3, 2))


@dataclass
class _Eye:
    """One eye's own sub-rig, in asset pixels."""

    pupil: np.ndarray            # (2,)
    upper: np.ndarray            # (LID_SAMPLES, 2) lid margin, open
    lower: np.ndarray
    travel_up: np.ndarray        # the slide that closes it
    travel_dn: np.ndarray
    band_up: np.ndarray          # (LID_BAND_ROWS, LID_SAMPLES, 2) travelling skin
    band_dn: np.ndarray
    radius: float                # eyeball disc radius
    ride: float = 0.0            # px the globe sits up in the opened aperture


def _bary_map(neutral: np.ndarray, tris: np.ndarray, out_w: int, out_h: int,
              sub: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Which mesh triangle covers each output pixel, and with what weights.

    Computed once. Per frame the whole face is then a single dense displacement
    gather plus one `cv2.remap`, instead of a Python loop over several hundred
    triangles - which on a Pi 4 is the difference between an animation and a
    slideshow, and which never leaves a hole where a skipped triangle used to be.
    """
    w, h = max(1, out_w // sub), max(1, out_h // sub)
    tri = np.full((h, w), -1, dtype=np.int32)
    b0 = np.zeros((h, w), dtype=np.float32)
    b1 = np.zeros((h, w), dtype=np.float32)
    b2 = np.zeros((h, w), dtype=np.float32)
    gy, gx = np.mgrid[0:h, 0:w]
    cx = gx * sub + sub * 0.5
    cy = gy * sub + sub * 0.5
    for k in range(tris.shape[0]):
        idx = tris[k]
        p0, p1, p2 = neutral[idx]
        e1 = p1 - p0
        e2 = p2 - p0
        det = e1[0] * e2[1] - e1[1] * e2[0]
        if abs(det) < 1e-6:
            continue
        x_lo = max(int(np.floor(min(p0[0], p1[0], p2[0]) / sub)), 0)
        x_hi = min(int(np.ceil(max(p0[0], p1[0], p2[0]) / sub)) + 1, w)
        y_lo = max(int(np.floor(min(p0[1], p1[1], p2[1]) / sub)), 0)
        y_hi = min(int(np.ceil(max(p0[1], p1[1], p2[1]) / sub)) + 1, h)
        if x_hi <= x_lo or y_lo >= y_hi:
            continue
        px = cx[y_lo:y_hi, x_lo:x_hi] - p0[0]
        py = cy[y_lo:y_hi, x_lo:x_hi] - p0[1]
        a = (px * e2[1] - py * e2[0]) / det
        b = (py * e1[0] - px * e1[1]) / det
        inside = (a >= -1e-6) & (b >= -1e-6) & (a + b <= 1.0 + 1e-6)
        inside &= tri[y_lo:y_hi, x_lo:x_hi] < 0
        if not inside.any():
            continue
        sel = (slice(y_lo, y_hi), slice(x_lo, x_hi))
        tri[sel][inside] = k
        b0[sel][inside] = (1.0 - a - b)[inside]
        b1[sel][inside] = a[inside]
        b2[sel][inside] = b[inside]
    return tri, b0, b1, b2


class Rig:
    """Turns a `Pose` into pixels by warping one measured face and nothing else.

    There is exactly one identity in here. Every layer - skin mesh, eyeball disc,
    both eyelids, the mouth cavity - is sampled from the same reference crop, so
    blinking, talking and smiling deform *his* face rather than swapping in a
    different one. That is the whole reason this module exists.
    """

    def __init__(self, model: FaceModel, texture: np.ndarray,
                 out_scale: float = 1.0, field_sub: int = 2) -> None:
        self.m = model
        tex = texture.astype(np.float32)
        if tex.shape[2] == 3:
            tex = np.dstack([tex, np.ones(tex.shape[:2], np.float32)])
        self.tex = np.ascontiguousarray(
            np.rint(tex[..., :3] * 255.0).astype(np.uint8))
        # The matte is his real hairline, and it goes through the same warp as
        # the colour. A mesh outline is straight chords between lattice rows; on
        # hair that reads as a cut-out however good the skin inside it is.
        #
        # The warp source is 8-bit, not float. Every pixel of the panel used to be
        # remapped as four float32 channels and then converted back to bytes at the
        # end of the frame - on a Pi 4 that tail was most of the frame time, and it
        # threw away the rounding the source already had. The matte gain is baked in
        # here instead of multiplied over the canvas thirty times a second.
        gain = np.ones(4, dtype=np.float32)
        gain[3] = ALPHA_GAIN
        self.warp = np.ascontiguousarray(
            np.clip(np.rint(tex * gain * 255.0), 0.0, 255.0).astype(np.uint8))
        self.out_scale = float(out_scale)
        self.h, self.w = self.tex.shape[:2]
        self.out_w = max(1, int(round(self.w * self.out_scale)))
        self.out_h = max(1, int(round(self.h * self.out_scale)))
        self.xy, self.pinned = build_lattice(model)
        self.z = dome_depth(model, self.xy)
        self.tris = build_mesh(self.xy, model)
        neutral = self._transform(self.xy, Pose())
        self.neutral = neutral
        self.field_sub = max(1, int(field_sub))
        tri, b0, b1, b2 = _bary_map(neutral, self.tris, self.out_w, self.out_h,
                                    self.field_sub)
        self._tri = tri
        self._b = (b0, b1, b2)
        self._v = np.zeros((3,) + tri.shape, dtype=np.int32)
        covered = tri >= 0
        safe = np.where(covered, tri, 0)
        self._v[0] = self.tris[safe, 0]
        self._v[1] = self.tris[safe, 1]
        self._v[2] = self.tris[safe, 2]
        gy, gx = np.mgrid[0:tri.shape[0], 0:tri.shape[1]]
        self._grid_x = (gx * self.field_sub + self.field_sub * 0.5).astype(np.float32)
        self._grid_y = (gy * self.field_sub + self.field_sub * 0.5).astype(np.float32)
        cover = cv2.resize(covered.astype(np.uint8), (self.out_w, self.out_h),
                           interpolation=cv2.INTER_NEAREST)
        # A rejected sliver triangle leaves a one-pixel hole; closing keeps the
        # matte continuous across it.
        cover = cv2.morphologyEx(cover, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        # The per-frame arithmetic is masked on the coarse grid, where it costs a
        # quarter of the pixels, instead of over the finished canvas with a boolean
        # gather. Outside the mesh the map must stay an identity, so a pixel the
        # lattice does not cover keeps its own source coordinate rather than
        # sampling the head over the backdrop. The panel scale is folded in here so
        # the frame only has to subtract the displacement from a divided grid.
        self._covered = (cv2.resize(cover, (tri.shape[1], tri.shape[0]),
                                    interpolation=cv2.INTER_NEAREST)
                         .astype(np.float32)[..., None] / self.out_scale)
        gy, gx = np.mgrid[0:self.out_h, 0:self.out_w]
        self._g = (np.stack([gx, gy], axis=-1).astype(np.float32) / self.out_scale)
        self._map = np.zeros((self.out_h, self.out_w, 2), dtype=np.float32)
        self.eyes = [self._build_eye(i) for i in range(2)]
        self.skin = self._build_closed_skin()
        self.mouth = self._build_mouth()

    # -- construction ------------------------------------------------------ #

    def _build_closed_skin(self) -> np.ndarray:
        """The source with its eyes filtered out, for the closed-eye state.

        A blink that is only two lids sliding together has to assemble itself out
        of open-eye pixels: the lower band drags the under-eye ring up to the seam,
        and where the two bands leave a gap the warped open eye shows through.

        This is a median rather than an inpaint because the thing to remove is both
        dark and bright - the ring and the lashes on one side, the sclera on the
        other - while the broad shading of the lid has to survive untouched. Filling
        the aperture with an interpolated patch instead produced skin that was
        flatter and paler than the skin around it, and read as a slab.
        """
        return cv2.GaussianBlur(cv2.medianBlur(self.tex, CLOSED_MEDIAN), (0, 0),
                                CLOSED_SMOOTH)

    def _build_eye(self, index: int) -> _Eye:
        eye = self.m.eyes[index]
        outer = np.array(eye["outer"], dtype=np.float64)
        inner = np.array(eye["inner"], dtype=np.float64)
        upper = _lid(eye, "lid_up", outer, eye["upper"], inner)
        lower = _lid(eye, "lid_dn", outer, eye["lower"], inner)
        # The line the two lids meet on belongs to the closed eye, not to the rest
        # pose, so it is measured before the idle lift is applied. Raising the
        # opening then lengthens the lid's travel rather than moving where a blink
        # lands, and a blink still shuts on the same line it always did.
        #
        # It stops a sliver short of the lower lid on purpose: that last sliver is
        # the lower lid's own ride, and a blink that lands exactly on a lash line
        # leaves the two bands' rasterisers finishing on one pixel with the original
        # open eye showing between them.
        closure = upper + (lower - upper) * CLOSURE_TRAVEL
        lift = LID_RAISE * float(self.m.iris_r)
        upper = upper - np.array([0.0, lift])
        travel_up = closure - upper
        travel_dn = (closure - lower) * BLINK_LIFT
        # The lid's own skin, gathered above the margin by exactly the distance
        # the margin travels. Shorter than that and a closing lid leaves a strip
        # of the open eye uncovered between itself and the brow, which is not a
        # subtle error but a smear straight across the eyeball.
        # Each margin sample travels its own distance - the centre of the lid
        # moves, the corners do not - so the skin each one unfolds from has to be
        # gathered by that same amount. One averaged band height leaves a strip of
        # the open eye showing under the closed lid.
        gather = (np.arange(LID_BAND_ROWS) / (LID_BAND_ROWS - 1.0) - 1.0)[:, None, None]
        reach = (lower - upper) * LID_GATHER
        band_up = upper[None, :, :] - reach[None, :, :] * -gather
        band_dn = lower[None, :, :] + reach[None, :, :] * -gather
        pupil = np.array(self.m.pupils[index], dtype=np.float64)
        # The disc has to reach the *farthest* point of the aperture, not the
        # widest: this face's pupils sit a few pixels off the aperture centre.
        spread = float(np.hypot(*(np.vstack([upper, lower]) - pupil).T).max())

        return _Eye(pupil=np.array(self.m.pupils[index], dtype=np.float64), upper=upper,
                    lower=lower, travel_up=travel_up, travel_dn=travel_dn,
                    band_up=band_up, band_dn=band_dn, ride=lift * GLOBE_RIDE,
                    radius=max(1.0, spread) * 1.06)

    def _build_mouth(self) -> dict[str, np.ndarray]:
        mo = self.m.mouth
        cl = np.array(mo["cornerL"], dtype=np.float64)
        cr = np.array(mo["cornerR"], dtype=np.float64)
        top = np.array(mo["upper_top"], dtype=np.float64)
        bot = np.array(mo["lower_bottom"], dtype=np.float64)
        line = float(mo["line"][1])
        upper = _bezier(cl, np.array([top[0], line - 3.0]), cr)
        lower = _bezier(cl, np.array([bot[0], line + 1.0]), cr)
        return {"upper": upper, "lower": lower,
                "open": float(bot[1] - line) + self.m.eye_unit * 0.18}

    # -- per-frame geometry ------------------------------------------------ #

    def _transform(self, pts: np.ndarray, pose: Pose) -> np.ndarray:
        """Run arbitrary points through the same deform-and-turn pipeline."""
        pts = np.atleast_2d(np.asarray(pts, dtype=np.float64))
        z = dome_depth(self.m, pts)
        moved = deform(self.m, pts, z, np.zeros(pts.shape[0], dtype=bool), pose)
        return project(self.m, moved, pose) * self.out_scale

    def _eye_stack(self, eye: _Eye, blink: float) -> np.ndarray:
        """Every point of one eye for one frame, in one flat column.

        The lid's skin and the place it lands are stacked separately because
        they are not the same sweep: the skin sits still at rest and the margin
        travels, and a band built by translating the source by the travel has to
        be as tall as the travel, which is more eyelid than this face has.
        """
        n = LID_BAND_ROWS * LID_SAMPLES
        f = (np.arange(LID_BAND_ROWS) / (LID_BAND_ROWS - 1.0))[:, None, None]
        ride = blink ** BLINK_LIFT_CURVE
        up = eye.upper + eye.travel_up * blink
        dn = eye.lower + eye.travel_dn * ride
        # The lash line the band has to swallow sits exactly on the band's top
        # row, so a boundary pixel short leaves it showing as a dark arc.
        bu_dst = (eye.upper[None, :, :] - np.array([0.0, LID_SEAM])
                  + (eye.travel_up * blink * f)[None, :, :])
        # The lower band travels; it is not squeezed. Its source is a strip of skin
        # below the lash line roughly three times deeper than the distance the margin
        # moves, and mapping that whole strip into the travel paints his under-eye
        # ring inside a closed eye. Translating it puts the skin that sat immediately
        # under the lid line where the lid line now is, which is what a rising lower
        # lid actually does.
        bd_dst = eye.band_dn + ((eye.travel_dn - np.array([0.0, LID_SEAM]))
                                * ride)[None]
        parts = [up, dn, eye.band_up.reshape(-1, 2), eye.band_dn.reshape(-1, 2),
                 bu_dst.reshape(-1, 2), bd_dst.reshape(-1, 2), eye.pupil[None, :]]
        out = np.concatenate(parts, axis=0)
        assert out.shape[0] == 2 * LID_SAMPLES + 4 * n + 1
        return out

    def _split(self, out: np.ndarray) -> dict[str, np.ndarray]:
        n, b = LID_SAMPLES, LID_BAND_ROWS * LID_SAMPLES

        def band(i: int) -> np.ndarray:
            return out[i:i + b].reshape(LID_BAND_ROWS, n, 2)

        return {"upper": out[:n], "lower": out[n:2 * n],
                "band_up": band(2 * n), "band_dn": band(2 * n + b),
                "dst_up": band(2 * n + 2 * b), "dst_dn": band(2 * n + 3 * b),
                "pupil": out[-1]}

    def _mouth_polygon(self, open_amount: float, pose: Pose) -> np.ndarray:
        upper = self.mouth["upper"]
        n = upper.shape[0]
        # The aperture has to pinch shut at the corners. Dropping the lower lip by
        # a flat amount everywhere gives a rectangle, and a rectangle over a
        # beard reads as a sticker no matter how good the teeth are.
        frac = np.linspace(0.0, 1.0, n)
        taper = np.sin(np.pi * frac) ** 0.6
        lower = self.mouth["lower"] + np.column_stack([
            np.zeros(n), self.mouth["open"] * open_amount * taper])
        out = self._transform(np.concatenate([upper, lower], axis=0), pose)
        return np.vstack([out[:n], out[n:][::-1]])

    # -- rendering --------------------------------------------------------- #

    def render(self, pose: Pose) -> np.ndarray:
        """RGBA, premultiplied-ready, in output pixels.

        The alpha channel is the point: the kiosk owns the backdrop, so a head
        that turns simply uncovers it instead of uncovering a reconstruction of
        the head that used to sit there.
        """
        dst = self._transform(self.xy, pose)
        disp = (dst - self.neutral).astype(np.float32)
        b0, b1, b2 = self._b
        coarse = (b0[..., None] * disp[self._v[0]]
                  + b1[..., None] * disp[self._v[1]]
                  + b2[..., None] * disp[self._v[2]])
        coarse *= self._covered
        if self.field_sub > 1:
            fine = cv2.resize(coarse, (self.out_w, self.out_h), interpolation=cv2.INTER_LINEAR)
        else:
            fine = coarse
        # One 2-channel map, built by a single subtract: the source coordinate is
        # the pixel's own position divided by the panel scale, minus the
        # displacement. `self._g` is the divided grid, computed once at build.
        np.subtract(self._g, fine, out=self._map)
        canvas = cv2.remap(self.warp, self._map, None, cv2.INTER_LINEAR,
                           borderMode=cv2.BORDER_REPLICATE)

        neutral_eyes = getattr(self, "_neutral_eyes", None)
        if neutral_eyes is None:
            neutral_eyes = [self._split(self._transform(self._eye_stack(e, 0.0), Pose()))
                            for e in self.eyes]
            self._neutral_eyes = neutral_eyes
        for i, eye in enumerate(self.eyes):
            blink = pose.blink_left if i == 0 else pose.blink_right
            frame = self._split(self._transform(self._eye_stack(eye, blink), pose))
            self._draw_eye(canvas, eye, frame, neutral_eyes[i], pose, blink)
        opening = mouth_aperture(pose)
        if opening > 0.03:
            poly = self._mouth_polygon(opening, pose)
            self._draw_mouth(canvas, poly, opening, pose)
        return canvas

    def _draw_eye(self, canvas: np.ndarray, eye: _Eye, frame: dict[str, np.ndarray],
                  neutral: dict[str, np.ndarray], pose: Pose,
                  blink: float) -> None:
        poly = np.vstack([frame["upper"], frame["lower"][::-1]])
        # How far into the closed-eye state this frame is. It starts before the lids
        # actually meet so the skin swap is finished at full closure rather than
        # arriving on the last frame of the blink.
        shut = float(_smoothstep(LID_SHUT_FROM, LID_SHUT_TO, blink))
        ys, xs = _polygon_pixels((self.out_h, self.out_w), poly)
        if not len(xs):
            return
        # The eyeball is his own pixels, gathered through the mesh's own
        # correspondence. Transforming it as a rigid disc put his crisp lash line
        # a few pixels off the blurred one the coarse field had already painted
        # around it, and two lash lines a few pixels apart is a dark ring.
        slide = pose.gaze[0] * (GAZE_TRAVEL * eye.radius)
        # The ride is a constant, so it travels with the gaze rather than adding
        # to its range: the eye still looks the same distance in every direction,
        # from a socket that sits higher in the aperture.
        rise = pose.gaze[1] * (GAZE_TRAVEL * eye.radius) + eye.ride
        globe = _sample(self.tex, self._map[ys, xs, 0] + slide,
                        self._map[ys, xs, 1] + rise)
        # The upper lid shades the top of the globe, following the margin column
        # by column. Anchored instead to the margin's average height, the band
        # lay across the pupil - and a shadowed pupil reads as a sleepy eye no
        # matter where the lid actually is. The reference already carries his own
        # lid shadow, so this one only has to keep it from lifting off.
        ux = frame["upper"][:, 0]
        order = np.argsort(ux)
        margin = np.interp(xs, ux[order], frame["upper"][order, 1])
        radius = eye.radius * self.out_scale
        depth = 1.0 - np.clip((ys - margin) / max(4.0, radius * LID_SHADE_REACH),
                              0.0, 1.0)
        globe *= (1.0 - LID_SHADE * depth)[:, None]
        canvas[ys, xs, :3] = np.rint(globe).astype(np.uint8)
        self._draw_band(canvas, neutral["band_up"], frame["dst_up"])
        self._draw_band(canvas, neutral["band_dn"], frame["dst_dn"])
        if shut > 0.0:
            # A closed lid is not made of open-eye skin. Both bands carry features
            # with them when they travel - the upper one drags the lash line, the
            # lid crease and the brow's own shadow down over the eye, which is the
            # dark crescent, and the lower one drags the under-eye ring up to meet
            # it.
            #
            # The repair is confined to the aperture and a lid's height above it
            # rather than painted over the bands, because a band is triangulated as
            # one strip from its first row to its last: repainting a band substitutes
            # a chord-edged hexagon of flat skin across the lid, and its own
            # silhouette is a worse artifact than the line it hid.
            self._seal_aperture(canvas, frame, shut)
            self._draw_lash_line(canvas, frame["upper"], shut)

    def _draw_lash_line(self, canvas: np.ndarray, margin: np.ndarray,
                        shut: float) -> None:
        """One soft line along the seam the two lids made.

        Weighted down to a fraction of the lashes it replaces: those were a real
        dark line arriving at the seam because a real dark line was painted there
        in the photograph, and they read as a crescent because they came with the
        crease and a second edge behind them.
        """
        n = margin.shape[0]
        taper = np.sin(np.pi * np.linspace(0.0, 1.0, n)) ** 0.6
        half = (0.5 + 0.9 * taper) * max(1.0, self.out_scale)
        tan = np.gradient(margin, axis=0)
        norm = np.maximum(1e-6, np.linalg.norm(tan, axis=1))
        # The margin runs left to right, so this normal points down the face.
        nor = np.stack([-tan[:, 1], tan[:, 0]], axis=-1) / norm[:, None]
        poly = np.vstack([margin + nor * half[:, None],
                          (margin - nor * half[:, None])[::-1]])
        sigma = LASH_BLUR * self.out_scale
        x0, y0, x1, y1 = _roi(poly, self.out_w, self.out_h, sigma * 3.0)
        if x1 <= x0 or y1 <= y0:
            return
        hard = np.zeros((y1 - y0, x1 - x0), dtype=np.float32)
        cv2.fillPoly(hard, [np.rint(poly - [x0, y0]).astype(np.int32)], 1.0)
        ink = cv2.GaussianBlur(hard, (0, 0), sigma)
        peak = float(ink.max())
        if peak <= 0.0:
            return
        ink *= shut * LASH_STRENGTH / peak
        region = canvas[y0:y1, x0:x1, :3].astype(np.float32)
        # The palette in this module is 0..1 and the canvas is 0..255: mixing them
        # without the scale pulls the line to zero, which is a black stroke - the
        # very crescent this pass exists to remove.
        canvas[y0:y1, x0:x1, :3] = np.rint(
            region + (LASH_INK[None, None, :] * 255.0 - region)
            * ink[..., None]).astype(np.uint8)

    def _seal_aperture(self, canvas: np.ndarray, frame: dict[str, np.ndarray],
                       shut: float) -> None:
        """The closed-eye state: his own lid skin, smoothed and level-matched.

        Two leaks, both measured off the panel. Inside the aperture the bands'
        rasterisers finish a pixel apart and the base warp - still his open eye -
        shows through the gap. Above it the travelling lid drags down the shading its
        source strip carried: the crescent lands sixteen to eighteen pixels over the
        closure line, so a seal grown a couple of pixels past the margins never
        reaches it, and the reach below has to be a lid's height rather than a seam.

        The substitute is his eye-free skin shifted to the level the lid already
        sits at. That match is the whole difference between this and the patch tried
        first: the eye-free skin measures 79 where the lit lid measures 110, so an
        unshifted fill paints a dark slab over the dome it was meant to clean, and a
        band repainted through its own triangulation adds a chord-edged hexagon on
        top. Neither of those is a lid.
        """
        span = np.vstack([(frame["upper"] - np.array([0.0, CLOSED_REACH_PX * shut])),
                          (frame["lower"] + np.array([0.0, CLOSED_SEAL_PX]))[::-1]])
        feather = CLOSED_FEATHER * self.out_scale
        x0, y0, x1, y1 = _roi(span, self.out_w, self.out_h, feather)
        if x1 <= x0 or y1 <= y0:
            return
        mask = np.zeros((y1 - y0, x1 - x0), dtype=np.float32)
        cv2.fillPoly(mask, [np.rint(span - [x0, y0]).astype(np.int32)], 1.0)
        mask = cv2.GaussianBlur(mask, (0, 0), feather)
        peak = float(mask.max())
        if peak <= 0.0:
            return
        mask *= shut / peak
        here = self._map[y0:y1, x0:x1]
        skin = _sample(self.skin, here[..., 0], here[..., 1])
        region = canvas[y0:y1, x0:x1, :3].astype(np.float32)
        inside = mask > 0.5
        if inside.any():
            # One number for the whole lid: the median is the level the lid is
            # already showing, and the substitute keeps its own broad shading
            # instead of being flattened to it.
            lift = float(np.median((region[inside] - skin[inside]) @ _LUMA))
            skin = skin + lift
        canvas[y0:y1, x0:x1, :3] = np.clip(
            np.rint(region + (skin - region) * mask[..., None]),
            0.0, 255.0).astype(np.uint8)

    def _draw_band(self, canvas: np.ndarray, src_band: np.ndarray,
                   dst_band: np.ndarray, img: np.ndarray | None = None,
                   alpha: float = 1.0) -> None:
        """Warp the lid's own skin from where it sits at rest to where it now is.

        One quad per pair of adjacent margin samples, spanning the band's whole
        height. The curve that has to be exact is the lid margin, and that is
        sampled across; subdividing vertically as well costs sixty-four warps a
        frame to move a strip of skin only a few pixels deep.
        """
        src, dst = _band_triangles(src_band / self.out_scale, dst_band)
        _rasterize(canvas, self.tex if img is None else img, src, dst, alpha)

    def _draw_mouth(self, canvas: np.ndarray, poly: np.ndarray, opening: float,
                    pose: Pose) -> None:
        """The cavity between his own lips, once the jaw has actually dropped.

        Everything here is dark-first: an open mouth is a hole in a face, and the
        one way to make it read as a painted-on rectangle is to fill it with
        uniform black or with a full-width strip of teeth.
        """
        # The aperture is a hole with a rim, and the rim is the lip's own edge. A
        # binary polygon mask puts a one-pixel stair-step on that edge, which at
        # panel scale is the difference between a mouth and a black cut-out, so the
        # fill is feathered and its pixels gathered from the feather rather than
        # from the shape.
        feather = MOUTH_EDGE_FEATHER * self.out_scale
        x0, y0, x1, y1 = _roi(poly, self.out_w, self.out_h, feather + 1.0)
        if x1 <= x0 or y1 <= y0:
            return
        core = np.zeros((y1 - y0, x1 - x0), dtype=np.float32)
        cv2.fillPoly(core, [np.rint(poly - [x0, y0]).astype(np.int32)], 1.0)
        mask = cv2.GaussianBlur(core, (0, 0), feather)
        peak = float(mask.max())
        if peak <= 0.0:
            return
        mask /= peak
        ry, rx = np.nonzero(mask > 0.004)
        if not len(rx):
            return
        alpha = mask[ry, rx]
        ys, xs = ry + y0, rx + x0
        top = int(ys.min())
        span = max(1.0, float(ys.max() - top))
        t = ((ys - top) / span).astype(np.float32)

        # One horizontal coordinate per pixel, measured inside its own scanline, so
        # the tooth rows can be arced and inset rather than squared off by the mask.
        u = np.zeros(len(xs), dtype=np.float32)
        width = np.zeros(len(xs), dtype=np.float32)
        order = np.argsort(ry, kind="stable")
        ysort, xsort = ry[order], rx[order]
        bounds = np.nonzero(np.diff(ysort))[0] + 1
        for lo, hi in zip(np.concatenate(([0], bounds)),
                          np.concatenate((bounds, [len(ysort)])), strict=True):
            row = xsort[lo:hi]
            sel = order[lo:hi]
            w = float(row[-1] - row[0])
            width[sel] = w
            if w > 0.0:
                u[sel] = (row - row[0]) / w
        wide = (width >= TEETH_MIN_WIDTH).astype(np.float32)
        arch = 1.0 - (2.0 * u - 1.0) ** 2          # 1 mid-mouth, 0 at the corners

        # -- the hole -------------------------------------------------------- #
        # Three depths rather than one value: the palate just inside the upper lip,
        # the throat behind it, the tongue on the floor. A cavity with no red in it
        # reads as a painted-on void, and a void with one flat value reads as a
        # sticker - which is what the near-black fill used to be.
        back = np.clip(t / THROAT_DEPTH, 0.0, 1.0)
        colour = (PALATE_TONE[None, :] * (1.0 - back[:, None])
                  + THROAT_TONE[None, :] * back[:, None])
        # The lip overhangs the opening, so the top of the hole is in shadow and the
        # floor catches the light. This ramp belongs to the cavity alone - letting it
        # land on the enamel afterwards is what turned the teeth grey. The floor of
        # the ramp is 0.55 rather than 0.30 because at 0.30 the top of the cavity
        # multiplied down into the same near-black as its middle.
        colour *= np.clip(0.55 + 0.45 * (t / 0.26), 0.0, 1.0)[:, None]
        colour *= (1.0 - 0.45 * (1.0 - arch))[:, None]
        tongue = np.clip((t - (1.0 - TONGUE_REACH)) / TONGUE_REACH, 0.0, 1.0)
        # The floor narrows to a point at the corners, and `wide` is zero there - but
        # a mouth whose warm floor stops where its teeth do is a mouth with a black
        # wedge in it, so the corners keep part of the tongue.
        tongue *= (0.45 + 0.55 * wide) * np.clip((opening - TONGUE_FROM) / 0.35, 0.0, 1.0)
        colour = colour * (1.0 - tongue)[:, None] + TONGUE_TONE[None, :] * tongue[:, None]
        colour *= float(np.clip(0.6 + 0.4 * opening, 0.0, 1.0))

        # -- what the teeth are doing ---------------------------------------- #
        # The aperture decides *whether* the row shows; the viseme decides how long,
        # how wide and how many of them. Neither dims the enamel - a tooth is not a
        # translucent decal, and an opacity ramp on the tooth itself is how a row
        # starts reading as a smudge. A fixed band at a fixed alpha could not make
        # /i:/, /a/ and /u/ differ, which is why every sound of the same volume wore
        # the same teeth.
        exposed = float(_smoothstep(0.10, 0.26, opening))
        vis = float(np.clip(0.55 + 0.60 * pose.spread + 0.45 * pose.lower
                            - 0.75 * pose.pucker + 0.35 * opening, 0.0, 1.0))
        show = exposed * min(1.0, vis * 1.8)
        lean = 0.22 * pose.spread - 0.30 * pose.pucker
        # A stretched mouth bares the arch and pulls it wide; a rounded one closes
        # over it and narrows it to the front teeth.
        bare = float(np.clip(0.72 + 0.30 * pose.spread + 0.25 * pose.lower
                             - 0.45 * pose.pucker, 0.25, 1.25))

        # The upper row hangs from the gum line, which only exists once the lip has
        # lifted far enough to uncover it; below that the teeth start at the top of
        # the aperture. Each row is feathered at both ends - at its biting edge, and
        # where it disappears into its own gum - because a hard straight line along
        # the aperture's own edge is the other half of the rectangle.
        gum_line = GUM_REACH * show * np.clip((opening - GUM_FROM) / (1.0 - GUM_FROM),
                                              0.0, 1.0)
        tone, length, local = _tooth_pattern(u, TOOTH_SPAN_U, TOOTH_COUNT, lean)
        edge = np.clip((local - UPPER_INSET) / UPPER_INSET_SPAN, 0.0, 1.0) * wide
        reach = UPPER_REACH * (1.0 + UPPER_ARC * arch) * length * bare
        up = (np.clip((gum_line + reach - t) / UPPER_FEATHER, 0.0, 1.0)
              * np.clip((t - gum_line) / UPPER_FEATHER, 0.0, 1.0))
        up *= edge * show
        shade = 1.0 - UPPER_EDGE_SHADE * np.clip(
            t / np.maximum(gum_line + reach, 1e-6), 0.0, 1.0)
        paint = ENAMEL[None, :] * (tone * shade * (0.80 + 0.20 * arch))[:, None]
        colour = colour * (1.0 - up)[:, None] + paint * up[:, None]

        # Gum is a band, not a fill: it darkens toward the lip and brightens where it
        # meets the tooth it feeds.
        gum = np.clip((gum_line - t) / GUM_FEATHER, 0.0, 1.0) * edge
        gum_tone = GUM_TONE[None, :] \
            * (0.68 + 0.32 * np.clip(t / max(gum_line, 1e-6), 0.0, 1.0))[:, None]
        colour = colour * (1.0 - gum)[:, None] + gum_tone * gum[:, None]

        # The lower arch is a wide opening's business alone, and it stays in that
        # lip's shadow so it never competes with the row above it.
        low_tone, low_len, low_local = _tooth_pattern(u, LOWER_SPAN_U, LOWER_COUNT, lean)
        dn_reach = LOWER_REACH * (1.0 + LOWER_ARC * arch) * low_len * bare
        dn = (np.clip((dn_reach - (1.0 - t)) / UPPER_FEATHER, 0.0, 1.0)
              * np.clip((1.0 - t) / UPPER_FEATHER, 0.0, 1.0))
        dn *= (np.clip((low_local - UPPER_INSET) / UPPER_INSET_SPAN, 0.0, 1.0) * wide
               * show * np.clip((opening - LOWER_FROM) / (1.0 - LOWER_FROM), 0.0, 1.0))
        dn_shade = 0.72 - LOWER_SHADE * np.clip(
            (1.0 - t) / np.maximum(dn_reach, 1e-6), 0.0, 1.0)
        colour = colour * (1.0 - dn)[:, None] \
            + ENAMEL[None, :] * (low_tone * dn_shade)[:, None] * dn[:, None]
        # Only now does the hole meet the face: the feather carries the rim onto his
        # own lip pixels instead of ending them at a rasterised edge.
        region = canvas[y0:y1, x0:x1, :3].astype(np.float32) / 255.0
        region[ry, rx] = region[ry, rx] * (1.0 - alpha[:, None]) + colour * alpha[:, None]
        canvas[y0:y1, x0:x1, :3] = np.rint(
            np.clip(region, 0.0, 1.0) * 255.0).astype(np.uint8)
