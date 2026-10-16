"""Tests for the numpy finger counter (synthetic silhouettes, no camera).

These prove the geometry and the honesty rules. They do NOT prove real-hand
accuracy on the bench camera: that needs a person at the robot, and until it is
run the real-hand numbers stay marked UNVERIFIED (AGENTS.md truthfulness).
"""

from __future__ import annotations

import numpy as np
import pytest

from app.perception.vision.hands import (
    FingerCounter,
    HandRead,
    finger_profile,
    raw_finger_count,
    row_runs,
    skin_mask,
)

SKIN_BGR = (150, 170, 210)  # Cr ~150, Cb ~112: inside the skin range
BACKGROUND_BGR = (140, 90, 60)  # a cool wall: outside the range


def synthetic_hand(
    fingers: int,
    *,
    size: int = 240,
    palm_radius: int = 45,
    finger_length: int = 90,
    finger_width: int = 12,
    spacing: int = 18,
) -> np.ndarray:
    """A skin-coloured palm disc with N upright rectangular fingers."""
    image = np.zeros((size, size, 3), dtype=np.uint8)
    image[:, :] = BACKGROUND_BGR
    centre_y, centre_x = size // 2 + 20, size // 2
    rows, cols = np.mgrid[0:size, 0:size]
    palm = (cols - centre_x) ** 2 + (rows - centre_y) ** 2 <= palm_radius ** 2
    image[palm] = SKIN_BGR
    for index in range(fingers):
        offset = index - (fingers - 1) / 2.0
        left = int(centre_x + offset * spacing - finger_width / 2)
        image[centre_y - finger_length : centre_y - 8, left : left + finger_width] = SKIN_BGR
    return image


def test_skin_mask_finds_the_hand_and_not_the_wall():
    mask = skin_mask(synthetic_hand(3))

    fraction = mask.sum() / mask.size
    assert 0.05 < fraction < 0.4
    # The wall occupies most of the frame and must stay out of the mask.
    assert mask[0, 0] == False  # noqa: E712


def test_a_non_skin_scene_has_no_mask_at_all():
    image = np.zeros((100, 100, 3), dtype=np.uint8)
    image[:, :] = BACKGROUND_BGR

    assert skin_mask(image).sum() == 0


def test_row_runs_counts_separate_protrusions():
    row = np.array([0, 1, 1, 0, 0, 1, 0, 1, 1, 1], dtype=bool)

    assert row_runs(row) == [(1, 3), (5, 6), (7, 10)]


@pytest.mark.parametrize("fingers", [1, 2, 3, 4, 5])
def test_raw_count_reads_one_to_five_fingers(fingers):
    count, reason = raw_finger_count(skin_mask(synthetic_hand(fingers)))

    assert reason == "ok"
    assert count == fingers


def test_an_empty_scene_is_no_hand():
    blank = np.zeros((200, 200, 3), dtype=np.uint8)
    blank[:, :] = BACKGROUND_BGR

    count, reason = raw_finger_count(skin_mask(blank))

    assert count is None
    assert reason == "no-hand"


def test_a_tiny_skin_blob_is_no_hand_not_a_result():
    image = np.zeros((400, 400, 3), dtype=np.uint8)
    image[:, :] = BACKGROUND_BGR
    image[10:20, 10:20] = SKIN_BGR

    count, reason = raw_finger_count(skin_mask(image))

    assert count is None
    assert reason == "no-hand"


def test_a_single_blob_without_fingers_reads_one():
    image = np.zeros((240, 240, 3), dtype=np.uint8)
    image[:, :] = BACKGROUND_BGR
    rows, cols = np.mgrid[0:240, 0:240]
    image[(cols - 120) ** 2 + (rows - 120) ** 2 <= 60 ** 2] = SKIN_BGR

    count, reason = raw_finger_count(skin_mask(image))

    assert (count, reason) == (1, "ok")


def test_six_protrusions_are_refused_rather_than_clipped():
    count, reason = raw_finger_count(skin_mask(synthetic_hand(6)))

    assert count is None
    assert reason == "too-many-edges"


def test_a_one_row_spike_is_unstable_not_a_count():
    mask = np.zeros((120, 120), dtype=bool)
    mask[60, 20:100] = True  # the palm line
    mask[30, 55:57] = True  # a single noisy row above it

    count, reason = raw_finger_count(mask, min_area_fraction=0.001)

    assert count is None
    assert reason == "unstable"


def test_finger_profile_only_looks_above_the_palm_line():
    profile = finger_profile(skin_mask(synthetic_hand(3)))

    assert max(profile) == 3
    assert profile[-1] == 1  # the row just below the palm is one wide run


def test_counter_waits_for_agreement_before_naming_a_number():
    counter = FingerCounter(window=5, agreement=3)

    first = counter.observe(synthetic_hand(4))

    assert first.fingers is None
    assert first.reason == "unstable"
    assert first.confidence < 0.5

    for _ in range(2):
        read = counter.observe(synthetic_hand(4))
    assert read.fingers == 4
    assert read.reason == "ok"
    assert read.confidence == pytest.approx(1.0)


def test_counter_says_no_hand_rather_than_zero():
    counter = FingerCounter(window=3, agreement=2)
    blank = np.zeros((200, 200, 3), dtype=np.uint8)
    blank[:, :] = BACKGROUND_BGR

    for _ in range(2):
        read = counter.observe(blank)

    assert read.present is False
    assert read.fingers is None
    assert read.spoken() == "I cannot see a hand."


def test_counter_treats_a_missing_frame_as_no_data():
    counter = FingerCounter()

    read = counter.observe(None)

    assert read.fingers is None
    assert read.reason == "no-frame"


def test_counter_reports_a_changed_pose_as_unstable():
    counter = FingerCounter(window=4, agreement=3)

    for _ in range(2):
        counter.observe(synthetic_hand(2))
    for _ in range(2):
        read = counter.observe(synthetic_hand(5))

    assert read.fingers is None
    assert read.reason == "unstable"


def test_reset_forgets_the_previous_pose():
    counter = FingerCounter(window=3, agreement=3)
    for _ in range(3):
        counter.observe(synthetic_hand(3))
    counter.reset()

    assert counter.reading().fingers is None


def test_simulated_frames_stay_labelled():
    counter = FingerCounter(window=1, agreement=1)

    read = counter.observe(synthetic_hand(2), simulated=True)

    assert read.simulated is True


def test_hand_read_spoken_phrases():
    assert HandRead(True, 3, 0.8, "ok").spoken() == "I see 3 fingers."
    assert HandRead(False, None, 0.0, "no-hand").spoken() == "I cannot see a hand."
    assert HandRead(True, None, 0.4, "unstable").spoken() == (
        "I cannot get a reliable finger count from that."
    )
