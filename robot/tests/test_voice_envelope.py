"""The measured envelope must open the mouth on words and shut it on gaps.

Lip-sync is only honest if the shape comes from the bytes about to play. These
tests hand `speech_envelope` a clip whose loud and silent windows are known, so a
peak-normalised curve that waves over silence fails here instead of on screen.
"""

from __future__ import annotations

import io
import math
import random
import wave

from app.ui.portrait import JAW_SHUT, Portrait, PortraitOptions
from app.voice import VoiceOrchestrator
from app.voice.envelope import speech_envelope

RATE = 12000                # 400 samples per 1/30 s window
WINDOW = RATE // 30
ROOM_TONE = 0.02            # low-level noise in the gaps, not true silence


def _clip(words: list[int], gap: int) -> bytes:
    """A WAV of voiced bursts, each `n` windows long, separated by `gap` windows."""
    samples: list[int] = []
    for index, length in enumerate(words):
        for _ in range(length * WINDOW):
            phase = (len(samples) % 97) * 0.35
            samples.append(int(32767 * 0.8 * math.sin(phase)))
        if index < len(words) - 1:
            for _ in range(gap * WINDOW):
                phase = (len(samples) % 97) * 0.21
                samples.append(int(32767 * ROOM_TONE * math.sin(phase)))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(b"".join(s.to_bytes(2, "little", signed=True)
                                    for s in samples))
    return buffer.getvalue()


def test_a_word_gap_is_zero_not_a_small_positive_level() -> None:
    env = speech_envelope(_clip([5, 5], gap=3))["env"]
    assert min(env[:5]) > 0.5, "the word never opened the mouth"
    assert env[5:8] == [0.0, 0.0, 0.0], f"room tone still moves the jaw: {env[5:8]}"
    assert min(env[8:13]) > 0.5, "the second word never opened the mouth"


def test_every_syllable_of_a_fast_sentence_gets_its_own_opening() -> None:
    env = speech_envelope(_clip([2, 2, 2, 2], gap=2))["env"]
    assert len(env) == 14
    for index, value in enumerate(env):
        if index % 4 < 2:
            assert value > 0.5, f"syllable frame {index} never opened the mouth"
        else:
            assert value == 0.0, f"two syllables merged into one at {index}"


def test_the_jaw_shuts_between_two_words() -> None:
    env = speech_envelope(_clip([6, 6], gap=4))["env"]
    payload = {"env": env, "rate": 30.0, "started_at": 0.0}
    portrait = Portrait(None, PortraitOptions(head_motion=False), rng=random.Random(7))
    jaws = [portrait.update(1 / 30, state="speaking", speech=payload,
                            now=index / 30).jaw for index in range(len(env))]
    assert max(jaws[:6]) > 0.5, "the mouth never opened for the first word"
    # Lips take about three frames to come together, so the test is that the gap
    # closes rather than that it closes instantly.
    assert jaws[9] < JAW_SHUT, f"the gap never shut: {jaws[6:10]}"
    assert jaws[10] > 0.5, "the second word did not open the mouth"


class _Tts:
    simulated = False

    def __init__(self, audio: bytes) -> None:
        self.audio = audio

    def synthesize(self, text: str) -> bytes:
        return self.audio

    def is_available(self) -> bool:
        return True


class _Speaker:
    simulated = False

    def __init__(self) -> None:
        self.played = 0

    def play(self, audio: bytes, check_interrupt=None) -> bool:
        self.played += 1
        return True


def test_speaking_publishes_the_measured_envelope_and_then_clears_it() -> None:
    # The kiosk is another process: it only ever moves its mouth from what the
    # voice thread hands over. If `speak` measured but never published, the face
    # would sit still over a speaking robot and no test below would notice.
    heard: list[dict | None] = []
    orchestrator = VoiceOrchestrator(mic=None, speaker=_Speaker(), stt=None,
                                     tts=_Tts(_clip([5, 5], gap=3)),
                                     on_speech=heard.append)
    orchestrator.speak("hello there")

    assert len(heard) == 2, f"expected one payload then one clearing, got {heard}"
    payload, cleared = heard
    assert cleared is None
    assert payload["frames"] == 13 and payload["rate"] == 30.0
    assert payload["started_at"] > 0.0
    assert min(payload["env"][:5]) > 0.5 and payload["env"][5:8] == [0.0] * 3
