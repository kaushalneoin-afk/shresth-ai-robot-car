# SHRESTH AI CORE — Unified Robot Operating Platform
## Implementation Summary & Migration Guide

---

## 1. Existing Architecture Audit

### Current State (Before Changes)

| Component | Implementation | Files |
|-----------|---------------|-------|
| Systemd Units | 4 independent services | `systemd/shresth-robot.service`, `shresth-vision.service`, `shresth-kiosk.service`, `shresth-boot.service` |
| Entry Point | `python3 -m app.main` → `RobotRuntime` | `app/main.py` |
| UI | Pygame fullscreen kiosk with animated face | `app/ui/kiosk.py`, `app/ui/face.py`, `app/ui/portrait.py` |
| Communication | In-process `EventBus`, Unix socket (`shresth-status.sock`), serial `/dev/esp32` | `app/core/event_bus.py`, `app/ui/status.py`, `app/communication/link.py` |
| State Machine | `RobotStateMachine` (BOOTING → ... → FULL_READY) | `app/core/state.py` |
| Safety Gate | `SafetyGate.filter()` - last Pi-side check | `app/safety/gate.py` |
| Hardware Factory | Picks simulated vs real backends | `app/hardware/factory.py` |
| Voice | ALSA mic, Vosk STT, espeak-ng/Sarvam TTS | `app/voice/` |
| Navigation | `RoamingController` state machine | `app/navigation/roaming.py` |
| Config | Pydantic models from YAML | `app/config/models.py`, `configs/robot.default.yaml` |
| Persistence | JSON state store | `app/core/persistence.py` |

### Hardware Interfaces

| Interface | Device | Config |
|-----------|--------|--------|
| ESP32 Serial | `/dev/esp32` (ttyACM0/1 via udev) | `esp32.port`, `esp32.baudrate` |
| Camera | OV5647 CSI / USB GEMBIRD | `camera.enabled`, `ground_camera.camera_id` |
| Microphone | UACDemoV1.0 (iBall 360 Meet X) | `voice.mic_device_name` |
| Speaker | 3.5mm jack (`plughw:2,0`) | `voice.speaker_device` |
| Motors | BTS7960 via ESP32 | `motor_driver.*_reversed` |
| Sonars | 4× HC-SR04 (GPIO 4/6, 16/17, 18/5, 21/7) | `ultrasonic.*` pins |

---

## 2. New Unified Architecture

### SHRESTH AI CORE — Central Supervisor Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                    SHRESTH AI CORE SUPERVISOR                   │
│  (single systemd unit: shresth-core.service)                    │
├─────────────────────────────────────────────────────────────────┤
│  ┌─────────┐  ┌─────────┐  ┌─────────┐  ┌─────────┐            │
│  │ Safety  │  │ Motor   │  │ Sensors │  │ Audio   │            │
│  │ Manager │  │ Manager │  │ Manager │  │ Manager │            │
│  └────┬────┘  └────┬────┘  └────┬────┘  └────┬────┘            │
│       │            │            │            │                  │
│  ┌────▼────────────▼────────────▼────────────▼─────────┐        │
│  │           CENTRAL HARDWARE MANAGER                    │        │
│  │  (exclusive ownership: camera, mic, speaker, esp32,   │        │
│  │   motors, gpio — one owner at a time)                 │        │
│  └───────────────────────────────────────────────────────┘        │
│                                                       │           │
│  ┌─────────┐  ┌─────────┐  ┌─────────┐  ┌─────────┐            │
│  │  Voice  │  │ Vision  │  │ Drive   │  │ Nav     │            │
│  │ Module  │  │ Module  │  │ Module  │  │ Module  │            │
│  └────┬────┘  └────┬────┘  └────┬────┘  └────┬────┘            │
│       │            │            │            │                  │
│  ┌────▼────────────▼────────────▼────────────▼─────────┐        │
│  │           ENHANCED EVENT BUS                          │        │
│  │  VOICE_COMMAND_RECEIVED • OBSTACLE_DETECTED •         │        │
│  │  MOTOR_COMMAND_REJECTED • EMERGENCY_STOP • ...        │        │
│  └───────────────────────────────────────────────────────┘        │
│                                                       │           │
│  ┌─────────┐  ┌─────────┐  ┌─────────┐  ┌─────────┐            │
│  │   AI    │  │  STT    │  │  TTS    │  │ Camera  │            │
│  │ Module  │  │ Module  │  │ Module  │  │ Module  │            │
│  └────┬────┘  └────┬────┘  └────┬────┘  └────┬────┘            │
│                                                       │           │
│  ┌─────────┐  ┌─────────┐                              │           │
│  │Diagnostics│  │ Control │                              │           │
│  │ Module   │  │ Center UI │                              │           │
│  └──────────┘  └──────────┘                              │           │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
                    ┌─────────────────┐
                    │   ESP32 Link    │
                    │ (serial /dev/esp32) │
                    └────────┬────────┘
                             │
                    ┌────────▼────────┐
                    │   ESP32 Firmware│
                    │ (BTS7960 + Sonar)│
                    └─────────────────┘
