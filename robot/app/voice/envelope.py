"""The amplitude envelope of a clip the speaker is about to play.

The kiosk is a separate process, so it cannot sample the audio. It can, however,
be handed the shape of the clip in advance: `VoiceOrchestrator.speak` already
holds the exact bytes it is about to give `aplay`, so measuring them costs one
pass over the samples and produces a mouth that follows the real words instead of
a sine wave the UI invented.

Synchronisation is by wall clock. The producer publishes `started_at` (a
`time.time()` taken immediately before playback) and the kiosk indexes the
envelope with its own `time.time()`, which is the same clock because both
processes run on this board. Playback start is a subprocess spawn, so the mouth
can lead the sound by tens of milliseconds; that is inside the range a viewer
reads as simultaneous, and it is the honest limit of a blocking `aplay`.
"""

from __future__ import annotations

import io
import math
import wave
from typing import Any

# 30 Hz matches the kiosk's own frame rate: one envelope value per drawn frame,
# so the jaw never has to interpolate between samples it cannot show.
ENVELOPE_RATE = 30.0
# A 20 s sentence is 600 values. Past that the payload is bigger than the answer
# it is animating, so the tail is folded into the last value instead of sent.
MAX_FRAMES = 600
# Silence between words must read as a closed mouth. Normalising by the clip's
# own peak means a whisper and a shout both move; this floor is what stops a
# noise-only clip from being stretched into a full-scale jaw.
_MIN_PEAK_RMS = 200.0
# The quietest tenth of the clip is the room, not speech, so its level is
# subtracted before scaling. Without this, peak normalisation puts a plosive's
# tail and the gap between two words at nearly the same height, and the mouth
# never shuts between syllables.
_FLOOR_PERCENTILE = 0.10
# Anything within this fraction of the span above the floor is a closed mouth.
_GATE = 0.14


def speech_envelope(audio: bytes, *, rate: float = ENVELOPE_RATE) -> dict[str, Any]:
    """Measure a WAV clip into `{duration_s, rate, env}` for the lip-sync.

    `env` holds values 0.0-1.0. Anything this cannot parse - not a WAV, an
    unsupported sample format, an empty clip - returns an empty `env` rather than
    guessing, and the kiosk falls back to its idle mouth. A missing measurement is
    a fact; a fabricated one is a lie about the audio.
    """
    if not audio or audio[:4] != b"RIFF":
        return {"duration_s": 0.0, "rate": rate, "env": []}
    try:
        with wave.open(io.BytesIO(audio), "rb") as handle:
            sample_rate = handle.getframerate()
            channels = max(1, handle.getnchannels())
            width = handle.getsampwidth()
            frames = handle.getnframes()
            raw = handle.readframes(frames)
    except Exception:  # noqa: BLE001 - an unreadable clip is simply unmeasured
        return {"duration_s": 0.0, "rate": rate, "env": []}
    if width != 2 or sample_rate <= 0 or not raw:
        return {"duration_s": 0.0, "rate": rate, "env": []}

    samples = _int16(raw, channels)
    duration_s = len(samples) / float(sample_rate)
    window = max(1, int(round(sample_rate / rate)))
    levels: list[float] = []
    for start in range(0, len(samples), window):
        chunk = samples[start:start + window]
        if len(chunk) < window:
            break
        total = 0
        for value in chunk:
            total += value * value
        levels.append(math.sqrt(total / len(chunk)))
    if not levels:
        return {"duration_s": round(duration_s, 3), "rate": rate, "env": []}

    peak = max(levels)
    if peak < _MIN_PEAK_RMS:
        # A clip with no usable peak is a clip with nothing to say: the mouth
        # stays shut rather than waving at room tone.
        return {"duration_s": round(duration_s, 3), "rate": rate,
                "env": [0.0] * len(levels)}
    floor = _silence_floor(levels)
    span = max(1.0, peak - floor)
    gate = floor + _GATE * span
    scaled = []
    for value in levels:
        if value <= gate:
            # Word gap. Zero, not a small positive: a jaw held at 0.1 still
            # shows as a mouth hanging slack between two words.
            scaled.append(0.0)
            continue
        scaled.append(round(min(1.0, ((value - floor) / span) ** 0.6), 3))
    return {"duration_s": round(duration_s, 3), "rate": rate,
            "env": _fit(scaled, MAX_FRAMES)}


def _silence_floor(levels: list[float]) -> float:
    """The level of the quietest tenth of the clip, clamped under the peak.

    A rank, not a mean: a short greeting can be more than half silence, and an
    average would then call speech the floor and shut the mouth mid-sentence.
    """
    ordered = sorted(levels)
    index = min(len(ordered) - 1, max(0, int(_FLOOR_PERCENTILE * len(ordered))))
    return min(ordered[index], 0.6 * max(levels))


def _int16(raw: bytes, channels: int) -> list[int]:
    """Decode little-endian 16-bit PCM, mixing down to one channel."""
    usable = len(raw) - len(raw) % 2
    words = (int.from_bytes(raw[i:i + 2], "little", signed=True)
             for i in range(0, usable, 2))
    if channels == 1:
        return list(words)
    mixed: list[int] = []
    group: list[int] = []
    for value in words:
        group.append(value)
        if len(group) == channels:
            mixed.append(sum(group) // channels)
            group = []
    return mixed


def _fit(env: list[float], max_frames: int) -> list[float]:
    """Decimate an over-long envelope, holding the last value to the end."""
    if len(env) <= max_frames:
        return env
    step = len(env) / float(max_frames)
    return [env[min(len(env) - 1, int(index * step))] for index in range(max_frames)]


__all__ = ["ENVELOPE_RATE", "MAX_FRAMES", "speech_envelope"]
