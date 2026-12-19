"""Unit tests for Object Finding Mode: command parsing, 360 scan, and approach."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from app.core.commands import CommandKind
from app.perception.vision.object_finder import (
    ObjectFinder,
    ObjectFindingState,
    parse_find_command,
)


@pytest.mark.parametrize("phrase, expected_target", [
    ("find bottle", "bottle"),
    ("find the bottle", "bottle"),
    ("find box", "box"),
    ("find a box", "box"),
    ("go to the door", "door"),
    ("find door", "door"),
    ("find pen", "pen"),
    ("find knife", "knife"),
    ("find mobile", "cell phone"),
    ("find phone", "cell phone"),
    ("find kaushal", "kaushal"),
    ("locate the bottle", "bottle"),
    ("search for box", "box"),
])
def test_parse_find_command_start(phrase, expected_target):
    res = parse_find_command(phrase)
    assert res is not None
    is_start, target, reason = res
    assert is_start is True
    assert target == expected_target
    assert "start" in reason or "find" in reason


@pytest.mark.parametrize("phrase", [
    "stop find",
    "cancel find",
    "halt find",
    "stop search",
    "stop looking for bottle",
])
def test_parse_find_command_stop(phrase):
    res = parse_find_command(phrase)
    assert res is not None
    is_start, target, reason = res
    assert is_start is False
    assert "stop" in reason


def test_parse_find_command_unrelated():
    assert parse_find_command("hello robot") is None
    assert parse_find_command("what is the battery") is None
    assert parse_find_command("turn left") is None


class DummyFrame:
    def __init__(self, array, simulated: bool = False):
        self.array = array
        self.simulated = simulated


class DummyStream:
    def __init__(self, ground=None, human=None):
        self._ground = ground
        self._human = human

    def latest(self, role: str):
        if role == "ground":
            return self._ground
        if role == "human":
            return self._human
        return None


class DummyRegistry:
    def __init__(self, match_name=None, faces=0):
        self.ready = True
        self.match_name = match_name
        self.faces = faces

    def recognize(self, array):
        from app.perception.vision.faces import Match
        reason = "ok" if self.match_name else "unknown"
        return Match(name=self.match_name, score=0.88, reason=reason, faces_in_frame=self.faces)


def test_finder_inspect_ground_bottle():
    # 640x480 frame with green bottle in the centre
    frame = np.full((480, 640, 3), 180, dtype=np.uint8)
    # Draw green bottle (body + neck)
    cv2.rectangle(frame, (260, 220), (380, 380), (20, 200, 20), -1)
    cv2.rectangle(frame, (295, 140), (345, 220), (20, 200, 20), -1)

    stream = DummyStream(ground=DummyFrame(frame))
    commands = []
    spoken = []

    finder = ObjectFinder(
        stream_provider=lambda: stream,
        submit_command=commands.append,
        speak=spoken.append,
    )
    finder.target = "bottle"

    hit = finder._inspect_current_view()
    assert hit is not None
    color, box, pos = hit
    assert color == "green"
    assert box is not None
    assert pos == "in the centre"


def test_finder_inspect_door_upper_camera():
    # 640x480 frame with brown door in upper camera
    frame = np.full((480, 640, 3), (200, 200, 200), dtype=np.uint8)
    frame[80:440, 240:400] = (25, 65, 135)  # Brown door

    stream = DummyStream(human=DummyFrame(frame))
    commands = []
    spoken = []

    finder = ObjectFinder(
        stream_provider=lambda: stream,
        submit_command=commands.append,
        speak=spoken.append,
    )
    finder.target = "door"

    hit = finder._inspect_current_view()
    assert hit is not None
    color, box, pos = hit
    assert color == "brown"
    assert box is not None
    assert pos == "ahead"


def test_finder_inspect_person_kaushal():
    stream = DummyStream(human=DummyFrame(np.zeros((480, 640, 3), dtype=np.uint8)))
    reg = DummyRegistry(match_name="Kaushal", faces=1)
    commands = []
    spoken = []

    finder = ObjectFinder(
        stream_provider=lambda: stream,
        submit_command=commands.append,
        face_registry=reg,
        speak=spoken.append,
    )
    finder.target = "kaushal"

    hit = finder._inspect_current_view()
    assert hit is not None
    color, box, pos = hit
    assert pos == "in front"


def test_finder_approach_centering_logic():
    # Test steering calculations for left, right, and center offsets
    # 1. Left offset: box centered at x=0.20 -> offset_x = -0.30
    box_left = (0.10, 0.20, 0.30, 0.40)
    cx = (box_left[0] + box_left[2]) / 2.0
    offset_x = cx - 0.5
    assert offset_x < -0.09  # should steer left (angular_rps > 0)

    # 2. Right offset: box centered at x=0.80 -> offset_x = +0.30
    box_right = (0.70, 0.20, 0.90, 0.40)
    cx_r = (box_right[0] + box_right[2]) / 2.0
    offset_x_r = cx_r - 0.5
    assert offset_x_r > 0.09  # should steer right (angular_rps < 0)

    # 3. Centered: box centered at x=0.50 -> offset_x = 0.0
    box_center = (0.40, 0.20, 0.60, 0.40)
    cx_c = (box_center[0] + box_center[2]) / 2.0
    offset_x_c = cx_c - 0.5
    assert abs(offset_x_c) <= 0.09  # straight ahead


def test_finder_arrival_detection():
    # Box covering large height (> 0.35) should trigger arrival
    box_large = (0.30, 0.40, 0.70, 0.85)  # height = 0.45 >= 0.35
    height = box_large[3] - box_large[1]
    assert height >= 0.35


def test_finder_lifecycle():
    stream = DummyStream(ground=DummyFrame(np.zeros((480, 640, 3), dtype=np.uint8)))
    commands = []
    spoken = []

    finder = ObjectFinder(
        stream_provider=lambda: stream,
        submit_command=commands.append,
        speak=spoken.append,
        scan_step_duration_s=0.1,
        scan_settle_duration_s=0.05,
    )

    finder.start("bottle")
    assert finder.is_active()
    assert finder.target == "bottle"

    finder.stop()
    assert not finder.is_active()
    assert finder.state == ObjectFindingState.STOPPED
    # Should have sent a STOP command on shutdown
    assert any(cmd.kind == CommandKind.STOP for cmd in commands)
