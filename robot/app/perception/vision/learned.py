"""Objects the robot was SHOWN, named without asking a detector.

Why this exists at all: the deployed detector physically has 80 class slots
(`models/yolo11n.onnx`, output `[1,84,8400]`), so `box`, `lock`, `pen`,
`headphones` and `charger` can never be named by tuning it, and two wider
vocabulary models have already been measured and rejected on this board because
they name things that are not there. The remaining honest route is the small
one: he shows the robot a specific object, gives it a name, and the robot
remembers what THAT object looks like. Nothing here claims a class the detector
emitted; a match here is "this region agrees with the photographs called
`pen`", which is a different and checkable statement.

The design is deliberately not a neural embedding. `MobileCLIP-S0` cosine scores
were measured on this board and cannot separate an empty bench (0.230) from a
real pen (0.150), so any threshold on that scale turns the bench into objects.
Local ORB features instead: a region with no texture produces no keypoints and
therefore cannot match (a flat grey patch scores exactly 0.000), and a match
requires many keypoints to agree individually. That is the only property that
makes an enrolled-name safe to speak.

AGENTS.md: perception only. This module never emits a motor value, never reads
one, and its output is a name plus a score.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np

# The centre-crop fractions a look is tested at. Two, not six: a 640x480 ORB
# extraction costs ~78 ms on this board, and the fast tier has a 2.5 s deadline
# it is already sharing with a 0.8-1.6 s detector look.
DEFAULT_REGIONS = (0.5, 0.3)


def slug(name: str) -> str:
    """`My Water Bottle` -> `my_water_bottle`, the filename half of the identity."""
    return re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")


def identity(path: Path) -> str:
    """`my_water_bottle_2.jpg` -> `my_water_bottle`.

    The trailing number is a look index, not part of the name, so five crops are
    one object with five templates. Splitting on the FIRST underscore would make
    `water` and `bottle` out of that same file, which is how one enrolled object
    ends up with two names it cannot tell apart.
    """
    stem = re.sub(r"_[0-9]+$", "", path.stem)
    return slug(stem) or slug(path.stem)


@dataclass(frozen=True)
class LearnedMatch:
    """The best appearance agreement found in one look, and what it cost."""

    name: str
    score: float
    region: tuple[float, float, float, float]
    templates: int
    keypoints: int
    elapsed_ms: float
    threshold: float
    agreements: int = 0
    min_agreements: int = 40

    @property
    def confident(self) -> bool:
        """A name is offered only when BOTH bars are cleared.

        The fraction alone is the dangerous half: a region with three keypoints
        that agrees twice scores 0.67 and would outrank a real look at 0.34. The
        absolute count is what makes "this is the pen" mean that the pixels are
        the pen, not that a handful of blobs happened to line up.
        """
        return self.score >= self.threshold and self.agreements >= self.min_agreements

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name, "score": round(self.score, 3),
            "region": [round(value, 3) for value in self.region],
            "templates": self.templates, "keypoints": self.keypoints,
            "agreements": self.agreements, "min_agreements": self.min_agreements,
            "elapsed_ms": round(self.elapsed_ms, 1),
            "threshold": self.threshold, "confident": self.confident,
        }


@dataclass
class _Template:
    name: str
    file: str
    keypoints: tuple
    descriptors: np.ndarray


class LearnedObjects:
    """A folder of photographs, each of which he named, used as a lookup.

    Identity is the filename stem (`pen_2.jpg` is the second look at `pen`), in
    the same convention as the face registry: five photographs are one object
    with five templates, and nothing is stored except the crops themselves.
    """

    def __init__(self, directory: str | Path, *, threshold: float = 0.35,
                 orb_count: int = 400, ratio: float = 0.75,
                 min_keypoints: int = 40, max_templates_per_name: int = 8,
                 min_agreements: int = 40,
                 regions: tuple[float, ...] = DEFAULT_REGIONS) -> None:
        self.directory = Path(directory)
        self.threshold = threshold
        self.ratio = ratio
        # Both floors default to 40. Counted on this board's own saved frames: a real
        # close object yields 128-162 keypoints, the bench clutter that produced a
        # phantom `oven` at 0.71 and a phantom `bird` at 0.40 yields 10-20, and the
        # region of an actually enrolled bottle yielded 21 with nothing agreeing. At
        # 12 a thin region could still clear a fraction bar - which is the failure
        # mode that killed every other naming route tried here.
        self.min_keypoints = min_keypoints
        self.min_agreements = min_agreements
        self.max_templates_per_name = max_templates_per_name
        self.regions = tuple(regions)
        self._orb = cv2.ORB_create(int(orb_count))
        self._templates: list[_Template] = []
        # How many crops each name contributed, so a match can report the real
        # number of templates behind it instead of one template's keypoint count.
        self._templates_per_name: dict[str, int] = {}
        self.load_error = ""

    # ---- registry ------------------------------------------------------- #

    def load(self) -> dict[str, Any]:
        """Read the folder. A crop the decoder cannot produce is skipped, not fatal."""
        self._templates = []
        self._templates_per_name = {}
        self.load_error = ""
        if not self.directory.is_dir():
            self.load_error = f"no enrolment folder at {self.directory}"
            return self.stats()
        files = sorted(p for p in self.directory.glob("*")
                       if p.suffix.lower() in (".jpg", ".jpeg", ".png"))
        skipped = 0
        for path in files:
            stem = identity(path)
            image = cv2.imread(str(path))
            if image is None:
                skipped += 1
                continue
            keypoints, descriptors = self._orb.detectAndCompute(image, None)
            if descriptors is None or len(keypoints) < self.min_keypoints:
                # An enrolment with no texture would match everything or nothing
                # at random; refusing it is the same rule the query uses.
                skipped += 1
                continue
            self._templates.append(_Template(name=stem, file=path.name,
                                             keypoints=tuple(keypoints),
                                             descriptors=descriptors))
        counts = {t.name for t in self._templates}
        if not self._templates and files:
            self.load_error = (f"{len(files)} files, none with enough texture to "
                               f"enrol ({skipped} skipped)")
        # The cap is enforced here rather than at enrolment because the folder is
        # also written by hand: ten photographs of one pen are ten templates, and
        # on this board a look costs ~78 ms of ORB per template inside a tier that
        # can lend about 450 ms in total. The first N filenames win, so the crops
        # he took first are the ones kept.
        kept: dict[str, int] = {}
        limited: list[_Template] = []
        for template in self._templates:
            if kept.get(template.name, 0) < self.max_templates_per_name:
                kept[template.name] = kept.get(template.name, 0) + 1
                limited.append(template)
            else:
                skipped += 1
        self._templates = limited
        self._templates_per_name = dict(kept)
        self._skipped = skipped
        self._files = len(files)
        self._counts = len(counts)
        return self.stats()

    def stats(self) -> dict[str, Any]:
        return {
            "ready": bool(self._templates),
            "directory": str(self.directory),
            "names": sorted({t.name for t in self._templates}),
            "templates": len(self._templates),
            "files": int(getattr(self, "_files", 0)),
            "skipped": int(getattr(self, "_skipped", 0)),
            "threshold": self.threshold,
            "load_error": self.load_error,
        }

    @property
    def ready(self) -> bool:
        return bool(self._templates)

    def enrol(self, image: np.ndarray, name: str,
              region: tuple[float, float, float, float]) -> dict[str, Any]:
        """Cut one region out of one real look and keep it as a template."""
        stem = slug(name)
        if not stem:
            raise ValueError(f"{name!r} has no letters or digits to name a file with")
        self.directory.mkdir(parents=True, exist_ok=True)
        crop = crop_region(image, region)
        if crop.size == 0:
            raise ValueError("that region is outside the frame")
        index = 1
        while (self.directory / f"{stem}_{index}.jpg").exists():
            index += 1
        path = self.directory / f"{stem}_{index}.jpg"
        if not cv2.imwrite(str(path), crop, [cv2.IMWRITE_JPEG_QUALITY, 96]):
            raise OSError(f"could not write {path}")
        return {"file": str(path), "name": stem, "index": index,
                "region": [round(value, 3) for value in region]}

    # ---- matching ------------------------------------------------------- #

    def score(self, crop: np.ndarray, template: _Template) -> tuple[float, int, int]:
        """(fraction that agreed, the crop's keypoint count, the raw agreement count).

        The denominator is the QUERY's keypoint count, so a featureless region
        returns 0.000 rather than a lucky ratio over two matches. The raw count comes
        back with it because a fraction of a small number is not evidence - see
        `LearnedMatch.confident`.
        """
        keypoints, descriptors = self._orb.detectAndCompute(crop, None)
        if descriptors is None or len(keypoints) < self.min_keypoints:
            return 0.0, 0, 0
        if len(template.descriptors) < self.min_keypoints:
            return 0.0, len(keypoints), 0
        # crossCheck must stay False or knnMatch raises; it is the default, and
        # naming it avoids the `knnDistance` keyword, which this OpenCV binding
        # does not accept.
        matcher = cv2.BFMatcher(cv2.NORM_HAMMING)
        good = 0
        for row in matcher.knnMatch(descriptors, template.descriptors, k=2):
            if len(row) == 1 or row[0].distance < self.ratio * row[1].distance:
                good += 1
        return good / len(keypoints), len(keypoints), good

    def best(self, image: np.ndarray, *, budget_s: float = 0.5) -> LearnedMatch | None:
        """The strongest agreement anywhere the eye was pointed, or None.

        `None` means there is no evidence to speak, which covers both "I have
        nothing to compare this with" and "nothing in this look agreed with
        anything I was shown". The second one matters as much as the first: a
        featureless view would otherwise hand back a truthy object scored 0.0, and
        any caller that tests `if registry.best(frame):` would say a name for a
        blank bench. The caller must still not turn it into a statement about the
        room - it is about this matcher, not about what is in front of the lens.
        """
        if not self._templates:
            return None
        started = time.perf_counter()
        best: LearnedMatch | None = None
        for fraction in self.regions:
            region = centre_region(fraction)
            crop = crop_region(image, region)
            if crop.size == 0:
                continue
            by_name: dict[str, tuple[float, int, int, int]] = {}
            for template in self._templates:
                score, keypoints, agreements = self.score(crop, template)
                current = by_name.get(template.name)
                if current is None or agreements > current[3]:
                    by_name[template.name] = (score, keypoints,
                                              self._templates_per_name.get(
                                                  template.name, 1),
                                              agreements)
                if (time.perf_counter() - started) > budget_s:
                    break
            # Ranked by agreements, not by fraction: the name offered has to be the
            # one with the most pixels behind it, or a 2-out-of-3 tie-up outranks a
            # 150-out-of-400 real match and the robot confidently says the wrong thing.
            for name, (score, keypoints, templates, agreements) in by_name.items():
                if best is None or agreements > best.agreements:
                    best = LearnedMatch(name=name, score=score, region=region,
                                        templates=templates, keypoints=keypoints,
                                        elapsed_ms=(time.perf_counter() - started) * 1000,
                                        threshold=self.threshold,
                                        agreements=agreements,
                                        min_agreements=self.min_agreements)
            if (time.perf_counter() - started) > budget_s:
                break
        return best if best is not None and best.agreements > 0 else None

    def audit(self, images: list[np.ndarray]) -> dict[str, Any]:
        """Per-name worst case over a set of looks - the silence test's maths.

        Used by the enrolment script to report, for each thing he named, the
        highest score any of the supplied frames reached for it. On frames that
        provably do not contain the object, a high number here is the enrolment
        being untrustworthy, and the script says so instead of shipping it.
        """
        worst: dict[str, float] = {}
        keypoint_total = 0
        started = time.perf_counter()
        for image in images:
            match = self.best(image, budget_s=5.0)
            if match is None:
                continue
            keypoint_total += match.keypoints
            for template in self._templates:
                score, _keypoints, agreements = self.score(
                    crop_region(image, match.region), template)
                current = worst.get(template.name, (0.0, 0))
                if agreements >= current[1]:
                    worst[template.name] = (max(score, current[0]), agreements)
        return {"per_name_max": {name: round(value[0], 3)
                                 for name, value in sorted(worst.items())},
                "per_name_agreements": {name: value[1]
                                        for name, value in sorted(worst.items())},
                "threshold": self.threshold,
                "min_agreements": self.min_agreements,
                "looks": len(images),
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
                "keypoints": keypoint_total}


def centre_region(fraction: float) -> tuple[float, float, float, float]:
    """A normalised square-ish box covering `fraction` of the view, centred."""
    half_x = min(0.98, fraction) / 2.0
    half_y = min(0.98, fraction) / 2.0
    return (0.5 - half_x, 0.5 - half_y, 0.5 + half_x, 0.5 + half_y)


def crop_region(image: np.ndarray, region: tuple[float, float, float, float]) -> np.ndarray:
    """Normalised box -> pixels, clamped so a partial object never crashes a look."""
    height, width = image.shape[:2]
    x_min, y_min, x_max, y_max = region
    left = max(0, min(width - 1, int(round(x_min * width))))
    right = max(left + 1, min(width, int(round(x_max * width))))
    top = max(0, min(height - 1, int(round(y_min * height))))
    bottom = max(top + 1, min(height, int(round(y_max * height))))
    return image[top:bottom, left:right]


def load_learned(cfg) -> LearnedObjects:
    """Build the registry from config, doing nothing at all when disabled."""
    options = getattr(cfg, "learned_objects", None)
    if options is None or not options.enabled:
        return None
    from app.config.loader import get_project_root

    directory = Path(options.directory)
    if not directory.is_absolute():
        directory = Path(get_project_root()) / directory
    registry = LearnedObjects(directory, threshold=options.threshold,
                              orb_count=options.orb_count,
                              min_keypoints=options.min_keypoints,
                              min_agreements=options.min_agreements,
                              regions=tuple(options.regions))
    registry.load()
    return registry
