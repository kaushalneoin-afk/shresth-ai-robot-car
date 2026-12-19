"""End-to-end tests through the simulated ESP32 + safety gate + controller."""

from __future__ import annotations

import pytest

from app.communication.link import Esp32LinkClient, LinkError, SimulatedEsp32
from app.config.models import RobotConfig
from app.safety.controller import DeterministicMotionController
from app.safety.gate import SafetyGate
from app.safety.models import LinearAngular, SafetyContext
from app.safety.service import MotorService


def _motor_service() -> tuple[MotorService, SimulatedEsp32]:
    esp32 = SimulatedEsp32(battery_mv=7_800)
    esp32.open()
    link = Esp32LinkClient(esp32, retries=1)
    link.open()
    config = RobotConfig()
    gate = SafetyGate(config)
    gate.arm()
    controller = DeterministicMotionController(config.motion, config.calibration)
    motor = MotorService(controller, gate, link)
    return motor, esp32


class TestMotorServiceChain:
    def test_ping(self) -> None:
        esp32 = SimulatedEsp32()
        esp32.open()
        link = Esp32LinkClient(esp32, retries=1)
        assert link.ping() is True

    def test_approved_motion_reaches_simulated_esp32(self) -> None:
        motor, esp32 = _motor_service()
        ctx = SafetyContext(battery_ok=True, heartbeat_ok=True, front_clearance_cm=100.0)
        decision = motor.request(LinearAngular(linear_mps=0.4), ctx, dt=0.1)
        assert decision.approved
        assert esp32.last_motor is not None
        assert esp32.last_motor[0] == esp32.last_motor[1]  # straight ahead duties equal

    def test_vetoed_motion_commands_full_stop_to_esp32(self) -> None:
        motor, esp32 = _motor_service()
        ctx = SafetyContext(battery_ok=True, heartbeat_ok=True, front_clearance_cm=5.0)
        decision = motor.request(LinearAngular(linear_mps=0.4), ctx, dt=0.1)
        assert decision.rejected
        assert esp32.last_motor == (0, 0, True)  # gate vetoed; link got a hard brake
        assert "obstacle" in decision.reason

    def test_ambiguous_send_resets_controller_and_attempts_brake(self) -> None:
        motor, _esp32 = _motor_service()
        sent = []

        def send(left: int, right: int, brake: bool = False) -> None:
            sent.append((left, right, brake))
            if not brake:
                raise LinkError("ACK lost")

        motor.link.send_motor = send  # type: ignore[method-assign]
        ctx = SafetyContext(battery_ok=True, heartbeat_ok=True, front_clearance_cm=100.0)
        with pytest.raises(LinkError, match="ACK lost"):
            motor.request(LinearAngular(linear_mps=0.4), ctx, dt=0.1)
        assert sent[-1] == (0, 0, True)
        assert motor.controller.last_duties == (0, 0)

    def test_emergency_stop_latches_on_pi_side(self) -> None:
        motor, esp32 = _motor_service()
        motor.emergency_stop("test", "intentional")
        ctx = SafetyContext(battery_ok=True, heartbeat_ok=True, front_clearance_cm=100.0)
        decision = motor.request(LinearAngular(linear_mps=0.4), ctx, dt=0.1)
        assert decision.rejected

    def test_simulated_esp32_rejects_after_estop_frame(self) -> None:
        motor, esp32 = _motor_service()
        motor.emergency_stop("test", "send estop to esp32")
        assert esp32.estop_latched is True

    def test_battery_telemetry_roundtrip(self) -> None:
        _, esp32 = _motor_service()
        # A fresh link client directly to the sim returns simulated voltage.
        link = Esp32LinkClient(esp32, retries=1)
        assert link.read_battery_mv() == 7_800

    def test_sonar_telemetry_roundtrip(self) -> None:
        _, esp32 = _motor_service()
        link = Esp32LinkClient(esp32, retries=1)
        scan = link.read_sonar()
        assert set(scan) == {"front_left", "front_center", "front_right", "rear"}
        assert scan["front_center"] == 34.0

    def test_a_beam_that_never_echoes_reads_as_none_not_zero(self) -> None:
        # Measured on the bench: front_right (trig 18 / echo 5) answers nothing.
        # The chip marks that beam invalid, and the Pi must show "no reading",
        # because 0 cm and None mean opposite things to the safety gate.
        esp32 = SimulatedEsp32(ultrasonic_cm={
            "front_left": 120.0, "front_center": 34.0,
            "front_right": None, "rear": 200.0})
        esp32.open()
        scan = Esp32LinkClient(esp32, retries=1).read_sonar()
        assert scan["front_right"] is None
        assert scan["front_center"] == 34.0


