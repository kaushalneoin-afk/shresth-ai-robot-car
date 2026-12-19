"""The face clock, the rig it drives, and the geometry of the face-first screen.

Two claims are under test here and both are load-bearing for the brief:

* the animation deforms one identity - a blink moves measured pixels and the
  result is still his face, not a sticker sliding over a photograph;
* the clock is alive - varied blink timing, a jaw that follows the real envelope
  and stops when the audio stops, and a head that never settles into a cycle.
"""

from __future__ import annotations

import math
import random
import time
from pathlib import Path

import numpy as np
import pytest

from app.ui.facegrid import CLOSURE_TRAVEL, FaceModel, Pose, Rig
from app.ui.portrait import (
    BLINK_HOLD_MAX_S,
    BLINK_LAG_MAX_S,
    BLINK_S,
    DOUBLE_BLINK_GAP_S,
    GAZE_TRACK_GAIN,
    HEAD_TRACK_DEG,
    NO_CONTACT_STATES,
    SACCADE_X_PERIOD_S,
    SACCADE_Y_PERIOD_S,
    SACCADE_Y_PHASE,
    SPEAK_BLINK_MAX_S,
    SPEAK_QUIET_JAW,
    Portrait,
    PortraitOptions,
    _add_motion,
    base_pose,
    envelope_at,
    load_rig,
)

ASSETS = Path(__file__).resolve().parents[1] / "assets" / "face"
STATES = ("idle", "booting", "listening", "thinking", "speaking", "smiling",
          "task_complete", "warning", "error", "degraded", "clarification_needed")


def _speech(env: list[float], *, started_at: float = 0.0, rate: float = 30.0) -> dict:
    return {"text": "x", "started_at": started_at, "duration_s": len(env) / rate,
            "rate": rate, "frames": len(env), "env": env}


def _portrait(**options: object) -> Portrait:
    return Portrait(object(), PortraitOptions(**options), rng=random.Random(11))


class TestEnvelope:
    def test_no_clip_in_flight_is_not_silence(self) -> None:
        assert envelope_at(None, now=5.0) is None

    def test_an_unmeasurable_clip_reads_as_closed_mouth(self) -> None:
        assert envelope_at(_speech([]), now=0.0) == 0.0

    def test_the_index_is_wall_clock_at_the_publishers_rate(self) -> None:
        payload = _speech([0.0, 0.5, 1.0], rate=30.0, started_at=100.0)
        assert envelope_at(payload, now=100.0) == 0.0
        # Mid-frame samples: an exact multiple of 1/30 lands on the float that
        # rounds down, which is the publisher's own rounding and not a defect.
        assert envelope_at(payload, now=100.0 + 1.5 / 30) == 0.5
        assert envelope_at(payload, now=100.0 + 2.5 / 30) == 1.0

    def test_past_the_end_there_is_no_clip_in_flight(self) -> None:
        # Holding the last frame left the jaw pinned open the moment the status
        # feed stalled, which reads as a robot still mid-sentence in a silent room.
        assert envelope_at(_speech([0.2, 0.4], started_at=0.0), now=99.0) is None

    def test_a_payload_that_has_not_started_yet_is_silent(self) -> None:
        # Clock skew of a few milliseconds would otherwise pop the jaw open.
        assert envelope_at(_speech([0.9], started_at=10.0), now=9.9) == 0.0


class TestBlink:
    def test_blinks_land_inside_the_configured_window(self) -> None:
        # Doubles off: this test measures the *wait* against the configured window,
        # and a second closure is a deliberately short gap by construction.
        portrait = _portrait(blink_min_s=3.0, blink_max_s=6.0, double_blink_p=0.0)
        gaps: list[float] = []
        last = 0.0
        previous = 0
        for _ in range(int(90.0 * 30)):
            portrait.update(1 / 30, state="idle")
            if portrait.blinks > previous:
                gaps.append(round(portrait._t - last, 3))
                last = portrait._t
                previous = portrait.blinks
        assert len(gaps) >= 12, "the clock must blink, not just measure once"
        # The clock redraws its next wait when the trailing lid reopens, so a
        # start-to-start period is that wait plus the longest travel and the lag,
        # read to the 30 Hz frame.
        travel = BLINK_S * 1.5 + BLINK_LAG_MAX_S + 2 / 30
        assert all(3.0 - 2 / 30 <= gap <= 6.0 + travel for gap in gaps[1:]), gaps
        assert len(set(gaps)) > 1, "a metronome blink is the failure the brief names"

    def test_the_blink_rate_belongs_to_wall_time_not_the_frame_count(self) -> None:
        # Measured on the Pi: the render loop was running at 2 fps because it waited
        # on the status socket, and a clock stepped by one nominal tick per frame
        # then blinked at a fifteenth of real speed. Ten seconds has to cost the
        # same number of blinks whether the screen draws it in 300 frames or in 60.
        def blinks_in_ten_seconds(dt: float) -> int:
            portrait = _portrait(double_blink_p=0.0)
            for _ in range(int(10.0 / dt)):
                portrait.update(dt, state="idle")
            return portrait.blinks

        smooth = blinks_in_ten_seconds(1 / 30)
        coarse = blinks_in_ten_seconds(1 / 6)

        assert smooth >= 1 and coarse >= 1
        assert abs(smooth - coarse) <= 1, (smooth, coarse)

    def test_a_blink_closes_and_reopens_in_one_travel(self) -> None:
        portrait = _portrait(blink_min_s=1.2, blink_max_s=1.25, double_blink_p=0.0)
        # Two seconds of idle first: the clock opens the lowered eyes it was built
        # with, and that boot ramp is not a blink.
        for _ in range(60):
            portrait.update(1 / 30, state="idle")
        values = [portrait.update(1 / 30, state="idle").blink_left for _ in range(60)]
        peak = int(np.argmax(values))
        start = next(i for i, value in enumerate(values) if value > 0.05)
        assert values[peak] > 0.95, "the lid never reached the eye"
        assert start > 0 and values[start - 1] < 0.02, "the clock started mid-travel"
        # One lid travel, not a flap: down to the eye, back out, no second dip.
        assert all(values[i] >= values[i - 1] for i in range(start + 1, peak + 1))
        after = values[peak + 1:]
        open_at = next(i for i, value in enumerate(after) if value < 0.02)
        assert all(after[i] <= after[i - 1] for i in range(1, open_at + 1))
        assert open_at <= 8, "the lid stayed shut"

    def test_no_state_holds_the_lids_down(self) -> None:
        """The brief's own line: do not leave the upper eyelids permanently lowered.

        Booting used to be the exception - it held both lids at 0.40, which is the
        one expression an operator watches for a minute at a time. A blink still
        has to reach past whatever the state asks for, so the two combine as a max
        rather than a replace.
        """
        for state in STATES:
            assert base_pose(state).blink_left <= 0.05, f"{state} keeps the eyes shut"
            assert base_pose(state).blink_right <= 0.05, f"{state} keeps the eyes shut"
        portrait = _portrait(blink_min_s=0.2, blink_max_s=0.25)
        lids = [portrait.update(1 / 30, state="booting").blink_left for _ in range(40)]
        assert max(lids) > 0.5, "booting stopped blinking altogether"
        assert min(lids) <= 0.05, "the lid never reopened"


