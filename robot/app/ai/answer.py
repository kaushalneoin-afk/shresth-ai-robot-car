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

Rule order matters: the patrol-status rule is tested before the movement guard
(asking about a patrol is not asking for one), and the status and greeting rules
are tested before motion, so "how is it going" is answered as small talk while
"go forward" is refused.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.hardware.base import SONAR_NO_TARGET_CM
from app.voice import REPEAT_REQUEST_SPEECH

SONAR_LABELS = ("front_left", "front_center", "front_right", "rear")

# The spoken refusal for a robot with no drive system at all. The runtime's
# command guard speaks this too (see `RobotRuntime.submit`), because the regex
# below is a fuzzy classifier and a slightly-misheard utterance must not be the
# thing that decides whether the robot claims it can drive.
MOTION_DISABLED_SPEECH = (
    "मैं केवल देखने वाले मोड में हूँ: मेरा कंट्रोलर जुड़ा नहीं है, इसलिए मेरे "
    "पास चलने के लिए पहिये नहीं हैं।"
)

# The spoken refusal while the operator has declared the drive system not
# ready (`motion_ready: false`). Distinct from the no-controller sentence: the
# hardware is there, but a bench check has not been signed off, and the gate is
# deliberately disarmed until it is.
MOTION_NOT_READY_SPEECH = (
    "मैं अभी चलने के लिए तैयार नहीं हूँ। मेरे पहियों की बेंच जाँच पूरी नहीं "
    "हुई है, इसलिए मैं जहाँ हूँ वहीं रुका रहूँगा।"
)

# Below this, a "battery" reading is a sensor that is not connected to a pack,
# not a battery that is nearly empty.
_MIN_PLAUSIBLE_BATTERY_MV = 3000

_WEEKDAYS_HI = ("सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार",
               "शनिवार", "रविवार")
_MONTHS_HI = ("जनवरी", "फरवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई",
              "अगस्त", "सितंबर", "अक्तूबर", "नवंबर", "दिसंबर")


def _hi(*stems: str) -> re.Pattern[str]:
    """A Devanagari keyword matcher: the stem must start a word, its ending is free.

    `\\b` is used on the left only. A matra or an anusvara is not a word character
    to Python, so a trailing `\\b` would never match में - while the left boundary is
    the one that keeps चल from firing inside संचालन, and that one holds. Hindi inflects
    by suffix, so stem-plus-endings is the shape a spoken keyword actually arrives in.
    """
    return re.compile("|".join(rf"\b{stem}" for stem in stems))


# Utterances that ask for movement, in any of the words an operator actually
# uses. Deliberately does NOT include bare "go" (it appears in "how's it
# going"), which is why "are you going to move" still matches on "move", nor its
# Hindi kin जा/आओ, which live in ordinary conversation; the unambiguous stems and
# the full phrases are what carry a Hindi movement order.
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
# Retune against real transcripts when the Hindi recogniser goes live: these are
# the stems and phrases a Hindi speaker uses for the eight authorised direction
# words, written from the language rather than measured from the bench. Bare चल is
# deliberately absent in its progressive form - "क्या चल रहा है" is "what's going on",
# the same trap that keeps English `go` out of the list above - so only the
# imperative and infinitive shapes and the verb-plus-direction phrases ask for motion.
_MOTION_HI = _hi(
    "चलो", "चलिये", "चलिया", "चलना", "चल द", "चलू", "ड्राइव", "टर्न", "स्टियर",
    "घूम", "मुड़", "बढ़", "हट", "पेट्रोल", "फॉलो", "फ़ॉलो", "वेपॉइंट", "वे पॉइंट",
    "डॉक", "नेविगेट", "आगे जा", "आगे बढ़", "पीछे जा", "पीछे हट", "सामने जा",
    "यहाँ आ",
)
_IDENTITY_RE = re.compile(
    r"\b(who are you|your name|what are you|name|about yourself|introduce "
    r"yourself|tell me about you|tell me about your self)\b",
    re.I,
)
_IDENTITY_HI = _hi("कौन", "नाम", "परिचय")
_CAPABILITY_RE = re.compile(
    r"\b(what can you do|what can you|can you do|your abilities|what do you do|"
    r"capabilities|help me)\b",
    re.I,
)
_CAPABILITY_HI = _hi("काबिलियत", "क्षमता", "योग्यता", "क्या कर", "कर सक",
                     "सकते हो", "सहायता", "मदद", "उपयोगी", "क्या काम")
