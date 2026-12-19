"""Face identities and the greeting state machine.

Nothing here loads an ONNX model or touches a camera: the board's OpenCV and the
dev host's do not expose the same face API, and the rules worth breaking are all
pure state. Model-backed behaviour is measured on the bench and recorded in
docs/VISION_BENCH.md instead of asserted from a synthetic frame.
"""

from __future__ import annotations

import logging
import os
import sys

import pytest

from app.perception.vision.faces import (
    DEFAULT_FACE_AREA_TIE_RATIO,
    FaceBox,
    FaceGreeter,
    FaceRegistry,
    Greeter,
    Match,
    discover_identities,
    face_box,
    face_center,
    identity_from_filename,
    select_primary_face,
)

# -- identities come from filenames --------------------------------------- #

@pytest.mark.parametrize(("filename", "expected"), [
    ("ram.jpg", "Ram"),
    ("amit.png", "Amit"),
    ("A.JPEG", "A"),
    ("aman sir.png", "Aman Sir"),
    ("kaushal_pandey.jpeg", "Kaushal Pandey"),
    ("  nitin  .jpg", "Nitin"),
    ("sameer.JPG", "Sameer"),
    ("o'brien.png", "O'Brien"),
])
def test_name_comes_from_the_stem(filename, expected):
    assert identity_from_filename(filename) == expected


def test_directory_is_scanned_not_hardcoded(tmp_path):
    for name in ("ram.jpg", "SHYAM.png", "notes.txt", ".hidden.jpg"):
        (tmp_path / name).write_bytes(b"x")
    identities, skipped = discover_identities(str(tmp_path))
    # Order is by filename, so the same folder always encodes the same way.
    assert [i.name for i in identities] == ["Shyam", "Ram"]
    assert {i.path for i in identities} == {str(tmp_path / "ram.jpg"),
                                            str(tmp_path / "SHYAM.png")}
    assert skipped == ["unsupported-file: notes.txt"], "a dotfile is not a person"


def test_missing_directory_is_a_reason_not_an_exception(tmp_path):
    identities, skipped = discover_identities(str(tmp_path / "nope"))
    assert identities == []
    assert skipped[0].startswith("missing-directory:")


def test_duplicate_stems_keep_one_and_say_so(tmp_path):
    (tmp_path / "ram.jpg").write_bytes(b"x")
    (tmp_path / "ram.png").write_bytes(b"y")
    identities, skipped = discover_identities(str(tmp_path))
    assert [i.name for i in identities] == ["Ram"]
    assert any(s.startswith("duplicate-name:") for s in skipped)


def test_unsupported_extensions_are_skipped(tmp_path):
    (tmp_path / "ram.gif").write_bytes(b"x")
    (tmp_path / "ram.bmp").write_bytes(b"x")
    identities, skipped = discover_identities(str(tmp_path))
    assert identities == []
    assert len(skipped) == 2


# -- one appearance, one greeting ----------------------------------------- #

class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _known(name, score=0.95):
    return Match(name, score, "ok", faces_in_frame=1)


def test_first_sighting_greets_once_then_stays_quiet():
    clock = Clock()
    greeter = Greeter(cooldown_s=20.0, reentry_s=5.0, now=clock)
    assert greeter.observe(_known("Ram")) == "नमस्ते Ram!"
    for _ in range(20):
        clock.t += 0.5
        assert greeter.observe(_known("Ram")) is None
    assert greeter.greetings == 1


def test_greeting_template_custom():
    clock = Clock()
    greeter = Greeter(
        cooldown_s=20.0,
        reentry_s=5.0,
        greeting_template="Hello {name}!",
        now=clock,
    )
    assert greeter.observe(_known("Kaushal")) == "Hello Kaushal!"


def test_greeting_template_malformed_fallback():
    clock = Clock()
    greeter = Greeter(
        cooldown_s=20.0,
        reentry_s=5.0,
        greeting_template="Hello {unknown_variable}!",
        now=clock,
    )
    assert greeter.observe(_known("Kaushal")) == "Hello Kaushal!"


