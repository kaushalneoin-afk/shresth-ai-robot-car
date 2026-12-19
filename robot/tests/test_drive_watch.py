"""Tests for the sonar consequence layer that speaks a drive.

`app.safety.drive_watch` never touches a motor: the gate is the collision
authority and stays the only veto. What these tests pin down is the promise the
operator made on the bench - "if some error tell error, speak nothing fake" -
which is that every sentence here is built from a reading that exists, and that
a channel nobody has heard from is described as not answering rather than as
open space. The other half of the same promise: a beam that is answering and
sees nothing is open space, and is not to be reported as a broken sensor.

An "empty" beam is written in these tests as `SONAR_NO_TARGET_CM`, the value the
real backend publishes for a channel that has proven it can echo and then heard
nothing inside the range the firmware measures to.
"""

from __future__ import annotations

import pytest

from app.config.models import DriveConfig, RobotConfig
from app.hardware.base import SONAR_NO_TARGET_CM, DistanceSample, UltrasonicScan
from app.safety.drive_watch import (
    BACKWARD,
    FORWARD,
    NO_ROOM_SPEECH,
    SENSOR_UNAVAILABLE_SPEECH,
    STOP,
    DriveWatch,
)

ANGLES = {"front_left": -45.0, "front_center": 0.0, "front_right": 45.0,
          "rear": 180.0}


def _scan(front_left=130.0, front_center=120.0, front_right=150.0,
          rear=200.0) -> UltrasonicScan:
    return UltrasonicScan(samples={
        label: DistanceSample(label=label, angle_deg=ANGLES[label],
                              distance_cm=value, simulated=True,
                              no_target=value == SONAR_NO_TARGET_CM)
        for label, value in (("front_left", front_left),
                             ("front_center", front_center),
                             ("front_right", front_right),
                             ("rear", rear))})


@pytest.fixture
def watch() -> DriveWatch:
    return DriveWatch(RobotConfig())


class TestReading:
    def test_a_bench_with_room_reads_clear(self, watch: DriveWatch) -> None:
        reading = watch.reading(_scan(), FORWARD, 0.1)
        assert reading.clear is True
        assert reading.blocked is False
        assert reading.clearance_cm == 120.0  # the tightest front beam binds
        assert reading.reason == "forward clear at 120cm"

    def test_the_rear_is_judged_on_the_rear_beam_and_the_rear_threshold(
        self, watch: DriveWatch
    ) -> None:
        assert watch.reading(_scan(), BACKWARD, 0.1).clearance_cm == 200.0
        assert watch.reading(_scan(), BACKWARD, 0.1).threshold_cm == 15.0

    def test_an_obstacle_is_the_measured_distance_not_a_round_number(
        self, watch: DriveWatch
    ) -> None:
        reading = watch.reading(_scan(front_center=18.0), FORWARD, 0.1)
        assert reading.blocked is True
        assert reading.clear is False
        assert reading.reason == "forward obstacle at 18cm < 25cm"

    def test_a_dark_channel_is_unknown_and_never_clear(self, watch: DriveWatch) -> None:
        """The live bench condition: 0/4 sonars echo, so nothing is known.

        `UltrasonicScan.front_clearance_cm()` is None when ANY front beam is
        dark, which is the only honest answer - the minimum of the surviving
        channels would report a blind flank as open space.
        """
        for scan in (_scan(front_left=None), _scan(front_center=None),
                     _scan(front_right=None)):
            reading = watch.reading(scan, FORWARD, 0.1)
            assert reading.unknown is True
            assert reading.clear is False, scan
            assert reading.reason == "forward sonar unknown; motion refused"

    def test_a_stale_scan_refuses_likewise(self, watch: DriveWatch) -> None:
        reading = watch.reading(_scan(), FORWARD, watch.max_age_s + 0.5)
        assert reading.stale is True
        assert reading.clear is False
        assert "old" in reading.reason

    def test_a_missing_scan_is_unknown_not_zero(self, watch: DriveWatch) -> None:
        reading = watch.reading(None, FORWARD, 0.1)
        assert reading.unknown is True
        assert reading.clearance_cm is None
        assert reading.clear is False

    def test_an_untimestamped_scan_is_infinitely_old(self, watch: DriveWatch) -> None:
        assert watch.age_s(0.0, 1234.5) == float("inf")
        assert watch.age_s(1000.0, 1000.4) == pytest.approx(0.4)
        # A clock that went backwards is not a licence to trust a stale frame.
        assert watch.age_s(1000.0, 999.0) == 0.0


