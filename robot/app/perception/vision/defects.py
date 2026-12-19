"""Finger counting from the convexity defects of a hand's contour.

This is the classical OpenCV answer to "how many fingers are up", and it is here
to be *measured* against the deployed row-profile counter in `hands.py`, not to
replace it. The two read different things from the same silhouette: `hands.py`
counts how many separate skin runs sit above the widest row, while this counts
the V-shaped dents in the contour's convex hull and the tips that stand between
them. A dent is stronger evidence of a gap between two fingers than a row crossing
it is, and it survives a hand that is tilted, which the row profile does not.

The measurement has now been made, and this geometry won it: 174 of 218 real
labelled frames against the row profile's 73 on the identical silhouettes (see the
corpus note below). The shipped tier still runs the row profile, so switching it
over is a decision that now has evidence behind it rather than one that needs
inventing.

Why the depths are recomputed from the points instead of read from
`cv2.convexityDefects`: that call returns depth as a 16.16 fixed-point integer in
OpenCV 4.x and the convention has moved between releases. The three point indices
it returns have not moved, so this takes the indices and does its own arithmetic.
That keeps one measurement honest across the 4.10.0 on the Pi and the 5.0.0 on the
dev host, instead of quietly scaling every depth by 256 on one of them.

Measured 2026-10-19 against the first corpus of real fingers this board has ever
held: 218 frames of the operator showing 1, 2, 3, 4 and 5 fingers to the CSI eye,
with 73 frames of nobody in shot, labelled by the clock before any frame was read
(`logs/hand_sequence.py`, scored by `logs/counter_compare.py` and
`logs/tune_defects.py`). Silhouettes came from motion, not colour - see
`hands.py` for why every chroma rule failed.

At those frames this counter speaks a number on 105 of them and is right on 101:
96% of the counts it says out loud are true, and the other 4 are a four read as
"two" or a five read as "four". It stays silent on the 40 hand frames it cannot
prove and on 73 of 73 empty ones - 174 of 218 by the modal answer per phase. The
same silhouettes given to the shipped row-profile geometry score 73 of 218: 83 of
the 145 frames that hold a hand come back as exactly two fingers no matter how many
are up, because a raised finger puts the widest row at the knuckles.

Three settings are decided by that measurement rather than by preference.
`TIP_PROMINENCE` was 0.70, which dropped the thumb off a spread palm and read five
as four in 27 of the 29 frames where five were up; 0.64 recovers it (26 of 29 read
as five) without inventing a second tip on the drawn single finger, which anything
at or below 0.63 does, and 0.65 gives back eight real frames for no synthetic gain.
`EDGE_MARGIN_RATIO` is the one that matters for speaking: the single pointing hand
was cut by the right border of the frame (the aim problem in `docs/VISION_BENCH.md`),
a hull vertex on the border is exactly as prominent as a fingertip, and the counter
answered "2" on 13 frames and "3" on one. Withdrawing the verdict when any tip sits
on the border took the confidently-wrong frames from 20 to 4 and cost nothing - the
same 174 of 218, all five drawn poses still correct. 0.05 loses a real frame for no
gain; 0.12 starts cutting the drawn hands. `MAX_VALLEY_ANGLE` stays at 100: with the
border gate in place, 90 buys one frame of modal score (175) and refuses the drawn
single finger outright, which is a lost capability rather than a safer silence.
`MIN_DEPTH_RATIO` moved the result by at most one frame anywhere in the sweep, so it
stays where it was.

What is still NOT verified: any other person, any other room, any other light. The
one-finger frames this counter saw all refused, because the motion silhouette
carries the forearm in with the finger and the only thing that separates them from
a real second fingertip is that the hand enters the frame at the border. Worse, on
the drawn rig this geometry reads a raised single finger as two: the hull's one
accepted dent joins the fingertip to a *corner of the palm*, and both ends of a
dent are counted as tips. That dent opens at 94-96 degrees, while every genuine
gap between two raised fingers opens at 15-61 degrees, which is what the skeleton
fallback below keys on.

The skeleton fallback (added 2026-11-23). When the hull cannot settle a count - it
refused with a hand in frame, or its sole dent is a wide palm-corner dent, or it
read four fingers (the one number it is measured to lose) - the same silhouette is
thinned to a one-pixel skeleton and its endpoints are classified by the distance
transform: an endpoint whose half-width is under 30% of the palm's is a fingertip,
anything thicker is the palm, wrist or forearm. The thinning is Zhang-Suen in
plain numpy so the Pi's OpenCV 4.10 and the dev host's 5.0 produce the same
skeleton, and the mask is cropped to its bounding box first because a full
320x240 thinning costs 120 ms. An ordinary answer never pays for this: a 1, 2, 3
or 5 read by the hull is returned before the skeleton is built.

Measured on the drawn rig only (poses 0-5, rotations 0-90 degrees, blur 0-21,
noise, fatter and thinner silhouettes): the fallback corrects the single-finger
two, counts a five whose arm is cut by the frame, and raises the lost fifth
finger, on all 106 cases. It does NOT make the 218-frame corpus result better -
that corpus was not re-run - so on a real hand its accuracy is UNVERIFIED. It
refuses when a thin tip itself touches the frame border (the fingertip is cut, not
the arm) and when any tip is not clearly thin. Heavy blur is the known place it
loses: it merged a drawn five into one at blur 18-21, where the hull was still
right, so the fallback never replaces a hull count with a smaller one.

Honest failure modes, in the order they bite:
- Fingers held at exactly the same height vanish. A convex hull cannot see a tip
  that is collinear with its neighbours, so three equal-length fingers present one
  flat top edge and read as one. Found by the first version of the drawn-hand rig,
  where every pose came out with a single valley.
- A folded finger's knuckle can stand far enough from the palm to read as a tip.
  The depth and angle gates are what hold it back; both were set on the corpus
  described above, and neither moved the result anywhere in the sweep.
- A thumb held across the palm makes one wide, shallow dent that is not a gap.
- A hand rotated sideways, blurred, or partly out of frame produces no accepted
  valleys at all; the hull then refuses and the skeleton fallback answers only if
  it can see clearly thin tips, otherwise this module refuses rather than guessing.
- Two hands in frame are counted as one bigger hand. Nothing here separates them;
  only a landmark model does, and this CPU cannot run one (see `hands.py`).

Perception only; no motor path (AGENTS.md).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from math import atan2, degrees, hypot

# Ratios, so they hold at any camera resolution or hand distance.
MIN_AREA_FRACTION = 0.02  # same gate as hands.raw_finger_count, deliberately
MIN_DEPTH_RATIO = 0.10  # a dent must be this deep relative to the blob's radius
MAX_VALLEY_ANGLE = 100.0  # degrees at the floor; a wide shallow dent is not a gap
MIN_ARM_RATIO = 0.12  # both sides of the V must be a real finger, not a nick
TIP_PROMINENCE = 0.64  # a tip must reach this far from the palm centre
EDGE_MARGIN_RATIO = 0.02  # a tip this close to the frame border means a cut hand
CLUSTER_RATIO = 0.15  # two endpoints this close are the same finger
FIST_SOLIDITY = 0.90  # a blob this convex has no gaps in it to count
STICK_ASPECT = 1.35  # one finger standing up: this much taller than wide
STICK_FILL = 0.55  # ...and this much emptier than its own bounding box
MAX_FINGERS = 5

# The skeleton fallback, set on the drawn rig (see the module note). A fingertip
# half-width is 0.15-0.26 of the palm's with blur raising it; the palm corners the
# hull mistakes for tips land at 0.26-0.37. 0.30 splits them, and 0.26 is the
# "clearly thin" bar below which the fallback is allowed to raise a count.
SKELETON_THIN_RATIO = 0.30
SKELETON_STRONG_RATIO = 0.26
SKELETON_OPEN = 3  # removes spurs without widening the gaps between fingers
SKELETON_CLOSE = 3  # fills pinholes the thinning would turn into loops
WIDE_DENT_ANGLE = 80.0  # a dent this wide joins the palm, not two fingertips
_INCONCLUSIVE = frozenset({"no-valleys", "unprominent-tips", "too-many-tips",
                           "cut-by-frame-edge"})


@dataclass
class Valley:
    """One accepted dent between two protrusions, in pixel coordinates."""

    start: tuple[float, float]
    far: tuple[float, float]
    end: tuple[float, float]
    depth: float  # perpendicular distance from `far` to the line start-end
    angle: float  # degrees at `far`
    arms: tuple[float, float]  # |far-start| and |far-end|, divided by the radius

    def as_dict(self) -> dict:
        return {"start": [round(v, 1) for v in self.start],
                "end": [round(v, 1) for v in self.end],
                "depth": round(self.depth, 1), "angle": round(self.angle, 1),
                "arms": [round(v, 3) for v in self.arms]}


@dataclass
class SkeletonEvidence:
    """What the thinned silhouette said, and how thin each tip had to be."""

    tips: list[tuple[int, int]] = field(default_factory=list)
    thick: list[tuple[int, int]] = field(default_factory=list)
    ratios: list[float] = field(default_factory=list)
    reason: str = "no-frame"
    max_thickness: float = 0.0
    clear: bool = False

    def as_dict(self) -> dict:
        return {"tips": len(self.tips), "thick": len(self.thick),
                "ratios": self.ratios, "reason": self.reason,
                "max_thickness": round(self.max_thickness, 1),
                "clear": self.clear}


@dataclass
class DefectEvidence:
    """What the contour said, including the numbers it said it with."""

    present: bool
    fingers: int | None
    reason: str
    solidity: float = 0.0
    radius: float = 0.0
    area_fraction: float = 0.0
    valleys: list[Valley] = field(default_factory=list)
    tips: list[tuple[float, float]] = field(default_factory=list)
    rejected: int = 0
    skeleton: SkeletonEvidence | None = None

    @property
    def tip_count(self) -> int:
        return len(self.tips)

    def as_dict(self) -> dict:
        return {
            "present": self.present, "fingers": self.fingers, "reason": self.reason,
            "solidity": round(self.solidity, 3), "radius": round(self.radius, 1),
            "area_fraction": round(self.area_fraction, 4),
            "valleys": len(self.valleys), "tips": self.tip_count,
            "rejected": self.rejected,
            "valley_detail": [valley.as_dict() for valley in self.valleys],
            "skeleton": self.skeleton.as_dict() if self.skeleton else None,
        }


def _cv2():
    try:
        import cv2
    except ImportError:
        return None
    return cv2


def _distance(a, b) -> float:
    return hypot(float(a[0] - b[0]), float(a[1] - b[1]))


def _perpendicular_distance(point, a, b) -> float:
    """Distance from `point` to the infinite line through a and b."""
    ax, ay = float(a[0]), float(a[1])
    bx, by = float(b[0]), float(b[1])
    px, py = float(point[0]), float(point[1])
    dx, dy = bx - ax, by - ay
    length = hypot(dx, dy)
    if length == 0.0:
        return _distance(point, a)
    return abs(dy * px - dx * py + bx * ay - by * ax) / length


def _angle_at(vertex, a, b) -> float:
    """Smallest angle between the vertex->a and vertex->b arms, in degrees."""
    first = atan2(float(a[1]) - float(vertex[1]), float(a[0]) - float(vertex[0]))
    second = atan2(float(b[1]) - float(vertex[1]), float(b[0]) - float(vertex[0]))
    opening = abs(degrees(first - second))
    return opening if opening <= 180.0 else 360.0 - opening


def _clustered(points, radius: float) -> list[tuple[float, float]]:
    """Merge endpoints that are the same physical fingertip seen twice."""
    limit = CLUSTER_RATIO * radius
    groups: list[list[list[float]]] = []
    for point in points:
        target = None
        for group in groups:
            mean = (sum(p[0] for p in group) / len(group),
                    sum(p[1] for p in group) / len(group))
            if _distance(mean, point) < limit:
                target = group
                break
        if target is None:
            groups.append([[float(point[0]), float(point[1])]])
        else:
            target.append([float(point[0]), float(point[1])])
    return [tuple(sum(p[i] for p in group) / len(group) for i in (0, 1))
            for group in groups]


def _touches_border(tips, shape) -> bool:
    """True when a supposed fingertip lies on the frame border.

    The hull always has a vertex where a truncated silhouette runs off the image,
    and that vertex is as far from the palm centre as a real fingertip, so no
    prominence rule can tell them apart. Only the border can.
    """
    margin = EDGE_MARGIN_RATIO * min(float(shape[0]), float(shape[1]))
    height, width = float(shape[0]), float(shape[1])
    return any(
        x <= margin or y <= margin
        or x >= width - 1.0 - margin
        or y >= height - 1.0 - margin
        for x, y in tips
    )


def _neighbourhood(padded):
    """P2..P9 around every pixel of a zero-padded array, in clockwise order."""
    return (padded[:-2, 1:-1], padded[:-2, 2:], padded[1:-1, 2:], padded[2:, 2:],
            padded[2:, 1:-1], padded[2:, :-2], padded[1:-1, :-2], padded[:-2, :-2])


def _thin(mask):
    """Zhang-Suen thinning in plain numpy, one pixel width, no OpenCV version skew.

    The Pi ships OpenCV 4.10 and this dev host 5.0; `ximgproc.thinning` exists on
    one and not the other, so the skeleton is computed here in numpy and both
    hosts thin byte-for-byte the same mask the same way.
    """
    import numpy as np

    image = np.asarray(mask).astype(np.uint8).copy()
    while True:
        changed = False
        for step in (0, 1):
            padded = np.pad(image, 1)
            around = _neighbourhood(padded)
            centre = padded[1:-1, 1:-1]
            neighbours = sum(around)
            transitions = sum(
                ((around[index] == 0)
                 & (around[(index + 1) % 8] == 1)).astype(np.uint8)
                for index in range(8)
            )
            if step == 0:
                side = ((around[0] * around[2] * around[4] == 0)
                        & (around[2] * around[4] * around[6] == 0))
            else:
                side = ((around[0] * around[2] * around[6] == 0)
                        & (around[0] * around[4] * around[6] == 0))
            remove = ((centre == 1) & (neighbours >= 2) & (neighbours <= 6)
                      & (transitions == 1) & side)
            if remove.any():
                image[remove] = 0
                changed = True
        if not changed:
            return image.astype(bool)


def _endpoints(skeleton):
    """Pixels of a one-pixel skeleton with exactly one 8-neighbour."""
    import numpy as np

    padded = np.pad(skeleton.astype(np.uint8), 1)
    return np.argwhere(skeleton & (sum(_neighbourhood(padded)) == 1))


def _distance_to_border(point, away_from, shape) -> float:
    """How far the ray from `point` away from `away_from` runs before the border.

    A cut fingertip's skeleton endpoint sits a half-width inside the frame, so
    `_touches_border` alone misses it. Following the finger's outward direction
    to the frame edge measures the clearance that matters.
    """
    x, y = float(point[0]), float(point[1])
    dx, dy = x - float(away_from[0]), y - float(away_from[1])
    span = hypot(dx, dy)
    if span == 0.0:
        return min(x, y, float(shape[1]) - 1.0 - x, float(shape[0]) - 1.0 - y)
    nearest = float("inf")
    if dx > 0.0:
        nearest = min(nearest, (float(shape[1]) - 1.0 - x) / dx)
    elif dx < 0.0:
        nearest = min(nearest, x / -dx)
    if dy > 0.0:
        nearest = min(nearest, (float(shape[0]) - 1.0 - y) / dy)
    elif dy < 0.0:
        nearest = min(nearest, y / -dy)
    return nearest * span


def skeleton_tips(mask, *, cv2=None) -> SkeletonEvidence:
    """Endpoints of the thinned silhouette that are thin enough to be fingertips.

    A fingertip is a skeleton endpoint where the silhouette is much narrower than
    the palm: the distance transform there is the half-width, and a fingertip's is
    under 30% of the palm's while a palm corner, wrist or forearm endpoint is not.
    That is what separates the palm corner the hull counts as a second tip from a
    real second finger (see the module note).
    """
    import numpy as np

    if cv2 is None:
        cv2 = _cv2()
    if cv2 is None:
        return SkeletonEvidence(reason="no-cv2")
    arr = np.asarray(mask)
    if arr.ndim != 2 or arr.size == 0:
        return SkeletonEvidence(reason="no-frame")
    binary = arr.astype(bool).astype(np.uint8) * 255
    binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN,
                              np.ones((SKELETON_OPEN, SKELETON_OPEN), np.uint8))
    binary = cv2.morphologyEx(binary, cv2.MORPH_CLOSE,
                              np.ones((SKELETON_CLOSE, SKELETON_CLOSE), np.uint8))
    if not binary.any():
        return SkeletonEvidence(reason="empty")
    thickness = cv2.distanceTransform(binary, cv2.DIST_L2, 5)
    peak = float(thickness.max())
    if peak <= 0.0:
        return SkeletonEvidence(reason="no-thickness")
    # Thinning every zero pixel outside the blob is wasted work; crop to the blob
    # plus a two-pixel margin, which changes nothing because it is all zeros.
    rows, cols = np.nonzero(binary)
    top, left = max(0, int(rows.min()) - 2), max(0, int(cols.min()) - 2)
    crop = binary[top:int(rows.max()) + 3, left:int(cols.max()) + 3]
    skeleton = _thin(crop > 0)
    ends = _endpoints(skeleton)
    evidence = SkeletonEvidence(max_thickness=peak)
    if not len(ends):
        evidence.reason = "no-endpoints"
        return evidence
    centre = (float(cols.mean()), float(rows.mean()))
    limit = SKELETON_THIN_RATIO * peak
    cut = []
    for row, col in ends:
        y, x = int(row) + top, int(col) + left
        width = float(thickness[y, x])
        if width < limit:
            evidence.tips.append((x, y))
            evidence.ratios.append(round(width / peak, 3))
            clearance = _distance_to_border((x, y), centre, arr.shape)
            if _touches_border([(x, y)], arr.shape) or clearance <= width + 1.0:
                cut.append((x, y))
        else:
            evidence.thick.append((x, y))
    evidence.clear = (bool(evidence.tips)
                      and max(evidence.ratios) <= SKELETON_STRONG_RATIO)
    if not evidence.tips:
        evidence.reason = "all-thick"
        return evidence
    if cut:
        # The cut is through a fingertip here, not the arm: subtracting the
        # missing tips would be a smaller number with the same confidence, so the
        # fallback declines and the caller keeps its refusal.
        evidence.reason = "cut-by-frame-edge"
        return evidence
    if len(evidence.tips) > MAX_FINGERS:
        evidence.reason = "too-many-tips"
        return evidence
    evidence.reason = "ok"
    return evidence


def _wide_dent(evidence: DefectEvidence) -> bool:
    """The hull's only dent joins the palm, not two fingertips.

    Measured on the drawn rig: a raised single finger's one accepted dent opens at
    94-96 degrees, while every genuine gap between two raised fingers opens at
    15-61. The dent's two ends are therefore one fingertip and a palm corner.
    """
    return (evidence.fingers == 2 and evidence.tip_count == 2
            and len(evidence.valleys) == 1
            and evidence.valleys[0].angle >= WIDE_DENT_ANGLE)


def _settle(evidence: DefectEvidence, arr, cv2) -> DefectEvidence:
    """Let the skeleton settle the counts the hull cannot, and only those.

    It runs when the hull refused with a hand in frame, when the hull's sole dent
    is a palm corner, or when the hull read four - the one count it is measured to
    lose (five read as four in 3 of 29 labelled frames). A 1, 2, 3 or 5 the hull
    read is returned without building a skeleton, so an ordinary answer pays
    nothing for this. The skeleton may raise a count but never lower one, because
    its measured failure is merging fingers under blur.
    """
    if not evidence.present:
        return evidence
    weak = evidence.reason in _INCONCLUSIVE or _wide_dent(evidence)
    if not (weak or evidence.fingers == 4):
        return evidence
    skeleton = skeleton_tips(arr, cv2=cv2)
    evidence.skeleton = skeleton
    count = len(skeleton.tips)
    if (skeleton.reason != "ok" or not skeleton.clear
            or not 1 <= count <= MAX_FINGERS):
        return evidence
    if weak or count > evidence.fingers:
        evidence.fingers = count
        evidence.reason = "skeleton"
    return evidence


def count_fingers(mask, *, min_area_fraction: float = MIN_AREA_FRACTION) -> DefectEvidence:
    """Count extended fingers in one skin mask from its contour's defects.

    `mask` is what `hands.skin_mask` produces (boolean, or 0/255 uint8) after the
    same downsampling the deployed path uses, so the two counters are compared on
    identical segmentation and only the geometry differs.
    """
    import numpy as np

    cv2 = _cv2()
    if cv2 is None:
        return DefectEvidence(False, None, "no-cv2")
    arr = np.asarray(mask)
    if arr.ndim != 2 or arr.size == 0:
        return DefectEvidence(False, None, "no-frame")
    binary = arr.astype(bool).astype(np.uint8) * 255
    frame_area = float(arr.shape[0] * arr.shape[1])
    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return DefectEvidence(False, None, "no-hand")
    blob = max(contours, key=cv2.contourArea)
    area = float(cv2.contourArea(blob))
    area_fraction = area / frame_area
    if area_fraction < min_area_fraction:
        return DefectEvidence(False, None, "no-hand", area_fraction=area_fraction)

    points = blob.reshape(-1, 2).astype(float)
    # The hull as INDICES, not points: `convexityDefects` wants positions in the
    # contour it is given, and passing it the point array raises an assertion that
    # looks like a geometry problem. Measured the hard way on OpenCV 5.0.0 -
    # `(-215:Assertion failed) hpoints > 0 in function 'cv::convexityDefects'` -
    # and it silently reported zero defects for every frame until it was fixed.
    hull_indices = cv2.convexHull(blob, returnPoints=False).ravel()
    if hull_indices.size < 3:
        return DefectEvidence(True, None, "degenerate", area_fraction=area_fraction)
    hull_area = float(cv2.contourArea(blob[hull_indices]))
    if hull_area <= 0.0:
        return DefectEvidence(True, None, "degenerate", area_fraction=area_fraction)
    solidity = area / hull_area
    moments = cv2.moments(blob)
    if moments["m00"]:
        centre = (moments["m10"] / moments["m00"], moments["m01"] / moments["m00"])
    else:
        centre = (float(points[:, 0].mean()), float(points[:, 1].mean()))
    radius = float(np.max(np.hypot(points[:, 0] - centre[0],
                                   points[:, 1] - centre[1])))
    if radius <= 0.0:
        return DefectEvidence(True, None, "degenerate", area_fraction=area_fraction,
                              solidity=solidity)

    evidence = DefectEvidence(True, None, "no-valleys", solidity=solidity,
                              radius=radius, area_fraction=area_fraction)
    if len(blob) < 5:
        # Too few vertices for a defect at all, which is what a fist drawn from a
        # rounded rectangle looks like. Still decide, rather than refuse by default.
        return _settle(_without_valleys(evidence, blob, cv2), arr, cv2)
    try:
        found = cv2.convexityDefects(blob, hull_indices.reshape(-1, 1))
    except cv2.error:
        # Degenerate contour/hull agreement. A geometry failure to report, not a
        # crash to hide.
        return DefectEvidence(True, None, "geometry-error", solidity=solidity,
                              radius=radius, area_fraction=area_fraction)
    if found is not None:
        for start, end, far, _depth in np.asarray(found).reshape(-1, 4):
            p0 = tuple(points[int(start)])
            p1 = tuple(points[int(end)])
            p2 = tuple(points[int(far)])
            arms = (_distance(p2, p0) / radius, _distance(p2, p1) / radius)
            valley = Valley(start=p0, far=p2, end=p1,
                            depth=_perpendicular_distance(p2, p0, p1),
                            angle=_angle_at(p2, p0, p1), arms=arms)
            if (valley.depth / radius < MIN_DEPTH_RATIO
                    or valley.angle > MAX_VALLEY_ANGLE
                    or min(arms) < MIN_ARM_RATIO):
                evidence.rejected += 1
                continue
            evidence.valleys.append(valley)

    if not evidence.valleys:
        return _settle(_without_valleys(evidence, blob, cv2), arr, cv2)

    prominent = []
    for valley in evidence.valleys:
        for tip in (valley.start, valley.end):
            if _distance(tip, centre) / radius >= TIP_PROMINENCE:
                prominent.append(tip)
    evidence.tips = _clustered(prominent, radius)
    if not evidence.tips:
        evidence.reason = "unprominent-tips"
        return _settle(evidence, arr, cv2)
    if _touches_border(evidence.tips, arr.shape):
        # A tip sitting on the frame border is the silhouette being cut, not a
        # fingertip. Subtracting it would return a smaller number with the same
        # confidence, so the whole verdict is withdrawn instead - unless the
        # skeleton can show the cut is through the arm and not a fingertip.
        evidence.reason = "cut-by-frame-edge"
        return _settle(evidence, arr, cv2)
    if len(evidence.tips) > MAX_FINGERS:
        evidence.reason = "too-many-tips"
        return _settle(evidence, arr, cv2)
    evidence.fingers = len(evidence.tips)
    evidence.reason = "ok"
    return _settle(evidence, arr, cv2)


def _without_valleys(evidence, blob, cv2):
    """Decide a hand with no accepted gap: a fist, one finger, or nothing proven."""
    x, y, w, h = cv2.boundingRect(blob)
    if evidence.solidity >= FIST_SOLIDITY:
        evidence.fingers = 0
        evidence.reason = "closed"
        return evidence
    fill = float(cv2.contourArea(blob)) / max(1.0, float(w * h))
    if h >= STICK_ASPECT * max(1, w) and fill <= STICK_FILL:
        evidence.fingers = 1
        evidence.reason = "single-protrusion"
        return evidence
    evidence.reason = "no-valleys"
    return evidence


__all__ = ["DefectEvidence", "SkeletonEvidence", "Valley", "count_fingers",
           "skeleton_tips"]
