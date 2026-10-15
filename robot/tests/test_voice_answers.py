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

from app.ai.answer import Answer, SpokenAnswerer
from app.config.environment import EnvironmentConfig
from app.config.models import RobotConfig
from app.core.commands import CommandKind, RobotCommand
from app.core.modes import RobotMode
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
        assert answer.text == "Battery is 7.91 volts."

    def test_a_missing_battery_is_said_to_be_missing(self) -> None:
        # The honest alternative is not silence and definitely not a number.
        answer = _answerer({**SNAPSHOT, "battery_mv": None}).answer("battery")
        assert answer is not None
        assert "no reading" in answer.text
        assert "volt" not in answer.text

    def test_a_millivolt_reading_is_not_called_a_voltage(self) -> None:
        # Measured on the bench 2026-10-13: battery_mv=2 with the pack switched
        # off. Speaking that as "0.00 volts" would report a disconnected sensor
        # as a battery measurement.
        answer = _answerer({**SNAPSHOT, "battery_mv": 2}).answer("battery")
        assert answer is not None
        assert "no reading" in answer.text
        assert "volt" not in answer.text

    def test_a_simulated_pack_is_labelled_simulated(self) -> None:
        answer = _answerer({**SNAPSHOT, "simulated": True}).answer("battery")
        assert answer is not None
        assert "simulated" in answer.text

    def test_only_reporting_sensors_are_named(self) -> None:
        answer = _answerer().answer("what do your sensors say")
        assert answer is not None
        assert "2 of my four sensors" in answer.text
        assert "front right" not in answer.text

    def test_total_sensor_silence_is_reported_as_silence(self) -> None:
        blind = {**SNAPSHOT, "clearances_cm": {}, "front_clearance_cm": None}
        answer = _answerer(blind).answer("is anything in front of you")
        assert answer is not None
        assert "None of my sonar sensors" in answer.text

    def test_a_live_camera_admits_it_cannot_describe_the_picture(self) -> None:
        answer = _answerer().answer("shresth what do you see")
        assert answer is not None
        assert "live frame" in answer.text
        assert "switched off" in answer.text

    def test_an_unprobed_camera_is_not_called_switched_off(self) -> None:
        # The bug this guards was live on the Pi at 11:13: `registry.vision` is
        # None in hardware mode, so the old read told an audience the camera was
        # off while it was delivering real frames to the screen.
        unprobed = {**SNAPSHOT, "camera": {"probed": False}}
        answer = _answerer(unprobed).answer("what do you see")
        assert answer is not None
        assert "has not been checked yet" in answer.text
        assert "switched off" not in answer.text

    def test_a_simulated_camera_frame_is_labelled_simulated(self) -> None:
        fake = {**SNAPSHOT, "camera": {"probed": True, "frame_ok": True,
                                       "frame_unknown": False,
                                       "source": "simulated", "error": ""}}
        answer = _answerer(fake).answer("what do you see")
        assert answer is not None
        assert "simulated frames" in answer.text

    def test_a_live_vision_model_keeps_the_scene_question_for_the_agent(self) -> None:
        facts = {**SNAPSHOT, "vision_available": True}
        assert _answerer(facts).answer("what do you see") is None

    def test_counting_fingers_is_a_looking_question(self) -> None:
        # The operator's demo ask. It carries no camera word at all, so the
        # recogniser used to answer it with the canned "ask me about my health".
        facts = {**SNAPSHOT, "vision_available": True}
        assert _answerer(facts).answer("how many fingers am I holding up") is None

    def test_a_finger_question_without_a_model_says_it_cannot_describe(self) -> None:
        answer = _answerer().answer("how many fingers am I holding up")
        assert answer is not None
        assert answer.topic == "camera"
        assert "switched off" in answer.text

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
        assert "not giving me a frame" in answer.text
        assert "no devices matched" in answer.text

    def test_status_uses_the_real_state_and_gate(self) -> None:
        answer = _answerer().answer("give me a status report")
        assert answer is not None
        assert "I am ready." in answer.text
        assert "safety gate is disarmed" in answer.text

    def test_the_clock_answer_is_the_robots_own_clock(self) -> None:
        answerer = _answerer(clock=lambda: datetime(2026, 10, 13, 9, 5))
        answer = answerer.answer("what time is it")
        assert answer is not None
        assert answer.text == "My clock says it is 09:05 on Tuesday the 13 of October."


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

    def test_an_unrecognised_question_names_the_questions_it_does_own(self) -> None:
        # Silence at a demo reads as a broken robot; this is the honest answer
        # to "I heard a question and did not place it".
        answer = _answerer().answer("what is the traffic like")
        assert answer is not None
        assert answer.topic == "not_sure"
        assert "my battery" in answer.text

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
        assert "no reading" in answer.text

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
        assert "not ready to move" in answer.text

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
        assert "not ready to drive" in answer.text

    def test_identity_is_answered_even_with_no_telemetry(self) -> None:
        answer = _answerer({}).answer("who are you")
        assert answer is not None
        assert answer.text == "I am SHRESTH AI, a robot built by NKSTECH."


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
        assert spoken == ["I am SHRESTH AI, a robot built by NKSTECH."]
        # An utterance the answerer does not know is left for the planner.
        assert runtime._answer_voice_request(_Service(), "align the gyroscope") is False
        assert spoken == ["I am SHRESTH AI, a robot built by NKSTECH."]


class TestConfigDefault:
    def test_motion_ready_defaults_to_true(self) -> None:
        # A robot configured for operation must not silently refuse work: the
        # switch is only ever off because an operator put it there, per bench.
        assert RobotConfig().motion_ready is True

    def test_a_not_ready_config_is_not_mistaken_for_a_sensor_reading(self) -> None:
        # The flag is the operator's declaration, so it must be readable without
        # any hardware: a bench with the pack off still knows it said "no".
        assert RobotConfig(motion_ready=False).motion_ready is False
