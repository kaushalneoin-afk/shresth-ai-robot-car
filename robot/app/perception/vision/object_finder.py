"""Object Finding Mode: 360-degree rotational search, approach visual servoing,
and intelligent status confirmation.

Workflow:
1. Voice Trigger: "find bottle", "find box", "go to the door", "find phone", etc.
2. 360-degree Scan: Rotates through 8 sectors (45 deg each) pausing to capture
   both upper and lower cameras.
3. Target Acquisition: Identifies target bearing, color, and bounding box.
4. Approach Visual Servoing: Steers and drives forward smoothly towards the target,
   continuously inspecting and speaking distance updates.
5. Confirmation: Once close (sonar obstacle distance or bounding box size),
   halts motors and speaks final confirmation ("Target reached! Found the green bottle.").
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from enum import Enum

from app.core.commands import CommandKind, RobotCommand
from app.perception.vision.basic_objects import (
    detect_simple_objects,
    get_object_proxies,
    resolve_basic_object,
)
from app.perception.vision.patrol import detect_door_feature, detect_object_color

logger = logging.getLogger("robot.perception.vision.object_finder")

FIND_SYNONYMS = frozenset({
    "find", "locate", "spot", "search", "seek", "go",
    "ढूंढो", "खोजो", "पता",
})

IGNORE_TARGET_WORDS = frozenset({
    "find", "finds", "locate", "locates", "spot", "spots", "search", "searches",
    "seek", "seeks", "go", "goes", "to", "the", "a", "an", "please", "robot",
    "dart", "shresth", "for", "me", "at", "towards", "करो", "जाओ",
})


def parse_find_command(utterance: str) -> tuple[bool, str, str] | None:
    """Parse spoken command for object finding mode.

    Returns (is_start, target_name, reason) or None.
    """
    text = utterance.lower().strip()
    words = re.findall(r"\b\w+\b", text)
    if not words:
        return None

    # Stop / cancel commands
    is_stop_word = any(
        s in text for s in ("stop", "halt", "cancel", "रोक", "रोको", "बंद")
    )
    if is_stop_word and any(
        k in text for k in ("find", "search", "locate", "door", "bottle", "box", "object")
    ):
        return False, "", "voice: find stop"

    has_find = any(w in FIND_SYNONYMS for w in words) or any(
        t in text for t in ("find", "locate", "search", "go to", "ढूंढो", "खोजो")
    )
    if not has_find:
        return None

    # Extract target tokens
    target_tokens = [w for w in words if w not in IGNORE_TARGET_WORDS]
    if not target_tokens:
        return None

    raw_target = " ".join(target_tokens)
    resolved = resolve_basic_object(raw_target) or raw_target
    return True, resolved, f"voice: find {resolved}"


class ObjectFindingState(str, Enum):
    IDLE = "idle"
    SCAN_360 = "scan_360"
    APPROACHING = "approaching"
    CONFIRMED = "confirmed"
    STOPPED = "stopped"


class ObjectFinder:
    """Orchestrates 360-degree rotational search and visual servoing to find objects."""

    def __init__(
        self,
        *,
        stream_provider: Callable[[], object | None],
        submit_command: Callable[[RobotCommand], object],
        ultrasonic_provider: Callable[[], object | None] | None = None,
        face_registry: object | None = None,
        speak: Callable[[str], None] = lambda _: None,
        rot_speed_rps: float = 0.40,
        approach_speed_mps: float = 0.15,
        scan_step_duration_s: float = 1.1,
        scan_settle_duration_s: float = 0.4,
    ) -> None:
        self.stream_provider = stream_provider
        self.submit_command = submit_command
        self.ultrasonic_provider = ultrasonic_provider
        self.face_registry = face_registry
        self.speak = speak

        self.rot_speed_rps = float(rot_speed_rps)
        self.approach_speed_mps = float(approach_speed_mps)
        self.scan_step_duration_s = float(scan_step_duration_s)
        self.scan_settle_duration_s = float(scan_settle_duration_s)

        self.target = ""
        self.target_color = "unknown"
        self.state = ObjectFindingState.IDLE
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        self.last_status_speech_at = 0.0
        self.total_scans_performed = 0

    def start(self, target: str) -> None:
        """Activate object finding for the specified target."""
        if self._thread is not None and self._thread.is_alive():
            self.stop()

        self.target = str(target).lower().strip()
        self.target_color = "unknown"
        self._stop.clear()
        self.state = ObjectFindingState.SCAN_360
        self.total_scans_performed = 0
        self.last_status_speech_at = time.monotonic()

        self._thread = threading.Thread(target=self._run, name="object-finder", daemon=True)
        self._thread.start()
        logger.info("object finder started for target: %r", self.target)

    def stop(self) -> None:
        """Halt object finding and stop wheel motion."""
        self._stop.set()
        self.state = ObjectFindingState.STOPPED
        self._halt_wheels()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self._thread = None
        logger.info("object finder stopped")

    def is_active(self) -> bool:
        return (
            self._thread is not None
            and self._thread.is_alive()
            and not self._stop.is_set()
            and self.state != ObjectFindingState.STOPPED
        )

    def _halt_wheels(self) -> None:
        try:
            self.submit_command(RobotCommand(kind=CommandKind.STOP))
        except Exception as exc:  # noqa: BLE001
            logger.warning("finder halt wheels failed: %s", exc)

    def _command_velocity(
        self, linear_mps: float, angular_rps: float, timeout_s: float = 0.8
    ) -> None:
        try:
            self.submit_command(RobotCommand(
                kind=CommandKind.MOVE,
                payload={"linear_mps": linear_mps, "angular_rps": angular_rps},
                timeout_s=timeout_s,
            ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("finder velocity command failed: %s", exc)

    def _run(self) -> None:
        logger.info("object finder main loop entering for %r", self.target)
        try:
            self.speak(
                f"Starting object finding mode for {self.target}. Initiating 360 degree scan."
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("finder announce failed: %s", exc)

        while not self._stop.is_set() and self.state != ObjectFindingState.STOPPED:
            if self.state == ObjectFindingState.SCAN_360:
                spotted_info = self._execute_360_scan()
                if self._stop.is_set():
                    break
                if spotted_info is not None:
                    color, box, pos_name = spotted_info
                    self.target_color = color
                    col_str = f"{color} " if color and color != "unknown" else ""
                    self.speak(
                        f"Target spotted! I see a {col_str}{self.target} {pos_name}. "
                        "Moving closer to verify."
                    )
                    self.state = ObjectFindingState.APPROACHING
                else:
                    self.total_scans_performed += 1
                    if self.total_scans_performed >= 3:
                        self.speak(
                            f"Unable to locate the {self.target} after sweeping the area. "
                            "Ending search."
                        )
                        self.state = ObjectFindingState.STOPPED
                        break
                    # Cautious exploratory step forward
                    self.speak(
                        f"Target {self.target} not seen in 360 scan. Driving forward to explore."
                    )
                    self._explore_step_forward()

            elif self.state == ObjectFindingState.APPROACHING:
                success = self._execute_approach()
                if self._stop.is_set():
                    break
                if success:
                    col_str = (
                        f"{self.target_color} "
                        if self.target_color and self.target_color != "unknown" else ""
                    )
                    self.speak(
                        f"Target reached! Successfully located the {col_str}{self.target}. "
                        "Object finding complete."
                    )
                    self.state = ObjectFindingState.CONFIRMED
                    break
                else:
                    # Lost target while approaching -> re-scan
                    self.speak(
                        f"Lost sight of {self.target} while approaching. Re-scanning 360 degrees."
                    )
                    self.state = ObjectFindingState.SCAN_360

        self._halt_wheels()
        logger.info("object finder main loop ended (state=%s)", self.state)

    def _execute_360_scan(self) -> tuple[str, tuple[float, float, float, float] | None, str] | None:
        """Rotate in 8 steps (45 deg each) pausing to inspect both cameras."""
        steps = 8
        for step in range(steps):
            if self._stop.is_set():
                return None

            # 1. Pause rotation and settle camera
            self._halt_wheels()
            time.sleep(self.scan_settle_duration_s)

            # 2. Inspect cameras
            hit = self._inspect_current_view()
            if hit is not None:
                return hit

            if step < steps - 1 and not self._stop.is_set():
                # 3. Rotate 45 degrees
                self._command_velocity(
                    0.0, self.rot_speed_rps, timeout_s=self.scan_step_duration_s + 0.5
                )
                # Sleep in short slices to remain responsive to stop commands
                t_end = time.monotonic() + self.scan_step_duration_s
                while time.monotonic() < t_end and not self._stop.is_set():
                    time.sleep(0.05)
                self._halt_wheels()

        return None

    def _inspect_current_view(
        self,
    ) -> tuple[str, tuple[float, float, float, float] | None, str] | None:
        """Inspect latest frames for the target in ground and human cameras."""
        stream = self.stream_provider()
        if stream is None:
            return None

        ground_frame = getattr(stream, "latest", lambda r: None)("ground")
        human_frame = getattr(stream, "latest", lambda r: None)("human")

        # 1. Check for Doorway in upper camera
        if self.target in ("door", "doorway", "entrance"):
            if human_frame is not None and not getattr(human_frame, "simulated", False):
                is_door, door_col, door_box = detect_door_feature(human_frame.array)
                if is_door and door_box is not None:
                    h, w = human_frame.array.shape[:2]
                    bx, by, bw, bh = door_box
                    norm_box = (bx / w, by / h, (bx + bw) / w, (by + bh) / h)
                    cx = (norm_box[0] + norm_box[2]) / 2.0
                    pos = "on the left" if cx < 0.4 else ("on the right" if cx > 0.6 else "ahead")
                    return door_col, norm_box, pos

        # 2. Check for Kaushal or Person in upper camera
        if self.target in ("kaushal", "person", "human", "someone"):
            if human_frame is not None and not getattr(human_frame, "simulated", False):
                reg = self.face_registry
                if reg is not None and getattr(reg, "ready", False):
                    try:
                        match = reg.recognize(human_frame.array)
                        if self.target == "kaushal" and match.name == "Kaushal":
                            return "authorized", None, "in front"
                        elif self.target != "kaushal" and match.faces_in_frame > 0:
                            return "person", None, "in front"
                    except Exception:  # noqa: BLE001
                        pass

        # 3. Check for ground objects (bottle, box, pen, knife, mobile, etc.) in lower camera
        if ground_frame is not None and not getattr(ground_frame, "simulated", False):
            detections = detect_simple_objects(ground_frame.array, role="ground")
            target_class = resolve_basic_object(self.target) or self.target
            proxies = set(get_object_proxies(target_class)) | {target_class, self.target}

            for det in detections:
                cid = det.class_id.lower()
                if cid in proxies:
                    box = (det.x_min, det.y_min, det.x_max, det.y_max)
                    color = detect_object_color(ground_frame.array, box)
                    cx = (box[0] + box[2]) / 2.0
                    pos = (
                        "on the left"
                        if cx < 0.38
                        else ("on the right" if cx > 0.62 else "in the centre")
                    )
                    return color, box, pos

        return None

    def _explore_step_forward(self) -> None:
        """Drive forward cautiously for ~2.0s checking ultrasonic clearance."""
        t_end = time.monotonic() + 2.0
        while time.monotonic() < t_end and not self._stop.is_set():
            if self._front_sonar_blocked(35.0):
                self._halt_wheels()
                break
            self._command_velocity(self.approach_speed_mps, 0.0, timeout_s=0.5)
            time.sleep(0.2)
        self._halt_wheels()

    def _execute_approach(self) -> bool:
        """Visual servoing towards target until reached or lost."""
        last_seen_ts = time.monotonic()

        while not self._stop.is_set() and self.state == ObjectFindingState.APPROACHING:
            hit = self._inspect_current_view()
            now = time.monotonic()

            if hit is not None:
                color, box, _ = hit
                if color and color != "unknown":
                    self.target_color = color
                last_seen_ts = now

                # If box is present, evaluate size and centering
                if box is not None:
                    x0, y0, x1, y1 = box
                    cx = (x0 + x1) / 2.0
                    offset_x = cx - 0.5
                    height = y1 - y0
                    area = (x1 - x0) * (y1 - y0)

                    # Arrival condition 1: visual bounding box size reached
                    if height >= 0.35 or area >= 0.10:
                        self._halt_wheels()
                        return True

                    # Arrival condition 2: front sonar obstacle stop
                    if self._front_sonar_blocked(28.0):
                        self._halt_wheels()
                        return True

                    # Centering steering
                    if offset_x < -0.09:
                        ang = 0.30  # steer left
                    elif offset_x > 0.09:
                        ang = -0.30  # steer right
                    else:
                        ang = 0.0

                    self._command_velocity(self.approach_speed_mps, ang, timeout_s=0.5)

                else:
                    # Face / Person target without exact bounding box: approach straight cautiously
                    if self._front_sonar_blocked(45.0):
                        self._halt_wheels()
                        return True
                    self._command_velocity(self.approach_speed_mps, 0.0, timeout_s=0.5)

                # Periodic commentary while approaching
                if now - self.last_status_speech_at >= 4.0:
                    self.last_status_speech_at = now
                    col_str = (
                        f"{self.target_color} "
                        if self.target_color and self.target_color != "unknown" else ""
                    )
                    self.speak(f"Approaching {col_str}{self.target}... Distance decreasing.")

            else:
                # Target not visible in current frame
                if now - last_seen_ts > 2.8:
                    self._halt_wheels()
                    return False
                # Drive forward slowly to re-acquire
                self._command_velocity(self.approach_speed_mps * 0.7, 0.0, timeout_s=0.4)

            time.sleep(0.2)

        return False

    def _front_sonar_blocked(self, threshold_cm: float = 30.0) -> bool:
        """Check if front ultrasonic sensor detects obstacle within threshold."""
        if self.ultrasonic_provider is None:
            return False
        try:
            scan = self.ultrasonic_provider()
            if scan is None:
                return False
            fc = getattr(scan, "front_clearance_cm", lambda: None)()
            if fc is not None and 0.0 < fc <= threshold_cm:
                return True
        except Exception:  # noqa: BLE001
            pass
        return False
