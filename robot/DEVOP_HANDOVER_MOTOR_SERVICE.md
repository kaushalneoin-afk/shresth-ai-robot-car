# SHRESTH AI - Robot Motor Service & Modes Handover Document

**Project**: SHRESTH AI Raspberry Pi Robot  
**Version**: v2.4.1  
**Date**: 2026-11-23  
**Status**: Voice pipeline fixed; deployment pipeline created; SSH access to Pi pending  

---

## 1. PI ACCESS & DEPLOYMENT

### Connection Details
| Item | Value |
|------|-------|
| Host | `192.168.1.64` (IP is volatile) |
| User | `krptech` |
| Password | `dart` |
| Sudo | Passwordless (`sudo -n`) |
| SSH Key | `~/.ssh/id_ed25519` NOT yet authorized on Pi |

### Project Paths (Pi)
```
/home/krptech/piebot/{app,configs,scripts,esp32,systemd,deploy,tests,state,models}
Home: /home/krptech/piebot/release_v241/robot
Venv: /home/krptech/piebot/venv/bin/python
Backup: /home/krptech/piebot/_backup_pre_deploy/whole_source_tree_before.tar.gz
State:  /home/krptech/piebot/state/robot_state.json
Logs:   /home/krptech/piebot/logs/robot.log
```

### Deployment Pipeline
Local PowerShell controller: `robot/scripts/devops/Deploy-Shresth.ps1`

Commands:
```powershell
pwsh .\robot\scripts\devops\Deploy-Shresth.ps1 -Action status      # Check Pi service
pwsh .\robot\scripts\devops\Deploy-Shresth.ps1 -Action backup      # Backup Pi config
pwsh .\robot\scripts\devops\Deploy-Shresth.ps1 -Action deploy      # Upload files
pwsh .\robot\scripts\devops\Deploy-Shresth.ps1 -Action voice       # Test voice commands
pwsh .\robot\scripts\devops\Deploy-Shresth.ps1 -Action restart     # Restart service
pwsh .\robot\scripts\devops\Deploy-Shresth.ps1 -Action logs        # Check logs
pwsh .\robot\scripts\devops\Deploy-Shresth.ps1 -Action full        # All steps
```

**SSH Issue**: Your SSH key (`id_ed25519`) is NOT authorized on Pi. Add it:
```bash
mkdir -p ~/.ssh
echo "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIM29JNJ4lM2SFOQ6qzuZeKmKwF0hhk8QxEzaP31oVIfu movershub-deploy" >> ~/.ssh/authorized_keys
chmod 700 ~/.ssh
chmod 600 ~/.ssh/authorized_keys
```

---

## 2. SAFETY ARCHITECTURE (ABSOLUTE - DO NOT MODIFY)

### Motor Command Chain (Mandatory)
```
AI agent → Mission Planner → Deterministic Controller → SafetyGate → Protocol → ESP32 → BTS7960
```

Every motor command **must** pass through `app.safety.gate.SafetyGate` and be encoded by `app.communication.protocol`. No `raw_write` path to motors exists.

### Emergency Stop
- **Highest priority everywhere** in the chain
- E-stop overrides ALL movement commands
- **No movement resumption after E-stop/recovery**
- E-stop clear requires explicit operator action

### Watchdogs (Never Disable)
- **ESP32 watchdog**: Stops motors if heartbeat not received within `esp32.watchdog.heartbeat_timeout_s`
- **Pi-side watchdog**: E-stops if heartbeat/ACK is lost
- Both must remain enabled

### Sensor Safety Rule
> Never-valid / stale / invalid sensors never authorize movement

---

## 3. COMMAND ARBITER SYSTEM

### CommandPriority (IntEnum)
```
EMERGENCY_STOP = 9   # Highest
HIGH = 5
MEDIUM = 3
LOW = 1
LOWEST = 0
```

### Lease Mechanism
- Each movement command acquires a lease
- Lease is refreshed while movement is active
- Lease released on hold end or E-stop
- Source/priority and expiration tracked per command

### CommandArbiter Location
`robot/app/core/command_arbiter.py`
Created in `RobotRuntime.__post_init__` for **all modes** and injected into `MotorController`.

**Bug Fixed**: Line 187 `request.request.command_id` → `request.command_id` (NameError fix)

### Safety Gate Location
`robot/app/safety/gate.py`
- Vetoes unsafe commands
- Blocks UNKNOWN or stale telemetry
- Enforces emergency-stop state
- Handles NACK recovery