class TestSpeech:
    def test_an_obstacle_names_the_direction_and_the_distance_read(
        self, watch: DriveWatch
    ) -> None:
        text = watch.explain(_scan(front_center=18.0), FORWARD, 0.1,
                             "forward obstacle at 18cm < 25cm")
        assert text == "आगे की ओर 18 सेंटीमीटर पर रुकावट है। मैं रुक गया हूँ।"

    def test_a_refusal_that_is_not_about_clearance_quotes_the_gate(
        self, watch: DriveWatch
    ) -> None:
        """No obstacle may be invented for a battery cut-off or a lost heartbeat.

        The scan in this case is wide open, so anything clearance-shaped would be
        fabricated from the bench instead of from the reason the gate gave.
        """
        text = watch.explain(_scan(), FORWARD, 0.1, "battery below cut-off")
        assert text == "मुझे यह नहीं चलने दिया गया: battery below cut-off"

    def test_a_dark_sonar_says_the_sensors_are_not_answering(
        self, watch: DriveWatch
    ) -> None:
        for scan, age in ((_scan(front_center=None), 0.1),
                          (_scan(), watch.max_age_s + 1.0),
                          (None, 0.1)):
            assert watch.explain(scan, FORWARD, age, "whatever") == (
                SENSOR_UNAVAILABLE_SPEECH)

    def test_approval_quotes_a_measured_clearance(self, watch: DriveWatch) -> None:
        assert watch.confirm(_scan(), FORWARD, 0.1) == (
            "आगे की ओर 120 सेंटीमीटर जगह है। मैं बढ़ रहा हूँ।")
        assert watch.confirm(_scan(), BACKWARD, 0.1) == (
            "पीछे की ओर 200 सेंटीमीटर जगह है। मैं जा रहा हूँ।")

    def test_approval_of_a_turn_judges_the_front_arc_it_swings_into(
        self, watch: DriveWatch
    ) -> None:
        assert watch.confirm(_scan(), "left", 0.1) == (
            "आगे 120 सेंटीमीटर जगह है। मैं बाईं ओर मुड़ रहा हूँ।")

    def test_approval_claims_no_number_it_did_not_read(
        self, watch: DriveWatch
    ) -> None:
        """The gate approved on its own fresh frame; this one has nothing to quote.

        Claiming a roomy number from a channel nobody has heard from is the fake
        this method exists to prevent, so the sentence drops the measurement.
        """
        for scan, age, direction in ((_scan(front_center=None), 0.1, FORWARD),
                                     (_scan(), watch.max_age_s + 1.0, FORWARD),
                                     (_scan(rear=None), 0.1, BACKWARD),
                                     (_scan(front_left=None), 0.1, "left")):
            text = watch.confirm(scan, direction, age)
            assert "सेंटीमीटर" not in text, text
            assert text, direction


class TestChoose:
    def test_a_blocked_front_with_an_open_rear_reverses(self, watch: DriveWatch) -> None:
        choice = watch.choose(_scan(front_center=10.0), FORWARD, 0.1)
        assert choice.direction == BACKWARD
        assert choice.moves is True
        assert choice.speech == "पीछे हट रहा हूँ।"

    def test_a_blocked_rear_with_an_open_front_moves_forward(
        self, watch: DriveWatch
    ) -> None:
        choice = watch.choose(_scan(rear=8.0), BACKWARD, 0.1)
        assert choice.direction == FORWARD
        assert choice.speech == "आगे बढ़ रहा हूँ।"

    def test_no_room_anywhere_stops_and_says_so(self, watch: DriveWatch) -> None:
        choice = watch.choose(_scan(front_center=10.0, rear=8.0), FORWARD, 0.1)
        assert choice.direction == STOP
        assert choice.moves is False
        assert choice.speech == NO_ROOM_SPEECH

    def test_an_unknown_bench_is_never_answered_with_a_direction(
        self, watch: DriveWatch
    ) -> None:
        for scan, age in ((None, 0.1), (_scan(), watch.max_age_s + 1.0)):
            choice = watch.choose(scan, FORWARD, age)
            assert choice.direction == STOP
            assert choice.speech == SENSOR_UNAVAILABLE_SPEECH

    def test_a_dark_rear_beam_does_not_license_a_reverse(
        self, watch: DriveWatch
    ) -> None:
        """Reversing into a channel that is not answering is a blind drive."""
        choice = watch.choose(_scan(front_center=10.0, rear=None), FORWARD, 0.1)
        assert choice.direction == STOP
        assert choice.speech == SENSOR_UNAVAILABLE_SPEECH

    def test_a_dead_beam_on_the_far_side_still_offers_no_step(
        self, watch: DriveWatch
    ) -> None:
        """The bench case of 2026-11-03: front_right silent since boot, rear 19 cm.

        The rear reading is legal, so the old rule answered "reverse" - and the
        ESP32 refused `L=-50 R=-50`, because its motion hold is *any* beam not
        echoing. Promising a move the board will veto is the fake this closes: the
        robot now names the dead beam instead.
        """
        choice = watch.choose(_scan(front_center=10.0, front_right=None),
                              FORWARD, 0.1)
        assert choice.direction == STOP
        assert choice.moves is False
        assert choice.speech == SENSOR_UNAVAILABLE_SPEECH
        assert "front_right" in choice.reason