def test_a_different_person_is_greeted_after_the_cooldown():
    clock = Clock()
    greeter = Greeter(cooldown_s=20.0, reentry_s=5.0, now=clock)
    assert greeter.observe(_known("Ram")) == "नमस्ते Ram!"
    assert greeter.observe(_known("Amit")) is None, "inside the cooldown"
    clock.t += 21.0
    assert greeter.observe(_known("Amit")) == "नमस्ते Amit!"


def test_leaving_and_returning_repeats_the_greeting():
    clock = Clock()
    greeter = Greeter(cooldown_s=20.0, reentry_s=5.0, now=clock)
    assert greeter.observe(_known("Ram")) == "नमस्ते Ram!"
    clock.t += 21.0
    for _ in range(3):
        greeter.observe(Match(None, 0.0, "no-face"))
        clock.t += 3.0
    assert greeter.current is None, "gone long enough to have left"
    assert greeter.observe(_known("Ram")) == "नमस्ते Ram!"


def test_quick_reentry_greets_immediately():
    clock = Clock()
    greeter = Greeter(
        cooldown_s=3.0,
        reentry_s=1.0,
        greeting_template="Hello {name}!",
        now=clock,
    )
    assert greeter.observe(_known("Kaushal")) == "Hello Kaushal!"
    clock.t += 2.0
    greeter.observe(Match(None, 0.0, "no-face"))
    clock.t += 1.5  # gone longer than reentry_s=1.0, and 3.5s total >= cooldown_s=3.0
    assert greeter.observe(_known("Kaushal")) == "Hello Kaushal!"


def test_continuous_presence_repeats_after_repeat_interval():
    clock = Clock()
    greeter = Greeter(
        cooldown_s=3.0,
        reentry_s=1.0,
        repeat_s=12.0,
        greeting_template="Hello {name}!",
        now=clock,
    )
    assert greeter.observe(_known("Kaushal")) == "Hello Kaushal!"
    clock.t += 5.0
    assert greeter.observe(_known("Kaushal")) is None, "inside repeat_s window"
    clock.t += 8.0  # total 13s >= repeat_s=12.0
    assert greeter.observe(_known("Kaushal")) == "Hello Kaushal!"


def test_one_blurred_frame_does_not_count_as_leaving():
    clock = Clock()
    greeter = Greeter(cooldown_s=20.0, reentry_s=5.0, now=clock)
    greeter.observe(_known("Ram"))
    clock.t += 21.0
    greeter.observe(Match(None, 0.0, "no-face"))
    clock.t += 2.0
    assert greeter.current == "Ram"
    assert greeter.observe(_known("Ram")) is None


def test_unknown_person_stays_silent_by_default():
    greeter = Greeter(now=Clock())
    assert greeter.observe(Match(None, 0.42, "unknown")) is None


def test_unknown_person_can_ask_to_be_enrolled():
    greeter = Greeter(greet_unknown=True, now=Clock())
    assert greeter.observe(Match(None, 0.42, "unknown")) == \
        "नमस्ते! मुझे अभी आपकी पहचान नहीं हुई है"


def test_no_face_never_triggers_the_unknown_line():
    greeter = Greeter(greet_unknown=True, now=Clock())
    assert greeter.observe(Match(None, 0.0, "no-face")) is None


# -- unavailable is reported, never faked --------------------------------- #

def test_missing_models_report_unavailable(tmp_path):
    (tmp_path / "ram.jpg").write_bytes(b"x")
    registry = FaceRegistry(directory=str(tmp_path), detector_path="",
                            recogniser_path=str(tmp_path / "absent.onnx"))
    report = registry.load()
    assert registry.ready is False
    assert report["identities"] == 0
    assert registry.load_error.startswith("missing-model:")
    match = registry.recognize(object())
    assert match.name is None and match.reason.startswith("missing-model:")


# -- the watcher thread ---------------------------------------------------- #

class _FakeStream:
    def __init__(self, frame):
        self.frame = frame

    def latest(self, role):
        assert role == "human", "the ground role belongs to driving"
        return self.frame


class _FakeFrame:
    def __init__(self, simulated=False):
        self.simulated = simulated
        self.array = "pixels"