---

## 4. MOTOR SERVICE

### Controllers Location
`robot/app/controllers/simulated.py`

Two controllers share production movement path:
- `SimMotorController` (simulation mode)
- `RealMotorController` (hardware mode)

### Movement Command Flow
```
CommandArbiter.arbitrate(request) → 
  SafetyGate.verify() → 
    MotorService.execute() → 
      Esp32LinkClient.send_frame() → 
        ESP32 firmware
```

### Expiration & Cancellation
- Commands carry expiration timestamps
- Expired commands are cancelled
- Lease held while movement active
- Cancellation releases lease immediately

---

## 5. OPERATION MODES

### Mode Resolution (`ROBOT_MODE=auto`)
- `hardware-test`: When `/dev/esp32` exists (real hardware)
- `vision-only`: When `/dev/esp32` does NOT exist
- Never a runtime mode; resolved once at startup

### Mode Behaviors

| Mode | Motor Access | Voice | Camera | Purpose |
|------|-------------|-------|--------|---------|
| `hardware-test` | Full (through SafetyGate) | Full | Full | Real robot testing |
| `vision-only` | None (drive-faulted) | Full | Full | Vision/AI only |
| `dev` / `simulation` | Simulated | Full | Simulated | Development |
| `startup` | Stationary | None | None | Boot diagnostics |

### Startup Rules
- Robot stationary at startup
- **No automatic roaming**
- **No movement without explicit authorized command**
- `roaming.enabled: true` in config (but requires explicit command to activate)

---

## 6. VOICE SYSTEM

### Voice Service Architecture
**File**: `robot/app/voice/service.py`
- **Two threads**: Listener thread + Reply loop thread
- **Always listening**: `listen_once()` with 0.3s timeout cycles continuously
- **Interrupt support**: Operator can speak during TTS playback; playback stops immediately

### Voice Command Parser (`app/voice/__init__.py`)

#### MOVE_KEYWORDS
```python
MOVE_KEYWORDS = {
    "move forward", "go forward", "forward",
    "move backward", "go backward", "backward", "back",
    "reverse",           # FIXED: Added
    "turn left", "left",
    "turn right", "right",
    "rotate left", "rotate right",
    "spin", "move", "drive",
}
```

**Fix Applied**: `"reverse"` added to set; parser checks `"back" in norm or "reverse" in norm`

### Verified Voice Commands
```
shresth forward  -> move
shresth reverse  -> move   (FIXED)
shersth turn left -> move
shersth turn right -> move
shersth stop     -> stop
shersth drive    -> move
```

### Hindi Priority
- Hindi fallback allowed but must not mask mic/STT/TTS/audio failures
- Hindi priority over English for answers
- `CONFIRM_ANSWERS` includes both English and Hindi confirm/deny words

### TTS
- Fallback: `espeak-ng hi+m1` (not Sarvam Bulbul)
- SARVAM_API_KEY belongs in systemd drop-in, never in source

---

## 7. SONAR SAFETY SYSTEM

### ESP32 Firmware (Location: `robot/esp32/firmware/robot_car/src/`)

#### Key Changes
1. `sonar_fault_ = any_unproven` — Real liveness check (not suppressed)
2. `obstacle_stop_` removed from `held` — Escape directions remain possible
3. `driver_.brakeAll()` called directly in `applySafety()`
4. Added `SonarManager::stale()` (500 ms timeout)
5. Added `last_good_ms_` per sensor (updated on valid echo)

#### Direction-Aware Sensor Dependencies

| Direction | Required Sensors |
|-----------|-----------------|
| Forward | FL + FC + FR |
| Reverse | Rear |
| Turn-Left | FR |
| Turn-Right | FL |

#### Safety Margins
| Layer | Clearance |
|-------|-----------|
| Pi config (`front_clearance_cm`) | 25 cm |
| ESP32 (`FW_OBSTACLE_STOP_CM`) | 15 cm |

#### Obstacle Response
- Immediate braking on obstacle detection
- Watchdog and E-stop are independent systems
- Stale sensors (>500ms) never authorize movement

---

## 8. ESP32 FIRMWARE

### Source Location
`robot/esp32/firmware/robot_car/`

