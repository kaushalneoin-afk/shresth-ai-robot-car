"""Per-side duty-sign inversion: declared hardware truth, applied only at the frame.

`configs/hardware.yaml -> motor_driver.left_reversed / right_reversed` records which
motor pair sits at which OUT polarity. A reversed side needs the opposite duty
sign to travel the same chassis direction as its partner. The correction must
land at the one boundary where a MotorCommand becomes a MOTOR frame, so the
controller, the SafetyGate and every duty check above them keep pure chassis
semantics.
"""

from __future__ import annotations

from pathlib import Path

from app.communication.link import Esp32LinkClient, SimulatedEsp32
from app.config.loader import load_hardware_config
from app.config.models import RobotConfig
from app.safety.controller import DeterministicMotionController
from app.safety.gate import SafetyGate
from app.safety.models import LinearAngular, SafetyContext
from app.safety.service import MotorService


def _client(**invert: bool) -> tuple[Esp32LinkClient, SimulatedEsp32]:
    esp32 = SimulatedEsp32(battery_mv=7_800)
    esp32.open()
    link = Esp32LinkClient(esp32, retries=1, **invert)
    link.open()
    return link, esp32


class TestSendMotorInversion:
    def test_defaults_emit_exactly_what_was_computed(self) -> None:
        link, esp32 = _client()
        link.send_motor(-100, -100)
        assert esp32.last_motor == (-100, -100, False)
        assert link.last_wire_motor == (-100, -100, False)

    def test_right_reversed_flips_only_the_right_byte(self) -> None:
        link, esp32 = _client(right_reversed=True)
        link.send_motor(-100, -100)
        assert esp32.last_motor == (-100, 100, False)
        assert link.last_wire_motor == (-100, 100, False)

    def test_left_reversed_flips_only_the_left_byte(self) -> None:
        link, esp32 = _client(left_reversed=True)
        link.send_motor(-60, 0)
        assert esp32.last_motor == (60, 0, False)

    def test_zero_duty_never_becomes_a_drive_frame(self) -> None:
        # Sign-flipping 0 is 0, but a brake/coast frame must stay a brake/coast
        # frame whatever the inversion says.
        link, esp32 = _client(left_reversed=True, right_reversed=True)
        link.send_motor(0, 0, True)
        assert esp32.last_motor == (0, 0, True)


class TestInversionLeavesSafetySemanticsAlone:
    def _service(self, **invert: bool) -> tuple[MotorService, SimulatedEsp32]:
        link, esp32 = _client(**invert)
        config = RobotConfig()
        gate = SafetyGate(config)
        gate.arm()
        controller = DeterministicMotionController(config.motion, config.calibration)
        return MotorService(controller, gate, link), esp32

    def test_gate_still_sees_chassis_direction(self) -> None:
        # The same forward request through an inverted link must produce the
        # same chassis command, and the gate must still judge it on FRONT
        # clearance. If inversion ever reached the gate, the missing-front
        # context below would veto instead of approve.
        motor, esp32 = self._service(right_reversed=True)
        ctx = SafetyContext(battery_ok=True, heartbeat_ok=True, front_clearance_cm=100.0)
        decision = motor.request(LinearAngular(linear_mps=0.4), ctx, dt=0.1)
        assert decision.approved
        assert decision.command.left_duty > 0
        assert decision.command.right_duty > 0
        # ...and only the wire carries the correction.
        assert esp32.last_motor == (decision.command.left_duty,
                                    -decision.command.right_duty, False)

    def test_reverse_still_judged_on_rear_clearance(self) -> None:
        motor, esp32 = self._service(right_reversed=True)
        ctx = SafetyContext(battery_ok=True, heartbeat_ok=True, rear_clearance_cm=100.0)
        decision = motor.request(LinearAngular(linear_mps=-0.4), ctx, dt=0.1)
        assert decision.approved
        assert decision.command.left_duty < 0
        assert esp32.last_motor[0] < 0

    def test_separate_side_requests_replace_instead_of_merge(self) -> None:
        motor, esp32 = self._service(right_reversed=True)
        ctx = SafetyContext(battery_ok=True, heartbeat_ok=True, front_clearance_cm=100.0)
        yaw = 0.3 / (motor.controller.calibration.track_width_m / 2.0)

        left = motor.request(LinearAngular(linear_mps=0.3, angular_rps=-yaw), ctx, dt=1.0)
        assert left.approved
        assert esp32.last_motor == (60, 0, False)

        right = motor.request(LinearAngular(linear_mps=0.3, angular_rps=yaw), ctx, dt=1.0)
        assert right.approved
        assert esp32.last_motor == (0, -60, False)

    def test_forward_keeps_left_running_when_right_joins_in_one_frame(self) -> None:
        motor, esp32 = self._service(right_reversed=True)
        ctx = SafetyContext(battery_ok=True, heartbeat_ok=True, front_clearance_cm=100.0)
        yaw = 0.3 / (motor.controller.calibration.track_width_m / 2.0)
        left = motor.request(LinearAngular(linear_mps=0.3, angular_rps=-yaw), ctx, dt=1.0)
        assert left.approved
        assert esp32.last_motor == (60, 0, False)
        esp32.motor_log.clear()

        forward = motor.request(LinearAngular(linear_mps=0.6), ctx, dt=1.0)
        assert forward.approved
        assert forward.command.left_duty == forward.command.right_duty == 60
        assert esp32.motor_log == [(60, -60, False)]


class TestDeclaredHardwareTruth:
    def test_bench_config_declares_no_inversion_after_the_bts7960_swap(self) -> None:
        # `right_reversed: true` used to be pinned here, and the operator earned
        # it: he metered the L298N's OUT terminals on 2026-10-21 and found the two
        # sides mounted mirror-image. That truth belonged to those terminals. The
        # modules on the chassis now are two BTS7960s, one per side, and their
        # OUT pads have not been metered, so the config claims nothing about
        # polarity until a bench run does. If the two sides ever drive against
        # each other, this assertion is the one that has to change, and it changes
        # with a wheel report - never as a code cleanup.
        path = Path(__file__).resolve().parents[1] / "configs" / "hardware.yaml"
        hw = load_hardware_config(path)
        assert hw.controller.motor_driver.right_reversed is False
        assert hw.controller.motor_driver.left_reversed is False

    def test_model_defaults_are_no_inversion(self) -> None:
        from app.config.models import Bts7960Pins

        pins = Bts7960Pins.model_validate(
            {
                "left": {"en": {"pin": 12}, "rpwm": {"pin": 13}, "lpwm": {"pin": 14}},
                "right": {"en": {"pin": 15}, "rpwm": {"pin": 10}, "lpwm": {"pin": 11}},
            }
        )
        assert pins.left_reversed is False
        assert pins.right_reversed is False
