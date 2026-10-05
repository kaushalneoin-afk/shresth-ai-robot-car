"""PieBot application entrypoint and testable runtime.

`RobotRuntime` wires everything introduced in Phase 1:
  environment config -> robot config -> logging -> hardware -> controllers
  -> state machine -> watchdogs -> health monitor -> persistent state

`main()` adds the CLI flag and OS signal handling (graceful shutdown on
SIGINT/SIGTERM). The runtime itself never touches signals, so tests can drive
`tick()`/`submit()` directly. All values in dev/simulation are simulated and
labelled as such.
"""

from __future__ import annotations

import argparse
import signal
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from app.config.environment import EnvironmentConfig, load_environment
from app.config.loader import load_hardware_config, load_robot_config
from app.config.models import RobotConfig
from app.controllers.registry import build_controllers
from app.core.commands import (
    CommandKind,
    CommandResult,
    CommandValidationError,
    CommandValidator,
    RobotCommand,
)
from app.core.event_bus import EventBus
from app.core.lifecycle import RobotApplication
from app.core.modes import RobotMode, resolve_mode
from app.core.persistence import RobotStateStore
from app.core.state import RobotState, RobotStateMachine
from app.core.watchdog import CommandWatchdog, HeartbeatWatchdog, WatchdogSuite
from app.diagnostics.battery import BatteryHealth
from app.diagnostics.health_monitor import HealthMonitor
from app.diagnostics.logging_setup import get_logger, setup_logging
from app.diagnostics.startup import StartupDiagnostics
from app.safety.models import LinearAngular

logger = get_logger("main")


def _build_agent(runtime: RobotRuntime) -> Any:
    """Construct the AI agent with real callbacks if enabled."""
    try:
        from app.ai.bridge import build_agent_for_runtime
        from app.ai.conversation import ConversationLog
        from app.config.loader import resolve_state_dir

        config = runtime.config.llm
        if not config.enabled:
            return None

        log = ConversationLog(resolve_state_dir() / "logs" / "conversation.jsonl")
        return build_agent_for_runtime(runtime, log=log)
    except Exception as exc:  # noqa: BLE001
        logger.warning("failed to build AI agent: %s", exc)
        return None


class StartupFailed(RuntimeError):
    """A critical startup diagnostic failed; refuse to enter READY."""


