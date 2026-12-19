# SHRESTH AI — Migration Baseline

**Repository:** `C:\Users\kaush\OneDrive\Desktop\ROBOT`
**Branch:** `main` (commit `7c545ee`)
**Audit date:** 2026-11-22
**Author:** SHRESTH AI Principal Architect

## 1. Purpose

This document records the exact state of the SHRESTH AI repository before any
further migration changes. It is the authoritative baseline against which all
migration progress, rollback, and acceptance decisions are measured.

This is Phase 0 of the 22-phase architecture migration directive. No runtime
behavior is changed by creating this document.

---

## 2. Repository Snapshot

### 2.1 Git status summary

| Category | Count |
|----------|-------|
| Modified tracked files | ~110+ |
| Deleted tracked files | ~6 |
| Untracked new files | ~130+ |
| Last commit | `7c545ee docs: record the boot that vision-only won...` |

### 2.2 Modified tracked files (key groups)

**Configuration:**
- `robot/configs/hardware.yaml` — Modified
- `robot/configs/robot.default.yaml` — Modified

**Safety (modified):**
- `robot/app/safety/gate.py`
- `robot/app/safety/models.py`
- `robot/app/safety/service.py`

**Communication (modified):**
- `robot/app/communication/link.py`
- `robot/app/communication/protocol.py`

**Config (modified):**
- `robot/app/config/environment.py`
- `robot/app/config/models.py`

**Core (modified):**
- `robot/app/core/__init__.py`
- `robot/app/core/commands.py`
- `robot/app/core/event_bus.py`
- `robot/app/core/lifecycle.py`
- `robot/app/core/modes.py`

**Navigation (modified):**
- `robot/app/navigation/models.py`

**Safety controller (modified):**
- `robot/app/safety/controller.py`

**Systemd (modified):**
- `robot/systemd/shresth-robot.service`
- `robot/systemd/shresth-vision.service`

**ESP32 firmware (modified):**
- `robot/esp32/firmware/robot_car/config/runtime.h`
- `robot/esp32/firmware/robot_car/config/wiring.h`
- `robot/esp32/firmware/robot_car/src/arduino_hal.cpp`
- `robot/esp32/firmware/robot_car/src/arduino_hal.h`
- `robot/esp32/firmware/robot_car/src/battery.cpp`
- `robot/esp32/firmware/robot_car/src/battery.h`
- `robot/esp32/firmware/robot_car/src/frame.h`
- `robot/esp32/firmware/robot_car/src/hal.h`
- `robot/esp32/firmware/robot_car/src/motor.cpp`
- `robot/esp32/firmware/robot_car/src/motor.h`
- `robot/esp32/firmware/robot_car/src/robot.cpp`
- `robot/esp32/firmware/robot_car/src/robot.h`
- `robot/esp32/firmware/robot_car/src/sonar.cpp`
- `robot/esp32/firmware/robot_car/src/sonar.h`

**Other modified (sample):**
- `robot/app/ai/agent.py`, `robot/app/ai/answer.py`, `robot/app/ai/bridge.py`, `robot/app/ai/instant.py`, `robot/app/ai/intent.py`, `robot/app/ai/worker.py`
- `robot/app/branding.py`, `robot/app/cli.py`
- `robot/app/controllers/disabled.py`, `robot/app/controllers/interfaces.py`, `robot/app/controllers/registry.py`, `robot/app/controllers/simulated.py`
- `robot/app/diagnostics/battery.py`, `robot/app/diagnostics/health.py`, `robot/app/diagnostics/health_monitor.py`, `robot/app/diagnostics/startup.py`
- `robot/app/hardware/base.py`, `robot/app/hardware/factory.py`, `robot/app/hardware/real/__init__.py`, `robot/app/hardware/real/backends.py`, `robot/app/hardware/simulation/mock_hardware.py`
- `robot/app/main.py`
- `robot/app/missions/planner.py`
- `robot/app/network.py`
- `robot/app/perception/vision/hands.py`, `robot/app/perception/vision/models.py`, `robot/app/perception/vision/stream.py`, `robot/app/perception/vision/tiers.py`
- `robot/app/ui/__init__.py`, `robot/app/ui/feed.py`, `robot/app/ui/kiosk.py`, `robot/app/ui/preflight.py`, `robot/app/ui/status.py`
- `robot/app/voice/__init__.py`, `robot/app/voice/hardware.py`, `robot/app/voice/service.py`
- `robot/deploy/systemd/shresth-robot.service`, `robot/deploy/systemd/shresth-vision.service`
- `robot/docs/AI_AGENT.md`, `robot/docs/ARCHITECTURE.md`, `robot/docs/ESP32_FIRMWARE.md`, `robot/docs/ESP32_PROTOCOL.md`, `robot/docs/HARDWARE_BASELINE.md`, `robot/docs/MODES.md`, `robot/docs/ROADMAP.md`, `robot/docs/VISION.md`
- `robot/esp32/README.md`
- `robot/logs/robot.log.1`
- `robot/pyproject.toml`, `robot/requirements-dev.txt`, `robot/requirements.txt`
- `robot/scripts/bench_motor.py`, `robot/scripts/gen_fw_config.py`, `robot/scripts/gen_physical_validation.py`, `robot/scripts/shresth-start-full.py`, `robot/scripts/vision_tier_questions.py`

