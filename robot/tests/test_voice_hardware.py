"""Real ALSA voice backends and the threaded voice service.

The rules these tests protect:
- a stage whose tool or model is absent reports itself missing, and only that
  stage falls back to a mock;
- arecord/aplay arguments are the ones the tools actually accept (a fractional
  `-d` makes arecord exit 1 and reads as a dead microphone);
- the listener never blocks the robot main loop, and never claims audibility.
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

from app.voice import VoiceTimeout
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

    def test_default_picks_the_first_device_only(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.audio.devices import AlsaDevice
        from app.voice import hardware as hw

        monkeypatch.setattr(
            hw, "capture_devices",
            lambda: [AlsaDevice("USB PnP Sound Device", "plughw:3,0"),
                     AlsaDevice("USB2.0 PC CAMERA", "plughw:4,0")],
        )
        assert resolve_mic_device("") == "plughw:3,0"


class TestGatedCapture:
    """The energy-gated microphone: ride the utterance instead of slicing time.

    These tests exist because a fixed 3 s window turned four of five spoken
    questions into fragments on this bench ("the to", "just this"), and no
    matcher can place a fragment. The behaviour that matters is *which* bytes
    are handed to the recogniser: the lead-in before the voice starts, and a
    stop when the voice ends rather than when the clock does.
    """

    CHUNK = 8000  # 0.25 s at 16 kHz, mono, s16le

    @staticmethod
    def _loud() -> bytes:
        # Alternating +/-810 is a square wave: plainly above any silence floor.
        return (b"\x28\x03\xd4\xfc") * (8000 // 4)

    @staticmethod
    def _quiet() -> bytes:
        return b"\x00\x00" * 4000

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
        assert onset == 2
        assert len(parts) == 8  # 2 lead-in + 3 voiced + 3 trailing quiet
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
        assert len(pcm) == 4 * self.CHUNK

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
                         threshold: float = 400.0, timeout: float = 5.0) -> bytes:
            self.gated_kwargs = {"max_s": max_s, "silence_s": silence_s,
                                 "threshold": threshold, "timeout": timeout}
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
                                    "threshold": 350.0, "timeout": 8.0}
        assert mic.blind_calls == 0

    def test_the_blind_window_is_still_used_when_gating_is_off(self) -> None:
        mic = self._Mic()
        orch = self._orchestrator(mic)
        assert orch.listen_once() == "what can you do"
        assert mic.gated_kwargs is None
        assert mic.blind_calls == 1


class _FakeProc:
    """Stand-in for the aplay Popen: records argv/stdin, reports a fixed rc."""

    rc = 0
    stderr = b""
    stdin_seen: list[bytes] = []
    instances: list[_FakeProc] = []

    def __init__(self, command, **kwargs):
        self.command = list(command)
        self.kwargs = dict(kwargs)
        _FakeProc.instances.append(self)

    def communicate(self, input=None, timeout=None):
        _FakeProc.stdin_seen.append(input if input is not None else b"")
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
        voice = _voice_config().voice
        orchestrator, _ = build_voice_orchestrator(_voice_config())
        assert orchestrator.gate_capture is True
        assert orchestrator.utterance_max_s == voice.mic_max_utterance_s
        assert orchestrator.tail_silence_s == voice.mic_tail_silence_s
        assert orchestrator.silence_rms == voice.mic_silence_rms
        # The gated path spends its budget waiting for a voice, not recording a
        # fixed slice, so the blind mic_duration_s must not size the window.
        assert orchestrator.listen_timeout_s == voice.timeout_s + voice.mic_max_utterance_s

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


def _voice_config():
    from app.config.models import VoiceConfig

    class _Cfg:
        voice = VoiceConfig(enabled=True, stt_engine="vosk", tts_engine="espeak",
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

    def speak(self, text: str) -> None:
        self.spoken.append(text)

    def parse_command(self, text: str):
        return None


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

    def test_no_reply_just_moves_on(self) -> None:
        fake = _FakeVoice(["hello"])
        service = VoiceService(fake, reply_timeout_s=0.2, retry_delay_s=0.05).start()
        try:
            assert _wait(lambda: service.turns == 1)
            assert fake.spoken == []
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

    def test_a_turn_with_no_answer_clears_the_screen_answer(self) -> None:
        seen: list[tuple[str, str]] = []
        fake = _FakeVoice(["huh"])
        service = VoiceService(fake, reply_timeout_s=0.2, retry_delay_s=0.05,
                               on_transcript=lambda kind, text: seen.append(
                                   (kind, text))).start()
        try:
            assert _wait(lambda: len(seen) == 2)
        finally:
            service.stop()
        assert seen == [("heard", "huh"), ("spoken", "")]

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

    def play(self, audio: bytes) -> None:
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

    def speak(self, text: str) -> None:
        super().speak(text)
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


class TestRuntimeVoiceRouting:
    """Voice may only ever ask for a stop or a mission, never a motor value."""

    def _drive(self, transcripts, wake="shresth", submit=None, agent_worker=None,
               answerer=None, aliases=(), motion_ready=True):
        from types import MethodType, SimpleNamespace

        from app.core.commands import CommandResult
        from app.main import RobotRuntime
        from app.voice import CommandParser

        replies: list[str] = []
        issued: list = []

        def default_submit(command=None, **payload):
            issued.append(command)
            return CommandResult(command, ok=True, detail="done")

        service = SimpleNamespace(
            voice=SimpleNamespace(parse_command=CommandParser.parse),
            drain_requests=lambda: list(transcripts),
            reply=replies.append,
            reply_fragment=lambda text: None,
            cancel_speaking=lambda: None,
            expect_slow_reply=lambda seconds: replies.append(f"<slow {seconds}>"),
        )
        config = SimpleNamespace(
            voice=SimpleNamespace(wake_word=wake, wake_aliases=aliases),
            llm=SimpleNamespace(agent_turn_timeout_s=90.0),
            motion_ready=motion_ready,
        )
        runtime = SimpleNamespace(
            voice_service=service, submit=submit or default_submit, config=config,
            agent_worker=agent_worker,
            # Deterministic spoken Q&A is not under test here. None is the state
            # of a runtime that has not started: it claims no utterance, so the
            # planner path below is the one being exercised.
            answerer=answerer,
        )
        # The real method, not a stub: the agent hand-off is behaviour under test.
        runtime._request_agent = MethodType(RobotRuntime._request_agent, runtime)
        runtime._agent_sentence = MethodType(RobotRuntime._agent_sentence, runtime)
        runtime._answer_voice_request = MethodType(
            RobotRuntime._answer_voice_request, runtime)
        runtime._wake_words = MethodType(RobotRuntime._wake_words, runtime)
        RobotRuntime._handle_voice_requests(runtime)
        return issued, replies

    def test_stop_words_route_to_stop_and_everything_else_to_mission(self) -> None:
        from app.core.commands import CommandKind

        issued, replies = self._drive(["stop that", "shresth go to the kitchen"])
        assert [c.kind for c in issued] == [CommandKind.STOP, CommandKind.MISSION]
        assert replies == ["done", "done"]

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
        assert replies == ["My battery sensor has no reading right now."]

    def test_an_unlisted_mishearing_still_stays_silent(self) -> None:
        issued, replies = self._drive(["hello smashy over there"],
                                      aliases=("i'm smash",))
        assert issued == []
        assert replies == []

    def test_room_noise_without_the_wake_word_reaches_no_command_chain(self) -> None:
        # Vosk happily turns a conversation into sentences. Those sentences must
        # not become missions.
        issued, replies = self._drive(
            ["as soon as they were going nowhere", "the space time ago"]
        )
        assert issued == []
        assert replies == []

    def test_stop_needs_no_wake_word_because_halting_is_always_safe(self) -> None:
        from app.core.commands import CommandKind

        issued, _ = self._drive(["somebody stop that"])
        assert [c.kind for c in issued] == [CommandKind.STOP]

    def test_wake_word_only_utterance_is_not_a_mission(self) -> None:
        issued, _ = self._drive(["shresth"])
        assert issued == []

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
        assert replies == ["I cannot do that. mission refused: unknown"]

    def test_a_motion_refusal_is_spoken_and_never_handed_to_the_model(self) -> None:
        # The voice path for a robot with no drive system. `motion_refused` is
        # set by the command guard in `submit()`, not by a keyword match, so this
        # holds even for a movement request phrased in words the answerer's
        # regex has never seen. The model is not asked: an assistant that
        # answers "sure, heading to the dock" has just lied to the operator.
        from app.ai.answer import MOTION_DISABLED_SPEECH
        from app.core.commands import CommandKind, CommandResult

        asked: list[str] = []

        class _Worker:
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

        class _Worker:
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

        class _Refusing:
            last_refusal = "memory low (120 MB free)"

            def request(self, text: str, on_sentence=None) -> bool:
                return False

        def submit(command=None, **payload):
            assert command.kind is CommandKind.MISSION
            return CommandResult(command, ok=False, detail="mission refused: unknown")

        _, replies = self._drive(["shresth go to the kitchen"], submit=submit,
                                 agent_worker=_Refusing())
        assert replies == ["I cannot do that. mission refused: unknown"]

    def test_a_refused_question_is_answered_with_the_real_reason(self) -> None:
        # Demo mode has no wake word, so the branch that keeps room chatter quiet
        # is off. A question the worker will not take must still be answered -
        # silence is what reads as a broken robot - and the reason spoken is the
        # assistant's own, never dressed up as a hardware fault.
        class _Refusing:
            last_refusal = "memory low (120 MB free)"

            def request(self, text: str, on_sentence=None) -> bool:
                return False

        issued, replies = self._drive(["what is this"], wake="",
                                      agent_worker=_Refusing(), motion_ready=False)
        assert issued == []
        assert len(replies) == 1
        assert "memory low (120 MB free)" in replies[0]

    def test_a_refused_non_question_stays_quiet(self) -> None:
        class _Refusing:
            last_refusal = "agent queue full"

            def request(self, text: str, on_sentence=None) -> bool:
                return False

        _, replies = self._drive(["the cat sat down"], wake="",
                                 agent_worker=_Refusing(), motion_ready=False)
        assert replies == []

    def test_a_working_mission_never_reaches_the_agent(self) -> None:
        class _Worker:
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
        assert replies == ["I am not ready to move right now. My wheels have not "
                           "passed their bench check, so I will stay where I am."]

    def test_an_unrecognised_utterance_gets_a_spoken_fallback_not_a_refusal(
        self,
    ) -> None:
        # A misheard instruction must not be silently dropped: the robot says it
        # did not follow, and points at what it can do. It still never reaches
        # the command chain.
        issued, replies = self._drive(["shresth wiggle the antenna"],
                                      motion_ready=False)
        assert issued == []
        assert replies == ["I did not understand that. Ask me about my health "
                           "or what I can do."]

    def test_an_open_wake_gate_does_not_chatter_at_the_room(self) -> None:
        # Demo mode opens the gate, so an unrecognised sentence is as likely to
        # be someone else's conversation as a request. It is logged, not answered.
        issued, replies = self._drive(["they were going to the shop"],
                                      wake="", motion_ready=False)
        assert issued == []
        assert replies == []

    def test_a_not_ready_robot_lets_the_model_take_an_unanswered_turn(self) -> None:
        asked: list[str] = []

        class _Worker:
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
        assert replies == ["done"]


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
