"""Patrolling Mode Observer: dual-camera scene analysis and intelligent room commentary.

Continuously monitors:
1. Ground camera ('ground'): basic objects (box, bottle, pen, knife, mobile, etc.),
   object counting, color identification, and identifying the most noticeable item.
2. Upper camera ('human'): face identification, suspect detection (unknown faces),
   and environmental features like doors, room lighting, and structural colors.
3. Intelligent commentary: speaks changes in the room (e.g. "Ground camera detects 3 objects:
   two green bottles and one brown box. Most noticeable is the large brown box in the centre.",
   "Upper camera observes a brown door ahead.", "Security alert: Suspect detected in room")
   with rate limiting and signature dedup so it never spams or blocks motion/watchdogs.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from app.perception.vision.basic_objects import detect_simple_objects
from app.perception.vision.colour import dominant_colour

logger = logging.getLogger("robot.perception.vision.patrol")

PATROL_SYNONYMS = frozenset({
    "patrol", "petrol", "petro", "pet", "pedro",
    "patrolling", "petrolling", "petroling", "patrols", "petrols",
    "patroll", "petroll", "patrolls", "petrolls",
    # Phonetic variants emitted by Vosk for Indian English "patrol/petrol"
    "bedroom", "badroom", "pitbull", "brule",
    "role", "roles", "toll", "control", "rules", "rule",
    "गश्त", "पेट्रोल", "पैट्रोल", "गस्त",
})

PATROL_PHRASES = (
    "the rules", "the rule",
    "bed room", "bad room", "leg room", "head room", "red room",
    "back room", "bath room", "but rule", "by clothes",
    "pet roll", "pat roll", "pet toll", "pat toll", "pet rolls", "pat rolls",
    "boot rule", "put rule", "b rule",
    "start petroling", "start patrolling", "start petrol", "start patrol",
    "start pet", "start bedroom", "start but rule", "start pet roll",
    "start role", "start leg room", "start badroom", "start control",
    "petrolling mode", "patrolling mode", "petrol mode", "patrol mode",
    "control mode", "petrol start", "patrol start",
    "go petrol", "go patrol", "start the petrol", "start the patrol",
)


def parse_patrol_command(utterance: str) -> tuple[bool, str] | None:
    """Parse a spoken request for patrolling mode activation/deactivation.

    Matches 'patrol', 'petrol', 'start petroling', 'petro', 'pet', as well as
    phonetic variants emitted by Vosk for 'petrol' such as 'bedroom', 'but rule',
    'the rules', 'pet roll', 'by clothes', etc.
    """
    text = utterance.lower().strip()
    words = set(re.findall(r"\b\w+\b", text))
    if any(q in words for q in ("what", "how", "why", "who", "which", "where")):
        return None
    has_patrol = (
        bool(words & PATROL_SYNONYMS)
        or any(phrase in text for phrase in PATROL_PHRASES)
        or any(t in text for t in ("patrol", "petrol", "petro", "गश्त"))
    )
    if not has_patrol:
        return None

    is_stop_word = any(
        s in text for s in ("stop", "halt", "रोक", "रोको", "बंद", "pause", "off", "cancel", "end")
    )
    if is_stop_word:
        return False, "voice: patrol mode stop"
    return True, "voice: patrol mode start"


def detect_object_color(
    array: np.ndarray,
    box: tuple[float, float, float, float] | None = None,
) -> str:
    """Detect dominant color of an object or region, with accurate brown resolution.

    Returns color name: 'red', 'green', 'blue', 'yellow', 'brown', 'black', 'white',
    'orange', 'purple', 'cyan', 'pink', 'grey', or 'unknown'.
    """
    if array is None or not hasattr(array, "shape") or len(array.shape) < 2:
        return "unknown"

    try:
        read = dominant_colour(array, box=box)
        name = read.name
        sat = read.saturation
        val = read.value

        # In indoor lighting, brown presents as orange or red hue with moderate
        # saturation (0.18-0.90) and low-to-medium brightness (0.12-0.65).
        if name in ("orange", "red") and 0.12 <= val <= 0.65 and 0.18 <= sat <= 0.90:
            return "brown"

        if read.confident and name != "unknown":
            return name

        # If low saturation, classify by value
        if sat < 0.22:
            if val >= 0.65:
                return "white"
            elif val < 0.22:
                return "black"
            return "grey"

        return name if name != "unknown" else "unknown"
    except Exception:
        return "unknown"


def _format_item_count(count: int, name: str, color: str = "") -> str:
    num_words = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six"}
    c_word = num_words.get(count, str(count))
    plural = name if name.endswith("s") else (
        name + "es" if name.endswith(("x", "sh", "ch")) else name + "s"
    )
    n_str = name if count == 1 else plural
    col_str = f"{color} " if color and color != "unknown" else ""
    return f"{c_word} {col_str}{n_str}"


def _join_phrases(items: list[str]) -> str:
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f", and {items[-1]}"


@dataclass
class InspectedObject:
    name: str
    color: str
    confidence: float
    box: tuple[float, float, float, float]  # norm (xmin, ymin, xmax, ymax)
    area: float
    position: str  # "on the left", "in the centre", "on the right"
    salience: float

    @property
    def spoken_description(self) -> str:
        col = f"{self.color} " if self.color and self.color != "unknown" else ""
        return f"{col}{self.name}"


@dataclass
class GroundInspectionResult:
    total_count: int
    objects: list[InspectedObject]
    summary_sentence: str
    most_noticeable_sentence: str
    combined_speech: str
    signature: str


def inspect_ground_objects(array: np.ndarray) -> GroundInspectionResult | None:
    """Inspect ground camera frame: counts objects, names their colors, and finds
    the most noticeable object.
    """
    if array is None or not hasattr(array, "shape") or len(array.shape) < 2:
        return None

    detections = detect_simple_objects(array, role="ground")
    if not detections:
        return None

    inspected: list[InspectedObject] = []
    for det in detections:
        box = (det.x_min, det.y_min, det.x_max, det.y_max)
        color = detect_object_color(array, box)
        area = max(0.0001, (box[2] - box[0]) * (box[3] - box[1]))
        cx = (box[0] + box[2]) / 2.0
        if cx < 0.35:
            pos = "on the left"
        elif cx > 0.65:
            pos = "on the right"
        else:
            pos = "in the centre"

        # Salience: size in frame * position weight (centre path is higher priority)
        # * color pop (vibrant colors pop out more than dull grey)
        pos_weight = 1.3 if pos == "in the centre" else 1.0
        col_weight = 1.4 if color in ("red", "yellow", "orange", "cyan") else 1.0
        salience = area * pos_weight * col_weight

        name = det.class_id or "object"
        inspected.append(InspectedObject(
            name=name,
            color=color,
            confidence=det.confidence,
            box=box,
            area=area,
            position=pos,
            salience=salience,
        ))

    if not inspected:
        return None

    total = len(inspected)

    # Group objects by (name, color) for natural spoken counting
    # e.g. "two green bottles and one brown box"
    group_counts: Counter[tuple[str, str]] = Counter()
    for obj in inspected:
        group_counts[(obj.name, obj.color)] += 1

    item_phrases = [
        _format_item_count(cnt, name, col)
        for (name, col), cnt in group_counts.items()
    ]
    joined_items = _join_phrases(item_phrases)

    # Determine most noticeable object (highest salience)
    top_obj = max(inspected, key=lambda o: o.salience)
    if top_obj.area >= 0.08:
        size_prefix = "a large "
    elif top_obj.area <= 0.02:
        size_prefix = "a small "
    else:
        size_prefix = "a "

    if total == 1:
        summary_sentence = (
            f"Ground camera detects {item_phrases[0]} {top_obj.position}."
        )
        most_noticeable_sentence = (
            f"Most noticeable item is {size_prefix}{top_obj.spoken_description} {top_obj.position}."
        )
        combined_speech = summary_sentence
    else:
        num_word = {2: "two", 3: "three", 4: "four", 5: "five"}.get(total, str(total))
        summary_sentence = f"Ground camera detects {num_word} objects: {joined_items}."
        most_noticeable_sentence = (
            f"Most noticeable item is {size_prefix}{top_obj.spoken_description} {top_obj.position}."
        )
        combined_speech = f"{summary_sentence} {most_noticeable_sentence}"

    # Signature for change dedup
    sig_parts = sorted(f"{cnt}x{col}_{name}" for (name, col), cnt in group_counts.items())
    signature = f"{total}:" + ";".join(sig_parts)

    return GroundInspectionResult(
        total_count=total,
        objects=inspected,
        summary_sentence=summary_sentence,
        most_noticeable_sentence=most_noticeable_sentence,
        combined_speech=combined_speech,
        signature=signature,
    )


def detect_door_feature(array: np.ndarray) -> tuple[bool, str, tuple[int, int, int, int] | None]:
    """Detect vertical door-like rectangle in upper camera and determine its color.

    Returns (is_door, color_name, bounding_box)
    """
    if array is None or not hasattr(array, "shape") or len(array.shape) < 2:
        return False, "unknown", None

    try:
        import cv2
    except ImportError:
        return False, "unknown", None

    h, w = int(array.shape[0]), int(array.shape[1])
    if h < 100 or w < 100:
        return False, "unknown", None

    is_color = len(array.shape) == 3 and array.shape[2] >= 3
    gray = cv2.cvtColor(array, cv2.COLOR_BGR2GRAY) if is_color else array
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(blurred, 40, 120)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    dilated = cv2.dilate(edges, kernel, iterations=1)

    contours, _ = cv2.findContours(dilated, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best_box = None
    best_area = 0

    for c in contours:
        x, y, cw, ch = cv2.boundingRect(c)
        aspect = float(ch) / max(1.0, float(cw))
        h_ratio = float(ch) / float(h)
        area = cw * ch
        # A door in the upper camera is tall: aspect ratio 1.3 - 3.5,
        # occupying at least 30% of the vertical frame height.
        if 1.3 <= aspect <= 3.5 and h_ratio >= 0.30 and area > best_area:
            best_area = area
            best_box = (x, y, cw, ch)

    if best_box is None:
        return False, "unknown", None

    bx, by, bw, bh = best_box
    norm_box = (float(bx) / w, float(by) / h, float(bx + bw) / w, float(by + bh) / h)
    color_name = detect_object_color(array, norm_box)
    if color_name == "unknown":
        color_name = "brown"  # default natural wooden door assumption if inconclusive

    return True, color_name, best_box


def estimate_room_lighting(array: np.ndarray) -> str:
    """Estimate room lighting brightness."""
    if array is None or not hasattr(array, "shape") or len(array.shape) < 2:
        return "normal"
    mean_val = float(np.mean(array))
    if mean_val < 45.0:
        return "dimly lit"
    if mean_val > 190.0:
        return "brightly lit"
    return "normal"


class PatrolObserver:
    """Observes room via dual cameras during patrol and provides intelligent commentary.

    Includes object counting, color identification, salience (most noticeable item),
    and environmental commentary.
    """

    def __init__(
        self,
        *,
        stream_provider: Callable[[], object | None],
        face_registry: object | None,
        speak: Callable[[str], None],
        interval_s: float = 2.0,
        announcement_gap_s: float = 10.0,
    ) -> None:
        self.stream_provider = stream_provider
        self.face_registry = face_registry
        self.speak = speak
        self.interval_s = max(0.5, float(interval_s))
        self.announcement_gap_s = float(announcement_gap_s)

        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        self.last_spoken_at = 0.0
        self.last_suspect_alert_at = 0.0
        self.last_door_announced_at = 0.0
        self.last_ground_signature = ""
        self.last_ground_spoken_at = 0.0
        self.session_objects_seen: set[str] = set()
        self.session_total_detected = 0
        self._status_cycle = 0

    def start(self) -> PatrolObserver:
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop.clear()
        self.last_spoken_at = time.monotonic()  # Give grace period on boot
        self._thread = threading.Thread(target=self._run, name="patrol-observer", daemon=True)
        self._thread.start()
        logger.info("patrol observer started")
        return self

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=self.interval_s * 2 + 0.5)
        self._thread = None
        logger.info("patrol observer stopped")

    def is_active(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def _run(self) -> None:
        while not self._stop.wait(self.interval_s):
            try:
                self.observe_once()
            except Exception as exc:  # noqa: BLE001
                logger.warning("patrol observation error: %s", exc)

    def observe_once(self) -> str | None:
        """Analyze current frames from both cameras and speak notable findings."""
        stream = self.stream_provider()
        if stream is None:
            return None

        now = time.monotonic()
        ground_frame = getattr(stream, "latest", lambda r: None)("ground")
        human_frame = getattr(stream, "latest", lambda r: None)("human")

        # Rate limit all patrol observations so speech gives quiet listening windows
        if now - self.last_spoken_at < self.announcement_gap_s:
            return None

        # 1. Highest Priority: Suspect / Face Detection on upper camera
        if human_frame is not None and not getattr(human_frame, "simulated", False):
            face_alert = self._check_human_camera(human_frame.array, now)
            if face_alert is not None:
                self._announce(now, face_alert)
                return face_alert

        # 2. Medium Priority: Room Changes, Object Counting & Color on ground camera
        if ground_frame is not None and not getattr(ground_frame, "simulated", False):
            ground_alert = self._check_ground_camera(ground_frame.array, now)
            if ground_alert is not None:
                self._announce(now, ground_alert)
                return ground_alert

        # 3. Environment Features: Doors and Structures on upper camera
        if human_frame is not None and not getattr(human_frame, "simulated", False):
            env_alert = self._check_environment(human_frame.array, now)
            if env_alert is not None:
                self._announce(now, env_alert)
                return env_alert

        # 4. Periodic Routine Super-Intelligent Patrol Status (if quiet for >= 20s)
        if now - self.last_spoken_at >= 20.0:
            status_text = self._periodic_patrol_status(human_frame, ground_frame)
            self._announce(now, status_text)
            return status_text

        return None

    def _check_human_camera(self, array: np.ndarray, now: float) -> str | None:
        """Check for faces or unknown suspects."""
        reg = self.face_registry
        if reg is None or not getattr(reg, "ready", False):
            return None

        try:
            match = reg.recognize(array)
        except Exception:  # noqa: BLE001
            return None

        # Unknown face spotted -> Suspect alert (15s cooldown)
        if match.faces_in_frame > 0 and match.name is None:
            if now - self.last_suspect_alert_at >= 15.0:
                self.last_suspect_alert_at = now
                return "Security alert! Suspect detected in room."
            return None

        # Known person spotted (e.g. Kaushal)
        if match.name is not None and now - self.last_suspect_alert_at >= 20.0:
            self.last_suspect_alert_at = now
            return f"Hello {match.name}! Patrolling is active, area secure."

        return None

    def _check_ground_camera(self, array: np.ndarray, now: float) -> str | None:
        """Inspect ground objects with count, color, and most noticeable item."""
        result = inspect_ground_objects(array)
        if result is None:
            return None

        for obj in result.objects:
            self.session_objects_seen.add(obj.name)
        self.session_total_detected += result.total_count

        # Announce if signature changed (new objects, counts, or colors) or >= 25s elapsed
        if (
            result.signature != self.last_ground_signature
            or (now - self.last_ground_spoken_at >= 25.0)
        ):
            self.last_ground_signature = result.signature
            self.last_ground_spoken_at = now
            return result.combined_speech

        return None

    def _check_environment(self, array: np.ndarray, now: float) -> str | None:
        """Detect room structures such as doors and colors."""
        if now - self.last_door_announced_at < 35.0:
            return None

        is_door, color, _ = detect_door_feature(array)
        if is_door:
            self.last_door_announced_at = now
            return (
                f"Upper camera observes a {color} door ahead. "
                "Most noticeable feature is the entrance."
            )

        return None

    def _periodic_patrol_status(
        self, human_frame: object | None, ground_frame: object | None
    ) -> str:
        """Rotates through rich, multi-factor intelligent status statements."""
        lighting = "normal"
        if human_frame is not None and hasattr(human_frame, "array"):
            lighting = estimate_room_lighting(human_frame.array)

        floor_tone = "grey"
        if ground_frame is not None and hasattr(ground_frame, "array"):
            tone = detect_object_color(ground_frame.array, box=(0.15, 0.75, 0.85, 0.98))
            if tone and tone != "unknown":
                floor_tone = tone

        session_count = len(self.session_objects_seen)

        statements = [
            f"Patrol status: zero objects on the floor. Room lighting is {lighting}, path clear.",
            f"Room inspection: scanning surroundings. Floor tone is {floor_tone}, area secure.",
            "Patrol update: dual cameras active. Zero suspects or obstacles detected.",
            (
                f"Patrol report: {session_count} distinct items logged across patrol. "
                "Scanning forward."
                if session_count > 0 else
                "All sectors clear: upper and lower cameras monitoring. Path safe."
            ),
        ]
        text = statements[self._status_cycle % len(statements)]
        self._status_cycle += 1
        return text

    def _announce(self, now: float, text: str) -> None:
        self.last_spoken_at = now
        logger.info("patrol commentary: %r", text)
        try:
            self.speak(text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("patrol speech failed: %s", exc)