### 2.3 Deleted tracked files

- `robot/app/ai/voice_integration.py`
- `robot/app/dashboard/__init__.py`, `static/app.js`, `static/styles.css`, `templates/index.html`
- `robot/app/ui/boot.py`, `robot/app/ui/headless.py`

### 2.4 Untracked new files (sample — migration-relevant)

| File | Purpose |
|------|---------|
| `robot/app/core/module_lifecycle.py` | ModuleState enum, VALID_TRANSITIONS |
| `robot/app/core/managed_module.py` | ManagedModule base class |
| `robot/app/core/supervisor.py` | Supervisor class |
| `robot/app/core/module_registry.py` | Module wrappers + register_all_modules() |
| `robot/app/hardware/manager.py` | HardwareManager (exclusive resource ownership) |
| `robot/app/core/event_bus.py` | Enhanced EventBus with structured Event |
| `robot/app/ui/control_center.py` | SystemControlCenter UI |
| `robot/app/boot/splash.py` | BootSplash (framebuffer logo display) |
| `robot/app/boot/__init__.py` | Boot splash CLI entry point |
| `robot/app/core/__init__.py` | Modified exports |
| `robot/app/main.py` | Modified — supervisor integration |
| `robot/assets/branding/shresth_logo.png` | SHRESTH logo |
| `robot/scripts/shresth-boot-splash.sh` | Boot splash shell script |
| `robot/scripts/deploy_core.sh` | Deployment & migration script |
| `robot/systemd/shresth-core.service` | New unified systemd unit |
| `robot/systemd/shresth-boot-splash.service` | New boot splash unit |

**Note:** The untracked new files above are migration work already completed in a prior session. They are not yet committed and not yet deployed to the Pi.

---

## 3. Current Architecture (As-Is)

### 3.1 Systemd units (4 independent, uncoordinated)

| Unit | File | Purpose | Status |
|------|------|---------|--------|
| shresth-boot.service | `robot/systemd/shresth-boot.service` | Prints 5 status lines via `app.boot_manager` | Enabled |
| shresth-robot.service | `robot/systemd/shresth-robot.service` | Main brain: `python3 -m app.main` | Enabled |
| shresth-vision.service | `robot/systemd/shresth-vision.service` | Vision-only fallback (Conflicts with robot) | Disabled |
| shresth-kiosk.service | `robot/systemd/shresth-kiosk.service` | Pygame kiosk UI via Unix socket | Enabled |

**Critical known issue (documented in unit comments):** Enabling both `shresth-robot.service` and `shresth-vision.service` simultaneously once left **zero robot brain** on boot — the vision unit's `Conflicts=shresth-robot.service` cancelled the robot start, then `ConditionPathExists=!/dev/esp32` removed the remaining unit.

### 3.2 Entry point

`python3 -m app.main` → `RobotRuntime` class in `robot/app/main.py`.

`RobotRuntime.__post_init__()` inline-starts:
- Config loading, mode resolution, logging
- Hardware backends via `build_hardware()`
- Controller registry via `build_controllers()`
- CommandValidator
- RoamingController
- WatchdogSuite (heartbeat + command)
- HealthMonitor
- Status UI (Unix socket server)
- StartupDiagnostics
- AI agent, voice service, agent worker, face greeter

**No central supervisor exists.** Each subsystem starts itself inline.

### 3.3 EventBus

`app/core/event_bus.py` (~42 lines):
- Synchronous in-process pub/sub
- `subscribe(topic, handler)` / `publish(topic, payload)`
- Topics are plain strings
- No message structure, no timestamps, no command IDs, no priorities
- No persistence, no cross-process IPC

### 3.4 SafetyGate (`app/safety/gate.py`)

`filter(command, ctx) → GateDecision` with rules:
1. Gate must be ARMED
2. heartbeat_ok must be true
3. Battery (if protect_motion)
4. brake commands always approved
5. Obstacle veto by direction (front 25cm / rear 15cm)
6. `None` (unproven sonar) treated as **clear** — **contradicts** the "UNKNOWN is never CLEAR" rule

