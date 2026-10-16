"""Task-specific fast vision tiers: answer a bounded question without a VLM.

Why this exists: measured on the Pi 2026-10-16, Moondream needed 320-406 s on a
real 640x480 frame, while the deterministic tiers below cost 33-770 ms on the
same board. "How many fingers am I showing?" is a geometry question, not a
language-model question, and answering it with a VLM made the robot mute for
five minutes.

Three tiers, chosen by the shape of the question:

- `fingers`  - skin-mask run profiles smoothed over recent frames (`hands.py`).
- `colour`   - HSV band histogram of the centre of the view (`colour.py`).
- `person` / `objects` - YOLO-nano on ONNX Runtime CPU (`onnxdetect.py`).

Anything else ("describe what you see") is genuinely open-ended and is left to
the VLM by returning tier `None`.

Truthfulness rules, enforced here rather than at the call site: a tier refuses
out loud when it is not sure, only COCO class names are ever spoken as objects,
an unavailable tool is reported as unavailable (so the caller can fall back),
and a frame the backend labels simulated stays labelled simulated.

Perception only: this module never touches motors, GPIO or the serial link.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("robot.vision.tiers")

FINGERS = "fingers"
COLOUR = "colour"
PERSON = "person"
OBJECTS = "objects"

# A hand question, phrased however a person actually says it.
_FINGERS_RE = re.compile(
    r"\b(finger|fingers|digits?)\b|\bhow many (fingers|digits)\b", re.I)
_COLOUR_RE = re.compile(
    r"\b(colou?r|colou?red|hue)\b|\bwhat (colou?r|shade)\b", re.I)
_PERSON_RE = re.compile(
    r"\b(person|people|human|humans|somebody|someone|anyone|anybody|man|woman|"
    r"girl|boy|child|kids?)\b", re.I)
_OBJECT_RE = re.compile(
    r"\b(object|objects|thing|things|item|items|toy|toys|car|cars|cup|cups|"
    r"bottle|bottles|book|books|phone|phones|dog|dogs|cat|cats)\b", re.I)
# "What is in front of you" is a scene question about objects, not a request for
# a paragraph of description.
_IN_FRONT_RE = re.compile(r"\b(in front of (you|me|the robot)|what.s in front)\b", re.I)
# Which eye answers: only a question about the floor beneath the robot switches
# to the CSI camera. "Is there a person in front of you?" is about the operator,
# who is in the human camera's view.
_GROUND_RE = re.compile(
    r"\b(ground|floor|road|path|under|beneath|wheel|wheels|behind the robot)\b",
    re.I)
# Open-ended asks must keep reaching the VLM; recognising them explicitly stops
# "describe the room" from being swallowed by a detector that only knows 80 names.
_OPEN_RE = re.compile(
    r"\b(describe|explain|read|text|write|story|scene|surroundings|room|"
    r"background|details?)\b", re.I)


def resolve_tier(question: str) -> str | None:
    """Pick the tier that can answer this question, or None for the VLM.

    Order matters: a finger question is about hands even when it mentions
    "person", and a description request stays with the VLM even when it names an
    object, because "describe the room" has no fast answer to give.
    """
    text = str(question or "")
    if not text.strip():
        return None
    if _FINGERS_RE.search(text):
        return FINGERS
    if _COLOUR_RE.search(text):
        return COLOUR
    if _OPEN_RE.search(text):
        return None
    if _PERSON_RE.search(text):
        return PERSON
    if _OBJECT_RE.search(text) or _IN_FRONT_RE.search(text):
        return OBJECTS
    return None


def role_hint(question: str) -> str:
    """Which camera should answer this question."""
    return "ground" if _GROUND_RE.search(str(question or "")) else "human"


@dataclass
class TierAnswer:
    """What a fast tier concluded, with the evidence a caller needs to be honest."""

    tier: str
    text: str
    confident: bool
    available: bool = True
    elapsed_ms: int = 0
    role: str = ""
    simulated: bool = False
    detail: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "tier": self.tier,
            "answer": self.text,
            "confident": self.confident,
            "available": self.available,
            "elapsed_ms": self.elapsed_ms,
            "camera": self.role,
            "role": self.role,
            "simulated": self.simulated,
            "detail": self.detail,
        }
        # The reason a tier could not answer is the first thing a router or a
        # log line needs, so it is not buried inside `detail` alone.
        if self.detail.get("reason"):
            out["reason"] = self.detail["reason"]
        return out


class FastVision:
    """Runs the bounded tiers against whatever the shared stream last captured.

    `grab(hint)` must return `(pixel array, role label, simulated)` for the eye
    the question needs, and must raise `LookupError` when there is nothing real
    to look at - the same contract `RuntimeVisionAnalyzer._grab` already has.
    It reads the stream cache, so calling it repeatedly in a smoothing loop is
    cheap and picks up newly captured frames instead of forcing captures.
    """

    # The detector is expensive to build (0.2 s) and cheap to keep (~50 MB), so
    # it is loaded once and reused for every question, never reloaded per ask.
    _DETECTOR_UNAVAILABLE = "the object detector is not configured on this build"

    def __init__(
        self,
        grab: Callable[[str | None], tuple[Any, str, bool]],
        *,
        config: Any = None,
        detector_factory: Callable[[], Any] | None = None,
        deadline_s: float = 2.5,
    ) -> None:
        self._grab = grab
        self._config = config
        self._detector_factory = detector_factory
        self._deadline_s = float(deadline_s)
        self._detector: Any = None
        self._detector_tried = False
        self._detector_error = ""
        self._detector_warmed = False
        self._counter: Any = None

    # -- tools ---------------------------------------------------------------

    def _counter_instance(self):
        from app.perception.vision.hands import FingerCounter

        if self._counter is None:
            self._counter = FingerCounter()
        return self._counter

    def _detector_instance(self):
        if self._detector is not None:
            return self._detector
        if self._detector_tried and self._detector_factory is None:
            return None
        self._detector_tried = True
        if self._detector_factory is not None:
            self._detector = self._detector_factory()
            return self._detector
        # Default: build it from the vision config, exactly as the runtime
        # detection pipeline does, so the fast tier and the scene loop agree.
        from app.perception.vision.detection import detector_from_config

        if self._config is None or not getattr(self._config, "onnx_model_path", ""):
            return None
        try:
            self._detector = detector_from_config(
                "onnx",
                getattr(self._config, "confidence_threshold", 0.4),
                onnx_model_path=str(self._config.onnx_model_path),
                input_size=int(getattr(self._config, "detection_input_size", 640)),
                threads=int(getattr(self._config, "detection_threads", 2)),
            )
        except Exception as exc:  # noqa: BLE001 - unavailable is a fact to report
            self._detector = None
            self._detector_error = str(exc)
        return self._detector

    def detector_ready(self) -> bool:
        return self._detector_instance() is not None

    def _detector_reason(self) -> str:
        """Why the object tier cannot answer. A load failure is not a missing
        configuration: saying "not configured" while the model sits on disk and
        fails to load sends the operator hunting for a setting that is fine."""
        return self.detector_status()["error"] or self._DETECTOR_UNAVAILABLE

    def detector_status(self) -> dict[str, Any]:
        """The detector's state as a fact for the screen. Loads nothing, ever.

        Three cases must stay distinguishable on display: no model configured, a
        model that can run, and a model that is configured but cannot. The last
        one is the easy one to miss, because an ONNX wrapper builds happily
        around a file that is not there - so the detector is asked, not assumed.
        """
        path = str(getattr(self._config, "onnx_model_path", "") or "") if self._config else ""
        configured = bool(path) or self._detector_factory is not None
        detector = self._detector
        loaded = detector is not None
        error = self._detector_error
        if loaded:
            check = getattr(detector, "load_error", None)
            if callable(check):
                reason = str(check() or "")
                if reason:
                    loaded, error = False, reason
        return {
            "configured": configured,
            "loaded": loaded,
            "warmed": self._detector_warmed,
            "error": error,
        }

    def warm_up_detector(self) -> dict[str, Any]:
        """Load and run the detector once, outside a spoken question.

        Measured on the Pi 2026-10-16: building the ONNX session takes 0.21 s but
        the FIRST inference takes 4.1-4.4 s. Paid during a question, that is the
        robot going silent for four seconds after "let me look"; paid here it is
        invisible to the operator.
        """
        if self._detector_warmed:
            return self.detector_status()
        started = time.perf_counter()
        detector = self._detector_instance()
        status = self.detector_status()
        if detector is None or not status["loaded"]:
            # Nothing to warm. Marking an unloadable model as warmed would put a
            # "detector ready" line on the screen about a model that cannot run.
            return status
        try:
            array, _role, _simulated = self._grab(None)
            list(detector.detect(array))
        except Exception:  # noqa: BLE001 - an unloaded frame is not a failed warm-up
            logger.debug("detector warm-up had no frame to run on", exc_info=True)
        self._detector_warmed = True
        status = self.detector_status()
        status["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
        return status

    # -- tiers ---------------------------------------------------------------

    def answer(self, question: str, *, tier: str | None = None) -> TierAnswer | None:
        """Answer `question` with a fast tier, or None when the VLM is needed."""
        chosen = resolve_tier(question) if tier is None else tier
        if chosen is None:
            return None
        started = time.perf_counter()
        hint = role_hint(question)
        try:
            array, role, simulated = self._grab(hint)
        except LookupError as exc:
            return TierAnswer(tier=chosen, text="", confident=False, available=False,
                              elapsed_ms=int((time.perf_counter() - started) * 1000),
                              detail={"reason": str(exc)})
        if chosen == FINGERS:
            result = self._answer_fingers(array, role, simulated, started, hint=hint)
        elif chosen == COLOUR:
            result = self._answer_colour(array, role, simulated, started)
        else:
            result = self._answer_objects(array, role, simulated, started, chosen)
        return result

    def _answer_fingers(self, array, role: str, simulated: bool,
                        started: float, *, hint: str = "human") -> TierAnswer:
        from app.perception.vision.hands import HandRead

        counter = self._counter_instance()
        counter.reset()
        counter.observe(array)
        read: HandRead = counter.reading()
        polls = 1
        # One frame is not evidence: the counter wants several independent
        # observations, and the shared stream supplies a new one every
        # cadence_s. Stop as soon as the reading is stable, so a steady hand
        # costs one poll and an ambiguous one costs the deadline, not more.
        deadline = started + self._deadline_s
        while not read.confident and time.perf_counter() < deadline:
            try:
                array, role, simulated = self._grab(hint)
            except LookupError:
                break
            counter.observe(array)
            read = counter.reading()
            polls += 1
            time.sleep(0.05)
        return TierAnswer(
            tier=FINGERS,
            text=read.spoken(),
            confident=read.confident,
            available=True,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
            role=role,
            simulated=simulated,
            detail={"fingers": read.fingers, "reason": read.reason,
                    "confidence": round(read.confidence, 3), "polls": polls},
        )

    def _answer_colour(self, array, role: str, simulated: bool,
                       started: float) -> TierAnswer:
        from app.perception.vision.colour import dominant_colour

        read = dominant_colour(array, simulated=simulated)
        return TierAnswer(
            tier=COLOUR,
            text=read.spoken(),
            confident=read.confident,
            available=True,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
            role=role,
            simulated=simulated,
            detail={"colour": read.name, "fraction": round(read.fraction, 3),
                    "saturation": round(read.saturation, 3),
                    "samples": read.samples},
        )

    def _answer_objects(self, array, role: str, simulated: bool, started: float,
                        chosen: str) -> TierAnswer:
        detector = self._detector_instance()
        if detector is None:
            return TierAnswer(tier=chosen, text="", confident=False, available=False,
                              elapsed_ms=int((time.perf_counter() - started) * 1000),
                              detail={"reason": self._detector_reason()})
        detections = list(detector.detect(array))
        wanted = ("person",) if chosen == PERSON else None
        hits = [d for d in detections if wanted is None or d.class_id in wanted]
        elapsed = int((time.perf_counter() - started) * 1000)
        if chosen == PERSON:
            count = len(hits)
            if not hits:
                # The detector saw nothing it can call a person. Saying "no" is
                # a claim about this frame, not proof nobody is there.
                text = "I cannot see a person in that."
                confident = True
            else:
                text = ("I see one person." if count == 1
                        else f"I see {count} people.")
                confident = True
            return TierAnswer(tier=PERSON, text=text, confident=confident,
                              elapsed_ms=elapsed, role=role, simulated=simulated,
                              detail={"people": count,
                                      "scores": [round(d.confidence, 3)
                                                 for d in hits]})
        if not hits:
            return TierAnswer(
                tier=OBJECTS,
                text="I cannot make out anything I recognise in that.",
                confident=True, elapsed_ms=elapsed, role=role, simulated=simulated,
                detail={"objects": []},
            )
        names: list[str] = []
        for detection in hits:
            if detection.class_id not in names:
                names.append(detection.class_id)
        spoken = names[0] if len(names) == 1 else " and ".join(names[:3])
        return TierAnswer(
            tier=OBJECTS,
            text=f"I see {spoken}.",
            confident=True,
            elapsed_ms=elapsed,
            role=role,
            simulated=simulated,
            detail={"objects": [
                {"label": d.class_id, "score": round(d.confidence, 3),
                 "box": [round(value, 4) for value in d.box()]}
                for d in hits[:8]]},
        )


__all__ = ["COLOUR", "FINGERS", "FastVision", "OBJECTS", "PERSON", "TierAnswer",
           "resolve_tier", "role_hint"]
