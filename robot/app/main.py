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
import re
import signal
import sys
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from app.ai.answer import MOTION_DISABLED_SPEECH, MOTION_NOT_READY_SPEECH, looks_like_question
from app.communication.protocol import StatusFlags
from app.config.environment import EnvironmentConfig, load_environment
from app.config.loader import load_hardware_config, load_robot_config
from app.config.models import RobotConfig
from app.controllers.registry import build_controllers
from app.core.command_arbiter import CommandArbiter, CommandPriority
from app.core.commands import (
    CommandKind,
    CommandResult,
    CommandValidationError,
    CommandValidator,
    RobotCommand,
)
from app.core.event_bus import EventBus
from app.core.lifecycle import RobotApplication
from app.core.modes import AUTO, RobotMode, resolve_mode
from app.core.persistence import RobotStateStore
from app.core.state import RobotState, RobotStateMachine
from app.core.supervisor import Supervisor
from app.core.watchdog import CommandWatchdog, HeartbeatWatchdog, WatchdogSuite
from app.diagnostics.battery import BatteryHealth
from app.diagnostics.health_monitor import HealthMonitor
from app.diagnostics.logging_setup import get_logger, setup_logging
from app.diagnostics.startup import StartupCheck, StartupDiagnostics, StartupReport
from app.hardware.base import SONAR_NO_TARGET_CM, UltrasonicScan
from app.hardware.disabled import MOTION_DISABLED_REASON
from app.hardware.manager import HardwareManager
from app.navigation.roaming import RoamingController
from app.perception.vision.object_finder import ObjectFinder, parse_find_command
from app.perception.vision.patrol import PatrolObserver, parse_patrol_command
from app.safety.drive_watch import BACKWARD, FORWARD, DriveWatch
from app.safety.models import GateState, LinearAngular
from app.ui.control_center import SystemControlCenter
from app.voice import REPEAT_REQUEST_SPEECH, CommandParser

logger = get_logger("main")

# Faults the firmware is *currently* braking for. A RESET frame clears the
# e-stop latch, not these, so recovering is refused while any of them is set:
# otherwise the Pi would re-arm a gate around a chassis that cannot see forward.
_FAULTS_THAT_BLOCK_RECOVERY = (
    StatusFlags.SONAR_FAULT,
    StatusFlags.MOTOR_FAULT,
    StatusFlags.OBSTACLE_STOP,
)


def blocking_faults(flags: int) -> list[str]:
    return [f.name.lower() for f in _FAULTS_THAT_BLOCK_RECOVERY if flags & int(f)]


# A cruise must finish with a commanded stop, not with the command watchdog
# latching an E-stop that then needs an operator RESET. This is the time held
# back from the watchdog's own deadline for that stop frame to leave the port.
_CRUISE_STOP_MARGIN_S = 0.5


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


def _lowered(words: Any) -> list[str]:
    """Strip, lowercase, dedupe and drop blanks from a configured word list."""
    return list(dict.fromkeys(
        word for word in (str(raw or "").strip().lower() for raw in (words or []))
        if word))


# What an ask sounds like when nobody said the name: a question word, or a
# second person. Measured on the bench 2026-11-01 with the gate fully open, the
# room produced "was a lot of money", "bananas up to bed", "nothing he is ago"
# and "february", and every one of them was answered out loud. None of them is
# either shape.
#
# The second-person clause is capped at eight words. A spoken sentence that long
# is somebody talking *about* something and picked up the pronoun by accident -
# the measured transcript "jewish enough to win a four letter anywhere that any
# paying you" ends in "you". An address aimed at this robot is short: "are you
# listening", "you are slow", "what do you see".
_ADDRESSED_RE = re.compile(r"\byou(r|rs|self|rselves|re)?\b|\btell me\b",
                           re.IGNORECASE)
_SECOND_PERSON_WORD_LIMIT = 8

# How short an order has to be before the refusal to obey it is spoken out loud.
_BARKED_ORDER_WORD_LIMIT = 3

# Spoken when nothing in the pipeline could answer an utterance that was clearly
# aimed at the robot. Silence is not an option here: the operator asked, the
# microphone heard it, and an unanswered turn reads as a dead robot. Measured
# 2026-11-23: the old sentence listed topics, and he asked for a plain repeat
# request instead - the same one `VoiceService` speaks when a turn times out.
NOT_UNDERSTOOD_SPEECH = REPEAT_REQUEST_SPEECH

# Verbs that put the machine to work, judged by their position at the head of the
# sentence. The command grammar and the intent parser between them do not know
# every phrasing an operator uses - measured 2026-11-01, "go to the kitchen" is
# `unknown` to both - and an order that slips past them would be *answered* by
# the language model instead of refused, which is the exact failure the planner
# guard below exists to stop: a model saying "sure, I will head there" while
# nothing moves.
_IMPERATIVE_ORDER_RE = re.compile(
    r"^(?:please\s+)?"
    r"(go|get|move|drive|turn|rotate|roll|patrol|explore|navigate|fetch|bring|"
    r"take|find|seek|follow|approach|reverse|backtrack|retreat|count|look|check|"
    r"show|scan|map|head)\b",
    re.IGNORECASE)

# A computation is an ask with nobody else to ask it of. Both halves are needed:
# the operator word alone catches "that was many times", and a number word alone
# is half of any room sentence. Measured 2026-11-01 - "two plus two" was the
# utterance the operator asked about, and it has no question word in it.
_MATH_OP_RE = re.compile(
    r"\b(plus|minus|multiplied|divided|modulo|percent|percentage|to the power|"
    r"square root|equals?)\b|\btimes\b",
    re.IGNORECASE)
_MATH_NUMBER_RE = re.compile(
    r"\b\d+(?:\.\d+)?\b|\b(zero|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|dozen|hundred|thousand|half|quarter)\b",
    re.IGNORECASE)


def looks_like_ask(text: str) -> bool:
    """True when an utterance nobody addressed by name still wants an answer.

    Be permissive: almost any short utterance that isn't just filler words
    counts as an ask. This makes the robot answer almost everything spoken to it,
    rather than saying "not an ask" and staying silent.
    """
    if looks_like_question(text):
        return True
    spoken = text or ""
    if _MATH_OP_RE.search(spoken) and _MATH_NUMBER_RE.search(spoken):
        return True
    # Be permissive: any short utterance (under 10 words) that contains at least
    # one non-noise word is treated as an ask. This prevents the robot from
    # ignoring most spoken input.
    words = spoken.split()
    if 0 < len(words) <= 12:
        noise_words = {"the", "a", "an", "and", "or", "but", "um", "uh", "hmm",
                       "oh", "wow", "yeah", "yea", "nah", "nope", "okay", "ok",
                       "hello", "hi", "hey", "hiya", "shresth", "shred"}
        meaningful = [w for w in words if w.lower().strip(".,!?") not in noise_words]
        if len(meaningful) > 0:
            return True
    return False


def is_stop_utterance(text: str, parsed: Any = None) -> bool:
    """True when the utterance is any kind of stop / halt / abort order.

    Evaluated before anything else so that an operator saying 'stop', 'dart stop',
    'ruko', 'roko', etc. halts all motion modes immediately without latency.
    Includes common phonetic decodes heard under motor noise (e.g. 'tom', 'top', 'step')
    for short utterances (<= 2 words).
    """
    if parsed is not None and getattr(parsed, "kind", None) in (
        CommandKind.STOP, CommandKind.ESTOP
    ):
        return True
    norm = text.lower().strip()
    words = norm.split()
    if not words:
        return False
    explicit_stop = (
        r"\b(stop|stops|stopped|stopping|stopp|halt|halts|abort|cancel|cease|estop|"
        r"freeze|stuck|quiet|shut|cut|ruko|ruk|roko|rok|band|bas|tham|thamo|rukiye|rukna)\b"
    )
    if re.search(explicit_stop, norm):
        return True
    stop_phrases = (
        "emergency stop", "soft stop", "instant stop", "full stop",
        "stop now", "please stop", "shut up", "hold still", "stand still",
    )
    if any(phrase in norm for phrase in stop_phrases):
        return True
    hindi_stop_terms = (
        "रुक", "रुको", "रुकिए", "रुक जाओ", "रुकना",
        "रोक", "रोको", "रोक दो", "रोकना",
        "बंद", "बंद करो",
        "बस", "बस करो",
        "थम", "थाम", "थामो",
    )
    if any(term in norm for term in hindi_stop_terms):
        return True
    if len(words) <= 3:
        phonetic_stops = frozenset({
            "top", "tom", "pop", "hop", "cop", "tap", "step", "stock",
            "stub", "stuff", "shop", "wait", "pause", "break", "brake",
            "drop", "dock", "sock", "talk", "stuck", "cut", "quiet", "shut",
            "stand", "still", "off", "shock", "shot", "slot", "spot",
        })
        if any(w in phonetic_stops for w in words):
            return True
    return False


def wake_words(voice_cfg: Any) -> list[str]:
    """The name(s) that turn a transcript into an address, anywhere in the sentence.

    Wake word plus its aliases, because the recogniser's own mishearing of a name
    is evidence, not a bug to paper over: whatever it actually prints is what has
    to be accepted.
    """
    return _lowered([getattr(voice_cfg, "wake_word", ""),
                     *(getattr(voice_cfg, "wake_aliases", None) or [])])


def wake_forms(voice_cfg: Any) -> list[str]:
    """Configured first-word mishearings of the name.

    Kept apart from the wake words because they are matched differently: an alias
    is a string that may appear anywhere, a form is only an address in position
    one. Measured 2026-10-16 - "shresth what is your battery" transcribes as
    "stress what is your battery", and "stress" in the middle of a sentence is
    somebody else's conversation.
    """
    return _lowered(getattr(voice_cfg, "wake_forms", None))


def report_addressing(voice_cfg: Any) -> None:
    """Announce at boot whether the robot answers anyone, or only when called.

    Measured 2026-11-01: the live board had `wake_word: ""`, which skips the only
    addressing check in this file, so every room transcript - "the", "this" - was
    answered out loud. An open gate is invisible in the journal and looks exactly
    like a robot that works.

    A free function over the config rather than a method: the listener is already
    started and its own thread is running by the time this line is written, so a
    missing attribute must never reach `except` and discard a working pipeline.
    """
    words = wake_words(voice_cfg)
    if not words:
        logger.warning("voice addressing is OPEN: every transcript the "
                       "microphone accepts will be answered. Set "
                       "voice.wake_word to make it speak only when called.")
        return
    logger.info("voice addressing: wake %s, first-word forms %s",
                words, wake_forms(voice_cfg) or "none")
    bare = _lowered(getattr(voice_cfg, "bare_motion_words", None))
    if bare:
        # A motion policy, so it is said at WARNING every boot: this robot will
        # try to drive on a word nobody addressed to it, and the only thing
        # between that and a bump is the safety gate and the sonar veto.
        logger.warning("voice bare motion words drive without the name: %s", bare)


class StartupFailed(RuntimeError):
    """A critical startup diagnostic failed; refuse to enter READY."""


# Checks that only ever measure the drive system. Nothing in the perception stack
# depends on them, so failing these alone must not cost the robot its camera,
# microphone and models.
DRIVE_ONLY_CHECKS = ("esp32-link", "battery")


def drive_only_failure(report: StartupReport) -> bool:
    """True when every critical failure is about the drive system.

    Deliberately a free function over a report rather than a method: the answer
    is a property of the checks, and testing it must not need a running robot.
    """
    failed = [c.name for c in report.checks if c.critical and not c.ok]
    return bool(failed) and all(name in DRIVE_ONLY_CHECKS for name in failed)


@dataclass
class DriveManoeuvre:
    """One bounded obstacle response, in progress.

    `phase` is `reverse` while the chassis backs out of the way and `resume` once
    it has re-read the bench and picked a direction. Both phases end by the clock
    this structure carries, never by a distance: this chassis has no wheel
    encoder, so a centimetre claim would be invented.
    """

    origin: str
    phase: str
    direction: str
    left_s: float
    hard_deadline: float