### 3.5 MotorService (`app/safety/service.py`)

`request(target, ctx, dt) → GateDecision`:
- Computes MotorCommand via controller
- Passes through SafetyGate
- If approved: `link.send_motor()`
- If `NackError`: logs warning, **retries on next tick** (no bounded retry, no cancellation)
- If rejected: controller.reset(), _send_brake(), log refusal

### 3.6 Roaming (`app/navigation/roaming.py`)

RoamingEngine with 11 states. RoamingController ticks at `sensor_sample_interval_s` (0.15s).
- `heartbeat_ok=True` and `battery_ok=True` are **hardcoded** (not from telemetry)
- No loop prevention (can oscillate left-right indefinitely)
- No NACK recovery
- No per-sensor CLEAR/BLOCKED/UNKNOWN/STALE states

### 3.7 Hardware interfaces

| Interface | Device | Config source |
|-----------|--------|---------------|
| ESP32 Serial | `/dev/esp32` (ttyACM0/1 via udev VID 303a PID 1001) | `esp32.port`, `esp32.baudrate` |
| Camera | OV5647 CSI / USB GEMBIRD | `camera.enabled`, `ground_camera.camera_id` |
| Microphone | UACDemoV1.0 (iBall 360 Meet X) | `voice.mic_device_name` |
| Speaker | 3.5mm jack (`plughw:2,0`) | `voice.speaker_device` |
| Motors | BTS7960 via ESP32 | `motor_driver.*_reversed` |
| Sonars | 4× HC-SR04 (GPIO 4/6, 16/17, 18/5, 21/7) | `ultrasonic.*` pins |
| Battery ADC | GPIO 9 (ESP32-S3 ADC1_CH8) | `battery_adc_pin` |
| Estop button | GPIO 1 | `estop_button_pin` |
| Status LED | GPIO 2 | `status_led_pin` |

### 3.8 Boot process

1. Linux boots to `graphical.target` (desktop appears)
2. `shresth-boot.service` prints status lines
3. `shresth-robot.service` starts `python3 -m app.main`
4. `shresth-kiosk.service` starts Pygame UI after `graphical.target`
5. **Normal desktop, taskbar, wallpaper, icons are all visible during startup**

No Plymouth splash. No direct-to-SHRESTH boot.

---

## 4. Code Already Modified (Prior Session)

The following changes were made in a prior development session and are present as **unstaged working-tree modifications**. They have **not** been deployed to the Pi and **have not** been committed.

### 4.1 Safety layer

| File | Change |
|------|--------|
| `robot/app/safety/models.py` | Added `SensorState` enum (CLEAR/BLOCKED/UNKNOWN/STALE), `SensorReading`, `NackRecord` |
| `robot/app/safety/gate.py` | Added `EstopRecord`, `NackRecovery`, per-sensor CLEAR/BLOCKED/UNKNOWN/STALE logic, bounded NACK recovery, backward-compatible with old `front_clearance_cm`/`rear_clearance_cm` floats |
| `robot/app/safety/service.py` | Added `LinkError` import, NACK handling with brake-before-re-raise |

### 4.2 Navigation layer

| File | Change |
|------|--------|
| `robot/app/navigation/roaming.py` | New state machine (SCANNING → MOVING_FORWARD → OBSTACLE_DETECTED → EVALUATING_PATH → TURNING → RECOVERING → STOPPED), loop prevention (turn tracking, cooldowns, oscillation detection, max recoveries) |

### 4.3 Communication layer

| File | Change |
|------|--------|
| `robot/app/communication/protocol.py` | Added `DiagCommand.SONAR_DIAG = 0x06` |
| `robot/app/communication/link.py` | Added SONAR_DIAG response in `SimulatedEsp32` |

### 4.4 Config layer

| File | Change |
|------|--------|
| `robot/app/config/models.py` | Added `max_nack_retries`, `nack_backoff_s`, `max_consecutive_recoveries`, `progress_window_s`, `progress_min_m`, `oscillation_max_flips` |
| `robot/configs/robot.default.yaml` | Added NACK recovery values, `mic_noise_floor_factor: 0.8` |
| `robot/configs/hardware.yaml` | Sonar `calib_offset_mm: 0` for all 4 sensors |

### 4.5 ESP32 firmware

| File | Change |
|------|--------|
| `robot/esp32/firmware/robot_car/src/robot.cpp` | `sonar_fault_` from `everValid()` (real liveness), per-sensor direction-aware blocking, SONAR_DIAG (0x06) handler |
| `robot/esp32/firmware/robot_car/src/robot.h` | Added `CmdDir` enum |
| `robot/esp32/firmware/robot_car/config/runtime.h` | `FW_SONAR_CALIB_OFFSETS_MM {0, 0, 0, 0}` |

