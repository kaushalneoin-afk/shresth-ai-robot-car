# PieBot Roadmap

Status legend: `DONE` (verified by a run in session), `STUB` (imports, untested),
`PARTIAL`, `NEXT`.

## Phase 0 — Foundation

- [x] **DONE** Repo scaffold + AGENTS.md + README + .gitignore.
- [x] **DONE** Config system (pydantic) + `hardware.yaml` + `robot.default.yaml`.
- [x] **DONE** Modes (`dev`/`simulation`/`hardware-test`) with safe defaults.
- [x] **DONE** Deterministic motion controller (duties, ramp, deadzone, clamp).
- [x] **DONE** Safety gate: arm/disarm, e-stop latch, heartbeat/battery/obstacle veto.
- [x] **DONE** MotorService — the single boundary to the ESP32 client.
- [x] **DONE** ESP32 framing protocol (CRC-8/SAE-J1850) + codecs.
- [x] **DONE** Links: loopback, serial (stub), simulated-ESP32, `Esp32LinkClient`.
- [x] **DONE** Hardware factory: simulation in dev/simulation; refuses real in
      hardware-test without devices.
- [x] **DONE** Mission planner + JSON mission memory (atomic writes).
- [x] **DONE** Intent parser (deterministic rules) + Ollama text client.
- [x] **DONE** Dashboard (FastAPI view, parses only, never executes).
- [x] **DONE** CLI: `env`, `demo`, `ollama-smoke`, diagnostics.
- [x] **DONE** `ruff check` clean; **88 pytest cases pass** (run in-session).
- [x] **DONE** Docs: ARCHITECTURE, HARDWARE_BASELINE, MODES, SIMULATION, ESP32_PROTOCOL.

## Phase 1 (software) — Production runtime foundation

- [x] **DONE** `app/main.py` `RobotRuntime`: env config -> logging -> hardware ->
      controllers -> state machine -> watchdogs -> health monitor -> persistent
      state; `main()` adds `--mode`/`--tick` + SIGINT/SIGTERM graceful shutdown.
- [x] **DONE** `app/config/environment.py` (`EnvironmentConfig` + `.env` loader).
- [x] **DONE** `app/core/state.py` state machine (`booting/ready/estop/fault/shutdown`).
- [x] **DONE** `app/core/commands.py` `RobotCommand`/`CommandValidator` (limits,
      timeouts, resolved timeouts, known-mission checks) + convenience ctors.
- [x] **DONE** `app/core/watchdog.py` heartbeat + command-timeout watchdogs
      (one-shot expiry, latched until fed/reset) + `WatchdogSuite`.
- [x] **DONE** `app/core/persistence.py` atomic JSON robot state
      (boot count, last mode/shutdown/estop/errors).
- [x] **DONE** `app/diagnostics/health_monitor.py` periodic health snapshot
      (battery classification + ultrasonic) with `simulated` labels.
- [x] **DONE** `app/diagnostics/startup.py` fail-fast startup checklist
      (critical fails abort; non-critical are warnings).
- [x] **DONE** Ten clean controller interfaces (`app/controllers/interfaces.py`)
      with simulated implementations + `ControllerRegistry` wiring the shared
      ESP32 link; motors stop before the link closes on shutdown.
- [x] **DONE** `--mode hardware-test` refuses to build on a non-Linux host.
- [x] **DONE** `cli env`, `cli demo` re-verified; `app.main` loop exits cleanly on
      shutdown request (all in-session).
- [x] **DONE** **179 pytest cases pass**; `ruff check .` clean (run in-session).
- [~] **PARTIAL** Type check with mypy: **skipped/deferred** — mypy not installed
      and not in `requirements-dev.txt`; will run in the hardware-test phase.
- [x] **DONE** Pi baseline script + `sshpi.py` refresh for the new host `10.61.7.245`.
- [ ] **NEXT** Final phase report (adds Phase 1 software items above).

## Phase 2a — ESP32 firmware (software, host-verified SIMULATED)

- [x] **DONE** Protocol extended Pi-side: DIAG/DIAG_RESP frames, StatusFlags,
      DiagCommand, STATUS `flags + uptime_ms` telemetry; `docs/ESP32_PROTOCOL.md`
      updated (STATUS/DIAG/robustness table/golden frames).