class _FakeRegistry:
    ready = True
    load_error = ""
    threshold = 0.8
    report = {"identities": 1, "faces_seen": {"Ram": 1}}

    def __init__(self, match):
        self.match = match
        self.calls = 0

    def recognize(self, frame):
        self.calls += 1
        return self.match


def _greeter(frame, match, spoken):
    registry = _FakeRegistry(match)
    greeter = FaceGreeter(registry=registry,
                          stream_provider=lambda: _FakeStream(frame),
                          speak=spoken.append, interval_s=0.2,
                          greeter=Greeter(cooldown_s=20.0, reentry_s=5.0))
    return greeter, registry


def test_a_simulated_frame_is_never_greeted():
    spoken = []
    greeter, registry = _greeter(_FakeFrame(simulated=True), _known("Ram"), spoken)
    assert greeter.poll_once() is None
    assert spoken == [] and registry.calls == 0
    assert greeter.stats.simulated_skipped == 1


def test_a_real_frame_greets_once_across_repeated_polls():
    spoken = []
    greeter, registry = _greeter(_FakeFrame(), _known("Ram"), spoken)
    greeter.poll_once()
    greeter.poll_once()
    greeter.poll_once()
    assert spoken == ["नमस्ते Ram!"]
    assert registry.calls == 3
    assert greeter.stats.greeted == 1


def test_unknown_face_speaks_nothing():
    spoken = []
    greeter, _ = _greeter(_FakeFrame(), Match(None, 0.3, "unknown"), spoken)
    greeter.poll_once()
    assert spoken == [] and greeter.stats.unknown == 1


def test_the_best_below_threshold_score_is_kept_for_calibration():
    # The threshold may only be called validated against a live number, so the
    # watcher has to remember the closest it saw a face to an identity.
    greeter, _ = _greeter(_FakeFrame(), Match(None, 0.62, "unknown"), [])
    greeter.poll_once()
    greeter.registry.match = Match(None, 0.41, "unknown")
    greeter.poll_once()
    assert greeter.stats.best_unknown_score == pytest.approx(0.62)


def test_a_missing_frame_is_not_counted_as_an_empty_room():
    greeter = FaceGreeter(registry=_FakeRegistry(_known("Ram")),
                          stream_provider=lambda: None, speak=lambda t: None,
                          interval_s=0.2)
    greeter.poll_once()
    assert greeter.stats.no_frame == 1
    assert greeter.stats.polls == 0 and greeter.stats.no_face == 0


def test_a_spoken_greeting_is_written_to_the_journal(caplog):
    # The operator verifies a greeting by ear, but the journal is the only record
    # that one was ever decided; without it a silent feature looks like a quiet
    # room.
    greeter, _ = _greeter(_FakeFrame(), _known("Ram"), [])
    with caplog.at_level(logging.INFO, logger="robot.faces"):
        greeter.poll_once()
    assert "नमस्ते Ram!" in caplog.text


def test_a_broken_stream_does_not_kill_the_watcher():
    def boom():
        raise RuntimeError("camera went away")

    greeter = FaceGreeter(registry=_FakeRegistry(_known("Ram")),
                          stream_provider=boom, speak=lambda t: None,
                          interval_s=0.05)
    greeter.start()
    try:
        import time
        time.sleep(0.3)
        assert greeter._thread.is_alive(), "the watcher survived the failure"
        assert greeter.stats.errors > 0
    finally:
        greeter.stop()


def test_status_reports_the_load_verdict():
    spoken = []
    greeter, _ = _greeter(_FakeFrame(), _known("Ram"), spoken)
    status = greeter.status()
    assert status["ready"] is True and status["threshold"] == 0.8
    assert status["identities"] == 1 and status["current"] is None


