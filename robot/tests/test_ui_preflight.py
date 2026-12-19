"""Pre-flight verdicts: unknown is never ok, simulated is always labelled.

These rules are what stop the boot screen from lying to the operator, so they
are tested directly rather than through the renderer.
"""

from __future__ import annotations

import pytest

from app.ui.preflight import (
    DEGRADED,
    DISABLED,
    FAIL,
    OK,
    SIMULATED,
    UNKNOWN,
    PreflightFacts,
    describe_flag_names,
    evaluate,
    worst_status,
)


def _real_ready_facts() -> PreflightFacts:
    return PreflightFacts(
        mode="hardware-test",
        simulated_backends=False,
        state_writable=True,
        esp32_ping_ok=True,
        esp32_heartbeat_ok=True,
        esp32_flags=0x80,
        esp32_flag_names=["POWERED_ON"],
        esp32_uptime_ms=12_000,
        esp32_port="/dev/ttyACM0",
        sonar={"front_left": 60.0, "front_center": 70.0, "front_right": 65.0,
               "rear": 40.0},
        battery_mv=7_800,
        battery_health="ok",
        battery_protection_enabled=True,
        camera_devices=["video0"],
        camera_frame_ok=True,
        camera_frame_source="real",
        detector_enabled=True,
        detector_configured=True,
        detector_loaded=True,
        mic_devices=["USB PnP Sound Device"],
        speaker_devices=["bcm2835 Headphones"],
        mic_capture_ok=True,
        llm_enabled=True,
        llm_model="qwen2.5vl:3b",
        ollama_reachable=True,
        ollama_version="0.9.4",
        robot_state="ready",
        gate_state="ARMED",
        estop_latched=False,
        watchdog_armed=True,
        # Both autonomy switches read, and read as off - the state this robot is
        # actually in. Unread (None) would score UNKNOWN and drag the banner.
        navigation_enabled=False,
        route_loaded=False,
        route_configured=False,
    )


class TestUnknownIsNeverOk:
    def test_every_component_starts_unknown(self) -> None:
        results = evaluate(PreflightFacts())
        assert all(r.status in (UNKNOWN, FAIL, DISABLED) for r in results.values())
        assert results["ESP32"].status == UNKNOWN
        assert results["Sensors"].status == UNKNOWN
        assert results["Cameras"].status == FAIL  # no device at all
        assert results["Safety"].status == UNKNOWN

    def test_blind_sonar_flank_is_degraded_not_ok(self) -> None:
        facts = _real_ready_facts()
        facts.sonar = {"front_left": None, "front_center": 55.0,
                       "front_right": 60.0, "rear": 30.0}
        results = evaluate(facts)
        assert results["Sensors"].status == DEGRADED
        assert "front_left" in results["Sensors"].detail

    def test_all_sonar_dead_is_fail(self) -> None:
        facts = _real_ready_facts()
        facts.sonar = {"front_left": None, "front_center": None,
                       "front_right": None, "rear": None}
        assert evaluate(facts)["Sensors"].status == FAIL

    def test_scan_exception_is_fail_with_reason(self) -> None:
        facts = _real_ready_facts()
        facts.sonar = {}
        facts.sonar_error = "LinkError: no SONAR_RESP"
        result = evaluate(facts)["Sensors"]
        assert result.status == FAIL
        assert "LinkError" in result.detail

    def test_camera_without_frame_verification_is_unknown(self) -> None:
        facts = _real_ready_facts()
        facts.camera_frame_ok = None
        assert evaluate(facts)["Cameras"].status == UNKNOWN

    def test_simulated_camera_backend_is_labelled_not_a_hardware_pass(self) -> None:
        facts = _real_ready_facts()
        facts.simulated_backends = True
        facts.camera_devices = []  # a sim backend has no /dev/video node
        facts.camera_frame_ok = True
        facts.camera_frame_source = "simulated"
        result = evaluate(facts)["Cameras"]
        assert result.status == SIMULATED
        assert "sim" in result.detail

    def test_simulated_backend_without_pixels_is_not_called_a_frame(self) -> None:
        # MockCamera returns a labelled dict with data=None. Saying "simulated
        # frame" would overstate it; the row must still not claim a capture.
        facts = _real_ready_facts()
        facts.simulated_backends = True
        facts.camera_devices = []
        facts.camera_frame_ok = None
        facts.camera_frame_source = "simulated"
        result = evaluate(facts)["Cameras"]
        assert result.status == SIMULATED
        assert result.detail == "simulated backend, no pixels captured"

    def test_real_mode_frame_of_unverified_source_is_never_ok(self) -> None:
        # The hardware backend must name its source. An unlabelled frame in
        # hardware-test mode is a blind spot, not a pass.
        facts = _real_ready_facts()
        facts.camera_frame_source = ""
        result = evaluate(facts)["Cameras"]
        assert result.status == UNKNOWN
        assert "unverified" in result.detail

    def test_simulated_frame_in_hardware_mode_is_not_a_pass(self) -> None:
        # The trap this closes: mode says hardware, sensor is dead, the backend
        # quietly synthesises pixels. The frame's own source wins over the mode.
        facts = _real_ready_facts()
        facts.camera_frame_source = "simulated"
        facts.camera_devices = ["video0"]
        result = evaluate(facts)["Cameras"]
        assert result.status == SIMULATED
        assert "no real capture" in result.detail

    def test_camera_that_throws_reports_the_reason(self) -> None:
        facts = _real_ready_facts()
        facts.camera_frame_ok = False
        facts.camera_error = "RuntimeError: no frame from /dev/video0"
        result = evaluate(facts)["Cameras"]
        assert result.status == FAIL
        assert "/dev/video0" in result.detail

    def test_audio_with_capture_but_no_output_is_degraded(self) -> None:
        facts = _real_ready_facts()
        facts.speaker_devices = []
        assert evaluate(facts)["Audio"].status == DEGRADED

    def test_mic_present_but_never_captured_is_unknown(self) -> None:
        facts = _real_ready_facts()
        facts.mic_capture_ok = None
        assert evaluate(facts)["Audio"].status == UNKNOWN


