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
    detection_model: str = "simulated"  # simulated | motion
    confidence_threshold: float = 0.4
    scene_interval_s: float = 1.0
    reconnect_attempts: int = 3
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
    # qwen2.5vl:3b is the single vision+text model chosen for the Pi 4
    # (3.8 GB RAM): one resident model instead of a text+vision pair that
    # would thrash. It serves BOTH /api/generate and /api/generate with images.
    model: str = "qwen2.5vl:3b"
    vision_model: str = ""  # blank = use `model` (single-model setup)

    # Timeouts are deliberately tight. A Pi 4 running a 3B VLM needs seconds
    # per reply; anything slower is not useful for a conversational robot and
    # must not hold up the runtime tick loop.
    request_timeout_s: float = 20.0
    total_timeout_s: float = 30.0  # whole turn incl. any tool round trips
    availability_timeout_s: float = 3.0  # /api/version probe on startup
    max_tool_rounds: int = 4  # tool-call loop bound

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
    vision_timeout_s: float = 60.0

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


class RobotConfig(BaseModel):
    """Top-level runtime configuration (configs/robot.default.yaml)."""

    mode: Literal["dev", "simulation", "hardware-test"] = "dev"
    platform: str = "pi4"
    robot_name: str = "SHRESTH AI"
    vendor: str = "NKSTECH"
    brand_tagline: str = "AI-powered by NKSTECH"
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