# The courtesy set is deliberately wide in English: the operator's plan is to speak
# these few asks in English and hear a fixed Hindi answer in a hundredth of a
# second, and every one of them that misses becomes a 9-27 s model call instead.
_GREETING_RE = re.compile(r"\b(hello|hello there|hey|hi|high|hii|hai)\b", re.I)
_GREETING_HI = _hi("नमस्ते", "नमस्कार", "प्रणाम", "हैलो", "हाय", "गुड मॉर्निंग",
                   "गुड इवनिंग")
_HOWAREYOU_RE = re.compile(
    r"\b(how are you|how'?s it going|how do you feel|are you ok|are you okay"
    r"|what'?s up|what up|was up|wassup|sup|how are things|how you doing"
    r"|kaise ho|kaisa hai)\b", re.I
)
_HOWAREYOU_HI = _hi("कैसे हो", "कैसा है", "कैसे हैं", "क्या हाल", "कैसी बात",
                    "ठीक ठीक", "अच्छे हो", "अच्छा है ना")
_STATUS_RE = re.compile(r"\b(status|health|report|self[- ]?check|diagnostic)\b", re.I)
_STATUS_HI = _hi("स्थिति", "स्टेटस", "सेहत", "स्वास्थ्य", "रिपोर्ट", "जाँच",
                 "निदान", "हालत")
# Asking about a patrol is not asking for one. `patrol` sits in `_MOTION_RE`
# above, so without this a status question is answered with the movement refusal
# - which is at least honest, but not the answer. The leading lookahead is what
# keeps an order ("start a patrol and tell me its status") falling through to the
# planner instead of being swallowed here.
_PATROL_STATUS_RE = re.compile(
    r"^(?!.*\b(?:start|begin|resume|initiate|go)\b)"
    r"(?:\b(?:what|whats|what's|how|is|are|does|did|tell|report|status|state|progress)\b"
    r"[^?.;!]{0,32}\b(?:patrol|sweep|mission)\b"
    r"|\b(?:patrol|sweep|mission)\b[^?.;!]{0,32}\b"
    r"(?:status|state|progress|running|going|doing|happening|complete|completed)\b)",
    re.I,
)
_PATROL_STATUS_HI = re.compile(
    r"^(?!.*(शुरू|चालू|आरंभ|आरम्भ|करने|कर द|चला द|सेट|बनान|नई|नयी))"
    r"(?:(पेट्रोल|स्वीप|मिशन|मार्ग|गश्त).{0,40}"
    r"(स्थिति|हालत|चल रहा|चली|रुका|रुकी|पूरा|पूरी|क्या हुआ|हो रहा|प्रगति|बता)"
    r"|(क्या|कैसी|कैसा|कितनी|कितना|कौन).{0,40}(पेट्रोल|स्वीप|मिशन|गश्त))",
    re.I,
)
_BATTERY_RE = re.compile(r"\b(battery|charge|charged|power|voltage)\b", re.I)
_BATTERY_HI = _hi("बैटरी", "चार्ज", "पावर", "वोल्ट", "बिजली")
_SENSOR_RE = re.compile(
    r"\b(sensor|sensors|sonar|ultrasonic|obstacle|distance|clearance|how far|"
    r"in front of you|anything in front|what is in front|behind you)\b",
    re.I,
)
_SENSOR_HI = _hi("सेंसर", "सोनार", "अल्ट्रासोनिक", "अवरोध", "रुकावट", "दूरी",
                 "फासला", "फ़ासला", "गैप", "सामने", "पीछे", "आगे", "कितनी दूर",
                 "कितना दूर")
