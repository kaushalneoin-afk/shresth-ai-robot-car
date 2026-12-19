"""Tests for Patrolling Mode: voice parsing, dual-camera scene analysis, and commentary."""

from __future__ import annotations

import numpy as np
import pytest

from app.perception.vision.patrol import (
    PatrolObserver,
    _format_item_count,
    _join_phrases,
    detect_door_feature,
    detect_object_color,
    estimate_room_lighting,
    inspect_ground_objects,
    parse_patrol_command,
)


@pytest.mark.parametrize("phrase", [
    "patrol",
    "petrol",
    "petro",
    "pet",
    "pedro",
    "patrolling",
    "petrolling",
    "start patrol",
    "start petrol",
    "start petroling",
    "start patrolling",
    "robot start petro",
    "bedroom",
    "start bedroom",
    "badroom",
    "but rule",
    "start but rule",
    "by clothes",
    "pet roll",
    "start pet roll",
    "petrolling mode",
    "patrolling mode",
    "go petrol",
    "role",
    "start role",
    "leg room",
    "start leg room",
    "head room",
    "toll",
    "the rules",
    "the rule",
    "rules",
])
def test_parse_patrol_command_start(phrase):
    res = parse_patrol_command(phrase)
    assert res is not None
    active, reason = res
    assert active is True
    assert "start" in reason


@pytest.mark.parametrize("phrase", [
    "stop patrol",
    "stop petrol",
    "halt patrol",
    "pause petro",
    "cancel patrol",
    "stop bedroom",
    "stop but rule",
])
def test_parse_patrol_command_stop(phrase):
    res = parse_patrol_command(phrase)
    assert res is not None
    active, reason = res
    assert active is False
    assert "stop" in reason


def test_parse_patrol_unrelated():
    assert parse_patrol_command("hello robot") is None
    assert parse_patrol_command("what is the battery") is None
    assert parse_patrol_command("turn left") is None
    assert parse_patrol_command("what are the rules") is None


def test_detect_door_feature_synthetic():
    # Create 640x480 frame with brown vertical door in the center
    # Brown in BGR roughly: B=30, G=60, R=140
    frame = np.full((480, 640, 3), (200, 200, 200), dtype=np.uint8)  # White/grey background
    # Draw tall door: x=240..400 (w=160), y=80..440 (h=360), aspect = 360/160 = 2.25
    frame[80:440, 240:400] = (25, 65, 135)

    is_door, color, box = detect_door_feature(frame)
    assert is_door is True
    assert color == "brown"
    assert box is not None
    bx, by, bw, bh = box
    assert bh / bw >= 1.3


def test_detect_door_feature_empty():
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    is_door, _, box = detect_door_feature(frame)
    assert is_door is False
    assert box is None


@pytest.mark.parametrize("expected_col, bgr", [
    ("red", (20, 20, 200)),
    ("green", (20, 200, 20)),
    ("blue", (200, 20, 20)),
    ("yellow", (20, 200, 200)),
    ("brown", (25, 60, 120)),
    ("black", (15, 15, 15)),
    ("white", (240, 240, 240)),
    ("grey", (120, 120, 120)),
])
def test_detect_object_color_spectrum(expected_col, bgr):
    patch = np.zeros((80, 80, 3), dtype=np.uint8)
    patch[:, :] = bgr
    detected = detect_object_color(patch)
    assert detected == expected_col


def test_format_item_count():
    assert _format_item_count(1, "bottle", "green") == "one green bottle"
    assert _format_item_count(2, "bottle", "green") == "two green bottles"
    assert _format_item_count(1, "box", "brown") == "one brown box"
    assert _format_item_count(2, "box", "brown") == "two brown boxes"
    assert _format_item_count(3, "pen", "blue") == "three blue pens"
    assert _format_item_count(1, "knife", "") == "one knife"


def test_join_phrases():
    assert _join_phrases([]) == ""
    assert _join_phrases(["one bottle"]) == "one bottle"
    assert _join_phrases(["one bottle", "two boxes"]) == "one bottle and two boxes"
    assert (
        _join_phrases(["one bottle", "two pens", "one phone"])
        == "one bottle, two pens, and one phone"
    )


def test_estimate_room_lighting():
    dim = np.full((100, 100, 3), 20, dtype=np.uint8)
    bright = np.full((100, 100, 3), 220, dtype=np.uint8)
    normal = np.full((100, 100, 3), 120, dtype=np.uint8)

    assert estimate_room_lighting(dim) == "dimly lit"
    assert estimate_room_lighting(bright) == "brightly lit"
    assert estimate_room_lighting(normal) == "normal"


def test_inspect_ground_objects_synthetic():
    # 640x480 frame with light grey background
    frame = np.full((480, 640, 3), 180, dtype=np.uint8)
    # Draw a brown box on the right: x=380..520 (w=140), y=180..320 (h=140), aspect=1.0
    frame[180:320, 380:520] = (25, 60, 120)  # brown in BGR

    result = inspect_ground_objects(frame)
    assert result is not None
    assert result.total_count >= 1
    assert any(o.name == "box" for o in result.objects)
    box_obj = next(o for o in result.objects if o.name == "box")
    assert box_obj.color == "brown"
    assert "box" in result.summary_sentence
    assert "brown" in result.summary_sentence
    assert "Most noticeable" in result.most_noticeable_sentence


