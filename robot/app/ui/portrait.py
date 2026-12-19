"""The animation clock that drives the mesh portrait.

`facegrid.Rig` turns a `Pose` into pixels and knows nothing about time. This
module is the other half: it decides *when* to blink, where the gaze drifts, how
hard the jaw opens, and how one expression lerps into the next. It is deliberately
free of pygame so the whole clock can be unit-tested by stepping `dt` on a host
with no display, and so the kiosk's only job is to blit what comes back.

Every number here exists to satisfy one rule from the brief: the same face must
stay on screen. Expressions are therefore lerped, never switched - a state change
moves the target pose and the clock walks the current pose to it.
"""

from __future__ import annotations

import logging
import math
import random
import time
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

from app.ui.facegrid import Pose
from app.voice.visemes import blend, decode_track, sample_at

logger = logging.getLogger("robot.ui.portrait")

# A state change reads as a change of mood, not a jump cut, at roughly this time
# constant. Much slower and the face looks drugged when it is asked a question.
EXPRESS_TAU_S = 0.38
# The jaw has to track syllables, so it is smoothed over one or two frames.
# At 0.07 s a two-word gap in fast speech never closed, which read as mouthing
# vowels with no consonants in them.
LIP_ATTACK_S = 0.020
# Closing is a hair slower than opening, never a lot: a jaw that lags its onset
# puts the mouth on the frame after the sound, and that is the one lip-sync error
# a viewer reads instantly even when the shape is right.
LIP_RELEASE_S = 0.030
# How the mouth leaves a sentence: slowly enough that the last syllable does not
# snap shut, quickly enough that a stopped clip is not a face still talking.
LIP_DECAY_S = 0.30
# Below this the mouth is shut, not slack: a jaw held at 0.01 is invisible in the
# numbers and a half-open almond on screen.
JAW_SHUT = 0.02
# A measured frame this quiet has no mouth movement in it, however well the
# phoneme model says a vowel is scheduled to be landing right now.
SILENCE_LEVEL = 0.10
# ...and a frame this loud is where the model's opening is allowed in full. The
# ramp between the two is what makes the mouth follow the audio rather than the
# transcript: the shape is the phoneme's, the size of the hole is the sound's.
JAW_FULL_LEVEL = 0.55
# Lid travel, close and open together. The panel was measured drawing a frame every
# 73-109 ms, and a 0.17 s blink is one to three of those: the fully shut instant sits
# at the middle of the travel, so on the slowest frames it was never on screen at all.
# 0.30 s is still an ordinary human blink and puts the closed lid on two frames minimum.
BLINK_S = 0.30
# The two lids do not travel in perfect lockstep. A real one follows the other by
# a couple of hundredths of a second; more than that reads as a droop, less is
# invisible, and this window is the whole difference between a face and a mask.
BLINK_LAG_MIN_S = 0.012
BLINK_LAG_MAX_S = 0.026
# Blinking is not a clean Poisson process: the commonest deviation is the double,
# two travels a tenth of a second apart. Without it the clock is statistically too
# regular, which is exactly the "random animation" the brief refuses.
DOUBLE_BLINK_P = 0.22
DOUBLE_BLINK_GAP_S = (0.06, 0.16)
# Blinking while the voice is talking. A face whose eyes hold still for four
# seconds of mouth movement reads as a dubbing, so during a clip the lid is paced
# on a shorter clock than idle, and a blink that comes due while the jaw is open
# waits for the syllable gap. The lids and the mouth take turns rather than
# closing over each other on the same frame.
SPEAK_BLINK_MIN_S = 1.2
SPEAK_BLINK_MAX_S = 3.0
# The mouth reads as shut below this smoothed level...
SPEAK_QUIET_JAW = 0.18
# ...and a due blink will hold for that gap at most this long. Without the bound
# a long loud phrase starves the eyes, which is the failure being fixed.
BLINK_HOLD_MAX_S = 0.5
# Idle head drift: three incommensurate periods so the head never settles into a
# visible cycle. Amplitudes are degrees, and small - a kiosk head is heard more
# than it is seen.
DRIFT = ((13.0, 6.0), (9.3, 3.4), (17.0, 2.1))   # (period_s, amplitude_deg)
GAZE_PERIOD_S = 21.0
# Thinking is not a fixed stare at the ceiling: the eye leaves one fixation and
# lands on the next several times a second, which is where the effort is read
# from. The gain multiplies the same saccades the idle face makes.
THINKING_SACCADE_GAIN = 2.1
# A held state gets small eye movements and no head sway; listening gets the
# steadiest eyes on the panel, because the person is talking to this face.
STEADY_STATES = ("listening",)
STEADY_SACCADE_GAIN = 0.35
# The micro-saccade: one slow horizontal fixation drift and one faster vertical,
# on incommensurate periods so the pair never traces a circle the viewer can count.
SACCADE_X_PERIOD_S = GAZE_PERIOD_S / 3.0
SACCADE_X_AMP = 0.30
SACCADE_Y_PERIOD_S = 5.7
SACCADE_Y_AMP = 0.16
SACCADE_Y_PHASE = 0.6
# Idle eyebrow travel: two incommensurate sines, kept above the neutral line.
# A brow that is literally frozen for a minute is the tell the brief calls fake.
BROW_FLUTTER = ((7.3, 0.055, 0.0), (3.1, 0.030, 1.9))
# Eye contact. When the eye system reports a person in front of the panel the
# gaze converges on them instead of drifting, and the head turns a fraction of
# the way - enough to read as acknowledgement, not enough to leave the composition.
GAZE_TRACK_GAIN = 0.75
HEAD_TRACK_DEG = 3.5
LOOK_TAU_S = 0.28
# A micro-saccade under eye contact. A fixation held perfectly still for four
# seconds is the other way to fail this brief, and it reads as a stare.
TRACK_JITTER_GAIN = 0.33
# States whose gaze is the message. Pulling these onto the viewer would destroy
# the cue that says an answer is coming, and a face that stares straight ahead
# while reporting a warning looks like it is not reading its own state.
NO_CONTACT_STATES = ("thinking", "warning", "error", "degraded",
                     "clarification_needed")