def test_the_shipped_face_defaults_are_off_and_local():
    # Asserted on the model, not `load_robot_config()`: the file on disk belongs
    # to whichever bench is running the suite and an operator turning the feature
    # on must not read as a failed test.
    from app.config.models import FaceGreetingConfig

    default = FaceGreetingConfig()
    assert default.enabled is False
    # Camera-domain enrolments, deliberately. A phone photo of the same face
    # scores 0.24-0.38 against this USB sensor, so a default pointing back at
    # `person/` would ship a greeter that never greets.
    assert default.reference_dir == "person_live"
    assert default.threshold == pytest.approx(0.80)
    assert default.greet_unknown is False
    assert default.cooldown_s > default.interval_s
    # The multi-face tie ratio is a documented, sane, resolution-independent
    # fraction that matches the module mirror shipped with the code.
    assert 0.0 <= default.face_area_tie_ratio < 1.0
    assert default.face_area_tie_ratio == pytest.approx(DEFAULT_FACE_AREA_TIE_RATIO)


# -- one subject per frame, chosen deterministically ---------------------- #

def _row(x, y, w, h, score):
    """A stand-in for one cv2.FaceDetectorYN row (>=15 floats)."""
    row = [0.0] * 15
    row[0], row[1], row[2], row[3], row[14] = x, y, w, h, score
    return row


def test_face_box_reads_the_documented_columns():
    box = face_box(_row(10, 20, 30, 40, 0.7))
    assert box == FaceBox(10.0, 20.0, 30.0, 40.0, 0.7)
    assert box.area == pytest.approx(1200.0)


def test_single_face_is_returned_unchanged():
    rows = [_row(0, 0, 50, 50, 0.9)]
    assert select_primary_face(rows) is rows[0]


def test_largest_face_wins():
    small = _row(0, 0, 10, 10, 0.99)     # area 100
    large = _row(0, 0, 100, 100, 0.60)   # area 10000, far less confident
    # The large box is outside the tie band, so its low confidence cannot lose
    # the pick to a tiny background face.
    assert select_primary_face([small, large]) is large


def test_no_input_is_no_winner():
    assert select_primary_face([]) is None
    assert select_primary_face(None) is None


def test_winner_is_independent_of_detection_order():
    a = _row(300, 300, 100, 100, 0.7)  # largest area
    b = _row(0, 0, 90, 90, 0.7)
    c = _row(10, 10, 20, 20, 0.7)
    for order in ([a, b, c], [c, b, a], [b, c, a], [a, c, b]):
        assert select_primary_face(order) is a


def test_area_ties_break_on_detector_confidence():
    # Two faces inside the tie band (areas 10000 vs 9600 = 4% apart), the
    # slightly smaller but far more confident one is the honest subject.
    lower_conf = _row(0, 0, 100, 100, 0.61)   # area 10000
    higher_conf = _row(200, 200, 96, 100, 0.99)  # area 9600, within band
    assert select_primary_face([lower_conf, higher_conf]) is higher_conf


def test_confidence_ties_break_on_geometry_topmost_leftmost():
    # Identical area and confidence: winner is the topmost, then leftmost box,
    # which is stable no matter how the list is shuffled.
    top_left = _row(0, 0, 100, 100, 0.8)
    lower = _row(0, 500, 100, 100, 0.8)
    right = _row(500, 0, 100, 100, 0.8)
    for order in ([top_left, lower, right], [right, lower, top_left]):
        assert select_primary_face(order) is top_left


def test_tie_band_is_configurable():
    big = _row(0, 0, 100, 100, 0.55)      # area 10000
    close = _row(0, 0, 97, 100, 0.99)     # area 9700, 3% below
    # Wide band: the confident, near-equal face wins.
    assert select_primary_face([big, close], area_tie_ratio=0.05) is close
    # No band: strictly largest wins regardless of confidence.
    assert select_primary_face([big, close], area_tie_ratio=0.0) is big


def test_registry_stores_the_tie_ratio_from_config():
    registry = FaceRegistry(directory="person", detector_path="",
                            recogniser_path="", area_tie_ratio=0.11)
    assert registry.area_tie_ratio == pytest.approx(0.11)
    # And the default mirrors the shipped config value.
    assert FaceRegistry(directory="x", detector_path="",
                        recogniser_path="").area_tie_ratio == \
        pytest.approx(DEFAULT_FACE_AREA_TIE_RATIO)


