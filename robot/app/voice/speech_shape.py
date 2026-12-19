"""Measure whether a capture is a human voice or only the room.

Vosk never answers "nothing". Measured live 2026-11-23, the robot spoke
"the people i pulled over for up to date could be available" - words Vosk
produced for a quiet room - which the router matched to the time question by
"date" and answered out loud, over and over. The transcript gate can only judge
the words, and by then the room has already become a sentence.

So the audio itself is measured before it is decoded:

  - a human voice repeats at the speaker's pitch period, so a short frame of it
    has a high normalised autocorrelation (0.7-0.95 between 70 and 400 Hz);
  - room tone - a fan, the air conditioner, the conference microphone's AGC
    recovering after a clip, a table knock - does not repeat at a pitch period,
    so its peak stays near what chance allows;
  - and a room holds its level, while speech is syllables: its frame levels
    swing by a third or more. A steady tone is periodic but flat, and is not a
    person.

The capture is decimated to about 2 kHz first: the pitch range of interest ends
at 400 Hz, so nothing that can make a frame periodic is lost, and the
correlation costs a twentieth of what it would at 16 kHz. Pure Python on
purpose; the recorder's percentile helper avoids numpy on this Pi for the same
reason.
"""

from __future__ import annotations

import sys
from array import array

# A frame long enough for three periods of the lowest pitch: 70 Hz is 14 ms.
FRAME_S = 0.04
# Voices below this are not speech on this microphone, and the mains hum of the
# room is below it on purpose.
PITCH_MIN_HZ = 50.0
PITCH_MAX_HZ = 400.0
# Frame level below which a frame is silence, not a candidate. 0.0015 of full
# scale is ~49 rms in s16 units, well under the capture gate.
MIN_LEVEL = 0.0015
# A capture that is periodic from end to end at one level is a tone, not a
# person: the conference microphone's AGC can hold a hum or a fan at a constant
# level indefinitely. Measured on synthetic signals: a steady 100 Hz tone gives
# level spread 0.00 and fills every frame; a spoken sentence gives 0.5-1.2 and
# never fills the window, because the 0.5 s preroll and 0.3 s tail are silent.
# So flatness only decides when the tone covers the capture; a short word is
# never flattened.
MIN_LEVEL_CV = 0.2
STEADY_RATIO = 0.8


def _samples(pcm: bytes) -> array:
    if len(pcm) % 2:
        pcm = pcm[: len(pcm) - 1]
    values = array("h")
    values.frombytes(pcm)
    if sys.byteorder != "little":
        values.byteswap()
    return values


def speech_shape(pcm: bytes, sample_rate: int = 16_000, *,
                 strength: float = 0.55,
                 frame_s: float = FRAME_S) -> dict[str, float]:
    """Describe how voice-like a capture is. Never raises on short or empty input.

    Keys:
      periodic_s - seconds of the capture that repeat at a pitch period;
      frames     - frames measured (0.04 s each);
      ratio      - periodic frames / frames;
      peak       - loudest frame, in s16 rms units, for the journal;
      level_cv   - spread of the loud frame levels / their mean;
      best       - strongest periodicity seen, for tuning `strength`.
    """
    empty = {"periodic_s": 0.0, "frames": 0, "ratio": 0.0, "peak": 0.0,
             "level_cv": 0.0, "best": 0.0}
    if not pcm or sample_rate <= 0:
        return empty
    values = _samples(pcm)
    step = max(1, int(round(sample_rate / 1600.0)))
    rate = sample_rate / step
    size = max(24, int(round(rate * frame_s)))
    count = len(values) // (size * step)
    if count <= 0:
        return empty
    lags = range(max(2, int(round(rate / PITCH_MAX_HZ))),
                 min(size - 2, int(round(rate / PITCH_MIN_HZ))) + 1)
    lags = [lag for lag in lags if 0 < lag < size]
    if not lags:
        return empty

    # One boxcar average per step sample: a crude low-pass, but the pitch band
    # (50-400 Hz at a 1.6 kHz rate) survives it intact.
    energy: list[float] = []
    periodic = 0
    best_seen = 0.0
    for index in range(count):
        base = index * size * step
        frame = [sum(values[base + (i * step): base + (i * step) + step]) / step
                 for i in range(size)]
        mean = sum(frame) / size
        frame = [value - mean for value in frame]
        total = sum(value * value for value in frame)
        level = (total / size) ** 0.5 / 32768.0
        if level < MIN_LEVEL:
            continue
        energy.append(level)
        if total <= 0.0:
            continue
        scores = []
        for lag in lags:
            # Unbiased normalised autocorrelation: divide out the shrinking
            # overlap so a long lag is not flattered by having fewer terms.
            dot = 0.0
            for i in range(size - lag):
                dot += frame[i] * frame[i + lag]
            scores.append(dot / total * (size / (size - lag)))
        peak_index = max(range(len(scores)), key=scores.__getitem__)
        strongest = scores[peak_index]
        if strongest > best_seen:
            best_seen = strongest
        # A voice has a period, so its correlation peaks at a lag and falls off
        # on both sides of it. Rumble slower than the band only falls off, and a
        # peak pinned to the shortest lag is the start of that fall.
        interior = (0 < peak_index < len(scores) - 1
                    and scores[peak_index] >= scores[peak_index - 1]
                    and scores[peak_index] >= scores[peak_index + 1])
        if strongest >= strength and interior:
            periodic += 1

    peak = max(energy) * 32768.0 if energy else 0.0
    if len(energy) > 1:
        mean_level = sum(energy) / len(energy)
        spread = (sum((value - mean_level) ** 2 for value in energy)
                  / len(energy)) ** 0.5
        level_cv = spread / mean_level if mean_level else 0.0
    else:
        level_cv = 0.0
    return {
        "periodic_s": round(periodic * frame_s, 3),
        "frames": count,
        "ratio": round(periodic / count, 3) if count else 0.0,
        "peak": round(peak, 1),
        "level_cv": round(level_cv, 3),
        "best": round(best_seen, 3),
    }


def is_voice(shape: dict[str, float], min_periodic_s: float = 0.04) -> bool:
    """True when a measured capture could be a person rather than the room.

    Two ways to fail: too little of the capture repeats at a pitch period at
    all (room tone), or the whole capture repeats at one level (a steady tone).

    Short spoken commands like "dart" or "stop" have concise pitch bursts (40-80 ms)
    with high pitch correlation (best >= 0.55). When best >= 0.55, a single 40 ms
    voiced frame is sufficient proof of voice.
    """
    periodic = float(shape.get("periodic_s") or 0.0)
    best = float(shape.get("best") or 0.0)
    threshold = 0.04 if best >= 0.55 else max(0.0, min_periodic_s)
    if periodic < threshold:
        return False
    if (float(shape.get("ratio") or 0.0) >= STEADY_RATIO
            and float(shape.get("level_cv") or 0.0) < MIN_LEVEL_CV):
        return False
    return True


__all__ = ["FRAME_S", "MIN_LEVEL_CV", "STEADY_RATIO", "is_voice", "speech_shape"]