# States the operator must be able to read at a glance from across the room, so
# they get a held pose rather than the idle drift.
_BASE = {
    "idle": Pose(smile=0.06),
    # A bowed head, not a lowered lid. Booting used to hold both lids at 0.40 for
    # as long as the panel had no fresh status, which is exactly the stretch an
    # operator watches, and it read as a face that never wakes up. The state stays
    # legible from the pitch; the eyes stay open.
    "booting": Pose(pitch=4.0),
    "initializing": Pose(pitch=4.0),
    "listening": Pose(brow=0.22, smile=0.14, roll=2.0, gaze=(0.0, 0.10)),
    "thinking": Pose(brow=0.14, gaze=(0.34, -0.30), yaw=6.0, roll=-2.5),
    "speaking": Pose(brow=0.26, smile=0.16),
    "smiling": Pose(smile=0.80, brow=0.26, pitch=3.0),
    "task_complete": Pose(smile=0.80, brow=0.26, pitch=3.0),
    "clarification_needed": Pose(brow=0.30, gaze=(0.24, -0.18), roll=1.5),
    "warning": Pose(brow=0.46, pucker=0.24, pitch=-3.0, yaw=-4.0),
    "degraded": Pose(brow=0.34, pucker=0.14, pitch=-2.0),
    "error": Pose(brow=0.55, pucker=0.36, pitch=-4.0, yaw=-6.0),
    "blinking": Pose(smile=0.06),
}


def base_pose(state: str) -> Pose:
    return _BASE.get(str(state), _BASE["idle"])


def envelope_at(speech: dict[str, Any] | None, *, now: float) -> float | None:
    """The measured loudness of the clip playing right now, or None.

    `started_at` is a `time.time()` taken by the voice thread immediately before
    `aplay` was spawned, so the kiosk reads it against the same wall clock. None
    means no clip is in flight; 0.0 means a clip is playing that carried no
    usable level. The distinction matters to the jaw: one closes, one waits.
    """
    if not speech:
        return None
    env = speech.get("env") or []
    if not env:
        return 0.0
    rate = float(speech.get("rate") or 30.0) or 30.0
    elapsed = now - float(speech.get("started_at") or 0.0)
    if elapsed < 0.0:
        return 0.0
    index = int(elapsed * rate)
    if index >= len(env):
        # The clip is over. Clamping to its last frame instead leaves the jaw
        # hanging open at whatever loudness the mouth happened to be at.
        return None
    return float(env[index])


Levers = tuple[float, float, float, float, float]