def test_live_multi_face_frame_is_counted_but_greets_one():
    # Two people in front of the robot: exactly one greeting decision, and the
    # fact that the camera chose between them is exposed in the stats.
    spoken = []
    match = Match("Ram", 0.95, "ok", faces_in_frame=3)
    greeter, _ = _greeter(_FakeFrame(), match, spoken)
    greeter.poll_once()
    assert spoken == ["नमस्ते Ram!"]
    assert greeter.stats.multi_face_frames == 1
    assert greeter.stats.most_faces_in_frame == 3
    assert greeter.stats.greeted == 1


def test_status_exposes_the_multi_face_fact():
    # The reference photo count (faces_seen) and the live count both reach status
    # so the operator can see which identities are ambiguous without reading logs.
    spoken = []
    greeter, _ = _greeter(_FakeFrame(), Match("Ram", 0.9, "ok", faces_in_frame=2),
                          spoken)
    greeter.registry.report = {"identities": 2, "faces_seen": {"Ram": 1, "Kaushal": 3}}
    greeter.poll_once()
    status = greeter.status()
    assert status["faces_seen"] == {"Ram": 1, "Kaushal": 3}
    assert status["multi_face_frames"] == 1
    # The fake registry has no area_tie_ratio attribute, so status reports None
    # rather than raising: reporting stays total across backends.
    assert status["area_tie_ratio"] is None


def test_no_face_stays_distinct_from_no_frame():
    # The multi-face work must not blur the two failure modes (AGENTS.md rule 2):
    # "nobody here" and "the camera stopped feeding" remain separate counters.
    greeter, _ = _greeter(_FakeFrame(), Match(None, 0.0, "no-face"), [])
    greeter.poll_once()
    assert greeter.stats.no_face == 1
    assert greeter.stats.no_frame == 0
    assert greeter.stats.multi_face_frames == 0


# -- where the animated eyes should look ----------------------------------- #

def _gaze_greeter(frame, match, seen):
    registry = _FakeRegistry(match)
    greeter = FaceGreeter(registry=registry,
                          stream_provider=lambda: _FakeStream(frame),
                          speak=lambda text: None, interval_s=0.2,
                          greeter=Greeter(), on_person=seen.append)
    return greeter, registry


def test_the_subject_position_is_normalised_to_the_frame():
    assert face_center(FaceBox(280.0, 210.0, 80.0, 60.0, 0.9), 640, 480) \
        == pytest.approx((0.0, 0.0))
    # A person above the middle of the frame has to be an upward eye. The detector
    # counts rows downward and the face counts gaze upward, so this sign is the
    # whole difference between looking at somebody and looking past them.
    assert face_center(FaceBox(280.0, 40.0, 80.0, 60.0, 0.9), 640, 480)[1] < 0.0
    assert face_center(FaceBox(560.0, 210.0, 80.0, 60.0, 0.9), 640, 480)[0] > 0.0


def test_the_same_place_reads_the_same_at_any_resolution():
    small = face_center(FaceBox(0.0, 0.0, 80.0, 60.0, 0.9), 640, 480)
    large = face_center(FaceBox(0.0, 0.0, 160.0, 120.0, 0.9), 1280, 960)
    assert small == pytest.approx(large)


def test_a_face_at_the_edge_is_clamped_not_outside():
    assert face_center(FaceBox(-40.0, -30.0, 80.0, 60.0, 0.9), 640, 480) == (-1.0, -1.0)
    assert face_center(FaceBox(600.0, 450.0, 80.0, 60.0, 0.9), 640, 480) == (1.0, 1.0)


def test_a_reported_person_is_handed_to_the_eyes():
    seen = []
    greeter, _ = _gaze_greeter(_FakeFrame(),
                               Match("Ram", 0.9, "ok", center=(0.2, -0.1)), seen)
    greeter.poll_once()
    assert seen == [(0.2, -0.1)]


def test_an_unrecognised_person_is_still_a_person_to_look_at():
    """Greeting needs a name. Tracking only needs a face, and they are different asks."""
    seen = []
    greeter, _ = _gaze_greeter(_FakeFrame(),
                               Match(None, 0.3, "unknown", center=(-0.4, 0.1)), seen)
    assert greeter.poll_once() is None
    assert seen == [(-0.4, 0.1)]


