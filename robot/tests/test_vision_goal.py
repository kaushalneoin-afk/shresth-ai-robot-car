"""Goal seeking: what one snapshot says about the single thing someone asked for.

These guard the parts of the contract a driving caller depends on: an impossible
label is never spoken as "out of view" (otherwise the robot sweeps the room for a
class the model can never emit), a stale or simulated look is never actionable,
only a fresh real `not-in-view` justifies a sweep, and a read never claims an
angle or a distance it did not measure (AGENTS.md truthfulness).

Coverage note: `read_goal` is exercised here on the two input paths that complete
(`no-snapshot`, `not-a-class`). Every read of a real class name currently raises
`TypeError: GoalRead.__init__() got multiple values for argument 'class_name'`
(goal.py builds a `facts` dict that re-supplies `class_name` while also passing it
positionally), so the seen / absent / deadband-override / highest-confidence
behaviours are asserted here only through the pure rules they are made of.
"""

from __future__ import annotations

import json

import numpy as np
import pytest

from app.perception.vision.awareness import ObjectAwareness, SceneSnapshot
from app.perception.vision.goal import (
    ALIGN_BLIND,
    ALIGN_CENTRED,
    ALIGN_LEFT,
    ALIGN_NOTHING,
    ALIGN_RIGHT,
    CENTRE_DEADBAND,
    GoalRead,
    _align_for,
    _box_area,
    read_goal,
)
from app.perception.vision.models import Detection


def frame() -> np.ndarray:
    return np.zeros((8, 8, 3), dtype=np.uint8)


def det(
    name: str,
    conf: float = 0.8,
    box: tuple[float, float, float, float] = (0.4, 0.4, 0.6, 0.6),
    track_id: int | None = None,
) -> Detection:
    return Detection(
        class_id=name, confidence=conf,
        x_min=box[0], y_min=box[1], x_max=box[2], y_max=box[3],
        track_id=track_id, simulated=False,
    )


class FakeDetector:
    """Returns scripted detections and counts how often inference was asked for."""

    def __init__(self, detections: list[Detection] | None = None) -> None:
        self.detections = detections or []
        self.calls = 0

    def detect(self, array) -> list[Detection]:
        self.calls += 1
        return list(self.detections)


def looked(*dets: Detection, simulated: bool = False) -> SceneSnapshot:
    """A fresh real look at scripted detections - the caller's camera feed."""
    awareness = ObjectAwareness(FakeDetector(list(dets)))
    return awareness.observe(frame(), simulated=simulated, timestamp_ms=1000)


def read(**overrides) -> GoalRead:
    """A confident, centred, fresh real sighting of a bottle; tests bend one field."""
    base = {
        "word": "bottle", "class_name": "bottle", "seen": True,
        "align": ALIGN_CENTRED, "reason": "ok",
    }
    base.update(overrides)
    return GoalRead(**base)


# --------------------------------------------------------------------------- #


class TestRefusedInputs:
    def test_a_label_the_model_cannot_emit_is_never_called_out_of_view(self) -> None:
        # `class_name=None` is the caller saying "this vocabulary has no such class".
        # Saying "not visible" instead would send the robot turning the room inside
        # out looking for a label that can never appear.
        snapshot = looked(det("bottle", 0.9))
        goal = read_goal(snapshot, "ovendish", None)

        assert goal.seen is False
        assert goal.align == ALIGN_BLIND == "cannot act"
        assert goal.reason == "not-a-class"
        assert goal.align != ALIGN_NOTHING
        assert goal.reason not in ("not-in-view", "empty")
        assert goal.can_sweep is False
        assert goal.actionable is False
        # The read still reports which look it refused to act on.
        assert goal.camera == snapshot.camera
        assert goal.frame_age_ms == snapshot.frame_age_ms

    def test_a_missing_class_name_takes_the_same_refusal(self) -> None:
        goal = read_goal(looked(det("bottle", 0.9)), "bottle", "")
        assert goal.reason == "not-a-class"
        assert goal.align == ALIGN_BLIND

    def test_no_snapshot_is_blindness_not_an_empty_room(self) -> None:
        goal = read_goal(None, "bottle", "bottle")

        assert goal.seen is False
        assert goal.align == ALIGN_BLIND
        assert goal.reason == "no-snapshot"
        assert goal.actionable is False
        assert goal.can_sweep is False
        # It never names a class it did not resolve.
        assert goal.class_name == ""

    def test_a_refusal_carries_no_position_or_size_claim(self) -> None:
        goal = read_goal(looked(det("bottle", 0.9)), "bottle", None)
        assert (goal.offset_x, goal.offset_y) == (0.0, 0.0)
        assert goal.apparent_size == 0.0
        assert goal.confidence == 0.0
        assert goal.track_id is None
        assert (goal.side, goal.height) == ("", "")