class TestResume:
    def test_an_even_bench_goes_straight_instead_of_turning_for_no_reason(
        self, watch: DriveWatch
    ) -> None:
        """Three identical beams have no 'most open' flank worth a manoeuvre.

        `most_open_front()` resolves ties to the left beam, so without the margin
        rule an empty room would swing the bow sideways after every obstacle.
        """
        choice = watch.resume(_scan(front_left=200.0, front_center=200.0,
                                    front_right=200.0), 0.1)
        assert choice.direction == FORWARD

    def test_a_flank_with_a_real_lead_is_taken(self, watch: DriveWatch) -> None:
        # Centre 30 against left 90: a 60 cm lead over a 25 cm threshold is room
        # worth turning for, and the sentence quotes the beam it turns into.
        choice = watch.resume(_scan(front_left=90.0, front_center=30.0,
                                    front_right=40.0), 0.1)
        assert choice.direction == "left"
        assert choice.speech == "आगे 90 सेंटीमीटर जगह है। मैं बाईं ओर मुड़ रहा हूँ।"

    def test_a_lead_smaller_than_the_margin_is_not_room_enough(
        self, watch: DriveWatch
    ) -> None:
        """The left beam beats the centre by 10 cm, which is not a threshold.

        Turning to win ten centimetres is the robot dressing up a reading as a
        decision; the margin is the same distance the gate refuses under.
        """
        choice = watch.resume(_scan(front_left=40.0, front_center=30.0,
                                    front_right=35.0), 0.1)
        assert choice.direction == FORWARD

    def test_a_resume_promises_no_turn_while_any_beam_is_dark(
        self, watch: DriveWatch
    ) -> None:
        """A perfect front arc is not a licence to move if the rear went quiet.

        The step after a reverse is judged on the front beams, so the old rule
        would point the bow at an open flank the ESP32 was about to refuse on
        `SONAR_FAULT`. The hold is global, so the decision has to be too.
        """
        choice = watch.resume(_scan(rear=None), 0.1)
        assert choice.direction == STOP
        assert choice.speech == SENSOR_UNAVAILABLE_SPEECH
        assert "rear" in choice.reason

    def test_a_front_that_is_still_blocked_ends_the_manoeuvre(
        self, watch: DriveWatch
    ) -> None:
        """No second reverse. Backing out was the response, not a step to repeat.

        Re-issuing the manoeuvre that just failed would drive the robot backwards
        in pulses for as long as the obstacle stood, which is a loop wearing a
        decision. It stops and says what the front beams still read.
        """
        choice = watch.resume(_scan(front_center=10.0), 0.1)
        assert choice.direction == STOP
        assert choice.moves is False
        assert choice.speech == ("आगे की ओर 10 सेंटीमीटर पर रुकावट है। "
                                 "मैं रुक गया हूँ।")

    def test_a_stale_reading_after_the_reverse_refuses_to_point_anywhere(
        self, watch: DriveWatch
    ) -> None:
        choice = watch.resume(_scan(), watch.max_age_s + 1.0)
        assert choice.direction == STOP
        assert choice.moves is False


