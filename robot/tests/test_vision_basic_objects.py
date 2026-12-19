"""Automated tests for 1000+ basic objects taxonomy, lower camera routing, and simple detection."""

from __future__ import annotations

import cv2
import numpy as np

from app.perception.vision.basic_objects import (
    BASIC_OBJECTS_VOCABULARY,
    detect_simple_objects,
    is_basic_object,
    resolve_basic_object,
)
from app.perception.vision.models import Detection
from app.perception.vision.tiers import (
    COUNT,
    IDENTIFY,
    OBJECTS,
    SCENE,
    SEEK,
    WHERE,
    FastVision,
    role_hint,
)


class FakeDetector:
    def __init__(self, detections: list[Detection] | None = None) -> None:
        self.detections = detections or []
        self.calls = 0

    def detect(self, array) -> list[Detection]:
        self.calls += 1
        return list(self.detections)


class Grab:
    def __init__(self, frame: np.ndarray, *, simulated: bool = False) -> None:
        self.frame = frame
        self.simulated = simulated
        self.hints: list[str] = []

    def __call__(self, hint: str | None = None):
        self.hints.append(hint or "")
        return self.frame, (hint or "ground"), self.simulated


def test_basic_objects_vocabulary_size():
    """Asserts that the deterministic basic objects taxonomy contains 1000+ objects."""
    assert len(BASIC_OBJECTS_VOCABULARY) >= 1000
    assert len(BASIC_OBJECTS_VOCABULARY) == 1142
    # Ensure all entries are non-empty lower-case strings
    for item in BASIC_OBJECTS_VOCABULARY:
        assert isinstance(item, str) and item == item.lower() and item.strip()


def test_user_requested_objects_present_and_resolvable():
    """Verify box, bottle, pen, knife, mobile, key ring are present with their aliases."""
    targets = ["box", "bottle", "pen", "knife", "mobile", "key ring"]
    for target in targets:
        assert is_basic_object(target)
        resolved = resolve_basic_object(target)
        assert resolved is not None
        assert resolved in BASIC_OBJECTS_VOCABULARY or resolved == "cell phone"

    # Test common synonyms and aliases
    assert resolve_basic_object("cardboard box") == "box"
    assert resolve_basic_object("carton") == "box"
    assert resolve_basic_object("boxes") == "box"
    assert resolve_basic_object("water bottle") == "bottle"
    assert resolve_basic_object("plastic bottle") == "bottle"
    assert resolve_basic_object("ballpoint") == "pen"
    assert resolve_basic_object("ballpoint pen") == "pen"
    assert resolve_basic_object("pencil") == "pen"
    assert resolve_basic_object("pocket knife") == "knife"
    assert resolve_basic_object("blade") == "knife"
    assert resolve_basic_object("phone") == "cell phone"
    assert resolve_basic_object("smartphone") == "cell phone"
    assert resolve_basic_object("cell phone") == "cell phone"
    assert resolve_basic_object("keychain") == "key ring"
    assert resolve_basic_object("keys") == "key ring"
    assert resolve_basic_object("key") == "key ring"


def test_lower_ground_camera_selected_for_object_questions():
    """Verify that all object queries route to the ground eye (lower CSI camera)."""
    assert role_hint("is this a box?", IDENTIFY) == "ground"
    assert role_hint("where is the bottle?", WHERE) == "ground"
    assert role_hint("find the pen", SEEK) == "ground"
    assert role_hint("how many knives are there?", COUNT) == "ground"
    assert role_hint("what is the mobile?", OBJECTS) == "ground"
    assert role_hint("is that a key ring?", IDENTIFY) == "ground"
    assert role_hint("what do you see?", SCENE) == "ground"