def mouth_at(speech: dict[str, Any] | None, *, now: float) -> Levers | None:
    """What the lips are doing at one instant: (jaw, spread, pucker, close, lower).

    Three sources of truth, in order of trust. A viseme track - the phonemes the
    TTS engine itself produced, placed by measured word durations and snapped onto
    measured gaps - gives the *shape*. The loudness envelope gives the *size* of
    the opening, because the audio is what the viewer is hearing and a mouth that
    opens across a measured silence is an error they read instantly. With no track
    this degrades to the old loudness-only jaw; with neither it returns None and
    leaves the mouth alone, which is the whole point of "keep the mouth naturally
    closed when speech stops".
    """
    if not speech:
        return None
    level = envelope_at(speech, now=now)
    if level is None:
        return None
    spans = decode_track(speech)
    if not spans:
        return (level, 0.0, 0.0, 0.0, 0.0)
    out, weight_out, incoming, weight_in = sample_at(
        spans, max(0.0, now - float(speech.get("started_at") or 0.0)))
    jaw, spread, pucker, close, lower = blend(out, weight_out, incoming, weight_in)
    if speech.get("env"):
        jaw *= min(1.0, max(0.0, (level - SILENCE_LEVEL)
                            / (JAW_FULL_LEVEL - SILENCE_LEVEL)))
    return (jaw, spread, pucker, close, lower)


@dataclass
class PortraitOptions:
    blink_min_s: float = 3.0
    blink_max_s: float = 6.0
    head_motion: bool = True
    lip_sync: bool = True
    # How often a blink is followed by a second one. Real lids do this; a clock
    # that never does is countable as machinery.
    double_blink_p: float = DOUBLE_BLINK_P
    # Follow the person the eye system reports, instead of drifting. Turned off
    # with the vision it depends on, never by guessing.
    eye_contact: bool = True
    expression: str = ""


@dataclass
class _Lips:
    """The mouth's five levers, kept off the mood pose and smoothed here.

    They are not part of `Pose`'s expression lerp because that lerp runs on a
    0.38 s time constant and a vowel is 90 ms: a mood filter is exactly what
    turns lip-sync into a slow yawn. Each lever moves on the audio's own clock.
    """

    jaw: float = 0.0
    spread: float = 0.0
    pucker: float = 0.0
    close: float = 0.0
    lower: float = 0.0

    def follow(self, target: Levers, dt: float) -> None:
        # Asymmetric: the lips snap onto the measured shape and ease off it. A
        # symmetric filter lags the onset by a frame, which puts the mouth on the
        # beat after the sound - the one lip-sync error a viewer reads instantly
        # even when the shape is right.
        for name, value in zip(_LIP_FIELDS, target, strict=True):
            current = getattr(self, name)
            tau = LIP_ATTACK_S if value > current else LIP_RELEASE_S
            setattr(self, name, current + (value - current) * (1.0 - math.exp(-dt / tau)))

    def decay(self, dt: float) -> None:
        """The mouth eases shut when the audio stops; it does not snap shut."""
        for name in _LIP_FIELDS:
            setattr(self, name, getattr(self, name) * math.exp(-dt / LIP_DECAY_S))


# Declaration order is the order of a `Levers` tuple, so the fields and the
# payload cannot drift apart without this list being the thing that broke.
_LIP_FIELDS = tuple(f.name for f in fields(_Lips))


