"""Pydantic models for runtime configuration.

Contained here:
- `RobotConfig` lives in configs/robot.default.yaml — behavioural tunables.
- `HardwareConfig` lives in configs/hardware.yaml — ports and wiring.

All values carry conservative defaults so the system is safe and runnable out
of the box in `dev` / `simulation` mode.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class LoggingConfig(BaseModel):
    """Logging setup, applied by app.diagnostics.logging_setup."""

    level: str = "INFO"
    log_dir: str = "logs"
    console: bool = True
    json_lines: bool = False
    max_bytes: int = 5_000_000
    backup_count: int = 5

    @field_validator("level")
    @classmethod
    def _valid_level(cls, value: str) -> str:
        value = value.upper()
        if value not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"invalid log level: {value}")
        return value


class MotionLimits(BaseModel):
    """Deterministic controller limits (see app.safety.controller)."""

    max_duty: int = 100
    max_forward_speed_mps: float = 1.0
    max_reverse_speed_mps: float = 0.5
    max_yaw_deg_s: float = 180.0
    acceleration_duty_per_s: float = 60.0
    deadzone_duty: int = 3

    # -- start kick (bench-measured stiction compensation) ----------------- #
    # On the real chassis, duty below ~60 does not overcome motor stiction: the
    # motors beep without turning. A start kick briefly drives a wheel that has
    # just transitioned from stopped to commanded motion at `start_kick_duty`,
    # then lets the normal acceleration ramp settle to the requested duty. The
    # kick NEVER replaces the requested duty and is bounded in time.
    start_kick_enabled: bool = True
    start_kick_duty: int = 60
    start_kick_duration_s: float = 0.15
    # Duty at or above this never needs a kick (already past the stiction
    # floor), so the kick is skipped to avoid an unnecessary step.
    start_kick_threshold_duty: int = 60

    @field_validator("start_kick_duty")
    @classmethod
    def _kick_duty_positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("start_kick_duty must be positive to clear stiction")
        return value

    @field_validator("start_kick_duration_s")
    @classmethod
    def _kick_duration_positive(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("start_kick_duration_s must be positive")
        return value

    @field_validator("start_kick_threshold_duty")
    @classmethod
    def _kick_threshold_positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("start_kick_threshold_duty must be positive")
        return value

    @model_validator(mode="after")
    def _kick_never_exceeds_max_duty(self) -> MotionLimits:
        """A kick may never drive a wheel past `max_duty`.

        The controller also clamps defensively, but an inconsistent config is a
        setup error and must fail loudly rather than silently saturate.
        """
        if self.start_kick_duty > self.max_duty:
            raise ValueError(
                f"start_kick_duty ({self.start_kick_duty}) must not exceed "
                f"max_duty ({self.max_duty})"
            )
        return self


class CalibrationConfig(BaseModel):
    """Duty<->speed calibration.

    Values are PLACEHOLDER estimates pending bench testing on the real
    chassis. Update numbers here after measurement; never in source.
    """

    duty_to_speed_slope_mps: float = 0.01  # approximate m/s per duty %
    duty_to_speed_offset_mps: float = 0.0
    track_width_m: float = 0.19
    wheel_diameter_m: float = 0.065


class UltrasonicConfig(BaseModel):
    """Obstacle detection thresholds. Distances in cm."""

    sample_interval_s: float = 0.1
    max_range_cm: float = 400.0
    front_clearance_cm: float = 25.0  # motion into the front is vetoed below this
    rear_clearance_cm: float = 15.0
    side_angle_deg: float = 45.0  # front-left / front-right mounting angle


class Esp32Config(BaseModel):
    """Serial link to the ESP32 hardware safety controller."""

    port: str = "/dev/ttyS0"
    baudrate: int = 115200
    heartbeat_interval_s: float = 0.5
    heartbeat_timeout_s: float = 2.0
    rx_timeout_s: float = 0.5
    retries: int = 3
    # How long the Pi waits for the ESP32's FIRST heartbeat before it starts the
    # watchdog clock. Opening the port resets the chip, so it boots after the Pi
    # is already ticking; arming at process start measured a guaranteed false
    # E-STOP ~2 s into every boot (`no heartbeat for >2.0s`, then
    # `recovered (feed after expiry)`), which latched the chassis on every
    # restart. The clock now starts at first contact, and this grace window
    # guarantees it starts even if the chip never answers.
    link_boot_grace_s: float = 5.0


class BatteryConfig(BaseModel):
    """2S Li-ion thresholds, millivolts as read by the ESP32 ADC.

    `protect_motion` gates whether a low/critical battery blocks motion.
    With it `False` the battery is ADVISORY ONLY (telemetry is still real and
    labelled) and the operator is responsible for monitoring the pack (e.g.
    with an external meter). This disables the Pi safety gate battery veto AND
    the ESP32 firmware low/critical motor clamp (thresholds regenerate to 0).
    Re-enable (default `True`) for any unattended/autonomous operation.
    """

    low_voltage_mv: int = 6_600
    critical_voltage_mv: int = 6_200
    full_voltage_mv: int = 8_400
    protect_motion: bool = True


class CommandConfig(BaseModel):
    """Command-switching tunables (see app.core.commands).

    Timeouts are the Pi-side deadlines for a command round trip. If a command
    outlives its timeout the Pi must E-stop; the ESP32 additionally enforces
    its own heartbeat watchdog independently.
    """

    default_timeout_s: float = 10.0
    move_timeout_s: float = 10.0
    estop_ack_timeout_s: float = 1.0


class HealthConfig(BaseModel):
    """Health-monitor cadence (see app.diagnostics.health_monitor)."""

    sample_interval_s: float = 1.0
    battery_interval_s: float = 5.0


class CameraRoleConfig(BaseModel):
    """One camera role (human / ground) for the multi-camera subsystem.

    The role's device is selected by STABLE libcamera identity, in priority
    order: `camera_id` (substring of the libcamera Id), `name` (substring of
    the libcamera Model), then explicit `camera_num`. Selection NEVER depends
    on /dev/video* numbering. When an identity cannot be satisfied the role
    reports "unavailable" — it never silently substitutes the other camera.
    These fields are per-role; the flat legacy fields on `VisionConfig`
    remain the single-camera default (OV5647).
    """

    enabled: bool = False
    camera_id: str = ""   # libcamera Id substring, e.g. "ov5647@36" or "1908:2310"
    name: str = ""        # libcamera Model substring, e.g. "ov5647" / "USB2.0 PC CAMERA"
    camera_num: int | None = None  # explicit libcamera index (last resort)
    width: int = 640
    height: int = 480
    fps: int = 15
    exposure_us: int = 0  # 0 = auto; >0 = fixed (matches camera hardware)
    stale_frame_ms: int = 1000  # frames older than this are reported stale
    reconnect_attempts: int = 3

    @field_validator("width", "height", "fps", "stale_frame_ms")
    @classmethod
    def _positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError(f"must be positive, got {value}")
        return value

    @field_validator("camera_num")
    @classmethod
    def _non_negative(cls, value: int | None) -> int | None:
        if value is not None and value < 0:
            raise ValueError(f"camera_num must be >= 0, got {value}")
        return value

    @field_validator("exposure_us", "reconnect_attempts")
    @classmethod
    def _non_negative_value(cls, value: int) -> int:
        if value < 0:
            raise ValueError(f"must be >= 0, got {value}")
        return value


class VisionConfig(BaseModel):
    """Production vision tunables (app.perception.vision).

    The subsystem is `simulated` by construction on hosts without a detected
    camera; the `enabled` flag only turns the perception loop on, it never
    fabricates hardware truth.

    The flat legacy fields remain the single-camera default (OV5647). When
    `human_camera` / `ground_camera` are enabled, each role selects its own
    device by stable libcamera identity (see `CameraRoleConfig`).
    """

    enabled: bool = False
    width: int = 640
    height: int = 480
    fps: int = 15
    exposure_us: int = 0  # 0 = auto; >0 = fixed (matches camera hardware)
    detection_model: str = "simulated"  # simulated | motion | onnx
    confidence_threshold: float = 0.4
    # Fast-path object detector: a COCO nano model on ONNX Runtime's CPU
    # provider. Measured on the Pi 2026-10-16: ~767 ms per 640px frame at two
    # intra-op threads, ~0.2 s to load the session. Missing model/runtime is
    # reported as unavailable, never silently replaced by the simulated blob.
    onnx_model_path: str = ""
    detection_input_size: int = 640
    detection_threads: int = 2
    scene_interval_s: float = 1.0
    reconnect_attempts: int = 3
    # Continuous capture: one background grab loop shared by every consumer, so
    # a spoken question never reopens the camera. Measured on the Pi 2026-10-16:
    # grabbing both roles serially costs ~190 ms (USB 121 ms median, CSI 66 ms),
    # so a 0.5 s cadence is the fastest useful loop without making the capture
    # thread steady heat on a passively cooled board.
    stream_cadence_s: float = 0.5
    stream_stale_ms: int = 1500
    stream_idle_after_s: float = 30.0
    # Deterministic answer tiers (app.perception.vision.tiers): fingers, colour,
    # person and objects are answered from the shared stream in 33-770 ms instead
    # of 320-406 s with Moondream. Switching this off returns every visual
    # question to the VLM, which is the behaviour that shipped before.
    fast_tiers_enabled: bool = True
    fast_tier_deadline_s: float = 2.5
    human_camera: CameraRoleConfig = Field(default_factory=CameraRoleConfig)
    ground_camera: CameraRoleConfig = Field(default_factory=CameraRoleConfig)


class LlmConfig(BaseModel):
    """Local LLM tunables (app.ai.agent, Phase 6).

    The agent is ADVISORY. It reads robot state, explains it, and *requests*
    missions/navigation; every movement it asks for is turned into a
    `UserIntent` and executed by the existing deterministic chain
    (MissionPlanner -> NavigationEngine -> MotorService -> SafetyGate -> ESP32).
    The agent never produces a motor duty value, never touches GPIO, and never
    encodes a frame. It cannot request an E-stop either: stopping is a
    deterministic, LLM-independent path (see `stop_is_always_available`).

    Every field is local-only. `base_url` points at the on-Pi Ollama server; no
    cloud model is contacted. When Ollama is absent or slow, `enabled: false`
    plus `fallback` keeps the robot fully usable for manual/bench/safety work,
    which is why the whole subsystem is optional.
    """

    enabled: bool = False
    base_url: str = "http://localhost:11434"
    # qwen2.5:0.5b-instruct is the conversation model required by the operator
    # spec and confirmed by the on-board benchmark 2026-10-15 (warm TTFT
    # 0.3-0.7 s, ~4 tok/s decode, arithmetic correct - all measured against
    # llama3.2:1b on this Pi 4B). Moondream stays a vision-only model, asked
    # only when a question actually needs a look; there is no path where a text
    # turn falls back to it - a failed text turn degrades to the deterministic
    # rules (`fallback: degraded`).
    model: str = "qwen2.5:0.5b-instruct"
    vision_model: str = ""  # blank = use `model` (single-model setup)

    # Budgets measured on this robot's own Pi 4B (2026-10-13, scripts/llm_probe.py
    # with the robot service, libcamera and vosk running): qwen2.5vl:3b took 152 s
    # wall for a 60-token text reply - 94 s to load, 8.5 s to prefill 31 prompt
    # tokens, 49 s to decode. A tight timeout does not make the robot quicker, it
    # only guarantees every answer degrades before it finishes, so the bounds now
    # sit above the measured cost. The model runs on its own worker thread
    # (app.ai.worker), never on the loop that owns the serial link.
    request_timeout_s: float = 150.0
    total_timeout_s: float = 240.0  # whole turn incl. any tool round trips
    availability_timeout_s: float = 3.0  # /api/version probe on startup
    max_tool_rounds: int = 4  # tool-call loop bound

    # Chat mode answers a plain question from a short, prompt-cache-friendly
    # prompt instead of the tool-shaped one. Measured on this Pi 4B with
    # moondream: prefill runs 6-9 tok/s, and the tool prompt is 1292 tokens, so
    # it needed 65-112 s before the first token and always degraded; the chat
    # prompt answered in 4.5 s warm (136 s cold, when the model had to be loaded)
    # with nothing but the question and the identity line in front of the model.
    chat_mode: bool = True
    # Stream chat tokens and hand each finished sentence to the speaker while
    # the rest is still decoding. Measured on this board 2026-10-15: warm TTFT
    # is 1.2-2.0 s but decode only 1.4-1.5 tok/s, so a 20-token answer costs
    # ~17 s whole, while its first spoken sentence is ready in ~6 s.
    stream_chat: bool = True
    # Generous because the first question after an idle spell pays the model load
    # (measured 26 s) as well as the prefill; warm turns finish in seconds.
    chat_timeout_s: float = 75.0
    # Decode is the other cost (measured ~1.6 tok/s): 30 tokens is one spoken
    # sentence, and an uncapped reply on this board is minutes of silence.
    chat_max_tokens: int = 30

    # Decoding is what costs on this hardware: qwen2.5vl:3b measured ~0.8 tok/s
    # on the Pi 4B with the robot service, libcamera and vosk already running. An
    # uncapped reply is therefore minutes of silence, so a turn is bounded in
    # tokens - enough for two short sentences, not enough to ramble.
    reply_max_tokens: int = 120
    # Context window given to Ollama. The KV cache scales with this and the Pi
    # shares its 3.8 GB with everything else, so it is set rather than defaulted.
    num_ctx: int = 2048

    # `search_web` is the one tool that leaves the machine. Off by default: the
    # robot is local-first, and an outbound query must be an explicit operator
    # choice rather than something a model can reach for on a quiet default.
    web_search_enabled: bool = False
    search_timeout_s: float = 8.0

    # Advisory AI runs on its own thread (app.ai.worker), never on the robot's
    # main loop. The voice listener normally waits `voice.timeout_s` for an
    # answer; a model turn is slower than that, so the runtime extends the wait
    # by this much for turns the agent has taken. Bounded on purpose: if the
    # model is slower than this the robot stops talking and says nothing,
    # rather than hanging mid-conversation.
    agent_turn_timeout_s: float = 300.0
    # Refuse to start a model turn when the machine has less than this much
    # memory free. Measured on the Pi 4B (4 GB): loading qwen2.5vl:3b drove
    # MemAvailable from 3311 MB to 175 MB while the robot service, libcamera and
    # vosk were running. The floor is what keeps the out-of-memory killer away
    # from the process that owns the serial link.
    memory_floor_mb: int = 450

    # How long Ollama keeps a model resident after a request, sent per request
    # as `keep_alive`. This is a memory decision, not a style one: on this board
    # a load costs ~90 s (measured 89.9 s cold against 0.62 s warm on 2026-10-13)
    # and one resident model costs ~1.3 GB of 3.8 GB, so the model that answers
    # every spoken question stays hot and the vision model, which is asked far
    # less often and is the larger of the two to hold next to the robot service,
    # is released right after a look instead of sitting on the RAM.
    keep_alive: str = "60m"
    vision_keep_alive: str = "10s"

    # How long the boot-time warm-up waits for Ollama to bring the model up. It
    # cannot be `chat_timeout_s`: measured on this board 2026-10-14, a cold load
    # of llama3.2:1b from the SD card took 89.9 s and the 75 s chat budget made
    # the warm-up fail with HTTP 500 "timed out waiting for llama-server to
    # start", which left nothing resident and every spoken question paying the
    # load itself. The warm-up runs on the AI worker thread, never the control
    # loop, so a generous budget costs the robot nothing but a slower log line.
    warm_up_timeout_s: float = 200.0

    # Conversation memory. `history_turns` bounds what is replayed to the model
    # (cost + context growth); `max_log_bytes` bounds the on-disk log.
    history_turns: int = 8
    max_log_bytes: int = 2_000_000
    # Redaction: no camera frames, no raw images, no credentials ever reach the
    # log. See app.ai.conversation.
    log_conversations: bool = True

    # Vision tool. `analyze_scene` runs a VLM pass over a single camera frame;
    # on a Pi 4 this is slow, so it is opt-in and bounded.
    vision_enabled: bool = False
    # A frame is far more expensive to prefill than a sentence of text. Measured
    # on this board 2026-10-15/16 with the real USB camera and Ollama's own
    # metrics: a look costs 320-406 s, and the parts are ~37-67 s model load,
    # ~290-320 s prefill, ~44 s decode. The prefill is the vision tower running
    # over 746 image tokens, and it is paid per NEW frame - the same frame sent
    # again preffills in 0.6 s because the embedding is cached. Residency is
    # therefore not the lever, and neither is image size (224, 320, 384 and 512
    # px all arrive as 746 tokens). The budget sits above the measured worst case
    # or every look is thrown away at the deadline.
    vision_timeout_s: float = 480.0
    # Token cap for one look. Measured on the Pi 4B 2026-10-13: qwen2.5vl:3b
    # decoded 60 text tokens in 49 s (~0.8 tok/s) with the robot service running,
    # so a 200-token description would be a five-minute answer. A spoken answer
    # must fit in one short sentence, and the frame costs far more than the words.
    vision_max_tokens: int = 90
    # Longest edge of the frame handed to the model, in pixels. This is the one
    # knob that decides whether a look is possible on this board at all: measured
    # on the Pi 4B 2026-10-13, a 512 px frame made the prompt 1143 tokens, and at
    # the ~4 tok/s the Pi prefills a 3B model at, that is ~285 s before the first
    # answer token - and llama-server was OOM-killed loading the vision projector
    # alongside the robot service. Fewer pixels means fewer vision tokens, and the
    # KV cache and prefill time both shrink with them.
    vision_max_side: int = 384
    # Ask the vision model for the JSON contract (answer + count + boxes), or for
    # one plain sentence. True is what `follow_person` needs. Measured on the Pi
    # 2026-10-13: moondream, the only vision model small enough to load here,
    # answered a JSON request with a bare coordinate list and no text, so a
    # small-model deployment has to set this false and accept that a person
    # count and boxes are then unavailable.
    vision_structured_output: bool = True

    # Fallback behaviour when the model is missing/slow/erroring. "degraded"
    # keeps the deterministic text path (app.ai.intent) fully available, which
    # is what makes the robot usable with no LLM at all.
    fallback: Literal["degraded", "disabled"] = "degraded"
    # True while the agent is answering -> non-mission subsystems may pause
    # optional work. It does NOT stop the safety chain or the watchdog.
    pause_optional_work_while_busy: bool = True


class NavigationConfig(BaseModel):
    """Autonomous navigation tunables (app.navigation).

    The navigation layer NEVER emits motor duty values; it emits velocity
    intent (LinearAngular) that still has to pass the safety gate. Obstacle
    clearances can be more conservative than the gate's — this layer refuses
    to *plan* motion the gate would veto, rather than relying on the gate for
    everything (defence in depth).
    """

    enabled: bool = False
    forward_speed_mps: float = 0.2
    reverse_speed_mps: float = 0.12
    turn_speed_rps: float = 0.5
    nav_clearance_cm: float = 30.0       # planner refuses to head into anything closer
    waypoint_tolerance_m: float = 0.2
    waypoint_timeout_s: float = 10.0     # per-waypoint ETA deadline
    stuck_window_s: float = 3.0          # no progress for this long -> stuck
    stuck_progress_m: float = 0.05       # moved < this in the window -> stuck
    recover_attempts: int = 2
    recover_time_s: float = 2.0          # each recovery maneuver duration
    sensor_max_age_s: float = 1.0        # sonar older than this is stale
    scan_interval_s: float = 0.15
    route_idle_ms: int = 50              # nav loop cadence when awaiting work


class UiConfig(BaseModel):
    """Appliance UI / boot-screen tunables (app.ui).

    The UI is a read-only observer of the robot process: it never touches the
    serial link, so these intervals bound *polling cost*, not safety. The
    ESP32 status poll is deliberately slower than the heartbeat; the watchdog
    keeps its own, tighter cadence.
    """

    enabled: bool = True
    status_socket_enabled: bool = True
    # Blank means $XDG_RUNTIME_DIR/shresth-status.sock (falls back to /tmp).
    status_socket_path: str = ""
    snapshot_interval_s: float = 0.5
    status_read_interval_s: float = 2.0
    slow_probe_interval_s: float = 10.0
    # A 2 s microphone capture proves the device really records. Skipped while
    # a voice session holds the device.
    mic_probe_enabled: bool = True
    # Exact ALSA spec to record from (e.g. "plughw:3,0"). Blank = the FIRST
    # capture device only, never all of them: recording the webcam's own
    # microphone while libcamera streams that same USB device wedged the Pi
    # (2026-10-12, bench), so the probe is deliberately single-device.
    mic_device: str = ""
    fullscreen: bool = True
    width: int = 1024
    height: int = 600


class VoiceConfig(BaseModel):
    """Voice pipeline tunables (app.voice): microphone, speaker, STT, TTS.

    Nothing here can move a motor. Voice is an input to the deterministic
    command chain and an output for speech; a voice failure degrades the
    conversation, never the safety path.

    Device specs are ALSA names (`plughw:CARD,DEV`), not indices, because
    index numbering changes with USB enumeration order. Blank means "first
    device that ALSA reports", which on this robot is the USB microphone.
    """

    enabled: bool = False
    sample_rate: int = 16_000
    channels: int = 1
    # Blank -> first ALSA capture device. Never enumerate-and-record all of
    # them: the webcam's microphone shares the USB device libcamera streams.
    mic_device: str = ""
    mic_duration_s: float = 3.0
    # Energy-gated capture: listen until someone actually starts talking, then
    # record that utterance instead of a blind slice of the room. Measured on
    # this bench with a fixed 3 s window, four of five spoken questions came
    # back as fragments ("the to", "just this"), which no matcher can place.
    mic_wait_for_speech: bool = True
    # Longest single utterance captured, and the trailing silence that ends it.
    mic_max_utterance_s: float = 6.0
    mic_tail_silence_s: float = 0.7
    # RMS floor for "someone is talking". Measured at the real microphone on
    # 2026-10-16: room floor 555-624, a question played on the speaker 9685. A
    # floor below the room noise means the gate never sees an utterance end, so
    # every capture runs to mic_max_utterance_s (6.03 s measured on all four
    # turns with the old 400) and the recogniser is handed seconds of dead room.
    mic_silence_rms: float = 1200.0
    # Blank -> first ALSA playback device. The Pi's only outputs are HDMI and
    # the 3.5 mm jack; which one is wired to a speaker is a bench fact.
    speaker_device: str = ""
    volume: float = 0.8
    # "none" keeps the subsystem honestly disabled instead of silently mocking.
    stt_engine: Literal["none", "vosk"] = "none"
    stt_model_path: str = ""
    tts_engine: Literal["none", "espeak"] = "none"
    tts_voice: str = "en-in"
    tts_words_per_minute: int = 150
    wake_word: str = "shresth"
    # Extra transcripts that also count as the wake word. A small offline STT
    # model hears an Indian proper noun as ordinary English ("shresth" came back
    # as "i'm smash" on this bench), and a robot that never answers to its own
    # name is a worse demo than one that answers too eagerly. Add the exact
    # strings the recogniser produced, never a guess.
    wake_aliases: list[str] = Field(default_factory=list)
    # Bound every blocking audio call: a hung device must not hold the loop.
    timeout_s: float = 10.0
    # A spoken number has to be current. The health loop samples battery and
    # sonar every `health.sample_interval_s` (1.0 s in the shipped default), so a
    # reading older than this bound means sampling stalled or the link died, and
    # the answer says that out loud instead of presenting it as a measurement of
    # now. Ten cadence intervals, so a single slow tick does not sound an alarm.
    telemetry_max_age_s: float = 10.0


class RobotConfig(BaseModel):
    """Top-level runtime configuration (configs/robot.default.yaml).

    `motion_ready` is the operator's declaration about the drive system, not a
    sensor reading. Set it `false` while the chassis is unverified: the runtime
    then leaves the safety gate DISARMED at boot - so no mission, script or
    voice request can move a wheel - and the voice loop answers movement
    requests with the not-ready sentence instead of planning them. It defaults
    to `true` because a robot configured for operation must not silently
    refuse work; flipping it off is an explicit, reviewed act.
    """

    mode: Literal["dev", "simulation", "hardware-test", "vision-only"] = "dev"
    platform: str = "pi4"
    robot_name: str = "SHRESTH AI"
    vendor: str = "NKSTECH"
    brand_tagline: str = "AI-powered by NKSTECH"
    motion_ready: bool = True
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    motion: MotionLimits = Field(default_factory=MotionLimits)
    calibration: CalibrationConfig = Field(default_factory=CalibrationConfig)
    ultrasonic: UltrasonicConfig = Field(default_factory=UltrasonicConfig)
    esp32: Esp32Config = Field(default_factory=Esp32Config)
    battery: BatteryConfig = Field(default_factory=BatteryConfig)
    commands: CommandConfig = Field(default_factory=CommandConfig)
    health: HealthConfig = Field(default_factory=HealthConfig)
    vision: VisionConfig = Field(default_factory=VisionConfig)
    navigation: NavigationConfig = Field(default_factory=NavigationConfig)
    llm: LlmConfig = Field(default_factory=LlmConfig)
    voice: VoiceConfig = Field(default_factory=VoiceConfig)
    ui: UiConfig = Field(default_factory=UiConfig)


# --------------------------------------------------------------------------- #
# HardwareConfig (configs/hardware.yaml)
# --------------------------------------------------------------------------- #


class Esp32Pin(BaseModel):
    """GPIO reference on the ESP32 side. Not wired to the Pi."""

    pin: int
    note: str = ""


class L298NPins(BaseModel):
    ena: Esp32Pin
    in1: Esp32Pin
    in2: Esp32Pin
    enb: Esp32Pin
    in3: Esp32Pin
    in4: Esp32Pin


class UltrasonicMount(BaseModel):
    """One HC-SR04 pair. angle_deg: 0 = forward, 180 = rear."""

    trigger_pin: int
    echo_pin: int
    angle_deg: int
    canonical_label: Literal["front_left", "front_center", "front_right", "rear"]


class Esp32ConfigHw(BaseModel):
    uart_port: str = "/dev/ttyS0"
    baudrate: int = 115200
    heartbeat_interval_s: float = 0.5
    watchdog_timeout_s: float = 2.0
    obstacle_stop_cm: int = 15
    pwm_frequency_hz: int = 1000
    battery_adc_fullscale_mv: int = 3300
    battery_divider_x100: int = 403
    l298n: L298NPins
    ultrasonic: dict[str, UltrasonicMount]
    battery_adc_pin: int = 9
    estop_button_pin: int = 1
    status_led_pin: int = 2


class CameraHw(BaseModel):
    model: str = "OV5647"
    enabled: bool = False
    width: int = 1280
    height: int = 720
    fps: int = 15
    exposure_us: int = 0  # 0 = auto exposure; >0 = fixed exposure (manual)


class DisplayHw(BaseModel):
    interface: str = "hdmi"
    width: int = 1024
    height: int = 600
    touch_input: str = ""


class AudioHw(BaseModel):
    input_device: str = ""
    output_device: str = ""
    asr_backend: str = "mock"
    tts_backend: str = "mock"


class HardwareConfig(BaseModel):
    platform: str = "pi4"
    controller: Esp32ConfigHw
    camera: CameraHw = Field(default_factory=CameraHw)
    display: DisplayHw = Field(default_factory=DisplayHw)
    audio: AudioHw = Field(default_factory=AudioHw)
    battery_cells: int = 2