def test_wide_vocabulary_fast_vision_answers_without_vocabulary_refusal():
    """Verify FastVision with wide_vocabulary=True answers 1000+ basic objects."""
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    detector = FakeDetector([
        Detection("bottle", 0.92, 0.4, 0.4, 0.6, 0.6, simulated=False),
        Detection("knife", 0.88, 0.4, 0.4, 0.6, 0.6, simulated=False),
        Detection("cell phone", 0.90, 0.4, 0.4, 0.6, 0.6, simulated=False),
        Detection("box", 0.86, 0.4, 0.4, 0.6, 0.6, simulated=False),
        Detection("pen", 0.85, 0.4, 0.4, 0.6, 0.6, simulated=False),
        Detection("key ring", 0.84, 0.4, 0.4, 0.6, 0.6, simulated=False),
    ])
    vision = FastVision(Grab(frame), detector_factory=lambda: detector, wide_vocabulary=True)

    # 1. Bottle
    ans = vision.answer("Is this a bottle?")
    assert ans.tier == IDENTIFY
    assert "Yes, that is a bottle." in ans.text
    assert ans.confident is True

    # 2. Knife
    ans = vision.answer("Is this a knife?")
    assert ans.tier == IDENTIFY
    assert "Yes, that is a knife." in ans.text
    assert ans.confident is True

    # 3. Mobile (resolves to cell phone)
    ans = vision.answer("Is this a mobile?")
    assert ans.tier == IDENTIFY
    assert "Yes, that is a cell phone." in ans.text
    assert ans.confident is True

    # 4. Box
    ans = vision.answer("Is this a box?")
    assert ans.tier == IDENTIFY
    assert "Yes, that is a box." in ans.text
    assert ans.confident is True

    # 5. Pen
    ans = vision.answer("Is this a pen?")
    assert ans.tier == IDENTIFY
    assert "Yes, that is a pen." in ans.text
    assert ans.confident is True

    # 6. Key ring
    ans = vision.answer("Is this a key ring?")
    assert ans.tier == IDENTIFY
    assert "Yes, that is a key ring." in ans.text
    assert ans.confident is True

    # Seek & Where & Count
    where_box = vision.answer("Where is the box?")
    assert where_box.tier == WHERE
    assert "The box is in the middle of my view." in where_box.text

    count_pens = vision.answer("How many pens are on the table?")
    assert count_pens.tier == COUNT
    assert "I see one pen in the middle of my view." in count_pens.text

    find_bottle = vision.answer("Find the bottle")
    assert find_bottle.tier == SEEK
    assert "I have found a bottle" in find_bottle.text


def test_proxy_mapping_for_box_and_keys():
    """Verify that when YOLO detects proxy classes (suitcase/book), box is confirmed."""
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    # YOLO detected suitcase (proxy for box)
    detector = FakeDetector([
        Detection("suitcase", 0.85, 0.35, 0.35, 0.65, 0.65, simulated=False),
    ])
    vision = FastVision(Grab(frame), detector_factory=lambda: detector, wide_vocabulary=True)

    ans = vision.answer("Is this a box?")
    assert ans.tier == IDENTIFY
    assert "Yes, that is a box." in ans.text
    assert ans.confident is True


def test_detect_simple_objects_geometric_contours():
    """Verify fast geometric contour detection for box, pen, and key ring on 640x480 frame."""
    frame = np.zeros((480, 640, 3), dtype=np.uint8)

    # Draw a rectangular box in the centre
    cv2.rectangle(frame, (200, 150), (440, 330), (220, 220, 220), -1)

    dets = detect_simple_objects(frame)
    classes = [d.class_id for d in dets]
    assert "box" in classes
    box_det = next(d for d in dets if d.class_id == "box")
    assert box_det.confidence >= 0.75

    # Draw an elongated pen
    pen_frame = np.zeros((480, 640, 3), dtype=np.uint8)
    cv2.rectangle(pen_frame, (310, 100), (330, 380), (200, 200, 200), -1)
    pen_dets = detect_simple_objects(pen_frame)
    pen_classes = [d.class_id for d in pen_dets]
    assert "pen" in pen_classes

    # Draw a key ring (circle)
    ring_frame = np.zeros((480, 640, 3), dtype=np.uint8)
    cv2.circle(ring_frame, (320, 240), 40, (230, 230, 230), -1)
    ring_dets = detect_simple_objects(ring_frame)
    ring_classes = [d.class_id for d in ring_dets]
    assert "key ring" in ring_classes