class Portrait:
    """One identity, animated. Holds the current pose and advances it in time."""

    def __init__(self, rig: Any, options: PortraitOptions | None = None,
                 *, rng: random.Random | None = None) -> None:
        self.rig = rig
        self.opts = options or PortraitOptions()
        self._rng = rng or random.Random()
        self._t = 0.0
        self._next_blink = self._rng.uniform(self.opts.blink_min_s, self.opts.blink_max_s)
        self._blink_started = -1.0
        self._blink_len = BLINK_S
        self._blink_lag = 0.0
        self._double_due = -1.0
        self._double_pending = False
        self._blink_hold = 0.0
        self._look = (0.0, 0.0)
        self._contact = False
        self._pose = base_pose("booting")
        # The pose the last frame was drawn with. Separate from `_pose` because
        # `_pose` is the mood the next frame lerps away from, and a blink must not
        # be part of that: a lid that is in the blend source eases out of the eye
        # over several frames instead of snapping shut.
        self._drawn = self._pose
        self._lips = _Lips()
        self.blinks = 0
        self.doubles = 0

    @property
    def _jaw(self) -> float:
        """The blink clock's view of the mouth: how open it is right now."""
        return self._lips.jaw

    # -- clock ------------------------------------------------------------ #

    def update(self, dt: float, *, state: str, speech: dict[str, Any] | None = None,
               now: float | None = None,
               look: tuple[float, float] | None = None) -> Pose:
        dt = max(0.0, float(dt))
        self._t += dt
        lips = (mouth_at(speech, now=(now if now is not None else time.time()))
                if self.opts.lip_sync else None)
        # The lid clock reads the mouth it is sharing the screen with, so it runs
        # on the previous frame's jaw. One frame at 30 Hz is not a lip-sync error.
        self._advance_blink(dt, lips is not None)
        self._advance_look(dt, look, state)
        if lips is None:
            self._lips.decay(dt)
        else:
            self._lips.follow(lips, dt)
        target = base_pose(state)
        if self.opts.head_motion:
            target = _add_motion(target, self._t, state,
                                 look=self._look if self._contact else None)
        if lips is not None:
            target = _talking(target, self._lips.jaw, self._t)
        # Blink and mouth are not part of the mood lerp: the lid travels on its own
        # clock and the lips follow a measured sound, so both are applied to the
        # blended pose rather than being lerped toward.
        self._pose = self._pose.blended(target, 1.0 - math.exp(-dt / EXPRESS_TAU_S))
        pose = _with_blink(self._pose, *self._lid_values())
        lips_now = self._lips
        if lips_now.jaw > JAW_SHUT:
            pose = _replace(pose, jaw=min(1.0, lips_now.jaw))
        # The shape levers are written even when the jaw is shut, because a pressed
        # /m/ has no opening at all and is still the most visible sound in a word.
        pose = _replace(pose, spread=lips_now.spread, close=lips_now.close,
                        lower=lips_now.lower)
        if lips_now.pucker > pose.pucker:
            # A round vowel rides on top of the expression's own pucker instead of
            # replacing it: a surprised face saying "who" is still surprised.
            pose = _replace(pose, pucker=min(1.0, lips_now.pucker))
        self._drawn = pose
        return pose

    def _tracks(self, state: str) -> bool:
        """Whether the eyes should be on the person or on the thought.

        Eye contact during `thinking` would destroy the one cue that says the
        answer is coming, and a face that stares through a warning looks like it
        is not reading its own state. Every other state is a face turned to
        whoever is standing in front of it.
        """
        return self.opts.eye_contact and state not in NO_CONTACT_STATES

    def _advance_look(self, dt: float, look: tuple[float, float] | None,
                      state: str) -> None:
        # Contact is a fact about this frame, not a value that can be remembered:
        # the instant the eye system stops reporting a person, the face goes back to
        # drifting. The smoothed offset keeps easing to centre so the eyes do not
        # snap, but the widened saccade returns with it.
        self._contact = look is not None and self._tracks(state)
        target = look if self._contact else (0.0, 0.0)
        k = 1.0 - math.exp(-dt / LOOK_TAU_S)
        self._look = (self._look[0] + (target[0] - self._look[0]) * k,
                      self._look[1] + (target[1] - self._look[1]) * k)

    def _advance_blink(self, dt: float, talking: bool) -> None:
        if talking:
            self._pace_for_speech()
        if self._blink_started >= 0.0:
            if self._t >= self._blink_started + self._blink_len + self._blink_lag:
                # Both lids have finished travelling. A blink drawn as a double
                # gets its second closure a heartbeat after the eye reopened, on
                # the same clock - not as a new blink out of the blue.
                self._blink_started = -1.0
                if self._double_pending:
                    self._double_pending = False
                    self._double_due = self._t + self._rng.uniform(*DOUBLE_BLINK_GAP_S)
                    return
                self._schedule_next(talking)
            return
        if self._double_due >= 0.0:
            if self._t < self._double_due:
                return
            if self._holds_for_speech(talking, dt):
                return
            self._double_due = -1.0
            self._begin_blink(second=True)
            return
        if self._t >= self._next_blink:
            if self._holds_for_speech(talking, dt):
                return
            self._double_pending = self._rng.random() < self.opts.double_blink_p
            self._begin_blink(second=False)

    def _holds_for_speech(self, talking: bool, dt: float) -> bool:
        """The lid comes due while the mouth is open, so it waits for the gap.

        Both the scheduled blink and a double's second closure take turns this way,
        which is what keeps "blinking should not interrupt lip synchronization" true
        across a whole answer rather than only across its first syllable. Bounded,
        because a phrase that never opens a gap is not worth frozen eyes.
        """
        if (talking and self._jaw > SPEAK_QUIET_JAW
                and self._blink_hold < BLINK_HOLD_MAX_S):
            self._blink_hold += dt
            return True
        return False

    def _begin_blink(self, *, second: bool) -> None:
        self._blink_started = self._t
        self._blink_hold = 0.0
        self._blink_len = self._rng.uniform(BLINK_S * 0.8, BLINK_S * 1.5)
        # The far lid leaves a moment after the near one. Under a 30 Hz frame this
        # is a lid that arrives slightly behind, over it and the face is winking.
        self._blink_lag = self._rng.uniform(BLINK_LAG_MIN_S, BLINK_LAG_MAX_S)
        self.blinks += 1
        if second:
            self.doubles += 1

    def _schedule_next(self, talking: bool) -> None:
        # "Slight variation", from the brief: the gap is redrawn every blink so
        # the face never becomes a metronome the operator can count. A blink
        # that just landed during speech is redrawn on the speech clock, which
        # is what keeps the lids moving across a long answer.
        low, high = ((SPEAK_BLINK_MIN_S, SPEAK_BLINK_MAX_S) if talking
                     else (self.opts.blink_min_s, self.opts.blink_max_s))
        self._next_blink = self._t + self._rng.uniform(low, high)

    def _pace_for_speech(self) -> None:
        """A clip that starts after a long idle wait must not run with frozen eyes.

        The pending wait is pulled into the speech window rather than reset, so a
        blink already overdue keeps its place and the cadence stays varied instead
        of becoming a second metronome.
        """
        if self._next_blink > self._t + SPEAK_BLINK_MAX_S:
            self._next_blink = self._t + self._rng.uniform(SPEAK_BLINK_MIN_S,
                                                           SPEAK_BLINK_MAX_S)

    def _lid_values(self) -> tuple[float, float]:
        """This frame's two lids, one a hair behind the other.

        The pair is the brief's "slightly different timing between the two eyelids
        without making them misaligned": the lag is a couple of frames, both lids
        still reach the eye inside the same travel, and neither is left shut when
        the blink ends - the clock keeps running until the trailing lid finishes.
        """
        if self._blink_started < 0.0:
            return 0.0, 0.0
        return self._lid(0.0), self._lid(self._blink_lag)

    def _lid(self, lag: float) -> float:
        # Sine over the travel window: the lid accelerates into the eye and
        # accelerates back out of it, which is what a real blink does and what a
        # linear ramp does not.
        e = (self._t - self._blink_started - lag) / max(1e-6, self._blink_len)
        if e <= 0.0 or e >= 1.0:
            return 0.0
        return float(math.sin(math.pi * e))

    # -- pixels ----------------------------------------------------------- #

    def render(self) -> Any:
        return self.rig.render(self._drawn)