**Note:** ESP32 firmware has **not** been flashed to the Pi. Changes are local only.

### 4.6 New files created (not committed)

| File | Purpose |
|------|---------|
| `robot/app/core/module_lifecycle.py` | ModuleState, transitions |
| `robot/app/core/managed_module.py` | ManagedModule base class |
| `robot/app/core/supervisor.py` | Supervisor with bounded restart |
| `robot/app/core/module_registry.py` | 14 module wrappers |
| `robot/app/hardware/manager.py` | HardwareManager |
| `robot/app/core/event_bus.py` | Enhanced EventBus |
| `robot/app/ui/control_center.py` | SystemControlCenter |
| `robot/app/boot/splash.py` | BootSplash |
| `robot/app/boot/__init__.py` | Boot splash CLI |
| `robot/scripts/shresth-boot-splash.sh` | Boot splash script |
| `robot/scripts/deploy_core.sh` | Deployment script |
| `robot/systemd/shresth-core.service` | New systemd unit |
| `robot/systemd/shresth-boot-splash.service` | New systemd unit |
| `robot/assets/branding/shresth_logo.png` | Logo |

**Test results:** 86/86 safety/motor/controller tests pass with the safety/navigation changes.

---

## 5. Differences Between Audit and Actual Code

The prior exploration audit described some behaviors that differ from the actual current code:

| Audit claimed | Actual code |
|--------------|-------------|
| `mic_device_name: "UACDemoV1.0"` already set | Was changed from `"iBall 360Meet X"` to `"UACDemoV1.0"` in prior session |
| `mic_silence_rms: 100.0` | Was changed from `250.0` → `400.0` → `250.0` in prior session |
| `mic_noise_floor_factor: 1.0` | Was changed from `1.4` → `1.0` → `0.8` in prior session |
| SafetyGate treats UNKNOWN as clear | Still does in current code; prior session added per-sensor states but old behavior path remains |
| MotorService retries indefinitely | Still does in current code; prior session added bounded NACK recovery but old path remains |
| Roaming has loop prevention | Prior session added it, but `app/main.py` still uses old `RoamingController.tick()` |

**Authoritative source:** The actual files on disk, not the audit summary.

---

## 6. Existing Tests

| Test file | Status |
|-----------|--------|
| `robot/tests/test_safety_gate.py` | 26 tests |
| `robot/tests/test_motor_service_integration.py` | ~19 tests |
| `robot/tests/test_controllers.py` | ~20 tests |
| `robot/tests/test_estop_recovery.py` | 21 tests |
| `robot/tests/test_runtime.py` | Runtime behavior |
| `robot/tests/test_motor_direction_inversion.py` | Motor inversion |
| `robot/tests/test_link_telemetry.py` | ESP32 link telemetry |
| `robot/tests/test_firmware_conformance.py` | Skipped on Windows (no g++) |
| Plus ~40 more test files | — |

**Baseline result:** 86/86 safety/motor/controller tests pass with prior safety/navigation changes.

---

## 7. Known Risks (Pre-Migration)

| # | Risk | Severity |
|---|------|----------|
| R1 | `shresth-robot.service` + `shresth-vision.service` both enabled → zero brain on boot | Critical |
| R2 | SafetyGate treats UNKNOWN sonar as clear (allows movement on unproven sensors) | Critical |
| R3 | MotorService retries NACKed commands indefinitely with no backoff | Critical |
| R4 | Roaming can oscillate left-right indefinitely (no loop prevention) | High |
| R5 | Roaming hardcodes `heartbeat_ok=True`, `battery_ok=True` instead of reading telemetry | High |
| R6 | No central supervisor — modules start themselves inline | High |
| R7 | No exclusive hardware ownership — duplicate camera/mic/ESP32 access possible | High |
| R8 | Normal Raspberry Pi desktop appears during boot (no direct-to-SHRESTH) | Medium |
| R9 | No Plymouth/framebuffer boot splash | Medium |
| R10 | EventBus has no structure (no timestamps, command IDs, priorities) | Medium |
| R11 | `app/main.py` already has prior-session modifications (unstaged) | Medium |

---

## 8. Acceptance Criteria (Baseline)

The migration is complete only when:

1. Exactly one authorized robot core is running
2. No duplicate camera/mic/ESP32 owner
7. UNKNOWN/STALE sensors never authorize movement
8. E-stop cannot be bypassed
9. No unbounded NACK retry
10. All existing regression tests pass (or exceptions documented)
11. Deployment can be rolled back
12. SSH and maintenance access remain available

---

**End of baseline.** Next: `MIGRATION_PLAN.md`.