class TestDoubleBlink:
    """"Occasional double blinks", from the brief.

    A blink is a reflex, and the commonest deviation from one is two. Without the
    second closure the lid clock is statistically too regular, which is the
    "random animation" the brief refuses; with it drawn as one long flap the face
    looks drugged. So: two travels, and a real reopened eye between them.
    """

    def _run(self, seconds: float, **options: object):
        portrait = _portrait(blink_min_s=1.2, blink_max_s=1.4, **options)
        lids: list[tuple[float, float]] = []
        onsets: list[int] = []
        doubles: list[int] = []
        previous = 0
        for _ in range(int(seconds * 30)):
            pose = portrait.update(1 / 30, state="idle")
            if portrait.blinks > previous:
                onsets.append(len(lids))
                previous = portrait.blinks
            doubles.append(portrait.doubles)
            lids.append((pose.blink_left, pose.blink_right))
        return portrait, lids, onsets, doubles

    def test_a_second_closure_really_lands(self) -> None:
        portrait, _lids, _onsets, _doubles = self._run(30.0, double_blink_p=1.0)
        assert portrait.doubles >= 5, f"only {portrait.doubles} doubles in 30 s"
        assert portrait.blinks >= portrait.doubles * 2, "a double is not two travels"

    def test_the_eye_reopens_between_the_two_closures(self) -> None:
        """The pair is two blinks, not a flap: the lid has to come fully out first."""
        _p, lids, onsets, _doubles = self._run(12.0, double_blink_p=1.0)
        pairs = [(a, b) for a, b in zip(onsets, onsets[1:], strict=False)
                 if (b - a) / 30.0 < 1.0]
        assert pairs, "no second closure came inside a second"
        for a, b in pairs:
            gap = [left for left, _right in lids[a:b + 1]]
            assert min(gap) < 0.02, "the lid never reopened between the pair"
            # The whole first closure, not a fixed number of frames: the peak sits
            # mid-travel, so a slice sized to an older blink length measures the
            # lid on its way down and calls a complete blink an incomplete one.
            assert max(gap) > 0.9, "the first closure never reached the eye"

    def test_the_pair_is_a_heartbeat_apart_not_a_metronome(self) -> None:
        _p, _lids, onsets, _doubles = self._run(30.0, double_blink_p=1.0)
        short = [(b - a) / 30.0 for a, b in zip(onsets, onsets[1:], strict=False)
                 if (b - a) / 30.0 < 1.0]
        assert len(short) >= 5
        # The gap is drawn between the two lids finishing, so the measured onset
        # spacing is that draw plus one lid travel.
        assert all(DOUBLE_BLINK_GAP_S[0] - 2 / 30 <= s
                   <= DOUBLE_BLINK_GAP_S[1] + BLINK_S * 1.5 + BLINK_LAG_MAX_S + 2 / 30
                   for s in short), short
        assert len(set(short)) > 1, "a fixed double-blink gap is a second metronome"

    def test_a_blink_is_not_always_followed_by_another(self) -> None:
        portrait, _lids, _onsets, _doubles = self._run(40.0, double_blink_p=0.0)
        assert portrait.blinks >= 10
        assert portrait.doubles == 0, "the knob does not turn the reflex off"
        portrait = _portrait(blink_min_s=1.2, blink_max_s=1.4, double_blink_p=0.35)
        for _ in range(int(60.0 * 30)):
            portrait.update(1 / 30, state="idle")
        assert 0 < portrait.doubles < portrait.blinks, (
            "doubles are either always or never, which is not a probability")


class TestLidAsymmetry:
    """"Slightly different timing between the two eyelids without making them
    misaligned" - two frames apart, both reaching the same eye."""

    def _one_blink(self) -> list[tuple[float, float]]:
        """Both lids across exactly one travel, caught the frame it starts."""
        portrait = _portrait(blink_min_s=1.2, blink_max_s=1.25, double_blink_p=0.0)
        while not portrait.blinks:
            portrait.update(1 / 30, state="idle")
        values: list[tuple[float, float]] = []
        for _ in range(20):     # 0.67 s, longer than the longest travel and lag
            pose = portrait.update(1 / 30, state="idle")
            values.append((pose.blink_left, pose.blink_right))
        return values

    def test_the_trailing_lid_lags_without_falling_behind(self) -> None:
        lids = self._one_blink()
        left = [a for a, _b in lids]
        right = [b for _a, b in lids]
        assert max(left) > 0.9 and max(right) > 0.9, "one lid never reached the eye"
        assert max(abs(a - b) for a, b in lids) > 0.05, "the lids are in lockstep"
        assert right.index(max(right)) >= left.index(max(left)), "the near lid trails"
        # Two frames is the ceiling: any more and the face is mid-wink.
        assert abs(right.index(max(right)) - left.index(max(left))) <= 2
        assert left[-1] < 0.02 and right[-1] < 0.02, "a lid was left shut"

    def test_the_pair_never_separates_into_a_wink(self) -> None:
        """One eye shut while the other is open is a wink, and this face does not.

        The lag is drawn under one frame at 30 Hz, so the two lids can only ever
        differ by where the pair sits on the same slope. The bound is that geometry,
        computed from the largest lag over the shortest travel - not a tolerance
        picked until the test went green.
        """
        portrait = _portrait(blink_min_s=0.5, blink_max_s=0.6, double_blink_p=0.5)
        worst = 0.0
        for _ in range(int(60.0 * 30)):
            pose = portrait.update(1 / 30, state="idle")
            worst = max(worst, abs(pose.blink_left - pose.blink_right))
        phase = BLINK_LAG_MAX_S / (BLINK_S * 0.8)
        bound = 2.0 * math.sin(math.pi * 0.5 * phase)
        assert worst <= bound + 0.02, f"lids {worst:.2f} apart, geometry says {bound:.2f}"