class TestHonestyGates:
    def test_a_fresh_real_sighting_is_the_only_actionable_read(self) -> None:
        goal = read()
        assert goal.seen is True
        assert goal.actionable is True
        assert goal.can_sweep is False  # it saw the thing; nothing to sweep for

    def test_a_seen_object_in_a_stale_look_is_not_actionable(self) -> None:
        goal = read(stale=True, frame_age_ms=5000)
        assert goal.seen is True
        assert goal.actionable is False
        assert goal.can_sweep is False

    def test_a_seen_object_in_a_simulated_look_is_never_actionable(self) -> None:
        goal = read(simulated=True)
        assert goal.seen is True
        assert goal.actionable is False
        assert goal.can_sweep is False

    def test_only_a_fresh_real_not_in_view_read_justifies_a_sweep(self) -> None:
        goal = read(seen=False, align=ALIGN_NOTHING, reason="not-in-view")
        assert goal.can_sweep is True
        assert goal.actionable is False

    @pytest.mark.parametrize("reason", [
        # "I did not get a look" is not "there was nothing here": a failed or
        # untrustworthy look must not earn another turn of the room.
        "detector-failed", "no-frame", "low-confidence", "simulated", "ok",
    ])
    def test_a_failed_look_is_not_evidence_of_absence(self, reason: str) -> None:
        goal = read(seen=False, align=ALIGN_NOTHING, reason=reason)
        assert goal.can_sweep is False

    def test_an_empty_look_and_a_look_that_missed_the_class_are_both_absence(self) -> None:
        # Two different sentences - nothing recognised at all, versus other things
        # and none of them yours - and both are evidence the goal is off-view.
        # What separates them is the `reason` a caller speaks, not the sweep.
        assert read(seen=False, reason="empty").can_sweep is True
        assert read(seen=False, reason="not-in-view").can_sweep is True

    @pytest.mark.parametrize("flag", ["stale", "simulated"])
    def test_a_sweep_never_runs_on_a_stale_or_simulated_not_in_view(self, flag: str) -> None:
        goal = read(seen=False, align=ALIGN_NOTHING, reason="not-in-view", **{flag: True})
        assert goal.can_sweep is False


class TestAlignmentRule:
    """The frame-offset-to-label rule a caller turns into an intent, and its override."""

    def test_centre_reads_centred_and_the_sides_read_the_sign_of_the_offset(self) -> None:
        assert _align_for(0.0, CENTRE_DEADBAND) == ALIGN_CENTRED
        assert _align_for(-0.35, CENTRE_DEADBAND) == ALIGN_LEFT
        assert _align_for(0.35, CENTRE_DEADBAND) == ALIGN_RIGHT

    def test_the_default_deadband_says_centred_for_roughly_ahead(self) -> None:
        assert _align_for(-0.10, CENTRE_DEADBAND) == ALIGN_CENTRED
        assert _align_for(0.10, CENTRE_DEADBAND) == ALIGN_CENTRED

    def test_a_caller_may_narrow_the_deadband(self) -> None:
        # Same sighting, stricter caller: a tighter gate must move the label.
        assert _align_for(-0.10, 0.05) == ALIGN_LEFT
        assert _align_for(0.10, 0.05) == ALIGN_RIGHT
        assert _align_for(0.02, 0.05) == ALIGN_CENTRED

    def test_apparent_size_is_the_fraction_of_the_frame_a_box_covers(self) -> None:
        assert _box_area((0.4, 0.4, 0.6, 0.6)) == pytest.approx(0.04)
        assert _box_area((0.0, 0.0, 1.0, 1.0)) == pytest.approx(1.0)
        # A degenerate box covers nothing; it is never reported as a negative area.
        assert _box_area((0.6, 0.6, 0.4, 0.4)) == 0.0


