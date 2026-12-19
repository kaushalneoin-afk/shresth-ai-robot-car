"""Deterministic spoken Q&A: answers only from live telemetry.

Three properties the voice demo depends on:

- every number the robot says comes from the snapshot it was handed, and a
  missing value is announced as missing rather than invented,
- while the operator has declared the drive system not ready, movement speech
  is refused - and, to keep that sentence honest, the safety gate is genuinely
  disarmed, so no command of any kind can put duty on the wire,
- the answerer claims only what it recognises. Anything else still falls
  through to the mission planner and the advisory model.

The last one matters most: an eager keyword matcher that swallowed "go to the
kitchen" would quietly disable driving on a robot that is allowed to drive.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from app.ai.answer import MOTION_DISABLED_SPEECH, SONAR_LABELS, Answer, SpokenAnswerer
from app.config.environment import EnvironmentConfig
from app.config.models import RobotConfig
from app.core.commands import CommandKind, RobotCommand
from app.core.modes import RobotMode
from app.hardware.base import SONAR_NO_TARGET_CM
from app.main import RobotRuntime
from app.safety.models import GateState

SNAPSHOT = {
    "lifecycle_state": "ready",
    "gate_state": "disarmed",
    "mode": "hardware-test",
    "simulated": False,
    "battery_mv": 7912,
    "front_clearance_cm": 48.0,
    "clearances_cm": {
        "front_left": 41.0, "front_center": 48.0,
        "front_right": None, "rear": None,
    },
    "camera": {"probed": True, "frame_ok": True, "frame_unknown": False,
               "source": "real", "error": ""},
    "audio": {"probed": True, "mic_ok": True},
    "sonar_probed": True,
    "vision_available": False,
}


def _answerer(snapshot=SNAPSHOT, **kwargs) -> SpokenAnswerer:
    return SpokenAnswerer(lambda: dict(snapshot),
                          robot_name="SHRESTH AI", vendor="NKSTECH", **kwargs)


class TestGroundedAnswers:
    def test_battery_comes_from_the_snapshot(self) -> None:
        answer = _answerer().answer("what is your battery level")
        assert answer is not None
        assert answer.text == "बैटरी 7.91 वोल्ट है।"

    def test_a_missing_battery_is_said_to_be_missing(self) -> None:
        # The honest alternative is not silence and definitely not a number.
        answer = _answerer({**SNAPSHOT, "battery_mv": None}).answer("battery")
        assert answer is not None
        assert "कोई रीडिंग नहीं" in answer.text
        assert "volt" not in answer.text

    def test_a_millivolt_reading_is_not_called_a_voltage(self) -> None:
        # Measured on the bench 2026-10-13: battery_mv=2 with the pack switched
        # off. Speaking that as "0.00 volts" would report a disconnected sensor
        # as a battery measurement.
        answer = _answerer({**SNAPSHOT, "battery_mv": 2}).answer("battery")
        assert answer is not None
        assert "कोई रीडिंग नहीं" in answer.text
        assert "volt" not in answer.text

    def test_a_simulated_pack_is_labelled_simulated(self) -> None:
        answer = _answerer({**SNAPSHOT, "simulated": True}).answer("battery")
        assert answer is not None
        assert "सिमुलेटेड" in answer.text

    def test_only_reporting_sensors_are_named(self) -> None:
        answer = _answerer().answer("what do your sensors say")
        assert answer is not None
        assert "मेरे चार में से 2 सेंसर" in answer.text
        assert "आगे दाईं ओर" not in answer.text

    def test_total_sensor_silence_is_reported_as_silence(self) -> None:
        blind = {**SNAPSHOT, "clearances_cm": {}, "front_clearance_cm": None}
        answer = _answerer(blind).answer("is anything in front of you")
        assert answer is not None
        assert "मेरे कोई भी सोनार सेंसर" in answer.text

    def test_an_empty_beam_is_spoken_as_an_empty_beam(self) -> None:
        """The bench bug of 2026-11-03: "400 cm" is a range ceiling, not a wall.

        A proven HC-SR04 aimed at nothing never echoes, and the array now hands
        back its own maximum range for that. Reading the number out as a distance
        would invent an object, so the sentence names the emptiness instead.
        """
        empty = {**SNAPSHOT, "front_clearance_cm": SONAR_NO_TARGET_CM}
        empty["clearances_cm"] = {label: SONAR_NO_TARGET_CM for label in SONAR_LABELS}
        empty["clearances_no_target"] = list(SONAR_LABELS)
        answer = _answerer(empty).answer("what do your sensors say")
        assert answer is not None
        assert answer.text.count("के भीतर कुछ नहीं") == 4
        assert "सेंटीमीटर दूर" not in answer.text

    def test_a_measured_target_is_still_spoken_as_a_distance(self) -> None:
        mixed = {**SNAPSHOT,
                 "clearances_cm": {"front_left": 41.0, "front_center": 48.0,
                                   "front_right": SONAR_NO_TARGET_CM, "rear": None},
                 "clearances_no_target": ["front_right"]}
        answer = _answerer(mixed).answer("what do your sensors say")
        assert answer is not None
        assert "आगे दाईं ओर 400 सेंटीमीटर के भीतर कुछ नहीं" in answer.text
        assert "आगे बीच में 48 सेंटीमीटर" in answer.text

    def test_the_status_line_calls_an_open_front_a_clear_way(self) -> None:
        """`front_clearance_cm` at the ceiling means nothing in front, and the
        status sentence may not claim a nearest object the sonar never saw."""
        empty = {**SNAPSHOT, "front_clearance_cm": SONAR_NO_TARGET_CM}
        answer = _answerer(empty).answer("status")
        assert answer is not None
        assert "रास्ता खुला है" in answer.text
        assert "सबसे नज़दीकी" not in answer.text

    def test_a_live_camera_admits_it_cannot_describe_the_picture(self) -> None:
        answer = _answerer().answer("shresth what do you see")
        assert answer is not None
        assert "लाइव फ़्रेम" in answer.text
        assert "मॉडल बंद है" in answer.text

    def test_an_unprobed_camera_is_not_called_switched_off(self) -> None:
        # The bug this guards was live on the Pi at 11:13: `registry.vision` is
        # None in hardware mode, so the old read told an audience the camera was
        # off while it was delivering real frames to the screen.
        unprobed = {**SNAPSHOT, "camera": {"probed": False}}
        answer = _answerer(unprobed).answer("what do you see")
        assert answer is not None
        assert "कैमरे की अभी जाँच नहीं हुई" in answer.text
        assert "मॉडल बंद है" not in answer.text

    def test_a_simulated_camera_frame_is_labelled_simulated(self) -> None:
        fake = {**SNAPSHOT, "camera": {"probed": True, "frame_ok": True,
                                       "frame_unknown": False,
                                       "source": "simulated", "error": ""}}
        answer = _answerer(fake).answer("what do you see")
        assert answer is not None
        assert "सिमुलेटेड फ़्रेम" in answer.text

    def test_a_live_vision_model_keeps_the_scene_question_for_the_agent(self) -> None:
        # `vision_available` is only ever true with a worker to take the turn
        # (app.main._voice_facts computes both from the same object), so the
        # hand-over is spelled out here rather than implied.
        facts = {**SNAPSHOT, "vision_available": True, "agent_available": True}
        assert _answerer(facts).answer("what do you see") is None

    def test_counting_fingers_is_a_looking_question(self) -> None:
        # The operator's demo ask. It carries no camera word at all, so the
        # recogniser used to answer it with the canned "ask me about my health".
        facts = {**SNAPSHOT, "vision_available": True, "agent_available": True}
        assert _answerer(facts).answer("how many fingers am I holding up") is None

    def test_a_finger_question_without_a_model_says_it_cannot_describe(self) -> None:
        answer = _answerer().answer("how many fingers am I holding up")
        assert answer is not None
        assert answer.topic == "camera"
        assert "मॉडल बंद है" in answer.text

    def test_an_unknown_question_goes_to_the_model_when_one_is_wired(self) -> None:
        # Without this the answerer's "I did not catch that" pre-empted every
        # open question, which is why the robot sounded limited.
        facts = {**SNAPSHOT, "agent_available": True}
        assert _answerer(facts).answer("why is the sky blue") is None

    def test_an_unknown_question_still_gets_spoken_when_no_model_exists(self) -> None:
        answer = _answerer().answer("why is the sky blue")
        assert answer is not None
        assert answer.topic == "not_sure"

    def test_a_camera_that_has_produced_no_frame_is_not_called_working(self) -> None:
        dead = {**SNAPSHOT, "camera": {"probed": True, "frame_ok": False,
                                       "frame_unknown": False, "source": "",
                                       "error": "libcamera: no devices matched"}}
        answer = _answerer(dead).answer("how is your camera")
        assert answer is not None
        assert "फ़्रेम नहीं दे रहा" in answer.text
        assert "no devices matched" in answer.text

    def test_status_uses_the_real_state_and_gate(self) -> None:
        answer = _answerer().answer("give me a status report")
        assert answer is not None
        assert "मैं तैयार हूँ।" in answer.text
        assert "सेफ्टी गेट निष्क्रिय है" in answer.text

    def test_the_clock_answer_is_the_robots_own_clock(self) -> None:
        answerer = _answerer(clock=lambda: datetime(2026, 10, 13, 9, 5))
        answer = answerer.answer("what time is it")
        assert answer is not None
        assert answer.text == "मेरी घड़ी के अनुसार अभी 9 बजकर 5 मिनट हैं, मंगलवार 13 अक्तूबर।"


class TestGarbledTranscripts:
    """The small recogniser keeps only fragments of a question - match anyway.

    Every transcript here is something Vosk actually printed on this bench on
    2026-10-13 while an operator asked a question clearly, from a metre away.
    """

    def test_a_question_surrounded_by_noise_still_reaches_its_topic(self) -> None:
        answer = _answerer().answer(
            "one week ago and eyes more pseudonym what can you")
        assert answer is not None
        assert answer.topic == "capabilities"

    def test_an_unrecognised_question_asks_the_operator_to_repeat(self) -> None:
        # Silence at a demo reads as a broken robot, and the operator asked for
        # one short repeat request instead of a list of topics (2026-11-23).
        answer = _answerer().answer("what is the traffic like")
        assert answer is not None
        assert answer.topic == "not_sure"
        assert "दोबारा और विस्तार" in answer.text

    def test_a_plain_statement_is_still_left_alone(self) -> None:
        # Room chatter that is not a question must not draw a reply.
        assert _answerer().answer("the cat sat on the table") is None

    def test_a_movement_question_never_becomes_not_sure(self) -> None:
        # "can you move" is a request for the planner (or the not-ready
        # refusal), never an invitation to list the topics it knows.
        answer = _answerer(motion_ready=False).answer("can you move forward")
        assert answer is not None
        assert answer.topic == "motion_not_ready"
        assert _answerer(motion_ready=True).answer("can you move forward") is None

    def test_a_bare_name_mention_introduces_the_robot(self) -> None:
        answer = _answerer().answer("good morning name")
        assert answer is not None
        assert answer.topic == "identity"

    def test_a_failing_snapshot_still_answers_honestly(self) -> None:
        def broken() -> dict:
            raise RuntimeError("serial link busy")

        answerer = SpokenAnswerer(broken, robot_name="SHRESTH AI")
        answer = answerer.answer("battery")
        assert answer is not None
        assert "कोई रीडिंग नहीं" in answer.text

    def test_recognised_topics_always_speak_something(self) -> None:
        for utterance in ("who are you", "battery", "status", "what can you do"):
            answer = _answerer().answer(utterance)
            assert isinstance(answer, Answer)
            assert answer.text.strip()


class TestMotionRefusal:
    def test_movement_is_refused_while_not_ready(self) -> None:
        answer = _answerer(motion_ready=False).answer("move forward")
        assert answer is not None
        assert answer.topic == "motion_not_ready"
        assert "अभी चलने के लिए तैयार नहीं" in answer.text

    @pytest.mark.parametrize("utterance", [
        "shresth drive away", "roll forward", "turn left", "spin around",
        "come here", "patrol the room", "follow me", "go to the dock",
        "back up", "are you going to move now",
    ])
    def test_the_guard_is_not_blind_to_how_people_ask_for_motion(self,
                                                                 utterance: str) -> None:
        # A refusal sentence nobody triggers is worse than no sentence at all.
        assert _answerer(motion_ready=False).answer(utterance) is not None

    def test_motion_falls_through_when_the_drive_system_is_ready(self) -> None:
        assert _answerer(motion_ready=True).answer("move forward") is None

    def test_small_talk_is_not_mistaken_for_a_movement_request(self) -> None:
        answer = _answerer(motion_ready=False).answer("how's it going")
        assert answer is not None
        assert answer.topic != "motion_not_ready"

    def test_capabilities_state_the_refusal_instead_of_hiding_it(self) -> None:
        answer = _answerer(motion_ready=False).answer("what can you do")
        assert answer is not None
        assert "अभी चलने के लिए तैयार नहीं" in answer.text

    def test_identity_is_answered_even_with_no_telemetry(self) -> None:
        answer = _answerer({}).answer("who are you")
        assert answer is not None
        assert answer.text == "मैं SHRESTH AI हूँ, NKSTECH द्वारा बनाया गया एक रोबोट।"


class TestVisionOnlySpeech:
    """What the robot says when the drive system does not exist at all.

    `motion_ready: false` means "hardware is here and unverified". Vision-only
    means "no controller was ever wired into this process", and an operator who
    hears the first sentence while standing in front of the second will go
    looking for a bench check that cannot possibly help.
    """

    VISION_ONLY = {
        **SNAPSHOT,
        "mode": "vision-only",
        "motion_available": False,
        "gate_state": "disarmed",
        "battery_mv": None,
        "front_clearance_cm": None,
        "clearances_cm": {},
        "sonar_probed": True,
        "detector_loaded": True,
    }

    def _answer(self, utterance: str, **overrides) -> Answer:
        facts = {**self.VISION_ONLY, **overrides}
        answer = _answerer(facts).answer(utterance)
        assert answer is not None, utterance
        return answer

    def test_movement_is_refused_as_an_absent_chassis(self) -> None:
        answer = self._answer("move forward")
        assert answer.topic == "motion_not_ready"
        assert "केवल देखने वाले मोड" in answer.text
        assert "बेंच जाँच" not in answer.text

    def test_status_does_not_invent_a_gate_or_a_battery(self) -> None:
        answer = self._answer("what is your status")
        assert "न कोई सेफ्टी गेट है न ड्राइव सिस्टम" in answer.text
        assert "निष्क्रिय" not in answer.text
        assert "volt" not in answer.text

    def test_capabilities_names_the_missing_half(self) -> None:
        answer = self._answer("what can you do")
        assert "कोई ड्राइव सिस्टम नहीं है और मैं चल नहीं सकता" in answer.text
        assert "सक्रिय है और कहने पर मैं चल सकता हूँ" not in answer.text

    def test_a_loaded_detector_is_announced_as_seeing(self) -> None:
        answer = self._answer("what do you see")
        assert "ऑब्जेक्ट डिटेक्टर चल रहा है" in answer.text
        assert "मॉडल बंद है" not in answer.text

    def test_no_detector_keeps_the_old_honest_sentence(self) -> None:
        answer = self._answer("what do you see", detector_loaded=False)
        assert "मॉडल बंद है" in answer.text

    def test_a_descriptive_front_question_goes_to_the_camera_not_the_sonar(
        self,
    ) -> None:
        """"What is in front of you?" is not a distance question.

        Measured through the vision-only service on the Pi 2026-10-16: this
        utterance matched the sonar pattern list first, so the robot said "I have
        not taken a distance reading yet" - true, and useless - while the ONNX
        detector that had just loaded on the same board sat unused. Returning None
        is what hands the turn to the path that can actually look.
        """
        answer = _answerer({**self.VISION_ONLY, "agent_available": True}).answer(
            "what is in front of you")
        assert answer is None

    def test_a_distance_question_stays_with_the_sonar(self) -> None:
        answer = self._answer("how far is the obstacle in front of you",
                              agent_available=True)
        assert answer.topic == "sensors"

    def test_no_agent_means_an_answer_not_silence(self) -> None:
        # Handing a turn over is only honest when something will take it. With no
        # agent running, nobody looks, so the deterministic sentence is spoken.
        answer = self._answer("what is in front of you")
        assert answer.topic == "sensors"

    @pytest.mark.parametrize("utterance", [
        "navigate to the dock", "approach the door", "head to the charger",
        "proceed to waypoint two", "turn left", "turn around", "drive forward",
        "roll ahead", "go to the kitchen", "follow me", "patrol the room",
        "spin around", "back up", "move it", "come here", "steer left",
        "shresth what object solid from top you navigate to w two",
    ])
    def test_every_way_an_operator_asks_for_movement_is_refused(
        self, utterance: str
    ) -> None:
        # This regex is the fast path, not the protection: the disabled mission
        # and navigation controllers refuse underneath it. What this pins is the
        # *speech* - that a movement request is answered with the one honest
        # sentence rather than a plan, a mission record, or a model improvising.
        answer = self._answer(utterance)
        assert answer.topic == "motion_not_ready"
        assert answer.text == MOTION_DISABLED_SPEECH

    @pytest.mark.parametrize("utterance", [
        "who are you", "what can you do", "how's it going", "what time is it",
        "thank you", "what is my battery level", "what is in front of you",
        "what colour is the object in your hand", "describe the scene",
        "how many fingers am I holding up", "can you hear me", "hello there",
        "what is your status",
    ])
    def test_what_the_mode_can_do_is_never_refused_as_motion(
        self, utterance: str
    ) -> None:
        # The other half of the requirement. A keyword matcher that swallowed
        # chat, telemetry questions and look-with-the-camera requests would have
        # "fixed" the motion hole by closing the mode's remaining capabilities.
        # `None` is a pass too: it means the turn still falls through to the
        # advisory model, which is how an open-ended question is answered.
        answer = _answerer({**self.VISION_ONLY, "agent_available": True}).answer(
            utterance)
        assert answer is None or answer.topic != "motion_not_ready", utterance

    def test_an_ambiguous_word_alone_is_not_a_movement_request(self) -> None:
        # "Approach" and "navigate" also live in ordinary sentences. They only
        # count as motion when they carry a destination, which is what an
        # operator says to a robot ("navigate to the door") and not what a
        # question about the world looks like.
        for utterance in ("what is approaching", "how do I navigate a maze"):
            answer = _answerer({**self.VISION_ONLY, "agent_available": True}).answer(
                utterance)
            assert answer is None or answer.topic != "motion_not_ready", utterance


class TestPatrolStatusSpeech:
    """What the robot says when asked about a patrol.

    A patrol status answer is the one place the robot claims something about its
    own mission, so it is held to three things:

    - it never reports a patrol as moving when motion is unavailable, even when a
      mission record still reads `running`;
    - it names the reason movement is refused in the layer that refused it, and a
      software fault is never dressed up as a hardware one;
    - a missing detection snapshot is missing, not clear. Detections are context:
      they neither authorise nor veto movement, and an unknown clearance still
      refuses at the gate below this module.
    """

    IDLE_PATROL = {
        "state": "none", "readable": True, "moving": False, "armed": False,
        "motion_available": False, "gate_state": "disarmed",
        "refusal": "this build has no drive system",
        "detections": None, "waypoints": [], "mission_id": None, "retries": None,
        "engine_state": None, "record_says_moving": False,
    }

    def _facts(self, **patrol_overrides) -> dict:
        patrol = {**self.IDLE_PATROL, **patrol_overrides}
        return {
            **TestVisionOnlySpeech.VISION_ONLY,
            "lifecycle_state": "ready",
            "patrol": patrol,
        }

    def _answer(self, utterance: str = "what is your patrol status",
                **patrol_overrides) -> Answer:
        answer = _answerer(self._facts(**patrol_overrides)).answer(utterance)
        assert answer is not None, utterance
        return answer

    def _answer_with_a_chassis(self, **patrol_overrides) -> Answer:
        """The same question on a robot that has drive hardware to refuse with.

        Vision-only answers a patrol question with one short verdict, because
        there is nothing else to say about movement. These cases need the longer
        answer, the one that carries the route context, so they run against the
        hardware snapshot where the gate has a state worth reporting.
        """
        patrol = {**self.IDLE_PATROL, "motion_available": True,
                  "refusal": "the safety gate is disarmed", **patrol_overrides}
        facts = {**SNAPSHOT, "patrol": patrol}
        answer = _answerer(facts).answer("what is your patrol status")
        assert answer is not None
        return answer

    def test_a_status_question_is_answered_not_refused_as_motion(self) -> None:
        # "patrol" is a movement word, so without its own rule this utterance got
        # the movement refusal: true, and not the answer that was asked for.
        answer = self._answer()
        assert answer.topic == "patrol_status"
        assert "कोई पेट्रोल नहीं चल रहा।" in answer.text

    def test_vision_only_says_the_mode_out_loud(self) -> None:
        answer = self._answer()
        assert answer.text.endswith(MOTION_DISABLED_SPEECH)
        assert "बेंच जाँच" not in answer.text
        assert "सेफ्टी गेट" not in answer.text

    def test_a_running_record_never_becomes_a_claim_of_movement(
        self,
    ) -> None:
        # The record is the planner's word; the wheels are a separate fact. In
        # this mode the second one is false, and the sentence has to say both.
        answer = self._answer(state="running", record_says_moving=True,
                              waypoints=["w1", "w2", "w3"])
        assert "लॉग में पेट्रोल चलता हुआ दर्ज" in answer.text
        assert "कोई पेट्रोल नहीं चल रहा" in answer.text
        assert "चलने के लिए पहिये नहीं" in answer.text
        assert "चल सकता है" not in answer.text
        assert answer.text != MOTION_DISABLED_SPEECH

    def test_an_unreadable_mission_log_is_a_software_fault(self) -> None:
        answer = self._answer(readable=False, state="unknown")
        assert "अपना मिशन लॉग पढ़ नहीं सकता" in answer.text
        assert "हार्डवेयर की नहीं" in answer.text
        assert "केवल देखने वाले मोड" not in answer.text

    def test_a_disarmed_gate_is_named_as_the_refusal(self) -> None:
        facts = {
            **SNAPSHOT,
            "patrol": {**self.IDLE_PATROL, "state": "running",
                       "record_says_moving": True, "motion_available": True,
                       "gate_state": "disarmed", "armed": False,
                       "refusal": "the safety gate is disarmed",
                       "waypoints": ["w1", "w2", "w3"]},
        }
        answer = _answerer(facts).answer("what is your patrol status")
        assert answer is not None
        assert answer.topic == "patrol_status"
        assert "the safety gate is disarmed" in answer.text
        assert "चल सकता है" not in answer.text

    def test_an_armed_running_patrol_is_the_only_moving_answer(self) -> None:
        answer = self._answer(state="running", record_says_moving=True,
                              motion_available=True, gate_state="armed",
                              armed=True, moving=True,
                              refusal="", waypoints=["w1", "w2", "w3"])
        assert "इसमें देखने के लिए 3 वेपॉइंट हैं।" in answer.text
        assert "सेफ्टी गेट सक्रिय है, इसलिए यह चल सकता" in answer.text

    def test_no_detection_snapshot_is_never_read_as_a_clear_route(self) -> None:
        # The exact failure this pins: `None` from the snapshot is "I have no
        # visual context", and must not become "nothing is in front of me".
        answer = self._answer_with_a_chassis(detections=None)
        assert "कोई दृश्य संदर्भ नहीं" in answer.text
        assert "मार्ग खाली होना नहीं" in answer.text
        assert "मार्ग खाली है" not in answer.text
        assert "कोई अवरोध नहीं" not in answer.text

    def test_an_empty_snapshot_is_still_not_a_clear_route(self) -> None:
        answer = self._answer_with_a_chassis(
            detections={"known": True, "count": 0, "labels": [],
                        "simulated": False})
        assert "पहचानी जाने लायक कुछ नहीं दिखता" in answer.text
        assert "मार्ग खाली होना नहीं" in answer.text
        assert "चलने की अनुमति" in answer.text

    def test_a_snapshot_with_objects_is_spoken_as_context_only(self) -> None:
        answer = self._answer_with_a_chassis(
            detections={"known": True, "count": 2, "labels": ["cup", "person"],
                        "simulated": False})
        assert "चारों ओर 2 चीज़ें दिखती हैं" in answer.text
        assert "यह मार्ग न खाली करता है न रोकता है" in answer.text

    def test_a_simulated_snapshot_is_labelled_simulated(self) -> None:
        answer = self._answer_with_a_chassis(
            detections={"known": True, "count": 1, "labels": ["cup"],
                        "simulated": True})
        assert "सिमुलेटेड डिटेक्टर" in answer.text

    def test_a_stale_snapshot_is_spoken_as_old_not_as_nothing_seen(self) -> None:
        # An old look is its own fact. Saying "no snapshot" hides the one thing to
        # fix, and saying what it saw speaks a bench that has since moved.
        answer = self._answer_with_a_chassis(
            detections={"known": False, "stale": True, "frame_age_ms": 5000,
                        "count": 2, "labels": ["cup", "person"], "simulated": False})
        assert "आखिरी नजर 5000 मिलीसेकंड पुराना" in answer.text
        assert "अभी का कोई दृश्य संदर्भ नहीं" in answer.text
        assert "मार्ग खाली होना नहीं" in answer.text
        # Neither "there is no snapshot" nor what the stale frame contained.
        assert "कोई स्नैपशॉट नहीं" not in answer.text
        assert "cup" not in answer.text
        assert "shows" not in answer.text

    def test_a_stale_snapshot_without_an_age_still_refuses_the_route(self) -> None:
        answer = self._answer_with_a_chassis(
            detections={"known": False, "stale": True, "count": 1,
                        "labels": ["cup"], "simulated": False})
        assert "इतना पुराना कि अभी की स्थिति नहीं कहा जा सकता" in answer.text
        assert "अभी का कोई दृश्य संदर्भ नहीं" in answer.text
        assert "cup" not in answer.text

    def test_an_order_to_patrol_is_still_refused_as_motion(self) -> None:
        # The status branch must not have swallowed the command it describes.
        answer = _answerer(self._facts()).answer("start patrol")
        assert answer is not None
        assert answer.topic == "motion_not_ready"
        assert answer.text == MOTION_DISABLED_SPEECH

    @pytest.mark.parametrize("utterance", [
        "what is your patrol status", "is the patrol running",
        "what is the mission status",
    ])
    def test_every_way_of_asking_about_a_patrol_gets_a_spoken_answer(
        self, utterance: str
    ) -> None:
        answer = _answerer(self._facts()).answer(utterance)
        assert answer is not None, utterance
        assert answer.topic == "patrol_status", utterance
        assert answer.text.strip()

    def test_an_unknown_clearance_still_refuses_below_the_speech(self) -> None:
        # The sentence above is not the protection. With an ARMED gate and a
        # patrol that would otherwise look fine, an unknown front clearance is
        # still a refusal: no mission answer, plan or snapshot can talk the gate
        # into treating unknown as clear.
        from app.config.models import RobotConfig
        from app.safety.gate import SafetyGate
        from app.safety.models import MotorCommand, SafetyContext

        gate = SafetyGate(RobotConfig())
        gate.arm()
        decision = gate.filter(MotorCommand(40, 40, source="patrol"),
                               SafetyContext(front_clearance_cm=None,
                                             rear_clearance_cm=100.0))
        assert decision.approved is False
        assert "unknown" in decision.reason


class TestRuntimeWiring:
    """`motion_ready: false` must disarm the gate, not just rephrase a plan."""

    @pytest.fixture
    def runtime(self, tmp_path: Path) -> RobotRuntime:
        env = EnvironmentConfig(state_dir=tmp_path / "state")
        runtime = RobotRuntime(env=env, mode=RobotMode.SIMULATION)
        runtime.config.motion_ready = False
        runtime.start()
        yield runtime
        runtime.shutdown(clean=True, reason="test teardown")

    def test_the_gate_is_left_disarmed_at_boot(self, runtime: RobotRuntime) -> None:
        assert runtime.registry.motors.gate_state() is GateState.DISARMED

    def test_no_command_can_move_a_disarmed_chassis(self, runtime: RobotRuntime) -> None:
        result = runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"linear_mps": 0.2}))
        assert not result.ok
        assert "disarmed" in result.detail

    def test_the_answerer_refuses_motion_with_the_same_config(self,
                                                             runtime: RobotRuntime) -> None:
        answer = runtime.answerer.answer("move forward")
        assert answer is not None
        assert answer.topic == "motion_not_ready"

    def test_voice_facts_are_built_from_cache_not_a_fresh_poll(self,
                                                              runtime: RobotRuntime) -> None:
        runtime.health.sample()
        facts = runtime._voice_facts()
        assert facts["gate_state"] == GateState.DISARMED.value
        assert facts["battery_mv"]
        assert facts["lifecycle_state"] == "ready"
        assert set(facts["clearances_cm"]) == {
            "front_left", "front_center", "front_right", "rear"}

    def test_a_question_is_spoken_without_reaching_the_planner(
        self, runtime: RobotRuntime
    ) -> None:
        spoken: list[str] = []

        class _Service:
            reply = staticmethod(spoken.append)

        assert runtime._answer_voice_request(_Service(), "who are you") is True
        assert spoken == ["मैं SHRESTH AI हूँ, NKSTECH द्वारा बनाया गया एक रोबोट।"]
        # An utterance the answerer does not know is left for the planner.
        assert runtime._answer_voice_request(_Service(), "align the gyroscope") is False
        assert spoken == ["मैं SHRESTH AI हूँ, NKSTECH द्वारा बनाया गया एक रोबोट।"]


class TestRuntimePatrolWiring:
    """The three patrol utterances through the real command boundary.

    The speech is the fast path; the protection is here. A status question must
    not plan a mission, a mission stop must close the record it names, and the
    patrol facts the answerer speaks must come from in-process state so that
    asking a question costs the control loop nothing.
    """

    @pytest.fixture
    def runtime(self, tmp_path: Path) -> RobotRuntime:
        env = EnvironmentConfig(state_dir=tmp_path / "state")
        runtime = RobotRuntime(env=env, mode=RobotMode.SIMULATION)
        runtime.start()
        yield runtime
        runtime.shutdown(clean=True, reason="test teardown")

    def test_a_patrol_question_never_reaches_the_planner(
        self, runtime: RobotRuntime
    ) -> None:
        result = runtime.submit(command=RobotCommand(
            kind=CommandKind.MISSION, payload={"text": "what is your patrol status"}))
        assert result.ok
        assert "पेट्रोल" in result.detail
        assert runtime.registry.mission.records() == []
        assert result.plan["mission_status"]["state"] == "none"

    def test_the_answerer_and_the_command_path_say_the_same_thing(
        self, runtime: RobotRuntime
    ) -> None:
        result = runtime.submit(command=RobotCommand(
            kind=CommandKind.MISSION, payload={"text": "what is your patrol status"}))
        spoken = runtime.answerer.answer("what is your patrol status")
        assert spoken is not None
        assert spoken.text == result.detail

    def test_a_stop_that_names_a_patrol_ends_the_patrol_record(
        self, runtime: RobotRuntime
    ) -> None:
        # The record is what the planner and navigation hold. Halting the wheels
        # without closing it left a route queued behind the stop.
        runtime.registry.mission.record("patrol-1", "patrol", {"route": ["w1"]})
        runtime.registry.mission.memory.mark("patrol-1", status="running")
        result = runtime.submit(command=RobotCommand(
            kind=CommandKind.STOP, payload={"text": "stop patrol"}))
        assert result.ok
        assert "stopped" in result.detail
        record = runtime.registry.mission.memory.get("patrol-1")
        assert record.status == "cancelled"

    def test_a_bare_stop_still_halts_and_cancels_nothing(
        self, runtime: RobotRuntime
    ) -> None:
        runtime.registry.mission.record("patrol-1", "patrol", {"route": ["w1"]})
        runtime.registry.mission.memory.mark("patrol-1", status="running")
        result = runtime.submit(command=RobotCommand(kind=CommandKind.STOP))
        assert result.detail == "stopped"
        assert runtime.registry.mission.memory.get("patrol-1").status == "running"

    def test_a_mission_stop_ordered_as_a_mission_stops_and_never_plans(
        self, runtime: RobotRuntime
    ) -> None:
        runtime.registry.mission.record("patrol-1", "patrol")
        runtime.registry.mission.memory.mark("patrol-1", status="running")
        result = runtime.submit(command=RobotCommand(
            kind=CommandKind.MISSION, payload={"text": "stop patrol"}))
        assert result.ok
        assert "cancelled" in result.detail
        assert result.plan is None

    def test_patrol_facts_cost_the_loop_no_io(self, runtime: RobotRuntime) -> None:
        # The same cached-state rule the battery and sonar lines obey: an answer
        # must not poll the link. `mission_control` reads a dict in this process.
        facts = runtime._voice_facts()
        assert facts["patrol"]["state"] == "none"
        assert facts["patrol"]["readable"] is True
        assert facts["patrol"]["detections"] is None
        assert facts["patrol"]["moving"] is False

    def test_an_order_still_reaches_the_planner(self, runtime: RobotRuntime) -> None:
        result = runtime.submit(command=RobotCommand(
            kind=CommandKind.MISSION, payload={"text": "start patrol"}))
        assert result.ok
        # Planned, and explicitly not armed: `navigation.patrol_route` is empty
        # by default, so the only coordinates this plan could offer are the
        # planner's SIMULATED placeholders.
        assert result.detail.startswith("planned patrol")
        assert "not armed" in result.detail
        assert runtime.registry.navigation.has_route() is False

    def _configure_route(self, runtime: RobotRuntime, *, enabled: bool = True) -> None:
        from app.config.models import RoutePoint

        # The planner is built with this same NavigationConfig object, so what
        # the operator writes here is what the plan resolves at order time.
        nav = runtime.config.navigation
        nav.enabled = enabled
        nav.patrol_route = [
            RoutePoint(label="corner-a", x_m=0.6, y_m=0.0),
            RoutePoint(label="corner-b", x_m=0.6, y_m=0.5),
        ]

    def test_a_configured_route_is_armed_by_a_spoken_patrol(
        self, runtime: RobotRuntime
    ) -> None:
        self._configure_route(runtime)
        result = runtime.submit(command=RobotCommand(
            kind=CommandKind.MISSION, payload={"text": "start patrol"}))
        assert result.ok, result.detail
        assert "patrol armed" in result.detail
        assert result.plan["route"] == ["corner-a", "corner-b"]
        assert result.plan["route_source"] == "configured"
        assert runtime.registry.navigation.has_route() is True
        assert runtime.registry.navigation.route_configured() is True
        record = runtime.registry.mission.records()[-1]
        assert record.mission == "patrol"
        assert record.detail["waypoint_source"] == "configured navigation.patrol_route"

    def test_a_spoken_patrol_needs_a_model_and_never_gets_one(
        self, runtime: RobotRuntime
    ) -> None:
        # `llm.enabled` is false on this bench and the patrol above still armed:
        # the deterministic mission path is the loader now, so the robot's own
        # driving does not depend on a language model being switched on.
        assert runtime.config.llm.enabled is False
        self._configure_route(runtime)
        result = runtime.submit(command=RobotCommand(
            kind=CommandKind.MISSION, payload={"text": "patrol"}))
        assert "patrol armed" in result.detail

    def test_a_configured_route_is_still_not_armed_while_navigation_is_off(
        self, runtime: RobotRuntime
    ) -> None:
        # The operator's autonomy switch stays the only way to let the robot
        # drive itself; a route in config is not permission by itself.
        self._configure_route(runtime, enabled=False)
        result = runtime.submit(command=RobotCommand(
            kind=CommandKind.MISSION, payload={"text": "start patrol"}))
        assert result.ok
        assert "navigation is switched off" in result.detail
        assert runtime.registry.navigation.has_route() is False

    def test_a_second_order_cannot_retarget_a_patrol_that_is_driving(
        self, runtime: RobotRuntime
    ) -> None:
        self._configure_route(runtime)
        runtime.submit(command=RobotCommand(
            kind=CommandKind.MISSION, payload={"text": "start patrol"}))
        result = runtime.submit(command=RobotCommand(
            kind=CommandKind.MISSION, payload={"text": "start patrol"}))
        assert "already" in result.detail
        assert runtime.registry.navigation.has_route() is True

    def test_stopping_a_patrol_unloads_the_route_too(
        self, runtime: RobotRuntime
    ) -> None:
        # Halting the wheels and leaving the engine holding a route means the
        # next patrol tick drives the robot back to the same waypoint, so "stop
        # patrol" would have meant "pause".
        self._configure_route(runtime)
        runtime.submit(command=RobotCommand(
            kind=CommandKind.MISSION, payload={"text": "start patrol"}))
        assert runtime.registry.navigation.has_route() is True
        result = runtime.submit(command=RobotCommand(
            kind=CommandKind.STOP, payload={"text": "stop patrol"}))
        assert result.ok
        assert runtime.registry.navigation.has_route() is False
        assert runtime._step_patrol(1) is None

    def test_an_e_stop_unloads_the_route_as_well(self, runtime: RobotRuntime) -> None:
        # After the latch is cleared the robot must not resume on its own.
        self._configure_route(runtime)
        runtime.submit(command=RobotCommand(
            kind=CommandKind.MISSION, payload={"text": "start patrol"}))
        runtime.submit(command=RobotCommand(
            kind=CommandKind.ESTOP, payload={"reason": "bench"}))
        assert runtime.registry.navigation.has_route() is False

    def test_a_spoken_find_order_keeps_the_thing_to_find(
        self, runtime: RobotRuntime
    ) -> None:
        # "find the bottle" is a search mission, and the planner only chooses
        # `object-search` over a blind `grid-search` when the goal word survives
        # the command path. Rebuilding the intent without its params here would
        # make the robot sweep the room for nothing in particular.
        result = runtime.submit(command=RobotCommand(
            kind=CommandKind.MISSION, payload={"text": "find the bottle"}))

        assert result.ok, result.detail
        assert result.plan["mission"] == "search"
        assert result.plan["strategy"] == "object-search"
        assert result.plan["params"]["goal_word"] == "bottle"


class TestConfigDefault:
    def test_motion_ready_defaults_to_true(self) -> None:
        # A robot configured for operation must not silently refuse work: the
        # switch is only ever off because an operator put it there, per bench.
        assert RobotConfig().motion_ready is True

    def test_a_not_ready_config_is_not_mistaken_for_a_sensor_reading(self) -> None:
        # The flag is the operator's declaration, so it must be readable without
        # any hardware: a bench with the pack off still knows it said "no".
        assert RobotConfig(motion_ready=False).motion_ready is False