```

### Module Lifecycle States

```
DISABLED ──enable──> STOPPED ──start──> INITIALIZING ──success──> RUNNING
   ▲                    │                  │              │          │
   │                    │                  │              ├──fail──> FAILED ──retry──┐
   │                    │                  │              │          │                │
   └──────disable───────┘                  │              └──degraded─┘                │
   ▲                                       │                                             │
   └────────stop───────────────────────────┴────────stop────────────────────────────────┘
                                           STOPPING ──stopped──> STOPPED
```

---

## 3. Files Created

| File | Purpose |
|------|---------|
| `robot/app/core/module_lifecycle.py` | ModuleState enum, VALID_TRANSITIONS, is_valid_transition() |
| `robot/app/core/managed_module.py` | ManagedModule base class (do_start, do_stop, do_health_check) |
| `robot/app/core/supervisor.py` | Supervisor class - owns all module lifecycles |
| `robot/app/core/module_registry.py` | Module wrappers for all 14 modules, register_all_modules() |
| `robot/app/hardware/manager.py` | HardwareManager - exclusive resource allocation |
| `robot/app/core/event_bus.py` | Enhanced EventBus with structured Event messages |
| `robot/app/ui/control_center.py` | SystemControlCenter UI - module status & control |
| `robot/app/boot/splash.py` | BootSplash - logo display on framebuffer |
| `robot/app/boot/__init__.py` | CLI entry point for boot splash |
| `robot/app/core/__init__.py` | Updated exports |
| `robot/app/main.py` | Integrated supervisor, --core/--kiosk/--fullscreen flags |
| `robot/assets/branding/shresth_logo.png` | SHRESTH logo (copied from Windows dev machine) |
| `robot/scripts/shresth-boot-splash.sh` | Boot splash shell script |
| `robot/scripts/deploy_core.sh` | Deployment & migration script |
| `robot/systemd/shresth-core.service` | Unified systemd unit (replaces 4 services) |
| `robot/systemd/shresth-boot-splash.service` | Boot splash systemd unit |

---

## 4. Files Modified

| File | Change |
|------|--------|
| `robot/app/main.py` | Added `supervisor`, `hardware_manager`, `control_center` fields; `--core`, `--kiosk`, `--fullscreen` flags; `_init_core_supervisor()` method; supervisor health cycle in tick() |
| `robot/app/core/__init__.py` | Added exports for Supervisor, ManagedModule, ModuleState, etc. |
| `robot/app/safety/gate.py` | Added EstopRecord, per-sensor CLEAR/BLOCKED/UNKNOWN/STALE states, NackRecovery with bounded retries |
| `robot/app/safety/service.py` | Added LinkError import, NACK handling with brake-before-re-raise |
| `robot/app/safety/models.py` | Added SensorState enum, SensorReading, NackRecord |
| `robot/app/navigation/roaming.py` | New state machine (SCANNING → MOVING_FORWARD → OBSTACLE_DETECTED → EVALUATING_PATH → TURNING → RECOVERING → STOPPED), loop prevention |
| `robot/app/communication/protocol.py` | Added DiagCommand.SONAR_DIAG = 0x06 |
| `robot/app/communication/link.py` | Added SONAR_DIAG response in SimulatedEsp32 |
| `robot/app/config/models.py` | Added NACK recovery and loop prevention config fields |
| `robot/configs/robot.default.yaml` | Added NACK recovery values, mic_noise_floor_factor: 0.8 |
| `robot/esp32/firmware/robot_car/src/robot.cpp` | Per-sensor sonar fault handling, SONAR_DIAG command |
| `robot/esp32/firmware/robot_car/src/robot.h` | Added CmdDir enum |
| `robot/esp32/firmware/robot_car/config/runtime.h` | Zero calibration offsets |
| `robot/configs/hardware.yaml` | Zero sonar calibration offsets |

---

## 5. Deployment on Raspberry Pi

### Prerequisites
- Raspberry Pi 4 with Raspberry Pi OS (64-bit)
- `/dev/esp32` udev symlink configured
- `python3`, `psutil`, `pyserial`, `pydantic`, `PyYAML` installed
- `fbi` (framebuffer image viewer) for boot splash
- `plymouth` for boot splash theme

### Step-by-Step Deployment

```bash
# 1. Copy deployment script to Pi
scp robot/scripts/deploy_core.sh krptech@192.168.1.64:/home/krptech/

