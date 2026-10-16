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
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from app.ai.answer import MOTION_DISABLED_SPEECH, looks_like_question
from app.communication.protocol import StatusFlags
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
from app.hardware.disabled import MOTION_DISABLED_REASON
from app.safety.models import LinearAngular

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
        self.startup_report = report
        self.startup_ok = report.all_ok
        if not report.all_ok:
            self.status_set_phase("fault")
            self.state.enter_fault("startup diagnostics failed")
            raise StartupFailed(f"startup diagnostics failed: {report.failed}")
        self.state.enter_ready(reason=self._boot_reason())
        self._started = True
        self.status_set_phase("ready")
        logger.info("robot READY (mode=%s simulated=%s motion_available=%s)",
                    self.mode.value, self.hardware.simulated,
                    self.hardware.motion_available)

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

        return self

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
        if scan is not None:
            for label in ("front_left", "front_center", "front_right", "rear"):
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
            "battery_mv": report.battery_mv if report else None,
            "front_clearance_cm": report.front_clearance_cm if report else None,
            "clearances_cm": clearances,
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
            self.voice_service = VoiceService(
                orchestrator,
                reply_timeout_s=self.config.voice.timeout_s,
                on_activity=self.status_set_voice,
                on_transcript=self.status_set_transcript,
            ).start()
        except Exception as exc:  # noqa: BLE001 - voice is optional by design
            logger.warning("voice disabled: %s", exc)
            self.voice_service = None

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
        if self.voice_service is not None and text:
            self.voice_service.reply(text)

    def _agent_sentence(self, sentence: str) -> None:
        """Hand one streamed sentence to the voice thread to speak now.

        Runs on the AI worker thread while the same turn is still generating.
        """
        if self.voice_service is not None:
            self.voice_service.reply_fragment(sentence)

    def _request_agent(self, text: str) -> bool:
        """Give the advisory agent an utterance the planner could not use.

        Returns True when the agent owns the turn, so the caller stays quiet
        until it answers rather than reading out a refusal the model may still
        overturn.

        A refusal is spoken when the operator asked a question. Silence is the
        one response that reads as a broken robot, and the worker's own reason
        ("memory low (139 MB free)") is a true sentence about the assistant, not
        about the hardware, so it must never be presented as a fault of the robot.
        """
        worker = self.agent_worker
        if worker is None:
            return False
        if not worker.request(text, on_sentence=self._agent_sentence):
            logger.info("advisory AI skipped %r (%s)", text, worker.last_refusal)
            if self.voice_service is not None and looks_like_question(text):
                self.voice_service.reply(
                    f"I could not think about that just now: {worker.last_refusal}. "
                    "Ask me about my health and I can answer from my own sensors.")
                return True
            return False
        if self.voice_service is not None:
            self.voice_service.expect_slow_reply(self.config.llm.agent_turn_timeout_s)
        return True

    def _wake_words(self) -> list[str]:
        """Wake word plus its configured aliases, lowercased and deduplicated.

        Kept as a list because the recogniser's own mishearing of the name is
        evidence, not a bug to paper over: whatever it actually prints is what
        has to be accepted.
        """
        raw = [self.config.voice.wake_word, *self.config.voice.wake_aliases]
        out: list[str] = []
        for word in raw:
            w = (word or "").strip().lower()
            if w and w not in out:
                out.append(w)
        return out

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
            parsed = service.voice.parse_command(text)
            is_stop = parsed is not None and parsed.kind is CommandKind.STOP
            if is_stop:
                # "Stop" outranks a sentence still being spoken: an operator who
                # says stop while the robot is talking must be heard.
                service.cancel_speaking()
            utterance = text
            if wakes:
                if not is_stop and not any(w in text.lower() for w in wakes):
                    logger.debug("voice ignored (no wake word): %s", text)
                    continue
                for word in wakes:
                    utterance = re.sub(re.escape(word), "", utterance,
                                       flags=re.IGNORECASE).strip()
            if not utterance and not is_stop:
                continue
            if not is_stop and self._answer_voice_request(service, utterance):
                # A question, not a command: answered from live telemetry
                # without ever reaching the planner.
                continue
            if not is_stop and not self.config.motion_ready:
                # The drive system is declared not ready, so a mission is not
                # worth planning: it would fail at the disarmed gate every step
                # and could latch the robot into a fault mid-conversation. The
                # advisory model may still take the turn for a real question.
                if self._request_agent(utterance):
                    continue
                logger.info("voice request not planned (drive not ready): %s",
                            utterance)
                if wakes:
                    # The speaker addressed the robot and got nothing it could
                    # act on. Silence reads as a dead microphone, so say what it
                    # can do. With the gate open (demo) an unrecognised sentence
                    # is as likely to be room chatter, and answering that would
                    # interrupt the room.
                    service.reply("I did not understand that. Ask me about my "
                                  "health or what I can do.")
                continue
            kind = CommandKind.STOP if is_stop else CommandKind.MISSION
            result = self.submit(command=RobotCommand(kind=kind,
                                                      payload={"text": utterance}))
            if result.motion_refused:
                # Spoken as itself and *not* handed to the model. A language
                # model answering "sure, I will head there" to a movement request
                # in a mode that has no wheels is the failure this guard exists to
                # stop, and the layer underneath has already refused to plan.
                logger.info("voice motion request refused (no drive system): %s",
                            utterance)
                service.reply(MOTION_DISABLED_SPEECH)
                continue
            if not result.ok and self._request_agent(utterance):
                # The model owns this turn now. Reading out the planner's
                # refusal first would mean apologising for a request the AI may
                # still satisfy a minute later.
                continue
            service.reply(result.detail if result.ok
                          else f"I cannot do that. {result.detail}")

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
                self.registry.motors.emergency_stop("ui", "touchscreen e-stop")
                self.watchdogs.command.disarm()
                try:
                    self.state.enter_estop("touchscreen e-stop")
                except Exception:  # noqa: BLE001 - already latched is fine
                    logger.debug("state already e-stopped", exc_info=True)
                self.last_ui_action = "E-STOP engaged from the touchscreen"
            elif kind == "stop":
                self.registry.motors.stop()
                self.watchdogs.command.disarm()
                self.last_ui_action = "Motion stopped from the touchscreen"
            elif kind == "clear_estop":
                ok, detail = self.recover_estop(source="touchscreen")
                # The refusal reason is what the operator sees. A failed clear
                # must never look like a successful one on the screen.
                self.last_ui_action = detail
                logger.warning("touchscreen e-stop clear %s: %s",
                               "accepted" if ok else "refused", detail)

    def shutdown(self, clean: bool = True, reason: str = "shutdown requested") -> None:
        if not self._started:
            return
        self._shutdown_requested = True
        logger.info("graceful shutdown: %s", reason)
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
                self.state_store.record_shutdown(clean=clean, reason=reason)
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

    def tick(self, tick_s: float = 0.05) -> list[str]:
        """One scheduler step. Returns event names raised this tick."""
        self._tick_count += 1
        events: list[str] = []
        hb_every = max(1, round(self.config.esp32.heartbeat_interval_s / tick_s))
        health_every = max(1, round(self.config.health.sample_interval_s / tick_s))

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

        if self.status_feed is not None:
            self._handle_ui_commands()
            now_mono = time.monotonic()
            if now_mono - self._last_status_refresh >= self.config.ui.snapshot_interval_s:
                self._last_status_refresh = now_mono
                try:
                    self.status_feed.refresh()
                except Exception:  # noqa: BLE001 - the UI never outranks the loop
                    logger.exception("status refresh failed")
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

        # Vision-only: no drive system exists in this process, so a raw velocity
        # command is refused here rather than at the gate. STOP, ESTOP and QUERY
        # are deliberately excluded - halting and asking are always available.
        # `DisabledMotorController` refuses the same request one layer down, so a
        # caller that reaches around this boundary still cannot move.
        if cmd.kind is CommandKind.MOVE and not self.registry.motion_available:
            return CommandResult(
                command=cmd, ok=False, motion_refused=True,
                detail=MOTION_DISABLED_REASON,
            )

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
