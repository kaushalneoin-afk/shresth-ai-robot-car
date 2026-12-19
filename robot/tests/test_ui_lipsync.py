"""Lip-sync: the mouth must follow the words, and stop when the sound stops.

Section 1 of the brief is the highest-priority requirement, so the claims tested
here are the ones an operator would notice failing:

* a viseme track moves the *shape*, not only the opening - /i:/ and /u/ are
  visibly different mouths at the same loudness;
* the measured audio still owns the size of the opening, so a shape the model
  placed across a measured silence does not open the mouth;
* without a track the old loudness-only jaw still works (fallback, not failure);
* when the clip ends the mouth eases shut and stays shut;
* the rig turns those levers into moved skin, so a pressed /m/ actually seals.
"""

from __future__ import annotations

import random
from pathlib import Path

import numpy as np
import pytest

from app.ui.facegrid import (
    Pose,
    build_lattice,
    deform,
    dome_depth,
    load_face_model,
    mouth_aperture,
)
from app.ui.portrait import Portrait, PortraitOptions, mouth_at
from app.voice.visemes import SHAPES

ASSETS = Path(__file__).resolve().parents[1] / "assets" / "face"
RATE = 30.0


def _speech(*, started_at: float = 0.0, env: list[float] | None = None,
            vis: list[dict] | None = None) -> dict:
    samples = env if env is not None else [1.0] * 30
    return {"text": "tell me a joke", "started_at": started_at, "rate": RATE,
            "duration_s": len(samples) / RATE, "frames": len(samples),
            "env": samples, "vis": vis or []}


def _track(*names: str, width: float = 1.0) -> list[dict]:
    """One shape per second of clip, in order, starting at t=0."""
    return [{"t0": i * width, "t1": (i + 1) * width, "s": name}
            for i, name in enumerate(names)]


def _portrait(**options: object) -> Portrait:
    return Portrait(object(), PortraitOptions(**options), rng=random.Random(3))


def _levers(payload: dict, now: float) -> tuple[float, float, float, float, float]:
    got = mouth_at(payload, now=now)
    assert got is not None, "the mouth was left with nothing to do"
    return got


def _pose(name: str) -> Pose:
    jaw, spread, pucker, close, lower = SHAPES[name]
    return Pose(jaw=jaw, spread=spread, pucker=pucker, close=close, lower=lower)


class TestMouthAt:
    def test_no_clip_means_no_mouth(self) -> None:
        assert mouth_at(None, now=1.0) is None
        assert mouth_at({}, now=1.0) is None

    def test_past_the_end_of_the_clip_the_mouth_is_left_alone(self) -> None:
        payload = _speech(env=[1.0] * 3, vis=_track("AA", width=0.1))
        assert mouth_at(payload, now=9.0) is None

    def test_a_track_gives_the_shape_and_the_audio_sizes_it(self) -> None:
        payload = _speech(env=[1.0] * 30, vis=_track("IJ"))
        jaw, spread, pucker, close, lower = _levers(payload, 0.5)
        assert spread == pytest.approx(SHAPES["IJ"][1])
        assert jaw == pytest.approx(SHAPES["IJ"][0])
        assert (pucker, close, lower) == (0.0, 0.0, 0.0)

    def test_a_measured_silence_closes_a_shape_the_model_placed_there(self) -> None:
        # The engine swears this frame is a loud /a/; the envelope of the finished
        # clip says the room is silent. The audio is what the viewer hears.
        quiet = _speech(env=[0.0] * 30, vis=_track("AA"))
        assert _levers(quiet, 0.5)[0] == 0.0
        loud = _speech(env=[1.0] * 30, vis=_track("AA"))
        assert _levers(loud, 0.5)[0] == pytest.approx(1.0)

    def test_without_a_track_the_envelope_still_drives_the_jaw(self) -> None:
        payload = _speech(env=[0.0, 0.5, 1.0] + [0.0] * 27)
        assert _levers(payload, 1.5 / RATE) == (0.5, 0.0, 0.0, 0.0, 0.0)

    def test_a_track_with_no_envelope_is_believed_as_is(self) -> None:
        payload = _speech(env=[], vis=_track("OU"))
        jaw, _s, pucker, _c, _l = _levers(payload, 0.5)
        assert jaw == pytest.approx(SHAPES["OU"][0])
        assert pucker == pytest.approx(SHAPES["OU"][2])

    def test_two_vowels_are_not_the_same_mouth(self) -> None:
        # The whole point of the track: at one measured loudness, /i:/ spreads and
        # /u/ rounds, and a loudness-only jaw cannot tell them apart at all.
        env = [1.0] * 60
        first = _levers(_speech(env=env, vis=_track("IJ")), 0.5)
        second = _levers(_speech(env=env, vis=_track("OU")), 0.5)
        assert first[1] > second[1] and second[2] > first[2]


