"""Learning mode has to be able to say no, and these tests pin how.

`scripts/learn_objects.py` is the only place where an enrolled name earns the
right to be spoken, and it earns it by measurement: enrol the object while it is
there, then prove the matcher goes quiet once it is gone. A learner that cannot
be silenced is not learning - it is the same phantom-labelling failure that
killed YOLO-World (a 0.50 `shopping bag` on an empty bench) and MobileCLIP (an
empty desk scoring 0.230 against a real pen's 0.150), and this script is the
gate that keeps those out of the config.

So the tests here are not about the arithmetic - `test_learned_objects.py` owns
that. They are about the VERDICT: which sessions the script is allowed to call
PASS, because the operator enables the feature from that word.

  * an object that still fires after being taken away FAILS;
  * an object that never fires while present FAILS too - this is the hole that
    would have green-lit a mute learner (`enabled: true`, and a robot that still
    cannot name the thing it was shown);
  * a real separation PASSes and prints the enable line;
  * a simulated frame enrols nothing, because a synthetic crop is not evidence
    about his pen (AGENTS.md rule 2).

The camera is stubbed and every frame is numpy on a dev host, so nothing here is
a bench measurement: it proves the decision logic, not the 0.35 on his desk.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import numpy as np
import pytest

import scripts.learn_objects as learn
from app.config.models import LearnedObjectConfig

FRAME_SHAPE = (480, 640)


def object_frame(seed: int) -> np.ndarray:
    import cv2

    rng = np.random.default_rng(seed)
    image = np.full(FRAME_SHAPE + (3,), 118, dtype=np.uint8)
    for _ in range(60):
        left = int(rng.integers(200, 420))
        top = int(rng.integers(160, 300))
        colour = tuple(int(value) for value in rng.integers(0, 256, 3))
        cv2.rectangle(image, (left, top),
                      (left + int(rng.integers(8, 40)), top + int(rng.integers(8, 40))),
                      colour, -1)
    return image


def blank_view() -> np.ndarray:
    return np.full(FRAME_SHAPE + (3,), 128, dtype=np.uint8)


@pytest.fixture
def session(tmp_path, monkeypatch):
    """The script with its camera and config replaced, its reports collected.

    `frames` is consumed one phase at a time: the first call is the object
    present, the second is the same view with the object taken away.
    """
    reports: list[dict] = []
    state = {"frames": [], "calls": 0}

    monkeypatch.setattr(learn, "_report", reports.append)
    # The real pydantic model, so the script's defaults are the shipped ones and a
    # retuned default cannot pass here and fail on the board.
    monkeypatch.setattr(learn, "load_robot_config", lambda *a, **k: SimpleNamespace(
        vision=SimpleNamespace(learned_objects=LearnedObjectConfig())))

    def fake_grab(looks, interval_s, role):
        index = min(state["calls"], len(state["frames"]) - 1)
        state["calls"] += 1
        return list(state["frames"][index]), {"simulated": False, "role": role}

    monkeypatch.setattr(learn, "grab_frames", fake_grab)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    return tmp_path, reports, state


def run(session, *argv) -> int:
    tmp_path, _reports, _state = session
    return learn.main(["--dir", str(tmp_path / "objects_live"), "--wait-s", "0",
                       "--frames", "2", "--looks", "2", *argv])


class TestTheVerdict:
    def test_an_object_that_still_fires_when_removed_does_not_pass(self, session) -> None:
        _tmp, reports, state = session
        frame = object_frame(11)
        # The second phase is supposed to be the view with the object gone. Handing
        # it the same pixels is the worst case the bench actually hits: the matcher
        # fires on the clutter, so the name is not the object's.
        state["frames"] = [[frame, frame], [frame, frame]]

        assert run(session, "--names", "my pen") == 1

        row = next(r for r in reports if r.get("silence_test"))
        assert row["silence_test"] == "FAIL"
        assert row["absent_own"] >= row["threshold"]

    def test_an_object_that_never_fires_is_not_a_pass(self, session) -> None:
        # The hole this closes: a bar so high the matcher stays mute in BOTH
        # phases used to look like perfect silence and print the enable line.
        _tmp, reports, state = session
        frame = object_frame(11)
        state["frames"] = [[frame, frame], [blank_view(), blank_view()]]

        assert run(session, "--names", "my pen", "--threshold", "0.99") == 1

        row = next(r for r in reports if r.get("silence_test"))
        assert row["silence_test"] == "FAIL"
        assert row["would_be_spoken_when_present"] is False
        assert row["absent_own"] < row["threshold"], "silence was never the problem"

    def test_a_real_separation_passes_and_prints_the_enable_line(self, session) -> None:
        _tmp, reports, state = session
        frame = object_frame(11)
        state["frames"] = [[frame, frame], [blank_view(), blank_view()]]

        assert run(session, "--names", "my pen") == 0

        row = next(r for r in reports if r.get("silence_test"))
        assert row["silence_test"] == "PASS"
        assert row["would_be_spoken_when_present"] is True
        assert row["present_agreements"] >= row["min_agreements"]
        assert row["separation_band"] > 0.05
        final = reports[-1]
        assert "enabled: true" in final["enable_line"]
        assert final["warning"] is None

    def test_a_simulated_frame_enrols_nothing(self, session, monkeypatch) -> None:
        tmp_path, reports, _state = session

        def fake_grab(looks, interval_s, role):
            return [], {"simulated": True, "reason": "no camera on this host"}

        monkeypatch.setattr(learn, "grab_frames", fake_grab)

        with pytest.raises(SystemExit) as stop:
            run(session, "--names", "my pen")

        assert stop.value.code == 2
        assert "no real frames" in reports[-1]["fatal"]
        assert not (tmp_path / "objects_live").exists()

    def test_two_objects_are_judged_against_each_other(self, session) -> None:
        # One folder, re-read between enrolments: if the pen and the wallet agree
        # with each other, the robot has one appearance and two names, which is
        # the failure the shared registry exists to catch.
        _tmp, reports, state = session
        pen, wallet = object_frame(11), object_frame(99)
        state["frames"] = [[pen, pen], [blank_view(), blank_view()],
                           [wallet, wallet], [blank_view(), blank_view()]]

        code = run(session, "--names", "pen,wallet")

        rows = [r for r in reports if r.get("silence_test")]
        assert len(rows) == 2
        assert all(r["absent_other_name_max"] < r["threshold"] for r in rows)
        assert (code == 0) == any(r["silence_test"] == "PASS" for r in rows)
        assert "enrolled_total" in reports[-1] and reports[-1]["silence_passed"] >= 0
