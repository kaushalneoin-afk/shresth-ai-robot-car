"""Deterministic spoken answers - live telemetry, nothing invented.

Questions about the robot's own health have exact answers inside the robot, and
waiting a minute and a half for a language model to approximate them would be
both slower and less true. So this module answers those from a snapshot the
caller provides and speaks what it finds, and hands anything else to the
advisory model when one is configured.

  * Every number comes from that snapshot. A missing value is announced as
    missing, never guessed - "my battery sensor has no reading" is a truthful
    sentence, "battery is 8.4 volts" while the pack is unplugged is a lie.
  * A capability the robot does not have is refused out loud. When the operator
    has declared the drive system not ready, motion requests get the not-ready
    answer and no plan is produced - the refusal is backed by the disarmed
    safety gate, so the robot cannot move while it says it cannot. In vision-only
    mode there is no drive system to declare, so the same sentence is backed by
    `DisabledMissionController` and `DisabledNavigationController`, which refuse
    before a plan can exist; this regex is the fast path, not the protection.
  * Returning `None` means "this is not a question I recognise". The caller
    then tries the mission planner and, if one exists, the advisory model. The
    answerer therefore only ever *adds* speech; it cannot swallow a command the
    deterministic chain would have accepted.

Rule order matters: the status and greeting rules are tested before motion, so
"how is it going" is answered as small talk while "go forward" is refused.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

SONAR_LABELS = ("front_left", "front_center", "front_right", "rear")

# The spoken refusal for a robot with no drive system at all. The runtime's
# command guard speaks this too (see `RobotRuntime.submit`), because the regex
# below is a fuzzy classifier and a slightly-misheard utterance must not be the
# thing that decides whether the robot claims it can drive.
MOTION_DISABLED_SPEECH = (
    "I am running in vision-only mode: my controller is not connected, so I "
    "have no wheels to move."
)

# Below this, a "battery" reading is a sensor that is not connected to a pack,
# not a battery that is nearly empty.
_MIN_PLAUSIBLE_BATTERY_MV = 3000

# Utterances that ask for movement, in any of the words an operator actually
# uses. Deliberately does NOT include bare "go" (it appears in "how's it
# going"), which is why "are you going to move" still matches on "move".
#
# Two halves, and the split matters. `verbs` are unambiguous: a sentence
# containing them is asking this robot to move. `phrased` are the words that also
# live in ordinary conversation - "how do I navigate a maze", "what is
# approaching" - so they only count when followed by a destination, which is how
# an operator actually asks a robot to go somewhere ("navigate to the door",
# "head to dock"). Refusing a question because it contained an ambiguous word
# would trade the one capability this mode has for the one it has not.
_motion_verbs = (
    "move|moving|drive|driving|roll|rolling|walk|run away|advance|forward|"
    "backward|backwards|back up|reverse|rotate|spin|patrol|follow me|follow|"
    "come here|waypoint|get out of the way|go to|turn|steer"
)
_motion_phrased = (
    r"(navigate|approach|proceed|head)"
    r"\s+(to|toward|towards|at|the|my|our|home|dock|back|forward|on)\b"
)
_MOTION_RE = re.compile(
    rf"\b({_motion_verbs})\b|\b{_motion_phrased}",
    re.I,
)
_IDENTITY_RE = re.compile(r"\b(who are you|your name|what are you|name)\b", re.I)
_CAPABILITY_RE = re.compile(
    r"\b(what can you do|what can you|can you do|your abilities|what do you do|"
    r"capabilities|help me)\b",
    re.I,
)
_GREETING_RE = re.compile(r"\b(hello|hello there|hey|hi)\b", re.I)
_HOWAREYOU_RE = re.compile(
    r"\b(how are you|how'?s it going|how do you feel|are you ok|are you okay)\b", re.I
)
_STATUS_RE = re.compile(r"\b(status|health|report|self[- ]?check|diagnostic)\b", re.I)
_BATTERY_RE = re.compile(r"\b(battery|charge|charged|power|voltage)\b", re.I)
_SENSOR_RE = re.compile(
    r"\b(sensor|sensors|sonar|ultrasonic|obstacle|distance|clearance|how far|"
    r"in front of you|anything in front|what is in front|behind you)\b",
    re.I,
)
# Asks for a description of what is there, rather than a distance to it. Only
# `what`/`which`/`who` qualify: "how far is the obstacle in front of you" stays a
# sonar question even with a camera live.
_DESCRIBE_FRONT_RE = re.compile(
    r"\b(what|which|who)\b[^?.]{0,40}\b(front|behind)\b", re.I
)
# Anything that can only be answered by looking. When a vision model is wired up
# these questions are handed to it (return None); when it is not, the honest
# answer is that the robot cannot describe a picture.
_CAMERA_RE = re.compile(
    r"\b(camera|picture|photo|see|seeing|look|looking|watch|describe|finger|fingers"
    r"|hand|holding|thumb|gesture|colour|color|scene)\b",
    re.I,
)
_TIME_RE = re.compile(r"\b(time|date|day is it|today)\b", re.I)
_THANKS_RE = re.compile(r"\b(thank you|thanks)\b", re.I)
# Measured on the bench 2026-10-13: the small Vosk model turns a clear spoken
# question into a sentence that keeps only fragments ("one week ago and eyes
# more pseudonym what can you" for "what can you do"). A single strong keyword
# therefore has to be enough, and `not sure` below has to catch the rest.
_QUESTION_RE = re.compile(
    r"\b(what|who|why|how|when|where|can you|could you|do you|are you|tell me)\b",
    re.I,
)


def looks_like_question(text: str) -> bool:
    """True when an utterance is phrased as a question, however mangled.

    Used by the caller to decide whether a failed handover is worth speaking:
    a question the robot was asked out loud must not end in silence.
    """
    return bool(_QUESTION_RE.search(text or ""))


@dataclass(frozen=True)
class Answer:
    """One speakable reply and the topic it answers."""

    text: str
    topic: str


def _say(*parts: str) -> str:
    """Join spoken clauses, dropping the ones that had nothing to say."""
    return " ".join(part for part in parts if part)


class SpokenAnswerer:
    """Answers questions from a facts snapshot; recognises nothing else.

    `facts` is a zero-argument callable returning a Mapping. Callers build it
    from cached telemetry so answering costs the main loop no serial I/O.
    Unknown keys and `None` values are treated as "no reading".
    """

    def __init__(
        self,
        facts: Callable[[], Mapping[str, Any]],
        *,
        robot_name: str = "the robot",
        vendor: str = "",
        motion_ready: bool = True,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.facts = facts
        self.robot_name = (robot_name or "").strip() or "a robot"
        self.vendor = (vendor or "").strip()
        self.motion_ready = bool(motion_ready)
        self.clock = clock or datetime.now

    # -- public ----------------------------------------------------------- #

    def answer(self, text: str) -> Answer | None:
        """A reply for this utterance, or None to leave it to the planner."""
        if not text or not text.strip():
            return None
        utterance = " ".join(text.split())
        facts = self._facts()

        # Movement first when the drive system is declared not ready: it is the
        # one request that must never reach the planner today. In vision-only
        # mode there is no drive system to declare at all, and that is said as
        # itself rather than as a gate that could be armed.
        motion_absent = facts.get("motion_available") is False
        if (motion_absent or not self.motion_ready) and _MOTION_RE.search(utterance):
            return Answer(self._motion_refusal(motion_absent), "motion_not_ready")

        if _IDENTITY_RE.search(utterance):
            return Answer(self._identity(), "identity")
        if _CAPABILITY_RE.search(utterance):
            return Answer(self._capabilities(facts), "capabilities")
        if _THANKS_RE.search(utterance) and len(utterance) < 40:
            return Answer("You are welcome.", "thanks")
        if _BATTERY_RE.search(utterance):
            return Answer(self._battery(facts), "battery")
        if _SENSOR_RE.search(utterance):
            if _DESCRIBE_FRONT_RE.search(utterance) and self._can_look(facts):
                # "What is in front of you?" asks for a description. The sonar can
                # only report the distance to the nearest echo, and on this bench
                # there is no sonar at all in vision-only mode - so a live camera
                # plus detector must answer, not the distance sentence. Measured on
                # the Pi 2026-10-16 through the vision-only service: the question
                # was answered "I have not taken a distance reading yet." while the
                # ONNX tier that had already loaded sat unused.
                return None
            return Answer(self._sensors(facts), "sensors")
        if _CAMERA_RE.search(utterance):
            if not self._can_look(facts):
                return Answer(self._camera(facts), "camera")
            # Something can actually look (a vision model or the fast tiers): the
            # caller's advisory path answers.
            return None
        if _STATUS_RE.search(utterance) or _HOWAREYOU_RE.search(utterance):
            return Answer(self._status(facts), "status")
        if _TIME_RE.search(utterance):
            return Answer(self._time(), "time")
        if _GREETING_RE.search(utterance):
            return Answer(f"Hello. I am {self.robot_name}.", "greeting")
        if _QUESTION_RE.search(utterance) and not _MOTION_RE.search(utterance):
            if facts.get("agent_available"):
                # A language model is wired and can take any question, so a canned
                # "I did not catch that" here would pre-empt the one component that
                # can answer it. Hand the turn over instead.
                return None
            # Something was asked, the recogniser just mangled it past matching.
            # Silence reads as a broken robot, so name the questions it does own.
            # Movement words are excluded: those belong to the planner, not here.
            return Answer(self._not_sure(), "not_sure")
        return None

    # -- snapshot --------------------------------------------------------- #

    def _facts(self) -> Mapping[str, Any]:
        """Read the snapshot defensively: an answer is never worth an exception."""
        try:
            data = self.facts()
        except Exception:  # noqa: BLE001 - degraded speech beats silence
            return {}
        return data if isinstance(data, Mapping) else {}

    @staticmethod
    def _can_look(facts: Mapping[str, Any]) -> bool:
        """True when handing this utterance over would actually produce a look.

        Both the vision model and the deterministic ONNX tiers live behind the AI
        agent, so an agent that is not running means a hand-over would end in
        silence. On this 4 GB board the vision model is deliberately switched off
        to keep ~1.3 GB free while the detector sits loaded and answers in under a
        second, so a gate that looked only at `vision_available` declared the robot
        blind in front of a live camera.
        """
        if not facts.get("agent_available"):
            return False
        return bool(facts.get("vision_available") or facts.get("detector_loaded"))

    @staticmethod
    def _stale(facts: Mapping[str, Any], age_key: str) -> str:
        """A sentence saying the reading behind this answer is out of date.

        Cached telemetry is not a measurement of now. "Battery is 8.10 volts"
        spoken from a reading taken before the pack was unplugged is true of a
        moment that has passed, which is the fabrication this guards: not a made
        up number, but a real number presented as current when it is not. An
        absent age (nothing sampled yet) adds no claim either way.
        """
        age = facts.get(age_key)
        bound = facts.get("telemetry_max_age_s")
        if not isinstance(age, (int, float)) or not isinstance(bound, (int, float)):
            return ""
        if age <= bound:
            return ""
        return f"That reading is {int(round(age))} seconds old, so it may not be current."

    # -- replies ---------------------------------------------------------- #

    def _identity(self) -> str:
        if self.vendor:
            return f"I am {self.robot_name}, a robot built by {self.vendor}."
        return f"I am {self.robot_name}."

    def _motion_refusal(self, absent: bool = False) -> str:
        if absent:
            # Not "waiting to be armed" - there is no controller in this process,
            # and an operator who plugs one in will restart the robot, not this
            # answer. The runtime's own command guard says the same sentence, so
            # a request that slips past this regex is still refused identically.
            return MOTION_DISABLED_SPEECH
        return (
            "I am not ready to move right now. My wheels have not passed their "
            "bench check, so I will stay where I am."
        )

    def _not_sure(self) -> str:
        return (
            "I did not catch that. Ask me my name, what I can do, my battery, "
            "my sensors, my camera, my status, or the time."
        )

    def _capabilities(self, facts: Mapping[str, Any]) -> str:
        heard = bool((facts.get("audio") or {}).get("mic_ok"))
        seeing = bool((facts.get("camera") or {}).get("frame_ok"))
        first = (
            "I can hear you"
            if heard else "My microphone has no sound for me right now"
        )
        second = (
            "my camera is giving me live frames" if seeing
            else "my camera has no frame for me right now"
        )
        return (
            f"{first}, and {second}. I can answer questions about my own health. "
            f"{self._drive_sentence(facts)}"
        )

    def _drive_sentence(self, facts: Mapping[str, Any] | None = None) -> str:
        if (facts or {}).get("motion_available") is False:
            return ("I am in vision-only mode, so I have no drive system and "
                    "cannot move.")
        if self.motion_ready:
            return "My drive system is armed and I can move when asked."
        return "I am not ready to drive yet, so I will refuse movement requests."

    def _battery(self, facts: Mapping[str, Any]) -> str:
        mv = facts.get("battery_mv")
        # A couple of millivolts is the sense line sitting at ground with the
        # pack switched off, not a flat battery: every chemistry this robot can
        # run on sits well above 3 volts. Saying "0.00 volts" would present a
        # disconnected sensor as a measurement.
        if not isinstance(mv, (int, float)) or mv < _MIN_PLAUSIBLE_BATTERY_MV:
            return "My battery sensor has no reading right now."
        volts = f"{mv / 1000.0:.2f} volts"
        if facts.get("simulated"):
            # Truthfulness: a simulated pack is spoken as a simulated pack.
            said = f"Battery is {volts}, but that reading is simulated."
        else:
            said = f"Battery is {volts}."
        return _say(said, self._stale(facts, "battery_age_s"))

    def _sensors(self, facts: Mapping[str, Any]) -> str:
        if facts.get("sonar_probed") is False:
            return "I have not taken a distance reading yet."
        clearances = facts.get("clearances_cm") or {}
        named = {
            "front_left": "front left",
            "front_center": "front centre",
            "front_right": "front right",
            "rear": "rear",
        }
        said = [
            f"{named[label]} is {int(round(clearances[label]))} centimetres"
            for label in SONAR_LABELS
            if isinstance(clearances.get(label), (int, float))
        ]
        if not said:
            return "None of my sonar sensors are answering, so I have no distance readings."
        joined = ", ".join(said[:-1])
        joined = f"{joined}, and {said[-1]}" if len(said) > 1 else said[-1]
        return _say(
            f"{len(said)} of my four sensors are reporting: {joined}.",
            self._stale(facts, "sonar_age_s"),
        )

    def _camera(self, facts: Mapping[str, Any]) -> str:
        camera = facts.get("camera") or {}
        if not camera.get("probed") or camera.get("frame_unknown"):
            # The slow probe has not reported yet. Claiming the camera is off
            # would be a guess, and in hardware mode `registry.vision` is None
            # by design, so "off" is exactly what a naive read used to say.
            return ("My camera has not been checked yet, so I cannot say whether "
                    "it is seeing anything.")
        if camera.get("frame_ok"):
            if "simulated" in str(camera.get("source") or ""):
                return ("My camera is only producing simulated frames, so there "
                        "is nothing real in front of me to describe.")
            if facts.get("detector_loaded"):
                # The fast tiers answer from the live frame without any language
                # model, so "I cannot tell you what is in it" would be false.
                return ("My camera is giving me a live frame and my object "
                        "detector is running, so ask me what is in front of me, "
                        "whether a person is there, how many fingers are up, or "
                        "what colour something is.")
            return (
                "My camera is giving me a live frame right now, but the model "
                "that would describe the picture is switched off on this robot, "
                "so I cannot tell you what is in it."
            )
        error = str(camera.get("error") or "")
        return ("My camera is not giving me a frame right now"
                + (f" ({error})" if error else "")
                + ", so I cannot see anything.")

    def _status(self, facts: Mapping[str, Any]) -> str:
        parts = [f"I am {facts.get('lifecycle_state') or 'unknown'}."]
        if facts.get("motion_available") is False:
            # Vision-only mode has no gate, no link and no battery sense line.
            # Reporting a disarmed gate or a missing battery reading would
            # describe hardware that was never installed here. One sentence
            # carries the whole verdict; the drive line below would only repeat
            # it, and a robot that stammers about its own state reads as broken.
            parts.append("My controller is not connected, so there is no safety "
                         "gate and no drive system in this build.")
            return " ".join(parts)
        gate = facts.get("gate_state")
        if gate:
            parts.append(f"My safety gate is {gate}.")
        mv = facts.get("battery_mv")
        if isinstance(mv, (int, float)) and mv > 0:
            parts.append(_say(f"Battery is {mv / 1000.0:.2f} volts.",
                              self._stale(facts, "battery_age_s")))
        else:
            parts.append("I have no battery reading.")
        front = facts.get("front_clearance_cm")
        if isinstance(front, (int, float)):
            parts.append(_say(
                f"The nearest thing in front of me is {int(round(front))} centimetres.",
                self._stale(facts, "sonar_age_s"),
            ))
        else:
            parts.append("My front sensors are not reporting.")
        parts.append(self._drive_sentence())
        return " ".join(parts)

    def _time(self) -> str:
        now = self.clock()
        return f"My clock says it is {now:%H:%M} on {now:%A the %d of %B}."


__all__ = ["Answer", "MOTION_DISABLED_SPEECH", "SONAR_LABELS", "SpokenAnswerer",
           "looks_like_question"]