class TestSimulatedLabelling:
    def test_simulated_backends_never_report_a_bare_ok(self) -> None:
        facts = _real_ready_facts()
        facts.simulated_backends = True
        results = evaluate(facts)
        assert results["Sensors"].status == SIMULATED
        assert results["Sensors"].simulated is True
        assert results["ESP32"].status == SIMULATED

    def test_simulated_banner_is_visible_in_the_detail_text(self) -> None:
        facts = _real_ready_facts()
        facts.simulated_backends = True
        assert "sim" in evaluate(facts)["Sensors"].detail


class TestSafetyAndAiVerdicts:
    def test_real_all_green_facts_pass_every_component(self) -> None:
        results = evaluate(_real_ready_facts())
        # Drive reads DISABLED, not OK: autonomy is a switch the operator owns,
        # and a robot with every real subsystem healthy but autonomy off has
        # nothing wrong with it. Same rule as the AI row below.
        assert {name: r.status for name, r in results.items()} == {
            "ESP32": OK, "Sensors": OK, "Drive": DISABLED, "Cameras": OK,
            "Vision": OK, "Audio": OK, "AI System": OK, "Safety": OK,
        }

    def test_unloaded_detector_is_unknown_not_ok(self) -> None:
        facts = _real_ready_facts()
        facts.detector_loaded = False
        assert evaluate(facts)["Vision"].status == UNKNOWN

    def test_detector_load_failure_is_a_fault_with_the_reason(self) -> None:
        facts = _real_ready_facts()
        facts.detector_error = "onnxruntime is not installed"
        result = evaluate(facts)["Vision"]
        assert result.status == FAIL
        assert "onnxruntime" in result.detail

    def test_missing_detector_model_is_disabled_not_a_fault(self) -> None:
        # A robot that answers visual questions through the slow vision model
        # has a working camera, not a broken one. AGENTS.md rule: never dress an
        # absent tool up as a hardware fault.
        facts = _real_ready_facts()
        facts.detector_configured = False
        facts.detector_loaded = False
        result = evaluate(facts)["Vision"]
        assert result.status == DISABLED
        assert worst_status({"Vision": result}) != FAIL

    def test_sonar_fault_flag_degrades_safety(self) -> None:
        facts = _real_ready_facts()
        facts.esp32_flag_names = ["POWERED_ON", "SONAR_FAULT"]
        result = evaluate(facts)["Safety"]
        assert result.status == DEGRADED
        assert "motors held" in result.detail

    def test_latched_estop_fails_safety(self) -> None:
        facts = _real_ready_facts()
        facts.estop_latched = True
        assert evaluate(facts)["Safety"].status == FAIL

    def test_disarmed_watchdog_fails_safety(self) -> None:
        facts = _real_ready_facts()
        facts.watchdog_armed = False
        assert evaluate(facts)["Safety"].status == FAIL

    def test_bypassed_battery_protection_is_shown(self) -> None:
        facts = _real_ready_facts()
        facts.battery_protection_enabled = False
        result = evaluate(facts)["Safety"]
        assert "BYPASSED" in result.detail

    def test_disabled_llm_reports_disabled_not_fail(self) -> None:
        facts = _real_ready_facts()
        facts.llm_enabled = False
        assert evaluate(facts)["AI System"].status == DISABLED

    def test_unreachable_ollama_is_a_software_failure(self) -> None:
        facts = _real_ready_facts()
        facts.ollama_reachable = False
        result = evaluate(facts)["AI System"]
        assert result.status == FAIL
        assert "hardware unaffected" in result.detail

    def test_esp32_without_pong_fails(self) -> None:
        facts = _real_ready_facts()
        facts.esp32_ping_ok = False
        assert evaluate(facts)["ESP32"].status == FAIL


