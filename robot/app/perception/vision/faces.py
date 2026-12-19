"""Recognise the people enrolled in `reference_dir` and greet them by name.

The identities are the filenames. Nothing in this module knows that anyone is
called Kaushal: it lists the folder, takes each stem as a name, and encodes the
picture it finds there. Adding a person is adding a photo, not editing code, and
adding a second picture of someone already filed is `kaushal_2.jpg` - a trailing
`_<digits>` is a frame number, so several photographs of one person encode as one
identity with several templates. The folder is `person_live/` by default, and
`scripts/enrol_faces.py` fills it from the robot's own camera: a reference shot
on a phone does not work here, for the measured reason two paragraphs down.

Why YuNet + SFace and not a learned service: `cv2.FaceDetectorYN` and
`cv2.FaceRecognizerSF` already ship in the board's OpenCV 4.10.0, so the whole
path is two ONNX files and no new package. Installing anything into the service
venv is a live hazard on this device - a stray `opencv-contrib-python` once
dragged OpenCV 5 and numpy 2.5.4 in and broke the running service, see
`docs/HARDWARE_BASELINE.md`. Faces are also greyscale geometry, so the colour
problem that defeats the hand tier here (`hands.skin_mask` keeps zero pixels of
this bench's hand) does not arise.

What is measured and what is not, as of 2026-10-18:
- The six reference photos on the bench each yield a face. Pairwise
  `FR_COSINE` between different people spans -0.012 to 0.247; each person
  against themselves is 1.000. That 1.000 is a tautology - the same box
  re-extracted from the same pixels - and says nothing about a live look.
- Phone photographs are the wrong domain for this camera, and that is what kept
  recognition from ever working. Measured on one stationary live face against
  itself: eight of nine looks agree with a camera-domain template at 0.85-0.96,
  while those same eight score only 0.24-0.38 against the same person's sharp
  phone selfie. The identity signal survives the camera; it does not survive the
  jump from one sensor to the other. Enrol from the camera the robot actually
  has. `docs/HARDWARE_BASELINE.md` has the table.
- `DEFAULT_THRESHOLD` sits below OpenCV's published 0.872 SFace verification
  cut on purpose, because 0.872 was measured on clean crops. A 640x480 frame
  from this USB camera is motion-blurred and out of focus at bench distance.
  What HAS now been measured, on the reference photos with the detector's own
  landmarks jittered (never rebuild a row with zero landmarks: `alignCrop`
  aligns on those five points, and zeroing them makes every crop of a photo
  identical): the same face falls to 0.53-0.76 under an 8% diagonal box shift
  and to 0.72-0.73 under a 5% vertical one, while no two different people ever
  exceed 0.247. So 0.80 is above the same-person floor for ordinary detector
  box wobble, and a real enrolled person can be scored `unknown` at it.
- The live sample that number now has. Against six camera enrolments of one
  person, the running greeter greeted at 0.946 and re-greeted after a leave and
  return at 0.830, while its best rejected look was 0.795 - so 0.80 sits just
  above this bench's noise floor, and the misses are single looks inside one
  appearance rather than a person never recognised. One enrolment photo reached
  only 0.729; six are what cleared the cut.
- A frame (live or reference) with more than one face is reduced to exactly one
  subject by `select_primary_face`: the nearest/largest box, ties broken by
  detector confidence then deterministic geometry, never by detector order. For
  a reference photo `load()` still encodes that subject but logs a warning naming
  the file and the face count, and records the count in `faces_seen`. Note that
  the count is *boxes*, not people: `kaushal.jpeg` reports 3 and is one face,
  three overlapping boxes on the same selfie, verified by cropping each of the
  three. The count is still worth seeing, because it is exactly the case where
  the chosen box decides the embedding (those three score 0.6417 against the
  enrolled one).

Perception only; no motor path (AGENTS.md).
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

logger = logging.getLogger("robot.faces")

SUPPORTED_SUFFIXES = (".jpg", ".jpeg", ".png")
DEFAULT_THRESHOLD = 0.80
DEFAULT_DETECTOR_SCORE = 0.6
# Mirror of FaceGreetingConfig.face_area_tie_ratio. Kept in sync so a direct
# FaceRegistry(...) built without a config still selects the same way the shipped
# config does; the operator tunes it in config, never here.
DEFAULT_FACE_AREA_TIE_RATIO = 0.05
UNKNOWN_TEXT = "नमस्ते! मुझे अभी आपकी पहचान नहीं हुई है"
# One stats line every N looks. At the shipped 2 s cadence that is once a
# minute: enough to prove the watcher is alive and to time it, quiet enough not
# to bury the journal.
STATUS_LOG_EVERY = 30


def identity_from_filename(path: str) -> str:
    """`aman sir.png` -> `Aman Sir`. The stem is the whole of the identity.

    A trailing `_2`, `_03`... is a frame number, not part of the name: one
    person enrolled from several photographs is `kaushal_1.jpg`,
    `kaushal_2.jpg`, all of them `Kaushal`. A person whose real name ends in a
    number has to be filed without that suffix.
    """
    stem = os.path.splitext(os.path.basename(path))[0]
    stem = re.sub(r"_\d+$", "", stem)
    words = [w for w in re.split(r"[\s_.\-]+", stem) if w]
    return " ".join(w.title() for w in words)


@dataclass(frozen=True)
class Identity:
    name: str
    path: str


def discover_identities(directory: str) -> tuple[list[Identity], list[str]]:
    """Return (identities, skip-reasons) for one photo folder.

    Order is by filename so the same folder always encodes the same way. The
    same name may come back more than once, once per photograph, because one
    person enrolled from several frames is several entries that all read as the
    same identity. A missing directory is an empty list with a reason, never an
    exception: the greeter is optional at boot and a robot that cannot find its
    people folder still has to start.
    """
    skipped: list[str] = []
    if not os.path.isdir(directory):
        return [], [f"missing-directory: {directory}"]
    try:
        entries = sorted(os.listdir(directory))
    except OSError as exc:
        return [], [f"unreadable-directory: {exc}"]

    found: dict[str, Identity] = {}
    for entry in entries:
        # A dotfile is not a person, even when it ends in .jpg: `.DS_Store`
        # siblings and editor backups would otherwise enroll as identities.
        if entry.startswith("."):
            continue
        if not entry.lower().endswith(SUPPORTED_SUFFIXES):
            skipped.append(f"unsupported-file: {entry}")
            continue
        path = os.path.join(directory, entry)
        if not os.path.isfile(path):
            skipped.append(f"not-a-file: {entry}")
            continue
        ident = Identity(identity_from_filename(entry), path)
        # Deduplicated by STEM, not by name: `ram.jpg` beside `ram.png` is one
        # photograph filed twice and keeps one, while `ram_1.jpg` and `ram_2.jpg`
        # are two frames of one person and both have to survive to be useful.
        key = os.path.splitext(entry)[0].casefold()
        if key in found:
            skipped.append(f"duplicate-name: {entry} (kept {found[key].path})")
            continue
        found[key] = ident
    return list(found.values()), skipped


@dataclass
class Match:
    """Who the camera is looking at, with the reason attached."""

    name: str | None
    score: float
    reason: str
    faces_in_frame: int = 0
    # Where the subject is, as the face animators need it: (-1, -1) far top-left
    # to (1, 1) far bottom-right of this frame. None when nothing was seen, which
    # is the half that lets the eyes stop tracking a person who walked away.
    center: tuple[float, float] | None = None


@dataclass(frozen=True)
class FaceBox:
    """Detector-agnostic geometry for one face, parsed from a detector row.

    cv2.FaceDetectorYN returns each face as a row of >=15 floats:
    [x, y, w, h, 5x(landmark_x, landmark_y), confidence]. Only the box and the
    confidence are needed to pick the subject, so this view keeps the selection
    rule testable without OpenCV: a plain list of 15 floats is a valid row.
    """

    x: float
    y: float
    w: float
    h: float
    score: float

    @property
    def area(self) -> float:
        return self.w * self.h


def face_box(row) -> FaceBox:
    return FaceBox(float(row[0]), float(row[1]), float(row[2]),
                   float(row[3]), float(row[14]))


def face_center(box: FaceBox, width: int, height: int) -> tuple[float, float]:
    """The subject's position as a gaze target: (-1,-1) top-left to (1,1) bottom-right.

    Normalised by the frame, so the same person standing in the same place reads the
    same at 640x480 and 1280x720 - and so the face animators never have to know what
    camera this came from. Vertical is detector space (y down) turned into gaze space
    (y up), which is why a person above the middle yields a negative, i.e. upward, eye.
    """
    def norm(value: float, size: int) -> float:
        return max(-1.0, min(1.0, 2.0 * value / max(1, int(size)) - 1.0))

    return (norm(box.x + box.w / 2.0, width), norm(box.y + box.h / 2.0, height))


def select_primary_face(rows, *,
                        area_tie_ratio: float = DEFAULT_FACE_AREA_TIE_RATIO):
    """Pick exactly one face from several, deterministically and order-independently.

    Rule (documented, honest, resolution independent):
    1. The nearest person wins, approximated by the largest box area (w * h).
    2. Boxes within `area_tie_ratio` of the largest area are treated as
       "equally near" and the tie is broken by detector confidence (higher wins).
    3. Any remaining tie is broken by deterministic geometry: topmost, then
       leftmost. The result never depends on the order the detector returned
       the faces, so reordering a frame's detections yields the same winner.

    Returns the winning row unchanged (so callers can feed it to alignCrop), or
    None for an empty/None input.
    """
    if rows is None:
        return None
    entries = list(enumerate(rows))
    if not entries:
        return None
    boxes = [(i, face_box(row)) for i, row in entries]
    max_area = max(box.area for _, box in boxes)
    cutoff = max_area * (1.0 - area_tie_ratio)
    near = [(i, box) for i, box in boxes if box.area >= cutoff]
    # min over (-score, y, x): highest confidence first, then topmost/leftmost.
    # A total key keeps the winner stable no matter the input ordering.
    winner_index, _ = min(near, key=lambda ib: (-ib[1].score, ib[1].y, ib[1].x))
    return rows[winner_index]


class FaceRegistry:
    """Encode the reference folder once, then match live frames against it."""

    def __init__(
        self,
        *,
        directory: str,
        detector_path: str,
        recogniser_path: str,
        threshold: float = DEFAULT_THRESHOLD,
        detector_score: float = DEFAULT_DETECTOR_SCORE,
        area_tie_ratio: float = DEFAULT_FACE_AREA_TIE_RATIO,
    ) -> None:
        self.directory = directory
        self.detector_path = detector_path
        self.recogniser_path = recogniser_path
        self.threshold = float(threshold)
        self.detector_score = float(detector_score)
        self.area_tie_ratio = float(area_tie_ratio)
        self._detector = None
        self._recogniser = None
        self._templates: list[tuple[str, object]] = []
        self._size: tuple[int, int] | None = None
        self.report: dict = {"identities": 0, "photos": 0, "skipped": [],
                             "faces_seen": {}}
        self.load_error = ""

    @property
    def ready(self) -> bool:
        return bool(self._templates) and self._detector is not None

    def load(self) -> dict:
        """Build the models and encode every reference photo.

        A missing model or runtime is reported, not worked around: the caller
        must be able to tell "no one is in front of the camera" apart from
        "recognition never started" (AGENTS.md rule 2).

        Safe to call twice: a reload replaces the templates rather than adding a
        second copy of every person, which is what an operator editing `person/`
        and restarting would otherwise get.
        """
        self._templates = []
        identities, skipped = discover_identities(self.directory)
        for path in (self.detector_path, self.recogniser_path):
            if not path or not os.path.isfile(path):
                self.load_error = f"missing-model: {path or '(not configured)'}"
                self.report = {"identities": 0, "photos": 0, "skipped": skipped,
                               "faces_seen": {}}
                return self.report
        try:
            import cv2

            self._detector = cv2.FaceDetectorYN.create(
                self.detector_path, "", (320, 320),
                self.detector_score, 0.3, 5000,
            )
            self._recogniser = cv2.FaceRecognizerSF.create(self.recogniser_path, "")
        except Exception as exc:  # noqa: BLE001 - availability, not a crash
            self.load_error = f"{type(exc).__name__}: {exc}"
            return self.report

        import cv2

        seen: dict[str, int] = {}
        for ident in identities:
            frame = cv2.imread(ident.path)
            if frame is None:
                skipped.append(f"unreadable-photo: {os.path.basename(ident.path)}")
                continue
            faces = self._detect(frame)
            if faces is None or len(faces) == 0:
                skipped.append(f"no-face: {os.path.basename(ident.path)}")
                continue
            face_count = int(len(faces))
            if face_count > 1:
                # The operator filed this photo to enrol one named person, so we
                # still encode the largest face rather than silently drop the
                # identity - but the guess is made loud, and `faces_seen` keeps the
                # count so the operator can crop the bystanders out and reload.
                logger.warning(
                    "reference photo %r contains %d faces; encoding the largest "
                    "as %r (crop to one face to remove the ambiguity)",
                    os.path.basename(ident.path), face_count, ident.name)
            best = select_primary_face(faces, area_tie_ratio=self.area_tie_ratio)
            seen[os.path.basename(ident.path)] = face_count
            self._templates.append(
                (ident.name, self._recogniser.feature(
                    self._recogniser.alignCrop(frame, best)))
            )
        self.load_error = "" if self._templates else "no-reference-faces-encoded"
        # `identities` is people and `photos` is templates, because they differ as
        # soon as one person is enrolled from several frames - and a greeter that
        # reported three templates as "3 identities" would be lying about who the
        # robot can greet.
        self.report = {"identities": len({name for name, _ in self._templates}),
                       "photos": len(self._templates),
                       "skipped": skipped, "faces_seen": seen}
        return self.report

    def _ensure_size(self, frame) -> None:
        h, w = frame.shape[:2]
        if (w, h) != self._size:
            # YuNet asserts on a size mismatch instead of resizing for you.
            self._detector.setInputSize((w, h))
            self._size = (w, h)

    def _detect(self, frame):
        """Every face at the configured cut, or None when detection fails."""
        import cv2

        if self._detector is None:
            return None
        self._ensure_size(frame)
        try:
            _, faces = self._detector.detect(frame)
        except cv2.error:
            self._size = None
            return None
        return faces

    def faces_above_cut(self, frame, score: float | None = None):
        """Every face above `score`, for benches that must see the near misses.

        The production cut is precisely what hides a weak face, so a bench needs
        to loosen it — and the loosened value must not survive the call, or the
        next real look would greet on a threshold the operator never chose.
        """
        import cv2

        if self._detector is None:
            return None
        if score is None or float(score) == self.detector_score:
            return self._detect(frame)
        self._ensure_size(frame)
        try:
            self._detector.setScoreThreshold(float(score))
            try:
                _, faces = self._detector.detect(frame)
            except cv2.error:
                self._size = None
                return None
        finally:
            self._detector.setScoreThreshold(self.detector_score)
        return faces

    def recognize(self, frame) -> Match:
        """Match one BGR frame against the encoded identities."""
        import cv2

        if not self.ready:
            return Match(None, 0.0, self.load_error or "not-loaded")
        faces = self._detect(frame)
        if faces is None or len(faces) == 0:
            return Match(None, 0.0, "no-face")
        count = int(len(faces))
        # One subject per look: the largest / most-confident face wins, so two
        # people in frame never produce two greetings or an order-dependent one.
        best = select_primary_face(faces, area_tie_ratio=self.area_tie_ratio)
        # The subject's position is reported whether or not they are known: an
        # unrecognised person is still a person the face should be looking at.
        box = face_box(best)
        center = face_center(box, frame.shape[1], frame.shape[0])
        probe = self._recogniser.feature(self._recogniser.alignCrop(frame, best))
        top_name, top_score = None, -1.0
        for name, template in self._templates:
            score = float(self._recogniser.match(
                probe, template, cv2.FaceRecognizerSF_FR_COSINE))
            if score > top_score:
                top_name, top_score = name, score
        if top_score < self.threshold:
            return Match(None, top_score, "unknown", faces_in_frame=count,
                         center=center)
        return Match(top_name, top_score, "ok", faces_in_frame=count, center=center)


class Greeter:
    """Turn a stream of matches into at most one greeting per appearance.

    Pure state and a clock, so the whole rule set is testable without a camera
    or a model. `observe` returns the sentence to speak, or None.
    """

    def __init__(
        self,
        *,
        cooldown_s: float = 20.0,
        reentry_s: float = 5.0,
        repeat_s: float = 0.0,
        greet_unknown: bool = False,
        greeting_template: str | None = None,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self.cooldown_s = float(cooldown_s)
        self.reentry_s = float(reentry_s)
        self.repeat_s = float(repeat_s)
        self.greet_unknown = bool(greet_unknown)
        self.greeting_template = greeting_template
        self._now = now
        self.current: str | None = None
        self._absent_since: float | None = None
        self._last_greeting_at = -1e9
        self.greetings = 0

    def reset(self) -> None:
        self.current = None
        self._absent_since = None

    def observe(self, match: Match) -> str | None:
        now = self._now()
        if match.name is None:
            # Absence is timed from the first frame that failed to find the
            # person, not from their last sighting: one blurred frame is not
            # someone walking out, but a run of them is.
            if self.current is not None:
                if self._absent_since is None:
                    self._absent_since = now
                elif now - self._absent_since >= self.reentry_s:
                    self.current = None
                    self._absent_since = None
            if match.reason == "unknown" and self.greet_unknown and self.current is None:
                return self._speak(now, UNKNOWN_TEXT, None)
            return None

        if self._absent_since is not None and (now - self._absent_since >= self.reentry_s):
            self.current = None
        self._absent_since = None
        if match.name == self.current:
            if self.repeat_s <= 0.0 or (now - self._last_greeting_at < self.repeat_s):
                return None
        if now - self._last_greeting_at < self.cooldown_s:
            return None
        if self.greeting_template:
            try:
                text = self.greeting_template.format(name=match.name)
            except Exception:
                text = f"Hello {match.name}!"
        else:
            text = f"नमस्ते {match.name}!"
        return self._speak(now, text, match.name)

    def _speak(self, now: float, text: str, name: str | None) -> str:
        self.current = name
        self._last_greeting_at = now
        self.greetings += 1
        return text


@dataclass
class GreeterStats:
    polls: int = 0
    no_face: int = 0
    unknown: int = 0
    greeted: int = 0
    simulated_skipped: int = 0
    errors: int = 0
    # A missing frame and an empty frame are different faults: one means the
    # camera stopped feeding the stream, the other means nobody is in front of it.
    no_frame: int = 0
    # The highest below-threshold score seen, because that is the number a
    # threshold has to be validated against on live blurry frames.
    best_unknown_score: float = -1.0
    # A live frame with more than one face is worth counting: greeting only the
    # subject is correct behaviour, but the operator should see how often the
    # camera is choosing between people rather than looking at a lone face.
    multi_face_frames: int = 0
    most_faces_in_frame: int = 0
    last_latency_ms: float = 0.0
    worst_latency_ms: float = 0.0
    by_name: dict = field(default_factory=dict)


class FaceGreeter:
    """Watch the shared camera stream and greet, on its own thread.

    It reads `FrameStream.latest()` and never opens a pipeline of its own. The
    stream's module docstring is explicit that one thread owns the backends and
    two concurrent openers of this USB device have wedged the board, so a
    second capture path here would be a boot-time fault, not an optimisation.
    """

    def __init__(
        self,
        *,
        registry: FaceRegistry,
        stream_provider: Callable[[], object | None],
        speak: Callable[[str], None],
        role: str = "human",
        interval_s: float = 2.0,
        greeter: Greeter | None = None,
        on_person: Callable[[tuple[float, float] | None], None] | None = None,
    ) -> None:
        self.registry = registry
        self.stream_provider = stream_provider
        self.speak = speak
        # Where to hand the subject's position so the animated eyes can track them.
        # Called with None for every look that found nobody, including a look at a
        # simulated frame: a face that keeps staring at a person who left, or at a
        # frame that was never captured, is a fabricated status.
        self.on_person = on_person
        self.role = role
        self.interval_s = max(0.2, float(interval_s))
        self.greeter = greeter or Greeter(cooldown_s=self.interval_s * 10)
        self.stats = GreeterStats()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> FaceGreeter:
        if self._thread is not None:
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="face-greeter",
                                        daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=self.interval_s * 3 + 1.0)
        self._thread = None

    def _run(self) -> None:
        while not self._stop.wait(self.interval_s):
            try:
                self.poll_once()
            except Exception:  # noqa: BLE001 - a bad frame must not kill the watcher
                self.stats.errors += 1

    def poll_once(self) -> str | None:
        """One look. Returns the greeting spoken, if any."""
        stream = self.stream_provider()
        if stream is None:
            self.stats.no_frame += 1
            self._report_person(None)
            return None
        frame = stream.latest(self.role)
        self.stats.polls += 1
        if frame is None or frame.simulated:
            # A synthetic frame is not a person. Greeting it would be reporting
            # a model artefact as a sight, which AGENTS.md rule 2 forbids.
            if frame is not None:
                self.stats.simulated_skipped += 1
            else:
                self.stats.no_frame += 1
            self._report_person(None)
            return None
        started = time.monotonic()
        match = self.registry.recognize(frame.array)
        self._report_person(match.center)
        ms = (time.monotonic() - started) * 1000.0
        self.stats.last_latency_ms = round(ms, 1)
        self.stats.worst_latency_ms = round(max(self.stats.worst_latency_ms, ms), 1)
        if match.faces_in_frame > 1:
            self.stats.multi_face_frames += 1
            self.stats.most_faces_in_frame = max(self.stats.most_faces_in_frame,
                                                 match.faces_in_frame)
        if match.name is None:
            if match.reason == "unknown":
                self.stats.unknown += 1
                self.stats.best_unknown_score = max(self.stats.best_unknown_score,
                                                   match.score)
            else:
                self.stats.no_face += 1
        else:
            self.stats.by_name[match.name] = self.stats.by_name.get(match.name, 0) + 1
        text = self.greeter.observe(match)
        if text:
            self.stats.greeted += 1
            # Spoken words are the point of this feature, so each one earns a
            # journal line; `voice_service.reply()` logs nothing itself and an
            # unverified greeting is exactly the claim AGENTS.md rule 2 forbids.
            logger.info("face greeting %r (score %.3f, %.1f ms after %d looks)",
                        text, match.score, ms, self.stats.polls)
            self.speak(text)
        elif self.stats.polls % STATUS_LOG_EVERY == 0:
            logger.info("face greeter: %s", self.status())
        return text

    def _report_person(self, center: tuple[float, float] | None) -> None:
        if self.on_person is not None:
            self.on_person(center)

    def status(self) -> dict:
        return {"ready": self.registry.ready,
                "identities": self.registry.report.get("identities", 0),
                "faces_seen": self.registry.report.get("faces_seen", {}),
                "load_error": self.registry.load_error,
                "threshold": self.registry.threshold,
                "area_tie_ratio": getattr(self.registry, "area_tie_ratio", None),
                "current": self.greeter.current,
                **self.stats.__dict__}