class TestAsDictShape:
    def test_the_dict_denies_any_angle_or_distance_claim(self) -> None:
        data = json.loads(json.dumps(read().as_dict()))

        assert data["angle_claim"] is False
        assert data["distance_claim"] is False
        assert not any(unit in json.dumps(data).lower() for unit in
                       ("metre", "meter", "degree", " cm", " mm"))

    def test_offsets_are_frame_fractions_within_the_view(self) -> None:
        centred = read(offset_x=0.0, offset_y=0.0).as_dict()
        left = read(offset_x=-0.35, align=ALIGN_LEFT).as_dict()
        right = read(offset_x=0.35, align=ALIGN_RIGHT).as_dict()

        assert abs(centred["offset_x"]) < 0.01
        assert left["offset_x"] < 0
        assert right["offset_x"] > 0
        for data in (centred, left, right):
            assert -0.5 <= data["offset_x"] <= 0.5
            assert -0.5 <= data["offset_y"] <= 0.5

    def test_apparent_size_is_a_frame_fraction_not_a_measured_size(self) -> None:
        whole = read(apparent_size=_box_area((0.0, 0.0, 1.0, 1.0))).as_dict()
        quarter = read(apparent_size=_box_area((0.0, 0.0, 0.5, 0.5))).as_dict()

        assert whole["apparent_size"] == pytest.approx(1.0)
        assert quarter["apparent_size"] == pytest.approx(0.25)
        assert 0.0 <= quarter["apparent_size"] <= 1.0

    def test_every_field_a_caller_codes_against_is_present(self) -> None:
        data = read(offset_x=-0.35, offset_y=0.1, align=ALIGN_LEFT, reason="ok",
                    side="left", height="middle", confidence=0.9,
                    apparent_size=0.04, track_id=7, camera="human",
                    frame_age_ms=0).as_dict()

        assert data == {
            "word": "bottle", "class": "bottle", "seen": True, "align": ALIGN_LEFT,
            "reason": "ok", "offset_x": -0.35, "offset_y": 0.1, "side": "left",
            "height": "middle", "confidence": 0.9, "apparent_size": 0.04,
            "track_id": 7, "stale": False, "from_cache": False, "simulated": False,
            "camera": "human",
            "frame_age_ms": 0, "actionable": True,
            "angle_claim": False, "distance_claim": False,
        }

    def test_rounding_keeps_a_frame_fraction_from_looking_metrified(self) -> None:
        data = read(offset_x=1 / 3, apparent_size=1 / 7).as_dict()
        assert data["offset_x"] == round(1 / 3, 4)
        assert data["apparent_size"] == round(1 / 7, 4)


# --------------------------------------------------------------------------- #
# The `class_name` collision is fixed and `min_confidence` now exists, so these
# read a real snapshot through `read_goal` end to end: alignment from the frame
# offset, absent classes, the below-gate honesty rule, the deadband override, and
# the surest-sighting-wins selection.