def test_nobody_in_frame_is_reported_as_nobody():
    seen = []
    greeter, _ = _gaze_greeter(_FakeFrame(), Match(None, 0.0, "no-face"), seen)
    greeter.poll_once()
    assert seen == [None]


def test_a_frame_that_was_never_captured_is_not_someone_to_look_at():
    # Rule 2 in the animation path: a simulated frame stops the tracking, it never
    # hands the eyes a position measured out of a synthetic picture.
    seen = []
    greeter, _ = _gaze_greeter(
        _FakeFrame(simulated=True),
        Match("Ram", 0.9, "ok", center=(0.5, 0.5)), seen)
    greeter.poll_once()
    assert seen == [None]
    seen.clear()
    FaceGreeter(registry=_FakeRegistry(Match("Ram", 0.9, "ok")),
                stream_provider=lambda: None, speak=lambda text: None,
                greeter=Greeter(), on_person=seen.append).poll_once()
    assert seen == [None]


def test_person_folder_on_this_checkout_uses_supported_names():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    folder = os.path.join(root, "person")
    if not os.path.isdir(folder):
        pytest.skip("no person/ folder on this checkout")
    identities, skipped = discover_identities(folder)
    assert identities, "person/ exists but yielded no identities"
    assert not any(s.startswith("unsupported-file") for s in skipped)
    assert len({i.name for i in identities}) == len(identities)


# -- a bench may look below the production cut, the greeter may not -------- #

class _FakeDetector:
    def __init__(self, faces):
        self.faces = faces
        self.thresholds: list[float] = []
        self.sizes: list[tuple[int, int]] = []

    def setInputSize(self, size):
        self.sizes.append(tuple(size))

    def setScoreThreshold(self, value):
        self.thresholds.append(float(value))

    def detect(self, frame):
        return 0, self.faces


class _SizedFrame:
    shape = (480, 640, 3)


def _registry_with(faces, detector_score=0.6):
    registry = FaceRegistry(directory="person", detector_path="",
                           recogniser_path="", detector_score=detector_score)
    detector = _FakeDetector(faces)
    registry._detector = detector
    return registry, detector


def test_a_lowered_cut_is_used_and_then_restored():
    rows = [[0, 0, 40, 40, 0, 0, 0, 0, 0.31]]
    registry, detector = _registry_with(rows, detector_score=0.6)
    faces = registry.faces_above_cut(_SizedFrame(), 0.1)
    assert faces is rows
    # loosened for this look, put back so the next real look keeps the operator's cut
    assert detector.thresholds == [0.1, 0.6]


def test_the_configured_cut_never_touches_the_threshold():
    registry, detector = _registry_with([[0, 0, 40, 40, 0, 0, 0, 0, 0.9]],
                                       detector_score=0.6)
    registry.faces_above_cut(_SizedFrame())
    registry.faces_above_cut(_SizedFrame(), 0.6)
    assert detector.thresholds == []


def test_the_input_size_is_set_once_per_size():
    registry, detector = _registry_with(None)
    registry.faces_above_cut(_SizedFrame(), 0.2)
    registry.faces_above_cut(_SizedFrame(), 0.2)
    assert detector.sizes == [(640, 480)]


# -- one person, several photographs -------------------------------------- #

@pytest.mark.parametrize(("filename", "expected"), [
    ("kaushal_2.jpg", "Kaushal"),
    ("kaushal_03.png", "Kaushal"),
    ("aman sir_1.png", "Aman Sir"),
    ("ram.jpg", "Ram"),
])
def test_a_trailing_frame_number_is_not_part_of_the_name(filename, expected):
    assert identity_from_filename(filename) == expected


def test_several_frames_of_one_person_all_survive_discovery(tmp_path):
    for name in ("ram_1.jpg", "ram_2.jpg", "ram_3.jpg"):
        (tmp_path / name).write_bytes(b"x")
    identities, skipped = discover_identities(str(tmp_path))
    assert [i.name for i in identities] == ["Ram", "Ram", "Ram"]
    assert skipped == [], "frames are not duplicates of each other"