# Asks for a description of what is there, rather than a distance to it. Only
# `what`/`which`/`who` qualify: "how far is the obstacle in front of you" stays a
# sonar question even with a camera live.
_DESCRIBE_FRONT_RE = re.compile(
    r"\b(what|which|who)\b[^?.]{0,40}\b(front|behind)\b", re.I
)
# Hindi puts the question word last as often as first - "मेरे सामने क्या है" is the same
# ask as "what is in front of me" - so both orders count, while the English matcher
# above keeps only the one English uses.
_DESCRIBE_FRONT_HI = re.compile(
    r"(?:क्या|कौन|कैसा|कैसी|कितना|कितनी|कुछ|खाली)[^?.]{0,40}"
    r"(?:सामने|आगे|पीछे|ऊपर|नीचे)"
    r"|(?:सामने|आगे|पीछे|ऊपर|नीचे)[^?.]{0,20}(?:क्या|कौन|कैसा|कितना|है)",
    re.I,
)
# Anything that can only be answered by looking. When a vision model is wired up
# these questions are handed to it (return None); when it is not, the honest
# answer is that the robot cannot describe a picture.
_CAMERA_RE = re.compile(
    r"\b(camera|picture|photo|see|seeing|look|looking|watch|describe|finger|fingers"
    r"|hand|holding|thumb|gesture|colour|color|scene)\b",
    re.I,
)
_CAMERA_HI = _hi("कैमरा", "तस्वीर", "फोटो", "देख", "दिख", "नजर", "नज़र", "उँगली",
                 "ऊँगली", "अंगुली", "उंगली", "हाथ", "अंगूठा", "इशारा", "रंग",
                 "रंगत", "मंजर", "मंज़र", "सीन", "पकड़")
_TIME_RE = re.compile(r"\b(time|date|day is it|today)\b", re.I)
_TIME_HI = _hi("समय", "वक्त", "वक़्त", "तारीख", "कितने बजे", "आज",
               "कौन सा दिन", "कौनसा दिन")
_THANKS_RE = re.compile(r"\b(thank you|thanks)\b", re.I)
_THANKS_HI = _hi("धन्यवाद", "शुक्रिया", "थैंक", "आभार")
# Measured on the bench 2026-10-13: the small Vosk model turns a clear spoken
# question into a sentence that keeps only fragments ("one week ago and eyes
# more pseudonym what can you" for "what can you do"). A single strong keyword
# therefore has to be enough, and `not sure` below has to catch the rest.
_QUESTION_RE = re.compile(
    r"\b(what|who|why|how|when|where|can you|could you|do you|are you|tell me)\b",
    re.I,
)
# क्या alone marks a Hindi question the way `what` does an English one, and the
# small model butchers it the same way, so a single strong word has to be enough
# here too.
_QUESTION_HI = _hi("क्या", "कौन", "क्यों", "कैसे", "कैसा", "कब", "कहाँ", "कहां",
                   "कितना", "कितनी", "कितने", "बताओ", "बताइए", "बताना", "कौनसा",
                   "कौन सी", "कौन से", "होगा", "है क्या")


def _asked(text: str, *patterns: re.Pattern[str]) -> bool:
    """Did this utterance ask about the topic behind any of its keyword sets?

    Every topic answers in two languages on purpose. The operator's language is
    Hindi and the recogniser still on this board is English, so a matcher that
    knew only one of the two would go silent on the day the other is swapped in -
    and silence here is not a missed courtesy but a telemetry answer handed to the
    language model, which is exactly the thing this module exists to prevent.
    """
    return any(pattern.search(text) for pattern in patterns)


def looks_like_question(text: str) -> bool:
    """True when an utterance is phrased as a question, however mangled.

    Used by the caller to decide whether a failed handover is worth speaking:
    a question the robot was asked out loud must not end in silence.
    """
    return _asked(text or "", _QUESTION_RE, _QUESTION_HI)



@dataclass(frozen=True)
class Answer:
    """One speakable reply and the topic it answers."""

    text: str
    topic: str


def _say(*parts: str) -> str:
    """Join spoken clauses, dropping the ones that had nothing to say."""
    return " ".join(part for part in parts if part)