### Key Source Files
| File | Purpose |
|------|---------|
| `src/robot.cpp` | Main robot logic, `applySafety()`, `handleFrame()` |
| `src/sonar.h` | `stale()` method, `SONAR_STALE_MAX_AGE_MS=500` |
| `src/sonar.cpp` | Per-sensor `last_good_ms_` update on valid echo |
| `src/motor.cpp` | Motor frame handling |
| `config/runtime.h` | Runtime configuration |
| `config/wiring.h` | Wiring pin definitions |

### Build Command
```bash
cd /home/krptech/piebot/esp32/firmware/robot_car
PATH=$HOME/bin:$PATH arduino-cli compile --fqbn "esp32:esp32:esp32s3:CDCOnBoot=cdc" robot_car.ino
```
Expected output: ~319,061 B flash / 22,928 B RAM

**Flash Procedure (ONLY with explicit authorization)**:
```bash
sudo -n systemctl stop shresth-robot
sleep 24  # ESP32 re-enumerates
esptool --chip esp32s3 --port /dev/ttyACM0 --baud 460800 write_flash 0x10000 robot_car.ino.bin
venv/bin/python scripts/esp32_diag.py
sudo -n systemctl start shresth-robot
```

### ESP32 Device
- `/dev/ttyACM0` (via udev symlink `/dev/esp32`)
- Fresh boot flags: `0x8a` (POWERED_ON + WATCHDOG_STOP + SONAR_FAULT)

---

## 9. SYSTEM SERVICES

### Service Units (`robot/systemd/`)

| Service | File | Purpose |
|---------|------|---------|
| `shresth-robot.service` | `robot/systemd/shresth-robot.service` | Main robot brain (one unit) |
| `shresth-kiosk.service` | `robot/systemd/shresth-kiosk.service` | Separate UI/kiosk (read-only observer) |
| `shresth-vision.service` | `robot/systemd/shresth-vision.service` | Vision-only fallback (disabled) |

### service Unit Configuration
```ini
[Unit]
Description=SHRESTH AI Robot Service
After=network-online.target sound.target shresth-boot.service
Requires=shresth-boot.service

[Service]
Type=simple
User=krptech
WorkingDirectory=/home/krptech/piebot
Environment=PYTHONPATH=/home/krptech/piebot
Environment=ROBOT_MODE=auto
Environment=PIEBOT_UART_PORT=/dev/esp32
Environment=XDG_RUNTIME_DIR=/run/user/1000
Environment=PIEBOT_LLM_ENABLED=true
ExecStart=/usr/bin/python3 -m app.main
Restart=on-failure
RestartSec=5
```

### Drop-in Configs (`robot/deploy/systemd/shresth-robot.service.d/`)
| File | Purpose |
|------|---------|
| `50-ai-oom-guard.conf` | OOM score adjust (robot never OOM victim) |
| `60-uart-symlink.conf` | UART port pinning to `/dev/esp32` |

### Udev Rules (`robot/deploy/udev/`)
- `99-shresth-esp32.rules` — Creates `/dev/esp32` symlink for Espressif VID:PID (303a:1001)

### Journald Config (`robot/deploy/journald/`)
- `60-piebot-persistent-journal.conf` — Persistent journal, max 512MB

---

## 10. UI / KIOSK STATUS

### Status Board (`app/ui/status.py`)
- Served over Unix socket: `/run/user/1000/shresth-status.sock`
- `voice_activity` field: `"listening"`, `"speaking"`, `"idle"`
- `face_state` derived from `voice_activity`:
  - `"listening"` → face shows listening state
  - `"speaking"` → face shows speaking state
  - `"idle"` → face idle

### Face Colors (`app/ui/kiosk.py`)
```
listening: (120, 255, 200)   # Green
thinking:  (200, 160, 255)   # Purple
speaking:  (255, 220, 120)   # Orange
idle:      (120, 200, 255)   # Blue
```

### Greeting Lines (`app/ui/kiosk.py`)
```
listening: ("Listening", "Waiting for a question")
thinking:  ("Thinking", "Working on your request")
speaking:  ("Speaking", "Answering now")
idle:      ("Hello!", "How can I help you today?")
error:     ("Stopped", "E-stop or fault active")
```

---

## 11. CONFIGURATION

### robot.default.yaml Key Settings
```yaml
llm:
  enabled: false
voice:
  # Configurable timeouts, mic settings
start_kick_enabled: false
roaming:
  enabled: true   # Requires explicit command to activate
motor:
  front_clearance_cm: 25
```

