"""Tests for own-voice rejection and interruption ordering.

Measured on the bench 2026-11-23: with no hardware echo cancellation the robot
transcribed its own reply and answered it, repeatedly. The guard classifies a
capture by *when* its voiced onset happened, because the waveform itself cannot
identify the copy (the USB capture clock is ~0.1 % off playback).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import pytest

from app.voice import (
    MockMicrophone,
    MockSpeechToText,
    MockTextToSpeech,
    VoiceOrchestrator,
    VoiceRecognitionError,
    VoiceSelfSpeech,
    create_mock_orchestrator,
)
from app.voice.service import VoiceService


@dataclass
class GatedMic(MockMicrophone):
    """A capture with an onset timestamp, as the ALSA backend reports."""

    onset_at: float | None = None
    seconds: float = 0.6
    audio: bytes = b"echo-bytes"
    last_gate: dict = field(default_factory=dict)

    def record_gated(self, *, max_s: float = 6.0, silence_s: float = 0.7,
                     threshold: float = 400.0, timeout: float = 5.0,
                     min_voiced_s: float = 0.0, on_chunk=None) -> bytes:
        self.last_gate = {"reason": "", "voiced_s": 0.5, "seconds": self.seconds,
                          "threshold": float(threshold),
                          "onset_at": self.onset_at}
        return self.audio


def _orchestrator(mic: GatedMic, transcript: str = "status") -> VoiceOrchestrator:
    return VoiceOrchestrator(
        mic=mic,
        speaker=create_mock_orchestrator().speaker,
        stt=MockSpeechToText(transcript=transcript),
        tts=MockTextToSpeech(),
        gate_capture=True,
        transcript_gate=False,
    )


def test_self_speech_is_a_recognition_error():
    # The listener's existing handler catches VoiceRecognitionError; the
    # subclass only exists so the log can name the reason distinctly.
    assert issubclass(VoiceSelfSpeech, VoiceRecognitionError)


def test_onset_inside_playback_is_rejected():
    mic = GatedMic(onset_at=time.monotonic())
    orch = _orchestrator(mic)
    orch._playback_started()  # the speaker is sounding right now

    with pytest.raises(VoiceSelfSpeech):
        orch.listen_once(timeout=0.1)

    assert orch.echo_dropped == 1
    assert "inside own playback" in orch.last_echo
    orch._playback_ended()


def test_stop_command_breaks_through_echo_guard():
    # AGENTS.md Rule 1: an operator shouting STOP while the robot is speaking
    # must break through the echo guard immediately rather than being dropped.
    mic = GatedMic(onset_at=time.monotonic())
    orch = _orchestrator(mic, transcript="stop")
    orch._playback_started()

    # Breaks through instead of raising VoiceSelfSpeech
    assert orch.listen_once(timeout=0.1) == "stop"
    orch._playback_ended()


def test_capture_running_through_playback_is_rejected():
    # Bench 2026-11-23: the escape was a capture that opened on a room click
    # half a second before the reply started, so its onset was outside every
    # window while the audio it contained was the robot's Hindi sentence. The
    # guard has to classify the interval, not the first loud chunk.
    now = time.monotonic()
    mic = GatedMic(onset_at=now - 2.0, seconds=3.0)
    orch = _orchestrator(mic)
    orch._play_windows.append([now - 1.0, now - 0.5])

    with pytest.raises(VoiceSelfSpeech):
        orch.listen_once(timeout=0.1)

    assert orch.echo_dropped == 1
    assert "overlap" in orch.last_echo


def test_capture_that_ends_before_playback_is_a_turn():
    # A person who finished speaking before the speaker started is not echo:
    # their capture closes before the window opens.
    now = time.monotonic()
    mic = GatedMic(onset_at=now - 3.0, seconds=1.0)
    orch = _orchestrator(mic)
    orch._play_windows.append([now - 1.0, now - 0.5])

    assert orch.listen_once(timeout=0.1) == "status"
    assert orch.echo_dropped == 0


def test_onset_after_playback_is_a_turn():
    now = time.monotonic()
    mic = GatedMic(onset_at=now)
    orch = _orchestrator(mic)
    # A clip that finished four seconds ago is not this capture's source.
    orch._play_windows.append([now - 5.0, now - 4.0])

    assert orch.listen_once(timeout=0.1) == "status"
    assert orch.echo_dropped == 0


def test_no_onset_is_not_a_guard_decision():
    # A backend that reports no onset (a blind window, or a stand-in) keeps the
    # old behaviour exactly: no guard decision is invented for it.
    mic = GatedMic(onset_at=None)
    orch = _orchestrator(mic)

    assert orch.listen_once(timeout=0.1) == "status"
    assert orch.echo_dropped == 0


def test_tail_keeps_classifying_just_after_playback():
    now = time.monotonic()
    mic = GatedMic(onset_at=now)
    orch = _orchestrator(mic)
    orch._play_windows.append([now - 1.0, now - 0.1])
    orch.echo_tail_s = 0.3

    with pytest.raises(VoiceSelfSpeech):
        orch.listen_once(timeout=0.1)


def test_every_delivered_clip_closes_its_window():
    orch = create_mock_orchestrator()
    orch.speak("नमस्ते")
    assert len(orch._play_windows) == 1
    start, end = orch._play_windows[0]
    assert end != float("inf")
    assert end >= start
    # Move the clip into the past rather than sleeping: Windows' monotonic
    # clock ticks at ~15 ms, so a sleep shorter than that is not observable.
    orch._play_windows[0][1] = time.monotonic() - 0.5
    orch.echo_tail_s = 0.0
    assert orch.speaking() is False


def test_interruption_needs_a_later_utterance():
    service = VoiceService(create_mock_orchestrator(), reply_gap_s=0.0)
    assert service._check_interrupt(0) is False
    service._heard_seq = 1
    # Anything heard after the answer began speaking cuts it off...
    assert service._check_interrupt(0) is True
    # ...but the answer already being spoken is not its own interruption.
    assert service._check_interrupt(1) is False


def test_a_reply_is_spoken_in_sentence_pieces():
    service = VoiceService(create_mock_orchestrator(), reply_gap_s=0.0)
    service._speak_now("पहला वाक्य। दूसरा वाक्य। Third one.")

    assert len(service.voice.speaker.played) == 3


def test_stopping_the_service_interrupts_playback():
    service = VoiceService(create_mock_orchestrator(), reply_gap_s=0.0)
    service.stop()
    assert service._check_interrupt(0) is True
