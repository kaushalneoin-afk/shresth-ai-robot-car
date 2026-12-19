"""The last filter between "the decoder printed something" and "the robot speaks".

These cases are the bench defect written down. On 2026-11-01 the capture device
resolved to the webcam's microphone, whose noise floor sat above the energy gate,
so every turn ran the whole 6.0 s window, Vosk returned "the", and the robot
answered it out loud: 102 turns, one every eight seconds. Nothing in the pipeline
between the transcript and the speaker could stop that, because there was nothing
there. This module is the thing that is there now, and it is pure so a dev host
with no microphone can prove it.
"""
from __future__ import annotations

import pytest

from app.core.commands import CommandKind
from app.voice import (
    CONFIRM_ANSWERS,
    MockMicrophone,
    MockSpeaker,
    MockSpeechToText,
    MockTextToSpeech,
    VoiceCommand,
    VoiceOrchestrator,
    VoiceRecognitionError,
    VoiceTimeout,
)
from app.voice.transcript import noise_reason


class TestNoiseReason:
    @pytest.mark.parametrize("text", [
        "the", "a", "i", "you", "it",           # measured fallbacks, single stop words
        "the the", "so so",                     # one sound for the whole window
        "thank you", "thanks for watching",     # decoder's nothing-to-say answer
        "and the to",                           # stop words only
        "", "   ", "...",                       # no words at all
        "hmm", "ah", "um",                      # breath, transcribed
    ])
    def test_noise_is_refused_by_name(self, text: str) -> None:
        assert noise_reason(text) != ""

    @pytest.mark.parametrize("text", [
        "what is your battery",
        "forward",
        "stop",
        "shresth what object is in front of you",
        "hello",          # not a stop word, four letters: a real address attempt
        "hi", "hey", "hello everyone", "good morning",   # greetings the operator says
        "namaste", "namaskar", "hello hello hello",      # Vosk repeats a greeting
        "how", "why", "who",   # three-letter interrogatives are whole questions
        "patrol the room",
        "stress rest area",
        "dart", "dark", "dot", "art", "go", "stop", "ruk", "roko", "drive", "autodrive",
        "tom", "top", "cart", "start", "tar", "step", "stock",
        "petrol", "patrol", "petro", "pet", "pedro", "patrolling", "petrolling",
        "bedroom", "badroom", "but rule", "by clothes", "start petroling", "start patrolling",
        "goal", "that goal", "by goalie and", "by goalie", "chalo",
        "find bottle", "find box", "go to the door",
    ])
    def test_speech_is_never_refused(self, text: str) -> None:
        assert noise_reason(text) == ""

    def test_the_rejection_says_which_rule_fired(self) -> None:
        assert noise_reason("the") == "recogniser fallback"
        # A listed fallback wins over the repeat rule: the point of the reason is
        # that a bench can trace it back to a measured transcript, not that it is
        # the most specific description.
        assert noise_reason("the the") == "recogniser fallback"
        assert noise_reason("bottle bottle") == "repeated token"
        assert noise_reason("and the to") == "stop words only"
        assert noise_reason("") == "no words"
        assert noise_reason("eh") == "single stop word"

    def test_one_word_is_a_complete_command_not_a_repeat(self) -> None:
        """"forward" is one token repeated once. The most common real utterance.

        The first draft of the repeat rule threw every single-word transcript away,
        which would have silently deafened the robot to every spoken move.
        """
        assert noise_reason("forward") == ""
        assert noise_reason("backward") == ""
        assert noise_reason("left") == ""
        assert noise_reason("patrol") == ""

    def test_the_measured_noise_of_one_afternoon_is_all_refused(self) -> None:
        """Replays `journalctl` rather than an idea of what noise looks like.

        Counted on the live service 2026-11-01 over 90 minutes: 36 turns, of which
        33 were these strings. Every one of them must be refused, and the two that
        are not ("hello", and any addressed question) are the ones a person said.
        """
        heard = ["this"] * 22 + ["the"] * 10 + ["this this", "ah", "so"]
        assert all(noise_reason(text) for text in heard)
        assert noise_reason("hello") == "", "a greeting is an attempt to address it"
        # Operator decision 2026-11-23: the old audit counted "hi" as noise because
        # a mis-gated webcam mic printed it from room tone. With the room-derived
        # gate and the echo guard a greeting that reaches here is a person, and it
        # must be answered instead of ignored.
        assert noise_reason("hi") == ""

    def test_a_question_word_is_not_a_stop_word(self) -> None:
        """Interrogatives must survive: eating "what" silences the robot for good."""
        assert noise_reason("what") == ""

    def test_confirmation_answers_are_admitted_by_the_caller(self) -> None:
        """A one-word reply to a yes/no prompt is not noise.

        Without `allow` the shortest-word rule would throw away exactly the
        transcript the confirmation flow asked for, and an unanswered
        confirmation would read as silence.
        """
        assert noise_reason("no") != ""
        assert noise_reason("no", allow=CONFIRM_ANSWERS) == ""
        assert noise_reason("yes", allow=CONFIRM_ANSWERS) == ""

    def test_allow_does_not_become_a_way_to_say_anything(self) -> None:
        assert noise_reason("the the", allow=CONFIRM_ANSWERS) != ""