- [x] **DONE** Firmware config generator `scripts/gen_fw_config.py` ->
      `esp32/firmware/robot_car/config/{wiring,runtime}.h` (single source
      `configs/*.yaml`); regenerates on every pin/threshold change.
- [x] **DONE** Firmware core (portable C++17 behind `pie::Hal`): frame codec +
      CRC-8 with resync, L298N differential clamp [-100,100], sequential
      HC-SR04 scheduler, battery EMA + low/critical, heartbeat watchdog
      (no-first-heartbeat = no motion), latched e-stop, level-triggered
      obstacle stop, battery-critical hold, STATUS/DIAG/telemetry replies.
      Arduino glue: `robot_car.ino` + `arduino/arduino_hal.{h,cpp}` (NOT yet
      compiled for ESP32).
- [x] **DONE** Native host C++ tests (`tests/host_main.cpp`, mock HAL) + pytest
      `tests/test_firmware_conformance.py` byte-for-byte cross-check vs Python
      protocol — **all pass with g++**. `SimulatedEsp32` parity: POWERED_ON
      flag + firmware-identical DIAG text.
- [x] **DONE** `scripts/esp32_diag.py` PowerShell-free diagnostic CLI
      (ping/status/battery/sonar/diag/estop/reset), verified against `--sim`.
- [x] **DONE** **200 pytest cases pass**; `ruff check .` clean (run in-session).
- [~] **PARTIAL** Compile for ESP32 with `arduino-cli`, flash, and run the bench
      test protocol in `docs/ESP32_FIRMWARE.md`. Flashed and alive on the
      bench S3; steps 2 (UART bring-up), 3 (codec), 6 (heartbeat watchdog),
      7-serial (frame e-stop) VERIFIED in-session. Remaining: sonar (4) /
      motor polarity-on-stand (5) / button e-stop (7) / battery calibration (8)
      / wheeled run (9) — need wiring + lift + multimeter.
- [ ] **NEXT** `hardware-test` mode real backends (ESP32MotorDriver, real
      battery, real ultrasonic) behind the existing interfaces.

## Phase 2b — Bench / hardware-test (pins now partially bench-verified)

- Board conflicts found on the real S3 (HARDWARE_BASELINE.md): GPIO19/20 =
  USB, NOT usable; GPIO27 crashes on OUTPUT — repinned IN4 27->11; pins 26-37
  suspect until proven. Other wired pins proven stable.
- Free `/dev/ttyS0` from the serial console (needs user permission): disable
  console login, keep `enable_uart=1`. Bench currently uses the USB-CDC link.
- Wire ESP32 + L298N + HC-SR04 + battery divider per `configs/hardware.yaml`
  (update after scope/multimeter confirmation; ECHO must be divided to 3.3 V).
- Calibrate battery divider/full-scale + record in HARDWARE_BASELINE.md
  (current defaults would clamp a 7.4 V pack at 6.6 V).
- Bench-test motors on a stand (mandatory before any wheeled run).

## Phase 2 — Perception

- Camera driver (libcamera/picamera2) + frame pipeline + object queries.
- Ultrasonic ingest into `app/perception` on real data.

### Phase 2 completed items (production computer vision — SIMULATED/UNVERIFIED)

- [x] **DONE** Vision pipeline `app/perception/vision/`: camera abstraction
      (`CameraBackend` + simulated numpy generator + `PiCameraBackend` gated on
      hardware detection), preprocess, detection registry (`simulated` /
      `motion` no-model), IoU tracker with stable ids, per-class counter,
      scene analysis, FPS/CPU/RAM monitor, reconnect + health.
- [x] **DONE** Structured perception contract
      (`objects/obstacles/people/tracked_objects/scene_description/confidence`)
      via `PerceptionReport.to_dict()`; every record carries `simulated`.
- [x] **DONE** `VisionController` + `SimVisionController` wired into
      `ControllerRegistry`; vision NEVER emits motor intent.
- [x] **DONE** CLI `piebot camera {test,snapshot,stream,vision}` + scripts
      `scripts/camera_test.py`, `camera_snapshot.py` (pure-stdlib PNG writer),
      `camera_stream.py`, `vision_diagnostics.py` — all verified in-session on
      the dev host with SIMULATED frames.
- [x] **DONE** Config: `vision:` section in `robot.default.yaml`,
      `camera.exposure_us` in `hardware.yaml`, `VisionConfig` model.