@dataclass
class RobotRuntime:
    """Production-grade robot runtime for dev/simulation (real = hardware-test
    phase). Composition is explicit so each piece stays unit-testable."""

    mode: RobotMode | None = None
    env: EnvironmentConfig = field(default_factory=load_environment)
    # Central supervisor (SHRESTH AI CORE) - owns all module lifecycles
    supervisor: Supervisor | None = None
    # Central hardware manager - owns exclusive hardware resources
    hardware_manager: HardwareManager | None = None
    # System Control Center UI - module status and control panel
    control_center: SystemControlCenter | None = None
    # Whether to run in core supervisor mode
    core_mode: bool = False
    # Whether to start the kiosk UI
    kiosk_mode: bool = False
    # Whether to run in fullscreen
    fullscreen: bool = False
    # Central command arbiter - owns all motor command arbitration
    command_arbiter: CommandArbiter | None = None

    def __post_init__(self) -> None:
        config = load_robot_config(self.env.robot_config_path)
        if self.env.log_level:
            config.logging.level = self.env.log_level
        hardware_config = load_hardware_config(self.env.hardware_config_path)
        setup_logging(config.logging)

        explicit = self.mode.value if isinstance(self.mode, RobotMode) else self.mode
        # `auto` must look at the same node the hardware factory gates on
        # (`check_device(hw.controller.uart_port)`), or the two would disagree
        # about whether a drive system exists.
        uart = hardware_config.controller.uart_port
        if explicit:
            mode = resolve_mode(explicit, esp32_path=uart)
        elif self.env.mode:
            mode = resolve_mode(self.env.mode, esp32_path=uart)
        else:
            mode = resolve_mode(config.mode, esp32_path=uart)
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
        # Central command arbiter - single authority for all motor commands.
        # Created for every mode (not just core supervisor mode) so that
        # voice, navigation, roaming and manual movement all route through it.
        self.command_arbiter = CommandArbiter(bus=self.bus)
        # Inject the arbiter into the motor controller so every movement
        # command passes through central arbitration before reaching
        # MotorService -> SafetyGate -> ESP32.
        self.registry.motors.set_command_arbiter(self.command_arbiter)
        self.validator = CommandValidator(self.config)
        # Continuous Autonomous Roaming Controller (motor commands via MotorService
        # -> SafetyGate -> ESP32; never bypasses the gate). Undefined without a
        # drive system, and `tick()` must be able to ask for it either way.
        self.roaming: RoamingController | None = None
        if self.hardware.motion_available:
            self.roaming = RoamingController(
                self.config,
                self.config.roaming,
                self.registry.motors,
                self.hardware.ultrasonic,
            )
            logger.info("roaming controller initialized")
            # Auto-start roaming if enabled in config AND safety/sensor readiness
            # conditions are satisfied. Roaming must not start automatically unless
            # the safety gate is armed and the motor controller is available.
            if self.config.roaming.enabled:
                gate_state = self.registry.motors.gate_state()
                if gate_state is not None and gate_state == GateState.ARMED:
                    self.roaming.start()
                    logger.info("roaming: auto-started via roaming.enabled")
                else:
                    logger.warning(
                        "roaming.enabled but safety gate not armed (state=%s); "
                        "roaming will not auto-start. Use 'drive' voice command "
                        "once the gate is armed.",
                        gate_state.value if gate_state else "unknown",
                    )
        else:
            logger.warning("roaming unavailable: no drive system in this process")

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
        # Patrol stepping state (see `_step_patrol`): whether the loop is
        # currently driving a route, and the last reason it spoke.
        self._patrol_active = False
        self._last_patrol_reason = ""
        # A MOVE is a velocity HELD, not one frame: a turn or a reverse for
        # `commands.move_duration_s`, a straight-ahead drive until the gate's own
        # sonar reading vetoes it (bounded by `commands.cruise_max_s`).
        # See `_step_move_hold`.
        self._move_hold: LinearAngular | None = None
        self._move_hold_left_s = 0.0
        self._move_hold_stop_at: float | None = None
        self._forward_side_speeds = {"left": 0.0, "right": 0.0}
        self.startup_report = None
        self.startup_ok = False
        self.agent = None
        self.state_writable = True
        # Appliance UI plumbing: one process owns the hardware, the touchscreen
        # is a read-only observer over a Unix socket (see app.ui.status).
        self.status = None
        self.status_feed = None
        self.status_server = None
        self.last_ui_action = ""
        self._last_status_refresh = 0.0
        # When the heartbeat watchdog is allowed to start counting. Set in
        # start(); see `_arm_heartbeat_watchdog`.
        self._heartbeat_deadline = 0.0
        # Voice runs on its own thread; the loop only sees finished text.
        self.voice_service = None
        self.voice_stages: dict[str, str] = {}
        # Advisory LLM turns run on a third thread so a slow model can never
        # occupy the loop that owns the serial link.
        self.agent_worker = None
        # Deterministic spoken Q&A: answers from cached telemetry, no model.
        self.answerer = None
        # The same read-only mission object the AI agent is given: it answers
        # patrol status and cancels a patrol mission. It holds no controller, so
        # it cannot move anything (see app/ai/bridge.py).
        self.mission_control = None
        # Name-based greetings; its own reader thread on the shared camera stream.
        self.face_greeter = None
        # Set when `auto` chose hardware-test, the node existed, but the chip did
        # not answer and the process continued as vision-only. A recorded fault,
        # not a silent downgrade.
        self.drive_faulted = False
        # Real-time drive watch. The gate has always vetoed a drive into an
        # obstacle; nothing ever said so, and a robot that halts silently reads
        # as one whose wheels are dead. See `_step_drive_watch`.
        self.drive_watch = DriveWatch(self.config)
        self._drive_manoeuvre: DriveManoeuvre | None = None
        self._drive_speech_at: dict[str, float] = {}
        # Continuous Autonomous Roaming Mode (app.navigation.roaming)
        self._roaming_last_tick = 0.0
        # Dual-camera intelligent patrolling mode
        self.patrolling: bool = False
        self.patrol_observer: PatrolObserver | None = None
        # Object finding mode with 360 scan and visual servoing
        self.object_finder: ObjectFinder | None = None

    # -- lifecycle -------------------------------------------------------- #

    def start(self) -> RobotRuntime:
        if self._started:
            return self
        self._init_status_ui()
        self.status_set_phase("initializing")
        state_writable = True
        try:
            self.state_store.record_boot(self.mode.value)
        except Exception as exc:  # noqa: BLE001
            logger.error("robot state store is not writable: %s", exc)
            state_writable = False
        self.state_writable = state_writable

        self.state.transition(RobotState.BOOTING, "start()")
        self.registry.start()
        # The heartbeat clock starts at the ESP32's first answer, not here.
        # Opening the port resets the chip, so arming at process start expired
        # ~2 s into every boot and latched an e-stop before the link had even
        # come up. `link_boot_grace_s` bounds the wait so a chip that never
        # answers still ends up under watchdog.
        self._heartbeat_deadline = time.monotonic() + max(
            0.0, float(self.config.esp32.link_boot_grace_s))
        self.status_set_phase("self_check")

        diagnostics = StartupDiagnostics(
            self.config, self.mode, self.hardware, self.registry.esp32, state_writable
        )
        report = diagnostics.run()
        if not report.all_ok and self.mode is RobotMode.HARDWARE_TEST:
            report = self._fall_back_to_perception(report) or report
        self.startup_report = report
        self.startup_ok = report.all_ok
        if not report.all_ok:
            self.status_set_phase("fault")
            self.state.enter_fault("startup diagnostics failed")
            raise StartupFailed(f"startup diagnostics failed: {report.failed}")
        self.state.enter_ready(reason=self._boot_reason())
        self._started = True

        # Construct the AI agent if enabled in config
        self.agent = _build_agent(self)
        if self.agent is not None:
            logger.info("AI agent enabled (model=%s)", self.config.llm.model)
        else:
            logger.info("AI agent disabled or unavailable")

        self._apply_motion_readiness()
        self._init_answerer()
        self._init_voice()
        self._init_agent_worker()
        self._init_face_greeter()
        self._init_patrol_observer()
        self._init_object_finder()

        # -- SHRESTH AI CORE: Central Supervisor ---------------------------
        # Initialized after _init_voice() so the VoiceService instance exists
        # to be wrapped by VoiceModule without creating a duplicate listener.
        if self.core_mode:
            self._init_core_supervisor()

        self.status_set_phase("ready")
        # Refresh the heartbeat deadline after full subsystem startup so model
        # loading cannot consume the initial grace period before the loop starts.
        grace_s = max(5.0, float(self.config.esp32.link_boot_grace_s))
        self._heartbeat_deadline = time.monotonic() + grace_s
        logger.info("robot READY (mode=%s simulated=%s motion_available=%s)",
                    self.mode.value, self.hardware.simulated,
                    self.hardware.motion_available)

        return self

    def _fall_back_to_perception(self, report: StartupReport) -> StartupReport | None:
        """Continue as vision-only when the drive system alone failed to answer.

        `auto` picked hardware-test because the udev node exists; the chip behind
        it did not reply. Refusing to start would also switch off cameras,
        microphone and AI that are working, so the process rebuilds its backends
        without a motor link instead. This is a recorded hardware fault, never a
        simulated state: motion becomes unavailable before planning, the gate is
        never armed, and the failing check stays in the report so the journal and
        the screen both keep saying that the drive system is broken.
        """
        if not drive_only_failure(report):
            return None
        failed = ", ".join(sorted({c.name for c in report.checks
                                   if c.critical and not c.ok}))
        logger.warning(
            "drive system FAILED at boot (%s) although %s exists; continuing as "
            "vision-only with no motor link, gate not armed and motion refused",
            failed, self.app.hardware_config.controller.uart_port)
        # Roaming holds the motor service of the registry that is about to shut
        # down; drop it so nothing keeps a handle to the failed drive system.
        if self.roaming is not None:
            self.roaming.pause("drive system failed at boot")
            self.roaming = None
        self.registry.safe_shutdown()
        hardware_config = self.app.hardware_config
        self.config.mode = RobotMode.VISION_ONLY.value
        self.mode = RobotMode.VISION_ONLY
        self.app.mode = self.mode
        from app.hardware.factory import build_hardware

        self.hardware = build_hardware(self.config, hardware_config)
        self.app.hardware = self.hardware
        self.registry = build_controllers(self.config, hardware_config, self.hardware,
                                         self.bus, self.env.state_dir)
        self.registry.start()
        # The health monitor was handed the battery and sonar probes of the drive
        # system that did not answer. Left alone, every later reading would come
        # from a link that was never opened; rebuilt, it reports the honest
        # "unknown" of the absent backends instead.
        self.health = HealthMonitor(self.config, self.hardware.battery,
                                    self.hardware.ultrasonic,
                                    simulated=self.hardware.simulated, bus=self.bus)
        self.drive_faulted = True
        report = StartupDiagnostics(self.config, self.mode, self.hardware,
                                    self.registry.esp32,
                                    self.state_writable).run()
        report.checks.append(StartupCheck(
            "drive-fallback", ok=False, critical=False,
            detail=f"drive system failed at boot ({failed}); the controller was "
                   f"never contacted, so motion is unavailable, not simulated"))
        return report

    def _apply_motion_readiness(self) -> None:
        """Enforce the operator's declaration about the drive system.

        `motion_ready: false` must be more than a polite refusal: the gate is
        left DISARMED, so a mission, a script or a voice request cannot put a
        duty value on the wire while the chassis is unverified. The spoken
        "I am not ready to move" is only honest because this runs first.
        """
        if self.mode is RobotMode.VISION_ONLY:
            # Nothing to disarm: the motor controller in this mode has no gate
            # and no link behind it, so motion is unavailable by construction
            # rather than by policy. Logged so a reviewer can tell the two apart.
            logger.warning(
                "vision-only mode: no drive system exists in this process, so "
                "motion requests are refused by the absent controller, not by a "
                "disarmed gate"
            )
            return
        if self.config.motion_ready:
            return
        self.registry.motors.disarm("operator has declared the drive system not ready")
        logger.warning(
            "motion_ready=false: safety gate left DISARMED; movement requests "
            "will be refused until it is set back to true"
        )

    def _init_answerer(self) -> None:
        """Wire the deterministic spoken Q&A used when no model is available."""
        from app.ai.answer import SpokenAnswerer

        self.answerer = SpokenAnswerer(
            self._voice_facts,
            robot_name=self.config.robot_name,
            vendor=self.config.vendor,
            motion_ready=self.config.motion_ready,
        )
        # One recipe, so the patrol an operator can order through the agent and
        # the patrol an operator can ask about are read from the same objects.
        # Building it cannot move anything: it holds the mission and navigation
        # controllers the agent already holds, plus read-only flags.
        try:
            from app.ai.bridge import build_mission_requester

            self.mission_control = build_mission_requester(
                self.registry,
                motion_available=lambda: bool(self.hardware.motion_available),
                detections=self._scene_snapshot,
            )
        except Exception:  # noqa: BLE001 - a status read is never worth a boot failure
            logger.warning("patrol status reader not wired", exc_info=True)
            self.mission_control = None

    def _scene_snapshot(self) -> dict | None:
        """The cached object-awareness snapshot, read without looking.

        Nothing here can be a clearance. The gate decides movement from its own
        sonar readings; this is the same picture the voice already spoke, handed to
        the mission layer so it is not re-inferred - and `None` while nobody has
        asked the robot what it can see, which is read as no visual context.
        """
        agent = self.agent
        reader = getattr(agent, "scene_snapshot", None)
        if reader is None:
            return None
        try:
            return reader()
        except Exception:  # noqa: BLE001 - a status read is never worth a fault
            logger.warning("scene snapshot unavailable", exc_info=True)
            return None

    def _patrol_facts(self) -> dict:
        """Mission facts for a spoken patrol status: in-memory reads only.

        Deliberately no serial frame, no camera grab and no model call. The
        mission log is a dict in this process, the gate keeps its own last state,
        and the visual context comes from `_scene_snapshot` - the newest look
        somebody else already paid for. Before the first vision question it is
        `None`, and the answer then says it has no visual context rather than that
        the route is clear. Inference on this path would put a model's latency
        inside the loop that answers the operator, and AGENTS.md keeps anything
        model-shaped out of the motor chain entirely.
        """
        reader = self.mission_control
        if reader is None:
            return {"readable": False, "state": "unknown"}
        try:
            return dict(reader.patrol_status())
        except Exception:  # noqa: BLE001 - degraded speech beats a crashed loop
            logger.warning("patrol status read failed", exc_info=True)
            return {"readable": False, "state": "unknown"}

    def _voice_facts(self) -> dict:
        """Snapshot for spoken answers, built only from cached telemetry.

        Deliberately not `RuntimeStateProvider`: that one polls the sonar over
        the serial link, and an answer must never cost the main loop a blocking
        read. Whatever the health monitor already has is what the robot says,
        and a value it does not have is reported as missing.
        """
        report = self.health.last_report
        scan = self.health.last_scan
        clearances: dict[str, float | None] = {}
        open_faces: list[str] = []
        if scan is not None:
            for label in ("front_left", "front_center", "front_right", "rear"):
                try:
                    no_target = scan.no_target(label)
                except Exception:  # noqa: BLE001 - one dead channel is not a fault
                    no_target = False
                # A beam that has proven it can echo and now hears nothing is open
                # space, not a dead sensor. It carries the range ceiling so the
                # sentence says what was measured - nothing inside 400 cm - rather
                # than the "my sensors are not answering" the bench used to get.
                if no_target:
                    clearances[label] = SONAR_NO_TARGET_CM
                    open_faces.append(label)
                else:
                    try:
                        clearances[label] = scan.distance(label)
                    except Exception:  # noqa: BLE001 - one dead channel is not a fault
                        clearances[label] = None

        # Camera and microphone verdicts come from the status board's slow probe,
        # never from a fresh `grab()`: grabbing is blocking I/O on the loop that
        # owns the serial link. `registry.vision` is None in hardware mode (only
        # the simulation builds it), so reading it here used to make the robot
        # announce "my camera is switched off" while its camera was delivering
        # real frames to the screen.
        camera: dict = {"probed": False}
        audio: dict = {"probed": False}
        probed = getattr(self.status, "facts", None)
        if probed is not None:
            camera = {
                "probed": True,
                "frame_ok": bool(probed.camera_frame_ok),
                "frame_unknown": probed.camera_frame_ok is None,
                "source": str(probed.camera_frame_source or ""),
                "error": str(probed.camera_error or ""),
            }
            audio = {"probed": probed.mic_capture_ok is not None,
                     "mic_ok": probed.mic_capture_ok is True}

        worker = self.agent_worker
        detector: dict = {"loaded": False, "enabled": False}
        try:
            detector = dict(self.agent.detector_facts()) if self.agent is not None else detector
        except Exception:  # noqa: BLE001 - a status snapshot never raises
            logger.debug("detector facts unavailable", exc_info=True)
        return {
            "lifecycle_state": self.state.state.value,
            "gate_state": self.registry.motors.gate_state().value,
            "mode": self.mode.value,
            "simulated": bool(self.hardware.simulated),
            # False when the process holds no drive system at all (vision-only).
            # Distinct from `motion_ready`, which is the operator's declaration
            # about hardware that exists.
            "motion_available": bool(self.hardware.motion_available),
            # True when the node existed at boot but the controller never
            # answered, so the process went on as perception-only. Reported
            # because `motion_available: false` alone would read as "nothing is
            # plugged in", which would be false on this bench.
            "drive_faulted": bool(self.drive_faulted),
            "battery_mv": report.battery_mv if report else None,
            "front_clearance_cm": report.front_clearance_cm if report else None,
            "clearances_cm": clearances,
            "clearances_no_target": open_faces,
            "sonar_probed": scan is not None,
            # How long ago these readings were taken, from the same cached
            # snapshots rather than a fresh poll. Without an age a number that
            # was true two minutes ago is spoken as if it were current.
            "battery_age_s": round(time.time() - report.ts, 1) if report else None,
            "sonar_age_s": (round(time.time() - self.health.last_scan_ts, 1)
                             if scan is not None and self.health.last_scan_ts else None),
            "telemetry_max_age_s": self.config.voice.telemetry_max_age_s,
            "camera": camera,
            "audio": audio,
            # Mission state, read from this process's own mission log. Kept out
            # of the telemetry block above because it is not a sensor reading: it
            # is what the planner recorded, and it can never be spoken as motion
            # unless `moving` in it is True.
            "patrol": self._patrol_facts(),
            "roaming": self.roaming.status() if self.roaming is not None else {
                "active": False, "state": "idle", "reason": "not initialized",
            },
            "vision_available": worker is not None and self.config.llm.vision_enabled,
            # The fast vision tiers are a third thing again: a loaded detector
            # answers bounded questions from a live frame with no model at all,
            # and the spoken status must not claim blindness while it is running.
            "detector_loaded": bool(detector.get("loaded")),
            "detector_enabled": bool(detector.get("enabled")),
            # True when a model turn can actually be taken: the answerer stops
            # pre-empting open questions with "I did not catch that" once it is.
            "agent_available": worker is not None,
        }

    def _boot_reason(self) -> str:
        if self.mode is RobotMode.VISION_ONLY:
            # "READY" alone would be a lie in this mode: the perception stack is
            # up, and the drive system does not exist. The reason string is what
            # the state machine and the journal both carry forward, so it states
            # the missing half instead of leaving the reader to infer it.
            return ("vision-only startup ok (real camera and audio; ESP32 not "
                    "connected; motion unavailable)")
        sim = "simulated backends" if self.hardware.simulated else "real hardware backends"
        return f"startup ok ({sim})"

    # -- appliance UI ----------------------------------------------------- #

    def _init_status_ui(self) -> None:
        """Create the status board, feed and socket server.

        Failure here must never take the robot down: the UI is an observer, the
        safety chain is the product. If the socket cannot be served, the run
        continues and the boot screen simply reports that it cannot see us.
        """
        if not self.config.ui.enabled:
            return
        try:
            from app.ui.feed import StatusFeed
            from app.ui.status import StatusBoard, StatusServer, resolve_socket_path

            self.status = StatusBoard()
            self.status.boot_phase = "booting"
            self.status_feed = StatusFeed(self, self.status, self.config.ui)
            self.status_feed.start_prober()
            if self.config.ui.status_socket_enabled:
                path = resolve_socket_path(self.config.ui.status_socket_path)
                self.status_server = StatusServer(
                    self.status, path,
                    interval_s=self.config.ui.snapshot_interval_s,
                ).start()
        except Exception as exc:  # noqa: BLE001 - UI is optional by design
            logger.warning("status UI disabled: %s", exc)
            self.status_feed = None
            self.status_server = None

    def status_set_phase(self, phase: str) -> None:
        if self.status is not None:
            self.status.boot_phase = phase

    def status_set_voice(self, activity: str) -> None:
        """Voice/AI layers publish what they are doing so the face can react."""
        if self.status is not None:
            self.status.voice_activity = activity

    def status_set_speech(self, payload: dict[str, Any] | None) -> None:
        """Publish the audio in flight so the mouth follows the real words.

        `None` is the end of playback, sent by the voice thread the moment
        `aplay` returns. Nothing else on this machine can know the sound stopped,
        and a payload left standing would keep the jaw moving over silence.
        """
        if self.status is not None:
            self.status.speech = payload

    def status_set_person(self, center: tuple[float, float] | None) -> None:
        """Publish where the eye system's subject is, so the animated eyes track them.

        `None` is the half that keeps this honest: it is what the greeter reports for
        a frame with no face in it, for a simulated frame, and for a stream it could
        not read. A face that keeps staring at a person who left is an invented
        status, and the display has no way to tell the two apart.
        """
        if self.status is not None:
            self.status.set_person(center)

    def status_set_transcript(self, kind: str, text: str) -> None:
        """Publish the heard question and the answer, so the screen can show them.

        The jack is the only sink on this board, so an answer with nothing
        plugged into it exists only in the log unless the kiosk renders it.
        """
        if self.status is None:
            return
        if kind == "heard":
            self.status.last_heard = text
        elif kind == "spoken":
            self.status.last_spoken = text

    def status_set_mission(self, mission: str) -> None:
        if self.status is not None:
            self.status.mission = mission

    # -- voice ------------------------------------------------------------ #

    def _init_voice(self) -> None:
        """Build the microphone / speaker / STT / TTS pipeline the config asks for.

        Every stage carries its own verdict, so a missing engine shows up as
        that stage and not as a working voice subsystem. Voice is an input to
        the same validated command chain as every other surface: it can never
        reach a motor except through `submit()` and the safety gate.
        """
        try:
            from app.voice.hardware import build_voice_orchestrator
            from app.voice.service import VoiceService

            orchestrator, stages = build_voice_orchestrator(self.config)
            self.voice_stages = stages
            logger.info("voice stages: %s", stages)
            if not self.config.voice.enabled:
                return
            if not self.mode.has_real_perception:
                # Real ALSA is hardware. A dev or simulation run that opens
                # `plughw:3,0` steals the microphone from the running appliance,
                # and then reads the busy device back as a dead one. The
                # listener therefore starts only where real perception devices
                # are allowed at all - hardware-test and vision-only, never dev
                # or simulation.
                logger.info("voice listener not started in %s mode",
                            self.mode.value)
                return
            if stages.get("mic") != "real" or stages.get("stt") != "real":
                # A listener with nothing to transcribe into would hold the
                # microphone open forever. Say which stage is missing instead.
                logger.warning("voice listener not started: mic=%s stt=%s",
                               stages.get("mic"), stages.get("stt"))
                return

            # Pre-load STT model synchronously during boot so the background voice
            # thread does not freeze the main loop with heavy model I/O later.
            stt = getattr(orchestrator, "stt", None)
            if hasattr(stt, "_load_model"):
                try:
                    stt._load_model()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("stt pre-warmup warning: %s", exc)

            self.voice_service = VoiceService(
                orchestrator,
                reply_timeout_s=self.config.voice.timeout_s,
                retry_delay_s=0.01,
                # The robot leaves this much silence between its own sentences,
                # which is the only window in which a person can be told apart
                # from the microphone picking up the speaker. Read defensively
                # so a config that predates it still starts a voice.
                reply_gap_s=float(getattr(self.config.voice, "reply_gap_s", 0.3)),
                on_activity=self.status_set_voice,
                on_transcript=self.status_set_transcript,
                # Read defensively so a runtime that predates lip-sync (and the
                # bench stand-ins that mimic it) still starts its listener: the
                # cost is a still mouth, never a voice that will not run.
                on_speech=getattr(self, "status_set_speech", None),
            ).start()
            report_addressing(self.config.voice)
        except Exception as exc:  # noqa: BLE001 - voice is optional by design
            logger.warning("voice disabled: %s", exc)
            self.voice_service = None

    def _init_face_greeter(self) -> None:
        """Greet the people photographed in `person/`, if the config asks.

        Reads the shared `FrameStream` instead of opening a pipeline: two
        concurrent openers of this USB device have wedged the board before, so a
        second capture path here would be a boot fault rather than an
        optimisation. The stream is lazy on first grab, so the provider nudges
        it from the greeter's own thread instead of stalling the boot thread.
        """
        cfg = self.config.vision.face_greeting
        if not cfg.enabled:
            return
        if not self.mode.has_real_perception:
            # Same rule as the voice listener: a real camera is hardware, and a
            # dev run must not reach over the appliance that owns it.
            logger.info("face greeter not started in %s mode", self.mode.value)
            return
        camera = getattr(self.hardware, "camera", None)
        if camera is None:
            logger.warning("face greeter disabled: no camera backend")
            return
        try:
            from pathlib import Path

            from app.config.loader import get_project_root
            from app.perception.vision.faces import (
                FaceGreeter,
                FaceRegistry,
                Greeter,
            )

            root = Path(get_project_root())

            def _abs(value: str) -> str:
                path = Path(value).expanduser()
                return str(path if path.is_absolute() else root / path)

            registry = FaceRegistry(
                directory=_abs(cfg.reference_dir),
                detector_path=_abs(cfg.detector_model),
                recogniser_path=_abs(cfg.recogniser_model),
                threshold=cfg.threshold,
                detector_score=cfg.detector_score,
                area_tie_ratio=cfg.face_area_tie_ratio,
            )
            report = registry.load()
            if not registry.ready:
                logger.warning("face greeter disabled: %s skipped=%s",
                               registry.load_error, report.get("skipped"))
                return

            if self.voice_service is not None:
                # `announce`, never `reply`: a greeting is not the answer to a
                # request, and the turn machinery would either drop it or speak
                # it as the reply to whatever is asked next.
                speak = self.voice_service.announce
            else:
                def speak(text: str) -> None:
                    logger.info("greeting (voice unavailable): %s", text)

            def stream_provider():
                stream = getattr(camera, "stream", None)
                if stream is None and hasattr(camera, "grab"):
                    camera.grab()
                    stream = getattr(camera, "stream", None)
                return stream

            self.face_greeter = FaceGreeter(
                registry=registry,
                stream_provider=stream_provider,
                speak=speak,
                interval_s=cfg.interval_s,
                greeter=Greeter(
                    cooldown_s=cfg.cooldown_s,
                    reentry_s=cfg.reentry_s,
                    repeat_s=getattr(cfg, "repeat_s", 0.0),
                    greet_unknown=cfg.greet_unknown,
                    greeting_template=getattr(cfg, "greeting_template", None),
                ),
                # Read defensively, as `on_speech` is: a runtime without a status
                # board still greets, it just has no animated eyes to point.
                on_person=getattr(self, "status_set_person", None),
            ).start()
            logger.info("face greeter started: %d identities, threshold %.2f, %s",
                        report["identities"], cfg.threshold, report["faces_seen"])
        except Exception as exc:  # noqa: BLE001 - greetings are optional by design
            logger.warning("face greeter disabled: %s", exc)
            self.face_greeter = None

    def _init_patrol_observer(self) -> None:
        """Initialize the dual-camera patrolling observer and room commentary."""
        camera = getattr(self.hardware, "camera", None)
        if camera is None:
            return

        def stream_provider():
            stream = getattr(camera, "stream", None)
            if stream is None and hasattr(camera, "grab"):
                camera.grab()
                stream = getattr(camera, "stream", None)
            return stream

        def speak(text: str) -> None:
            if self.voice_service is not None:
                self.voice_service.announce(text)
            else:
                logger.info("patrol speech (voice unavailable): %s", text)

        face_reg = getattr(self.face_greeter, "registry", None) if self.face_greeter else None
        try:
            self.patrol_observer = PatrolObserver(
                stream_provider=stream_provider,
                face_registry=face_reg,
                speak=speak,
                interval_s=2.0,
                announcement_gap_s=12.0,
            )
            logger.info("patrol observer initialized")
        except Exception as exc:  # noqa: BLE001
            logger.warning("patrol observer disabled: %s", exc)
            self.patrol_observer = None

    def start_patrol(self) -> bool:
        """Activate dual-camera patrol mode with autonomous driving and commentary."""
        self.patrolling = True
        self._roam_operator_stopped = False
        self._roam_paused = False
        if self.roaming is not None and not self.roaming.is_active():
            self.roaming.start()
        if self.patrol_observer is not None:
            self.patrol_observer.start()
        logger.info("patrolling mode activated")
        return True

    def stop_patrol(self) -> None:
        """Deactivate patrol mode, stop observer, and halt wheels."""
        self.patrolling = False
        if self.patrol_observer is not None:
            self.patrol_observer.stop()
        if self.roaming is not None and self.roaming.is_active():
            self._roam_operator_stopped = True
            self.roaming.stop()
        self.submit(command=RobotCommand(kind=CommandKind.STOP))
        logger.info("patrolling mode deactivated")

    def _init_object_finder(self) -> None:
        """Initialize the 360-degree object finder and visual servoing controller."""
        camera = getattr(self.hardware, "camera", None)
        if camera is None:
            return

        def stream_provider():
            stream = getattr(camera, "stream", None)
            if stream is None and hasattr(camera, "grab"):
                camera.grab()
                stream = getattr(camera, "stream", None)
            return stream

        def speak(text: str) -> None:
            if self.voice_service is not None:
                self.voice_service.announce(text)
            else:
                logger.info("finder speech: %s", text)

        def submit_command(cmd: RobotCommand) -> object:
            return self.submit(cmd)

        def ultrasonic_provider():
            ultra = getattr(self.hardware, "ultrasonic", None)
            if ultra is not None and hasattr(ultra, "scan"):
                try:
                    return ultra.scan()
                except Exception:
                    return None
            return None

        face_reg = getattr(self.face_greeter, "registry", None) if self.face_greeter else None

        try:
            self.object_finder = ObjectFinder(
                stream_provider=stream_provider,
                submit_command=submit_command,
                ultrasonic_provider=ultrasonic_provider,
                face_registry=face_reg,
                speak=speak,
            )
            logger.info("object finder initialized")
        except Exception as exc:  # noqa: BLE001
            logger.warning("object finder disabled: %s", exc)
            self.object_finder = None

    def start_find(self, target: str) -> bool:
        """Activate object finding mode for target with 360 scan and approach."""
        if self.patrolling:
            self.stop_patrol()
        if self.roaming is not None and self.roaming.is_active():
            self._roam_operator_stopped = True
            self.roaming.stop()
        if self.object_finder is not None:
            self.object_finder.start(target)
            logger.info("object finding mode activated for: %r", target)
            return True
        return False

    def stop_find(self) -> None:
        """Stop object finding mode and halt wheels."""
        if self.object_finder is not None:
            self.object_finder.stop()
        self.submit(command=RobotCommand(kind=CommandKind.STOP))
        logger.info("object finding mode stopped")

    def _init_core_supervisor(self) -> None:
        """Initialize SHRESTH AI CORE: central supervisor, hardware manager,
        and system control center.

        The supervisor owns all module lifecycles. The hardware manager owns
        exclusive hardware resources. The control center provides module status
        and enable/disable controls.

        Existing subsystem instances created by RobotRuntime are passed to the
        module wrappers so no duplicate voice listeners, safety gates, motor
        links, or roaming controllers are created.
        """
        try:
            # Create the hardware manager and register known resources
            self.hardware_manager = HardwareManager()

            # Create the central supervisor
            self.supervisor = Supervisor(bus=self.bus)

            # Create the command arbiter - single authority for motor commands
            self.command_arbiter = CommandArbiter(bus=self.bus)

            # Collect existing subsystem instances created by RobotRuntime.
            # These are passed to module wrappers so the Supervisor manages
            # their lifecycle without creating duplicate subsystems.
            instances: dict[str, Any] = {}

            # SafetyGate is created and armed by build_controllers()
            if self.registry is not None and self.registry.motors is not None:
                motor_controller = self.registry.motors
                instances["motor"] = motor_controller
                # Inject the command arbiter into the motor controller so all
                # movement commands route through central arbitration.
                if self.command_arbiter is not None:
                    motor_controller.set_command_arbiter(self.command_arbiter)
                # Access the gate through the MotorService
                service = getattr(motor_controller, "service", None)
                if service is not None:
                    instances["safety"] = getattr(service, "gate", None)

            # RoamingController is created and possibly started by RobotRuntime
            if self.roaming is not None:
                instances["drive"] = self.roaming

            # Camera controller from the registry
            if self.registry is not None and self.registry.camera is not None:
                instances["camera"] = self.registry.camera

            # Ultrasonic array from hardware
            if self.hardware is not None and self.hardware.ultrasonic is not None:
                instances["sensors"] = self.hardware.ultrasonic

            # VoiceService is created by _init_voice() just before this call
            if self.voice_service is not None:
                instances["voice"] = self.voice_service

            # Register all standard modules with existing instances
            from app.core.module_registry import register_all_modules
            register_all_modules(self.supervisor, bus=self.bus, instances=instances)

            # Mark critical modules - safety and motor are required for operation
            self.supervisor.mark_critical("safety")
            self.supervisor.mark_critical("motor")
            # Optional modules
            self.supervisor.mark_optional("voice")
            self.supervisor.mark_optional("vision")
            self.supervisor.mark_optional("ai")
            self.supervisor.mark_optional("diagnostics")

            # Create the system control center
            persist_path = str(self.env.state_dir / "module_states.json")
            self.control_center = SystemControlCenter(
                supervisor=self.supervisor,
                bus=self.bus,
            )
            self.control_center.set_persistence_path(persist_path)

            # Start all auto-start modules in dependency order.
            # Modules whose instances already exist (voice, safety, motor,
            # drive) will have do_start() simply mark them as running.
            self.supervisor.start_all()

            logger.info(
                "SHRESTH AI CORE supervisor started with %d modules",
                len(self.supervisor._modules),
            )
        except Exception as exc:  # noqa: BLE001 - core is optional enhancement
            logger.warning("core supervisor initialization failed: %s", exc)
            self.supervisor = None
            self.hardware_manager = None
            self.control_center = None
            self.command_arbiter = None

    def _init_agent_worker(self) -> None:
        """Put the advisory LLM behind its own thread, if the config asks for it.

        `llm.enabled` stays off by default on the Pi 4B: loading qwen2.5vl:3b
        measured down to 175 MB free with the robot service, libcamera and vosk
        already running, which is close enough to the out-of-memory killer to be
        a hazard to the process that owns /dev/ttyACM0. When it is enabled the
        agent is still only consulted for utterances the deterministic planner
        already refused, so the rule-based path stays primary and the model
        stays advisory - it can never reach a motor except through submit().
        """
        if self.agent is None or not self.config.llm.enabled:
            return
        try:
            from app.ai.worker import AgentWorker

            self.agent_worker = AgentWorker(
                self.agent,
                self._agent_reply,
                memory_floor_mb=self.config.llm.memory_floor_mb,
            ).start()
            logger.info(
                "advisory AI worker started (model=%s floor=%d MB)",
                self.config.llm.model, self.config.llm.memory_floor_mb,
            )
        except Exception as exc:  # noqa: BLE001 - AI is optional by design
            logger.warning("AI worker disabled: %s", exc)
            self.agent_worker = None

    def _agent_reply(self, text: str, meta: dict[str, Any]) -> None:
        """Hand a finished model turn back to the voice thread to be spoken."""
        if meta.get("degraded"):
            # Truthfulness: this answer did not come from the model.
            logger.info("agent answered deterministically (reason=%s)",
                        meta.get("reason", ""))
        if self.voice_service is None:
            return
        if text:
            self.voice_service.reply(text)
            return
        # The model turn failed or produced nothing. This is a real turn that
        # was heard, so it must still end in speech - the repeat request.
        logger.warning("agent turn produced no answer; asking to repeat")
        self.voice_service.reply(NOT_UNDERSTOOD_SPEECH)

    def _agent_sentence(self, sentence: str) -> None:
        """Hand one streamed sentence to the voice thread to speak now.

        Runs on the AI worker thread while the same turn is still generating.
        """
        if self.voice_service is not None:
            self.voice_service.reply_fragment(sentence)

    def _is_motion_command(self, text: str, parsed: Any) -> bool:
        """Check if the utterance is a motion command (forward, reverse, etc.).

        Uses the same deterministic intent parser as _submit_voice_request so
        the routing decision is consistent.
        """
        try:
            intent = self.registry.ai.understand(text)
            return (intent is not None
                    and intent.action == "move"
                    and not looks_like_question(text))
        except Exception:  # noqa: BLE001
            return False

    def _request_agent(self, text: str) -> bool:
        """Give the advisory agent an utterance. Always answers something so
        the operator is never left in silence.

        Returns True when the agent owns the turn (or has spoken a fallback),
        so the caller stays quiet until an answer lands.
        """
        worker = self.agent_worker
        if worker is None or not self.config.llm.enabled:
            # No agent at all: still answer questions from the deterministic
            # layer so silence never reads as a dead robot.
            if self.voice_service is not None:
                self.voice_service.reply(
                    "मैं अभी उस बारे में सोच नहीं पाया। AI असिस्टेंट चालू नहीं है, "
                    "लेकिन मुझसे मेरी सेहत, बैटरी, सेंसर या स्थिति पूछिए।")
            return True
        if not worker.request(text, on_sentence=self._agent_sentence):
            logger.info("advisory AI skipped %r (%s)", text, worker.last_refusal)
            if self.voice_service is not None:
                self.voice_service.reply(
                    f"मैं अभी उस बारे में सोच नहीं पाया: {worker.last_refusal}. "
                    "मुझसे मेरी सेहत के बारे में पूछिए, मैं अपने ही सेंसर से जवाब दे "
                    "सकता हूँ।")
            return True
        if self.voice_service is not None:
            self.voice_service.expect_slow_reply(self.config.llm.agent_turn_timeout_s)
        return True

    def _wake_words(self) -> list[str]:
        """See `wake_words` - the names this runtime treats as an address."""
        return wake_words(self.config.voice)

    def _wake_forms(self) -> list[str]:
        """See `wake_forms` - the first-position mishearings it will accept."""
        return wake_forms(self.config.voice)

    def _leading_wake_form(self, text: str) -> str:
        """The wake form at the head of the transcript, or "" for none."""
        forms = self._wake_forms()
        if not forms:
            return ""
        head = (text or "").strip().lower().split()
        if not head:
            return ""
        first = head[0].strip(".,?!:;\"'")
        return first if first in forms else ""

    def _bare_motion_allowed(self, text: str, parsed: Any) -> bool:
        """True when a direction word on its own is treated as an order.

        Driven by `voice.bare_motion_words`, the exact short words the operator
        has agreed to speak without the name. Empty list means the name is always
        required. Whole-utterance is the whole of the safety argument: the
        recogniser turns room conversation into longer sentences, and "and then we
        moved forward" is a sentence about other people, not a command to this
        machine. The parser independently decides whether a listed word is a
        movement, so the list can narrow what drives and cannot widen it.
        """
        words = [str(word).strip().lower()
                 for word in (getattr(self.config.voice, "bare_motion_words",
                                      None) or [])]
        if not words:
            return False
        if parsed is None or parsed.kind is not CommandKind.MOVE:
            return False
        return CommandParser.is_bare_motion(text, words)

    def _is_order(self, text: str, parsed: Any) -> bool:
        """True when honouring this utterance would put the machine to work.

        Three deterministic authorities decide this - the imperative shape of the
        first word, the command grammar and the word-matching intent parser - and
        none of them is a model, so what counts as an order is a property of the
        sentence, not of a classifier's mood. Anything they all miss is something
        the robot can only *talk* about, and talking needs no address. A question
        is never an order: "can you move forward" asks about a movement, and the
        planner route below already keeps it out of the wheels.
        """
        if looks_like_question(text):
            return False
        if _IMPERATIVE_ORDER_RE.match((text or "").strip()):
            return True
        if parsed is not None:
            return parsed.kind in (CommandKind.MOVE, CommandKind.FORWARD_SIDE,
                                   CommandKind.MISSION)
        try:
            intent = self.registry.ai.understand(text)
        except Exception:  # noqa: BLE001 - an unreadable utterance is not an order
            return False
        return bool(intent is not None and intent.action in ("move", "mission"))

    def _handle_voice_requests(self) -> None:
        """Turn finished speech into commands, on the loop that owns serial I/O.

        The microphone never blocks this thread: `VoiceService` listens elsewhere
        and hands over text that is already transcribed.

        Ambient noise transcribes into plausible sentences, so an utterance is
        only acted on when it carries the wake word. "Stop" is the exception:
        halting is always safe, so it never needs permission. Without this gate
        a conversation in the room would drive the mission planner.
        """
        service = self.voice_service
        if service is None:
            return
        wakes = self._wake_words()
        for text in service.drain_requests():
            # A newly heard question replaces the one still being answered. The
            # worker abandons its turn at its next sentence (in flight) or drops
            # it unseen (queued), and the voice thread stops the old speech, so
            # the operator is never left waiting behind an answer he has already
            # moved on from. Measured live 2026-11-23: a question asked during a
            # 15 s model turn waited for it instead of replacing it.
            if self.agent_worker is not None:
                self.agent_worker.interrupt()
            service.supersede_turn()
            parsed = service.voice.parse_command(text)
            stop_fn = getattr(self, "_is_stop_utterance", is_stop_utterance)
            is_stop = stop_fn(text, parsed)
            if is_stop:
                # "Stop" outranks everything: an operator who says stop while the
                # robot is talking, moving, or roaming must be obeyed instantly.
                logger.info("voice: INSTANT STOP requested by %r", text)
                if hasattr(service, "cancel_speaking"):
                    service.cancel_speaking()
                was_patrolling = getattr(self, "patrolling", False)
                if was_patrolling:
                    self.stop_patrol()
                    service.reply("Stopping patrolling mode.")
                    continue
                was_finding = getattr(self, "object_finder", None)
                if was_finding is not None and was_finding.is_active():
                    self.stop_find()
                    service.reply("Stopping object finding.")
                    continue
                self._roam_operator_stopped = True
                roaming_obj = getattr(self, "roaming", None)
                roaming_was_active = roaming_obj is not None and roaming_obj.is_active()
                if roaming_obj is not None:
                    roaming_obj.stop()
                self.submit(command=RobotCommand(
                    kind=CommandKind.STOP, payload={"text": text}))
                if roaming_was_active:
                    service.reply("Stopping autodrive mode.")
                else:
                    service.reply("रोक दिया।")
                continue
            utterance = text

            # Dual-camera patrolling mode: "petrol", "patrol", "petro", "pet"
            patrol_cmd = parse_patrol_command(utterance)
            if patrol_cmd is not None:
                want_active, reason = patrol_cmd
                if want_active and self.roaming is None:
                    service.reply("ड्राइव सिस्टम उपलब्ध नहीं है। गश्त शुरू नहीं कर सकता।")
                elif want_active and not self.config.motion_ready:
                    logger.info("voice patrol refused (drive not ready): %s", text)
                    service.reply(MOTION_NOT_READY_SPEECH)
                elif want_active:
                    if self.state.state is RobotState.ESTOP:
                        ok, msg = self.recover_estop(source="voice")
                        if not ok:
                            logger.warning("voice patrol could not clear e-stop: %s", msg)
                            service.reply("Cannot start patrol. Emergency stop is active.")
                            continue
                        logger.info("voice patrol auto-cleared e-stop: %s", msg)
                    self.start_patrol()
                    service.reply(
                        "Starting patrolling mode. Monitoring with upper and lower cameras."
                    )
                    logger.info("voice: patrol activated by %r (%s)", text, reason)
                else:
                    self.stop_patrol()
                    service.reply("Stopping patrolling mode.")
                    logger.info("voice: patrol deactivated by %r (%s)", text, reason)
                continue

            # Object finding mode: "find bottle", "find box", "go to the door", etc.
            find_cmd = parse_find_command(utterance)
            if find_cmd is not None:
                want_start, target, reason = find_cmd
                if want_start:
                    if not self.config.motion_ready:
                        logger.info("voice find refused (drive not ready): %s", text)
                        service.reply(MOTION_NOT_READY_SPEECH)
                    else:
                        if self.state.state is RobotState.ESTOP:
                            ok, msg = self.recover_estop(source="voice")
                            if not ok:
                                service.reply(
                                    "Cannot start object finding. Emergency stop is active."
                                )
                                continue
                        self.start_find(target)
                        logger.info("voice: find activated for %r (%s)", target, reason)
                else:
                    self.stop_find()
                    service.reply("Stopping object finding.")
                    logger.info("voice: find stopped (%s)", reason)
                continue

            # Autonomous roaming: "drive" alone (no wake word needed) starts
            # continuous roaming. Hindi always wins over English.
            roaming_cmd = None
            parse_fn = getattr(self, "_parse_roaming_command", None)
            if parse_fn is not None:
                roaming_cmd = parse_fn(utterance)
            if roaming_cmd is not None:
                want_active, reason = roaming_cmd
                if want_active and self.roaming is None:
                    service.reply("ड्राइव सिस्टम उपलब्ध नहीं है। स्वायत्त भ्रमण "
                                  "शुरू नहीं कर सकता।")
                elif want_active and not self.config.motion_ready:
                    # Roaming is a drive mission. Starting it while the drive
                    # is declared not ready would leave a controller ticking
                    # against a disarmed gate, refusing every step.
                    logger.info("voice roaming refused (drive not ready): %s", text)
                    service.reply(MOTION_NOT_READY_SPEECH)
                elif want_active:
                    # If robot was in ESTOP (e.g. from an earlier transient watchdog),
                    # attempt recovery so voice command can immediately execute.
                    if self.state.state is RobotState.ESTOP:
                        ok, msg = self.recover_estop(source="voice")
                        if not ok:
                            logger.warning("voice autodrive could not clear e-stop: %s", msg)
                            service.reply("Cannot start. Emergency stop is active.")
                            continue
                        logger.info("voice autodrive auto-cleared e-stop: %s", msg)

                    self._roam_operator_stopped = False
                    self._roam_paused = False
                    self.roaming.start()
                    service.reply("Starting autodrive mode.")
                    logger.info("voice: autodrive activated by '%s' (%s)", text, reason)
                else:
                    self._roam_operator_stopped = True
                    self.roaming.stop()
                    self.submit(command=RobotCommand(
                        kind=CommandKind.STOP, payload={"text": text}))
                    service.reply("Stopping autodrive mode.")
                    logger.info("voice: autodrive deactivated by '%s' (%s)", text, reason)
                continue

            if wakes:
                named = is_stop or any(w in text.lower() for w in wakes)
                if not named and not is_stop:
                    form = self._leading_wake_form(text)
                    if form:
                        # The name was said; the recogniser printed an English
                        # word in its place. Drop that word, keep the request.
                        logger.info("voice wake form %r heard for %r", form, text)
                        parts = text.split(None, 1)
                        utterance = parts[1].strip() if len(parts) > 1 else ""
                        named = True
                        # Re-parse the stripped utterance so intent matches
                        try:
                            parsed = service.voice.parse_command(utterance)
                        except Exception:  # noqa: BLE001
                            parsed = None
                if not named and not is_stop:
                    # Not addressed with wake word. Answer anyway - the robot
                    # should respond to everything it hears, not just wake-worded
                    # speech. If it's a bare motion word, drive. Otherwise let
                    # the deterministic answerer or AI model respond.
                    if self._bare_motion_allowed(text, parsed):
                        logger.info("voice bare motion word drives: %s", text)
                        named = True
                    elif self._is_order(text, parsed):
                        logger.info("voice order without wake word: %s", text)
                        if len(text.split()) <= _BARKED_ORDER_WORD_LIMIT:
                            # Short barked order without name - answer anyway,
                            # asking for the name politely.
                            service.reply("पहले मेरा नाम बुलाइए, फिर बताइए "
                                          "क्या करना है।")
                        else:
                            # Longer sentence without wake word - still answer,
                            # don't ignore.
                            service.reply("मैंने सुना, लेकिन आपका नाम नहीं लिया। "
                                          "कृपया मेरा नाम लेकर बोलिए।")
                        continue
                    elif not looks_like_ask(text):
                        # A statement is still something the operator said. Do not
                        # answer it with a canned list of topics: fall through so
                        # "hello" reaches the greeting answer and anything else
                        # reaches the model. Measured 2026-11-23, an unaddressed
                        # "hello" was being answered with "ask me my name, battery
                        # or sensors" and read as the robot ignoring the person.
                        logger.info("voice statement, answering: %s", text)
                if named:
                    for word in wakes:
                        utterance = re.sub(re.escape(word), "", utterance,
                                           flags=re.IGNORECASE).strip()
                    # Re-parse after wake-word removal so intent matches the
                    # actual request (not the name that preceded it).
                    try:
                        parsed = service.voice.parse_command(utterance)
                    except Exception:  # noqa: BLE001
                        parsed = None
            if not utterance and not is_stop:
                if wakes:
                    # The operator got the robot's attention and nothing else.
                    # Answering the name is what makes it usable: silence here
                    # reads as a dead microphone and the person stops talking to
                    # it. Measured 2026-10-16: a bare wake word was heard
                    # ("voice heard: hello") and nothing was ever spoken.
                    service.reply("जी, मैं सुन रहा हूँ।")
                continue

            # Stop command outranks everything - halt immediately.
            if is_stop:
                result = self.submit(command=RobotCommand(
                    kind=CommandKind.STOP, payload={"text": utterance}))
                service.reply("रोक दिया।")
                continue

            # While the operator declares the drive system not ready the gate is
            # disarmed, so a plan could only fail at its first step and latch a
            # fault mid-demo. Refuse here, before the planner is asked: `submit`
            # refusing later is not enough, because the mission would already
            # have been planned against a chassis that cannot move. Stop above
            # is exempt - halting is always safe.
            if not self.config.motion_ready and (
                    self._is_motion_command(utterance, parsed)
                    or self._is_order(utterance, parsed)):
                logger.info("voice motion request refused (drive not ready): %s",
                            utterance)
                service.reply(MOTION_NOT_READY_SPEECH)
                continue

            # Motion commands (forward, etc.) go through the deterministic
            # drive chain, never the language model.
            if not is_stop and self._is_motion_command(utterance, parsed):
                result = self._submit_voice_request(utterance)
                if result.motion_refused:
                    logger.info("voice motion request refused: %s",
                                utterance)
                    service.reply(MOTION_DISABLED_SPEECH)
                elif result.command.kind in (CommandKind.MOVE,
                                              CommandKind.FORWARD_SIDE):
                    service.reply(self._motion_speech(result))
                else:
                    service.reply(result.detail if result.ok
                                  else f"मैं यह नहीं कर सकता। {result.detail}")
                continue

            # Mission commands (go to the kitchen, patrol, etc.) route through
            # the deterministic mission planner, not the language model.
            if not is_stop and self._is_order(utterance, parsed):
                result = self._submit_voice_request(utterance)
                if result.motion_refused:
                    # The submit guard refused because this build has no motor
                    # link. That is a hardware truth, not a mission detail, and
                    # the operator hears the same sentence for a MOVE.
                    logger.info("voice mission refused for want of motors: %s",
                                utterance)
                    service.reply(MOTION_DISABLED_SPEECH)
                else:
                    service.reply(result.detail if result.ok
                                  else f"मैं यह नहीं कर सकता। {result.detail}")
                continue

            # Deterministic answerer: battery, sonar, status, identity, etc.
            if not is_stop and self._answer_voice_request(service, utterance):
                continue

            # Advisory AI model: answers anything the deterministic layer
            # cannot. Always gets a turn - never leaves silence.
            if self._request_agent(utterance):
                continue

            # Final fallback: the robot always has something to say.
            logger.info("voice ask unanswered by anyone: %s", utterance)
            service.reply(NOT_UNDERSTOOD_SPEECH)

    def _submit_voice_request(self, utterance: str) -> CommandResult:
        """Route a spoken request to the command it actually is.

        A movement order and a mission are different things, and until now the
        voice path could only say "mission". "forward" was handed to the planner
        as a mission *named* `forward`, which it does not know, so the operator
        got `mission refused` and the language model took a turn about a request
        the deterministic chain was never asked to satisfy.

        The routing adds no authority: the MOVE this returns goes through the
        same `CommandValidator`, `SafetyGate`, ESP32 clamp and watchdog as a
        bench script does, and a direction it cannot honour (a turn) is refused
        by name rather than answered with a sentence.
        """
        try:
            intent = self.registry.ai.understand(utterance)
        except Exception:  # noqa: BLE001 - a failed parse stays a mission ask
            logger.warning("voice intent parse failed: %s", utterance, exc_info=True)
            intent = None
        if (intent is not None and intent.action == "move"
                and not looks_like_question(utterance)):
            return self.submit(command=RobotCommand(
                kind=CommandKind.MOVE,
                payload={"direction": intent.target, "text": utterance}))
        return self.submit(command=RobotCommand(
            kind=CommandKind.MISSION, payload={"text": utterance}))

    _is_stop_utterance = staticmethod(is_stop_utterance)

    def _parse_roaming_command(self, utterance: str) -> tuple[bool, str] | None:
        """Parse a spoken request for autonomous roaming activation/deactivation.

        Returns (want_active, reason) or None when the utterance is not a
        roaming command.

        Language priority: Hindi always wins over English. If both a Hindi
        keyword and an English keyword are present in the same utterance, the
        Hindi keyword decides. This matches the operator's rule that Hindi is
        always the preferred language on this robot.
        """
        text = utterance.lower().strip()

        # Stop words in English and Hindi
        is_stop_word = any(s in text for s in ("stop", "halt", "रोक", "रोको", "बंद", "pause"))

        # Check for DART / autodrive voice commands (English + Hindi):
        words = set(re.findall(r"\b\w+\b", text))
        dart_synonyms = {
            "dart", "darts", "dark", "dot", "art", "chart", "tard", "part",
            "cart", "start", "tar", "tart", "heart", "hard", "yard",
            "autodrive", "drive",
            # "go" and phonetic mishearings from Vosk ("goal", "that goal", "by goalie")
            "goal", "goals", "goalie", "go", "going", "chalo", "chal", "badho",
        }
        dart_phrases = (
            "that goal", "by goalie", "by goalie and", "dart go", "let's go",
            "lets go", "go ahead", "just go",
        )
        has_dart = (
            bool(words & dart_synonyms)
            or any(phrase in text for phrase in dart_phrases)
            or "dart" in text or "d art" in text or "auto drive" in text
            or "autodrive" in text or "डार्ट" in text or "डार्क" in text or "डॉट" in text
        )

        # Do not steal discrete directional commands (e.g. "go left", "go back")
        directional_words = {"left", "right", "back", "backward", "reverse"}
        has_direction = bool(words & directional_words)
        has_explicit_roam = any(
            k in text for k in ("roam", "auto", "drive", "dart", "dark")
        )
        if has_direction and not has_explicit_roam:
            has_dart = False

        if has_dart:
            if is_stop_word:
                return False, "voice: dart autonomous mode stop"
            return True, "voice: dart autonomous mode start"

        # Hindi keywords (highest priority — checked first)
        hindi_activate = any(k in text for k in (
            "स्वायत्त शुरू", "भ्रमण शुरू", "चलना शुरू",
        ))
        hindi_deactivate = any(k in text for k in (
            "स्वायत्त रोक", "भ्रमण रोक", "रोक दो",
        ))

        # English keywords (lower priority — only used if no Hindi keyword)
        english_activate = any(k in text for k in (
            "start roaming", "start autonomous", "autonomous on",
            "roaming start", "drive", "driving on",
        ))
        english_deactivate = any(k in text for k in (
            "stop roaming", "stop autonomous", "autonomous off",
            "roaming stop", "stop driving",
        ))

        # Decide: Hindi wins if present
        if hindi_activate and not hindi_deactivate:
            return True, "voice: autonomous roaming start (hindi)"
        if hindi_deactivate and not hindi_activate:
            return False, "voice: autonomous roaming stop (hindi)"
        # Fall back to English only when no Hindi keyword was spoken
        if english_activate and not english_deactivate:
            return True, "voice: autonomous roaming start (english)"
        if english_deactivate and not english_activate:
            return False, "voice: autonomous roaming stop (english)"
        return None

    @staticmethod
    def _command_direction(cmd: RobotCommand) -> str:
        """Which way a movement command points the chassis, in watch vocabulary.

        A spoken order carries a word; a bench or script command carries numbers.
        An arc counts as `forward`, because what the front beams have to answer
        for is the bow travelling into them either way.
        """
        word = str(cmd.payload.get("direction", "")).strip().lower()
        if word in (FORWARD, BACKWARD, "left", "right"):
            return word
        linear = float(cmd.payload.get("linear_mps", 0.0) or 0.0)
        return BACKWARD if linear < 0.0 else FORWARD

    def _motion_speech(self, result: CommandResult) -> str:
        """What a movement order is answered with, from the reading it got.

        Approval names the clearance measured in the direction being travelled,
        so "I am going forward" is a statement about a checked bench rather than a
        polite noise. Refusal says which channel refused and how far it read, and
        when the refusal was not about obstacles at all (a lost heartbeat, a low
        battery, a disarmed gate) the gate's own words are spoken instead of an
        invented obstacle.
        """
        direction = self._command_direction(result.command)
        scan, age = self.drive_scan(fresh=True)
        if result.ok:
            return self.drive_watch.confirm(scan, direction, age)
        reading = self.drive_watch.reading(scan, direction, age)
        logger.info("motion refused (%s): gate said %r, sonar says %r",
                    direction, result.detail, reading.reason)
        return self.drive_watch.explain(scan, direction, age, result.detail)

    def _answer_voice_request(self, service: Any, utterance: str) -> bool:
        """Let the deterministic answerer take an utterance. True means it spoke.

        `SpokenAnswerer` returns None for anything it does not recognise, so a
        real command still falls through to the planner and, if configured, the
        advisory model. Nothing here can move the robot: it only ever speaks.
        """
        answerer = self.answerer
        if answerer is None:
            return False
        answer = answerer.answer(utterance)
        if answer is None:
            return False
        logger.info("voice answered (%s): %s", answer.topic, answer.text)
        service.reply(answer.text)
        return True

    def _handle_ui_commands(self) -> None:
        """Run UI requests queued by the socket thread, on the main loop.

        Halt requests bypass command validation: stopping is a deterministic,
        always-available path, so a touchscreen e-stop must not be refused
        because the state machine has not reached READY yet. `clear_estop` is
        accepted too, but it is not privileged - it runs through
        `recover_estop()`, which verifies the ESP32's live fault flags and can
        say no. The UI can never ask for motion.
        """
        if self.status_feed is None:
            return
        for message in self.status_feed.drain_commands():
            kind = message.get("cmd")
            if kind == "estop":
                logger.warning("touchscreen e-stop requested")
                self._clear_move_hold("touchscreen e-stop")
                self._abort_drive_manoeuvre("touchscreen e-stop")
                self.registry.motors.emergency_stop("ui", "touchscreen e-stop")
                self.watchdogs.command.disarm()
                try:
                    self.state.enter_estop("touchscreen e-stop")
                except Exception:  # noqa: BLE001 - already latched is fine
                    logger.debug("state already e-stopped", exc_info=True)
                self.last_ui_action = "E-STOP engaged from the touchscreen"
            elif kind == "stop":
                self._clear_move_hold("touchscreen stop")
                self._abort_drive_manoeuvre("touchscreen stop")
                self.registry.motors.stop()
                self.watchdogs.command.disarm()
                self.last_ui_action = "Motion stopped from the touchscreen"
            elif kind == "say":
                # The only way to test lip-sync is to make the face say something
                # while a probe watches the panel. It goes through the same
                # announcement queue a greeting uses, so the audio, the envelope
                # and the viseme track are the real pipeline, not a stub.
                text = str(message.get("text") or "").strip()
                voice = getattr(self, "voice_service", None)
                if text and voice is not None:
                    voice.announce(text)
                    self.last_ui_action = f"Spoken from the panel: {text[:40]}"
                elif text:
                    self.last_ui_action = "Voice is unavailable, nothing spoken"
            elif kind == "clear_estop":
                ok, detail = self.recover_estop(source="touchscreen")
                # The refusal reason is what the operator sees. A failed clear
                # must never look like a successful one on the screen.
                self.last_ui_action = detail
                logger.warning("touchscreen e-stop clear %s: %s",
                               "accepted" if ok else "refused", detail)
            elif kind in ("drive", "start_roaming"):
                if self.roaming is not None:
                    self.roaming.start()
                    self.last_ui_action = "Autonomous roaming started"
                    logger.info("roaming started from status socket command")
            elif kind in ("stop_roaming", "pause_roaming"):
                if self.roaming is not None:
                    self.roaming.stop()
                    self.last_ui_action = "Autonomous roaming stopped"
                    logger.info("roaming stopped from status socket command")

    def shutdown(self, clean: bool = True, reason: str = "shutdown requested") -> None:
        if not self._started:
            return
        self._shutdown_requested = True
        logger.info("graceful shutdown: %s", reason)
        shutdown_start = time.monotonic()
        self._clear_move_hold("shutdown")
        self._abort_drive_manoeuvre("shutdown")
        try:
            self.watchdogs.disarm_all()
        finally:
            if self.status_feed is not None:
                self.status_feed.stop_prober()
            if self.status_server is not None:
                try:
                    self.status_server.stop()
                except Exception:  # noqa: BLE001 - shutdown is best-effort
                    logger.exception("status server failed to stop")
                self.status_server = None
            # Shutdown AI agent first (it may have pending tool calls)
            if self.agent is not None:
                try:
                    self.agent = None
                    logger.info("AI agent stopped")
                except Exception:  # noqa: BLE001
                    logger.exception("AI agent shutdown failed")
            if self.agent_worker is not None:
                self.agent_worker.stop()
                self.agent_worker = None
            if self.face_greeter is not None:
                # Stop before voice: a watcher that outlives the speaker would
                # queue a greeting into a shut-down listener thread.
                self.face_greeter.stop()
                self.face_greeter = None
            if self.patrol_observer is not None:
                self.patrol_observer.stop()
                self.patrol_observer = None
            if self.object_finder is not None:
                self.object_finder.stop()
                self.object_finder = None
            # If supervisor is active, let it manage all module shutdowns
            # (voice, motor, safety, etc.) to avoid duplicate cleanup calls.
            # RobotRuntime only handles non-supervised components directly.
            if self.supervisor is not None:
                self.supervisor.stop_all()
            else:
                # Without supervisor, RobotRuntime directly manages components.
                if self.voice_service is not None:
                    self.voice_service.stop()
                    self.voice_service = None
                self.registry.safe_shutdown()
            try:
                self.state.enter_shutdown(reason)
            except Exception:  # noqa: BLE001 - state already terminal/invalid edge
                logger.warning("state machine could not enter shutdown (%s)", reason)
            self.app.stop()
            try:
                self.state_store.record_shutdown(
                    clean=clean, reason=reason,
                    shutdown_duration_s=time.monotonic() - shutdown_start)
            except Exception as exc:  # noqa: BLE001
                logger.error("could not persist shutdown state: %s", exc)
            self._started = False
        logger.info("shutdown complete (clean=%s)", clean)

    # -- main loop -------------------------------------------------------- #

    def _arm_heartbeat_watchdog(self, *, now: float) -> None:
        """Start the heartbeat clock once, on the ESP32's first contact."""
        watchdog = self.watchdogs.heartbeat
        if watchdog.armed:
            return
        watchdog.arm()
        self._heartbeat_deadline = now
        logger.info("esp32 heartbeat watchdog armed (first contact)")

    def _yield_to_operator(self, reason: str) -> None:
        """Take autonomous roaming off the wheel for an operator command.

        The arbiter already refuses a roaming frame while an operator lease is
        live, but that lease ends with the hold - and the next roaming tick
        would then drive the robot again the instant the operator's own drive
        stopped. Measured on this loop: an operator STOP was followed by a
        roaming reverse 3 cm behind the halt frame. A human command takes the
        wheel until roaming is started again explicitly ("drive").
        """
        self._roam_operator_stopped = True
        if self.roaming is not None and self.roaming.is_active():
            self.roaming.stop()

    def _clear_move_hold(self, reason: str) -> None:
        """Forget the held velocity. Does not touch the wheels - the caller says
        whether a halt is owed, because a gate veto has already braked."""
        self._forward_side_speeds = {"left": 0.0, "right": 0.0}
        if self._move_hold is None:
            return
        self._move_hold = None
        self._move_hold_left_s = 0.0
        self._move_hold_stop_at = None
        # Release only the operator's arbiter lease (the hold is submitted as
        # source="operator"). Releasing every lease here would also end roaming
        # or navigation authority that this hold never took.
        arbiter = getattr(self, "command_arbiter", None)
        registry = getattr(self, "registry", None)
        if arbiter is not None and registry is not None:
            registry.motors.complete_active_command("operator")
        logger.info("move hold ended (%s)", reason)

    def _cruises(self, target: LinearAngular) -> bool:
        """Is this a straight-ahead drive that runs on its sonar instead of a clock?

        Forward only. The one number the operator asked to drive up to is a front
        clearance, and it is the gate that owns it (`ultrasonic.front_clearance_cm`,
        re-read on every frame of the hold) - a second distance test here would
        just be a second authority that can disagree with the collision authority.
        """
        return target.linear_mps > 0.0 and target.angular_rps == 0.0

    def _step_move_hold(self, tick_s: float) -> None:
        """Re-issue the held velocity for one scheduler step.

        A single `set_velocity` is one MOTOR frame, and the frame the controller
        produces first is the first step of its acceleration ramp - so a spoken
        "forward" that sent one frame would send duty 6 and stop there, and the
        robot would sit still while reporting success. The same re-issue-per-
        cycle shape the patrol stepper uses is what actually reaches the duty a
        request names.

        Nothing here bypasses a safety layer: every frame goes through
        `MotorService` -> `DeterministicMotionController` -> `SafetyGate` -> link,
        the gate re-judges sonar, e-stop and arm state on each one, and the
        command watchdog keeps the deadline it was armed with at submit time
        (never re-armed here - a loop that feeds its own watchdog is not
        watched).

        What ends the drive is therefore a measurement, not a clock. A
        straight-ahead hold asks for the same velocity on every tick until either
        the gate refuses a frame (the front sonar reached
        `ultrasonic.front_clearance_cm`, and `MotorService` braked on that frame)
        or `commands.cruise_max_s` of wall clock has passed with the way still
        clear. Turns and reverse stay bounded by `move_duration_s`: the gate's
        collision authority is a front clearance, the rear is one beam, and a
        pivot has no single reading this loop could end on that the gate is not
        already judging per frame.
        """
        target = self._move_hold
        if target is None:
            return
        if self.state.state is not RobotState.READY:
            # The robot left the ready state (e-stop, fault, shutdown) while a
            # drive was running. Whatever halted it owns the wheels now.
            self._clear_move_hold(f"state is {self.state.state.value}")
            return
        if self._move_hold_stop_at is None:
            self._move_hold_left_s -= max(0.0, tick_s)
            ended, end_reason = self._move_hold_left_s <= 0.0, "duration elapsed"
        else:
            ended = time.monotonic() >= self._move_hold_stop_at
            end_reason = "cruise window elapsed"
        if ended:
            self._clear_move_hold(end_reason)
            self.registry.motors.stop()
            self.watchdogs.command.disarm()
            logger.info("move hold finished (%s); commanded a halt", end_reason)
            return
        try:
            decision = self.registry.motors.set_velocity(target, dt=tick_s)
        except Exception as exc:  # noqa: BLE001 - an ambiguous refresh must halt
            self._watchdog_estop(f"held motor command failed: {exc}")
            logger.critical("move hold failed; e-stop latched: %s", exc)
            return
        if not decision.approved:
            # `MotorService` already sent the brake for a veto, so stopping again
            # would only add a frame. Drop the intent so a blocked request cannot
            # spend one refused frame every tick.
            self._clear_move_hold(f"gate refused: {decision.reason}")
            self.watchdogs.command.disarm()
            logger.warning("move hold stopped by the gate: %s", decision.reason)
            self._on_drive_refusal(target, decision.reason)

    # -- real-time drive watch --------------------------------------------- #

    def drive_scan(self, *, fresh: bool = False) -> tuple[UltrasonicScan | None,
                                                          float]:
        """The newest four-channel scan, and how old it is.

        `fresh` asks for one new sample instead of the cached one, because a
        decision about where to drive next must not be made from the frame that
        was read *before* the manoeuvre moved the chassis. One poll costs a
        serial round trip on this thread - which is why it is asked for at a
        decision and never on a tick.
        """
        if fresh:
            try:
                self.health.sample()
            except Exception:  # noqa: BLE001 - a lost sample is an unknown bench
                logger.warning("drive watch: sonar re-sample failed", exc_info=True)
        age = self.drive_watch.age_s(self.health.last_scan_ts, time.time())
        return self.health.last_scan, age

    def _speak_drive(self, text: str) -> None:
        """Say one drive sentence without ever blocking the loop that owns serial.

        `announce` pumps the TTS queue on the calling thread, and a sentence costs
        seconds on this board. Spoken from `tick` that would delay the ESP32
        heartbeat inside the watchdog's own window - the robot would e-stop
        itself for talking. `reply` is not usable here either: the microphone turn
        that ordered the drive has long since timed out, and a reply handed to a
        finished turn is dropped rather than spoken.

        Bounded by repetition, not by the clock: a refusal is answered by dropping
        the held velocity, so one veto is one sentence rather than one per tick,
        and an identical sentence is not repeated inside `drive.speech_gap_s`. Two
        *different* sentences in a row are the operator's own timeline - obstacle,
        then backing away - and the announcement queue serialises them, so a
        minimum gap would only be able to eat the second one.
        """
        text = (text or "").strip()
        if not text or self.voice_service is None:
            if text and self.voice_service is None:
                logger.info("drive speech (no voice service): %s", text)
            return
        now = time.monotonic()
        gap = self.config.drive.speech_gap_s
        if now - self._drive_speech_at.get(text, -1e9) < gap:
            logger.debug("drive speech deduplicated: %s", text)
            return
        self._drive_speech_at = {k: v for k, v in self._drive_speech_at.items()
                                 if now - v < gap}
        self._drive_speech_at[text] = now
        announce = self.voice_service.announce
        threading.Thread(target=announce, args=(text,), daemon=True,
                         name="drive-announce").start()

    def _on_drive_refusal(self, target: LinearAngular, reason: str) -> None:
        """What the sonars say about a drive the gate just refused, out loud.

        Called from `_step_move_hold` after the brake has already gone out, so
        nothing here can delay a stop by one tick. The veto stays the veto: this
        reads the same channels the gate read and then asks whether the chassis
        can legally go anywhere else.

        The refusal and the response are spoken as ONE sentence. They are one
        event for the operator, and two announcements in a row would be dropped
        by the rate limit below - the robot would say "obstacle, I stopped" and
        never say that it was backing up.
        """
        if not self.drive_watch.enabled:
            return
        direction = BACKWARD if target.linear_mps < 0.0 else FORWARD
        if self._drive_manoeuvre is not None:
            # A manoeuvre step the gate refused. Say the reason and finish; an
            # obstacle response that keeps trying is autonomy nobody asked for.
            phase = self._drive_manoeuvre.phase
            self._abort_drive_manoeuvre(f"{phase} refused: {reason}")
            scan, age = self.drive_scan(fresh=True)
            self._speak_drive(self.drive_watch.explain(scan, direction, age, reason))
            return
        if self.state.state is not RobotState.READY:
            return
        scan, age = self.drive_scan(fresh=True)
        speech = self.drive_watch.explain(scan, direction, age, reason)
        choice = self.drive_watch.choose(scan, direction, age)
        if choice.moves:
            speech = f"{speech} {choice.speech}"
        self._speak_drive(speech)
        if not choice.moves:
            logger.info("drive watch: %s; no reorient available", choice.reason)
            self._abort_drive_manoeuvre(choice.reason)
            return
        self._begin_drive_phase(choice, direction)

    def _begin_drive_phase(self, choice: Any, origin: str) -> bool:
        """Command one step of the reorient, through the normal submit path.

        The step is a MOVE exactly like the operator's own: validator, then
        `SafetyGate`, then the ESP32 clamp, then the command watchdog. A manoeuvre
        gets no privileged route to the wheels, and if the gate refuses the step
        the refusal comes back here and the robot stops and says so.

        There is no attempt counter, because the shape bounds it: a step is only
        started while nothing else is manoeuvring, the reverse phase hands over to
        the resume phase once, and any veto that lands during either one ends the
        whole response. A robot that cannot get out of a corner stops trying after
        one try and says that, rather than circling forever.
        """
        seconds = self.drive_watch.phase_s(choice.direction)
        result = self.submit(command=RobotCommand(
            kind=CommandKind.MOVE,
            payload={"direction": choice.direction, "text": f"drive-watch:{origin}"}))
        if not result.ok:
            logger.info("drive watch step refused (%s): %s", choice.direction,
                        result.detail)
            return False
        self._drive_manoeuvre = DriveManoeuvre(
            origin=origin,
            phase="reverse" if choice.direction == BACKWARD else "resume",
            direction=choice.direction,
            left_s=seconds,
            hard_deadline=time.monotonic() + seconds + 2.0,
        )
        logger.info("drive watch: %s for %.1fs (%s)", choice.direction, seconds,
                    choice.reason)
        return True

    def _abort_drive_manoeuvre(self, reason: str) -> None:
        if self._drive_manoeuvre is None:
            return
        logger.info("drive watch manoeuvre ended (%s)", reason)
        self._drive_manoeuvre = None

    def _step_drive_watch(self, tick_s: float) -> None:
        """Finish a reorient step when its window ends.

        Steps are bounded by time because there is no odometry on this chassis:
        the gate, not this loop, decides how close a wall may get, and this only
        decides how long the robot keeps trying a direction it chose.
        """
        manoeuvre = self._drive_manoeuvre
        if manoeuvre is None:
            return
        if self.state.state is not RobotState.READY:
            self._abort_drive_manoeuvre(f"state is {self.state.state.value}")
            return
        now = time.monotonic()
        manoeuvre.left_s -= max(0.0, tick_s)
        if manoeuvre.left_s > 0.0 and now < manoeuvre.hard_deadline:
            return
        overrun = now >= manoeuvre.hard_deadline and manoeuvre.left_s > 0.0
        # End the step the way a finished hold ends: the brake goes out through the
        # same motor service, and the command watchdog is disarmed rather than left
        # to latch on a drive nobody is asking for. Not a STOP command: that would
        # read as the operator halting the robot and would cancel the manoeuvre
        # before the next direction could be chosen from the fresh reading.
        phase = manoeuvre.phase
        self._clear_move_hold(f"drive-watch {phase} window ended")
        self.registry.motors.stop()
        self.watchdogs.command.disarm()
        if overrun:
            self._abort_drive_manoeuvre(f"{manoeuvre.direction} step outlived "
                                        "its deadline")
            return
        if phase != "reverse":
            self._abort_drive_manoeuvre("resume finished")
            return
        scan, age = self.drive_scan(fresh=True)
        choice = self.drive_watch.resume(scan, age)
        logger.info("drive watch resume decision: %s (%s)", choice.direction,
                    choice.reason)
        if not choice.moves:
            self._speak_drive(choice.speech)
            self._abort_drive_manoeuvre(choice.reason)
            return
        self._speak_drive(choice.speech)
        if not self._begin_drive_phase(choice, manoeuvre.origin):
            self._abort_drive_manoeuvre("no step could be commanded")

    def _arm_mission_route(self, plan: Any) -> str:
        """Load a planned route into the navigation engine, and say what happened.

        A plan used to be the end of the road: `submit` planned a patrol, the
        operator heard "planned patrol", and nothing ever asked the engine to
        follow it, because the only route loader sat behind the AI agent tools
        and the agent is switched off by default. `_step_patrol` was already
        wired to follow a route and had nothing to follow.

        Three conditions decide whether a route is armed, and each one is spoken
        by name instead of being answered with silence:
          * the route must be the operator's own, written in
            `navigation.patrol_route`. The planner's built-in coordinates are
            SIMULATED placeholders, and a real chassis must not be sent towards
            positions nobody measured;
          * `navigation.enabled` is the autonomy switch;
          * a route that is already driving is not replaced, so a second spoken
            "patrol" cannot silently re-target a robot mid-patrol.

        Arming starts *stepping*, never the wheels directly: every intent the
        engine produces still goes `MotorController -> SafetyGate -> ESP32`, and
        the manual MOVE path is refused while a route is loaded.
        """
        if not plan.route:
            return f"planned {plan.mission}"
        if plan.route_source != "configured":
            logger.info("mission %s planned on placeholder coordinates; not armed",
                        plan.mission)
            return (f"planned {plan.mission}; not armed: this robot has no route "
                    "configured (navigation.patrol_route is empty)")
        if not self.config.navigation.enabled:
            return (f"planned {plan.mission}; not armed: navigation is switched off "
                    "(set navigation.enabled to let the robot drive itself)")
        if self.registry.navigation.has_route():
            return (f"planned {plan.mission}; not armed: a patrol route is already "
                    "driving; stop it first")
        labels = [w.label for w in plan.route]
        self.registry.navigation.route(plan.route)
        mission_id = f"{plan.mission}-{int(time.monotonic() * 1000)}"
        self.registry.mission.record(
            mission_id, plan.mission,
            {
                "params": dict(plan.params),
                "route": labels,
                "strategy": plan.strategy,
                "ordered_by": "deterministic mission path (no model involved)",
                "waypoint_source": "configured navigation.patrol_route",
            },
        )
        logger.info("mission %s armed: %d waypoint(s) %s", plan.mission,
                    len(plan.route), labels)
        return f"{plan.mission} armed: {len(plan.route)} waypoint(s) {' then '.join(labels)}"

    def _disarm_patrol_route(self) -> None:
        """Unload a loaded route so a stop is not undone by the next tick.

        `_step_patrol` follows whatever the navigation engine holds. Halting the
        wheels without clearing the route leaves an armed mission that starts
        driving again the moment the gate re-approves motion, and that is not
        what "stop patrol" says. A controller with no drive system reports no
        route, so this never reaches the disabled backend's refusal.
        """
        nav = self.registry.navigation
        if not nav.has_route():
            return
        nav.route([])
        logger.info("patrol route unloaded; the robot will not resume on its own")

    def _step_patrol(self, nav_every: int) -> str | None:
        """Advance a loaded route one sensor-driven cycle, through the gate.

        This is the missing link between the mission layer and the wheels.
        `bridge.start_patrol()` has always planned a route and handed it to the
        navigation engine, and nothing ever asked the engine to run it - a patrol
        was a route that sat loaded while the robot stood still. Stepping lives
        here, in the loop that owns the serial link, and the intent it produces
        goes the only way intent is allowed to go:
        `NavigationEngine -> MotorController -> SafetyGate -> ESP32`.

        Three conditions, all of them the point:
          * `navigation.enabled` - the operator's switch for autonomy;
          * `motion_ready` - while the drive system is declared not ready the
            gate is DISARMED, and stepping anyway would spend one sonar scan and
            one refused frame every 150 ms to say no over and over;
          * `has_route()` - no route, no scanning on a shared UART.

        A fourth rule sits above all of them: a loaded route whose waypoints the
        operator did not configure is unloaded instead of driven. The planner's
        built-in coordinates are SIMULATED, and a simulated map must not move a
        real chassis (AGENTS.md rule 2).

        Returns the state name when a cycle ran, else None.
        """
        if self._move_hold is not None or self._tick_count % nav_every != 0:
            return None
        nav = self.registry.navigation
        if nav.has_route() and not nav.route_configured():
            # Somebody loaded coordinates nobody measured. Driving them would be
            # a simulated map moving a real chassis, and leaving it loaded would
            # also keep refusing manual commands forever, so unload it here and
            # let the halt below be the last word.
            logger.warning("loaded route is not operator-configured; unarming it")
            self._disarm_patrol_route()
        running = (self.config.navigation.enabled
                   and self.config.motion_ready
                   and self.hardware.motion_available
                   and nav.has_route())
        if not running:
            if self._patrol_active:
                # The route finished (or was switched off) mid-mission. The last
                # intent the gate saw may still have been forward, so halt once,
                # explicitly, instead of leaving the answer to the ramp running
                # out.
                self._patrol_active = False
                nav.stop()
                logger.info("patrol stepping ended; commanded a halt")
            return None
        self._patrol_active = True
        try:
            result = nav.tick()
        except Exception:  # noqa: BLE001 - a failed cycle must never move wheels
            logger.warning("navigation tick failed; holding", exc_info=True)
            self._patrol_active = False
            nav.stop()
            return "failed"
        if result.reason != self._last_patrol_reason:
            self._last_patrol_reason = result.reason
            logger.info("patrol %s: %s (gate: %s)", result.state.value,
                        result.reason, result.details.get("gate", "-"))
        return result.state.value

    def tick(self, tick_s: float = 0.05) -> list[str]:
        """One scheduler step. Returns event names raised this tick."""
        self._tick_count += 1
        events: list[str] = []
        now_mono = time.monotonic()
        hb_every = max(1, round(self.config.esp32.heartbeat_interval_s / tick_s))
        health_every = max(1, round(self.config.health.sample_interval_s / tick_s))
        nav_every = max(1, round(self.config.navigation.scan_interval_s / tick_s))

        if self._tick_count % hb_every == 0:
            hb_ok = self.registry.esp32.heartbeat_ok()
            if self.status_feed is not None:
                self.status_feed.on_heartbeat(hb_ok)
            # The heartbeat watchdog guards a link that was opened. In vision-only
            # no link exists, so arming it would latch an e-stop about a chip that
            # was never there and take the state machine out of READY while the
            # camera and microphone were working fine. `motion_available` is the
            # honest subject check: no drive system, nothing for the watchdog to
            # watch. Every mode that has a link behaves exactly as before.
            watch_the_link = self.hardware is None or self.hardware.motion_available
            if watch_the_link and hb_ok:
                self._arm_heartbeat_watchdog(now=time.monotonic())
                self.watchdogs.heartbeat.feed()
            elif watch_the_link and time.monotonic() >= self._heartbeat_deadline:
                # The grace window is over and the link is not answering. Arm it
                # now so the watchdog owns the failure instead of the boot race
                # hiding it forever.
                self._arm_heartbeat_watchdog(now=time.monotonic())
            events.append("heartbeat")

        expired = self.watchdogs.tick()
        events.extend(f"watchdog-{name}" for name in expired)

        if self.voice_service is not None:
            self._handle_voice_requests()

        if self._tick_count % health_every == 0:
            report = self.health.sample()
            events.append("health")
            if (self.config.battery.protect_motion
                    and self.hardware.motion_available
                    and report.battery_health in (BatteryHealth.LOW,
                                                  BatteryHealth.CRITICAL)):
                self.registry.motors.emergency_stop(
                    "battery", f"battery {report.battery_health.value} "
                               f"({report.battery_mv} mV)"
                )
                self.state.enter_estop(f"battery {report.battery_health.value}")
                events.append(f"estop-battery-{report.battery_health.value}")

        self._step_move_hold(tick_s)
        self._step_drive_watch(tick_s)

        # Continuous Autonomous Roaming: MOVE -> SENSE -> EVALUATE -> DECIDE ->
        # AVOID -> REASSESS -> MOVE. Runs only when enabled and no patrol route
        # is active (both command motors through the same gate).
        roam_every = max(1, round(self.config.roaming.sensor_sample_interval_s / tick_s))
        if self._tick_count % roam_every == 0 and self.roaming is not None:
            if self.state.state is not RobotState.READY:
                # Do not ask the gate for motion while the robot is e-stopped
                # or faulted. Each refused tick costs two warning lines and a
                # full motor command several times a second; the pause is said
                # once, and the active flag is kept so roaming resumes by
                # itself when the gate is armed again.
                if self.roaming.is_active() and not getattr(self, "_roam_paused", False):
                    logger.info("roaming paused: robot is %s", self.state.state.value)
                    self._roam_paused = True
            else:
                if getattr(self, "_roam_paused", False):
                    logger.info("roaming resumed: robot is ready")
                    self._roam_paused = False
                if (self.config.roaming.enabled
                        and not getattr(self, "_roam_operator_stopped", False)
                        and not self.roaming.is_active()):
                    self.roaming.start()
                    logger.info("roaming: auto-started via roaming.enabled")
                roam_decision = self.roaming.tick(tick_s)
                if roam_decision is not None:
                    events.append(f"roaming-{roam_decision.state.value}")

        patrol = self._step_patrol(nav_every)
        if patrol is not None:
            events.append(f"navigation-{patrol}")

        if self.status_feed is not None:
            self._handle_ui_commands()
            if now_mono - self._last_status_refresh >= self.config.ui.snapshot_interval_s:
                self._last_status_refresh = now_mono
                try:
                    self.status_feed.refresh()
                except Exception:  # noqa: BLE001 - the UI never outranks the loop
                    logger.exception("status refresh failed")

        # SHRESTH AI CORE: supervisor health cycle (bounded restart recovery)
        if self.supervisor is not None:
            self.supervisor.run_health_cycle(now=now_mono)

        # System Control Center refresh
        if self.control_center is not None:
            self.control_center.refresh(now=now_mono)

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

    def recover_estop(self, *, source: str = "operator") -> tuple[bool, str]:
        """Clear a latched e-stop on both sides, only if nothing is still wrong.

        A latch is not a form to sign away. The ESP32 holds the motors until it
        accepts a RESET frame and re-brakes on its next loop for any live fault,
        so this reads the firmware's own flags first and refuses while a sonar,
        motor or obstacle fault is present. The order matters too: RESET goes
        out first, and the Pi gate is only re-armed once the chassis has taken
        it, so the two can never disagree about who is holding the motors.

        Deterministic and operator-only. No AI surface reaches this method.
        """
        if self.state.state is not RobotState.ESTOP:
            return False, f"robot is {self.state.state.value}; no e-stop to clear"

        link = getattr(self.registry.esp32, "link", None)
        read_status = getattr(link, "read_status", None)
        if link is None or read_status is None:
            return False, "cannot verify the ESP32 before clearing (no status link)"
        try:
            flags = int(read_status()[0])
        except Exception as exc:  # noqa: BLE001 - an unverified link is not a clear
            return False, f"cannot verify the ESP32 before clearing: {exc}"

        blocking = blocking_faults(flags)
        if blocking:
            return False, (f"ESP32 still reports {', '.join(blocking)}"
                           "; fix that before clearing the e-stop")

        try:
            link.reset()
        except Exception as exc:  # noqa: BLE001 - refused RESET means still held
            return False, f"ESP32 refused RESET: {exc}"

        # Clear the command arbiter's emergency stop state so new movement
        # commands can be accepted after recovery.
        arbiter = getattr(self, "command_arbiter", None)
        if arbiter is not None:
            arbiter.clear_emergency_stop()

        self.registry.motors.clear_estop(source)
        if not self.config.motion_ready:
            # The operator has separately declared the drive system not ready.
            # Clearing a latch re-arms the gate, so put the hold straight back
            # on; otherwise a touchscreen e-stop-clear would silently upgrade
            # "not ready to move" into "armed", while the voice still refuses.
            self.registry.motors.disarm("drive system declared not ready")
        try:
            self.state.transition(RobotState.READY,
                                  reason=f"e-stop cleared ({source})")
        except Exception as exc:  # noqa: BLE001 - latch cleared, state refused
            return False, f"cleared the latch but the state machine refused: {exc}"

        logger.warning("e-stop cleared by %s (esp32 flags=0x%02x)", source, flags)
        if not self.config.motion_ready:
            return True, "e-stop cleared; the drive system is still declared not ready"
        return True, "e-stop cleared; gate re-armed"

    def _watchdog_estop(self, reason: str) -> None:
        # Before anything else: a held drive must not queue another frame after
        # the watchdog has already braked. `_step_move_hold` also refuses on a
        # non-ready state, so this is the same rule stated at the moment it
        # happens rather than one cycle later.
        self._clear_move_hold(f"watchdog e-stop: {reason}")
        self._abort_drive_manoeuvre(f"watchdog e-stop: {reason}")
        self.watchdogs.command.disarm()
        self._disarm_patrol_route()
        self.registry.motors.emergency_stop("watchdog", reason)
        try:
            self.state.enter_estop(reason)
        except Exception:  # noqa: BLE001 - e-stop is already latched
            logger.warning("state already consistent for watchdog e-stop: %s", reason)

    def _mission_scoped_stop(self, text: object) -> str:
        """End the named mission when the utterance was a mission-scoped stop.

        Returns a spoken-quality summary, or "" when the utterance was not a
        mission stop (then nothing changes). The AI layer never reaches a motor
        from here: `stop_patrol` marks the mission record cancelled and, when an
        engine is wired, asks that to cancel. The wheels were already halted by
        the caller, through the deterministic STOP path.
        """
        text = str(text or "")
        if not text or self.mission_control is None:
            return ""
        try:
            intent = self.registry.ai.understand(text)
        except Exception:  # noqa: BLE001 - a halt never depends on parsing
            logger.warning("intent parse for mission stop failed", exc_info=True)
            return ""
        if intent is None or intent.action != "mission_stop":
            return ""
        try:
            outcome = self.mission_control.stop_patrol()
        except Exception:  # noqa: BLE001 - already stopped; report, do not raise
            logger.warning("mission stop request failed", exc_info=True)
            return "the patrol mission could not be closed"
        logger.info("mission-scoped stop: %s", outcome)
        if outcome.get("ok"):
            return f"mission {outcome.get('mission_id')} is {outcome.get('status')}"
        return str(outcome.get("reason") or "no patrol mission was recorded")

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

        # Vision-only: no drive system exists in this process, so a raw velocity
        # command is refused here rather than at the gate. STOP, ESTOP and QUERY
        # are deliberately excluded - halting and asking are always available.
        # `DisabledMotorController` refuses the same request one layer down, so a
        # caller that reaches around this boundary still cannot move.
        if (cmd.kind in (CommandKind.MOVE, CommandKind.FORWARD_SIDE)
                and not self.registry.motion_available):
            return CommandResult(
                command=cmd, ok=False, motion_refused=True,
                detail=MOTION_DISABLED_REASON,
            )

        if cmd.kind in (CommandKind.MOVE, CommandKind.FORWARD_SIDE):
            forward_sides = {"left": 0.0, "right": 0.0}
            try:
                if cmd.kind is CommandKind.FORWARD_SIDE:
                    side, speed = self.validator.resolve_forward_side(cmd.payload)
                    forward_sides = dict(self._forward_side_speeds)
                    forward_sides[side] = speed
                    left, right = forward_sides["left"], forward_sides["right"]
                    target = self.validator.validate_velocity(
                        (left + right) / 2.0,
                        (right - left) / self.config.calibration.track_width_m,
                    )
                else:
                    target = self.validator.resolve_move_target(cmd.payload)
                    if target.angular_rps == 0.0 and target.linear_mps > 0.0:
                        forward_sides = dict.fromkeys(("left", "right"), target.linear_mps)
            except CommandValidationError as exc:
                return CommandResult(command=cmd, ok=False, detail=str(exc))
            if (self._patrol_active
                    or (self.config.navigation.enabled and self.config.motion_ready
                        and self.registry.navigation.has_route())):
                # A loaded route must not compete with a manual motor owner.
                return CommandResult(
                    command=cmd, ok=False,
                    detail="a patrol route is driving right now; stop it first")
            # A human drive outranks the autonomous loop, and keeps it off the
            # wheel after this hold ends.
            self._yield_to_operator(f"operator {cmd.kind.value}")
            try:
                # CommandArbiter is the single authority for motor commands.
                # All movement must pass through it before reaching the safety gate.
                # Arbitration is handled by MotorController.set_velocity() which
                # routes through the command arbiter before calling MotorService.
                decision = self.registry.motors.set_velocity(target)
            except Exception as exc:  # noqa: BLE001 - an ambiguous motor ACK must halt
                self._watchdog_estop(f"motor command failed: {exc}")
                return CommandResult(command=cmd, ok=False, detail=f"motor command failed: {exc}")
            holding = decision.approved and (target.linear_mps != 0.0
                                             or target.angular_rps != 0.0)
            if holding:
                self.watchdogs.command.arm(cmd.timeout_s, cmd.issued_at)
                # Held, not forgotten: the first approved frame is only the first
                # step of the ramp. `_step_move_hold` keeps asking for this exact
                # target until the window ends or the gate says no.
                self._move_hold = target
                if self._cruises(target):
                    # The watchdog deadline was set above from the command's own
                    # issue time, which is already older than now by however long
                    # the voice turn and validator took. Spend at most what it has
                    # left, minus the margin for the stop frame, so an open field
                    # ends in a commanded halt rather than a latched E-stop.
                    watchdog_left_s = (cmd.issued_at + cmd.timeout_s) - time.time()
                    hold_s = min(self.config.commands.cruise_max_s,
                                 watchdog_left_s - _CRUISE_STOP_MARGIN_S)
                    self._move_hold_left_s = 0.0
                    self._move_hold_stop_at = (time.monotonic() + max(0.0, hold_s))
                else:
                    hold_s = self.config.commands.move_duration_s
                    self._move_hold_left_s = hold_s
                    self._move_hold_stop_at = None
                self._forward_side_speeds = forward_sides
            else:
                self._clear_move_hold("no motion requested")
                self.watchdogs.command.disarm()
            detail = f"gate: {decision.reason}"
            if holding:
                slope = self.config.calibration.duty_to_speed_slope_mps
                if target.angular_rps == 0.0:
                    duty = round(target.linear_mps / slope)
                    detail += (f"; driving {target.linear_mps:+.2f} m/s "
                               f"(duty {duty})")
                    if self._move_hold_stop_at is not None:
                        detail += (f" until {self.config.ultrasonic.front_clearance_cm:.0f}cm "
                                   f"ahead, up to {hold_s:.1f}s")
                    else:
                        detail += f" for {hold_s:.1f}s"
                else:
                    detail += (f"; driving {target.linear_mps:+.2f} m/s and "
                               f"{target.angular_rps:+.2f} rad/s for {hold_s:.1f}s")
            result = CommandResult(cmd, ok=decision.approved,
                                   detail=detail, decision=decision)
        elif cmd.kind is CommandKind.STOP:
            self._yield_to_operator("stop command")
            self._clear_move_hold("stop command")
            self._abort_drive_manoeuvre("stop command")
            self.registry.motors.stop()
            self.watchdogs.command.disarm()
            # Unload before closing the record: a route the engine still holds
            # would be followed again on the next patrol tick.
            self._disarm_patrol_route()
            detail = "stopped"
            # "stop patrol" has to end the mission too, or the planner still
            # holds a route for the next tick to follow. The wheels halt first
            # and unconditionally above, in every state, so this can only ever
            # add a stop - a robot that is e-stopped or faulted stops exactly as
            # it did before.
            mission_stopped = self._mission_scoped_stop(cmd.payload.get("text"))
            if mission_stopped:
                detail = f"stopped; {mission_stopped}"
            result = CommandResult(cmd, ok=True, detail=detail)
        elif cmd.kind is CommandKind.ESTOP:
            reason = str(cmd.payload.get("reason", "user request"))
            self._clear_move_hold("e-stop")
            self._abort_drive_manoeuvre("e-stop")
            # Route through command arbiter before reaching ESP32 (if core mode is active).
            # E-stop always proceeds even without the arbiter.
            arbiter = getattr(self, "command_arbiter", None)
            if arbiter is not None:
                arb_decision = arbiter.submit_command(
                    source="estop",
                    command_type="estop",
                    priority=CommandPriority.EMERGENCY_STOP,
                    target=None,
                    expires_at=None,
                )
                if not arb_decision.approved:
                    return CommandResult(
                        command=cmd, ok=False,
                        detail=f"estop rejected by arbiter: {arb_decision.reason}")
            self.registry.motors.emergency_stop("command", reason)
            self.watchdogs.command.disarm()
            self._disarm_patrol_route()
            self.state.enter_estop(reason)
            result = CommandResult(cmd, ok=True, detail="estop latched")
        elif cmd.kind is CommandKind.MISSION:
            text = str(cmd.payload.get("text", ""))
            intent = self.registry.ai.understand(text) if text else None
            mission_name = intent.target if intent else None
            if intent is not None and intent.action == "mission_status":
                # A question about a mission is answered from state, never
                # planned. Before the parser separated the two, "what is your
                # patrol status" matched the bare `patrol` rule and reached here
                # as a patrol order - a question starting a mission.
                status = self._patrol_facts()
                answer = self.answerer.answer(text) if self.answerer is not None else None
                result = CommandResult(cmd, ok=True,
                                       detail=(answer.text if answer is not None
                                               else "patrol status is unavailable"),
                                       plan={"mission_status": status})
            elif intent is not None and intent.action == "mission_stop":
                # A caller that routes "stop patrol" here as a MISSION command
                # still gets a stop, never a plan. The wheels halt first, exactly
                # as the STOP branch does, and only then is the mission closed:
                # an ambiguity in the words can never turn a stop into motion.
                self._clear_move_hold("mission stop")
                self.registry.motors.stop()
                self.watchdogs.command.disarm()
                stopped = self._mission_scoped_stop(text)
                result = CommandResult(cmd, ok=True,
                                       detail=f"stopped; {stopped}" if stopped
                                       else "stopped; no patrol mission was recorded")
            elif mission_name is None:
                result = CommandResult(cmd, ok=False,
                                       detail="mission requires payload 'text' -> a known mission")
            elif not self.registry.motion_available:
                # The request was understood as a mission, and every mission this
                # robot knows how to plan is a physical one - patrol, follow,
                # return-to-dock. So it is refused before `plan()` runs, and no
                # route, mission record or velocity intent is ever produced. An
                # utterance that is *not* a mission (a question, small talk)
                # falls through to the branch above untouched and keeps reaching
                # the advisory model, which is what makes chat survive the mode.
                result = CommandResult(cmd, ok=False, motion_refused=True,
                                       detail=MOTION_DISABLED_REASON)
            else:
                try:
                    from app.ai.intent import UserIntent

                    plan = self.registry.mission.plan(
                        # `params` carries `goal_word`, and the planner picks
                        # `object-search` over `grid-search` from it, so dropping it
                        # here would turn "find the bottle" into a blind sweep.
                        UserIntent(action=mission_name, text=text,
                                   params=dict(intent.params) if intent is not None else {})
                    )
                    result = CommandResult(cmd, ok=True,
                                           detail=self._arm_mission_route(plan),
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
        # `auto` is a valid override: it is a resolver input, and RobotRuntime
        # resolves it against the ESP32 node before any backend is built.
        "--mode", choices=[m.value for m in RobotMode] + [AUTO],
        help="override operating mode"
    )
    parser.add_argument(
        "--tick", type=float, default=0.05, help="main loop tick interval (seconds)"
    )
    parser.add_argument(
        "--core", action="store_true",
        help="run SHRESTH AI CORE central supervisor (manages all modules)"
    )
    parser.add_argument(
        "--kiosk", action="store_true",
        help="start the fullscreen kiosk UI (System Control Center)"
    )
    parser.add_argument(
        "--fullscreen", action="store_true",
        help="start the application in fullscreen mode"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # The raw string goes in, not a RobotMode: `auto` is not a RobotMode member,
    # and `resolve_mode` is the one place that turns it into a real mode.
    runtime = RobotRuntime(
        mode=args.mode or None,
        core_mode=args.core,
        kiosk_mode=args.kiosk,
        fullscreen=args.fullscreen,
    )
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
