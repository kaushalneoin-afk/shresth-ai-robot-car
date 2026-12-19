"""Real ALSA voice backends and the threaded voice service.

The rules these tests protect:
- a stage whose tool or model is absent reports itself missing, and only that
  stage falls back to a mock;
- arecord/aplay arguments are the ones the tools actually accept (a fractional
  `-d` makes arecord exit 1 and reads as a dead microphone);
- the listener never blocks the robot main loop, and never claims audibility.
"""
from __future__ import annotations

import base64
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from app.voice import REPEAT_REQUEST_SPEECH, VoiceTimeout
from app.voice.hardware import (
    AlsaMicrophone,
    AlsaSpeaker,
    EspeakTTS,
    VoskSTT,
    build_voice_orchestrator,
    resolve_mic_device,
)
from app.voice.service import VoiceService


def _completed(command, rc=0, stdout=b"", stderr=b""):
    return subprocess.CompletedProcess(command, rc, stdout=stdout, stderr=stderr)


def _pcm_wav_bytes(rate: int = 24_000, frames: int = 4800) -> bytes:
    """A real 16-bit mono WAV, which is the shape both voices hand back."""
    import io
    import wave

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x40\x00" * frames)
    return buffer.getvalue()


class TestMicrophone:
    def test_records_from_the_resolved_device_with_whole_seconds(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.voice import hardware as hw

        monkeypatch.setattr(hw, "capture_devices", lambda: [])
        monkeypatch.setattr(hw.shutil, "which",
                            lambda name: f"/usr/bin/{name}")
        mic = AlsaMicrophone(device="plughw:3,0", duration_s=2.6)
        seen: list[list[str]] = []

        def run(command, *args, **kwargs):
            seen.append(list(command))
            return _completed(command, stdout=b"\x01\x00" * 16000)

        monkeypatch.setattr(hw.subprocess, "run", run)
        assert mic.record() == b"\x01\x00" * 16000
        argv = seen[0]
        assert argv[argv.index("-D") + 1] == "plughw:3,0"
        assert argv[argv.index("-d") + 1] == "3"
        assert argv[argv.index("-r") + 1] == "16000"

    def test_failure_is_reported_not_swallowed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.voice import hardware as hw

        monkeypatch.setattr(hw.shutil, "which", lambda name: f"/usr/bin/{name}")
        mic = AlsaMicrophone(device="plughw:3,0")

        def run(command, *args, **kwargs):
            return _completed(command, rc=1, stderr=b"device or resource busy")

        monkeypatch.setattr(hw.subprocess, "run", run)
        assert mic.record() == b""
        assert "resource busy" in mic.last_error

    def test_no_device_means_unavailable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.voice import hardware as hw

        monkeypatch.setattr(hw, "capture_devices", lambda: [])
        assert AlsaMicrophone().is_available() is False
        assert resolve_mic_device("plughw:9,9") == "plughw:9,9"

    def test_no_name_configured_still_refuses_the_camera(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A blank `mic_device_name` does not mean "whatever ALSA reports first".

        Measured 2026-11-01: the default resolution picked the webcam's array,
        whose floor sits above every gate, and the robot spent the day answering
        "the". A camera node is still chosen when it is the only one there is.
        """
        from app.audio.devices import AlsaDevice
        from app.voice import hardware as hw

        monkeypatch.setattr(
            hw, "capture_devices",
            lambda: [AlsaDevice("USB2.0 PC CAMERA", "plughw:3,0"),
                     AlsaDevice("USB PnP Sound Device", "plughw:4,0")],
        )
        assert resolve_mic_device("") == "plughw:4,0"
        monkeypatch.setattr(hw, "capture_devices",
                            lambda: [AlsaDevice("USB2.0 PC CAMERA", "plughw:3,0")])
        assert resolve_mic_device("") == "plughw:3,0"

    def test_the_configured_name_chooses_the_device(self, monkeypatch) -> None:
        """Card numbers move when the USB is re-wired; the name does not.

        Measured 2026-11-01 on this bench: the tidied cable run put the webcam on
        card 3 and the microphone on card 4, so the spec that worked on 2026-10-16
        silently became the wrong microphone.
        """
        from app.audio.devices import AlsaDevice
        from app.voice import hardware as hw

        monkeypatch.setattr(
            hw, "capture_devices",
            lambda: [AlsaDevice("USB2.0 PC CAMERA", "plughw:3,0"),
                     AlsaDevice("USB PnP Sound Device", "plughw:4,0")],
        )
        assert resolve_mic_device("", "USB PnP Sound Device") == "plughw:4,0"
        # A short name still finds it, because operators write what `arecord -l`
        # shows them rather than the full label.
        assert resolve_mic_device("", "pnp") == "plughw:4,0"

    def test_a_name_that_is_not_plugged_in_does_not_choose_the_camera(
        self, monkeypatch
    ) -> None:
        from app.audio.devices import AlsaDevice
        from app.voice import hardware as hw

        monkeypatch.setattr(
            hw, "capture_devices",
            lambda: [AlsaDevice("USB2.0 PC CAMERA", "plughw:3,0"),
                     AlsaDevice("USB PnP Sound Device", "plughw:4,0")],
        )
        assert resolve_mic_device("", "Bluetooth Headset") == "plughw:4,0"

    def test_an_explicit_spec_still_wins_over_the_name(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.audio.devices import AlsaDevice
        from app.voice import hardware as hw

        monkeypatch.setattr(hw, "capture_devices",
                            lambda: [AlsaDevice("USB PnP Sound Device", "plughw:4,0")])
        assert resolve_mic_device("plughw:9,9", "USB PnP Sound Device") == "plughw:9,9"


class TestGatedCapture:
    """The energy-gated microphone: ride the utterance instead of slicing time.

    These tests exist because a fixed 3 s window turned four of five spoken
    questions into fragments on this bench ("the to", "just this"), and no
    matcher can place a fragment. The behaviour that matters is *which* bytes
    are handed to the recogniser: the lead-in before the voice starts, and a
    stop when the voice ends rather than when the clock does.
    """

    CHUNK = 3200  # 0.10 s at 16 kHz, mono, s16le - the gate's read granularity

    @staticmethod
    def _loud() -> bytes:
        # Alternating +/-810 is a square wave: plainly above any silence floor.
        return (b"\x28\x03\xd4\xfc") * (3200 // 4)

    @staticmethod
    def _quiet() -> bytes:
        return b"\x00\x00" * 1600

    def _mic(self, monkeypatch, chunks):
        from app.voice import hardware as hw

        monkeypatch.setattr(hw.shutil, "which", lambda name: f"/usr/bin/{name}")

        class _Stdout:
            def __init__(self, data):
                self.data = list(data)

            def read(self, _size=-1):
                return self.data.pop(0) if self.data else b""

            def close(self):
                pass

        class _Popen:
            def __init__(self, command, *args, **kwargs):
                self.stdout = _Stdout(chunks)
                self.argv = list(command)
                self.terminated = False

            def poll(self):
                return None if not self.terminated else 0

            def terminate(self):
                self.terminated = True

            def wait(self, timeout=None):
                return 0

            def kill(self):
                self.terminated = True

        created: list[_Popen] = []

        def spawn(command, *args, **kwargs):
            proc = _Popen(command, *args, **kwargs)
            created.append(proc)
            return proc

        monkeypatch.setattr(hw.subprocess, "Popen", spawn)
        mic = hw.AlsaMicrophone(device="plughw:3,0", duration_s=3.0)
        return mic, created

    def test_preroll_keeps_the_syllables_before_the_onset(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.voice import hardware as hw

        chunks = [self._quiet() for _ in range(4)] + [self._loud()] * 3 \
            + [self._quiet()] * 6
        mic, created = self._mic(monkeypatch, chunks)
        monkeypatch.setattr(hw.time, "monotonic", lambda: 0.0)
        pcm = mic.record_gated(max_s=6.0, silence_s=0.7, threshold=400.0, timeout=5.0)
        parts = [pcm[i:i + self.CHUNK] for i in range(0, len(pcm), self.CHUNK)]
        onset = next(i for i, part in enumerate(parts) if hw._rms16(part) >= 400.0)
        # Half a second of lead-in is kept: 4 quiet chunks at the 0.10 s
        # granularity, so the first syllable lands after them.
        assert onset == 4
        assert len(parts) == 13  # 4 lead-in + 3 voiced + 6 trailing quiet
        assert mic.last_capture_ok is True
        assert created[0].terminated, "arecord must not outlive the capture"

    def test_a_quiet_room_produces_no_transcript(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.voice import hardware as hw

        chunks = [self._quiet()] * 40
        mic, created = self._mic(monkeypatch, chunks)
        clock = {"t": 0.0}

        def now():
            clock["t"] += 0.35
            return clock["t"]

        monkeypatch.setattr(hw.time, "monotonic", now)
        assert mic.record_gated(threshold=400.0, timeout=5.0) == b""
        assert mic.last_bytes == 0
        assert mic.last_capture_ok is True, "a quiet room is not a dead microphone"
        assert created[0].stdout.data, "must give up on the onset deadline, not drain"

    def test_the_cap_is_the_utterance_length_not_the_window(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        chunks = [self._loud()] * 40
        mic, _ = self._mic(monkeypatch, chunks)
        pcm = mic.record_gated(max_s=1.0, silence_s=0.7, threshold=400.0, timeout=5.0)
        assert len(pcm) == 10 * self.CHUNK

    def test_one_loud_chunk_is_an_event_not_an_utterance(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A door, a fan blade or the robot's own speaker must not be a turn.

        The bar is voiced duration, not loudness: this capture crosses the floor
        and still produces no audio for the recogniser, because a quarter second
        of noise cannot hold a sentence.
        """
        from app.voice import hardware as hw

        chunks = [self._quiet()] * 2 + [self._loud()] + [self._quiet()] * 8
        mic, _ = self._mic(monkeypatch, chunks)
        monkeypatch.setattr(hw.time, "monotonic", lambda: 0.0)
        assert mic.record_gated(threshold=400.0, timeout=5.0,
                                min_voiced_s=0.5) == b""
        assert mic.last_gate["reason"] == "too brief to be speech"
        assert mic.last_bytes == 0
        assert mic.last_capture_ok is True, "the device streamed; the voice did not"

    def test_an_utterance_over_the_bar_still_reaches_the_recogniser(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.voice import hardware as hw

        chunks = [self._quiet()] * 2 + [self._loud()] * 8 + [self._quiet()] * 8
        mic, _ = self._mic(monkeypatch, chunks)
        monkeypatch.setattr(hw.time, "monotonic", lambda: 0.0)
        pcm = mic.record_gated(threshold=400.0, timeout=5.0, min_voiced_s=0.5)
        assert mic.last_gate["reason"] == ""
        assert mic.last_gate["voiced_s"] == 0.8
        assert pcm and mic.last_bytes == len(pcm)

    def test_a_quiet_room_says_so_instead_of_producing_a_transcript(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.voice import hardware as hw

        chunks = [self._quiet()] * 40
        mic, _ = self._mic(monkeypatch, chunks)
        clock = {"t": 0.0}

        def now():
            clock["t"] += 0.35
            return clock["t"]

        monkeypatch.setattr(hw.time, "monotonic", now)
        assert mic.record_gated(threshold=400.0, timeout=5.0,
                                min_voiced_s=0.5) == b""
        assert mic.last_gate["reason"] == "quiet room"

    def test_the_noise_floor_is_measured_as_chunk_percentiles(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The gate is set from what the room actually reads, not from a constant."""
        chunks = [self._quiet()] * 2 + [self._loud()] * 2
        mic, _ = self._mic(monkeypatch, chunks)
        floor = mic.noise_floor(sample_s=1.0)
        assert floor["chunks"] == 4.0
        assert floor["min"] == 0.0
        assert floor["max"] > floor["p50"]
        assert mic.last_noise_floor == floor

    def test_a_stream_that_delivers_too_little_is_not_a_noise_floor(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A failed sample leaves the tuned gate alone; it never lowers it."""
        mic, _ = self._mic(monkeypatch, [])
        assert mic.noise_floor(sample_s=1.0) == {}
        assert mic.last_noise_floor == {}

    def test_a_backend_that_cannot_stream_falls_back_to_the_window(self) -> None:
        from app.voice import MockMicrophone

        assert MockMicrophone(audio_data=b"blind slice").record_gated() == b"blind slice"

    def test_a_device_that_never_opened_is_not_reported_alive(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.voice import hardware as hw

        monkeypatch.setattr(hw.shutil, "which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(hw, "capture_devices", lambda: [])
        mic = hw.AlsaMicrophone(device="")
        assert mic.record_gated() == b""
        assert mic.record() == b""
        assert mic.last_capture_ok is False


class TestOrchestratorCaptureMode:
    class _Mic:
        simulated = False

        def __init__(self) -> None:
            self.blind_calls = 0
            self.gated_kwargs: dict | None = None

        def is_available(self) -> bool:
            return True

        def record(self, duration: float | None = None, timeout: float = 5.0) -> bytes:
            self.blind_calls += 1
            return b"audio"

        def record_gated(self, *, max_s: float = 6.0, silence_s: float = 0.7,
                         threshold: float = 400.0, timeout: float = 5.0,
                         min_voiced_s: float = 0.0,
                         on_chunk=None) -> bytes:
            self.gated_kwargs = {"max_s": max_s, "silence_s": silence_s,
                                 "threshold": threshold, "timeout": timeout,
                                 "min_voiced_s": min_voiced_s,
                                 "on_chunk": on_chunk}
            return b"audio"

    def _orchestrator(self, mic, **kwargs):
        from app.voice import (
            MockSpeaker,
            MockSpeechToText,
            MockTextToSpeech,
            VoiceOrchestrator,
        )

        return VoiceOrchestrator(
            mic=mic, speaker=MockSpeaker(),
            stt=MockSpeechToText(transcript="what can you do"),
            tts=MockTextToSpeech(), listen_timeout_s=8.0, **kwargs)

    def test_gating_is_opt_in_and_passes_the_tunables(self) -> None:
        mic = self._Mic()
        orch = self._orchestrator(
            mic, gate_capture=True, utterance_max_s=4.0, tail_silence_s=0.5,
            silence_rms=350.0)
        assert orch.listen_once() == "what can you do"
        assert mic.gated_kwargs == {"max_s": 4.0, "silence_s": 0.5,
                                    "threshold": 350.0, "timeout": 2.0,
                                    "min_voiced_s": 0.0, "on_chunk": None}
        assert mic.blind_calls == 0

    def test_the_blind_window_is_still_used_when_gating_is_off(self) -> None:
        mic = self._Mic()
        orch = self._orchestrator(mic)
        assert orch.listen_once() == "what can you do"
        assert mic.gated_kwargs is None
        assert mic.blind_calls == 1

    def test_the_minimum_voiced_length_reaches_the_microphone(self) -> None:
        mic = self._Mic()
        orch = self._orchestrator(mic, gate_capture=True, min_voiced_s=0.5)
        assert orch.listen_once() == "what can you do"
        assert mic.gated_kwargs["min_voiced_s"] == 0.5

    def test_the_quiet_room_reason_from_the_microphone_reaches_the_caller(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A silent room must be named as a silent room, never as a fault.

        The screen and the journal both branch on this: "no utterance (quiet room)"
        is a working microphone, and a future operator has to be able to tell it
        from "capture failed" without opening the case.
        """
        class _Quiet:
            simulated = False
            last_gate = {"reason": "quiet room", "voiced_s": 0.0, "seconds": 0.0,
                         "threshold": 1200.0}

            def is_available(self) -> bool:
                return True

            def record(self, duration: float | None = None,
                       timeout: float = 5.0) -> bytes:
                return b""

            def record_gated(self, **kwargs: Any) -> bytes:
                return b""

        orch = self._orchestrator(_Quiet(), gate_capture=True)
        with pytest.raises(VoiceTimeout) as raised:
            orch.listen_once()
        assert "quiet room" in str(raised.value)
        assert orch.last_gate["reason"] == "quiet room"


class _FakeStdin:
    """The writer thread owns stdin for raw playback, so record every write."""

    def write(self, chunk: bytes) -> int:
        _FakeProc.stdin_seen.append(bytes(chunk))
        return len(chunk)

    def close(self) -> None:
        pass


class _FakeProc:
    """Stand-in for the aplay Popen: records argv/stdin, reports a fixed rc."""

    rc = 0
    stderr = b""
    stdin_seen: list[bytes] = []
    instances: list[_FakeProc] = []

    def __init__(self, command, **kwargs):
        self.command = list(command)
        self.kwargs = dict(kwargs)
        self._stdin = _FakeStdin() if kwargs.get("stdin") is subprocess.PIPE else None
        _FakeProc.instances.append(self)

    @property
    def stdin(self):
        return self._stdin

    def communicate(self, input=None, timeout=None):
        if input is not None:
            _FakeProc.stdin_seen.append(input)
        return b"", self.stderr

    @property
    def returncode(self):
        return self.rc

    def poll(self):
        return self.rc

    def terminate(self):
        _FakeProc.terminated = True

    def wait(self, timeout=None):
        return self.rc

    def kill(self):
        pass


class TestSpeaker:
    def _patch_popen(self, monkeypatch):
        from app.voice import hardware as hw

        _FakeProc.stdin_seen = []
        _FakeProc.instances = []
        _FakeProc.rc = 0
        _FakeProc.stderr = b""
        monkeypatch.setattr(hw.subprocess, "Popen", _FakeProc)
        monkeypatch.setattr(hw.shutil, "which", lambda name: f"/usr/bin/{name}")

    def test_raw_playback_carries_the_format_and_unverified_audibility(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._patch_popen(monkeypatch)
        speaker = AlsaSpeaker(device="plughw:2,0", volume=1.0)
        speaker.play(b"\x10\x00" * 100)
        seen_command = _FakeProc.instances[0].command
        assert seen_command[seen_command.index("-D") + 1] == "plughw:2,0"
        assert seen_command[seen_command.index("-t") + 1] == "raw"
        assert seen_command[seen_command.index("-r") + 1] == "16000"
        assert _FakeProc.stdin_seen[0] == b"\x10\x00" * 100
        # aplay returning 0 proves the device took the samples, nothing more.
        assert speaker.last_play["audible"] == "unverified"
        assert speaker.last_play["ok"] is True

    def test_volume_is_applied_as_gain(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._patch_popen(monkeypatch)
        speaker = AlsaSpeaker(device="plughw:2,0", volume=0.5)
        speaker.play(b"\x64\x00" * 2)  # two samples of 100
        assert _FakeProc.stdin_seen[0] == b"\x32\x00" * 2  # halved to 50

    def test_wav_input_goes_through_a_temp_file_that_is_cleaned_up(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._patch_popen(monkeypatch)
        speaker = AlsaSpeaker(device="plughw:2,0")
        speaker.play(b"RIFF" + b"\x00" * 100)
        assert speaker.last_play["format"] == "wav"
        assert not Path(_FakeProc.instances[0].command[-1]).exists()

    def test_playback_error_is_recorded(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._patch_popen(monkeypatch)
        _FakeProc.rc = 1
        _FakeProc.stderr = b"aplay: open failed"
        speaker = AlsaSpeaker(device="plughw:2,0")
        speaker.play(b"\x00\x00")
        assert speaker.last_play["ok"] is False
        assert "open failed" in speaker.last_error

    def test_stop_kills_the_player_in_progress(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._patch_popen(monkeypatch)
        _FakeProc.rc = None  # still "running" when poll is asked

        speaker = AlsaSpeaker(device="plughw:2,0")
        speaker._proc = _FakeProc(["aplay"])
        _FakeProc.terminated = False
        speaker.stop()
        assert _FakeProc.terminated is True


class TestEngines:
    def test_missing_espeak_is_reported_as_missing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.voice import hardware as hw

        monkeypatch.setattr(hw.shutil, "which", lambda name: None)
        tts = EspeakTTS()
        assert tts.is_available() is False
        assert tts.synthesize("hello") == b""
        assert "espeak-ng" in tts.last_error

    def test_espeak_returns_wav_bytes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.voice import hardware as hw

        monkeypatch.setattr(hw.shutil, "which",
                            lambda name: "/usr/bin/espeak-ng" if name == "espeak-ng" else None)

        def run(command, *args, **kwargs):
            return _completed(command, stdout=b"RIFFfake")

        monkeypatch.setattr(hw.subprocess, "run", run)
        tts = EspeakTTS(voice="en-in")
        assert tts.synthesize("hello") == b"RIFFfake"

    def test_absent_model_means_stt_unavailable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.voice import hardware as hw

        monkeypatch.setattr(hw, "_vosk_importable", lambda: True)
        assert VoskSTT(model_path=str(tmp_path / "nope")).is_available() is False
        assert VoskSTT(model_path="~/definitely-not-here").is_available() is False


class TestSarvamTTS:
    """The Hindi voice replacement: Bulbul makes the clip, eSpeak stays the mouth.

    The rule these tests hold: a clip always states which voice made it, and a
    cloud voice that cannot be reached is named as unreachable rather than being
    presented as the one speaking.
    """

    KEY = "SARVAM_API_KEY"

    def _tts(self, monkeypatch: pytest.MonkeyPatch, *, key: str = "secret-key",
             espeak_stdout: bytes = b"RIFFespeak"):
        import json as _json
        import urllib.request

        from app.voice import hardware as hw

        class _Served:
            """urlopen stand-in: records the request, answers with a canned body."""

            def __init__(self, payload: dict, status: int = 200) -> None:
                self.payload, self.status = payload, status
                self.requests: list[urllib.request.Request] = []
                self.timeouts: list[float] = []

            def __call__(self, request, timeout=None):
                self.requests.append(request)
                self.timeouts.append(timeout)

                class _Response:
                    def __enter__(inner):
                        return inner

                    def __exit__(inner, *exc):
                        return False

                    @property
                    def status(inner):
                        return served.status

                    def read(inner):
                        return _json.dumps(served.payload).encode("utf-8")

                return _Response()

        served = _Served({"audios": [base64.b64encode(_pcm_wav_bytes()).decode()]})
        monkeypatch.setenv(self.KEY, key)
        if not key:
            monkeypatch.delenv(self.KEY, raising=False)
        monkeypatch.setattr(hw.shutil, "which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(hw.subprocess, "run",
                            lambda command, *a, **k: _completed(command,
                                                                stdout=espeak_stdout))
        monkeypatch.setattr(hw.urllib.request, "urlopen", served)
        tts = hw.SarvamTTS(voice="hi+m1", key_env=self.KEY)
        return tts, served, _pcm_wav_bytes

    def test_the_request_names_the_selected_voice(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import json

        tts, served, _ = self._tts(monkeypatch)
        tts.synthesize("नमस्ते")
        request = served.requests[0]
        assert request.full_url == "https://api.sarvam.ai/text-to-speech"
        assert request.get_method() == "POST"
        # The credential rides on the header only: it is never in the config file,
        # never in the URL, and never in a log line.
        assert request.get_header("Api-subscription-key") == "secret-key"
        body = json.loads(request.data.decode("utf-8"))
        assert body["speaker"] == "shubh"
        assert body["target_language_code"] == "hi-IN"
        assert body["model"] == "bulbul:v3"
        assert body["text"] == "नमस्ते"
        # The only prosody v3 carries. Without it the model speaks at its own rate
        # and the operator's speed knob would silently do nothing on this voice.
        assert body["pace"] == 1.0
        assert served.timeouts[0] == tts.request_timeout_s

    def test_a_long_answer_is_split_at_sentences_and_stays_one_clip(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import io
        import json
        import wave

        from app.voice import hardware as hw

        tts, served, make_wav = self._tts(monkeypatch)
        # 2 500 characters is the documented ceiling of one bulbul:v3 REST request;
        # an answer over it has to be spoken whole, not truncated and not dropped
        # to the fallback voice for the operator's own words.
        sentences = ["यह एक लंबा उत्तर है।" * 8 for _ in range(30)]
        text = " ".join(sentences)
        assert len(text) > hw.SarvamTTS.MAX_CHARS

        audio = tts.synthesize(text)

        assert len(served.requests) > 1
        assert all(len(json.loads(r.data.decode("utf-8"))["text"])
                   <= hw.SarvamTTS.MAX_CHARS for r in served.requests)
        assert tts.last_source == "sarvam"
        with wave.open(io.BytesIO(audio), "rb") as handle:
            joined = handle.getnframes()
        with wave.open(io.BytesIO(make_wav()), "rb") as handle:
            one = handle.getnframes()
        assert joined == one * len(served.requests)
        assert hw.SarvamTTS._chunks("short sentence.") == ["short sentence."]

    def test_a_second_sentence_that_fails_falls_back_for_the_whole_answer(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.voice import hardware as hw

        tts, served, _ = self._tts(monkeypatch)
        text = " ".join(["वाक्य।" * 900 for _ in range(3)])
        assert len(text) > hw.SarvamTTS.MAX_CHARS

        calls = []

        def serve(request, timeout=None):
            calls.append(request)
            if len(calls) > 1:
                raise OSError("the line dropped")
            return served(request, timeout)

        monkeypatch.setattr(hw.urllib.request, "urlopen", serve)
        assert tts.synthesize(text) == b"RIFFespeak"
        assert tts.last_source == "espeak"
        assert "OSError" in tts.last_error

    def test_a_successful_clip_is_the_cloud_audio_saying_so(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        tts, served, make_wav = self._tts(monkeypatch)
        audio = tts.synthesize("नमस्ते")
        assert audio == make_wav()
        assert tts.last_source == "sarvam"
        assert tts.last_error == ""

    def test_a_missing_credential_falls_back_and_names_it(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        tts, served, _ = self._tts(monkeypatch, key="")
        assert tts.synthesize("नमस्ते") == b"RIFFespeak"
        assert served.requests == []
        assert tts.last_source == "espeak"
        assert "SARVAM_API_KEY is not set" in tts.last_error
        # The stage must not be reported as the cloud voice it could not reach.
        assert "SARVAM_API_KEY is unset" in tts.status()

    def test_an_http_refusal_is_reported_with_status_and_body(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import io
        import urllib.error

        from app.voice import hardware as hw

        tts, served, _ = self._tts(monkeypatch)
        failure = urllib.error.HTTPError(
            hw.SARVAM_TTS_URL, 402, "Payment Required", {},
            io.BytesIO(b'{"message": "billing switch is off"}'))
        served.payload = {}

        def raise_once(request, timeout=None):
            raise failure

        monkeypatch.setattr(hw.urllib.request, "urlopen", raise_once)
        assert tts.synthesize("नमस्ते") == b"RIFFespeak"
        assert tts.last_source == "espeak"
        assert "402" in tts.last_error and "billing switch is off" in tts.last_error

    def test_headerless_pcm_becomes_a_wav_the_pipeline_can_read(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import io
        import wave

        from app.voice import hardware as hw

        wrapped = hw._as_wav(b"\x01\x00" * 240, 24_000)
        assert wrapped[:4] == b"RIFF"
        with wave.open(io.BytesIO(wrapped), "rb") as handle:
            assert (handle.getnchannels(), handle.getsampwidth(),
                    handle.getframerate()) == (1, 2, 24_000)
        # Anything that is not 16-bit PCM stays unmeasured rather than guessed.
        assert hw._as_wav(b"", 24_000) is None
        assert hw._as_wav(b"\x01", 24_000) is None

    def test_word_timings_never_cost_a_network_request(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.voice import hardware as hw

        tts, served, _ = self._tts(monkeypatch)

        def never(request, timeout=None):
            raise AssertionError("a mouth shape must not cost a round trip")

        monkeypatch.setattr(hw.urllib.request, "urlopen", never)
        monkeypatch.setattr(hw.subprocess, "run",
                            lambda command, *a, **k: _completed(
                                command, stdout=_pcm_wav_bytes()))
        assert tts.word_durations(["नमस्ते"]) is not None
        assert served.requests == []

    def test_the_builder_keeps_the_stage_real_and_states_the_voice(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.audio.devices import AlsaDevice
        from app.voice import hardware as hw

        monkeypatch.setattr(hw.shutil, "which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(hw, "capture_devices",
                            lambda: [AlsaDevice("USB PnP Sound Device", "plughw:3,0")])
        monkeypatch.setattr(hw, "playback_devices",
                            lambda: [AlsaDevice("bcm2835 Headphones", "plughw:2,0")])
        monkeypatch.setattr(hw.AlsaMicrophone, "noise_floor",
                            lambda self, sample_s=2.0: {})
        monkeypatch.setenv(self.KEY, "secret-key")
        orchestrator, stages = build_voice_orchestrator(_voice_config("sarvam"))
        assert stages["tts"] == "real"
        assert isinstance(orchestrator.tts, hw.SarvamTTS)
        assert stages["tts_voice"] == ("selected sarvam bulbul:v3 "
                                       "speaker=shubh lang=hi-IN pace=1")

    def test_a_hindi_voice_without_a_credential_is_a_fallback_not_a_lie(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.audio.devices import AlsaDevice
        from app.voice import hardware as hw

        monkeypatch.setattr(hw.shutil, "which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(hw, "capture_devices",
                            lambda: [AlsaDevice("USB PnP Sound Device", "plughw:3,0")])
        monkeypatch.setattr(hw, "playback_devices",
                            lambda: [AlsaDevice("bcm2835 Headphones", "plughw:2,0")])
        monkeypatch.setattr(hw.AlsaMicrophone, "noise_floor",
                            lambda self, sample_s=2.0: {})
        monkeypatch.delenv(self.KEY, raising=False)
        _orchestrator, stages = build_voice_orchestrator(_voice_config("sarvam"))
        assert "FALLBACK" in stages["tts_voice"]
        assert "SARVAM_API_KEY is unset" in stages["tts_voice"]


class TestBuilder:
    def test_disabled_config_never_claims_a_real_stage(self) -> None:
        class _Cfg:
            voice = type("V", (), {"enabled": False})()

        orchestrator, stages = build_voice_orchestrator(_Cfg())
        assert set(stages.values()) == {"disabled"}
        assert orchestrator.simulated is True

    def test_missing_tools_degrade_only_the_stages_that_need_them(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.voice import MockMicrophone, MockSpeechToText, MockTextToSpeech
        from app.voice import hardware as hw

        monkeypatch.setattr(hw.shutil, "which", lambda name: None)
        monkeypatch.setattr(hw, "capture_devices", lambda: [])
        monkeypatch.setattr(hw, "playback_devices", lambda: [])
        cfg = _voice_config()

        orchestrator, stages = build_voice_orchestrator(cfg)
        assert stages["mic"] == "missing capture device"
        assert stages["speaker"] == "missing playback device"
        assert stages["stt"] == "missing vosk model"
        assert stages["tts"] == "missing espeak-ng"
        assert isinstance(orchestrator.mic, MockMicrophone)
        assert isinstance(orchestrator.stt, MockSpeechToText)
        assert isinstance(orchestrator.tts, MockTextToSpeech)
        assert orchestrator.simulated is True
        # A mocked microphone cannot stream, so gating is never claimed for it.
        assert orchestrator.gate_capture is False

    def test_a_real_microphone_is_not_downgraded_by_a_missing_model(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.audio.devices import AlsaDevice
        from app.voice import MockMicrophone
        from app.voice import hardware as hw

        monkeypatch.setattr(hw.shutil, "which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(hw, "capture_devices",
                            lambda: [AlsaDevice("USB PnP Sound Device", "plughw:3,0")])
        monkeypatch.setattr(hw, "playback_devices",
                            lambda: [AlsaDevice("bcm2835 Headphones", "plughw:2,0")])
        monkeypatch.setattr(hw.AlsaMicrophone, "noise_floor",
                            lambda self, sample_s=2.0: {})
        orchestrator, stages = build_voice_orchestrator(_voice_config())
        assert stages["mic"] == "real"
        assert stages["stt"] == "missing vosk model"
        assert not isinstance(orchestrator.mic, MockMicrophone)
        assert orchestrator.simulated is False

    def test_a_real_microphone_follows_the_utterance(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.audio.devices import AlsaDevice
        from app.voice import hardware as hw

        monkeypatch.setattr(hw.shutil, "which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(hw, "capture_devices",
                            lambda: [AlsaDevice("USB PnP Sound Device", "plughw:3,0")])
        monkeypatch.setattr(hw, "playback_devices",
                            lambda: [AlsaDevice("bcm2835 Headphones", "plughw:2,0")])
        monkeypatch.setattr(hw.AlsaMicrophone, "noise_floor",
                            lambda self, sample_s=2.0: {})
        voice = _voice_config().voice
        orchestrator, _ = build_voice_orchestrator(_voice_config())
        assert orchestrator.gate_capture is True
        assert orchestrator.utterance_max_s == voice.mic_max_utterance_s
        assert orchestrator.tail_silence_s == voice.mic_tail_silence_s
        assert orchestrator.silence_rms == voice.mic_silence_rms
        # The gated path spends its budget waiting for a voice, not recording a
        # fixed slice, so the blind mic_duration_s must not size the window.
        assert orchestrator.listen_timeout_s == voice.timeout_s + voice.mic_max_utterance_s

    def test_a_noisier_room_lifts_the_gate_above_the_configured_floor(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.audio.devices import AlsaDevice
        from app.voice import hardware as hw

        monkeypatch.setattr(hw.shutil, "which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(hw, "capture_devices",
                            lambda: [AlsaDevice("USB PnP Sound Device", "plughw:3,0")])
        monkeypatch.setattr(hw, "playback_devices",
                            lambda: [AlsaDevice("bcm2835 Headphones", "plughw:2,0")])
        monkeypatch.setattr(hw.AlsaMicrophone, "noise_floor",
                            lambda self, sample_s=2.0: {"p50": 1200.0, "p95": 1500.0,
                                                        "chunks": 8.0})
        voice = _voice_config().voice
        orchestrator, _ = build_voice_orchestrator(_voice_config())
        assert orchestrator.silence_rms == 1500.0 * voice.mic_noise_floor_factor
        assert orchestrator.noise_floor["p95"] == 1500.0

    def test_a_quieter_room_never_lowers_the_gate_the_bench_tuned(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Auto mode is a guard against noise, not an excuse to second-guess 1200.

        The hand-set floor came from four rounds of recognition counts; a sample
        that happens to read quietly must not undercut it and put "the" back into
        the transcript stream.
        """
        from app.audio.devices import AlsaDevice
        from app.voice import hardware as hw

        monkeypatch.setattr(hw.shutil, "which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(hw, "capture_devices",
                            lambda: [AlsaDevice("USB PnP Sound Device", "plughw:3,0")])
        monkeypatch.setattr(hw, "playback_devices",
                            lambda: [AlsaDevice("bcm2835 Headphones", "plughw:2,0")])
        monkeypatch.setattr(hw.AlsaMicrophone, "noise_floor",
                            lambda self, sample_s=2.0: {"p50": 10.0, "p95": 20.0,
                                                        "chunks": 8.0})
        voice = _voice_config().voice
        orchestrator, _ = build_voice_orchestrator(_voice_config())
        assert orchestrator.silence_rms == voice.mic_silence_rms

    def test_an_unmeasured_floor_is_reported_as_unmeasured(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.audio.devices import AlsaDevice
        from app.voice import hardware as hw

        monkeypatch.setattr(hw.shutil, "which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(hw, "capture_devices",
                            lambda: [AlsaDevice("USB PnP Sound Device", "plughw:3,0")])
        monkeypatch.setattr(hw, "playback_devices",
                            lambda: [AlsaDevice("bcm2835 Headphones", "plughw:2,0")])
        monkeypatch.setattr(hw.AlsaMicrophone, "noise_floor",
                            lambda self, sample_s=2.0: {})
        voice = _voice_config().voice
        orchestrator, _ = build_voice_orchestrator(_voice_config())
        assert orchestrator.silence_rms == voice.mic_silence_rms
        assert orchestrator.noise_floor == {}

    def test_the_new_bars_reach_the_pipeline_only_when_capture_is_gated(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.audio.devices import AlsaDevice
        from app.config.models import VoiceConfig
        from app.voice import hardware as hw

        monkeypatch.setattr(hw.shutil, "which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(hw, "capture_devices",
                            lambda: [AlsaDevice("USB PnP Sound Device", "plughw:3,0")])
        monkeypatch.setattr(hw, "playback_devices",
                            lambda: [AlsaDevice("bcm2835 Headphones", "plughw:2,0")])
        monkeypatch.setattr(hw.AlsaMicrophone, "noise_floor",
                            lambda self, sample_s=2.0: {})

        class _Cfg:
            voice = VoiceConfig(enabled=True, mic_min_voiced_s=0.75,
                                mic_transcript_gate=False, mic_device="plughw:3,0")

        orchestrator, _ = build_voice_orchestrator(_Cfg())
        assert orchestrator.min_voiced_s == 0.75
        assert orchestrator.transcript_gate is False

        class _Blind:
            voice = VoiceConfig(enabled=True, mic_wait_for_speech=False,
                                mic_min_voiced_s=0.75, mic_device="plughw:3,0")

        # A blind window has no voiced duration to measure, so claiming a bar it
        # cannot enforce would be a fake gate.
        orchestrator, _ = build_voice_orchestrator(_Blind())
        assert orchestrator.gate_capture is False
        assert orchestrator.min_voiced_s == 0.0

    def test_disabling_the_gate_restores_the_blind_window(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.audio.devices import AlsaDevice
        from app.config.models import VoiceConfig
        from app.voice import hardware as hw

        monkeypatch.setattr(hw.shutil, "which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(hw, "capture_devices",
                            lambda: [AlsaDevice("USB PnP Sound Device", "plughw:3,0")])
        monkeypatch.setattr(hw, "playback_devices",
                            lambda: [AlsaDevice("bcm2835 Headphones", "plughw:2,0")])

        class _Cfg:
            voice = VoiceConfig(enabled=True, mic_wait_for_speech=False)

        voice = _Cfg.voice
        orchestrator, _ = build_voice_orchestrator(_Cfg())
        assert orchestrator.gate_capture is False
        assert orchestrator.listen_timeout_s == voice.mic_duration_s + voice.timeout_s


def _voice_config(tts_engine: str = "espeak"):
    from app.config.models import VoiceConfig

    class _Cfg:
        voice = VoiceConfig(enabled=True, stt_engine="vosk",
                            tts_engine=tts_engine,
                            mic_device="plughw:3,0", speaker_device="plughw:2,0")

    return _Cfg()


def _wait(predicate, timeout_s: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class _FakeVoice:
    """Orchestrator stand-in: scripted transcripts, records what was spoken."""

    simulated = False

    def __init__(self, transcripts: list[str]) -> None:
        self._transcripts = list(transcripts)
        self.spoken: list[str] = []
        self.timeout_s = 1.0

    def listen_once(self, timeout: float | None = None) -> str:
        if not self._transcripts:
            raise VoiceTimeout("nothing left to hear")
        return self._transcripts.pop(0)

    def speak(self, text: str, check_interrupt=None) -> None:
        self.spoken.append(text)

    def parse_command(self, text: str):
        return None


class _SlowFakeVoice(_FakeVoice):
    """Speaks slowly, the way a multi-sentence Hindi reply does on the Pi."""

    def __init__(self, transcripts: list[str], speak_s: float) -> None:
        super().__init__(transcripts)
        self.speak_s = float(speak_s)

    def speak(self, text: str, check_interrupt=None) -> None:
        time.sleep(self.speak_s)
        super().speak(text, check_interrupt)


class TestVoiceService:
    def test_heard_text_reaches_the_loop_and_the_reply_is_spoken(self) -> None:
        fake = _FakeVoice(["go to the kitchen"])
        service = VoiceService(fake, reply_timeout_s=1.0, retry_delay_s=0.05).start()
        try:
            assert _wait(lambda: service.pending_requests() == 1)
            assert service.drain_requests() == ["go to the kitchen"]
            service.reply("planned kitchen")
            assert _wait(lambda: fake.spoken == ["planned kitchen"])
            assert service.turns == 1
        finally:
            service.stop()

    def test_a_failing_microphone_never_kills_the_thread(self) -> None:
        fake = _FakeVoice([])  # every listen raises
        service = VoiceService(fake, reply_timeout_s=0.2, retry_delay_s=0.05).start()
        try:
            assert _wait(lambda: bool(service.last_error))
            assert service.running is True
            assert service.drain_requests() == []
        finally:
            service.stop()
        assert service.running is False

    def test_no_reply_asks_for_a_repeat(self) -> None:
        # The operator's rule (2026-11-23): never answer a heard utterance with
        # silence. A turn nobody answered ends with the repeat request.
        fake = _FakeVoice(["hello"])
        service = VoiceService(fake, reply_timeout_s=0.2, retry_delay_s=0.05).start()
        try:
            assert _wait(lambda: service.turns == 1)
            # Spoken sentence by sentence by design, so compare the whole.
            assert _wait(lambda: " ".join(fake.spoken) == REPEAT_REQUEST_SPEECH)
            assert service.last_turn["ignored"] is True
            assert service.last_turn["answered"] is False
            assert service.last_turn["prompted"] is True
        finally:
            service.stop()

    def test_an_ignored_utterance_ends_the_turn_without_waiting(self) -> None:
        # The bug this guards: room chatter is drained by the robot loop and
        # dropped, but the voice thread was still sitting on its reply timer, so
        # journald recorded a 10.000 s `reply=` for a sentence that was never a
        # request. An ignored turn returns at once and says why.
        fake = _FakeVoice(["the weather in delhi is fine"])
        service = VoiceService(fake, reply_timeout_s=5.0, retry_delay_s=0.05).start()
        try:
            assert _wait(lambda: service.pending_requests() == 1)
            assert service.drain_requests() == ["the weather in delhi is fine"]
            started = time.monotonic()
            service.ignore("no wake word")
            assert _wait(lambda: bool(service.last_turn))
            assert time.monotonic() - started < 1.0
            turn = service.last_turn
            assert turn["ignored"] is True
            assert turn["ignore_reason"] == "no wake word"
            assert turn["answered"] is False
            assert turn["reply_s"] < 1.0
            assert fake.spoken == []
        finally:
            service.stop()

    def test_an_ignore_without_a_reason_still_names_the_turn_as_dropped(self) -> None:
        fake = _FakeVoice(["someone laughed next door"])
        service = VoiceService(fake, reply_timeout_s=5.0, retry_delay_s=0.05).start()
        try:
            assert _wait(lambda: service.pending_requests() == 1)
            service.drain_requests()
            service.ignore()
            assert _wait(lambda: bool(service.last_turn))
            assert service.last_turn["ignored"] is True
            assert service.last_turn["ignore_reason"] == "dropped"
        finally:
            service.stop()

    def test_activity_callback_tracks_the_turn(self) -> None:
        seen: list[str] = []
        fake = _FakeVoice(["patrol"])
        service = VoiceService(fake, reply_timeout_s=0.5, retry_delay_s=0.05,
                               on_activity=seen.append).start()
        try:
            assert _wait(lambda: "thinking" in seen)
            assert "listening" in seen
            assert service.turns == 1
        finally:
            service.stop()

    def test_a_turn_publishes_the_question_and_the_answer(self) -> None:
        # The screen is the only place a spoken answer exists when nothing is
        # plugged into the jack, so both halves of the turn have to be published.
        seen: list[tuple[str, str]] = []
        fake = _FakeVoice(["how many fingers"])
        service = VoiceService(fake, reply_timeout_s=1.0, retry_delay_s=0.05,
                               on_transcript=lambda kind, text: seen.append(
                                   (kind, text))).start()
        try:
            assert _wait(lambda: service.pending_requests() == 1)
            service.reply("Three fingers.")
            assert _wait(lambda: len(seen) == 2)
        finally:
            service.stop()
        assert seen == [("heard", "how many fingers"), ("spoken", "Three fingers.")]

    def test_a_turn_with_no_answer_asks_for_a_repeat(self) -> None:
        seen: list[tuple[str, str]] = []
        fake = _FakeVoice(["huh"])
        service = VoiceService(fake, reply_timeout_s=0.2, retry_delay_s=0.05,
                               on_transcript=lambda kind, text: seen.append(
                                   (kind, text))).start()
        try:
            assert _wait(lambda: len(seen) == 2)
        finally:
            service.stop()
        assert seen == [("heard", "huh"), ("spoken", REPEAT_REQUEST_SPEECH)]

    def test_a_long_answer_is_not_timed_out_while_it_is_being_spoken(self) -> None:
        # Measured live 2026-11-23: a 10-second reply outlived the turn deadline
        # and the listener auto-cleared a turn that had already been answered,
        # logging `ignored=timeout`. The answer landing must end the turn before
        # the speaker starts, or the two events contradict each other.
        fake = _SlowFakeVoice(["what is the time"], speak_s=0.8)
        service = VoiceService(fake, reply_timeout_s=0.3, retry_delay_s=0.05).start()
        try:
            assert _wait(lambda: service.pending_requests() == 1)
            service.drain_requests()
            service.reply("a long spoken answer")
            assert _wait(lambda: fake.spoken, timeout_s=2.0)
            time.sleep(0.9)
        finally:
            service.stop()
        assert fake.spoken == ["a long spoken answer"]
        assert service.last_turn["answered"] is True

    def test_a_broken_transcript_callback_does_not_kill_the_turn(self) -> None:
        def _boom(kind: str, text: str) -> None:
            raise RuntimeError("screen gone")

        fake = _FakeVoice(["status"])
        service = VoiceService(fake, reply_timeout_s=0.3, retry_delay_s=0.05,
                               on_transcript=_boom).start()
        try:
            assert _wait(lambda: service.turns == 1)
            assert service.running is True
        finally:
            service.stop()

    def test_a_slow_agent_answer_is_still_spoken(self) -> None:
        # A local model turn is tens of seconds. The short deadline is right for
        # the deterministic path and wrong for that one, so the runtime raises
        # it - and the answer survives.
        fake = _FakeVoice(["what do you see"])
        service = VoiceService(fake, reply_timeout_s=0.3, retry_delay_s=0.05).start()
        try:
            assert _wait(lambda: service.pending_requests() == 1)
            assert service.drain_requests() == ["what do you see"]
            service.expect_slow_reply(5.0)
            time.sleep(0.6)
            service.reply("a person standing by the bench")
            assert _wait(lambda: fake.spoken == ["a person standing by the bench"])
        finally:
            service.stop()

    def test_streamed_sentences_are_spoken_as_they_arrive(self) -> None:
        # The whole point of streaming: sentence one is spoken while the model
        # is still decoding sentence two, and the `final` that arrives after is
        # a receipt, not a second chance to speak the same answer.
        fake = _FakeVoice(["who are you"])
        service = VoiceService(fake, reply_timeout_s=5.0, retry_delay_s=0.05).start()
        try:
            assert _wait(lambda: service.pending_requests() == 1)
            assert service.drain_requests() == ["who are you"]
            service.reply_fragment("I am SHRESTH.")
            assert _wait(lambda: fake.spoken == ["I am SHRESTH."])
            service.reply_fragment("I help in the lab.")
            service.reply("I am SHRESTH. I help in the lab.")
            assert _wait(lambda: service.turns == 1
                        and service.last_turn.get("fragments") is not None)
        finally:
            service.stop()
        assert fake.spoken == ["I am SHRESTH.", "I help in the lab."]
        assert service.last_turn["fragments"] == 2
        assert service.last_turn["first_audio_s"] is not None

    def test_cancel_stops_further_streamed_sentences(self) -> None:
        # A spoken "stop" must end the answer, not merely pause between
        # sentences - and the whole answer arriving afterwards must not restart
        # the speech the operator just cancelled.
        fake = _FakeVoice(["who are you"])
        service = VoiceService(fake, reply_timeout_s=5.0, retry_delay_s=0.05).start()
        try:
            assert _wait(lambda: service.pending_requests() == 1)
            assert service.drain_requests() == ["who are you"]
            service.reply_fragment("I am SHRESTH.")
            assert _wait(lambda: bool(fake.spoken))
            service.cancel_speaking()
            service.reply_fragment("Never speak this one.")
            service.reply("I am SHRESTH. Never speak this one.")
            assert _wait(lambda: service.turns == 1
                        and service.last_turn.get("fragments") is not None)
            time.sleep(0.1)
        finally:
            service.stop()
        assert fake.spoken == ["I am SHRESTH."]

    def test_a_stale_reply_is_never_spoken_on_the_next_turn(self) -> None:
        # An answer that arrives after its own turn gave up belongs to a
        # question nobody is asking any more.
        fake = _FakeVoice(["only utterance"])
        service = VoiceService(fake, reply_timeout_s=0.2, retry_delay_s=0.05)
        service._events.put(("final", "late answer nobody asked for"))
        service.start()
        try:
            assert _wait(lambda: service.pending_requests() == 1)
            assert service.drain_requests() == ["only utterance"]
            service.reply("the real answer")
            assert _wait(lambda: fake.spoken == ["the real answer"])
        finally:
            service.stop()
        assert "late answer nobody asked for" not in fake.spoken

    def test_supersede_turn_drops_the_old_answer_before_it_is_spoken(self) -> None:
        # The question was replaced while its answer was still queued. The
        # superseding turn discards those sentences, so the operator never hears
        # an answer to a question they have already moved past.
        fake = _FakeVoice(["new question"])
        service = VoiceService(fake, reply_timeout_s=1.0, retry_delay_s=0.05)
        service._events.put(("frag", "old answer sentence"))
        service._events.put(("final", "old answer sentence"))
        service.supersede_turn()
        service.start()
        try:
            assert _wait(lambda: service.pending_requests() == 1)
            assert service.drain_requests() == ["new question"]
            service.reply("the newest answer")
            assert _wait(lambda: fake.spoken == ["the newest answer"])
        finally:
            service.stop()
        assert "old answer sentence" not in fake.spoken

    def test_supersede_reopens_speech_after_a_cancel(self) -> None:
        # cancel_speaking() latches until something clears it. A question asked
        # while the robot was still talking must clear it, or the replacing
        # answer would be silent too.
        fake = _FakeVoice(["question"])
        service = VoiceService(fake, reply_timeout_s=5.0, retry_delay_s=0.05)
        service.cancel_speaking()
        service.supersede_turn()
        service.start()
        try:
            assert _wait(lambda: service.pending_requests() == 1)
            service.drain_requests()
            service.reply_fragment("the newest answer")
            service.reply("the newest answer")
            assert _wait(lambda: fake.spoken == ["the newest answer"])
            assert _wait(lambda: service.turns == 1)
        finally:
            service.stop()


    def test_a_whole_answer_after_a_superseded_fragment_is_still_spoken(
        self,
    ) -> None:
        # The replaced turn had already spoken one streamed sentence. The next
        # turn's answer arrives as a single `final`, and must not be mistaken
        # for the old turn's receipt - that would answer the new question with
        # silence.
        fake = _FakeVoice(["first question", "second question"])
        service = VoiceService(fake, reply_timeout_s=5.0, retry_delay_s=0.05).start()
        try:
            assert _wait(lambda: service.pending_requests() >= 2)
            service.drain_requests()
            service.reply_fragment("old sentence.")
            assert _wait(lambda: fake.spoken == ["old sentence."])
            service.supersede_turn()
            service.reply("the newest answer")
            assert _wait(lambda: fake.spoken == ["old sentence.",
                                                 "the newest answer"])
        finally:
            service.stop()


class _StubMic:
    simulated = True

    def __init__(self, audio: bytes, delay_s: float) -> None:
        self.audio = audio
        self.delay_s = delay_s

    def is_available(self) -> bool:
        return True

    def record(self, duration: float | None = None, timeout: float = 5.0) -> bytes:
        time.sleep(self.delay_s)
        return self.audio


class _StubStt:
    simulated = True

    def __init__(self, text: str, delay_s: float) -> None:
        self.text = text
        self.delay_s = delay_s

    def transcribe(self, audio: bytes) -> str:
        time.sleep(self.delay_s)
        return self.text


class _StubTts:
    simulated = True

    def __init__(self, audio: bytes = b"pcm" * 64, delay_s: float = 0.0) -> None:
        self.audio = audio
        self.delay_s = delay_s

    def synthesize(self, text: str) -> bytes:
        time.sleep(self.delay_s)
        return self.audio


class _StubSpeaker:
    simulated = True

    def __init__(self, delay_s: float = 0.0) -> None:
        self.delay_s = delay_s
        self.played: list[bytes] = []

    def play(self, audio: bytes, check_interrupt=None) -> None:
        time.sleep(self.delay_s)
        self.played.append(audio)


class _TimingVoice(_FakeVoice):
    """Stand-in that fills per-stage timings the way the real orchestrator does."""

    def __init__(self, transcripts: list[str]) -> None:
        super().__init__(transcripts)
        self.last_listen: dict = {}
        self.last_speak: dict = {}

    def listen_once(self, timeout: float | None = None) -> str:
        text = super().listen_once(timeout)
        self.last_listen = {"capture_s": 0.5, "stt_s": 0.25, "audio_bytes": 16_000}
        return text

    def speak(self, text: str, check_interrupt=None) -> None:
        super().speak(text, check_interrupt)
        self.last_speak = {"words": len(text.split()), "tts_s": 0.1, "play_s": 0.2,
                           "first_audio_s": 0.1, "bytes": 320}


class TestTurnStageTimings:
    """Section 1 of the latency brief: measure each stage, not just the turn.

    A single elapsed number cannot say whether the microphone, the recogniser,
    the robot loop or the voice is what makes the robot slow to answer, and the
    board is the only place that question gets settled.
    """

    def _orchestrator(self, mic_delay: float = 0.02, stt_delay: float = 0.02,
                      tts_delay: float = 0.02, play_delay: float = 0.02,
                      audio: bytes = b"\x01\x02" * 400, transcript: str = "hello"):
        from app.voice import VoiceOrchestrator

        return VoiceOrchestrator(
            mic=_StubMic(audio, mic_delay), speaker=_StubSpeaker(play_delay),
            stt=_StubStt(transcript, stt_delay), tts=_StubTts(b"pcm" * 64, tts_delay),
        )

    def test_listen_reports_capture_and_recognition_seconds_separately(self) -> None:
        orch = self._orchestrator()
        assert orch.listen_once() == "hello"
        stages = orch.last_listen
        assert stages["capture_s"] == pytest.approx(0.02, abs=0.015)
        assert stages["stt_s"] == pytest.approx(0.02, abs=0.015)
        assert stages["audio_bytes"] == 800

    def test_a_quiet_room_still_reports_the_capture_it_made(self) -> None:
        orch = self._orchestrator(audio=b"")
        with pytest.raises(VoiceTimeout):
            orch.listen_once()
        assert orch.last_listen["capture_s"] >= 0.0
        assert "stt_s" not in orch.last_listen

    def test_speak_reports_synthesis_playback_and_first_audio(self) -> None:
        orch = self._orchestrator()
        orch.speak("battery is twelve volts")
        stages = orch.last_speak
        assert stages["tts_s"] == pytest.approx(0.02, abs=0.015)
        assert stages["play_s"] == pytest.approx(0.02, abs=0.015)
        assert stages["words"] == 4
        # Blocking playback cannot start before synthesis ends, so the measured
        # first-audio figure is the synthesis bound by construction.
        assert stages["first_audio_s"] == stages["tts_s"]

    def test_failed_synthesis_is_measured_rather_than_silent(self) -> None:
        from app.voice import VoiceOrchestrator

        orch = VoiceOrchestrator(
            mic=_StubMic(b"\x01\x02" * 400, 0.0), speaker=_StubSpeaker(),
            stt=_StubStt("hello", 0.0), tts=_StubTts(b"", 0.02),
        )
        orch.speak("anything at all")
        assert orch.last_speak["tts_s"] >= 0.0
        assert orch.last_speak["first_audio_s"] is None
        assert orch.last_speak["play_s"] == 0.0

    def test_the_service_times_the_reply_wait_apart_from_speech(self) -> None:
        fake = _TimingVoice(["what is the time"])
        service = VoiceService(fake, reply_timeout_s=1.0, retry_delay_s=0.05).start()
        try:
            assert _wait(lambda: service.pending_requests() == 1)
            service.drain_requests()
            time.sleep(0.2)
            service.reply("it is half past three")
            assert _wait(lambda: bool(service.last_turn))
            turn = service.last_turn
            assert turn["capture_s"] == 0.5
            assert turn["stt_s"] == 0.25
            assert turn["reply_s"] == pytest.approx(0.2, abs=0.15)
            assert turn["first_audio_s"] == pytest.approx(turn["reply_s"] + 0.1,
                                                          abs=0.15)
            assert turn["total_s"] >= turn["reply_s"]
            assert turn["answered"] is True
            assert service.status()["last_turn"] == turn
            assert service.turn_timings[-1] == turn
        finally:
            service.stop()

    def test_an_unanswered_turn_reports_no_speech_stages(self) -> None:
        fake = _TimingVoice(["hello"])
        service = VoiceService(fake, reply_timeout_s=0.2, retry_delay_s=0.05).start()
        try:
            assert _wait(lambda: bool(service.last_turn))
            assert service.last_turn["answered"] is False
            assert service.last_turn["tts_s"] is None
            assert service.last_turn["first_audio_s"] is None
        finally:
            service.stop()


class _AgentWorkerStub:
    """The worker method the routing loop calls besides `request`."""

    last_refusal = ""

    def interrupt(self) -> int:
        return 0


class TestRuntimeVoiceRouting:
    """Voice may only ever ask for a stop or a mission, never a motor value."""

    def _drive(self, transcripts, wake="shresth", submit=None, agent_worker=None,
               answerer=None, aliases=(), motion_ready=True, ignored=None,
               forms=(), bare_motion=(), scan=None, supersedes=None):
        from types import MethodType, SimpleNamespace

        from app.ai.intent import DEFAULT_INTENT_PROCESSOR
        from app.core.commands import CommandResult
        from app.hardware.base import DistanceSample, UltrasonicScan
        from app.main import RobotRuntime
        from app.safety.drive_watch import DriveWatch
        from app.voice import CommandParser

        replies: list[str] = []
        issued: list = []
        # Utterances the loop threw away on purpose. The voice thread has to be
        # told, or it waits the whole reply timeout for an answer that is never
        # coming and the log blames the AI for a sentence nobody addressed to it.
        ignored = [] if ignored is None else ignored

        def default_submit(command=None, **payload):
            issued.append(command)
            return CommandResult(command, ok=True, detail="done")

        if scan is None:
            # A bench with room everywhere, so the movement tests below assert on
            # the routing rather than on a hazard. `DriveWatch` answers a turn and
            # a straight drive with the numbers in this scan, so the distances are
            # deliberately different per beam.
            scan = UltrasonicScan(samples={
                label: DistanceSample(label=label, angle_deg=angle,
                                      distance_cm=distance)
                for label, angle, distance in (
                    ("front_left", -45.0, 130.0),
                    ("front_center", 0.0, 120.0),
                    ("front_right", 45.0, 150.0),
                    ("rear", 180.0, 200.0))})

        service = SimpleNamespace(
            voice=SimpleNamespace(parse_command=CommandParser.parse),
            drain_requests=lambda: list(transcripts),
            reply=replies.append,
            reply_fragment=lambda text: None,
            cancel_speaking=lambda: None,
            supersede_turn=lambda: (supersedes if supersedes is not None
                                    else []).append(True),
            ignore=lambda reason="": ignored.append(reason or ""),
            expect_slow_reply=lambda seconds: replies.append(f"<slow {seconds}>"),
        )
        config = SimpleNamespace(
            voice=SimpleNamespace(wake_word=wake, wake_aliases=aliases,
                                  wake_forms=list(forms),
                                  bare_motion_words=list(bare_motion)),
            llm=SimpleNamespace(agent_turn_timeout_s=90.0, enabled=True),
            motion_ready=motion_ready,
            drive=SimpleNamespace(enabled=True, scan_max_age_s=1.0,
                                  speech_gap_s=8.0, reverse_time_s=1.2,
                                  turn_time_s=1.5),
            commands=SimpleNamespace(move_duration_s=3.0),
            ultrasonic=SimpleNamespace(front_clearance_cm=25.0,
                                       rear_clearance_cm=15.0),
        )
        runtime = SimpleNamespace(
            voice_service=service, submit=submit or default_submit, config=config,
            agent_worker=agent_worker,
            # Deterministic spoken Q&A is not under test here. None is the state
            # of a runtime that has not started: it claims no utterance, so the
            # planner path below is the one being exercised.
            answerer=answerer,
            # The router decides MOVE from a MISSION with this, and it is the
            # real word-matching parser rather than a stub: which utterance is a
            # movement order is the behaviour under test.
            registry=SimpleNamespace(
                ai=SimpleNamespace(understand=DEFAULT_INTENT_PROCESSOR.parse)),
            # A movement order is answered with the clearance the sonars read, so
            # the real judge runs over a scan this test picks. The watch is the
            # production class, not a stub: the sentence under test is its output.
            drive_watch=DriveWatch(config),
            drive_scan=lambda *, fresh=False: (scan, 0.1),
        )
        # The real method, not a stub: the agent hand-off is behaviour under test.
        runtime._request_agent = MethodType(RobotRuntime._request_agent, runtime)
        runtime._agent_sentence = MethodType(RobotRuntime._agent_sentence, runtime)
        runtime._submit_voice_request = MethodType(
            RobotRuntime._submit_voice_request, runtime)
        runtime._answer_voice_request = MethodType(
            RobotRuntime._answer_voice_request, runtime)
        runtime._motion_speech = MethodType(RobotRuntime._motion_speech, runtime)
        # A staticmethod: assigning the bare function is what `self.x(arg)` needs.
        runtime._command_direction = RobotRuntime._command_direction
        runtime._is_motion_command = MethodType(RobotRuntime._is_motion_command, runtime)

        runtime._wake_words = MethodType(RobotRuntime._wake_words, runtime)
        runtime._wake_forms = MethodType(RobotRuntime._wake_forms, runtime)
        runtime._leading_wake_form = MethodType(RobotRuntime._leading_wake_form,
                                                runtime)
        runtime._is_order = MethodType(RobotRuntime._is_order, runtime)
        runtime._bare_motion_allowed = MethodType(
            RobotRuntime._bare_motion_allowed, runtime)
        RobotRuntime._handle_voice_requests(runtime)
        return issued, replies

    def test_stop_words_route_to_stop_and_everything_else_to_mission(self) -> None:
        from app.core.commands import CommandKind

        issued, replies = self._drive(["stop that", "shresth go to the kitchen"])
        assert [c.kind for c in issued] == [CommandKind.STOP, CommandKind.MISSION]
        # A stop is acknowledged aloud before the mission's own answer lands.
        assert replies == ["रोक दिया।", "done"]

    def test_a_new_question_interrupts_the_old_turn_before_it_is_routed(
        self,
    ) -> None:
        # Every question that reaches the router replaces the answer in flight:
        # the worker is told to abandon its turn first, then the voice thread
        # drops the old answer's queued speech. The new question is routed only
        # after both, so nothing from the old turn can speak over it.
        events: list[str] = []

        class _Worker(_AgentWorkerStub):
            def request(self, text: str, on_sentence=None) -> bool:
                events.append(f"ask:{text}")
                return True

            def interrupt(self) -> int:
                events.append("interrupt")
                return 0

        superseded: list[bool] = []
        self._drive(["what is deep sea", "what is the time"], wake="",
                    agent_worker=_Worker(), supersedes=superseded)
        assert events == ["interrupt", "ask:what is deep sea",
                          "interrupt", "ask:what is the time"]
        assert superseded == [True, True]

    def test_a_spoken_forward_is_a_move_command_not_a_mission(self) -> None:
        from app.core.commands import CommandKind

        # Until the router existed, "forward" reached the mission planner as a
        # mission *named* `forward`, which it does not know: the operator asked
        # for a drive and got a refusal, and then a language model's opinion
        # about movement. A movement order is now dispatched as a MOVE.
        issued, replies = self._drive(["shresth move forward"])
        assert [c.kind for c in issued] == [CommandKind.MOVE]
        assert issued[0].payload["direction"] == "forward"
        # Not "done": the answer to a movement order is the clearance the sonars
        # actually read in the direction being travelled.
        assert replies == ["आगे की ओर 120 सेंटीमीटर जगह है। मैं बढ़ रहा हूँ।"]

    def test_a_turn_is_still_a_move_request_so_the_validator_can_refuse_it(
        self,
    ) -> None:
        from app.core.commands import CommandKind

        # The refusal itself (this build's channel-to-side mapping is mirrored)
        # is the validator's, tested in test_commands.py. What is pinned here is
        # that the voice path does not hide it behind the mission planner.
        issued, _ = self._drive(["shresth turn left"])
        assert [c.kind for c in issued] == [CommandKind.MOVE]
        assert issued[0].payload["direction"] == "left"

    @pytest.mark.parametrize(
        ("heard", "direction"),
        [
            ("shresth left", "left"),
            ("shresth right", "right"),
            ("shresth back", "backward"),
            ("shresth straight", "forward"),
        ],
    )
    def test_a_direction_word_alone_is_a_move_not_a_mission(
        self, heard: str, direction: str
    ) -> None:
        from app.core.commands import CommandKind

        # The operator says one word. Before the bare-direction fallback it
        # reached the planner as a mission named `left` and came back refused,
        # so nothing on the drive path ever saw the request.
        issued, _ = self._drive([heard])
        assert [c.kind for c in issued] == [CommandKind.MOVE]
        assert issued[0].payload["direction"] == direction

    def test_a_direction_word_inside_a_description_is_not_a_move(self) -> None:
        from app.core.commands import CommandKind

        # "find the bottle on the left" is a request about the room, not an
        # order to turn. It must still reach the mission path with its goal.
        issued, _ = self._drive(["shresth find the bottle on the left"])
        assert [c.kind for c in issued] == [CommandKind.MISSION]
        assert issued[0].payload["text"] == "find the bottle on the left"

    def test_a_question_about_moving_is_not_an_order_to_move(self) -> None:
        # A question is answered, never planned. It used to reach the planner
        # as a MISSION named "can you move forward"; now the wheel-and-planner
        # routes both reject it on sight and the answerer owns the turn.
        issued, replies = self._drive(["shresth can you move forward?"])
        assert issued == []
        assert len(replies) == 1

    def test_the_wake_word_is_stripped_before_the_planner_sees_it(self) -> None:
        issued, _ = self._drive(["SHRESTH patrol the room"])
        assert issued[0].payload == {"text": "patrol the room"}

    def test_a_configured_alias_wakes_the_robot_too(self) -> None:
        # On this bench Vosk printed "hello i i'm smash" for a spoken
        # "hello shresth". An alias is how that mishearing gets honoured without
        # dropping the gate that keeps room chatter out of the planner.
        from app.ai.answer import SpokenAnswerer

        answerer = SpokenAnswerer(lambda: {}, robot_name="SHRESTH AI",
                                  motion_ready=False)
        issued, replies = self._drive(["i'm smash what is your battery"],
                                      aliases=("i'm smash",), answerer=answerer)
        assert issued == []          # answered as a question, never a mission
        assert replies == ["मेरे बैटरी सेंसर के पास अभी कोई रीडिंग नहीं है।"]

    def test_an_unlisted_mishearing_never_drives(self) -> None:
        # A mishearing outside the configured aliases is not an address, so it
        # can never reach the command chain. It is still answered aloud: an
        # operator who spoke and heard silence cannot tell that from a dead
        # microphone.
        dropped: list[str] = []
        issued, replies = self._drive(["hello smashy over there"], ignored=dropped,
                                       aliases=("i'm smash",))
        assert issued == []
        assert len(replies) == 1
        assert dropped == []

    def test_room_noise_without_the_wake_word_reaches_no_command_chain(self) -> None:
        # Vosk happily turns a conversation into sentences. Those sentences must
        # not become missions.
        dropped: list[str] = []
        issued, replies = self._drive(
            ["as soon as they were going nowhere", "the space time ago"],
            ignored=dropped,
        )
        assert issued == []
        assert len(replies) == 2
        # Every heard turn is answered, so the waiting voice thread is released
        # by a reply rather than by an "ignored" event.
        assert dropped == []

    def test_an_unaddressed_question_is_answered_anyway(self) -> None:
        """A question needs no permission; only an order does.

        The gate was built so a room conversation cannot reach the mission
        planner, and it was doing that job by silencing everything - including
        the one thing the robot is for. Measured on the bench 2026-11-01: "what
        is deep sea", "how much bottles" and "tell me about yourself" were all
        transcribed correctly and all logged `ignored=no wake word`.
        """
        from app.ai.answer import SpokenAnswerer

        answerer = SpokenAnswerer(lambda: {}, robot_name="SHRESTH AI",
                                  motion_ready=False)
        dropped: list[str] = []
        issued, replies = self._drive(["what is your battery"], answerer=answerer,
                                      ignored=dropped)
        assert issued == []
        assert replies == ["मेरे बैटरी सेंसर के पास अभी कोई रीडिंग नहीं है।"]
        assert dropped == []

    def test_an_unaddressed_question_never_reaches_the_planner(self) -> None:
        """The answerer is allowed to speak for an utterance nobody addressed.

        The advisory model is the last stop, and it can only speak. Everything
        past it submits a mission, which is exactly what the name is for.
        """
        class _Worker(_AgentWorkerStub):
            def __init__(self) -> None:
                self.seen: list[str] = []
                self.last_refusal = ""

            def request(self, text: str, on_sentence=None) -> bool:
                self.seen.append(text)
                return True

        worker = _Worker()
        issued, _ = self._drive(["what is deep sea"], agent_worker=worker)
        assert worker.seen == ["what is deep sea"]
        assert issued == []

    def test_an_unaddressed_order_still_needs_the_name(self) -> None:
        dropped: list[str] = []
        issued, replies = self._drive(["go to the kitchen"], ignored=dropped)
        assert issued == []
        assert replies == ["मैंने सुना, लेकिन आपका नाम नहीं लिया। "
                           "कृपया मेरा नाम लेकर बोलिए।"]
        assert dropped == []

    def test_a_bare_motion_word_is_an_order_even_without_a_verb(self) -> None:
        # The command grammar reads "moved forward" as MOVE on its own, so a
        # sentence about a movement is an order and the name is required: it
        # never drives, and the operator is told what is missing.
        dropped: list[str] = []
        issued, replies = self._drive(["and then we moved forward"],
                                      ignored=dropped)
        assert issued == []
        assert replies == ["मैंने सुना, लेकिन आपका नाम नहीं लिया। "
                           "कृपया मेरा नाम लेकर बोलिए।"]
        assert dropped == []

    def test_a_barked_order_answers_with_the_rule_it_is_missing(self) -> None:
        """Measured on the bench 2026-11-01: "move forward", then "move
        backward", each refused for want of the name and each met with silence.
        The operator reported the wheels as broken. A short order is a person
        talking to this machine, so say what is missing out loud.
        """
        dropped: list[str] = []
        issued, replies = self._drive(["move forward", "turn left"],
                                      ignored=dropped)
        assert issued == []
        assert dropped == []
        assert replies == ["पहले मेरा नाम बुलाइए, फिर बताइए क्या करना है।",
                           "पहले मेरा नाम बुलाइए, फिर बताइए क्या करना है।"]

    def test_a_bare_direction_word_drives_when_the_operator_asks_for_it(self) -> None:
        """`voice.bare_motion_words` is the knob for "say forward, it goes".

        Requested on the bench 2026-11-01 after two barked orders were refused
        for want of the name. It applies to an utterance that is nothing but a
        motion word, and every command it lets through still runs the planner,
        the validator and the safety gate - this only removes the naming step.
        """
        from app.core.commands import CommandKind

        dropped: list[str] = []
        issued, replies = self._drive(
            ["forward", "move backward", "left"], ignored=dropped,
            bare_motion=("forward", "backward", "left", "right", "move backward"))
        assert [c.kind for c in issued] == [CommandKind.MOVE, CommandKind.MOVE,
                                            CommandKind.MOVE]
        assert [c.payload["direction"] for c in issued] == ["forward", "backward",
                                                            "left"]
        # Each one is answered with the clearance measured in the direction it was
        # told to travel - the front minimum for a straight drive and a turn, the
        # rear beam for a reverse - never with the planner's "done".
        assert replies == ["आगे की ओर 120 सेंटीमीटर जगह है। मैं बढ़ रहा हूँ।",
                           "पीछे की ओर 200 सेंटीमीटर जगह है। मैं जा रहा हूँ।",
                           "आगे 120 सेंटीमीटर जगह है। मैं बाईं ओर मुड़ रहा हूँ।"]
        assert dropped == []

    def test_a_refused_move_says_the_real_reason_not_an_invented_obstacle(
        self,
    ) -> None:
        """The gate's own words are spoken when the refusal is not about clearance.

        `ok=False, detail="battery below cut-off"` over a bench with room
        everywhere is the case that used to fall through to the language model,
        which would discuss a movement the deterministic stack had already
        refused. Nothing in the answer may claim an obstacle the sonars did not
        read.
        """
        from app.core.commands import CommandResult

        def submit(command=None, **payload):
            return CommandResult(command, ok=False, detail="battery below cut-off")

        replies = self._drive(["shresth move forward"], submit=submit)[1]
        assert replies == ["मुझे यह नहीं चलने दिया गया: battery below cut-off"]

    def test_a_dark_sonar_channel_is_reported_as_dark_not_as_open_space(
        self,
    ) -> None:
        """A channel that did not answer is never quoted as a big number.

        This is today's live condition on the bench: 0/4 sonars echo, the gate
        refuses every motion command, and the operator has to hear exactly that
        rather than "आगे 400 सेंटीमीटर जगह है".
        """
        from app.core.commands import CommandResult
        from app.hardware.base import DistanceSample, UltrasonicScan

        dark = UltrasonicScan(samples={
            label: DistanceSample(label=label, angle_deg=angle, distance_cm=None)
            for label, angle in (("front_left", -45.0), ("front_center", 0.0),
                                 ("front_right", 45.0), ("rear", 180.0))})

        def submit(command=None, **payload):
            return CommandResult(command, ok=False,
                                 detail="forward sonar unknown; motion refused")

        replies = self._drive(["shresth move forward"], submit=submit,
                              scan=dark)[1]
        assert replies == ["मेरे सेंसर सही readings नहीं दे रहे, इसलिए मैं रुका "
                           "हुआ हूँ।"]

    def test_the_bare_motion_knob_does_not_open_the_gate_to_a_sentence(self) -> None:
        dropped: list[str] = []
        issued, replies = self._drive(["and then we moved forward"],
                                      ignored=dropped,
                                      bare_motion=("forward", "left", "right"))
        assert issued == []
        assert replies == ["मैंने सुना, लेकिन आपका नाम नहीं लिया। "
                           "कृपया मेरा नाम लेकर बोलिए।"]
        assert dropped == []

    def test_a_listed_word_the_parser_does_not_read_as_motion_cannot_drive(
        self,
    ) -> None:
        """The configuration can narrow what drives; it cannot invent a movement.

        Hostile input on purpose: an operator who writes a word into the list
        that the command grammar does not read as a MOVE must not get a robot
        that moves, because the list is not the authority on what a movement is.
        """
        dropped: list[str] = []
        issued, replies = self._drive(["kitchen", "explode"], ignored=dropped,
                                      bare_motion=("kitchen", "explode"))
        assert issued == []
        assert len(replies) == 2
        assert dropped == []

    def test_an_unaddressed_ask_needs_no_question_word(self) -> None:
        """Second person is an address on its own; no question word required.

        A spoken sentence only has to be *aimed* at the robot to be answered.
        "you are slow" carries no word from the question list and is still
        somebody talking to this machine.
        """
        class _Worker(_AgentWorkerStub):
            def __init__(self) -> None:
                self.seen: list[str] = []
                self.last_refusal = ""

            def request(self, text: str, on_sentence=None) -> bool:
                self.seen.append(text)
                return True

        worker = _Worker()
        dropped: list[str] = []
        issued, _ = self._drive(["you are slow"], agent_worker=worker,
                                ignored=dropped)
        assert worker.seen == ["you are slow"]
        assert issued == []
        assert dropped == []

    def test_a_long_fragment_is_answered_but_never_planned(self) -> None:
        # Measured on the bench 2026-11-01: the room's own sentences were
        # spoken back at it. Answering was requested anyway ("never ignore"),
        # so the guarantee kept here is the one that matters to the chassis:
        # a sentence nobody addressed to this machine never reaches a command.
        dropped: list[str] = []
        issued, replies = self._drive(
            ["jewish enough to win a four letter anywhere that any paying you"],
            ignored=dropped)
        assert issued == []
        assert len(replies) == 1
        assert dropped == []

    def test_a_bare_fragment_is_answered_but_never_planned(self) -> None:
        dropped: list[str] = []
        issued, replies = self._drive(["february", "was a lot of money"],
                                      ignored=dropped)
        assert issued == []
        assert len(replies) == 2
        assert dropped == []

    def test_a_computation_is_an_ask_without_a_question_word(self) -> None:
        # "two plus two" is the utterance the operator asked about on 2026-11-01
        # and no question word is in it. The permissive ask rule now lets any
        # short sentence through, so both reach the advisor; neither reaches a
        # command.
        class _Worker(_AgentWorkerStub):
            def __init__(self) -> None:
                self.seen: list[str] = []
                self.last_refusal = ""

            def request(self, text: str, on_sentence=None) -> bool:
                self.seen.append(text)
                return True

        worker = _Worker()
        dropped: list[str] = []
        issued, _ = self._drive(["two plus two", "it was many times we talked"],
                                agent_worker=worker, ignored=dropped)
        assert worker.seen == ["two plus two", "it was many times we talked"]
        assert issued == []
        assert dropped == []

    def test_an_order_by_shape_alone_still_needs_the_name(self) -> None:
        # Neither the command grammar nor the intent parser reads "go to the
        # kitchen" as a command - measured 2026-11-01, both call it unknown - so
        # its imperative opening is what marks it. If it were treated as merely
        # unanswerable chatter the model would have been allowed to reply to it,
        # and a model saying "sure, I will head there" while nothing moves is the
        # failure the planner guard exists to stop.
        class _Worker(_AgentWorkerStub):
            def __init__(self) -> None:
                self.seen: list[str] = []
                self.last_refusal = ""

            def request(self, text: str, on_sentence=None) -> bool:
                self.seen.append(text)
                return True

        worker = _Worker()
        dropped: list[str] = []
        issued, replies = self._drive(["go to the kitchen"], agent_worker=worker,
                                      ignored=dropped)
        assert worker.seen == []
        assert issued == []
        assert replies == ["मैंने सुना, लेकिन आपका नाम नहीं लिया। "
                           "कृपया मेरा नाम लेकर बोलिए।"]
        assert dropped == []

    def test_an_unaddressed_question_with_no_model_is_still_answered(self) -> None:
        # No deterministic answer and no model: the operator is told what the
        # robot can answer rather than met with silence. The planner is still
        # never asked.
        dropped: list[str] = []
        issued, replies = self._drive(["what is deep sea"], ignored=dropped)
        assert issued == []
        assert len(replies) == 1
        assert dropped == []

    def test_stop_needs_no_wake_word_because_halting_is_always_safe(self) -> None:
        from app.core.commands import CommandKind

        issued, _ = self._drive(["somebody stop that"])
        assert [c.kind for c in issued] == [CommandKind.STOP]

    def test_a_wake_form_in_position_one_answers_a_misheard_name(self) -> None:
        # Measured 2026-10-16 on this board with the shipped Vosk model: a spoken
        # "shresth what is your battery" is transcribed
        # "stress what is your battery". The name is not in the model's
        # vocabulary, so the address survives only as the English word it became.
        from app.ai.answer import SpokenAnswerer

        answerer = SpokenAnswerer(lambda: {}, robot_name="SHRESTH AI",
                                  motion_ready=False)
        dropped: list[str] = []
        issued, replies = self._drive(["stress what is your battery"],
                                      answerer=answerer, forms=("stress",),
                                      ignored=dropped)
        assert issued == []
        assert replies == ["मेरे बैटरी सेंसर के पास अभी कोई रीडिंग नहीं है।"]
        assert dropped == []

    def test_a_wake_form_is_only_an_address_in_position_one(self) -> None:
        # "that is a lot of stress" is somebody else's sentence. Same word, same
        # form list, no wake: it is answered, and never ordered.
        dropped: list[str] = []
        issued, replies = self._drive(["that is a lot of stress"], forms=("stress",),
                                      ignored=dropped)
        assert issued == []
        assert len(replies) == 1
        assert dropped == []

    def test_a_wake_form_strips_the_name_and_leaves_the_request(self) -> None:
        # The planner must not be handed the misheard name as part of the task.
        issued, _ = self._drive(["stress go to the kitchen"], forms=("stress",))
        assert issued[0].payload == {"text": "go to the kitchen"}

    def test_a_bare_wake_form_still_gets_an_answer(self) -> None:
        _, replies = self._drive(["stress"], forms=("stress",))
        assert replies == ["जी, मैं सुन रहा हूँ।"]

    def test_no_forms_means_the_gate_is_exactly_what_it_was(self) -> None:
        # Without a configured form, "stress" is an ordinary word: it is not
        # stripped, and the sentence is answered rather than addressed.
        issued, replies = self._drive(["stress what is your battery"])
        assert issued == []
        assert len(replies) == 1

    def test_wake_word_only_utterance_is_not_a_mission(self) -> None:
        # Measured on the bench 2026-10-16: "voice heard: hello" and then nothing
        # was ever spoken, because stripping the wake word left an empty request
        # that was dropped silently. A name is an address, and an assistant that
        # is asked for its attention has to admit it is there.
        issued, replies = self._drive(["shresth"])
        assert issued == []
        assert replies == ["जी, मैं सुन रहा हूँ।"]

    def test_an_empty_wake_word_listens_to_everything(self) -> None:
        # Documented consequence of turning the gate off, so the config cannot
        # silently claim a guard it is not applying.
        issued, _ = self._drive(["go to the kitchen"], wake="")
        assert len(issued) == 1

    def test_a_refused_mission_is_said_out_loud_as_a_refusal(self) -> None:
        from app.core.commands import CommandKind, CommandResult

        def submit(command=None, **payload):
            assert command.kind is CommandKind.MISSION
            return CommandResult(command, ok=False, detail="mission refused: unknown")

        _, replies = self._drive(["shresth go to the kitchen"], submit=submit)
        assert replies == ["मैं यह नहीं कर सकता। mission refused: unknown"]

    def test_a_motion_refusal_is_spoken_and_never_handed_to_the_model(self) -> None:
        # The voice path for a robot with no drive system. `motion_refused` is
        # set by the command guard in `submit()`, not by a keyword match, so this
        # holds even for a movement request phrased in words the answerer's
        # regex has never seen. The model is not asked: an assistant that
        # answers "sure, heading to the dock" has just lied to the operator.
        from app.ai.answer import MOTION_DISABLED_SPEECH
        from app.core.commands import CommandKind, CommandResult

        asked: list[str] = []

        class _Worker(_AgentWorkerStub):
            last_refusal = ""

            def request(self, text: str, on_sentence=None) -> bool:
                asked.append(text)
                return True

        issued: list = []

        def submit(command=None, **payload):
            issued.append(command)
            assert command.kind is CommandKind.MISSION
            return CommandResult(command, ok=False, motion_refused=True,
                                 detail="vision-only mode has no motor link")

        _, replies = self._drive(["shresth roll towards the shelf"],
                                 submit=submit, agent_worker=_Worker())
        assert [c.kind for c in issued] == [CommandKind.MISSION]
        assert replies == [MOTION_DISABLED_SPEECH]
        assert asked == []

    def test_a_refusal_the_agent_takes_over_is_not_also_read_out(self) -> None:
        from app.core.commands import CommandKind, CommandResult

        asked: list[str] = []

        class _Worker(_AgentWorkerStub):
            last_refusal = ""

            def request(self, text: str, on_sentence=None) -> bool:
                asked.append(text)
                return True

        def submit(command=None, **payload):
            assert command.kind is CommandKind.MISSION
            return CommandResult(command, ok=False, detail="mission refused: unknown")

        _, replies = self._drive(["shresth what do you see"], submit=submit,
                                 agent_worker=_Worker())
        assert asked == ["what do you see"]
        # The model owns the turn: no apology first, and the listener is told to
        # wait past its short deadline for a slow answer.
        assert replies == ["<slow 90.0>"]

    def test_a_refusal_the_agent_declines_still_gets_spoken(self) -> None:
        from app.core.commands import CommandKind, CommandResult

        class _Refusing(_AgentWorkerStub):
            last_refusal = "memory low (120 MB free)"

            def request(self, text: str, on_sentence=None) -> bool:
                return False

        def submit(command=None, **payload):
            assert command.kind is CommandKind.MISSION
            return CommandResult(command, ok=False, detail="mission refused: unknown")

        _, replies = self._drive(["shresth go to the kitchen"], submit=submit,
                                 agent_worker=_Refusing())
        assert replies == ["मैं यह नहीं कर सकता। mission refused: unknown"]

    def test_a_refused_question_is_answered_with_the_real_reason(self) -> None:
        # Demo mode has no wake word, so the branch that keeps room chatter quiet
        # is off. A question the worker will not take must still be answered -
        # silence is what reads as a broken robot - and the reason spoken is the
        # assistant's own, never dressed up as a hardware fault.
        class _Refusing(_AgentWorkerStub):
            last_refusal = "memory low (120 MB free)"

            def request(self, text: str, on_sentence=None) -> bool:
                return False

        issued, replies = self._drive(["what is this"], wake="",
                                      agent_worker=_Refusing(), motion_ready=False)
        assert issued == []
        assert len(replies) == 1
        assert "memory low (120 MB free)" in replies[0]

    def test_a_refused_non_question_is_answered_with_the_refusal(self) -> None:
        class _Refusing(_AgentWorkerStub):
            last_refusal = "agent queue full"

            def request(self, text: str, on_sentence=None) -> bool:
                return False

        _, replies = self._drive(["the cat sat down"], wake="",
                                 agent_worker=_Refusing(), motion_ready=False)
        assert len(replies) == 1
        assert "agent queue full" in replies[0]

    def test_a_working_mission_never_reaches_the_agent(self) -> None:
        class _Worker(_AgentWorkerStub):
            last_refusal = ""

            def __init__(self) -> None:
                self.asked: list[str] = []

            def request(self, text: str, on_sentence=None) -> bool:
                self.asked.append(text)
                return True

        worker = _Worker()
        _, replies = self._drive(["shresth patrol the room"], agent_worker=worker)
        assert worker.asked == []
        assert replies == ["done"]

    def test_nothing_is_planned_while_the_drive_is_declared_not_ready(self) -> None:
        # With the gate disarmed, a mission would fail at the first step every
        # time and could latch a fault in the middle of a demo. The utterance is
        # answered instead of issued.
        from app.ai.answer import SpokenAnswerer

        answerer = SpokenAnswerer(lambda: {}, robot_name="SHRESTH AI",
                                  motion_ready=False)
        issued, replies = self._drive(["shresth move forward"],
                                      answerer=answerer, motion_ready=False)
        assert issued == []
        assert replies == ["मैं अभी चलने के लिए तैयार नहीं हूँ। मेरे पहियों की "
                           "बेंच जाँच पूरी नहीं हुई है, इसलिए मैं जहाँ हूँ वहीं रुका रहूँगा।"]

    def test_an_unrecognised_utterance_gets_a_spoken_fallback_not_a_refusal(
        self,
    ) -> None:
        # A misheard instruction must not be silently dropped: the robot says it
        # did not follow, and points at what it can do. It still never reaches
        # the command chain.
        issued, replies = self._drive(["shresth wiggle the antenna"],
                                      motion_ready=False)
        assert issued == []
        # No model wired in this harness, so the advisor's own "cannot think
        # about that" sentence is the fallback - spoken, never silent.
        assert len(replies) == 1
        assert "सोच नहीं पाया" in replies[0]

    def test_an_open_wake_gate_answers_the_room_but_never_acts_on_it(self) -> None:
        # Demo mode opens the gate, so an unrecognised sentence is as likely to
        # be someone else's conversation as a request. It is answered (the
        # operator asked for that), and it never reaches a command.
        issued, replies = self._drive(["they were going to the shop"],
                                      wake="", motion_ready=False)
        assert issued == []
        assert len(replies) == 1

    def test_a_not_ready_robot_lets_the_model_take_an_unanswered_turn(self) -> None:
        asked: list[str] = []

        class _Worker(_AgentWorkerStub):
            last_refusal = ""

            def request(self, text: str, on_sentence=None) -> bool:
                asked.append(text)
                return True

        issued, replies = self._drive(["shresth tell me a joke"],
                                      agent_worker=_Worker(), motion_ready=False)
        assert asked == ["tell me a joke"]
        assert issued == []
        # The canned "I did not understand" is withheld: the model owns the reply.
        assert replies == ["<slow 90.0>"]

    def test_stopping_still_works_while_the_drive_is_not_ready(self) -> None:
        from app.core.commands import CommandKind

        issued, replies = self._drive(["stop"], motion_ready=False)
        assert [c.kind for c in issued] == [CommandKind.STOP]
        assert replies == ["रोक दिया।"]


class TestVoiceServiceLogging:
    """A quiet room is the normal state, not a fault worth a warning."""

    def test_silence_logs_no_warning(self, caplog: pytest.LogCaptureFixture) -> None:
        import logging

        fake = _FakeVoice([])  # every listen raises VoiceTimeout
        with caplog.at_level(logging.WARNING, logger="robot.voice.service"):
            service = VoiceService(fake, reply_timeout_s=0.2,
                                   retry_delay_s=0.05).start()
            try:
                assert _wait(lambda: bool(service.last_error))
            finally:
                service.stop()
        assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []

    def test_a_dropped_utterance_is_logged_as_dropped_not_as_a_timeout(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        # journald is the evidence the latency brief is answered from, so a turn
        # the robot loop threw away has to be readable as that.
        import logging

        fake = _FakeVoice(["someone coughed"])
        with caplog.at_level(logging.INFO, logger="robot.voice.service"):
            service = VoiceService(fake, reply_timeout_s=5.0,
                                   retry_delay_s=0.05).start()
            try:
                assert _wait(lambda: service.pending_requests() == 1)
                service.drain_requests()
                service.ignore("no wake word")
                assert _wait(lambda: bool(service.last_turn))
            finally:
                service.stop()
        lines = [r.getMessage() for r in caplog.records
                 if r.getMessage().startswith("voice turn")]
        assert len(lines) == 1
        assert "ignored=no wake word" in lines[0]
        assert "reply=5." not in lines[0]

    def test_a_real_device_failure_still_warns(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        import logging

        class _Broken(_FakeVoice):
            def listen_once(self, timeout: float | None = None) -> str:
                raise OSError("arecord: device or resource busy")

        with caplog.at_level(logging.WARNING, logger="robot.voice.service"):
            service = VoiceService(_Broken([]), reply_timeout_s=0.2,
                                   retry_delay_s=0.05).start()
            try:
                assert _wait(lambda: "resource busy" in service.last_error)
            finally:
                service.stop()
        assert any("voice listen failed" in r.getMessage() for r in caplog.records)


class TestVoiceModeGate:
    """Opening a real microphone is a hardware action, so it is mode-gated.

    Measured on the Pi: a `mode=simulation` test runtime started the real ALSA
    listener, which both stole `plughw:3,0` from the appliance and made the
    slow mic probe read a busy device as a dead one.
    """

    def _drive(self, mode, monkeypatch):
        from types import SimpleNamespace

        import app.voice.service as voice_service_mod
        from app.core.modes import RobotMode
        from app.main import RobotRuntime

        started: list = []

        class _Recorder:
            def __init__(self, orchestrator, **kwargs):
                started.append(orchestrator)

            def start(self):
                return self

        monkeypatch.setattr(voice_service_mod, "VoiceService", _Recorder)
        monkeypatch.setattr("app.voice.hardware.build_voice_orchestrator",
                            lambda config: (object(), {"mic": "real", "speaker": "real",
                                                       "stt": "real", "tts": "real"}))
        runtime = SimpleNamespace(
            mode=RobotMode(mode),
            voice_stages={},
            voice_service=None,
            config=SimpleNamespace(voice=SimpleNamespace(enabled=True, timeout_s=5.0)),
            status_set_voice=lambda *a, **kw: None,
            status_set_transcript=lambda *a, **kw: None,
        )
        RobotRuntime._init_voice(runtime)
        return runtime, started

    def test_simulation_mode_never_opens_the_microphone(self, monkeypatch) -> None:
        runtime, started = self._drive("simulation", monkeypatch)
        assert started == []
        assert runtime.voice_service is None

    def test_dev_mode_never_opens_the_microphone(self, monkeypatch) -> None:
        runtime, started = self._drive("dev", monkeypatch)
        assert started == []
        assert runtime.voice_service is None

    def test_hardware_test_mode_starts_the_listener(self, monkeypatch) -> None:
        runtime, started = self._drive("hardware-test", monkeypatch)
        assert len(started) == 1
        assert runtime.voice_service is not None

    def test_an_announcement_is_spoken_with_nothing_asked(self) -> None:
        # The greeting bug this guards: `reply()` in a quiet room is deleted by
        # `_discard_stale_replies` at the top of the next cycle, so the robot
        # recognised a person, queued the sentence, and never said it.
        fake = _FakeVoice([])  # nobody ever asks a question
        service = VoiceService(fake, reply_timeout_s=0.2, retry_delay_s=0.05).start()
        try:
            service.announce("Hello Kaushal!")
            assert _wait(lambda: fake.spoken == ["Hello Kaushal!"])
            # It is not a request, and it never enters the turn machinery, so it
            # cannot be spoken later as the answer to a different question.
            assert service.pending_requests() == 0
            assert service._events.qsize() == 0
        finally:
            service.stop()

    def test_a_turn_in_progress_defers_the_announcement(self) -> None:
        fake = _FakeVoice([])
        service = VoiceService(fake, reply_timeout_s=0.2, retry_delay_s=0.05)
        service._turn_active.set()
        service.announce("Hello Kaushal!")
        assert fake.spoken == []
        assert service._announcements.qsize() == 1
        service._turn_active.clear()
        service._pump_announcements()  # what the loop does at the top of its pass
        assert fake.spoken == ["Hello Kaushal!"]

    def test_a_stopping_service_speaks_no_announcements(self) -> None:
        fake = _FakeVoice([])
        service = VoiceService(fake, reply_timeout_s=0.2, retry_delay_s=0.05)
        service._stop.set()
        service.announce("Hello Kaushal!")
        assert fake.spoken == []
