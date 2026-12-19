"""What the four sonars say about a drive that is being held.

The safety gate is the collision authority: it re-reads the clearance on every
motor frame and brakes on its own. Nothing here overrides or replaces it. What
the gate has never done is *say* any of that, and a robot that stops without a
word is indistinguishable from a robot whose wheels are dead - which is exactly
how this chassis has been read on the bench twice now.

So this module is the consequence layer:

  * `reading`  - the measured clearance in the commanded direction, with
    "unknown" kept separate from "blocked" and both kept separate from "clear",
    and a beam that saw nothing distinguished from one that bounced;
  * `explain`  - the operator's language, built from the numbers that were read,
    or the gate's own reason when the refusal is not about obstacles at all;
  * `confirm`  - the same sentence for a drive the gate *accepted*, so the
    operator hears the clearance that was checked before the wheels turned;
  * `choose`   - the one direction all four channels say is still legal, so a
    blocked front reverses and a blocked rear moves forward, and a chassis with
    no room anywhere says so instead of wandering;
  * `resume`   - where to point the bow once it has backed clear, out of the
    beams that are actually open.

Every distance it reports is a value the sonar array produced. A working beam
that hears nothing inside the 400 cm the firmware measures to arrives as that
ceiling with `no_target` set, and is spoken as *nothing inside 400 cm* - never as
a distance that bounced off something. A channel nobody has ever heard from
arrives as unread, is spoken as unread, and stops the chassis: "there is no
target" is a measurement, "there is no sensor" is not a green light.

Nor is a manoeuvre ever offered that the board cannot honour. The firmware holds
*every* motor frame until each face has echoed at least once since boot, so one
channel with no proof of life means there is no direction available at all - not
even the direction whose own beam is reading happily. Measured on the bench
2026-11-03 with `front_right` dead: the robot promised "पीछे हट रहा हूँ" out
loud, the ESP32 refused `L=-50 R=-50` on `SONAR_FAULT`, and the operator watched a
robot that had just announced a move it was never going to make.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.communication.protocol import SONAR_LABELS
from app.config.models import RobotConfig
from app.hardware.base import UltrasonicScan

FORWARD = "forward"
BACKWARD = "backward"
STOP = "stop"

# Spoken to the operator. Each one states only what was measured or what the
# machine is about to do, and the numbers are interpolated from a real scan.
OBSTACLE_SPEECH = "{dir} की ओर {cm:.0f} सेंटीमीटर पर रुकावट है। मैं रुक गया हूँ।"
SENSOR_UNAVAILABLE_SPEECH = ("मेरे सेंसर सही readings नहीं दे रहे, इसलिए मैं रुका "
                             "हुआ हूँ।")
NO_ROOM_SPEECH = "चारों ओर जगह नहीं दिख रही। मैं यहीं रुका हूँ।"
REVERSE_SPEECH = "पीछे हट रहा हूँ।"
FORWARD_SPEECH = "आगे बढ़ रहा हूँ।"
LEFT_SPEECH = "बाईं ओर मुड़ रहा हूँ।"
RIGHT_SPEECH = "दाईं ओर मुड़ रहा हूँ।"
NOT_AN_OBSTACLE_SPEECH = "मुझे यह नहीं चलने दिया गया: {reason}"
STRAIGHT_CLEAR_SPEECH = "{dir} की ओर {cm:.0f} सेंटीमीटर जगह है। मैं {stem} रहा हूँ।"
TURN_CLEAR_SPEECH = "आगे {cm:.0f} सेंटीमीटर जगह है। मैं {dir} मुड़ रहा हूँ।"
# An empty beam is not a measured distance: the number quoted here is how far the
# sensor looked, and the sentence says nothing was found inside it.
STRAIGHT_OPEN_SPEECH = ("{dir} की ओर {cm:.0f} सेंटीमीटर के भीतर कुछ नहीं है। "
                        "मैं {stem} रहा हूँ।")
TURN_OPEN_SPEECH = ("आगे {cm:.0f} सेंटीमीटर के भीतर कुछ नहीं है। "
                    "मैं {dir} मुड़ रहा हूँ।")

# The word for each commanded direction, and the verb stem it is answered with.
# A turn is judged on the front arc it swings the bow into, so its sentence quotes
# the front clearance with the turn word rather than pretending a side sensor.
_STRAIGHT = {FORWARD: ("आगे", "बढ़"), BACKWARD: ("पीछे", "जा")}
_TURN = {"left": ("बाईं ओर", LEFT_SPEECH), "right": ("दाईं ओर", RIGHT_SPEECH)}

# `UltrasonicScan.most_open_front()` answers with a sensor label; the chassis
# action that points the bow into that beam is the matching turn.
_LABEL_TO_DIRECTION = {"front_left": "left", "front_center": FORWARD,
                       "front_right": "right"}

# The beams a forward direction is judged by. "This way is open" means every one
# of them is; a single dark channel is a hole in the picture, not a gap in the
# wall.
_FRONT_ARC = ("front_left", "front_center", "front_right")


@dataclass(frozen=True)
class SonarReading:
    """The clearance one commanded direction has, as measured."""

    direction: str
    clearance_cm: float | None
    threshold_cm: float
    age_s: float
    unknown: bool
    stale: bool
    # True when the clearance is the range ceiling: every beam in this direction
    # is alive and pointing at nothing. Never claim that as a distance something
    # bounced off.
    no_target: bool = False

    @property
    def blocked(self) -> bool:
        return (not self.unknown and not self.stale
                and self.clearance_cm is not None
                and self.clearance_cm < self.threshold_cm)

    @property
    def clear(self) -> bool:
        """Clear means *measured* clear. Unknown and stale are both refusal."""
        return not (self.unknown or self.stale or self.blocked)

    @property
    def reason(self) -> str:
        if self.stale:
            return f"{self.direction} sonar reading is {self.age_s:.1f}s old"
        if self.unknown:
            return f"{self.direction} sonar unknown; motion refused"
        if self.blocked:
            return (f"{self.direction} obstacle at {self.clearance_cm:.0f}cm "
                    f"< {self.threshold_cm:.0f}cm")
        if self.no_target:
            return (f"{self.direction} has no target within "
                    f"{self.clearance_cm:.0f}cm")
        return f"{self.direction} clear at {self.clearance_cm:.0f}cm"


@dataclass(frozen=True)
class DriveChoice:
    """The reorient decision: a direction, why, and what to say."""

    direction: str
    reason: str
    speech: str

    @property
    def moves(self) -> bool:
        return self.direction != STOP


class DriveWatch:
    """Pure judgements over a `UltrasonicScan`. No I/O, no clocks of its own."""

    def __init__(self, config: RobotConfig) -> None:
        cfg = config.drive
        self.enabled = cfg.enabled
        self.max_age_s = cfg.scan_max_age_s
        self.speech_gap_s = cfg.speech_gap_s
        # A phase must end inside the hold it rides on, or the hold's own expiry
        # would stop the manoeuvre in the middle of a direction it never chose.
        duration = config.commands.move_duration_s
        self.reverse_s = min(cfg.reverse_time_s, duration)
        self.turn_s = min(cfg.turn_time_s, duration)
        self.front_cm = config.ultrasonic.front_clearance_cm
        self.rear_cm = config.ultrasonic.rear_clearance_cm

    # -- measurement ------------------------------------------------------- #

    def age_s(self, scan_ts: float, now: float) -> float:
        """How stale the newest scan is. An untimestamped scan is infinitely old."""
        if not scan_ts:
            return float("inf")
        return max(0.0, now - scan_ts)

    def reading(self, scan: UltrasonicScan | None, direction: str,
                age_s: float) -> SonarReading:
        if scan is None or age_s > self.max_age_s:
            return SonarReading(direction, None, self._threshold(direction),
                                age_s, unknown=scan is None,
                                stale=scan is not None)
        clearance = (scan.rear_clearance_cm() if direction == BACKWARD
                     else scan.front_clearance_cm())
        threshold = self._threshold(direction)
        arc = ("rear",) if direction == BACKWARD else _FRONT_ARC
        return SonarReading(direction, clearance, threshold, age_s,
                            unknown=clearance is None, stale=False,
                            no_target=clearance is not None
                            and all(scan.no_target(label) for label in arc))

    def _threshold(self, direction: str) -> float:
        return self.rear_cm if direction == BACKWARD else self.front_cm

    def blind(self, scan: UltrasonicScan) -> tuple[str, ...]:
        """Which of the four beams has no proof of life.

        A beam that is merely pointing at nothing does not appear here: the
        backend publishes that one at the 400 cm ceiling it actually measured to,
        so a `None` in this scan means the channel has not echoed since the port
        opened. Per-beam validity arrives in the same `SONAR_RESP` frame as the
        distances (a bit clears, or the u16 reads 0xFFFF), which is how this is
        the ESP32's own view of its sensors seen channel by channel - no extra
        serial round trip needed to ask the board whether it will move.
        """
        return tuple(label for label in SONAR_LABELS
                     if scan.distance(label) is None)

    # -- speech ------------------------------------------------------------ #

    def explain(self, scan: UltrasonicScan | None, direction: str, age_s: float,
                gate_reason: str) -> str:
        """What to say about a refused drive, from the channels that refused it.

        `gate_reason` is the veto's own words. They are spoken verbatim whenever
        the refusal is not about clearance (a lost heartbeat, a low battery, a
        disarmed gate), because inventing "there is an obstacle in front of me"
        for a battery cut-off would be the lie this method exists to prevent.
        """
        reading = self.reading(scan, direction, age_s)
        if reading.stale or scan is None:
            return SENSOR_UNAVAILABLE_SPEECH
        if reading.unknown:
            return SENSOR_UNAVAILABLE_SPEECH
        if reading.blocked:
            return OBSTACLE_SPEECH.format(
                dir=_STRAIGHT.get(direction, (direction, ""))[0],
                cm=reading.clearance_cm)
        return NOT_AN_OBSTACLE_SPEECH.format(reason=gate_reason)

    def confirm(self, scan: UltrasonicScan | None, direction: str,
                age_s: float) -> str:
        """The clearance the robot checked before it agreed to move.

        Only a *measured* clearance is quoted. When the cached scan is stale or a
        channel has no proof of life, the robot still says what it is doing - the
        gate has just approved it on its own fresh reading - but it claims no
        number it did not read. An arc that is alive and empty gets the number the
        beam looked to and the words "nothing inside it", because a ceiling is not
        a wall the sensor touched.
        """
        reading = self.reading(scan, direction, age_s)
        if direction in _TURN:
            word, fallback = _TURN[direction]
            if not reading.clear or reading.clearance_cm is None:
                return fallback
            template = (TURN_OPEN_SPEECH if reading.no_target
                        else TURN_CLEAR_SPEECH)
            return template.format(cm=reading.clearance_cm, dir=word)
        straight = _STRAIGHT.get(direction)
        if straight is None:
            return FORWARD_SPEECH
        word, stem = straight
        if not reading.clear or reading.clearance_cm is None:
            return (REVERSE_SPEECH if direction == BACKWARD else FORWARD_SPEECH)
        template = (STRAIGHT_OPEN_SPEECH if reading.no_target
                    else STRAIGHT_CLEAR_SPEECH)
        return template.format(dir=word, cm=reading.clearance_cm, stem=stem)

    # -- decision ---------------------------------------------------------- #

    def choose(self, scan: UltrasonicScan | None, direction: str,
               age_s: float) -> DriveChoice:
        """The direction all four channels say is still legal.

        A front blocked with an open rear reverses; a rear blocked with an open
        front moves forward. Anything else stops and says there is no room, which
        is the outcome a robot with only two facing arcs has to accept: it cannot
        side-step, so inventing a third option would be a fake reading wearing a
        decision.
        """
        if scan is None or age_s > self.max_age_s:
            return DriveChoice(STOP, "no current sonar reading; staying stopped",
                               SENSOR_UNAVAILABLE_SPEECH)
        blind = self.blind(scan)
        if blind:
            # The firmware's motion hold is exactly this set being non-empty, so
            # any step chosen here is one the board will refuse a moment later.
            # Naming the dead beam in the reason is the point: the sentence says a
            # sensor is not answering, and the log says which wire to look at.
            return DriveChoice(STOP, f"{', '.join(blind)} has not echoed since "
                                     "boot; the ESP32 holds every motor frame",
                               SENSOR_UNAVAILABLE_SPEECH)
        away = BACKWARD if direction == FORWARD else FORWARD
        reading = self.reading(scan, away, age_s)
        if reading.clear:
            return DriveChoice(away, reading.reason,
                               REVERSE_SPEECH if away == BACKWARD
                               else FORWARD_SPEECH)
        return DriveChoice(STOP, f"{away} refused: {reading.reason}", NO_ROOM_SPEECH)

    def resume(self, scan: UltrasonicScan | None,
               age_s: float) -> DriveChoice:
        """Where to point the bow once the chassis has backed out of the way.

        Only the front arc is asked about, because that is what a resume decides:
        the reverse step has already run, and a second one would be the same
        manoeuvre re-issued rather than a decision from the new reading.
        Turns are only offered when the whole front arc is already legal, because
        that is what the gate will judge the arc against. Within that, a flank has
        to lead the centre by a full front threshold before the bow swings toward
        it: three equal beams - an empty bench - mean "straight ahead", and a
        robot that turns into open space for no measured reason is making the
        reading up rather than following it.
        """
        if scan is None or age_s > self.max_age_s:
            return DriveChoice(STOP, "no current sonar reading; staying stopped",
                               SENSOR_UNAVAILABLE_SPEECH)
        blind = self.blind(scan)
        if blind:
            # The front arc may read perfectly while a rear beam has gone quiet, and
            # the board still holds the frame. A resume that promises a turn into
            # that refusal is a second announcement of a move that will not happen.
            return DriveChoice(STOP, f"{', '.join(blind)} has not echoed since "
                                     "boot; the ESP32 holds every motor frame",
                               SENSOR_UNAVAILABLE_SPEECH)
        front = self.reading(scan, FORWARD, age_s)
        if not front.clear:
            # Backing out did not uncover room ahead. The answer is that the front
            # arc is still occupied - not a second reverse. A robot that re-issues
            # the manoeuvre that just failed has stopped deciding from the reading
            # and started looping, and an unbounded drive is the one outcome the
            # operator must be able to rule out from the code.
            return DriveChoice(STOP, f"front still refused: {front.reason}",
                               self.explain(scan, FORWARD, age_s, front.reason))
        label = scan.most_open_front()
        chosen = _LABEL_TO_DIRECTION.get(label, FORWARD)
        open_cm = scan.distance(label)
        centre_cm = scan.distance("front_center")
        if (chosen != FORWARD and (open_cm is None or centre_cm is None
                                   or open_cm - centre_cm < self.front_cm)):
            chosen = FORWARD
        if chosen == FORWARD:
            return DriveChoice(FORWARD, front.reason, FORWARD_SPEECH)
        word, _ = _TURN[chosen]
        # The turn is judged on the beam it swings the bow into, so that beam's own
        # answer is what gets quoted - and an open one says so rather than claiming
        # a wall it never touched.
        template = (TURN_OPEN_SPEECH if scan.no_target(label)
                    else TURN_CLEAR_SPEECH)
        return DriveChoice(chosen,
                           f"most open front is {label} at {open_cm:.0f}cm",
                           template.format(cm=open_cm, dir=word))

    def phase_s(self, direction: str) -> float:
        """How long this step of the manoeuvre is allowed to run."""
        return self.reverse_s if direction == BACKWARD else self.turn_s
