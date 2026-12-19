"""A capture is measured before Vosk is allowed to read it.

Measured live 2026-11-23: the energy gate sat at 250 rms while the room's own
p95 chunk was 290, so room tone opened the recorder, Vosk printed
"the people i pulled over for up to date could be available", and the router
matched "date" and answered the time out loud - repeatedly. The transcript gate
cannot see that the audio was never speech, so the audio is measured first.

These cases replay that shape as synthetic sound, so a host with no microphone
can prove the decision: room tone and a steady tone are refused, and a voice is
not.
"""
from __future__ import annotations

import math
import random
import sys
from array import array

import pytest

from app.voice import (
    MockMicrophone,
    MockSpeaker,
    MockSpeechToText,
    MockTextToSpeech,
    VoiceOrchestrator,
    VoiceRecognitionError,
)
from app.voice.speech_shape import is_voice, speech_shape

RATE = 16_000


def _pcm(samples) -> bytes:
    values = array("h", [max(-32768, min(32767, int(v))) for v in samples])
    if sys.byteorder != "little":
        values.byteswap()
    return values.tobytes()


def _measure(samples, seconds: float = 0.0) -> dict:
    return speech_shape(_pcm(samples), RATE)


def _voice(seconds: float = 1.2, f0: float = 130.0) -> list[float]:
    """Voiced syllables: harmonics under an on/off envelope, with a pitch glide."""
    out = []
    for index in range(int(seconds * RATE)):
        t = index / RATE
        phase = t % 0.31  # ~0.22 s syllable, 0.09 s gap
        env = 0.0 if phase > 0.22 else math.sqrt(math.sin(math.pi * phase / 0.22))
        freq = f0 * (1.0 + 0.08 * math.sin(2 * math.pi * 0.7 * t))
        sample = sum(math.sin(2 * math.pi * k * freq * t) / k for k in range(1, 7))
        out.append(env * 5200.0 * sample / 2.0)
    return out


def _room(seconds: float = 1.5, amp: float = 900.0, seed: int = 11) -> list[float]:
    rng = random.Random(seed)
    return [rng.gauss(0.0, amp) for _ in range(int(seconds * RATE))]


def _tone(seconds: float = 1.0, hz: float = 100.0, amp: float = 700.0) -> list[float]:
    return [amp * math.sin(2 * math.pi * hz * index / RATE)
            for index in range(int(seconds * RATE))]


class TestTheMeasure:
    def test_a_room_with_no_voice_has_nothing_periodic(self) -> None:
        shape = _measure(_room())
        assert shape["periodic_s"] == 0.0
        assert shape["best"] < 0.55, "room tone must not look like a pitch period"
        assert is_voice(shape) is False

    def test_room_tone_at_gate_level_is_still_room(self) -> None:
        # The live gate was 250 rms; loud room tone is what crossed it.
        shape = _measure(_room(amp=520.0))
        assert is_voice(shape) is False

    def test_a_spoken_sentence_is_speech(self) -> None:
        shape = _measure(_voice())
        assert shape["periodic_s"] >= 0.5
        assert is_voice(shape) is True

    def test_a_single_short_word_is_enough(self) -> None:
        # "stop" is one syllable; the window must not require a whole sentence.
        assert is_voice(_measure(_voice(seconds=0.45)), 0.16) is True

    def test_short_burst_single_syllable_command(self) -> None:
        # Single-syllable commands like "dart" or "stop" with strong pitch correlation
        shape = {
            "periodic_s": 0.04,
            "best": 0.75,
            "ratio": 0.25,
            "level_cv": 0.41,
            "peak": 441.0,
            "frames": 4,
        }
        assert is_voice(shape) is True

    def test_silence_measures_nothing(self) -> None:
        shape = _measure([0.0] * RATE)
        assert shape["peak"] == 0.0
        assert shape["frames"] == RATE // int(RATE * 0.04)
        assert is_voice(shape) is False

    def test_a_steady_hum_is_periodic_but_not_a_person(self) -> None:
        # The conference microphone's AGC can hold a mains hum at one level for
        # the whole capture. It repeats, so only the level test refuses it.
        shape = _measure(_tone())
        assert shape["periodic_s"] > 0.5
        assert shape["level_cv"] < 0.2
        assert is_voice(shape) is False

    def test_rumble_below_the_voice_band_is_not_a_voice(self) -> None:
        # A fan or a table vibration shows up as a slow fall in correlation with
        # no period inside the band; only a peak with two sides is a pitch.
        assert _measure(_tone(hz=35.0))["periodic_s"] == 0.0

    def test_short_input_never_raises(self) -> None:
        for pcm in (b"", b"\x00", b"\x00\x00" * 3):
            assert speech_shape(pcm, RATE)["periodic_s"] == 0.0


class TestBeforeRecognition:
    def _orchestrator(self, audio: bytes, **kwargs) -> VoiceOrchestrator:
        kwargs.setdefault("voice_check", True)
        return VoiceOrchestrator(
            mic=MockMicrophone(audio_data=audio),
            speaker=MockSpeaker(),
            stt=MockSpeechToText(transcript="what is your battery"),
            tts=MockTextToSpeech(),
            transcript_gate=False,
            **kwargs,
        )

    def test_a_noisy_capture_never_reaches_the_recogniser(self) -> None:
        orch = self._orchestrator(_pcm(_room()))
        with pytest.raises(VoiceRecognitionError) as raised:
            orch.listen_once()
        assert "no voice" in str(raised.value)
        assert orch.shape_dropped == 1
        assert orch.noise_dropped == 1
        assert "no voice" in orch.last_noise
        # Not a turn: the status screen must not count noise as having heard.
        assert orch._last_listen_time == 0.0

    def test_a_spoken_capture_is_transcribed(self) -> None:
        orch = self._orchestrator(_pcm(_voice()))
        assert orch.listen_once() == "what is your battery"
        assert orch.shape_dropped == 0
        assert orch.last_listen["periodic_s"] > 0.0

    def test_the_check_can_be_turned_off(self) -> None:
        # The config switch has to be real, or the honest fallback is unreachable.
        orch = self._orchestrator(_pcm(_room()), voice_check=False)
        assert orch.listen_once() == "what is your battery"
        assert orch.shape_dropped == 0