- [x] **DONE** **241 pytest cases pass**; `ruff check .` clean (run in-session).
- [~] **UNVERIFIED** Real picamera2 capture path (`PiCameraBackend`): camera
      hardware ABSENT on the Pi (no unicam node, picamera2 "No camera number 0
      found"). Requires the camera to be connected before capture can be verified.
- [ ] **NEXT** Connect camera -> re-run `scripts/camera_test.py`, snapshot,
      stream, calibrate exposure, verify real detection flow on the Pi.

## Phase 3 — Autonomy

- Mission execution engine (planner outputs become real navigation commands
  through the safety stack only).
- Obstacle-avoidance + waypoints wired to `MotionPrimitives` -> `MotorService`.
- Voice I/O and touchscreen UI on the 7" display.

### Phase 3 completed items (deterministic autonomous navigation — SIMULATED/UNVERIFIED)

- [x] **DONE (sim only)** Navigation data models `app/navigation/models.py`:
      `Waypoint`, `Pose` (labelled dead-reckoned, simulated), `SectorMap`
      (front_left/front/front_right/rear), `ObstacleEvidence`, `NavResult`,
      `NavState` (idle/awaiting/driving/turning/avoiding/reversing/recovering /
      stuck/waypoint_arrived/route_done/estop/lost/stopped).
- [x] **DONE (sim only)** Sensor fusion `app/navigation/map.py`: builds the map
      from sonar (`front_center` label mapping) plus vision bboxes mapped to
      sectors; unknown/out-of-range and stale readings are hazards, never
      "clear"; conservative multi-source fusion (closest wins).
- [x] **DONE (sim only)** Safe direction selection `app/navigation/decider.py`:
      deterministic policy (drive when all front sectors open -> turn toward a
      genuinely open flank -> drive the open center gap -> reverse only if rear
      clear -> stuck); `stuck` for stale/unknown data. Never chooses motion into
      a closed/stale sector.
- [x] **DONE (sim only)** State machine `app/navigation/state.py`: waypoint
      ETA timeouts, stuck window (no-progress detection), recovery attempts,
      route metrics.
- [x] **DONE (sim only)** Orchestration `app/navigation/engine.py`:
      MISSION -> NAVIGATION -> SAFETY -> ESP32 via the injected MotorController
      (the only motor boundary). Emergency stop on lost heartbeat / low
      battery; gate refusals become an explicit `stopped` cycle; pose advanced
      only by the post-gate commanded intent.
- [x] **DONE (sim only)** Wiring: `NavigationController.route()/tick()` on the
      interface + `SimNavigationController` (backed by the engine);
      `resolve_route()` maps `MissionPlan.waypoint` labels to concrete
      `Waypoint` coordinates (SIMULATED placeholder coords, replaced when real
      odometry/floorplan lands).
- [x] **DONE (sim only)** CLI `piebot sim-nav [--cycles N] [--json]`: end-to-end
      simulated route (obstacle phase -> reverse/turn -> drive -> waypoint
      arrived -> route_done) with explicit `SIMULATED` labelling.
- [x] **DONE (sim only)** 19 new navigation tests cover all 10 required
      scenarios (obstacle ahead/left/right/behind, multiple obstacles, sensor
      failure, stale sensor data, ESP32 comm loss, emergency stop, stuck robot)
      plus mission->waypoint and registry wiring. **261 pytest cases pass**;
      `ruff check .` clean (run in-session).
- [ ] **REQUIRED BEFORE CLAIMING COMPLETE** Physical testing on the real robot
      (wheeled run on a bench stand first): real sonar feeds, odometry-backed
      pose, test all 10 scenarios live. Until then, autonomous navigation is
      SIMULATION-VERIFIED only and must not be presented as hardware-complete.

## Phase 4 — Polish

- Real Ollama on the Pi (or remote) feeding the deterministic intent layer.
- Self-verification of missions (retry bookkeeping in JSON memory).
- Dashboard on the Pi serving telemetry.

## Guardrails for every phase

- Motor commands ONLY via `Service -> SafetyGate -> Esp32LinkClient`.
- Never disable the ESP32 watchdog; never present simulated as hardware.
- Update `docs/HARDWARE_BASELINE.md` on every hardware change.