def _orchestrator(transcript: str, **kwargs) -> VoiceOrchestrator:
    return VoiceOrchestrator(
        mic=MockMicrophone(audio_data=b"\x00\x00" * 8000),
        speaker=MockSpeaker(),
        stt=MockSpeechToText(transcript=transcript),
        tts=MockTextToSpeech(),
        gate_capture=kwargs.pop("gate_capture", False),
        **kwargs,
    )


class TestOrchestratorRefusal:
    def test_a_noise_transcript_never_becomes_a_turn(self) -> None:
        orch = _orchestrator("the")
        with pytest.raises(VoiceRecognitionError):
            orch.listen_once()
        assert orch.noise_dropped == 1
        assert orch.last_noise.startswith("the ")
        # The quiet-room case: `_last_listen_time` is how the status screen knows
        # the microphone produced a turn. Noise is not a turn.
        assert orch._last_listen_time == 0.0

    def test_a_real_transcript_still_comes_through(self) -> None:
        orch = _orchestrator("what is your battery")
        assert orch.listen_once() == "what is your battery"
        assert orch.noise_dropped == 0

    def test_the_gate_can_be_turned_off(self) -> None:
        """The config switch has to be real, or the honest fallback is unreachable."""
        orch = _orchestrator("the", transcript_gate=False)
        assert orch.listen_once() == "the"

    def test_the_confirmation_flow_hears_a_bare_no(self) -> None:
        orch = _orchestrator("no")
        answer = orch.confirm_dangerous(VoiceCommand(kind=CommandKind.STOP,
                                                     text="drive", original="drive",
                                                     dangerous=True))
        assert answer.confirmed is False
        assert answer.text == "no"
        assert orch.noise_dropped == 0, "an answer the robot asked for is not noise"

    def test_a_gated_capture_passes_its_reason_up(self) -> None:
        """The microphone's verdict becomes the exception text, not a silent guess."""

        class _QuietMic:
            simulated = False
            last_gate = {"reason": "too brief to be speech", "voiced_s": 0.25,
                         "seconds": 1.0, "threshold": 1200.0}

            def is_available(self) -> bool:
                return True

            def record(self, duration: float | None = None,
                       timeout: float = 5.0) -> bytes:
                return b""

            def record_gated(self, **kwargs) -> bytes:
                return b""

        orch = VoiceOrchestrator(mic=_QuietMic(), speaker=MockSpeaker(),
                                 stt=MockSpeechToText(transcript="the"),
                                 tts=MockTextToSpeech(), gate_capture=True)
        with pytest.raises(VoiceTimeout) as raised:
            orch.listen_once()
        assert "too brief to be speech" in str(raised.value)


class _GatedMic:
    """A microphone that streams the room and reports its own verdict."""

    simulated = False

    def __init__(self, reason: str, speak_after: int = 0) -> None:
        self.reason = reason
        self.speak_after = speak_after
        self.calls = 0
        self.last_gate: dict[str, object] = {}

    def is_available(self) -> bool:
        return True

    def record(self, duration: float | None = None, timeout: float = 5.0) -> bytes:
        return b""

    def record_gated(self, **kwargs) -> bytes:
        self.calls += 1
        spoke = self.speak_after and self.calls > self.speak_after
        self.last_gate = {"reason": "" if spoke else self.reason,
                          "voiced_s": 1.0 if spoke else 0.0,
                          "seconds": 1.0 if spoke else 0.0,
                          "threshold": kwargs.get("threshold", 0.0)}
        return b"\x00\x00" * 8000 if spoke else b""


def _gated(reason: str, **kwargs) -> tuple[VoiceOrchestrator, _GatedMic]:
    mic = _GatedMic(reason, speak_after=kwargs.pop("speak_after", 0))
    return VoiceOrchestrator(mic=mic, speaker=MockSpeaker(),
                             stt=MockSpeechToText(transcript="what is your battery"),
                             tts=MockTextToSpeech(), gate_capture=True,
                             noise_floor={"p50": 144.0, "p95": 162.0}, **kwargs), mic