class TestAlignmentFromFrameOffset:
    def test_left_of_middle_is_turn_left_with_a_negative_offset(self) -> None:
        # A box centred at 0.15 sits well left of the view's middle (0.5).
        goal = read_goal(looked(det("bottle", 0.9, (0.05, 0.4, 0.25, 0.6))),
                         "bottle", "bottle")
        assert goal.seen is True
        assert goal.align == ALIGN_LEFT == "turn left"
        assert goal.offset_x < 0
        assert goal.offset_x == pytest.approx(-0.35)

    def test_right_of_middle_is_turn_right_with_a_positive_offset(self) -> None:
        goal = read_goal(looked(det("bottle", 0.9, (0.75, 0.4, 0.95, 0.6))),
                         "bottle", "bottle")
        assert goal.seen is True
        assert goal.align == ALIGN_RIGHT == "turn right"
        assert goal.offset_x > 0
        assert goal.offset_x == pytest.approx(0.35)

    def test_near_the_middle_is_centred(self) -> None:
        goal = read_goal(looked(det("bottle", 0.9, (0.4, 0.4, 0.6, 0.6))),
                         "bottle", "bottle")
        assert goal.seen is True
        assert goal.align == ALIGN_CENTRED
        assert goal.offset_x == pytest.approx(0.0)

    def test_a_sighting_carries_the_chosen_items_own_facts(self) -> None:
        # A fresh tracker reassigns sequential ids, so the lone box is track 1.
        snapshot = looked(det("bottle", 0.87, (0.05, 0.4, 0.25, 0.6)))
        goal = read_goal(snapshot, "bottle", "bottle")
        assert goal.seen is True
        # side/height come from where the box sits in the frame thirds.
        assert goal.side == "left"
        assert goal.height == "middle"
        assert goal.track_id == snapshot.find("bottle").track_id == 1
        assert goal.confidence == pytest.approx(0.87)
        # apparent_size is the box's fraction of the frame, nothing more.
        assert goal.apparent_size == pytest.approx(0.20 * 0.20)


class TestAbsentClass:
    def test_a_wanted_class_that_is_not_there_is_not_visible(self) -> None:
        # The frame has a cup; the caller asks for a bottle. That is "not visible",
        # never a sighting and never an invented absence reason.
        snapshot = looked(det("cup", 0.9))
        goal = read_goal(snapshot, "bottle", "bottle")
        assert goal.seen is False
        assert goal.align == ALIGN_NOTHING == "not visible"

    def test_the_absence_reason_is_the_snapshots_own_never_invented(self) -> None:
        empty = looked()
        assert empty.reason == "empty"
        goal = read_goal(empty, "bottle", "bottle")
        assert goal.seen is False
        assert goal.align == ALIGN_NOTHING
        # Passed straight through from the snapshot, not renamed here.
        assert goal.reason == "empty"
        assert goal.reason != "not-in-view"

    def test_an_absent_class_reports_no_position_or_size(self) -> None:
        goal = read_goal(looked(det("cup", 0.9)), "bottle", "bottle")
        assert (goal.offset_x, goal.offset_y) == (0.0, 0.0)
        assert goal.apparent_size == 0.0
        assert goal.confidence == 0.0
        assert goal.track_id is None
        assert (goal.side, goal.height) == ("", "")

    def test_a_weak_box_of_another_class_is_not_a_sighting_of_this_one(self) -> None:
        # Measured on the board 2026-10-20: the CSI eye saw `bird` at 0.40 over a
        # bench with no bottle, and "find the bottle" replied "I am not sure I can
        # see a bottle. Something scored 0.00, which is below what I call a
        # sighting." The snapshot's `low-confidence` is a verdict on the bird; this
        # class has no box at all, so the honest read is an absence.
        snapshot = looked(det("bird", 0.4))
        assert snapshot.reason == "low-confidence"

        goal = read_goal(snapshot, "bottle", "bottle", min_confidence=0.55)

        assert goal.seen is False
        assert goal.reason == "not-in-view"
        assert goal.confidence == 0.0
        # And because it is an absence rather than a near-miss, sweeping the room
        # for the thing is a justified response.
        assert goal.can_sweep is True