def test_the_same_stem_twice_is_still_one_photo(tmp_path):
    # `ram.jpg` and `ram_1.jpg` are different stems, so both are frames of Ram;
    # `ram.jpg` and `ram.png` are one photograph filed twice.
    (tmp_path / "ram.jpg").write_bytes(b"x")
    (tmp_path / "ram.png").write_bytes(b"y")
    (tmp_path / "ram_1.jpg").write_bytes(b"z")
    identities, skipped = discover_identities(str(tmp_path))
    assert [i.name for i in identities] == ["Ram", "Ram"]
    assert any(s.startswith("duplicate-name: ram.png") for s in skipped)


class _FakeCv2:
    """Just enough of the face API for `load()` to run without OpenCV.

    The file's rule is that no test loads an ONNX model; this keeps it by
    replacing the module instead, so the counting in `report` can still be
    asserted - and a report that counts three templates as three people would
    tell the operator he can greet three strangers when he can greet one.
    """

    error = Exception
    FaceRecognizerSF_FR_COSINE = 1

    class _Detector:
        def setInputSize(self, size):
            pass

        def detect(self, frame):
            return 0, [[10, 10, 40, 40, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0.9]]

    class _SF:
        def create(self, path, src):
            return self

        def alignCrop(self, frame, row):
            return f"crop:{frame}"

        def feature(self, crop):
            return f"template:{crop}"

        def match(self, a, b, mode):
            return 0.9

    class _YN:
        @staticmethod
        def create(*args, **kwargs):
            return _FakeCv2._Detector()

    def __init__(self):
        self.FaceDetectorYN = self._YN
        self.FaceRecognizerSF = self._SF()

    class _Img:
        def __init__(self, tag):
            self.tag = tag
            self.shape = (480, 640, 3)

        def __str__(self):
            return self.tag

    def imread(self, path):
        return self._Img(os.path.basename(path))


@pytest.fixture
def fake_cv2(monkeypatch):
    module = _FakeCv2()
    monkeypatch.setitem(sys.modules, "cv2", module)
    return module


def _models(tmp_path):
    """`load()` refuses to build a registry from model paths that do not exist."""
    paths = []
    for name in ("d.onnx", "r.onnx"):
        (tmp_path / name).write_bytes(b"")
        paths.append(str(tmp_path / name))
    return paths


def test_a_reload_replaces_templates_instead_of_doubling_them(tmp_path, fake_cv2):
    (tmp_path / "ram_1.jpg").write_bytes(b"x")
    detector_path, recogniser_path = _models(tmp_path)
    registry = FaceRegistry(directory=str(tmp_path), detector_path=detector_path,
                            recogniser_path=recogniser_path)
    first = registry.load()
    second = registry.load()          # the operator edited person/ and restarted
    assert second["photos"] == first["photos"] == 1
    assert len(registry._templates) == 1


def test_load_counts_people_and_photos_separately(tmp_path, fake_cv2):
    for name in ("ram_1.jpg", "ram_2.jpg", "shyam.jpg"):
        (tmp_path / name).write_bytes(b"x")
    detector_path, recogniser_path = _models(tmp_path)
    registry = FaceRegistry(directory=str(tmp_path), detector_path=detector_path,
                            recogniser_path=recogniser_path)
    report = registry.load()
    assert report["identities"] == 2, "two people, not three"
    assert report["photos"] == 3, "three templates"
    assert sorted(report["faces_seen"]) == ["ram_1.jpg", "ram_2.jpg", "shyam.jpg"], \
        "the per-photo count is keyed by photo, so a bystander is traceable"


def test_two_templates_of_one_person_are_both_matched_against(tmp_path, fake_cv2):
    (tmp_path / "ram_1.jpg").write_bytes(b"x")
    (tmp_path / "ram_2.jpg").write_bytes(b"x")
    detector_path, recogniser_path = _models(tmp_path)
    registry = FaceRegistry(directory=str(tmp_path), detector_path=detector_path,
                            recogniser_path=recogniser_path)
    registry.load()
    assert [name for name, _ in registry._templates] == ["Ram", "Ram"]
    match = registry.recognize(fake_cv2._Img("live-frame"))
    assert match.name == "Ram" and match.reason == "ok"
