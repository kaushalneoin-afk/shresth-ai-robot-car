"""Finger counting from hand landmarks: the geometry, and what it may not claim.

These tests use synthetic landmark sets, because the point of this module is that
it needs no model to be checked: a hand is 21 named points, and whether the rule
calls a joint arrangement "three fingers" is pure arithmetic. What the model
returns for a real hand on this board's cameras is a separate, measured question
(`scripts/vision_hands_probe.py`), and no test here pretends to answer it.
"""

from __future__ import annotations

import pytest

from app.perception.vision.landmarks import (
    extended_fingers,
    read_hands,
)

# MediaPipe chain order: 0 wrist, then per finger MCP/PIP/DIP/TIP.
_CHAINS = ((1, 2, 3, 4), (5, 6, 7, 8), (9, 10, 11, 12),
           (13, 14, 15, 16), (17, 18, 19, 20))
_EXTENDED_Y = (0.70, 0.55, 0.42, 0.28)
_CURL_Y = (0.70, 0.58, 0.62, 0.72)


def hand(*, extended: tuple[int, ...] = (1, 2, 3), thumb_out: bool = False,
         ) -> list[tuple[float, float]]:
    """One upright hand with the given finger indices (1=index..4=pinky) out."""
    points: list[tuple[float, float]] = [(0.5, 0.9)] * 21
    columns = (0.30, 0.40, 0.50, 0.60, 0.70)
    for index, chain in enumerate(_CHAINS):
        out = (index == 0 and thumb_out) or index in extended
        rows = _EXTENDED_Y if out else _CURL_Y
        for step, position in enumerate(chain):
            points[position] = (columns[index], rows[step])
    return points


class TestExtendedFingers:
    def test_a_spread_hand_is_counted_by_its_reaches(self) -> None:
        assert extended_fingers(hand(extended=(1, 2, 3, 4))) == 4

    def test_a_fist_reads_as_zero_not_as_a_negative_number(self) -> None:
        assert extended_fingers(hand(extended=())) == 0

    def test_the_thumb_is_counted_when_it_is_reached_out(self) -> None:
        assert extended_fingers(hand(extended=(1, 2), thumb_out=True)) == 3

    def test_z_depth_is_part_of_the_reach(self) -> None:
        # The model's third coordinate is relative depth, and it is the only place
        # a finger aimed at the camera leaves evidence: the same joint arrangement
        # is a curled index in the image plane and a stretched one in three
        # dimensions. Dropping z would read the second hand wrong.
        points = hand(extended=(2, 3, 4))
        points[6] = (0.40, 0.55)   # index knuckle
        points[8] = (0.40, 0.50)   # index tip, same image position either way
        flat = [tuple(point) for point in points]
        deep = [(*point, 0.0) for point in flat]
        deep[8] = (0.40, 0.50, -0.30)
        assert extended_fingers(flat) == 3
        assert extended_fingers(deep) == 4

    def test_an_incomplete_landmark_set_is_not_a_hand(self) -> None:
        assert extended_fingers(hand()[:12]) == 0
        assert extended_fingers([]) == 0
        assert extended_fingers(None) == 0

    def test_a_finger_aimed_at_the_camera_is_counted_down(self) -> None:
        # The documented limitation, asserted so it stays a known limit and not a
        # surprise: foreshortening puts the tip nearer the wrist than the knuckle.
        points = hand(extended=(1, 2, 3, 4))
        points[8] = (0.40, 0.62)   # index tip curled towards the wrist
        assert extended_fingers(points) == 3


class TestReadHands:
    def test_one_hand_is_answered_in_fingers(self) -> None:
        read = read_hands([hand(extended=(1, 2))])
        assert read.hands == 1
        assert read.fingers == 2
        assert read.confident is True
        assert read.spoken() == "I see 2 fingers."

    def test_no_landmarks_is_a_missing_hand_not_zero_fingers(self) -> None:
        read = read_hands([])
        assert read.hands == 0
        assert read.fingers is None
        assert read.reason == "no-hand"
        assert read.confident is False
        assert read.spoken() == "I cannot see a hand."

    def test_two_hands_are_reported_as_two_hands(self) -> None:
        # Totaling them into one number is how a silhouette tier lies: nobody ever
        # asked "how many fingers" meaning the sum of every hand in the room.
        read = read_hands([hand(extended=(1, 2)), hand(extended=(1, 2, 3))])
        assert read.hands == 2
        assert read.fingers is None
        assert read.per_hand == [2, 3]
        assert read.reason == "multiple-hands"
        assert "2 hands" in read.spoken()

    def test_a_truncated_landmark_set_refuses_instead_of_reading_a_fist(
        self,
    ) -> None:
        read = read_hands([hand()[:15]])
        assert read.fingers is None
        assert read.confident is False
        assert read.reason == "incomplete-landmarks"
        assert read.spoken() == "I cannot get a reliable finger count from that."

    def test_a_frame_the_backend_says_is_simulated_stays_labelled(
        self,
    ) -> None:
        read = read_hands([hand(extended=(1,))], simulated=True)
        assert read.simulated is True

    def test_an_empty_hand_entry_is_not_a_hand(self) -> None:
        assert read_hands([[]]).reason == "no-hand"


@pytest.mark.parametrize("count", [0, 1, 2, 3, 4])
def test_every_countable_finger_number_is_reachable(count: int) -> None:
    """The rule can express each answer the bench will ask for, 0 through 4."""
    fingers = tuple(range(1, count + 1))
    assert extended_fingers(hand(extended=fingers)) == count