class TestDeafnessIsNotSilence:
    """A gate above what the microphone can produce must not look like a quiet room.

    Measured 2026-11-01: the pinned PnP microphone read an empty room at p95 162
    and peaked at 180 with a question played on the speaker at full card volume,
    while the inherited bar was 1200. Every window came back "quiet room" - the
    same reason a house with nobody in it produces - so a robot that cannot hear
    was reporting that nobody was talking.
    """

    def test_a_quiet_window_builds_the_streak(self) -> None:
        orch, mic = _gated("quiet room")
        for _ in range(3):
            with pytest.raises(VoiceTimeout):
                orch.listen_once()
        assert orch.quiet_streak == 3
        assert mic.calls == 3

    def test_a_bar_above_the_microphone_says_so(self, caplog) -> None:
        import logging

        orch, _ = _gated("quiet room", silence_rms=1200.0, deaf_after_windows=3)
        with caplog.at_level(logging.WARNING, logger="robot.voice"):
            for _ in range(3):
                with pytest.raises(VoiceTimeout):
                    orch.listen_once()
        warned = [r for r in caplog.records if "heard nothing for" in r.getMessage()]
        assert len(warned) == 1, "a bench needs the fact once, not every window"
        message = warned[0].getMessage()
        assert "gate=1200" in message
        assert "p95 162" in message, "the bar and the room must appear together"
        assert "mic_silence_rms" in message, "and the knob to turn has to be named"

    def test_an_event_is_not_deafness(self, caplog) -> None:
        """"too brief to be speech" means the microphone is hearing the room.

        Counting those as quiet would cry deaf in a house where someone keeps
        clearing their throat, and the real deafness would hide behind it.
        """
        import logging

        orch, _ = _gated("too brief to be speech", deaf_after_windows=3)
        with caplog.at_level(logging.WARNING, logger="robot.voice"):
            for _ in range(10):
                with pytest.raises(VoiceTimeout):
                    orch.listen_once()
        assert orch.quiet_streak == 0
        assert not [r for r in caplog.records if "heard nothing for" in r.getMessage()]

    def test_a_real_capture_clears_the_streak(self) -> None:
        orch, _ = _gated("quiet room", speak_after=4, deaf_after_windows=3)
        for _ in range(4):
            with pytest.raises(VoiceTimeout):
                orch.listen_once()
        assert orch.listen_once() == "what is your battery"
        assert orch.quiet_streak == 0

    def test_the_streak_is_readable_without_the_journal(self) -> None:
        from app.voice.service import VoiceService

        orch, _ = _gated("quiet room", deaf_after_windows=99)
        for _ in range(5):
            with pytest.raises(VoiceTimeout):
                orch.listen_once()
        service = VoiceService(orch)
        assert service.status()["quiet_streak"] == 5


class TestAddressingIsVisible:
    """The wake gate has to report its own state, because an open one looks fine.

    Measured 2026-11-01: the live board ran with `wake_word: ""`. An empty list
    skips the only addressing check in `app/main.py`, so every transcript the
    microphone produced - "the", "this" - was answered out loud, and nothing in
    the journal said the gate was wide open. A configuration that silences or
    unleashes the robot has to be readable at boot.
    """

    class _RealPerception:
        has_real_perception = True
        value = "hardware-test"

    def _runtime(self, tmp_path, monkeypatch, wake_word, aliases, forms=()):
        import app.voice.hardware as hw_module
        import app.voice.service as service_module
        from app.config.environment import EnvironmentConfig
        from app.core.modes import RobotMode
        from app.main import RobotRuntime

        orchestrator = _orchestrator("forward")
        monkeypatch.setattr(
            hw_module, "build_voice_orchestrator",
            lambda config: (orchestrator, {"mic": "real", "speaker": "real",
                                           "stt": "real", "tts": "real"}))

        class _Service:
            def __init__(self, voice, **kwargs) -> None:
                self.voice = voice

            def start(self):
                return self

            def stop(self) -> None:
                pass

        monkeypatch.setattr(service_module, "VoiceService", _Service)
        runtime = RobotRuntime(env=EnvironmentConfig(state_dir=tmp_path / "state"),
                               mode=RobotMode.SIMULATION)
        runtime.mode = self._RealPerception()
        runtime.config.voice.wake_word = wake_word
        runtime.config.voice.wake_aliases = list(aliases)
        runtime.config.voice.wake_forms = list(forms)
        return runtime

    def test_an_open_gate_warns_instead_of_looking_fine(self, tmp_path, monkeypatch,
                                                        caplog) -> None:
        import logging

        runtime = self._runtime(tmp_path, monkeypatch, "", [])
        with caplog.at_level(logging.WARNING, logger="robot.main"):
            runtime._init_voice()
        assert "addressing is OPEN" in caplog.text

    def test_a_closed_gate_names_the_words_it_will_accept(self, tmp_path, monkeypatch,
                                                           caplog) -> None:
        import logging

        runtime = self._runtime(tmp_path, monkeypatch, "shresth", ["shred"], ["stress"])
        with caplog.at_level(logging.INFO, logger="robot.main"):
            runtime._init_voice()
        assert "wake ['shresth', 'shred']" in caplog.text
        assert "first-word forms ['stress']" in caplog.text
        assert "addressing is OPEN" not in caplog.text