def _held_motor_service(hold: str = "watchdog_stall"):
    """A chain whose ESP32 holds the wheels while the Pi gate stays armed.

    `SimulatedEsp32` NACKs any non-brake MOTOR frame while it holds, exactly as
    the firmware does, so this is the real disagreement: the gate cleared the
    command and the chip, which has the last word, refused it.
    """
    motor, esp32 = _motor_service()
    setattr(esp32, hold, True)
    return motor, esp32


class TestEsp32Refusal:
    def test_refused_frame_does_not_raise(self) -> None:
        motor, _esp32 = _held_motor_service()
        ctx = SafetyContext(battery_ok=True, heartbeat_ok=True, front_clearance_cm=100.0)
        decision = motor.request(LinearAngular(linear_mps=0.4), ctx, dt=0.1)
        assert decision.rejected  # a refusal is a decision, not a crash

    def test_refusal_names_the_hold_that_rejected_it(self) -> None:
        motor, _esp32 = _held_motor_service()
        ctx = SafetyContext(battery_ok=True, heartbeat_ok=True, front_clearance_cm=100.0)
        decision = motor.request(LinearAngular(linear_mps=0.4), ctx, dt=0.1)
        assert "heartbeat watchdog expired" in decision.reason

    def test_refusal_still_commands_a_brake(self) -> None:
        motor, esp32 = _held_motor_service()
        ctx = SafetyContext(battery_ok=True, heartbeat_ok=True, front_clearance_cm=100.0)
        motor.request(LinearAngular(linear_mps=0.4), ctx, dt=0.1)
        assert esp32.last_motor == (0, 0, True)

    def test_refusal_returns_a_stop_command(self) -> None:
        motor, _esp32 = _held_motor_service()
        ctx = SafetyContext(battery_ok=True, heartbeat_ok=True, front_clearance_cm=100.0)
        decision = motor.request(LinearAngular(linear_mps=0.4), ctx, dt=0.1)
        assert decision.command.left_duty == 0
        assert decision.command.right_duty == 0
        assert decision.command.brake is True
        assert decision.command.source == "esp32"

    def test_only_one_motion_frame_reaches_a_holding_chip(self) -> None:
        # One refused request must not become `retries` refused requests.
        motor, esp32 = _held_motor_service()
        esp32.motor_log.clear()
        ctx = SafetyContext(battery_ok=True, heartbeat_ok=True, front_clearance_cm=100.0)
        motor.request(LinearAngular(linear_mps=0.4), ctx, dt=0.1)
        assert esp32.motor_log == [(0, 0, True)]  # the brake, never the motion

    def test_hold_note_reads_the_status_register(self) -> None:
        motor, esp32 = _held_motor_service()
        assert "heartbeat watchdog expired" in motor._hold_note()
        esp32.estop_latched = True  # both holds at once: the order matters
        note = motor._hold_note()
        assert note.index("e-stop latched") < note.index("heartbeat watchdog expired")
        assert "0x" in note  # the raw register is quoted, never paraphrased

    def test_hold_note_names_a_sonar_fault(self) -> None:
        # The hold that stops the wheels with every wire healthy, and the one a
        # bare "NACK" used to hide from the operator.
        from app.communication.protocol import StatusFlags

        motor, _esp32 = _motor_service()
        motor.link.read_status = lambda: (  # type: ignore[method-assign]
            StatusFlags.POWERED_ON | StatusFlags.SONAR_FAULT | StatusFlags.OBSTACLE_STOP, 0)
        note = motor._hold_note()
        assert "a sonar channel is not reading valid" in note
        assert "obstacle within the ESP32 stop distance" in note

    def test_hold_note_survives_an_unreadable_status(self) -> None:
        motor, _esp32 = _motor_service()

        def explode() -> tuple[int, int]:
            raise LinkError("chip not answering")

        motor.link.read_status = explode  # type: ignore[method-assign]
        assert "status register is unreadable" in motor._hold_note()

    def test_a_dead_link_on_the_brake_is_reported_not_raised(self) -> None:
        # No exception may escape here: the chip self-brakes on the lapsed
        # heartbeat, and the runtime has to stay alive to say so.
        motor, _esp32 = _motor_service()

        def die(*_args: object) -> None:
            raise LinkError("port gone")

        motor.link.send_motor = die  # type: ignore[method-assign]
        motor.stop()

    def test_a_refused_brake_is_reported_not_raised(self) -> None:
        from app.communication.link import NackError

        motor, _esp32 = _motor_service()

        def refuse(*_args: object) -> None:
            raise NackError("ESP32 refused the brake")

        motor.link.send_motor = refuse  # type: ignore[method-assign]
        motor.stop()

