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

    # A bounded start kick precedes the normal acceleration ramp.
    start_kick_enabled: bool = True
    start_kick_duty: int = 60
    start_kick_duration_s: float = 0.15
    start_kick_threshold_duty: int = 60

    forward_start_enabled: bool = False
    forward_start_right_duty: int = Field(default=60, gt=0, le=100)
    forward_start_delay_s: float = Field(default=1.0, gt=0, allow_inf_nan=False)

    # Generic staggered ordering remains available for non-forward motion.
    staggered_start_enabled: bool = False
    staggered_start_delay_s: float = 0.8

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

    @field_validator("staggered_start_delay_s")
    @classmethod
    def _stagger_delay_positive(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("staggered_start_delay_s must be positive")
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

    @model_validator(mode="after")
    def _forward_start_never_exceeds_max_duty(self) -> MotionLimits:
        if self.forward_start_right_duty > self.max_duty:
            raise ValueError(
                f"forward_start_right_duty ({self.forward_start_right_duty}) must not exceed "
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
    front_clearance_cm: float = 30.0  # motion into the front is vetoed below this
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
    """3S Li-ion thresholds, millivolts as read by the ESP32 ADC.

    The bench pack became 3S (~12.0-12.6 V, metered by the operator) on
    2026-10-22, so these are re-dimensioned from the retired 2S numbers
    (6600/6200/8400). Left at 2S they silently mis-called a healthy pack: a
    12 V reading is above the old 9000 mV ceiling, and firmware `battery.cpp`
    turns "above `plausible_max_mv`" into the not-measured sentinel - which is
    why the operator read `BATTERY None mV` off a full pack all week.

    `protect_motion` gates whether a low/critical battery blocks motion.
    With it `False` the battery is ADVISORY ONLY (telemetry is still real and
    labelled) and the operator is responsible for monitoring the pack (e.g.
    with an external meter). This disables the Pi safety gate battery veto AND
    the ESP32 firmware low/critical motor clamp (thresholds regenerate to 0).
    Re-enable (default `True`) for any unattended/autonomous operation.
    """

    low_voltage_mv: int = 10_800
    critical_voltage_mv: int = 10_200
    full_voltage_mv: int = 12_600
    protect_motion: bool = True
    # A 3S pack cannot honestly present 1.4 V; that is the GPIO9 divider the
    # operator already declared unreliable (2026-09-30, `protect_motion: false`).
    # Outside this window the reading is reported as a named fault instead of a
    # green line, without blocking the boot of an advisory-only subsystem.
    # The ceiling must stay BELOW the ADC rail seen through the 4.03:1 divider
    # (3300 mV x 4.03 = 13299 mV) or a full pack reads as unsensed again, and it
    # is regenerated into FW_BATTERY_UNSENSED_MV by scripts/gen_fw_config.py.
    plausible_min_mv: int = 4_000
    plausible_max_mv: int = 13_000


class CommandConfig(BaseModel):
    """Command-switching tunables (see app.core.commands).

    Timeouts are the Pi-side deadlines for a command round trip. If a command
    outlives its timeout the Pi must E-stop; the ESP32 additionally enforces
    its own heartbeat watchdog independently.
    """

    default_timeout_s: float = 10.0
    move_timeout_s: float = 10.0
    estop_ack_timeout_s: float = 1.0

    # Named moves resolve from this speed within the applicable motion limits.
    move_speed_mps: float = 1.0
    # A held MOVE refreshes velocity without re-arming the command watchdog.
    # The finite hold ends in STOP before the original command deadline.
    move_duration_s: float = 3.0
    # A straight-ahead drive ignores `move_duration_s` and runs until the safety
    # gate's own fresh sonar reading vetoes it, because the operator's ask was
    # "do not stop on a timer, stop on the sensor". This number is only the outer
    # bound for a genuinely open field, and it is measured on the wall clock: the
    # loop's nominal tick is 0.05 s while the real tick on this board measures
    # ~0.086 s, so a countdown in tick units overshoots its own deadline by ~70%.
    # A cruise that outlives `move_timeout_s` finishes latched in an E-stop.
    cruise_max_s: float = 8.0

    @field_validator("move_speed_mps")
    @classmethod
    def _move_speed_positive(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("move_speed_mps must be positive")
        return value

    @field_validator("move_duration_s", "cruise_max_s")
    @classmethod
    def _move_duration_positive(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("move windows must be positive")
        return value

    @model_validator(mode="after")
    def _hold_ends_before_the_watchdog(self) -> CommandConfig:
        """A held drive must end with a stop, not with a latched E-stop.

        `move_timeout_s` is the command watchdog's deadline and the hold never
        re-arms it (a loop that feeds its own watchdog is not watched), so a
        duration past it means every drive finishes in an E-stop that an
        operator then has to clear.
        """
        for name in ("move_duration_s", "cruise_max_s"):
            window = getattr(self, name)
            if window > self.move_timeout_s:
                raise ValueError(
                    f"{name} ({window}) must not exceed "
                    f"move_timeout_s ({self.move_timeout_s})"
                )
        return self


class DriveConfig(BaseModel):
    """The real-time drive watch (see app.safety.drive_watch).

    Every number here is a bound on a manoeuvre, not a distance: the distances a
    wheel is allowed to travel towards are decided by `UltrasonicConfig` at the
    safety gate, which is the collision authority. This section only says how
    long the robot may reverse or turn when the gate refuses, how many times it
    may try, and how old a sonar reading may be before the robot treats "no
    reading" as "no room".

    `enabled` defaults to on because the operator asked for the robot to react to
    what its sensors read while it drives, and to say so out loud. It is one flag
    to flip if a bench run must behave exactly as it did before.
    """

    enabled: bool = True
    # A stale scan is an unknown hazard. `navigation.sensor_max_age_s` is 1.0 s
    # for the same reason; a drive watch that trusts an old frame would announce
    # clearance the chassis no longer has.
    scan_max_age_s: float = 1.0
    reverse_time_s: float = 1.2
    turn_time_s: float = 1.5
    # Same sentence, twice, reads as a stuck robot. Measured on the bench: the
    # gate vetoes every frame of a held drive, so an unbounded sentence would be
    # queued once per 50 ms tick.
    speech_gap_s: float = 8.0

    @field_validator("scan_max_age_s", "reverse_time_s", "turn_time_s", "speech_gap_s")
    @classmethod
    def _positive(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("drive timings must be positive")
        return value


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


class FaceGreetingConfig(BaseModel):
    """Name-based greetings from the photos in `reference_dir` (vision-only feature).

    Off by default: watching faces is the one perception task that keeps the
    capture stream hot on a passively cooled board that has already logged
    86.7 C, so it is something the operator opts into rather than gets.
    """

    enabled: bool = False
    # Camera-domain enrolments, not phone photos. See the note in
    # `configs/robot.default.yaml`: this sensor and a phone are different
    # imaging domains to SFace, so a reference must be shot by the robot itself.
    reference_dir: str = "person_live"
    detector_model: str = ""
    recogniser_model: str = ""
    # Cosine cut for FaceRecognizerSF FR_COSINE. OpenCV publishes 0.872 for
    # clean crops. Bench threshold is 0.80 by default; bench deployment overrides
    # via config.
    threshold: float = 0.80
    detector_score: float = 0.6
    interval_s: float = 2.0
    cooldown_s: float = 20.0
    reentry_s: float = 5.0
    repeat_s: float = 0.0
    # Speaking at strangers is an interaction decision, not a perception one.
    greet_unknown: bool = False
    # Template for greeting enrolled persons. If None, falls back to "नमस्ते {name}!".
    # Example: "Hello {name}!" -> "Hello Kaushal!"
    greeting_template: str | None = None
    # When several faces are in one frame (or one reference photo), exactly one
    # is treated as the subject. The nearest face (largest box) wins; two boxes
    # whose areas differ by less than this fraction are called "equally near"
    # and fall back to detector confidence, then to topmost/leftmost geometry so
    # the winner never depends on the order the detector returned them. A ratio,
    # not pixels, so it is resolution independent. 0.05 keeps it wide enough to
    # let a slightly smaller but far more confident face win, narrow enough that
    # a clear front-person is never traded for a background bystander.
    face_area_tie_ratio: float = 0.05


class LearnedObjectConfig(BaseModel):
    """Objects the robot was SHOWN and told the name of (`vision.learned_objects`).

    Off by default, and it should stay off until `scripts/learn_objects.py` has
    run its silence test on the bench: an appearance matcher is only safe to
    speak if it scores near zero when the thing is NOT there. That is the exact
    measurement that killed YOLO-World and MobileCLIP on this board, so the
    enrolment script refuses to report success without it.
    """

    enabled: bool = False
    directory: str = "objects_live"
    # Fraction of the region's own keypoints that must agree, measured on the
    # bench. Not a model output, so it is not comparable to the detector's
    # 0.55 speak bar or the 0.80 pointing bar.
    threshold: float = 0.35
    orb_count: int = 400
    min_keypoints: int = 40
    # Absolute floor on agreeing keypoints. A fraction of a tiny count is not
    # evidence: measured on this board, real objects give 128-162 keypoints and the
    # bench clutter that produced phantom detections gives 10-20, so this must stay
    # above the clutter band or the robot names the background.
    min_agreements: int = 40
    # Centre crops tried per look. A 640x480 ORB extraction costs ~78 ms here,
    # so two crops is the whole budget for this feature inside the 2.5 s tier.
    regions: list[float] = [0.5, 0.3]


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
    # Which silhouette the finger tier measures. Measured 2026-10-19 against 218
    # real frames of a hand at the CSI eye: motion against a background of the
    # empty scene, counted by convexity defects, speaks a number on 105 frames and
    # is right on 101 of them, and says nothing at all on all 73 handless frames.
    # The colour rule with the row profile scores 73 of 218 on the same silhouettes
    # and answers "two" for any hand whatever is showing, because the hand is
    # cooler in chroma than the bench behind it and no skin band contains both.
    # "skin" exists as a documented rollback, not as a co-equal choice.
    fingers_segmentation: Literal["motion", "skin"] = "motion"
    # Object awareness (app.perception.vision.awareness). Which eye answers a
    # question about a thing. Measured, not assumed: the USB GEMBIRD is fixed-focus
    # and so narrow it cuts an object held up for it at the frame edge, while the
    # CSI ov5647 covers the whole bench - which is why 43 of the 49 cases in
    # `bench/vision_cases.json` are shot at the CSI eye. With this set to `human`
    # the acceptance matrix scored identify routing at 0%, because the robot
    # answered from an eye that was never looking at the thing. `person` does not
    # follow this setting: the USB eye is the only one with a face in it.
    awareness_camera: Literal["human", "ground"] = "ground"
    # A detection only becomes a spoken fact at this score, matching the value
    # the scene composition already used, so the two paths cannot disagree.
    awareness_speak_confidence: float = 0.55
    # Reuse one inference for this long. Two questions in the same breath must
    # not pay ~767 ms twice, but an answer about "right now" must not come from a
    # frame older than this either.
    awareness_cache_ms: int = 1000
    awareness_max_items: int = 12
    # What "what is this?" needs before it drops the hedge and says "that is".
    # Set from the board's own numbers, and re-set by the first measurement that
    # tried to falsify them: a desk with nothing on it read `oven` at 0.7076, dead
    # centre, on the second frame of its own burst (2026-10-19, stored corpus), so
    # anything at or below 0.71 can be a hallucination. Every thing actually held up
    # for the lens scored 0.90-0.94. 0.80 is between the false ceiling and the true
    # floor. Lower it and the robot states phantoms as facts; raise it past 0.90 and
    # it goes back to answering a held bottle with "I am not sure".
    pointing_confirm_confidence: float = 0.8
    wide_vocabulary: bool = True
    human_camera: CameraRoleConfig = Field(default_factory=CameraRoleConfig)
    ground_camera: CameraRoleConfig = Field(default_factory=CameraRoleConfig)
    face_greeting: FaceGreetingConfig = Field(default_factory=FaceGreetingConfig)
    learned_objects: LearnedObjectConfig = Field(default_factory=LearnedObjectConfig)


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
    memory_floor_mb: int = 100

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


class RoutePoint(BaseModel):
    """One named position on the floor, in robot-local metres.

    This is the operator's own map: `x_m` forward, `y_m` left-to-right, measured
    from where the robot is put at the start of the route. It is configuration,
    not a measurement - nothing in the code derives these numbers, and a robot
    with no configured route has no route (see `MissionPlanner.route_for`).
    """

    label: str = ""
    x_m: float
    y_m: float


class NavigationConfig(BaseModel):
    """Autonomous navigation tunables (app.navigation).

    The navigation layer NEVER emits motor duty values; it emits velocity
    intent (LinearAngular) that still has to pass the safety gate. Obstacle
    clearances can be more conservative than the gate's — this layer refuses
    to *plan* motion the gate would veto, rather than relying on the gate for
    everything (defence in depth).
    """

    enabled: bool = False
    # The route a patrol actually drives. Empty means patrol is planned but never
    # armed: the planner's built-in waypoint coordinates are SIMULATED
    # placeholders, and arming them would have a real chassis drive towards
    # places nobody measured.
    patrol_route: list[RoutePoint] = Field(default_factory=list)
    laps: int = 1                     # times the patrol route is repeated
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
    # Face-first kiosk: where the face art lives, and the two animations that
    # read it. `lip_sync` only moves the jaw when the status payload carries a
    # measured envelope; `head_motion` is the idle drift. Blink timing is a
    # range so the face never settles into a metronome.
    face_asset: str = "assets/face"
    lip_sync: bool = True
    head_motion: bool = True
    blink_min_s: float = 3.0
    blink_max_s: float = 6.0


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
    mic_tail_silence_s: float = 0.55
    # Minimum RMS the energy gate may use, not the value it trusts. Measured at
    # the real microphone on 2026-10-16: room floor 555-624, a question played on
    # the speaker 9685, and 1200 matched the played question 5 times in 8 while
    # 400 managed 2 - a floor below the room noise means the gate never sees an
    # utterance end, so every capture runs to mic_max_utterance_s.
    # That 1200 is the reason a constant cannot be trusted: on 2026-11-01 the same
    # microphone, with its capture gain at 100% and the speaker card at 100%, read
    # an empty room at p95 162-388 and peaked at 180 with a question playing. At a
    # 1200 bar it delivered no capture at all for two minutes, which is exactly
    # what an empty house looks like. With `mic_noise_floor_auto` on the room sets
    # the bar and this only floors it, so it can never sit under the room either.
    mic_silence_rms: float = 90.0
    # Capture the named device rather than whichever ALSA reports first. Measured
    # 2026-11-01: after the USB wiring changed, `mic_device: ""` resolved to card 3
    # - the webcam's own microphone, the device this file warns about - whose
    # floor never drops below 1200. Every turn burned the whole 6.0 s window and
    # came back as "the", which the robot answered out loud. The same bench, same
    # moment, on the C-Media microphone: p50 482, p95 661.
    mic_device_name: str = ""
    # Re-measure the room at every start and set the gate from it. A constant that
    # was true of one microphone in one position is the assumption that broke.
    mic_noise_floor_auto: bool = True
    mic_noise_floor_sample_s: float = 2.0
    # Gate threshold = max(mic_silence_rms, measured p95 chunk RMS * this). 1.8
    # comes from the October tuning: p95 661 x 1.8 = 1190, the hand-set 1200 to
    # within 1%. Keep it as a ratio, not a level - the same microphone measured
    # p95 162 and p95 388 an hour apart on 2026-11-01, so the product moves with
    # the room and only the relationship is fixed. Raising it further is what
    # clips soft word endings (measured as "what is either"), so it stays modest.
    mic_noise_floor_factor: float = 1.8
    # Shortest voiced stretch that can be an utterance. A fan tick or a door crosses
    # the floor for less than this and is not speech, whatever it transcribes to.
    mic_min_voiced_s: float = 0.3
    # Reject transcripts that are noise dressed as words ("the", "thank you",
    # "the the") before they can become a spoken turn.
    mic_transcript_gate: bool = True
    # Measure the capture itself before it is decoded. Live 2026-11-23 the
    # energy gate was 250 rms while the room's own p95 chunk was 290, so room
    # tone crossed it and Vosk printed fluent sentences ("the people i pulled
    # over for up to date could be available") that were answered out loud.
    # A person's voice repeats at a pitch period; a fan, an air conditioner or
    # the microphone's AGC recovering after a clip does not. `mic_voice_min_s`
    # is how much of the capture has to be periodic to be a voice - 0.16 s is
    # four 40 ms frames, about one short word.
    mic_voice_check: bool = True
    mic_pitch_strength: float = 0.55
    mic_voice_min_s: float = 0.16
    # Blank -> first ALSA playback device. The Pi's only outputs are HDMI and
    # the 3.5 mm jack; which one is wired to a speaker is a bench fact.
    speaker_device: str = ""
    volume: float = 0.8
    # "none" keeps the subsystem honestly disabled instead of silently mocking.
    stt_engine: Literal["none", "vosk"] = "none"
    stt_model_path: str = ""
    tts_engine: Literal["none", "espeak", "sarvam"] = "none"
    tts_voice: str = "en-in"
    tts_words_per_minute: int = 150
    # eSpeak's own prosody. `-p` moves the median pitch and `-P` the pitch range,
    # which is the one that separates a voice with life in it from a monotone:
    # measured on the Pi 2026-11-02, the Hindi voice held a 17 Hz intonation spread
    # across every `-p` while the reference speaker sits at 45.6 Hz, so the range
    # has to be asked for separately from the pitch. Defaults are eSpeak's own, so
    # a build that sets neither sounds exactly as it did before.
    tts_pitch: int = 50
    tts_pitch_range: int = 50
    # Sarvam Bulbul, the hosted Hindi voice the operator selected. These fields
    # describe the request only; none of them is the credential, because a key in
    # this repository is a key in the repository - `sarvam_key_env` names the
    # environment variable the service is started with instead. `tts_voice` keeps
    # naming the eSpeak voice even when the engine is `sarvam`: eSpeak is what
    # pronounces the mouth shapes the face is animated from, while the clip the
    # speaker plays comes from `sarvam_speaker`.
    sarvam_speaker: str = "shubh"
    sarvam_language: str = "hi-IN"
    sarvam_model: str = "bulbul:v3"
    sarvam_sample_rate: int = 24_000
    # Bulbul v3 has no pitch control (that is v2 only), so the low tone the
    # operator tuned out of eSpeak cannot be carried over as a number. Speed can
    # be: `pace` is 0.5-2.0 on v3 and 1.0 is the model's own rate, which is what
    # it sounds natural at. Kept separate from `tts_words_per_minute` because that
    # one is an eSpeak argument and the two engines do not mean the same number.
    sarvam_pace: float = 1.0
    sarvam_timeout_s: float = 8.0
    sarvam_key_env: str = "SARVAM_API_KEY"
    # Ask eSpeak for its own syllable timing so the mouth shapes follow the words
    # rather than only their loudness. The extra syntheses run beside playback, so
    # first audio does not move; switch it off if the Pi needs the CPU back and the
    # face falls back to the loudness-only mouth.
    speech_visemes: bool = True
    wake_word: str = "shresth"
    # Extra transcripts that also count as the wake word. A small offline STT
    # model hears an Indian proper noun as ordinary English ("shresth" came back
    # as "i'm smash" on this bench), and a robot that never answers to its own
    # name is a worse demo than one that answers too eagerly. Add the exact
    # strings the recogniser produced, never a guess.
    wake_aliases: list[str] = Field(default_factory=list)
    # Words the recogniser prints *in place of* the name, honoured only as the
    # first word of an utterance. Measured on this board 2026-10-16 with the
    # shipped Vosk model: an addressed "shresth what is your battery" comes back
    # as "stress what is your battery" - the name is not in the model's
    # vocabulary, so it becomes an English word that is. A keyword-grammar decode
    # pass was tried and measured too (0.08-0.22 s, no better than the plain
    # transcript), so the transcript itself is what gets matched. These cannot go
    # in `wake_aliases`, because that list matches anywhere in the sentence and
    # "stress" appears in ordinary talk; position one is where an address is.
    wake_forms: list[str] = Field(default_factory=list)
    # Exact short direction words that drive without the name.
    # Measured on the bench 2026-11-01: the operator said "move forward" and
    # "move backward", both were refused for want of the wake word, and he
    # reported the wheels as broken. Listing a word here honours it only when the
    # whole utterance is that word and the command parser reads it as a movement,
    # so this list can narrow what drives and cannot widen it - "and then we moved
    # forward" stays a sentence about other people. Every command it lets through
    # still passes the validator, the safety gate, the sonar veto and the
    # watchdog. Empty means the name is always required.
    bare_motion_words: list[str] = Field(default_factory=list)
    # Bound every blocking audio call: a hung device must not hold the loop.
    timeout_s: float = 10.0
    # A spoken number has to be current. The health loop samples battery and
    # sonar every `health.sample_interval_s` (1.0 s in the shipped default), so a
    # reading older than this bound means sampling stalled or the link died, and
    # the answer says that out loud instead of presenting it as a measurement of
    # now. Ten cadence intervals, so a single slow tick does not sound an alarm.
    telemetry_max_age_s: float = 10.0
    # The speaker is the Pi's 3.5 mm jack and the microphone is a separate USB
    # device, so there is no hardware echo path between them: the robot hears
    # its own voice at the microphone. Measured on this bench 2026-11-23 - a
    # five-second reply came back through Vosk as "smith a i've who and case
    # fact madaba how ya doing" and the robot answered it, then answered that,
    # and kept going. The waveform itself cannot identify the copy (the USB
    # capture clock differs from the playback clock by ~0.1 %, which rotates a
    # 1 kHz tone a full cycle every 0.25 s), so the guard uses WHEN the capture
    # ran: a voiced onset inside a playback window - or a capture that was
    # still recording through one - is the robot's own voice, and is never
    # turned into a turn.
    echo_guard: bool = True
    # How long after playback ends a capture is still treated as echo. Measured
    # on this bench 2026-11-23: the speaker's last sample reaches the USB mic
    # 0.68-0.74 s later. At 0.3 s a late fragment escaped the window and reached
    # Vosk ("huh", caught only by the transcript gate), so the tail has to cover
    # the acoustic round trip, not just the capture chunk.
    echo_tail_s: float = 0.9
    # The silence the robot leaves between its own sentences, so they are not
    # merged into one clip. It is NOT long enough to let a person interrupt: the
    # echo of the previous sentence is still arriving for 0.9 s, so every onset
    # inside the gap is (correctly) dropped as the robot's own voice. Real
    # barge-in needs an echo canceller, not a wider gap.
    reply_gap_s: float = 0.3


class RoamingConfig(BaseModel):
    """Autonomous roaming mode parameters.

    The roaming layer NEVER emits motor duty values; it emits velocity
    intent (LinearAngular) that still has to pass the safety gate.
    """

    # --- Mode activation ---------------------------------------------------
    enabled: bool = False          # roaming active only when True

    # --- Movement speeds (m/s) -------------------------------------------
    cruise_speed_mps: float = 0.5  # normal forward cruising speed (~50% duty)
    turn_speed_rps: float = 5.8    # in-place turn rate (~55% duty to overcome stiction)
    reverse_speed_mps: float = 0.55 # reverse for escape maneuvers (~55% duty)

    # --- Clearance thresholds (cm) ---------------------------------------
    # Clear: safe to continue at cruise speed.
    clear_clearance_cm: float = 25.0
    # Warning: slow down, prepare to turn.
    warning_clearance_cm: float = 12.0
    # Critical: must stop or turn immediately (5 cm minimum distance).
    critical_clearance_cm: float = 5.0

    # --- Sensor timing ---------------------------------------------------
    sensor_sample_interval_s: float = 0.1    # how often to re-read sonars
    sensor_max_age_s: float = 1.0            # reading older than this is invalid
    reassess_interval_s: float = 0.1         # decision re-evaluation cadence (fast reflex)
    maneuver_timeout_s: float = 3.0          # max time in turn/reverse before re-check

    # --- Movement limits -------------------------------------------------
    max_forward_speed_mps: float = 1.0
    max_reverse_speed_mps: float = 0.8
    max_turn_speed_rps: float = 6.5
    acceleration_duty_per_s: float = 100.0   # ramp for smooth starts/stops

    # --- Hysteresis -------------------------------------------------------
    # Don't flip left/right on tiny reading changes.
    clearance_hysteresis_cm: float = 5.0

    # --- Recovery ---------------------------------------------------------
    reverse_duration_s: float = 1.2          # how long to reverse when blocked
    turn_duration_s: float = 1.2             # how long to turn when avoiding
    uturn_duration_s: float = 2.0            # how long to turn for 180° escape
    blocked_recheck_interval_s: float = 0.5  # fast recovery when blocked

    # --- NACK recovery -----------------------------------------------------
    max_nack_retries: int = 3                # max NACKs before safe STOPPED state
    nack_backoff_s: float = 0.5              # fast backoff after a NACK before new motion

    # --- Loop prevention ----------------------------------------------------
    max_consecutive_recoveries: int = 5      # max recovery attempts before STOPPED
    progress_window_s: float = 10.0          # window for progress monitoring
    progress_min_m: float = 0.05             # min movement in window to count as progress
    oscillation_max_flips: int = 4           # max left-right flips before STOPPED

    class Config:
        validate_default = True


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

    # `auto` is accepted here because `$ROBOT_MODE` is written into this field by
    # the loader before anything resolves it. It is resolved to a concrete mode
    # at startup (app.core.modes.resolve_mode) and never reaches the hardware
    # factory, so no subsystem has to know what it means.
    mode: Literal["dev", "simulation", "hardware-test", "vision-only", "auto"] = "dev"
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
    drive: DriveConfig = Field(default_factory=DriveConfig)
    health: HealthConfig = Field(default_factory=HealthConfig)
    vision: VisionConfig = Field(default_factory=VisionConfig)
    navigation: NavigationConfig = Field(default_factory=NavigationConfig)
    roaming: RoamingConfig = Field(default_factory=RoamingConfig)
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


class Bts7960ModulePins(BaseModel):
    """One BTS7960 module: one side of the chassis, in the Stage A wiring.

    `en` is a single GPIO with the module's `R_EN` and `L_EN` bridged together.
    That is deliberate: over-temperature on this chip latches off until the
    enable is taken low, so an enable wired to +5 V would make a faulted side
    unrecoverable by software - which is exactly the "commands accepted, no
    fault reported, one wheel turning" ghost this chassis has produced before.
    `rpwm` drives forward, `lpwm` drives reverse; the PWM rides the direction
    input, not the enable, and the module generates its own dead time.
    """

    en: Esp32Pin
    rpwm: Esp32Pin
    lpwm: Esp32Pin


class Bts7960Pins(BaseModel):
    left: Bts7960ModulePins
    right: Bts7960ModulePins
    # Per-side electrical inversion. A motor pair that is mounted mirror-image
    # (or wired to the opposite OUT polarity) needs the opposite duty sign to
    # travel the same chassis direction as its partner. These flags are applied
    # at the frame boundary in `Esp32LinkClient.send_motor`, so every layer
    # above it — planner, controller, safety gate — keeps pure chassis
    # semantics and only the wire carries the correction.
    #
    # Both flags exist only because one L298N had its two channels wired to the
    # two sides with opposite polarity. With one module per side the correct
    # fix is to swap the motor leads at the terminals until a positive duty
    # travels forward on both sides, and then leave both flags false.
    left_reversed: bool = False
    right_reversed: bool = False


class UltrasonicMount(BaseModel):
    """One HC-SR04 pair. angle_deg: 0 = forward, 180 = rear."""

    trigger_pin: int
    echo_pin: int
    angle_deg: int
    canonical_label: Literal["front_left", "front_center", "front_right", "rear"]
    # Per-sensor calibration offset in mm (added to raw distance)
    calib_offset_mm: int = 0


# GPIOs that cannot carry a new signal on the ESP32-S3 N16R8 board, for
# electrical reasons. See docs/BTS7960_DRIVE_SWAP_PLAN.md section 4 for how this
# budget was derived; a config that names one of these is a wiring mistake that
# must be caught when the config loads, not on the floor.
S3_ELECTRICALLY_UNUSABLE_GPIOS: dict[int, str] = {
    0: "boot strap",
    3: "boot strap / JTAG",
    19: "USB D-",
    20: "USB D+",
    45: "boot strap (VDD_SPI)",
    46: "boot strap",
}

# Free electrically, spoken for physically on this bench. The motor-driver swap
# found GPIO 8 already carrying a sensor, which is why the right module's enable
# is on GPIO 15. Not yet meter-verified, so it lives here rather than in the
# table above - but a second subsystem claiming 8 is exactly the collision this
# guard exists to refuse.
S3_BENCH_CONSUMED_GPIOS: dict[int, str] = {
    8: "sensor on the bench (operator report 2026-11-17, UNVERIFIED)",
}


class Esp32ConfigHw(BaseModel):
    uart_port: str = "/dev/ttyS0"
    baudrate: int = 115200
    heartbeat_interval_s: float = 0.5
    watchdog_timeout_s: float = 2.0
    obstacle_stop_cm: int = 15
    pwm_frequency_hz: int = 1000
    battery_adc_fullscale_mv: int = 3300
    battery_divider_x100: int = 403
    fault_clear_ms: int = 50
    motor_driver: Bts7960Pins
    ultrasonic: dict[str, UltrasonicMount]
    battery_adc_pin: int = 9
    estop_button_pin: int = 1
    status_led_pin: int = 2
    # Sonar temperature for speed of sound compensation (v = 331.3 + 0.606*T m/s)
    sonar_temp_c: int = 25

    def named_gpios(self) -> list[tuple[str, int]]:
        """Every ESP32 GPIO this config claims, as (owner, pin)."""
        out: list[tuple[str, int]] = []
        for side, module in (("left", self.motor_driver.left), ("right", self.motor_driver.right)):
            out.append((f"motor.{side}.en", module.en.pin))
            out.append((f"motor.{side}.rpwm", module.rpwm.pin))
            out.append((f"motor.{side}.lpwm", module.lpwm.pin))
        for label, mount in self.ultrasonic.items():
            out.append((f"sonar.{label}.trigger", mount.trigger_pin))
            out.append((f"sonar.{label}.echo", mount.echo_pin))
        out.append(("battery_adc", self.battery_adc_pin))
        out.append(("estop_button", self.estop_button_pin))
        out.append(("status_led", self.status_led_pin))
        return out

    @model_validator(mode="after")
    def _check_gpio_budget(self) -> Esp32ConfigHw:
        seen: dict[int, str] = {}
        for owner, pin in self.named_gpios():
            if not 0 <= pin <= 48:
                raise ValueError(f"{owner}: GPIO {pin} is not an ESP32-S3 GPIO")
            for table in (S3_ELECTRICALLY_UNUSABLE_GPIOS, S3_BENCH_CONSUMED_GPIOS):
                if pin in table:
                    raise ValueError(
                        f"{owner}: GPIO {pin} is unusable ({table[pin]}); "
                        "pick a free pin"
                    )
            if pin in seen:
                raise ValueError(f"{owner}: GPIO {pin} already claimed by {seen[pin]}")
            seen[pin] = owner
        return self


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