class TestPortraitClock:
    def test_the_shape_levers_reach_the_pose(self) -> None:
        portrait = _portrait(head_motion=False)
        payload = _speech(env=[1.0] * 90, vis=_track("IJ"))
        for i in range(30):
            pose = portrait.update(1 / 30, state="speaking", speech=payload,
                                   now=i / 30.0)
        assert pose.spread > 0.5, "the lips never stretched for /i:/"
        assert pose.jaw > 0.2

    def test_the_lips_move_without_the_jaw_for_a_bilabial(self) -> None:
        portrait = _portrait(head_motion=False)
        payload = _speech(env=[1.0] * 90, vis=_track("MM"))
        for i in range(30):
            pose = portrait.update(1 / 30, state="speaking", speech=payload,
                                   now=i / 30.0)
        assert pose.close > 0.5, "an /m/ that does not press the lips is not an /m/"
        assert pose.jaw == 0.0, "a stopped consonant must not open the jaw"

    def test_the_mouth_is_shut_again_once_the_audio_ends(self) -> None:
        portrait = _portrait(head_motion=False)
        payload = _speech(env=[1.0] * 6, vis=_track("AA", width=0.2))
        for i in range(6):
            portrait.update(1 / 30, state="speaking", speech=payload, now=i / 30.0)
        for i in range(30, 90):
            pose = portrait.update(1 / 30, state="idle", speech=None, now=i / 30.0)
        assert pose.jaw < 0.02 and pose.spread < 0.02 and pose.close < 0.02
        assert pose.lower < 0.02, "the mouth is still shaping a sound that ended"

    def test_a_mouth_never_fights_the_expression_it_is_wearing(self) -> None:
        # Visemes are written onto the blended mood pose, so the smile that came
        # with "smiling" survives a whole sentence spoken inside it.
        portrait = _portrait(head_motion=False)
        payload = _speech(env=[1.0] * 90, vis=_track("OU"))
        for i in range(30):
            pose = portrait.update(1 / 30, state="smiling", speech=payload,
                                   now=i / 30.0)
        assert pose.smile > 0.5 and pose.pucker > 0.5

    def test_lip_sync_can_be_turned_off_and_the_face_still_works(self) -> None:
        portrait = _portrait(head_motion=False, lip_sync=False)
        payload = _speech(env=[1.0] * 90, vis=_track("IJ"))
        pose = portrait.update(1 / 30, state="speaking", speech=payload, now=0.5)
        assert (pose.jaw, pose.spread, pose.close) == (0.0, 0.0, 0.0)


class TestAperture:
    def test_a_pressed_lip_erases_an_open_jaw(self) -> None:
        assert mouth_aperture(Pose(jaw=1.0)) == pytest.approx(1.0)
        assert mouth_aperture(Pose(jaw=1.0, close=1.0)) == 0.0

    def test_the_shapes_are_ordered_by_how_open_they_are(self) -> None:
        apertures = {name: mouth_aperture(_pose(name)) for name in SHAPES}
        assert apertures["MM"] == 0.0, "an /m/ must not show a hole"
        assert apertures["rest"] == 0.0, "the resting mouth is closed"
        assert apertures["AA"] > apertures["IJ"] > apertures["FF"] >= 0.0

    def test_spread_makes_a_wider_thinner_mouth_than_jaw_alone(self) -> None:
        assert mouth_aperture(Pose(jaw=0.8, spread=0.8)) < mouth_aperture(Pose(jaw=0.8))


class TestRigMovesSkin:
    """The levers have to move measured vertices, or they are just numbers."""

    @pytest.fixture(scope="class")
    def lattice(self):
        model = load_face_model(ASSETS)
        xy, pinned = build_lattice(model)
        return model, xy, pinned, dome_depth(model, xy)

    @staticmethod
    def _nearest(xy: np.ndarray, point: list[float]) -> int:
        return int(((xy[:, 0] - point[0]) ** 2 + (xy[:, 1] - point[1]) ** 2).argmin())

    def test_spread_draws_the_corner_toward_the_ear(self, lattice) -> None:
        model, xy, pinned, z = lattice
        base = deform(model, xy, z, pinned, Pose())
        moved = deform(model, xy, z, pinned, Pose(spread=1.0))
        d = moved - base
        right = self._nearest(xy, model.mouth["cornerR"])
        assert d[right, 0] > 3.0, "the right corner did not travel toward the ear"
        assert d[:, 0].min() < 0.0, "the other corner went the same way"

    def test_close_presses_both_lips_onto_the_lip_line(self, lattice) -> None:
        model, xy, pinned, z = lattice
        base = deform(model, xy, z, pinned, Pose())
        moved = deform(model, xy, z, pinned, Pose(close=1.0))
        d = moved - base
        upper = d[self._nearest(xy, model.mouth["upper_top"]), 1]
        lower = d[self._nearest(xy, model.mouth["lower_bottom"]), 1]
        assert upper > 0.5, "the upper lip must come down onto the seam"
        assert lower < -0.5, "the lower lip must come up onto the seam"

    def test_lower_lifts_the_bottom_lip_toward_the_teeth(self, lattice) -> None:
        model, xy, pinned, z = lattice
        base = deform(model, xy, z, pinned, Pose())
        moved = deform(model, xy, z, pinned, Pose(lower=1.0))
        d = moved - base
        assert d[self._nearest(xy, model.mouth["lower_bottom"]), 1] < -2.0

    def test_an_expression_never_moves_the_skull(self, lattice) -> None:
        model, xy, pinned, z = lattice
        base = deform(model, xy, z, pinned, Pose())
        moved = deform(model, xy, z, pinned,
                       Pose(spread=1.0, close=1.0, lower=1.0, jaw=1.0))
        assert np.allclose(moved[pinned], base[pinned]), \
            "a mouth shape moved skin that is pinned to the skull"
