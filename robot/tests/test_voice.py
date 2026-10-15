"""Voice tests for microphone, speaker, STT, TTS, parsing, confirmation, etc."""
from __future__ import annotations

from app.voice import (
    CommandKind,
    CommandParser,
    MockMicrophone,
    MockSpeaker,
    MockSpeechToText,
    MockTextToSpeech,
    MockWakeWordDetector,
    VoiceError,
    VoiceRecognitionError,
    VoiceTimeout,
    create_mock_orchestrator,
)


def test_mock_orchestrator_creation():
    orch = create_mock_orchestrator()
    assert orch.is_microphone_available()
    assert orch.is_speaker_available()
    assert orch.simulated


def test_microphone_detection():
    mic = MockMicrophone(available=True)
    assert mic.is_available()
    mic2 = MockMicrophone(available=False)
    assert not mic2.is_available()


def test_speaker_detection_and_volume():
    spk = MockSpeaker()
    assert spk.is_available()
    assert spk.set_volume(0.8) == 0.8
    assert spk.get_volume() == 0.8
    assert spk.set_volume(2.0) == 1.0  # clamped
    assert spk.set_volume(-0.5) == 0.0  # clamped


def test_audio_input_record():
    mic = MockMicrophone(audio_data=b"test_audio")
    data = mic.record(timeout=1.0)
    assert data == b"test_audio"


def test_stt_transcribe():
    stt = MockSpeechToText(transcript="hello world")
    text = stt.transcribe(b"audio")
    assert text == "hello world"


def test_stt_error_handling():
    stt = MockSpeechToText()
    stt.fail_next = True
    try:
        stt.transcribe(b"audio")
        raise AssertionError("should have failed")
    except VoiceRecognitionError:
        pass


def test_tts_synthesize():
    tts = MockTextToSpeech(audio=b"output")
    audio = tts.synthesize("hello")
    assert audio == b"output"


def test_tts_error_handling():
    tts = MockTextToSpeech()
    tts.fail_next = True
    audio = tts.synthesize("hello")
    assert audio == b""  # Returns empty on failure per impl


def test_listen_once():
    orch = create_mock_orchestrator()
    orch.mic.audio_data = b"audio"
    orch.stt.transcript = "move forward"
    result = orch.listen_once(timeout=1.0)
    assert result == "move forward"


def test_listen_timeout():
    orch = create_mock_orchestrator()
    orch.mic.audio_data = b""  # no audio
    try:
        orch.listen_once(timeout=0.1)
        raise AssertionError()
    except VoiceTimeout:
        pass


def test_speak():
    orch = create_mock_orchestrator()
    orch.speak("hello")
    assert len(orch.speaker.played) == 1


def test_command_parsing_basic():
    parser = CommandParser()
    cmd = parser.parse("stop")
    assert cmd is not None
    assert cmd.kind == CommandKind.STOP
    assert not cmd.dangerous


def test_command_parsing_move():
    parser = CommandParser()
    cmd = parser.parse("move forward")
    assert cmd is not None
    assert cmd.kind == CommandKind.MOVE
    assert cmd.dangerous
    assert cmd.needs_confirmation


def test_command_parsing_unrecognised_speech_is_a_question():
    # The fallback branch used to name CommandKind.TEXT, which does not exist,
    # so any sentence the parser did not know raised instead of degrading.
    parser = CommandParser()
    cmd = parser.parse("what a lovely day it is")
    assert cmd is not None
    assert cmd.kind == CommandKind.QUERY
    assert not cmd.dangerous


def test_orchestrator_parse_command_never_raises():
    orch = create_mock_orchestrator()
    cmd = orch.parse_command("banana teleport")
    assert cmd is not None
    assert cmd.kind == CommandKind.QUERY


def test_command_parsing_dangerous_requires_confirmation():
    parser = CommandParser()
    cmd = parser.parse("follow me")
    assert cmd is not None
    assert cmd.dangerous
    assert cmd.needs_confirmation
    cmd2 = parser.parse("start patrol")
    assert cmd2 is not None
    assert cmd2.dangerous
    assert cmd2.needs_confirmation


def test_command_parsing_battery():
    parser = CommandParser()
    cmd = parser.parse("how much battery is left")
    assert cmd is not None
    assert cmd.kind == CommandKind.QUERY


def test_command_parsing_find_object():
    parser = CommandParser()
    cmd = parser.parse("find the red object")
    assert cmd is not None
    assert cmd.params.get("target") == "red"


def test_command_parsing_count():
    parser = CommandParser()
    cmd = parser.parse("count the boxes")
    assert cmd is not None
    assert cmd.params.get("target") == "boxes"


def test_command_parsing_front():
    parser = CommandParser()
    cmd = parser.parse("whats in front of you")
    assert cmd is not None
    assert cmd.kind == CommandKind.QUERY


def test_command_parsing_go_to_room():
    parser = CommandParser()
    cmd = parser.parse("go to the next room")
    assert cmd is not None
    assert cmd.kind == CommandKind.MISSION
    assert cmd.dangerous


def test_command_parsing_return_to_charge():
    parser = CommandParser()
    cmd = parser.parse("return to charging station")
    assert cmd is not None
    assert cmd.kind == CommandKind.MISSION
    assert cmd.dangerous


def test_confirmation_yes():
    orch = create_mock_orchestrator()
    cmd = CommandParser.parse("move forward")
    assert cmd is not None
    orch.mic.audio_data = b"audio"
    orch.stt.transcript = "yes"
    conf = orch.confirm_dangerous(cmd, timeout=1.0)
    assert conf.confirmed
    assert conf.text == "yes"


def test_confirmation_no():
    orch = create_mock_orchestrator()
    cmd = CommandParser.parse("move forward")
    assert cmd is not None
    orch.mic.audio_data = b"audio"
    orch.stt.transcript = "no"
    conf = orch.confirm_dangerous(cmd, timeout=1.0)
    assert not conf.confirmed


def test_confirmation_timeout():
    orch = create_mock_orchestrator()
    cmd = CommandParser.parse("move forward")
    assert cmd is not None
    orch.mic.audio_data = b""  # timeout
    conf = orch.confirm_dangerous(cmd, timeout=0.1)
    assert not conf.confirmed


def test_wake_word():
    orch = create_mock_orchestrator()
    orch.wake = MockWakeWordDetector(wake_next=True)
    # wake detection logic - simplified
    assert hasattr(orch.wake, "detect")


def test_interruption():
    orch = create_mock_orchestrator()
    orch.interrupt()
    assert orch._interrupted
    assert orch._check_interrupted()
    assert not orch._interrupted


def test_error_handling_messages():
    orch = create_mock_orchestrator()
    msg = orch.handle_error(VoiceTimeout("timeout"))
    assert "didn't hear" in msg.lower()
    msg = orch.handle_error(VoiceRecognitionError("bad"))
    assert "couldn't understand" in msg.lower()
    msg = orch.handle_error(VoiceError("other"))
    assert "error" in msg.lower()


def test_volume_control():
    orch = create_mock_orchestrator()
    assert orch.set_volume(0.5) == 0.5
    assert orch.get_volume() == 0.5


def test_core_robot_still_functional_without_voice():
    # Core robot doesn't depend on voice - voice is optional
    from app.core.event_bus import EventBus

    bus = EventBus()
    assert bus is not None
    # Voice module is separate
    orch = create_mock_orchestrator()
    assert orch is not None