class DummyFrame:
    def __init__(self, array, simulated=False):
        self.array = array
        self.simulated = simulated


class DummyStream:
    def __init__(self, ground=None, human=None):
        self._ground = ground
        self._human = human

    def latest(self, role):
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


def test_patrol_observer_suspect_alert():
    spoken = []
    # Unknown face in human camera
    human_arr = np.zeros((480, 640, 3), dtype=np.uint8)
    stream = DummyStream(human=DummyFrame(human_arr))
    reg = DummyRegistry(match_name=None, faces=1)

    observer = PatrolObserver(
        stream_provider=lambda: stream,
        face_registry=reg,
        speak=spoken.append,
        interval_s=1.0,
        announcement_gap_s=5.0,
    )
    alert = observer.observe_once()
    assert alert == "Security alert! Suspect detected in room."
    assert len(spoken) == 1
    assert "Suspect detected" in spoken[0]


def test_patrol_observer_known_person():
    spoken = []
    human_arr = np.zeros((480, 640, 3), dtype=np.uint8)
    stream = DummyStream(human=DummyFrame(human_arr))
    reg = DummyRegistry(match_name="Kaushal", faces=1)

    observer = PatrolObserver(
        stream_provider=lambda: stream,
        face_registry=reg,
        speak=spoken.append,
        interval_s=1.0,
        announcement_gap_s=5.0,
    )
    alert = observer.observe_once()
    assert alert == "Hello Kaushal! Patrolling is active, area secure."
    assert len(spoken) == 1
    assert "Hello Kaushal" in spoken[0]


def test_patrol_observer_door_observation():
    spoken = []
    # Human frame with brown door
    human_arr = np.full((480, 640, 3), (200, 200, 200), dtype=np.uint8)
    human_arr[80:440, 240:400] = (25, 65, 135)
    stream = DummyStream(human=DummyFrame(human_arr))
    reg = DummyRegistry(match_name=None, faces=0)

    observer = PatrolObserver(
        stream_provider=lambda: stream,
        face_registry=reg,
        speak=spoken.append,
        interval_s=1.0,
        announcement_gap_s=0.0,
    )
    msg = observer.observe_once()
    assert msg is not None
    assert "door" in msg.lower()
    assert "brown" in msg.lower()


def test_patrol_observer_ground_counting_and_colors():
    spoken = []
    ground_arr = np.full((480, 640, 3), 180, dtype=np.uint8)
    # Draw brown box in centre
    ground_arr[180:320, 250:390] = (25, 60, 120)
    stream = DummyStream(ground=DummyFrame(ground_arr))
    reg = DummyRegistry(match_name=None, faces=0)

    observer = PatrolObserver(
        stream_provider=lambda: stream,
        face_registry=reg,
        speak=spoken.append,
        interval_s=1.0,
        announcement_gap_s=0.0,
    )
    msg = observer.observe_once()
    assert msg is not None
    assert "Ground camera detects" in msg
    assert "box" in msg
    assert "brown" in msg
    assert len(spoken) == 1


def test_patrol_observer_multi_object_salience_and_counting():
    spoken = []
    # Frame with light grey background
    ground_arr = np.full((480, 640, 3), 180, dtype=np.uint8)
    # 1. Pen on the left (blue: B=200, G=20, R=20)
    ground_arr[100:380, 100:120] = (200, 20, 20)
    # 2. Large Box in the centre (brown: B=25, G=60, R=120)
    ground_arr[150:330, 240:440] = (25, 60, 120)

    stream = DummyStream(ground=DummyFrame(ground_arr))
    observer = PatrolObserver(
        stream_provider=lambda: stream,
        face_registry=DummyRegistry(match_name=None, faces=0),
        speak=spoken.append,
        interval_s=1.0,
        announcement_gap_s=0.0,
    )
    msg = observer.observe_once()
    assert msg is not None
    assert "Ground camera detects" in msg
    assert "objects" in msg
    assert "Most noticeable item" in msg
    # The large box should be the most noticeable item because of larger area & centre position
    assert "box" in msg.lower()


def test_patrol_observer_periodic_intelligent_status():
    spoken = []
    # Empty frames
    ground_arr = np.full((480, 640, 3), 160, dtype=np.uint8)  # grey floor
    human_arr = np.full((480, 640, 3), 210, dtype=np.uint8)   # brightly lit room
    stream = DummyStream(ground=DummyFrame(ground_arr), human=DummyFrame(human_arr))

    observer = PatrolObserver(
        stream_provider=lambda: stream,
        face_registry=DummyRegistry(match_name=None, faces=0),
        speak=spoken.append,
        interval_s=1.0,
        announcement_gap_s=0.0,
    )
    # Fast forward last_spoken_at to trigger periodic status
    observer.last_spoken_at = 0.0
    observer.last_door_announced_at = 1e9  # suppress door check

    status = observer._periodic_patrol_status(
        DummyFrame(human_arr), DummyFrame(ground_arr)
    )
    assert "Patrol status" in status or "Room inspection" in status or "Patrol update" in status
    assert "clear" in status.lower() or "secure" in status.lower()