### hardware.yaml
- All pin numbers, ports, and tunables
- Never scatter magic GPIO numbers in source

### Preserve on Deployment
- Live `/home/krptech/piebot/configs/robot.default.yaml` (on-device edits)
- Live `/home/krptech/piebot/configs/hardware.yaml`
- Secrets: `/home/krptech/piebot/secrets/sarvam.env` (mode 0600)
- State: `/home/krptech/piebot/state/`
- Models: `/home/krptech/piebot/models/`
- Person data: `/home/krptech/piebot/person_live/`

---

## 12. TESTS

### Core Test Files (`robot/tests/`)
| Test | Purpose |
|------|---------|
| `test_deploy_units.py` | Unit deployment structure validation (10 tests, PASSING) |
| `test_runtime.py` | Runtime command dispatch, move hold, drive watch |
| `test_safety_gate.py` | Safety gate behavior |
| `test_estop_recovery.py` | E-stop recovery behavior |
| `test_motor_service_integration.py` | Motor service integration |
| `test_controllers.py` | Controller behavior |
| `test_ui_status.py` | UI status rendering |
| `test_ui_preflight.py` | Pre-flight checks |
| `test_voice_hardware.py` | Voice hardware tests |
| `test_script_motor_hygiene.py` | Motor diagnostic script hygiene |

### Test Results
- **Windows core suite**: 444 passed
- **Deploy units**: 10 passed
- **Voice parse**: All 6 commands verified locally

---

## 13. BUGS & KNOWN ISSUES

### Open Hardware Defect #176
ESP32 accepts motor frames with 0 NACKs but wheels do not turn.
**Hypotheses**:
1. 74AHC244 VCC rail unpowered
2. R_EN↔L_EN not bridged
3. 3.3 V logic not present at module header

**Action**: Do not alter hardware without operator authorization.

### SSH Rate Limiting
Windows SSH connections to Pi are rate-limited after rapid attempts.
**Mitigation**: One connection per ~30 seconds; reuse a single paramiko session.

### Stale SHA256SUMS
Regenerated after voice fix. Must re-verify on Pi:
```bash
cd /home/krptech/piebot/release_v241/robot
sha256sum -c SHA256SUMS
```

---

## 14. FILES CHANGED IN THIS SESSION

| File | Change |
|------|--------|
| `robot/app/voice/__init__.py` | Added "reverse" to MOVE_KEYWORDS; fixed direction check |
| `release_shresth_ai_v2.4.1/robot/app/voice/__init__.py` | Same fix applied |
| `release_shresth_ai_v2.4.1/SHA256SUMS` | Regenerated checksums |
| `robot/scripts/devops/Deploy-Shresth.ps1` | New deployment controller |
| `robot/scripts/devops/README.md` | Pipeline documentation |
| `robot/scripts/devops/DEPLOYMENT_NOTES.md` | Fix documentation |
| `robot/scripts/devops/Invoke-Pi.ps1` | SSH helper |
| `robot/scripts/devops/Get-PiState.ps1` | Pi state probe |
| `robot/scripts/devops/Install-Syncthing.ps1` | Syncthing installer |
| `robot/scripts/devops/Configure-Syncthing.ps1` | Pi Syncthing config |

### Temp Files Removed
All temporary test scripts deleted:
`test_*.py`, `verify_*.py`, `deploy*.py`, `fix_*.py`, `check_*.py`, `patch_*.py`, etc.

---

## 15. NEXT STEPS FOR NEXT AGENT

1. **Restore SSH access** to Pi (add authorized key or wait for rate limit reset)
2. **Backup current Pi state** before deploying
3. **Deploy fixed voice module** (`app/voice/__init__.py`)
4. **Restart service**: `shresth-robot.service`
5. **Verify voice commands** including "shresth reverse"
6. **Verify UI shows "Listening"** not "Stopped"
7. **Run Pi test suite**: `pytest tests/test_deploy_units.py tests/test_runtime.py`
8. **Physical motor test** (operator authorized, wheels lifted)
9. **Build ESP32 firmware** (do NOT flash without explicit authorization)
10. **Vision testing** after voice is complete

---

**⚠️ SAFETY REMINDER**: Never present AI/model failures as hardware status. The watchdog must fire on any ambiguity. Never disable either watchdog. Motor outputs remain in safe stopped state until explicit authorized command.