class TestOverall:
    def test_worst_status_drives_the_banner(self) -> None:
        facts = _real_ready_facts()
        facts.sonar = {"front_left": None, "front_center": 10.0,
                       "front_right": 10.0, "rear": 10.0}
        assert worst_status(evaluate(facts)) in (DEGRADED,)

    def test_worst_status_of_empty_results_is_unknown(self) -> None:
        assert worst_status({}) == UNKNOWN

    def test_a_disabled_ai_is_not_a_preflight_fault(self) -> None:
        # Measured on the bench: with every real subsystem OK the banner read
        # "Pre-flight: disabled", because the advisory AI row tied with Safety
        # on severity and came first in the component order. A model being
        # switched off is a configuration choice, not hardware status.
        facts = _real_ready_facts()
        facts.llm_enabled = False
        results = evaluate(facts)
        assert results["AI System"].status == DISABLED
        assert worst_status(results) == OK

    def test_a_real_fault_still_outranks_a_disabled_ai(self) -> None:
        facts = _real_ready_facts()
        facts.llm_enabled = False
        facts.battery_protection_enabled = False
        results = evaluate(facts)
        assert results["Safety"].status == DEGRADED
        assert worst_status(results) == DEGRADED

    @pytest.mark.parametrize("flags,expected", [
        (0x00, []),
        (0x08, ["SONAR_FAULT"]),
        (0x81, ["ESTOP_LATCHED", "POWERED_ON"]),
        (None, []),
    ])
    def test_flag_decoding(self, flags: int | None, expected: list[str]) -> None:
        assert describe_flag_names(flags) == expected


class TestVisionOnlyFacts:
    """Vision-only mode: the drive system is absent, and the screen must say so.

    The failure mode these tests pin is the opposite of a false green: an absent
    ESP32 must not be reported as a dead one (a hardware fault the operator
    would go hunting for), and it must not be reported as ready either.
    """

    def _facts(self) -> PreflightFacts:
        facts = _real_ready_facts()
        facts.mode = "vision-only"
        facts.motion_available = False
        # No link was opened, so nothing was ever probed or armed.
        facts.esp32_ping_ok = False
        facts.esp32_heartbeat_ok = False
        facts.esp32_flags = None
        facts.esp32_flag_names = []
        facts.esp32_uptime_ms = None
        facts.esp32_port = ""
        facts.sonar = {}
        facts.watchdog_armed = False
        facts.gate_state = "disarmed"
        facts.battery_mv = None
        facts.battery_health = "unknown"
        return facts

    def test_absent_esp32_is_disabled_not_a_link_failure(self) -> None:
        result = evaluate(self._facts())["ESP32"]
        assert result.status == DISABLED
        assert "vision-only" in result.detail
        assert result.evidence["absent"] is True

    def test_absent_sonar_is_disabled_not_a_blind_flank(self) -> None:
        result = evaluate(self._facts())["Sensors"]
        assert result.status == DISABLED
        assert "no distance readings" in result.detail

    def test_safety_reports_no_subject_for_the_watchdog(self) -> None:
        result = evaluate(self._facts())["Safety"]
        assert result.status == DISABLED
        assert "no drive system" in result.detail

    def test_camera_and_audio_still_read_real(self) -> None:
        results = evaluate(self._facts())
        assert results["Cameras"].status == OK
        assert results["Audio"].status == OK
        assert results["Vision"].status == OK

    def test_latched_estop_still_outranks_vision_only(self) -> None:
        facts = self._facts()
        facts.estop_latched = True
        assert evaluate(facts)["Safety"].status == FAIL

    def test_unwritable_state_still_fails_vision_only(self) -> None:
        facts = self._facts()
        facts.state_writable = False
        assert evaluate(facts)["Safety"].status == FAIL