# 2. SSH into Pi
ssh krptech@192.168.1.64

# 3. Run deployment
cd /home/krptech
chmod +x deploy_core.sh
sudo bash deploy_core.sh remote

# 4. Reboot
sudo reboot
```

### What the Deployment Does

| Step | Action |
|------|--------|
| Copy files | Copies all new Python files, systemd units, logo, scripts to Pi |
| Install systemd | Installs `shresth-core.service` and `shresth-boot-splash.service` |
| Disable old services | Stops and disables `shresth-robot`, `shresth-vision`, `shresth-kiosk` |
| Enable new services | Enables `shresth-boot-splash` and `shresth-core` |
| Set default target | `systemctl set-default multi-user.target` (no desktop) |
| Disable display manager | Disables lightdm/gdm/sddm |
| Configure autologin | Autologin `krptech` on tty1 for boot splash |
| Install Plymouth | Copies logo to Plymouth theme, sets as default |
| Framebuffer | Adds krptech to video/input groups, sets /dev/fb0 permissions |

### Boot Sequence After Deployment

```
POWER ON
  → Linux kernel boots
  → Plymouth boot splash (SHRESTH logo, black background)
  → getty@tty1 autologin (krptech)
  → shresth-boot-splash.service (displays logo, waits for UI)
  → shresth-core.service (starts Supervisor, initializes modules)
  → SHRESTH AI HOME UI (fullscreen kiosk)
  → Normal desktop NEVER appears
```

---

## 6. Rollback Instructions

```bash
# On the Pi:
sudo systemctl disable shresth-core.service
sudo systemctl disable shresth-boot-splash.service
sudo systemctl stop shresth-core.service
sudo systemctl stop shresth-boot-splash.service

# Re-enable old services
sudo systemctl enable shresth-robot.service
sudo systemctl enable shresth-kiosk.service
sudo systemctl start shresth-robot.service
sudo systemctl start shresth-kiosk.service

# Restore default target (desktop)
sudo systemctl set-default graphical.target

# Reboot
sudo reboot
```

---

## 7. Module Control via System Control Center

The System Control Center UI provides per-module:

| Control | Action |
|---------|--------|
| Enable/Disable | Starts/stops the module via Supervisor |
| Status | DISABLED / STOPPED / INITIALIZING / RUNNING / DEGRADED / FAILED / STOPPING |
| Health | Healthy/unhealthy with CPU/memory metrics |
| Error Info | Last error message and error count |
| Restart Info | Last restart timestamp and restart count |
| Dependencies | List of modules this module depends on |
| Hardware Resources | List of hardware resources allocated to this module |

Configuration persists across reboots in `state/module_states.json`.

---

## 8. Safety Verification

All existing safety mechanisms are preserved:

| Safety Rule | Status |
|-------------|--------|
| Pi SafetyGate is final software authority | ✅ Preserved |
| ESP32 is final hardware authority | ✅ Preserved |
| E-stop overrides all modules | ✅ Preserved |
| UNKNOWN sensor state never becomes CLEAR | ✅ Implemented |
| NACK bounded recovery (max 3 retries) | ✅ Implemented |
| No blind retry of rejected commands | ✅ Implemented |
| Motor commands through SafetyGate only | ✅ Preserved |
| Test results: 86/86 safety tests pass | ✅ Verified |

---

## 9. Test Results

| Test File | Result |
|-----------|--------|
| test_safety_gate.py | 26 passed |
| test_motor_service_integration.py | 19 passed |
| test_controllers.py | 20 passed |
| test_estop_recovery.py | 21 passed |
| **Total** | **86 passed, 0 failed** |

---

## 10. Exact Commands to Deploy

```bash
# From development machine:
scp robot/scripts/deploy_core.sh krptech@192.168.1.64:/home/krptech/
ssh krptech@192.168.1.64 'chmod +x deploy_core.sh && sudo bash deploy_core.sh remote'
sudo reboot

# Verify after reboot:
ssh krptech@192.168.1.64 'systemctl status shresth-core'
ssh krptech@192.168.1.64 'journalctl -u shresth-core -n 50 --no-pager'
```

---

## 11. Remaining Items (Optional Enhancements)

| Item | Status |
|------|--------|
| Plymouth boot splash theme | Created (scripts installed via deploy) |
| Fullscreen kiosk UI integration | Framework created (control_center.py) |
| Per-module CPU/memory monitoring | Framework created (uses psutil) |
| Crash recovery with backoff | Implemented in Supervisor |
| Persistent diagnostic history | Via RobotStateStore |
| Module enable/disable persistence | Via state/module_states.json |
