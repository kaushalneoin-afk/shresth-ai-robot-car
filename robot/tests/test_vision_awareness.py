"""Object awareness: the honest snapshot a single detector pass becomes.

These guard the contract another layer codes against - names, per-class counts
that never double a moving object, thirds-of-frame positions, a speakable
summary - and the truthfulness rules: an empty or failed look says so, a
simulated frame is never spoken as a sighting, and a repeat ask costs no second
inference.
"""

from __future__ import annotations

import json

import numpy as np

from app.perception.vision.awareness import (
    AwarenessItem,
    ObjectAwareness,
    SceneSnapshot,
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


class RaisingDetector(FakeDetector):
    def detect(self, array) -> list[Detection]:
        self.calls += 1
        raise RuntimeError("onnxruntime not importable")


class PassThroughTracker:
    """Hands detections back untouched, so a scripted duplicate track id survives
    to test the counting rule directly (the real Tracker reassigns ids)."""

    def update(self, detections: list[Detection]) -> list[Detection]:
        return detections


# --------------------------------------------------------------------------- #


class TestPopulatedScene:
    def _awareness(self) -> ObjectAwareness:
        detector = FakeDetector([
            det("person", 0.9, box=(0.1, 0.1, 0.3, 0.3)),
            det("bottle", 0.7, box=(0.4, 0.4, 0.6, 0.6)),
        ])
        return ObjectAwareness(detector)

    def test_names_counts_positions_and_summary(self) -> None:
        snapshot = self._awareness().observe(frame(), timestamp_ms=1000)

        assert isinstance(snapshot, SceneSnapshot)
        assert snapshot.reason == "ok"
        assert snapshot.names() == ["person", "bottle"]
        assert snapshot.counts == {"person": 1, "bottle": 1}
        assert snapshot.summary == "I can see a person and a bottle."
        assert snapshot.confidence == 0.9

        person = snapshot.find("person")
        assert person is not None
        assert (person.side, person.height) == ("left", "top")
        bottle = snapshot.find("bottle")
        assert bottle is not None
        assert (bottle.side, bottle.height) == ("centre", "middle")

    def test_two_instances_of_a_class_count_two(self) -> None:
        detector = FakeDetector([
            det("bottle", 0.9, box=(0.1, 0.1, 0.2, 0.2)),
            det("bottle", 0.8, box=(0.8, 0.8, 0.9, 0.9)),
        ])
        snapshot = ObjectAwareness(detector).observe(frame(), timestamp_ms=1000)
        assert snapshot.counts == {"bottle": 2}


class TestHonestEmptiness:
    def test_no_detections_is_empty_and_invents_nothing(self) -> None:
        snapshot = ObjectAwareness(FakeDetector([])).observe(frame(), timestamp_ms=1000)

        assert snapshot.reason == "empty"
        assert snapshot.items == ()
        assert snapshot.counts == {}
        assert "recognise" in snapshot.summary
        assert snapshot.names() == []

    def test_all_below_the_gate_is_low_confidence(self) -> None:
        detector = FakeDetector([det("book", 0.2), det("cup", 0.4)])
        snapshot = ObjectAwareness(detector, speak_confidence=0.55).observe(
            frame(), timestamp_ms=1000)

        assert snapshot.reason == "low-confidence"
        assert snapshot.counts == {}
        # The boxes stay in `items` so a tier may still hedge ("that might be a
        # cup"); nothing below the gate may be counted or named as seen.
        assert [item.name for item in snapshot.items] == ["cup", "book"]
        assert snapshot.names() == []
        assert "book" not in snapshot.summary and "cup" not in snapshot.summary

    def test_none_frame_is_no_frame(self) -> None:
        snapshot = ObjectAwareness(FakeDetector([det("person")])).observe(None)

        assert snapshot.reason == "no-frame"
        assert snapshot.items == ()
        assert snapshot.summary == "There is no frame to look at."

    def test_empty_array_frame_is_no_frame(self) -> None:
        empty = np.zeros((0, 0, 3), dtype=np.uint8)
        snapshot = ObjectAwareness(FakeDetector([det("person")])).observe(empty)
        assert snapshot.reason == "no-frame"

    def test_a_crashing_detector_is_a_failed_tool_not_an_empty_room(self) -> None:
        snapshot = ObjectAwareness(RaisingDetector()).observe(frame(), timestamp_ms=1000)
        # "There is nothing in here" would be a claim about the room. The room was
        # never measured: the tool that measures it threw.
        assert snapshot.reason == "detector-failed"
        assert snapshot.items == ()
        assert "could not run" in snapshot.summary


class TestSimulatedFrame:
    def test_a_simulated_frame_is_never_a_real_sighting(self) -> None:
        detector = FakeDetector([det("person", 0.9)])
        snapshot = ObjectAwareness(detector).observe(
            frame(), simulated=True, timestamp_ms=1000)

        assert snapshot.reason == "simulated"
        assert snapshot.simulated is True
        assert "I can see" not in snapshot.summary


class TestCountingAcrossFrames:
    def test_one_moving_object_counts_once_over_three_frames(self) -> None:
        # The default Tracker gives a stable id to the same box across frames, so
        # the three snapshots each report a single person, never an accumulating one.
        detector = FakeDetector([det("person", 0.9, box=(0.4, 0.4, 0.6, 0.6))])
        awareness = ObjectAwareness(detector)

        first = awareness.observe(frame(), timestamp_ms=1000)
        second = awareness.observe(frame(), timestamp_ms=2000)
        third = awareness.observe(frame(), timestamp_ms=3000)

        assert detector.calls == 3
        assert {s.counts.get("person") for s in (first, second, third)} == {1}
        # The same object, tracked: its id never changes frame to frame.
        assert {s.items[0].track_id for s in (first, second, third)} == \
            {first.items[0].track_id}

    def test_a_duplicate_track_id_in_one_snapshot_counts_once(self) -> None:
        detector = FakeDetector([
            det("person", 0.9, box=(0.1, 0.1, 0.2, 0.2), track_id=7),
            det("person", 0.8, box=(0.5, 0.5, 0.6, 0.6), track_id=7),
        ])
        snapshot = ObjectAwareness(detector, tracker=PassThroughTracker()).observe(
            frame(), timestamp_ms=1000)

        assert snapshot.counts == {"person": 1}
        assert len(snapshot.items) == 1


class TestCachingAndStaleness:
    def test_same_timestamp_twice_runs_one_inference(self) -> None:
        detector = FakeDetector([det("person", 0.9)])
        awareness = ObjectAwareness(detector)

        awareness.observe(frame(), timestamp_ms=1000)
        second = awareness.observe(frame(), timestamp_ms=1000)

        assert detector.calls == 1
        assert second.stale is True

    def test_a_served_cache_snapshot_is_marked_stale(self) -> None:
        awareness = ObjectAwareness(FakeDetector([det("person", 0.9)]))
        fresh = awareness.observe(frame(), timestamp_ms=1000)
        reused = awareness.observe(frame(), timestamp_ms=1000)

        assert fresh.stale is False
        # The reason is what the look actually was, not "stale": a caller that
        # branches on why a scene is empty must still see "low-confidence" behind a
        # cached answer.
        assert reused.reason == fresh.reason
        assert reused.stale is True
        # The content carries over from the frame it was actually built from.
        assert reused.names() == fresh.names()

    def test_a_caller_with_no_frame_clock_is_cached_by_the_wall_clock(self) -> None:
        # This is the shipping path: `tiers.py` hands over whatever the shared
        # stream last grabbed and has no timestamp to give with it.
        detector = FakeDetector([det("person", 0.9)])
        awareness = ObjectAwareness(detector, cache_max_age_ms=1000)

        first = awareness.observe(frame())
        second = awareness.observe(frame())

        assert detector.calls == 1
        assert first.stale is False
        assert second.stale is True
        assert second.names() == first.names()

    def test_a_cache_window_of_zero_holds_nothing(self) -> None:
        detector = FakeDetector([det("person", 0.9)])
        awareness = ObjectAwareness(detector, cache_max_age_ms=0)

        awareness.observe(frame())
        awareness.observe(frame())

        assert detector.calls == 2

    def test_a_new_frame_older_than_the_window_reuses_the_cache(self) -> None:
        detector = FakeDetector([det("person", 0.9)])
        awareness = ObjectAwareness(detector, cache_max_age_ms=1000)

        awareness.observe(frame(), timestamp_ms=5000)
        late = awareness.observe(frame(), timestamp_ms=1000)  # 4000 ms behind

        assert detector.calls == 1
        assert late.stale is True

    def test_latest_returns_the_last_snapshot(self) -> None:
        awareness = ObjectAwareness(FakeDetector([det("person", 0.9)]))
        assert awareness.latest() is None
        snapshot = awareness.observe(frame(), timestamp_ms=1000)
        assert awareness.latest() is snapshot


class TestFindAndPhrasing:
    def _snapshot(self) -> SceneSnapshot:
        detector = FakeDetector([
            det("bottle", 0.9, box=(0.8, 0.1, 0.9, 0.2)),   # right, top
            det("cup", 0.7, box=(0.45, 0.45, 0.55, 0.55)),  # centre, middle
        ])
        return ObjectAwareness(detector).observe(frame(), timestamp_ms=1000)

    def test_find_matches_a_detected_name_only(self) -> None:
        snapshot = self._snapshot()
        assert snapshot.find("bottle") is not None
        assert snapshot.find("box") is None

    def test_phrase_wording_for_corner_and_centre(self) -> None:
        snapshot = self._snapshot()
        bottle = snapshot.find("bottle")
        cup = snapshot.find("cup")
        assert bottle is not None and bottle.phrase == "on the right, near the top"
        assert cup is not None and cup.phrase == "in the middle"


class TestStatusAndSerialisation:
    def test_as_dict_is_json_serialisable(self) -> None:
        detector = FakeDetector([det("person", 0.9, box=(0.1, 0.1, 0.3, 0.3))])
        snapshot = ObjectAwareness(detector).observe(frame(), timestamp_ms=1000)

        encoded = json.dumps(snapshot.as_dict())
        data = json.loads(encoded)

        assert data["reason"] == "ok"
        assert data["counts"] == {"person": 1}
        assert data["items"][0]["side"] == "left"
        assert data["items"][0]["track_id"] is not None

    def test_status_without_a_frame_reports_none(self) -> None:
        status = ObjectAwareness(FakeDetector()).status()
        assert status["has_snapshot"] is False
        assert status["reason"] == "no-frame"

    def test_status_describes_the_latest_snapshot(self) -> None:
        awareness = ObjectAwareness(FakeDetector([det("person", 0.9)]))
        awareness.observe(frame(), timestamp_ms=1000)
        status = awareness.status()

        assert status["has_snapshot"] is True
        assert status["reason"] == "ok"
        assert status["counts"] == {"person": 1}
        assert status["speak_confidence"] == 0.55


class TestAwarenessItemShape:
    def test_item_is_a_frozen_snapshot_value(self) -> None:
        item = AwarenessItem(
            name="cell phone", confidence=0.66,
            box=(0.7, 0.7, 0.9, 0.9), center=(0.8, 0.8),
            side="right", height="bottom", track_id=3,
        )
        assert item.phrase == "on the right, near the bottom"