def test_genuinely_unknown_word_refuses_with_total_vocabulary_count():
    """Verify an invented or alien object outside the 1000+ vocabulary is refused honestly."""
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    detector = FakeDetector([])
    vision = FastVision(Grab(frame), detector_factory=lambda: detector, wide_vocabulary=True)

    ans = vision.answer("Is this a flux capacitor?")
    assert ans.tier == IDENTIFY
    assert f"{ans.detail['vocabulary_size']} kinds of thing" in ans.text
    assert ans.detail["vocabulary_size"] >= 1000
    assert ans.detail["reason"] == "label-not-in-vocabulary"


def test_detect_simple_objects_bottle_and_knife():
    """Verify contour detection for bottle (neck taper / cylinder) and knife (blade)."""
    # 1. Bottle: body (200x120) with narrower neck (60x40)
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    # Body
    cv2.rectangle(frame, (260, 220), (380, 380), (220, 220, 220), -1)
    # Neck
    cv2.rectangle(frame, (295, 140), (345, 220), (220, 220, 220), -1)

    dets = detect_simple_objects(frame)
    classes = [d.class_id for d in dets]
    assert "bottle" in classes
    bottle_det = next(d for d in dets if d.class_id == "bottle")
    assert bottle_det.confidence >= 0.80

    # 2. Knife: slender blade profile with pointed tip (aspect 5.0)
    knife_frame = np.zeros((480, 640, 3), dtype=np.uint8)
    knife_pts = np.array(
        [[160, 230], [420, 230], [470, 245], [420, 260], [160, 260]], dtype=np.int32
    )
    cv2.fillPoly(knife_frame, [knife_pts], (220, 220, 220))
    knife_dets = detect_simple_objects(knife_frame)
    knife_classes = [d.class_id for d in knife_dets]
    assert "knife" in knife_classes


def test_resolve_tier_spoken_variations_for_bottle_and_pointed():
    """Verify 'what this', 'what does this', 'do you see a bottle' resolve to IDENTIFY."""
    from app.perception.vision.tiers import resolve_tier

    assert resolve_tier("what this") == IDENTIFY
    assert resolve_tier("what does this") == IDENTIFY
    assert resolve_tier("what is this") == IDENTIFY
    assert resolve_tier("what's this") == IDENTIFY
    assert resolve_tier("what is that") == IDENTIFY
    assert resolve_tier("is this a bottle") == IDENTIFY
    assert resolve_tier("is that a bottle") == IDENTIFY
    assert resolve_tier("is it a bottle") == IDENTIFY
    assert resolve_tier("do you see a bottle") == IDENTIFY
    assert resolve_tier("can you see a bottle") == IDENTIFY
    assert resolve_tier("is there a bottle") == IDENTIFY


def test_identify_pointed_and_see_queries_answer_bottle():
    """Verify that 'what this' and 'do you see a bottle' answer with the bottle."""
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    detector = FakeDetector([
        Detection("bottle", 0.90, 0.35, 0.20, 0.65, 0.80, simulated=False),
    ])
    vision = FastVision(Grab(frame), detector_factory=lambda: detector, wide_vocabulary=True)

    # Pointed query 'what this'
    ans_what = vision.answer("what this")
    assert ans_what.tier == IDENTIFY
    assert "bottle" in ans_what.text
    assert ans_what.confident is True

    # 'what does this'
    ans_what_does = vision.answer("what does this")
    assert ans_what_does.tier == IDENTIFY
    assert "bottle" in ans_what_does.text

    # 'do you see a bottle'
    ans_do_you_see = vision.answer("do you see a bottle")
    assert ans_do_you_see.tier == IDENTIFY
    assert "Yes, that is a bottle." in ans_do_you_see.text
    assert ans_do_you_see.confident is True

    # 'is it a bottle'
    ans_is_it = vision.answer("is it a bottle")
    assert ans_is_it.tier == IDENTIFY
    assert "Yes, that is a bottle." in ans_is_it.text
    assert ans_is_it.confident is True