def _add_motion(pose: Pose, t: float, state: str,
                look: tuple[float, float] | None = None) -> Pose:
    """The living face on top of the readable one: sway, gaze and brow travel.

    A held, readable state (error, listening) keeps its own framing and only drifts
    its gaze, so a warning never looks like a shrug. `look` is where the eye system
    last saw a person, normalised to the panel and already smoothed by the clock;
    None means nobody is being tracked and the eyes drift instead.
    """
    sway_yaw, sway_pitch, sway_roll = pose.yaw, pose.pitch, pose.roll
    if state in ("idle", "speaking", "thinking", "smiling", "task_complete"):
        (p0, a0), (p1, a1), (p2, a2) = DRIFT
        sway_yaw += a0 * math.sin(2.0 * math.pi * t / p0)
        sway_pitch += a1 * math.sin(2.0 * math.pi * t / p1 + 1.1)
        sway_roll += a2 * math.sin(2.0 * math.pi * t / p2 + 2.3)
    gain = (1.0 if state not in STEADY_STATES else STEADY_SACCADE_GAIN)
    if state == "thinking":
        gain *= THINKING_SACCADE_GAIN
    gx, gy = pose.gaze
    # One micro-saccade, scaled by what the state is doing: bigger while thinking,
    # smallest while listening. Eye contact narrows the same movement rather than
    # swapping in another one, so a held fixation stays a fixation.
    jitter_x = SACCADE_X_AMP * math.sin(2.0 * math.pi * t / SACCADE_X_PERIOD_S)
    jitter_y = SACCADE_Y_AMP * math.sin(2.0 * math.pi * t / SACCADE_Y_PERIOD_S
                                        + SACCADE_Y_PHASE)
    if look is not None:
        # The gaze converges on the reported person at less than full gain, because
        # the head is a fixed size on a fixed panel: someone standing at the far left
        # of the room is still roughly in front of the screen. What is added to it is
        # the saccade a held fixation actually carries - a stare that does not move
        # is the other way this brief can fail.
        gx += GAZE_TRACK_GAIN * look[0]
        gy += GAZE_TRACK_GAIN * look[1]
        sway_yaw += HEAD_TRACK_DEG * look[0]
        gain *= TRACK_JITTER_GAIN
    gx += gain * jitter_x
    gy += gain * jitter_y
    # Idle eyebrow travel, above the state's own line and never below it: a brow
    # that only lifts reads as attention, one that dips reads as a frown, and a
    # brow that is literally frozen for a minute is the tell the brief calls fake.
    lift = sum(amp * math.sin(2.0 * math.pi * t / period + phase)
               for period, amp, phase in BROW_FLUTTER)
    return _replace(pose, yaw=sway_yaw, pitch=sway_pitch, roll=sway_roll,
                    brow=pose.brow + max(0.0, lift),
                    gaze=(_clamp01(gx), _clamp01(gy)))


