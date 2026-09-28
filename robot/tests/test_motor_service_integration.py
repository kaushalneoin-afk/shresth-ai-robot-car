"""End-to-end tests through the simulated ESP32 + safety gate + controller."""

from __future__ import annotations

from app.communication.link import Esp32LinkClient, SimulatedEsp32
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