class TestBelowGateHonesty:
    def test_a_weak_box_above_the_gate_is_low_confidence_not_absence(self) -> None:
        # One bottle at 0.4, but the caller's speaking gate is 0.5.
        goal = read_goal(looked(det("bottle", 0.4)), "bottle", "bottle",
                         min_confidence=0.5)
        assert goal.seen is False
        # Not an absence: the box is in view, it is simply too weak to speak of.
        assert goal.reason == "low-confidence"
        assert goal.reason not in ("not-in-view", "empty")
        # And it still reports the weak box's own score rather than hiding it.
        assert goal.confidence == pytest.approx(0.4)

    @pytest.mark.parametrize("min_confidence", [0.4, 0.3])
    def test_at_or_below_the_box_score_it_is_a_sighting(self, min_confidence: float) -> None:
        # Same frame, same box; only the gate changed, so the read flips to seen.
        goal = read_goal(looked(det("bottle", 0.4)), "bottle", "bottle",
                         min_confidence=min_confidence)
        assert goal.seen is True
        assert goal.align == ALIGN_CENTRED
        assert goal.confidence == pytest.approx(0.4)


class TestDeadbandOverride:
    def test_a_box_just_off_middle_is_centred_only_under_a_wide_deadband(self) -> None:
        # Same sighting (centre at 0.60, so offset_x = +0.10), three gates.
        snapshot = looked(det("bottle", 0.9, (0.50, 0.4, 0.70, 0.6)))
        wide = read_goal(snapshot, "bottle", "bottle", centre_deadband=0.2)
        narrow_right = read_goal(snapshot, "bottle", "bottle", centre_deadband=0.05)
        assert wide.align == ALIGN_CENTRED
        assert narrow_right.align == ALIGN_RIGHT
        assert narrow_right.offset_x == pytest.approx(0.1)

    def test_a_box_just_off_middle_is_turn_left_under_a_narrow_deadband(self) -> None:
        # Centre at 0.40, so offset_x = -0.10: still centred wide, left when narrow.
        snapshot = looked(det("bottle", 0.9, (0.30, 0.4, 0.50, 0.6)))
        assert read_goal(snapshot, "bottle", "bottle",
                         centre_deadband=0.2).align == ALIGN_CENTRED
        left = read_goal(snapshot, "bottle", "bottle", centre_deadband=0.05)
        assert left.align == ALIGN_LEFT
        assert left.offset_x == pytest.approx(-0.1)


class TestSurestSightingWins:
    def test_the_highest_confidence_box_drives_the_read(self) -> None:
        # Same class twice in one frame: a weak bottle far left and a confident
        # bottle far right. The confident one wins, and its offsets are the ones
        # reported - not the weaker box's.
        snapshot = looked(
            det("bottle", 0.5, (0.05, 0.4, 0.25, 0.6)),
            det("bottle", 0.9, (0.75, 0.4, 0.95, 0.6)),
        )
        goal = read_goal(snapshot, "bottle", "bottle", min_confidence=0.6)
        assert goal.seen is True
        assert goal.confidence == pytest.approx(0.9)
        assert goal.align == ALIGN_RIGHT
        assert goal.offset_x == pytest.approx(0.35)
        assert goal.side == "right"

    def test_the_winning_items_identity_is_carried_not_the_losers(self) -> None:
        # The surest bottle was scripted second, so the tracker gives it id 2.
        snapshot = looked(
            det("bottle", 0.5, (0.05, 0.4, 0.25, 0.6)),
            det("bottle", 0.9, (0.75, 0.4, 0.95, 0.6)),
        )
        goal = read_goal(snapshot, "bottle", "bottle")
        winner = snapshot.find("bottle")
        assert goal.track_id == winner.track_id == 2
        assert goal.apparent_size == pytest.approx(0.20 * 0.20)