def _talking(pose: Pose, level: float, t: float) -> Pose:
    """Co-articulation: the brows lift with the loud parts and the eye rides the
    pitch a little. Cheap, and it is what makes a moving jaw look like speech
    rather than a metronome bolted to a photograph."""
    target = max(0.0, min(1.0, level))
    return _replace(pose, brow=min(1.0, pose.brow + 0.18 * target),
                    gaze=(pose.gaze[0], _clamp01(pose.gaze[1] - 0.08 * math.sin(t * 2.1))))


def _replace(pose: Pose, **changes: Any) -> Pose:
    from dataclasses import replace as _dc_replace

    return _dc_replace(pose, **changes)


def _with_blink(pose: Pose, left: float, right: float) -> Pose:
    """Overlay both lids on the current pose, keeping any closure the state holds.

    A state may ask for a partly shut eye; the blink still has to be able to reach
    past it, so the two combine as a max rather than a replace. Each lid takes its
    own value, which is the only way the lag between them survives to the pixels.
    """
    return _replace(pose, blink_left=max(pose.blink_left, left),
                    blink_right=max(pose.blink_right, right))


def _clamp01(value: float) -> float:
    return max(-1.0, min(1.0, value))


def load_rig(asset_dir: str | Any, *, out_scale: float,
             field_sub: int = 2) -> Any:
    """Build the `Rig` for this panel size. numpy + PIL only, no display needed."""
    import numpy as np
    from PIL import Image

    from app.ui.facegrid import Rig, load_face_model

    model = load_face_model(asset_dir)
    texture_path = model.raw.get("_texture")
    if not texture_path:
        raise FileNotFoundError(f"no texture recorded in {asset_dir}/shresth.rig.json")
    with Image.open(texture_path) as handle:
        tex = np.asarray(handle.convert("RGBA"), dtype=np.float32) / 255.0
    return Rig(model, tex, out_scale=out_scale, field_sub=field_sub)


@dataclass
class BustPlate:
    """His shoulders, as baked: source pixels plus where in the photo they came from.

    The torso is not mesh. It does not blink, talk, or turn with the head, so it
    costs a warp per frame to animate nothing, and the matte for a jacket the same
    colour as the backdrop is not something to attempt 30 times a second. The plate
    is therefore drawn flat, behind the head, at the head's own scale - which is
    why it carries both its rectangle and the head texture's crop: the two have to
    agree in source pixels for the neck to meet the collar.
    """

    pixels: Any
    src_rect: tuple[float, float, float, float]
    head_crop: tuple[float, float, float, float]


def load_bust(asset_dir: str | Any) -> BustPlate | None:
    """The shoulder plate for this rig, or None if the rig predates one."""
    import json

    import numpy as np
    from PIL import Image

    rig_path = Path(asset_dir) / "shresth.rig.json"
    text = json.loads(rig_path.read_text(encoding="utf-8"))
    bust = text.get("bust")
    if not bust:
        return None
    with Image.open(Path(asset_dir) / bust["texture"]) as handle:
        pixels = np.ascontiguousarray(handle.convert("RGBA"))
    return BustPlate(pixels=pixels, src_rect=tuple(bust["rect"]),
                     head_crop=tuple(text["crop"]))


__all__ = ["BustPlate", "Portrait", "PortraitOptions", "base_pose", "envelope_at",
           "load_bust", "load_rig", "mouth_at"]