class TestOpenSpace:
    """Nothing in front of a working beam is room, not a fault.

    The bug this closes was reported from the bench 2026-11-03: with the front of
    the chassis aimed down a clear stretch, the beams timed out, the firmware held
    every motor frame on `SONAR_FAULT`, and the robot answered a perfectly
    drivable "forward" with "मेरे सेंसर सही readings नहीं दे रहे". An HC-SR04 with
    no target inside its own range reports that ceiling, and the sentences and the
    decisions have to say *empty* - while a channel that has never answered at all
    stays the refusal it always was.
    """

    def _open(self, **overrides) -> UltrasonicScan:
        values = {"front_left": SONAR_NO_TARGET_CM,
                  "front_center": SONAR_NO_TARGET_CM,
                  "front_right": SONAR_NO_TARGET_CM,
                  "rear": SONAR_NO_TARGET_CM}
        values.update(overrides)
        return _scan(**values)

    def test_an_empty_arc_reads_clear_and_says_it_was_empty(
        self, watch: DriveWatch
    ) -> None:
        reading = watch.reading(self._open(), FORWARD, 0.1)
        assert reading.unknown is False
        assert reading.blocked is False
        assert reading.clear is True
        assert reading.no_target is True
        assert reading.reason == "forward has no target within 400cm"

    def test_approval_of_open_space_claims_no_bounced_distance(
        self, watch: DriveWatch
    ) -> None:
        assert watch.confirm(self._open(), FORWARD, 0.1) == (
            "आगे की ओर 400 सेंटीमीटर के भीतर कुछ नहीं है। मैं बढ़ रहा हूँ।")
        assert watch.confirm(self._open(), "right", 0.1) == (
            "आगे 400 सेंटीमीटर के भीतर कुछ नहीं है। मैं दाईं ओर मुड़ रहा हूँ।")

    def test_one_empty_flank_does_not_make_the_whole_arc_empty(
        self, watch: DriveWatch
    ) -> None:
        """120 cm is what the direction actually reported.

        The centre beam touched something, so the arc is not "nothing in range";
        `no_target` is only claimed when every beam in the direction is empty,
        otherwise a single long corridor would rename a measured room.
        """
        scan = _scan(front_left=SONAR_NO_TARGET_CM)
        assert watch.reading(scan, FORWARD, 0.1).no_target is False
        assert watch.confirm(scan, FORWARD, 0.1) == (
            "आगे की ओर 120 सेंटीमीटर जगह है। मैं बढ़ रहा हूँ।")

    def test_an_empty_rear_is_room_enough_to_back_into(
        self, watch: DriveWatch
    ) -> None:
        choice = watch.choose(_scan(front_center=10.0,
                                    rear=SONAR_NO_TARGET_CM), FORWARD, 0.1)
        assert choice.direction == BACKWARD
        assert choice.moves is True
        assert choice.reason == "backward has no target within 400cm"

    def test_resuming_into_a_fully_open_front_goes_straight(
        self, watch: DriveWatch
    ) -> None:
        """Four empty beams are a clear room: forward, with no invented turn.

        `most_open_front()` ties every ceiling beam to the left flank, so without
        the lead rule the robot would swing sideways in the middle of an open
        space for a difference of nothing.
        """
        choice = watch.resume(self._open(), 0.1)
        assert choice.direction == FORWARD
        assert choice.reason == "forward has no target within 400cm"

    def test_a_turn_into_an_empty_flank_is_spoken_as_empty(
        self, watch: DriveWatch
    ) -> None:
        choice = watch.resume(_scan(front_left=SONAR_NO_TARGET_CM,
                                    front_center=40.0, front_right=60.0), 0.1)
        assert choice.direction == "left"
        assert choice.speech == ("आगे 400 सेंटीमीटर के भीतर कुछ नहीं है। "
                                 "मैं बाईं ओर मुड़ रहा हूँ।")


class TestBounds:
    def test_a_phase_never_outlives_the_hold_it_rides_on(self) -> None:
        config = RobotConfig(drive=DriveConfig(reverse_time_s=9.0,
                                               turn_time_s=9.0))
        watch = DriveWatch(config)
        assert watch.reverse_s == config.commands.move_duration_s
        assert watch.turn_s == config.commands.move_duration_s
        assert watch.phase_s(BACKWARD) == watch.reverse_s
        assert watch.phase_s("left") == watch.turn_s

    def test_the_drive_section_is_validated_like_every_other_number(self) -> None:
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            RobotConfig(drive=DriveConfig(scan_max_age_s=0.0))
        with pytest.raises(ValidationError):
            RobotConfig(drive=DriveConfig(turn_time_s=-1.0))

    def test_the_watch_can_be_switched_off(self) -> None:
        assert DriveWatch(RobotConfig(drive=DriveConfig(enabled=False))).enabled \
            is False