class TestBlinkDuringSpeech:
    """The lids and the mouth take turns.

    Two failures the brief names and this clock has to refuse: eyes that hold
    still for a whole answer, and a blink that shuts across a loud consonant so
    the face reads as winking at its own audio.
    """

    SYLLABLE = [0.95] * 6 + [0.0] * 6    # one loud run, one gap, at 30 Hz

    def _talk(self, seconds: float, *, env: list[float] | None = None,
              blink_min: float = 3.0, blink_max: float = 6.0):
        frames = int(seconds * 30)
        payload = _speech((env or self.SYLLABLE) * (frames // len(env or self.SYLLABLE) + 1),
                          started_at=0.0, rate=30.0)
        payload["env"] = payload["env"][:frames]
        portrait = _portrait(blink_min_s=blink_min, blink_max_s=blink_max,
                             head_motion=False)
        jaws: list[float] = []
        lids: list[float] = []
        onsets: list[int] = []
        previous = 0
        for index in range(frames):
            pose = portrait.update(1 / 30, state="speaking", speech=payload,
                                   now=index / 30)
            if portrait.blinks > previous:
                onsets.append(len(jaws))
                previous = portrait.blinks
            jaws.append(pose.jaw)
            lids.append(pose.blink_left)
        return portrait, jaws, lids, onsets

    def test_the_eyes_keep_blinking_across_an_answer(self) -> None:
        _p, _jaws, lids, onsets = self._talk(12.0)
        assert len(onsets) >= 3, "the face talked with frozen eyes"
        assert max(lids) > 0.95, "the lid never reached the eye while talking"
        assert min(lids) <= 0.05, "the lids never reopened during the answer"

    def test_a_blink_lands_in_a_gap_between_syllables(self) -> None:
        """A lid due over an open mouth waits for the gap, it does not shut on it."""
        _p, jaws, _lids, onsets = self._talk(20.0)
        assert len(onsets) >= 4, "the clock never took its turn"
        # The onset test reads the previous frame's jaw, which is the emitted one.
        assert all(jaws[i - 1] <= SPEAK_QUIET_JAW for i in onsets if i > 0), (
            "the lid shut on an open mouth: "
            f"{[round(jaws[i - 1], 2) for i in onsets]}")

    def test_a_blink_due_over_an_open_mouth_waits_for_the_gap(self) -> None:
        """The deterministic case: make the lid due on a loud frame and watch.

        Before the turn-taking existed this fired straight through the consonant -
        the lid shut while the jaw was wide, which is the winking-at-the-audio
        read the brief rules out.
        """
        portrait = _portrait(blink_min_s=99.0, blink_max_s=99.0, head_motion=False)
        payload = _speech([0.95] * 6 + [0.0] * 6, started_at=0.0, rate=30.0)
        loud = []
        for index in range(4):        # the first syllable: get the mouth open
            loud.append(portrait.update(1 / 30, state="speaking", speech=payload,
                                        now=index / 30))
        assert loud[-1].jaw > SPEAK_QUIET_JAW, "the mouth never opened to test against"
        portrait._next_blink = portrait._t   # due right now, over that open jaw
        held = [portrait.update(1 / 30, state="speaking", speech=payload,
                                now=(4 + index) / 30) for index in range(12)]
        assert all(pose.blink_left == 0.0 for pose in held[:3]), (
            "the lid shut on the loud frames instead of waiting for the gap")
        fired = next((i for i, pose in enumerate(held) if pose.blink_left > 0.0), None)
        assert fired is not None, "the lid waited past the whole phrase and never blinked"
        assert (fired + 1) / 30.0 <= BLINK_HOLD_MAX_S + 2 / 30.0, "the hold ran away"
        assert held[fired].jaw <= SPEAK_QUIET_JAW, "it blinked on an open mouth anyway"

    def test_the_wait_between_blinks_switches_to_the_speech_clock(self) -> None:
        """Configured for 5-6 s of idle waiting, a 24 s answer cannot need 5 of them."""
        portrait, _jaws, _lids, _onsets = self._talk(24.0, blink_min=5.0, blink_max=6.0)
        assert portrait.blinks >= 5, (
            f"{portrait.blinks} blinks in 24 s of speech: the idle clock was kept")

    def test_an_unbroken_phrase_still_blinks(self) -> None:
        """Holding for a gap is bounded. A loud run with no gap gets no excuse."""
        portrait, _jaws, lids, onsets = self._talk(12.0, env=[0.95] * 30)
        assert len(onsets) >= 3, "the hold starved the eyes"
        worst = max(onsets[i] - onsets[i - 1] for i in range(1, len(onsets))) / 30.0
        assert worst <= SPEAK_BLINK_MAX_S + BLINK_HOLD_MAX_S + BLINK_S * 1.5 + 2 / 30, (
            f"one {worst:.2f} s stretch of talking without a blink")
        assert min(lids) <= 0.05, "the eyes went shut and stayed shut"


class TestGazeAndBrow:
    """Gaze that tracks the viewer, saccades that follow the state, brows that move.

    The eye system reports where a person is in front of the panel; this clock turns
    that into a fixation. Nothing here fires without a detection - a face that looks
    at an empty room is the hardcoded-status failure the project rules already ban.
    """

    def _motion(self, state: str, t: float,
                look: tuple[float, float] | None = None) -> Pose:
        return _add_motion(base_pose(state), t, state, look=look)

    def _swing(self, state: str, look: tuple[float, float] | None = None) -> float:
        """Peak-to-peak gaze travel over a full drift period."""
        values = [self._motion(state, index / 30.0, look).gaze[0]
                  for index in range(int(21.0 * 30))]
        return max(values) - min(values)

    def test_the_gaze_converges_on_the_reported_person(self) -> None:
        """Read at the instants each saccade crosses zero, so the offset is the
        tracking gain and nothing else.

        Contact narrows the same micro-saccade the drifting eye makes rather than
        swapping in another one, so a full period has to be solved for, not averaged.
        """
        look = (0.8, -0.4)
        t_x = SACCADE_X_PERIOD_S / 2.0
        t_y = ((math.pi - SACCADE_Y_PHASE) * SACCADE_Y_PERIOD_S
               / (2.0 * math.pi))
        for t, index, axis in ((t_x, 0, "x"), (t_y, 1, "y")):
            drift = self._motion("idle", t).gaze[index]
            held = self._motion("idle", t, look).gaze[index]
            assert held - drift == pytest.approx(GAZE_TRACK_GAIN * look[index],
                                                 abs=1e-12), axis
        # Under one degree per tenth of the panel: the eyes do the looking, the head
        # only acknowledges it, so the composition never leaves the frame.
        assert (self._motion("idle", t_x, (0.8, 0.0)).yaw
                - self._motion("idle", t_x).yaw) == pytest.approx(
                    HEAD_TRACK_DEG * 0.8, abs=1e-12)

    def test_a_held_fixation_still_micro_saccades(self) -> None:
        """Dead-centre eye contact must not freeze the eyes into a stare."""
        travel = self._swing("idle", look=(0.0, 0.0))
        assert 0.03 < travel < self._swing("idle"), (
            f"{travel:.3f} px-equivalent of travel under contact")

    def test_thinking_eyes_move_more_than_idle_and_listening_less(self) -> None:
        idle = self._swing("idle")
        assert self._swing("thinking") > idle * 1.5, "thinking is a fixed stare"
        assert self._swing("listening") < idle * 0.6, "listening eyes are darting"

    def test_the_states_with_their_own_gaze_refuse_the_viewer(self) -> None:
        """An answer that is coming has to read as an answer, not as eye contact."""
        for state in NO_CONTACT_STATES:
            tracked = _portrait(head_motion=True)
            alone = _portrait(head_motion=True)
            for _ in range(60):
                a = tracked.update(1 / 30, state=state, look=(0.9, -0.6))
                b = alone.update(1 / 30, state=state)
            assert a == b, f"{state} let its own gaze be pulled onto the viewer"

    def test_the_clock_only_looks_at_someone_it_was_told_about(self) -> None:
        portrait = _portrait(head_motion=True)
        alone = _portrait(head_motion=True)
        for _ in range(90):     # 3 s, ten time constants of the look smoothing
            pose = portrait.update(1 / 30, state="idle", look=(-0.8, 0.0))
            alone.update(1 / 30, state="idle")
        assert portrait._look[0] == pytest.approx(-0.8, abs=0.01)
        assert pose.gaze[0] < -0.2, "a reported person never reached the eyes"
        for _ in range(90):
            pose = portrait.update(1 / 30, state="idle")
            expected = alone.update(1 / 30, state="idle")
        assert not portrait._contact, "the clock still believes it sees someone"
        assert abs(portrait._look[0]) < 0.01, "the eyes stayed pinned to the last place"
        # Back to exactly where a face that never saw anybody would have its eyes:
        # the drift band is ±0.3, so anything looser than this proves nothing.
        assert pose.gaze[0] == pytest.approx(expected.gaze[0], abs=0.02)

    def test_eye_contact_can_be_turned_off(self) -> None:
        tracked = _portrait(head_motion=True)
        off = _portrait(head_motion=True, eye_contact=False)
        plain = _portrait(head_motion=True)
        for _ in range(60):
            a = tracked.update(1 / 30, state="idle", look=(0.7, 0.2))
            b = off.update(1 / 30, state="idle", look=(0.7, 0.2))
            expected = plain.update(1 / 30, state="idle")
        assert a.gaze[0] > expected.gaze[0] + 0.2, "the knob does not track"
        assert b.gaze == expected.gaze, "the knob does not turn tracking off"

    def test_the_idle_brow_never_holds_still(self) -> None:
        """Natural eyebrow movements, and a brow frozen for a minute is the tell."""
        portrait = _portrait(head_motion=True)
        brows = [portrait.update(1 / 30, state="idle").brow for _ in range(int(20.0 * 30))]
        assert max(brows) - min(brows) > 0.02, "the brows are a photograph"
        assert min(brows) >= 0.0, "an idle brow dipped into a frown"
        assert max(brows) <= 0.086, "the idle brow raised into surprise"


class TestExpressionClock:
    def test_a_state_change_lerps_rather_than_cuts(self) -> None:
        portrait = _portrait(head_motion=False)
        for _ in range(60):
            portrait.update(1 / 30, state="idle")
        before = portrait.update(1 / 30, state="error").brow
        assert 0.0 < before < base_pose("error").brow

    def test_every_state_keeps_its_parameters_in_range(self) -> None:
        portrait = _portrait(blink_min_s=1.0, blink_max_s=1.4)
        for index in range(int(120.0 * 30)):
            pose = portrait.update(1 / 30, state=STATES[index // 600 % len(STATES)],
                                   speech=_speech([0.7] * 200), now=index / 30)
            assert 0.0 <= pose.blink_left <= 1.0
            assert 0.0 <= pose.jaw <= 1.0 and 0.0 <= pose.brow <= 1.0
            assert -1.0 <= pose.gaze[0] <= 1.0 and -1.0 <= pose.gaze[1] <= 1.0
            assert abs(pose.yaw) <= 12.0 and abs(pose.pitch) <= 8.0
            assert abs(pose.roll) <= 5.0

    def test_the_jaw_follows_a_spike_and_settles_when_the_audio_stops(self) -> None:
        portrait = _portrait(head_motion=False)
        payload = _speech([0.0, 0.0, 1.0, 1.0], rate=30.0, started_at=0.0)
        jaws = [portrait.update(1 / 30, state="speaking", speech=payload,
                               now=index / 30).jaw for index in range(4)]
        assert jaws[-1] > jaws[0]
        # `None` is the speaker's contract for "done": the mouth has to close.
        settled = [portrait.update(1 / 30, state="idle", speech=None).jaw
                   for _ in range(int(3.0 * 30))]
        assert settled[-1] < 0.02, "the jaw kept moving over silence"

    def test_head_motion_off_freezes_the_sway(self) -> None:
        portrait = _portrait(head_motion=False)
        yaw = {round(portrait.update(1 / 30, state="idle").yaw, 6) for _ in range(90)}
        assert len(yaw) == 1


class _RecordingRig:
    """Stands in for the mesh and remembers every pose it was asked to draw."""

    def __init__(self) -> None:
        self.frames: list[Pose] = []

    def render(self, pose: Pose) -> str:
        self.frames.append(pose)
        return "frame"


class TestDrawnFrame:
    """The pose the clock returns has to be the pose the pixels show.

    Everything else here reads the value `update()` hands back, and the blink
    counter climbs whether or not anyone draws it, so a face that blinks in the
    clock and sits stone-still on the panel passes every other test in this file.
    That is the failure this class exists to catch: it happened, and the operator
    saw it on the physical display before any measurement did.
    """

    def test_the_deepest_lid_asked_for_is_the_deepest_lid_drawn(self) -> None:
        rig = _RecordingRig()
        portrait = Portrait(rig, PortraitOptions(blink_min_s=1.0, blink_max_s=1.4),
                            rng=random.Random(11))
        asked = 0.0
        for _ in range(int(20.0 * 30)):
            pose = portrait.update(1 / 30, state="idle")
            portrait.render()
            asked = max(asked, pose.blink_left, pose.blink_right)
        assert portrait.blinks >= 2, "the clock never blinked, so nothing was proved"
        assert asked > 0.8, asked
        drawn = max(max(pose.blink_left, pose.blink_right) for pose in rig.frames)
        assert drawn == pytest.approx(asked), (
            f"the clock shut to {asked:.2f} but the rig was handed {drawn:.2f}")

    def test_a_spoken_syllable_opens_the_drawn_mouth(self) -> None:
        rig = _RecordingRig()
        portrait = Portrait(rig, PortraitOptions(head_motion=False),
                            rng=random.Random(11))
        payload = _speech([0.0, 0.0, 1.0, 1.0], rate=30.0, started_at=0.0)
        asked = []
        for index in range(4):
            asked.append(portrait.update(1 / 30, state="speaking", speech=payload,
                                         now=index / 30).jaw)
            portrait.render()
        assert max(asked) > 0.2, asked
        assert [pose.jaw for pose in rig.frames] == asked

    def test_the_lid_is_not_left_in_the_mood_the_next_frame_eases_from(self) -> None:
        # A blink belongs to one frame. Written into the blend source it leaks
        # sideways: the eye would still be easing shut after the clock said it was
        # open, which reads as drowsy rather than as blinking.
        portrait = Portrait(_RecordingRig(),
                            PortraitOptions(blink_min_s=1.0, blink_max_s=1.4),
                            rng=random.Random(11))
        shut = False
        for _ in range(int(20.0 * 30)):
            pose = portrait.update(1 / 30, state="idle")
            if max(pose.blink_left, pose.blink_right) > 0.5:
                shut = True
                assert portrait._pose.blink_left == 0.0
        assert shut, "no blink reached half shut, so nothing was checked"


class TestRigIntegration:
    """The real asset, at the real panel scale. This is what the kiosk blits."""

    @pytest.fixture(scope="class")
    def rig(self) -> Rig:
        # Mirror `PygameKiosk._open_portrait`: the rig is built at the height
        # the kiosk actually blits on a 600 px panel, measured off the live
        # texture, so this stays the real frame cost as the framing changes.
        from PIL import Image

        from app.ui.kiosk import PORTRAIT_HEIGHT_FACTOR

        tex_h = Image.open(ASSETS / "shresth.face.png").height
        return load_rig(ASSETS, out_scale=(600 * PORTRAIT_HEIGHT_FACTOR) / tex_h)

    def test_a_frame_is_his_face_with_a_matte(self, rig: Rig) -> None:
        frame = rig.render(Pose())
        assert frame.dtype == np.uint8 and frame.shape[2] == 4
        assert (frame.shape[0], frame.shape[1]) == (rig.out_h, rig.out_w)
        # The centre of the face is opaque and lit: an identity is on the screen.
        centre = frame[rig.out_h // 2, rig.out_w // 2]
        assert centre[3] == 255 and centre[:3].sum() > 120
        # And the corner is not: the matte is what keeps the old background plate
        # from ever coming back as a rectangle around the head.
        assert frame[2, 2][3] < 40

    def test_a_blink_moves_lid_pixels_and_nothing_else_changes_the_identity(
        self, rig: Rig
    ) -> None:
        neutral = rig.render(Pose())
        closed = rig.render(Pose(blink_left=1.0, blink_right=1.0))
        difference = np.abs(neutral[..., :3].astype(np.int16)
                            - closed[..., :3].astype(np.int16)).sum(axis=2)
        assert difference.max(axis=None) > 40, "the lid is not travelling"
        # The silhouette must not change: closing an eye is not resizing a head.
        assert np.abs(neutral[..., 3].astype(np.int16)
                      - closed[..., 3].astype(np.int16)).max() < 40

    def test_a_head_turn_shows_less_of_the_face(self, rig: Rig) -> None:
        neutral = rig.render(Pose())
        turned = rig.render(Pose(yaw=18.0))
        changed = np.abs(neutral[..., 3].astype(np.int16)
                         - turned[..., 3].astype(np.int16)).sum()
        assert changed > 20000, "the mesh did not rotate in space"
        # A yaw about the midline does not slide the head sideways, so a centroid
        # cannot see it. It hides one cheek: the same head, less of it on screen.
        assert _head_area(turned) < _head_area(neutral) * 0.98

    def test_the_model_measures_one_person(self, rig: Rig) -> None:
        model: FaceModel = rig.m
        assert model.eye_unit > 0
        # Both eyes exist, are on the same side of the midline, and are apart.
        left, right = model.eyes
        assert left["outer"][0] < model.mid < right["inner"][0] or \
            right["outer"][0] > model.mid
        assert abs(model.pupils[0][1] - model.pupils[1][1]) < model.eye_unit

    def test_the_globe_rides_with_the_opening(self, rig: Rig) -> None:
        """Open the aperture by lifting the lid and the iris has to come with it.

        The photograph has no iris above its own traced lash line, so the band the
        raised lid uncovers holds eyelid skin. Sampling it there paints a bright
        stripe inside the top of the eye; riding the globe by exactly the lift
        makes the band a continuation of the iris instead. This is the seam that
        keeps that constant honest.
        """
        for i, eye in enumerate(rig.eyes):
            traced = np.asarray(rig.m.eyes[i]["lid_up"], dtype=np.float64)
            lift = float(traced[:, 1].mean() - eye.upper[:, 1].mean())
            assert lift > 0.5, "the idle aperture never opened"
            assert abs(eye.ride - lift) <= 0.5, (
                "the globe does not ride with the lid: the aperture would show "
                "eyelid skin where the iris should be"
            )

    def test_the_idle_lid_sits_at_the_limbus_not_across_the_iris(self, rig: Rig) -> None:
        """The brief's acceptance line, in pixels: no lid across the pupil.

        The margin is read at the pupil's own column rather than at the lid's
        average, because a lid that clears the centre is what an operator sees.
        """
        for eye in rig.eyes:
            lid = _margin_at(eye.upper, float(eye.pupil[0]))
            pupil_y = float(eye.pupil[1] - eye.ride)
            assert pupil_y - lid >= 0.70 * rig.m.iris_r, (
                "the upper lid covers too much of the iris"
            )
            # And it still touches the cornea. A lid hovering off the limbus is
            # not an alert eye, it is a startled one.
            assert lid > pupil_y - rig.m.iris_r, "the lid floats free of the iris"

    def test_both_eyes_rest_at_the_same_level(self, rig: Rig) -> None:
        """Natural asymmetry is kept; one eye hanging lower is a droop."""
        mrd = [float(eye.pupil[1] - eye.ride) - _margin_at(eye.upper, float(eye.pupil[0]))
               for eye in rig.eyes]
        assert abs(mrd[0] - mrd[1]) <= 0.08 * rig.m.iris_r, "the lids rest unevenly"
        assert min(mrd) >= 0.70 * rig.m.iris_r, "the lower lid is the sleepy one"

    def test_the_idle_eye_shows_most_of_its_iris(self, rig: Rig) -> None:
        """Alertness as a ratio, so a future tune cannot quietly slide back.

        The traced photograph alone measured 0.73 / 0.67 of the iris column --
        he was resting when it was taken, and at the size the panel now draws
        the face that reads as a face that never woke up.
        """
        for eye in rig.eyes:
            x = float(eye.pupil[0])
            column = _margin_at(eye.lower, x) - _margin_at(eye.upper, x)
            assert column / (2.0 * rig.m.iris_r) >= 0.74, "the aperture is too narrow"

    def test_a_blink_still_shuts_on_the_measured_line(self, rig: Rig) -> None:
        """Raising the rest opening lengthens the travel; it must not move the
        destination, or the lid closes on a line no photograph ever had."""
        for i, eye in enumerate(rig.eyes):
            x = float(eye.pupil[0])
            traced_up = np.asarray(rig.m.eyes[i]["lid_up"], dtype=np.float64)
            traced_dn = np.asarray(rig.m.eyes[i]["lid_dn"], dtype=np.float64)
            expected = _margin_at(traced_up, x) + (
                _margin_at(traced_dn, x) - _margin_at(traced_up, x)) * CLOSURE_TRAVEL
            lands = _margin_at(eye.upper, x) + _margin_at(eye.travel_up, x)
            assert abs(lands - expected) <= 0.5, "the blink moved its shut line"

    def test_a_full_blink_leaves_no_aperture(self, rig: Rig) -> None:
        """The two margins have to coincide, or the shut eye shows iris.

        The panel capture that started this showed a dark arc under a closed lid:
        the upper lid stopped at four fifths of the aperture and the lower lid rode
        only a third of what was left, so a sliver of globe stayed painted between
        them. A blink is the lids meeting, and this is that claim made checkable.
        """
        for eye in rig.eyes:
            stack = rig._eye_stack(eye, 1.0)
            up = _margin_at(stack[:9], float(eye.pupil[0]))
            dn = _margin_at(stack[9:18], float(eye.pupil[0]))
            assert abs(up - dn) <= 0.01, f"the lids miss each other by {dn - up:.2f} px"

    def test_the_lower_lid_holds_still_until_the_eye_is_nearly_shut(
        self, rig: Rig
    ) -> None:
        """A linear lower-lid ride turns a half-blink into a squint."""
        eye = rig.eyes[0]
        x = float(eye.pupil[0])

        def lower(blink: float) -> float:
            return _margin_at(rig._eye_stack(eye, blink)[9:18], x)

        rest, quarter, full = lower(0.0), lower(0.25), lower(1.0)
        moved = (quarter - rest) / max(1e-6, abs(full - rest))
        assert moved < 0.1, "the lower lid is a quarter of the way at a quarter blink"

    def test_a_closed_eye_hides_the_eye_it_was_built_from(self, rig: Rig) -> None:
        """No iris, no pupil, no sclera, no ring - measured inside the iris disc.

        The two lids geometrically meeting is not the same claim as nothing of the
        open eye showing through them: the base canvas of a frame is his warped
        *open* face, so every pixel a lid substitute misses is still eye. This is
        the capture that started it - a dark arc under a shut lid.
        """
        open_frame = rig.render(Pose())
        shut_frame = rig.render(Pose(blink_left=1.0, blink_right=1.0))
        for eye in rig.eyes:
            x, y = (int(round(v * rig.out_scale)) for v in eye.pupil)
            r = max(2, int(round(0.70 * rig.m.iris_r * rig.out_scale)))
            gy, gx = np.ogrid[-r:r + 1, -r:r + 1]
            disc = (gx * gx + gy * gy) <= r * r
            box = (slice(y - r, y + r + 1), slice(x - r, x + r + 1))
            open_box = open_frame[box][..., :3].astype(np.int16)[disc]
            shut_box = shut_frame[box][..., :3].astype(np.int16)[disc]
            # The darkest few pixels of the disc are the pupil, and a closed eye
            # cannot have one: whatever is left in there is skin, not eye.
            assert open_box.min() <= 12, "the open eye holds no pupil to hide"
            darkest_open = float(np.percentile(open_box, 1))
            darkest_shut = float(np.percentile(shut_box, 1))
            assert darkest_shut >= darkest_open + 12.0, (
                f"a closed eye keeps a {darkest_shut:.0f} value pixel where its "
                f"pupil was {darkest_open:.0f} - the eye is showing through the lid")
            # Skin is brighter than an iris, so the disc as a whole has to lift.
            assert shut_box.mean() > open_box.mean() * 1.25, (
                "the closed lid is no lighter than the iris it replaced")

    def test_the_closed_lid_holds_no_crescent(self, rig: Rig) -> None:
        """Nothing inside a shut lid may be as deep as the arc that started this.

        The travelling lid unfolds from a strip of skin above its margin, and that
        strip carries the brow's shadow and the lid's own crease down over the eye.
        With the closed-eye state switched off, the row through the middle of a shut
        lid measures a 54-point trough on one eye and 33 on the other, both of them
        a seven-pixel arc above the closure line - which is the "dark arc under the
        closed lid" the panel reported. A real closed lid does have shading, so this
        is not a demand for a flat dome: it is a bound on how deep a feature inside
        the lid is allowed to be. The same two eyes with the state on measure 16 and
        16, and the row is one smooth trough instead of two stacked ones.
        """
        pose = Pose(blink_left=1.0, blink_right=1.0)
        lum = rig.render(pose)[..., :3] @ np.array([0.299, 0.587, 0.114],
                                                   dtype=np.float32)
        for eye in rig.eyes:
            # Output pixels, not the stack's source ones: the seam has to be where
            # the lids actually met in the frame being measured. A first draft of
            # this test read the untransformed stack and passed while asserting on
            # cheek skin sixty rows below the eye.
            frame = rig._split(rig._transform(rig._eye_stack(eye, 1.0), pose))
            seam = int(round(float(frame["lower"][:, 1].mean())))
            x = int(round(float(frame["pupil"][0])))
            band = lum[seam - 20:seam + 3, x - 14:x + 15].mean(axis=1)
            depth = float(np.median(band) - band.min())
            assert depth <= 28.0, (
                f"the closed lid carries a {depth:.0f}-point feature; without the "
                "closed-eye state the same two eyes measure 54 and 33")

    def test_teeth_are_absent_until_the_lips_clear_them(self, rig: Rig) -> None:
        """A shut mouth shows no enamel, and it is the aperture that decides."""
        open_mouth = _enamel_count(rig, Pose(jaw=0.85, spread=0.6))
        assert open_mouth > 40, "a wide mouth bares no teeth to compare against"
        assert _enamel_count(rig, Pose()) == 0
        # A barely-parted mouth is all lip rim and soft shading; whatever bright
        # pixels the feather leaves are a rounding error against a row of teeth.
        assert _enamel_count(rig, Pose(jaw=0.12)) < open_mouth * 0.05, (
            "a nearly closed mouth shows teeth")

    def test_the_tooth_row_is_a_different_shape_per_viseme(self, rig: Rig) -> None:
        """The same loudness must not wear the same teeth.

        Every envelope-driven mouth shows one fixed band, which is what the panel
        capture read as a grey rectangle. The levers are the viseme table's own
        spread, pucker and lower, so this asserts the row answers them.
        """
        stretched = _enamel_count(rig, Pose(jaw=0.85, spread=0.8))
        rounded = _enamel_count(rig, Pose(jaw=0.85, pucker=0.9))
        bared = _enamel_count(rig, Pose(jaw=0.85, lower=0.9))
        assert stretched > rounded, "a stretched mouth does not bare more than a round one"
        assert rounded < bared, "a rounded mouth does not cover more than a lifted lip"

    def test_render_cost_is_measurable_not_assumed(self, rig: Rig) -> None:
        started = time.perf_counter()
        for _ in range(20):
            rig.render(Pose(jaw=0.4, blink_left=0.3, blink_right=0.3))
        ms = (time.perf_counter() - started) * 1000 / 20
        print(f"portrait frame: {ms:.1f} ms at {rig.out_w}x{rig.out_h}")
        assert ms < 60.0, ("a talking frame on the Pi measured 45 ms; this is the "
                           "device bound, not a host's guess")


class TestScreenGeometry:
    """The face gets the panel; the truth gets a press.

    Two assets, one photograph. The warp texture is head-and-neck (a 500x755
    crop in which the crown is at y=28 and the chin at y=610, both measured off
    the rig) and the shoulders are a static plate cut from the same reference.
    The plate is placed *from* the head, so these tests pin the figure's two
    halves to each other as well as to the panel.
    """

    HEAD = (500, 755)
    HEAD_CROP = (560.0, 0.0, 1060.0, 755.0)
    BUST_SRC = (250.0, 555.0, 1450.0, 745.0)

    def _bust(self, width: int = 1024, height: int = 600):
        from app.ui.kiosk import bust_rect

        return bust_rect(width, height, self.HEAD, self.HEAD_CROP, self.BUST_SRC)

    def test_the_head_dominates_and_is_centred(self) -> None:
        from app.ui.kiosk import head_band, portrait_rect

        left, top, width, height = portrait_rect(1024, 600, self.HEAD)
        assert abs(left + width / 2 - 512) <= 1, "the face is the focus; it is off centre"
        # The brief: do not shrink the face to make room for panels. The head
        # proper - crown to chin, both measured - owns 65-75% of the panel.
        assert top == 0
        band_l, band_r, chin = head_band(1024, 600, self.HEAD)
        crown = top + int(height * 28.0 / 755.0)
        assert 0.65 * 600 <= chin - crown <= 0.75 * 600, "the head is no longer the subject"
        assert band_l < band_r and chin < 600, "the face has left the panel"

    def test_the_shoulders_are_his_and_meet_the_neck(self) -> None:
        from app.ui.kiosk import head_band, portrait_rect

        left, top, _width, height = portrait_rect(1024, 600, self.HEAD)
        bl, br, chin = head_band(1024, 600, self.HEAD)
        bx, by, bw, bh = self._bust()
        # The plate is placed by the head's scale and nothing else: every edge is
        # the head's own source-to-panel scale applied to the rectangle it was cut
        # from, to within the pixel it lands on. A second, independently tuned
        # number for the jacket is what this catches.
        scale = height / (self.HEAD_CROP[3] - self.HEAD_CROP[1])
        assert abs(bw - (self.BUST_SRC[2] - self.BUST_SRC[0]) * scale) <= 1
        assert abs(bh - (self.BUST_SRC[3] - self.BUST_SRC[1]) * scale) <= 1
        assert abs(bx - (left + (self.BUST_SRC[0] - self.HEAD_CROP[0]) * scale)) <= 1
        assert abs(by - (top + (self.BUST_SRC[1] - self.HEAD_CROP[1]) * scale)) <= 1
        # Tucked behind the neck, not floating below it: the plate's top must
        # start inside the head's own span and above the chin.
        assert top < by < chin < by + bh, "the collar has separated from the neck"
        # Broad enough to read as a physique. His shoulders are not symmetric in
        # the reference, so the plate is not symmetric on the panel either - what
        # has to hold is that its source window brackets the head crop, and that
        # it therefore reaches past the head band on both sides at any size.
        assert self.BUST_SRC[0] < self.HEAD_CROP[0]
        assert self.BUST_SRC[2] > self.HEAD_CROP[2]
        assert bx < bl and bx + bw > br
        assert by + bh > 554, "the plate's cut edge is visible above the nav bar"

    def test_the_greeting_never_sits_on_the_head(self) -> None:
        from app.ui.kiosk import greeting_rect, head_band

        gx, gy, gw, gh = greeting_rect(1024, 600)
        band_left, _band_right, _chin = head_band(1024, 600, self.HEAD)
        # The bubble may share the frame with his shoulders - the plate's edge
        # is not the face - but it must stop where the head band starts.
        assert gx + gw <= band_left
        assert gy >= 58, "the bubble stays clear of the top bar"

    def test_the_nav_bar_never_covers_the_face(self) -> None:
        from app.ui.kiosk import footer_rect, head_band

        _fx, fy, _fw, fh = footer_rect(1024, 600, info_open=False)
        _band_l, _band_r, chin = head_band(1024, 600, self.HEAD)
        # Brief: the bottom navigation may overlap the torso, never the face.
        assert fy >= chin, "the strip has crept up onto the head"
        assert fy + fh <= 600, "the strip fell off the panel"

    def test_the_toggle_never_touches_the_halt_control(self) -> None:
        from app.ui.kiosk import estop_box, info_button_rect

        for state in (False, True):
            bx, by, bw, bh = info_button_rect(1024, 600, info_open=state)
            e_left, e_top, e_right, e_bottom = estop_box(1024, 600)
            # Both are press targets on a resistive screen. Overlapping boxes is
            # a tap the operator cannot aim.
            clear = (bx + bw <= e_left or bx >= e_right
                     or by + bh <= e_top or by >= e_bottom)
            assert clear, (state, (bx, by, bw, bh), (e_left, e_top, e_right, e_bottom))
            assert by >= 0 and by + bh <= 600

    def test_every_verdict_lands_inside_the_open_panel(self) -> None:
        from app.ui.kiosk import info_panel_rect, row_geometry

        px, py, pw, ph = info_panel_rect(1024, 600)
        bands = row_geometry(1024, 600, 8)
        assert bands[0][1] >= px + 16, "the first glyph is inside the glass"
        assert bands[-1][2] + 18 <= py + ph, "the last row fell off the panel"

    def test_the_strip_does_not_double_up_on_the_lowest_row(self) -> None:
        from app.ui.kiosk import footer_rect, info_panel_rect

        fx, _fy, fw, _fh = footer_rect(1024, 600, info_open=True)
        assert fx + fw < info_panel_rect(1024, 600)[0]
        closed = footer_rect(1024, 600, info_open=False)
        assert closed[2] > fw, "with the dashboard away the strip uses the room"

    def test_the_strip_keeps_the_halt_control_clear(self) -> None:
        from app.ui.kiosk import estop_box, footer_rect

        fx, fy, fw, fh = footer_rect(1024, 600, info_open=False)
        assert fx + fw <= estop_box(1024, 600)[0]


class TestDisplayModel:
    def test_the_address_and_the_clip_are_carried_through(self) -> None:
        from app.ui.kiosk import KioskView

        snapshot = {"updated_at": time.time(), "components": {}, "overall": "ok",
                    "address": "10.42.0.7", "speech": _speech([0.5] * 8),
                    "face_state": "speaking", "simulated": False}
        view = KioskView.from_snapshot(snapshot)
        assert view.address == "10.42.0.7"
        assert view.speech is not None and view.speech["env"][0] == 0.5

    def test_a_stale_feed_drops_the_clip_it_cannot_still_be_playing(self) -> None:
        # A payload that stopped being refreshed is not a sound still in the air:
        # keeping it would leave the jaw working over a silent room.
        from app.ui.kiosk import KioskView

        snapshot = {"updated_at": time.time() - 30.0, "components": {},
                    "address": "10.42.0.7", "speech": _speech([0.5] * 8)}
        view = KioskView.from_snapshot(snapshot, now=time.time())
        assert view.speech is None

    def test_no_snapshot_invents_an_address(self) -> None:
        from app.ui.kiosk import KioskView

        assert KioskView.from_snapshot(None).address == ""

    def test_the_greeting_covers_every_state_the_board_can_report(self) -> None:
        from app.ui.kiosk import GREETING

        for state in STATES:
            assert state in GREETING, f"{state} would fall through to the idle line"
            assert all(part for part in GREETING[state])


def _margin_at(poly: np.ndarray, x: float) -> float:
    """The height of a lid contour at one column.

    The samples run outer-to-inner, which is left-to-right for one eye and
    right-to-left for the other, so the contour is sorted before it is read.
    """
    order = np.argsort(poly[:, 0])
    return float(np.interp(x, poly[order, 0], poly[order, 1]))


def _head_area(frame: np.ndarray) -> float:
    """Opaque pixels of the head proper. A yaw shows less of a face."""
    crown = frame[:int(frame.shape[0] * 0.6), :, 3]
    return float((crown > 128).sum())


def _enamel_count(rig: Rig, pose: Pose) -> int:
    """Pixels inside the aperture that read as enamel rather than as a cavity.

    Sampled inside the mouth polygon only, because the lips themselves are warm and
    bright and would answer any threshold. Enamel is the one bright, desaturated and
    blue-cool thing inside a mouth; the cavity is none of those.
    """
    from app.ui.facegrid import mouth_aperture

    opening = mouth_aperture(pose)
    if opening <= 0.03:
        return 0
    poly = rig._mouth_polygon(opening, pose)
    frame = rig.render(pose)[..., :3].astype(np.int16)
    x0, y0 = np.floor(poly.min(axis=0)).astype(int)
    x1, y1 = np.ceil(poly.max(axis=0)).astype(int) + 1
    box = frame[max(0, y0):y1, max(0, x0):x1]
    if box.size == 0:
        return 0
    r, g, b = box[..., 0], box[..., 1], box[..., 2]
    return int(((r > 120) & (g > 110) & (b > 95) & (b >= r - 60) & (r - g < 60)).sum())


def test_blink_travel_window_is_short_enough_to_read_as_a_blink() -> None:
    assert 0.1 <= BLINK_S <= 0.3