@dataclass
class RobotRuntime:
    """Production-grade robot runtime for dev/simulation (real = hardware-test
    phase). Composition is explicit so each piece stays unit-testable."""

    mode: RobotMode | None = None
    env: EnvironmentConfig = field(default_factory=load_environment)

    def __post_init__(self) -> None:
        config = load_robot_config(self.env.robot_config_path)
        if self.env.log_level:
            config.logging.level = self.env.log_level
        hardware_config = load_hardware_config(self.env.hardware_config_path)
        setup_logging(config.logging)

        explicit = self.mode.value if isinstance(self.mode, RobotMode) else self.mode
        if explicit:
            mode = resolve_mode(explicit)
        elif self.env.mode:
            mode = resolve_mode(self.env.mode)
        else:
            mode = resolve_mode(config.mode)
        config.mode = mode.value

        self.mode = mode
        self.app = RobotApplication(mode=mode, config=config)
        self.app.start()
        self.config: RobotConfig = self.app.config
        self.hardware = self.app.hardware
        self.bus: EventBus = self.app.bus
        self.state_store = RobotStateStore(self.env.state_dir / "robot_state.json")
        self.state = RobotStateMachine(self.bus, initial=RobotState.BOOTING)

        self.registry = build_controllers(
            self.config,
            hardware_config,
            self.hardware,
            self.bus,
            self.env.state_dir,
        )
        self.validator = CommandValidator(self.config)

        self.watchdogs = WatchdogSuite(
            heartbeat=HeartbeatWatchdog(
                timeout_s=self.config.esp32.heartbeat_timeout_s,
                on_expiry=self._watchdog_estop,
                name="esp32-heartbeat",
            ),
            command=CommandWatchdog(
                timeout_s=self.config.commands.move_timeout_s,
                on_expiry=self._watchdog_estop,
                name="command",
            ),
        )
        self.health = HealthMonitor(
            self.config,
            self.hardware.battery,
            self.hardware.ultrasonic,
            simulated=self.hardware.simulated,
            bus=self.bus,
        )
        self._started = False
        self._shutdown_requested = False
        self._tick_count = 0
        self.startup_report = None
        self.startup_ok = False
        self.agent = None

    # -- lifecycle -------------------------------------------------------- #

    def start(self) -> RobotRuntime:
        if self._started:
            return self
        state_writable = True
        try:
            self.state_store.record_boot(self.mode.value)
        except Exception as exc:  # noqa: BLE001
            logger.error("robot state store is not writable: %s", exc)
            state_writable = False

        self.state.transition(RobotState.BOOTING, "start()")
        self.registry.start()
        self.watchdogs.heartbeat.arm()

        diagnostics = StartupDiagnostics(
            self.config, self.mode, self.hardware, self.registry.esp32, state_writable
        )
        report = diagnostics.run()
        self.startup_report = report
        self.startup_ok = report.all_ok
        if not report.all_ok:
            self.state.enter_fault("startup diagnostics failed")
            raise StartupFailed(f"startup diagnostics failed: {report.failed}")
        self.state.enter_ready(reason=self._boot_reason())
        self._started = True
        logger.info("robot READY (mode=%s simulated=%s)",
                    self.mode.value, self.hardware.simulated)

        # Construct the AI agent if enabled in config
        self.agent = _build_agent(self)
        if self.agent is not None:
            logger.info("AI agent enabled (model=%s)", self.config.llm.model)
        else:
            logger.info("AI agent disabled or unavailable")

        return self

    def _boot_reason(self) -> str:
        sim = "simulated backends" if self.hardware.simulated else "real hardware backends"
        return f"startup ok ({sim})"

    def shutdown(self, clean: bool = True, reason: str = "shutdown requested") -> None:
        if not self._started:
            return
        self._shutdown_requested = True
        logger.info("graceful shutdown: %s", reason)
        try:
            self.watchdogs.disarm_all()
        finally:
            # Shutdown AI agent first (it may have pending tool calls)
            if self.agent is not None:
                try:
                    self.agent = None
                    logger.info("AI agent stopped")
                except Exception:  # noqa: BLE001
                    logger.exception("AI agent shutdown failed")
            self.registry.safe_shutdown()
            try:
                self.state.enter_shutdown(reason)
            except Exception:  # noqa: BLE001 - state already terminal/invalid edge
                logger.warning("state machine could not enter shutdown (%s)", reason)
            self.app.stop()
            try:
                self.state_store.record_shutdown(clean=clean, reason=reason)
            except Exception as exc:  # noqa: BLE001
                logger.error("could not persist shutdown state: %s", exc)
            self._started = False
        logger.info("shutdown complete (clean=%s)", clean)

    # -- main loop -------------------------------------------------------- #

    def tick(self, tick_s: float = 0.05) -> list[str]:
        """One scheduler step. Returns event names raised this tick."""
        self._tick_count += 1
        events: list[str] = []
        hb_every = max(1, round(self.config.esp32.heartbeat_interval_s / tick_s))
        health_every = max(1, round(self.config.health.sample_interval_s / tick_s))

        if self._tick_count % hb_every == 0:
            if self.registry.esp32.heartbeat_ok():
                self.watchdogs.heartbeat.feed()
            events.append("heartbeat")

        expired = self.watchdogs.tick()
        events.extend(f"watchdog-{name}" for name in expired)

        if self._tick_count % health_every == 0:
            report = self.health.sample()
            events.append("health")
            if (self.config.battery.protect_motion
                    and report.battery_health in (BatteryHealth.LOW, BatteryHealth.CRITICAL)):
                self.registry.motors.emergency_stop(
                    "battery", f"battery {report.battery_health.value} "
                               f"({report.battery_mv} mV)"
                )
                self.state.enter_estop(f"battery {report.battery_health.value}")
                events.append(f"estop-battery-{report.battery_health.value}")
        return events

    def run(self, tick_s: float = 0.05) -> int:
        """Blocking loop; exits cleanly on shutdown request or fatal fault."""
        while not self._shutdown_requested:
            try:
                self.tick(tick_s)
            except Exception as exc:  # noqa: BLE001 - fault => e-stop + exit loop
                logger.exception("runtime tick failed")
                self.registry.motors.emergency_stop("runtime", f"tick failure: {exc}")
                self.state.enter_fault(f"tick failure: {exc}")
                self._shutdown_requested = True
                return 3
            time.sleep(tick_s)
        return 0

    # -- commands --------------------------------------------------------- #

    def _watchdog_estop(self, reason: str) -> None:
        self.registry.motors.emergency_stop("watchdog", reason)
        try:
            self.state.enter_estop(reason)
        except Exception:  # noqa: BLE001 - e-stop is already latched
            logger.warning("state already consistent for watchdog e-stop: %s", reason)

    def submit(self, command: RobotCommand | None = None, **payload) -> CommandResult:
        """Validate + dispatch one command. Returns a labelled outcome."""
        cmd = command or RobotCommand(kind=CommandKind.MOVE, payload=payload)
        try:
            cmd = self.validator.validate(cmd)
        except CommandValidationError as exc:
            return CommandResult(command=cmd, ok=False, detail=str(exc))

        if self.state.state in (RobotState.ESTOP, RobotState.FAULT, RobotState.SHUTDOWN):
            if cmd.kind is not CommandKind.ESTOP:
                return CommandResult(
                    command=cmd, ok=False,
                    detail=f"robot is {self.state.state.value}; only ESTOP commands accepted",
                )
        elif self.state.state is not RobotState.READY:
            return CommandResult(command=cmd, ok=False,
                                 detail=f"robot is {self.state.state.value}; not ready")

        if cmd.kind is CommandKind.MOVE:
            target = LinearAngular(
                linear_mps=float(cmd.payload.get("linear_mps", 0.0)),
                angular_rps=float(cmd.payload.get("angular_rps", 0.0)),
            )
            decision = self.registry.motors.set_velocity(target)
            if decision.approved:
                self.watchdogs.command.arm(cmd.timeout_s, cmd.issued_at)
            result = CommandResult(cmd, ok=decision.approved,
                                   detail=f"gate: {decision.reason}", decision=decision)
        elif cmd.kind is CommandKind.STOP:
            self.registry.motors.stop()
            self.watchdogs.command.disarm()
            result = CommandResult(cmd, ok=True, detail="stopped")
        elif cmd.kind is CommandKind.ESTOP:
            reason = str(cmd.payload.get("reason", "user request"))
            self.registry.motors.emergency_stop("command", reason)
            self.watchdogs.command.disarm()
            self.state.enter_estop(reason)
            result = CommandResult(cmd, ok=True, detail="estop latched")
        elif cmd.kind is CommandKind.MISSION:
            text = str(cmd.payload.get("text", ""))
            intent = self.registry.ai.understand(text) if text else None
            mission_name = intent.target if intent else None
            if mission_name is None:
                result = CommandResult(cmd, ok=False,
                                       detail="mission requires payload 'text' -> a known mission")
            else:
                try:
                    from app.ai.intent import UserIntent

                    plan = self.registry.mission.plan(
                        UserIntent(action=mission_name, text=text)
                    )
                    result = CommandResult(cmd, ok=True, detail=f"planned {plan.mission}",
                                           plan=plan.summary())
                except ValueError as exc:
                    result = CommandResult(cmd, ok=False, detail=f"mission refused: {exc}")
        else:  # QUERY
            result = CommandResult(cmd, ok=True, detail="query",
                                   plan={
                                       "state": self.state.state.value,
                                       "gate": self.registry.motors.gate_state().value,
                                       "health": self.health.sample().to_dict(),
                                   })
        self.bus.publish("command.result", {
            "command_id": cmd.command_id,
            "kind": cmd.kind.value,
            "ok": result.ok,
            "detail": result.detail,
        })
        return result

    def request_shutdown(self) -> None:
        self._shutdown_requested = True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="piebot-main", description="PieBot robot process")
    parser.add_argument(
        "--mode", choices=[m.value for m in RobotMode], help="override operating mode"
    )
    parser.add_argument(
        "--tick", type=float, default=0.05, help="main loop tick interval (seconds)"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    runtime = RobotRuntime(mode=RobotMode(args.mode) if args.mode else None)
    runtime.start()
    print(f"PieBot {runtime.config.robot_name} started in {runtime.mode.value} mode "
          f"(simulated={runtime.hardware.simulated})")
    print(f"startup : {runtime.startup_ok}")
    print(f"state   : {runtime.state.state.value}")
    print(f"backends: {runtime.registry}")

    def _on_signal(signum, _frame):  # noqa: ARG001
        logger.warning("signal %s received; graceful shutdown", signum)
        runtime.request_shutdown()

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)
    try:
        exit_code = runtime.run(tick_s=args.tick)
    except KeyboardInterrupt:
        exit_code = 0
    finally:
        runtime.shutdown(clean=True, reason="main exit")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