# The runtime's own words for its state, spoken. Anything not listed says its raw
# value: this table may translate a state, it may never rename one into a state the
# robot is not in, so an unknown value stays exactly as the machine wrote it and the
# Latin fallback gives it its English sounds.
_STATE_HI = {
    "booting": "बूट होने की प्रक्रिया में",
    "initializing": "शुरू होने की प्रक्रिया में",
    "safety_check": "सुरक्षा जाँच में",
    "hardware_check": "हार्डवेयर जाँच में",
    "system_ready": "सिस्टम स्तर पर तैयार",
    "ai_ready": "एआई स्तर पर तैयार",
    "full_ready": "पूरी तरह तैयार",
    "ready": "तैयार",
    "running": "चल रहा",
    "paused": "रुका हुआ",
    "estop": "ई-स्टॉप पर अटका",
    "fault": "खराबी में",
    "shutdown": "बंद होने की प्रक्रिया में",
    "unknown": "अज्ञात स्थिति में",
}
_GATE_HI = {"armed": "सक्रिय", "disarmed": "निष्क्रिय", "unknown": "अज्ञात"}


def say_state(value: Any) -> str:
    return _STATE_HI.get(str(value or "unknown"), str(value or "unknown"))


def say_gate(value: Any) -> str:
    return _GATE_HI.get(str(value or "unknown"), str(value or "unknown"))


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

        # A question about a patrol is answered before the movement guard below,
        # because "patrol" is one of the movement words: without this the robot
        # refuses to talk about a mission it was only asked about. An *order*
        # never reaches this branch (see `_PATROL_STATUS_RE`), so nothing here can
        # start or stop a mission - it only reads the state the caller put in the
        # snapshot, and speaks that.
        if _asked(utterance, _PATROL_STATUS_RE, _PATROL_STATUS_HI):
            return Answer(self._patrol_status(facts), "patrol_status")

        # Movement first when the drive system is declared not ready: it is the
        # one request that must never reach the planner today. In vision-only
        # mode there is no drive system to declare at all, and that is said as
        # itself rather than as a gate that could be armed.
        motion_absent = facts.get("motion_available") is False
        if ((motion_absent or not self.motion_ready)
                and _asked(utterance, _MOTION_RE, _MOTION_HI)):
            return Answer(self._motion_refusal(motion_absent), "motion_not_ready")

        if _asked(utterance, _IDENTITY_RE, _IDENTITY_HI):
            return Answer(self._identity(), "identity")
        if _asked(utterance, _CAPABILITY_RE, _CAPABILITY_HI):
            return Answer(self._capabilities(facts), "capabilities")
        if _asked(utterance, _THANKS_RE, _THANKS_HI) and len(utterance) < 40:
            return Answer("आपका स्वागत है।", "thanks")
        if _asked(utterance, _BATTERY_RE, _BATTERY_HI):
            return Answer(self._battery(facts), "battery")
        if _asked(utterance, _SENSOR_RE, _SENSOR_HI):
            if (_asked(utterance, _DESCRIBE_FRONT_RE, _DESCRIBE_FRONT_HI)
                    and self._can_look(facts)):
                # "What is in front of you?" asks for a description. The sonar can
                # only report the distance to the nearest echo, and on this bench
                # there is no sonar at all in vision-only mode - so a live camera
                # plus detector must answer, not the distance sentence. Measured on
                # the Pi 2026-10-16 through the vision-only service: the question
                # was answered "I have not taken a distance reading yet." while the
                # ONNX tier that had already loaded sat unused.
                return None
            return Answer(self._sensors(facts), "sensors")
        if _asked(utterance, _CAMERA_RE, _CAMERA_HI):
            if not self._can_look(facts):
                return Answer(self._camera(facts), "camera")
            # Something can actually look (a vision model or the fast tiers): the
            # caller's advisory path answers.
            return None
        if _asked(utterance, _STATUS_RE, _STATUS_HI):
            return Answer(self._status(facts), "status")
        # "How are you" is a pleasantry, not a telemetry request. Keep the reply
        # short and conversational: the operator reported 2026-11-23 that the old
        # reply read out a list of topics ("ask me my name, battery, sensors") and
        # sounded like a script instead of an answer.
        if _asked(utterance, _HOWAREYOU_RE, _HOWAREYOU_HI):
            return Answer("मैं बिल्कुल ठीक हूँ, धन्यवाद। आप कैसे हैं?",
                          "how_are_you")
        if _asked(utterance, _TIME_RE, _TIME_HI):
            return Answer(self._time(), "time")
        if _asked(utterance, _GREETING_RE, _GREETING_HI):
            return Answer(f"नमस्ते। मैं {self.robot_name} हूँ।", "greeting")
        if (_asked(utterance, _QUESTION_RE, _QUESTION_HI)
                and not _asked(utterance, _MOTION_RE, _MOTION_HI)):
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
        return (f"यह रीडिंग {int(round(age))} सेकंड पुरानी है, इसलिए यह अभी की "
                f"स्थिति न भी बता रही हो।")

    # -- replies ---------------------------------------------------------- #

    def _identity(self) -> str:
        if self.vendor:
            return (f"मैं {self.robot_name} हूँ, {self.vendor} द्वारा बनाया गया एक "
                    f"रोबोट।")
        return f"मैं {self.robot_name} हूँ।"

    def _motion_refusal(self, absent: bool = False) -> str:
        if absent:
            # Not "waiting to be armed" - there is no controller in this process,
            # and an operator who plugs one in will restart the robot, not this
            # answer. The runtime's own command guard says the same sentence, so
            # a request that slips past this regex is still refused identically.
            return MOTION_DISABLED_SPEECH
        return MOTION_NOT_READY_SPEECH

    def _not_sure(self) -> str:
        # The operator's own words, measured 2026-11-23: he asked for a repeat
        # request instead of a list of topics when the robot mishears him.
        return REPEAT_REQUEST_SPEECH

    def _capabilities(self, facts: Mapping[str, Any]) -> str:
        heard = bool((facts.get("audio") or {}).get("mic_ok"))
        seeing = bool((facts.get("camera") or {}).get("frame_ok"))
        first = (
            "मैं आपको सुन सकता हूँ"
            if heard else "मेरा माइक मुझे अभी कोई आवाज़ नहीं दे रहा"
        )
        second = (
            "मेरा कैमरा मुझे लाइव फ़्रेम दे रहा है" if seeing
            else "मेरे कैमरे से अभी कोई फ़्रेम नहीं आ रहा"
        )
        return (
            f"{first}, और {second}। मैं अपनी सेहत के बारे में सवालों के जवाब दे "
            f"सकता हूँ। {self._drive_sentence(facts)}"
        )

    def _drive_sentence(self, facts: Mapping[str, Any] | None = None) -> str:
        if (facts or {}).get("motion_available") is False:
            return ("मैं केवल देखने वाले मोड में हूँ, इसलिए मेरा कोई ड्राइव सिस्टम "
                    "नहीं है और मैं चल नहीं सकता।")
        if self.motion_ready:
            return "मेरा ड्राइव सिस्टम सक्रिय है और कहने पर मैं चल सकता हूँ।"
        return "मैं अभी चलने के लिए तैयार नहीं हूँ, इसलिए मैं चलने के अनुरोध ठुकरा दूँगा।"

    def _battery(self, facts: Mapping[str, Any]) -> str:
        mv = facts.get("battery_mv")
        # A couple of millivolts is the sense line sitting at ground with the
        # pack switched off, not a flat battery: every chemistry this robot can
        # run on sits well above 3 volts. Saying "0.00 volts" would present a
        # disconnected sensor as a measurement.
        if not isinstance(mv, (int, float)) or mv < _MIN_PLAUSIBLE_BATTERY_MV:
            return "मेरे बैटरी सेंसर के पास अभी कोई रीडिंग नहीं है।"
        volts = f"{mv / 1000.0:.2f} वोल्ट"
        if facts.get("simulated"):
            # Truthfulness: a simulated pack is spoken as a simulated pack.
            said = f"बैटरी {volts} है, लेकिन यह रीडिंग सिमुलेटेड है, असली नहीं।"
        else:
            said = f"बैटरी {volts} है।"
        return _say(said, self._stale(facts, "battery_age_s"))

    def _sensors(self, facts: Mapping[str, Any]) -> str:
        if facts.get("sonar_probed") is False:
            return "मैंने अभी तक कोई दूरी की रीडिंग नहीं ली है।"
        clearances = facts.get("clearances_cm") or {}
        # A beam that answers with the range ceiling has no target in front of it.
        # Saying "front centre 400 centimetres" would report a wall that is not
        # there, so these faces are spoken as the emptiness they measured.
        open_faces = set(facts.get("clearances_no_target") or ())
        named = {
            "front_left": "आगे बाईं ओर",
            "front_center": "आगे बीच में",
            "front_right": "आगे दाईं ओर",
            "rear": "पीछे",
        }
        said = [
            f"{named[label]} {int(round(clearances[label]))} सेंटीमीटर के भीतर कुछ नहीं"
            if label in open_faces else
            f"{named[label]} {int(round(clearances[label]))} सेंटीमीटर"
            for label in SONAR_LABELS
            if isinstance(clearances.get(label), (int, float))
        ]
        if not said:
            return ("मेरे कोई भी सोनार सेंसर जवाब नहीं दे रहे, इसलिए मेरे पास कोई "
                    "दूरी की रीडिंग नहीं है।")
        joined = ", ".join(said[:-1])
        joined = f"{joined}, और {said[-1]}" if len(said) > 1 else said[-1]
        return _say(
            f"मेरे चार में से {len(said)} सेंसर बता रहे हैं: {joined}।",
            self._stale(facts, "sonar_age_s"),
        )

    def _camera(self, facts: Mapping[str, Any]) -> str:
        camera = facts.get("camera") or {}
        if not camera.get("probed") or camera.get("frame_unknown"):
            # The slow probe has not reported yet. Claiming the camera is off
            # would be a guess, and in hardware mode `registry.vision` is None
            # by design, so "off" is exactly what a naive read used to say.
            return ("मेरे कैमरे की अभी जाँच नहीं हुई है, इसलिए मैं यह नहीं बता "
                    "सकता कि यह कुछ देख रहा है या नहीं।")
        if camera.get("frame_ok"):
            if "simulated" in str(camera.get("source") or ""):
                return ("मेरा कैमरा केवल सिमुलेटेड फ़्रेम बना रहा है, इसलिए मेरे "
                        "सामने बयान करने को कुछ असली नहीं है।")
            if facts.get("detector_loaded"):
                # The fast tiers answer from the live frame without any language
                # model, so "I cannot tell you what is in it" would be false.
                return ("मेरा कैमरा मुझे लाइव फ़्रेम दे रहा है और मेरा ऑब्जेक्ट "
                        "डिटेक्टर चल रहा है, इसलिए मुझसे पूछिए मेरे सामने क्या है, "
                        "कोई इंसान है या नहीं, कितनी उँगलियाँ ऊपर हैं, या किसी चीज़ "
                        "का रंग क्या है।")
            return (
                "मेरा कैमरा मुझे अभी लाइव फ़्रेम दे रहा है, लेकिन इस रोबोट पर तस्वीर "
                "का बयान करने वाला मॉडल बंद है, इसलिए मैं इसमें क्या है वह नहीं बता "
                "सकता।"
            )
        error = str(camera.get("error") or "")
        return ("मेरा कैमरा मुझे अभी फ़्रेम नहीं दे रहा"
                + (f" ({error})" if error else "")
                + ", इसलिए मैं कुछ भी नहीं देख सकता।")

    def _status(self, facts: Mapping[str, Any]) -> str:
        parts = [f"मैं {say_state(facts.get('lifecycle_state'))} हूँ।"]
        if facts.get("motion_available") is False:
            # Vision-only mode has no gate, no link and no battery sense line.
            # Reporting a disarmed gate or a missing battery reading would
            # describe hardware that was never installed here. One sentence
            # carries the whole verdict; the drive line below would only repeat
            # it, and a robot that stammers about its own state reads as broken.
            parts.append("मेरा कंट्रोलर जुड़ा नहीं है, इसलिए इस बिल्ड में न कोई "
                         "सेफ्टी गेट है न ड्राइव सिस्टम।")
            return " ".join(parts)
        gate = facts.get("gate_state")
        if gate:
            parts.append(f"मेरा सेफ्टी गेट {say_gate(gate)} है।")
        mv = facts.get("battery_mv")
        if isinstance(mv, (int, float)) and mv > 0:
            parts.append(_say(f"बैटरी {mv / 1000.0:.2f} वोल्ट है।",
                              self._stale(facts, "battery_age_s")))
        else:
            parts.append("मेरे पास कोई बैटरी रीडिंग नहीं है।")
        front = facts.get("front_clearance_cm")
        if isinstance(front, (int, float)) and front >= SONAR_NO_TARGET_CM:
            # Every front beam answered with the ceiling, so there is no nearest
            # thing to name - the way is open, which is not a wall 400 cm away.
            parts.append(_say(
                f"मेरे सामने {int(SONAR_NO_TARGET_CM)} सेंटीमीटर तक कुछ नहीं है; "
                "रास्ता खुला है।",
                self._stale(facts, "sonar_age_s"),
            ))
        elif isinstance(front, (int, float)):
            parts.append(_say(
                f"मेरे सामने सबसे नज़दीकी चीज़ {int(round(front))} सेंटीमीटर दूर है।",
                self._stale(facts, "sonar_age_s"),
            ))
        else:
            parts.append("मेरे सामने वाले सेंसर नहीं बता रहे।")
        parts.append(self._drive_sentence())
        return " ".join(parts)

    def _patrol_status(self, facts: Mapping[str, Any]) -> str:
        """Say what the mission log, the gate and one snapshot actually hold.

        Three rules this obeys:
          * a patrol is never reported as moving when this build cannot move, even
            when a record still says `running`;
          * an unreadable mission log is a software fault and is spoken as one -
            it is not a controller fault, and it is not a patrol quietly running;
          * no detection snapshot is spoken as no visual context, never as a
            clear route. Detections are context: they neither authorise nor veto
            movement, and the safety gate decides that on its own readings.
        """
        patrol = facts.get("patrol")
        patrol = patrol if isinstance(patrol, Mapping) else {}
        state = str(patrol.get("state") or "unknown")
        gate = str(patrol.get("gate_state") or facts.get("gate_state") or "")
        motion = patrol.get("motion_available")
        if motion is None:
            motion = facts.get("motion_available")

        if patrol.get("readable") is False:
            return ("मैं अभी अपना मिशन लॉग पढ़ नहीं सकता, इसलिए यह नहीं बता सकता कि "
                    "पेट्रोल चल रहा है या नहीं। यह मेरी सॉफ्टवेयर खराबी है, हार्डवेयर "
                    "की नहीं।")
        if motion is False:
            if state in ("pending", "running", "retried", "paused"):
                return (
                    f"मेरे लॉग में पेट्रोल {_patrol_phrase(state)} दर्ज है, लेकिन मैं "
                    f"केवल देखने वाले मोड में हूँ: मेरा कंट्रोलर जुड़ा नहीं है, इसलिए "
                    f"मेरे पास चलने के लिए पहिये नहीं हैं और कोई पेट्रोल नहीं चल रहा।"
                )
            return _say("कोई पेट्रोल नहीं चल रहा।", MOTION_DISABLED_SPEECH)

        parts = [self._patrol_state_sentence(state)]
        waypoints = patrol.get("waypoints")
        if isinstance(waypoints, (list, tuple)) and waypoints:
            parts.append(f"इसमें देखने के लिए {len(waypoints)} वेपॉइंट हैं।")
        retries = patrol.get("retries")
        if isinstance(retries, int) and retries:
            parts.append(f"इसमें {retries} बार दोबारा कोशिश की जा चुकी है।")
        if patrol.get("moving"):
            parts.append(f"मेरा सेफ्टी गेट {say_gate(gate or 'armed')} है, इसलिए यह "
                         f"चल सकता है।")
        else:
            refusal = str(patrol.get("refusal") or "")
            if refusal:
                parts.append(f"यह अभी चल नहीं सकता, क्योंकि {refusal}।")
            elif gate and gate != "armed":
                parts.append(f"मेरा सेफ्टी गेट {say_gate(gate)} है, इसलिए यह चल नहीं "
                             f"सकता।")
            else:
                parts.append("यह अभी नहीं चल रहा।")
        parts.append(self._patrol_context_sentence(patrol))
        return " ".join(parts)

    @staticmethod
    def _patrol_state_sentence(state: str) -> str:
        """The mission log's own word, in spoken form. Never a guess."""
        return {
            "none": "कोई पेट्रोल मिशन दर्ज नहीं है।",
            "pending": "पेट्रोल कतार में है और अभी शुरू नहीं हुआ है।",
            "running": "मेरे लॉग में पेट्रोल चलता हुआ दर्ज है।",
            "retried": "पेट्रोल दोबारा कोशिश में है।",
            "paused": "पेट्रोल रुका हुआ है।",
            "cancelled": "पेट्रोल रद्द कर दिया गया।",
            "ok": "पेट्रोल पूरा हो गया।",
            "failed": "पेट्रोल असफल रहा।",
        }.get(state, "मेरे पास बताने को कोई पेट्रोल स्थिति नहीं है।")

    def _time(self) -> str:
        now = self.clock()
        return (f"मेरी घड़ी के अनुसार अभी {now.hour} बजकर {now.minute} मिनट हैं, "
                f"{_WEEKDAYS_HI[now.weekday()]} {now.day} {_MONTHS_HI[now.month - 1]}।")

    @staticmethod
    def _patrol_context_sentence(patrol: Mapping[str, Any]) -> str:
        detections = patrol.get("detections")
        if not isinstance(detections, Mapping):
            return ("मेरे डिटेक्टर ने मुझे कोई स्नैपशॉट नहीं दिया, इसलिए मार्ग के लिए "
                    "मेरे पास कोई दृश्य संदर्भ नहीं है। इसका मतलब मार्ग खाली होना नहीं "
                    "है।")
        if detections.get("stale") is True:
            # An old look is its own fact. Saying "no snapshot" would hide the one
            # thing an operator needs to fix, and saying what it saw would speak a
            # picture of a bench that has since moved.
            age = detections.get("frame_age_ms")
            when = (f"{age} मिलीसेकंड पुराना" if isinstance(age, int) and age
                    else "इतना पुराना कि अभी की स्थिति नहीं कहा जा सकता")
            return (f"मेरी आखिरी नजर {when} है, इसलिए मार्ग के लिए मेरे पास अभी का "
                    f"कोई दृश्य संदर्भ नहीं है। इसका मतलब मार्ग खाली होना नहीं है।")
        if detections.get("known") is not True:
            return ("मेरे डिटेक्टर ने मुझे कोई स्नैपशॉट नहीं दिया, इसलिए मार्ग के लिए "
                    "मेरे पास कोई दृश्य संदर्भ नहीं है। इसका मतलब मार्ग खाली होना नहीं "
                    "है।")
        kind = ("सिमुलेटेड डिटेक्टर" if detections.get("simulated") else "डिटेक्टर")
        count = detections.get("count")
        if isinstance(count, int) and count > 0:
            return (f"मेरे आखिरी {kind} स्नैपशॉट में मेरे चारों ओर {count} चीज़ें "
                    f"दिखती हैं। यह केवल संदर्भ है: यह मार्ग न खाली करता है न रोकता है।")
        return (f"मेरे आखिरी {kind} स्नैपशॉट में पहचानी जाने लायक कुछ नहीं दिखता, "
                "जिसका मतलब मार्ग खाली होना नहीं है। डिटेक्शन कभी चलने की अनुमति "
                "नहीं देती न मना करती है; यह मेरा सेफ्टी गेट अपने ही रीडिंग से तय करता है।")


def _patrol_phrase(state: str) -> str:
    """The mission log's state word as a spoken phrase, raw when unknown."""
    return {
        "pending": "कतार में",
        "running": "चलता हुआ",
        "retried": "दोबारा कोशिश में",
        "paused": "रुका हुआ",
    }.get(state, state)


__all__ = ["Answer", "MOTION_DISABLED_SPEECH", "MOTION_NOT_READY_SPEECH",
           "SONAR_LABELS", "SpokenAnswerer", "looks_like_question"]
