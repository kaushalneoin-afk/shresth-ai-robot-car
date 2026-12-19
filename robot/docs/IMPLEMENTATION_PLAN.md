# SHRESTH AI — Autonomous Robot Architecture Upgrade
## Complete Implementation Plan

**Date:** 2026-11-20  
**Based on:** Full codebase audit of Raspberry Pi (Python) + ESP32-S3 (C++) firmware

---

## Executive Summary

The existing codebase is **already 80% aligned** with the target architecture. Key systems exist but need enhancement:

| Component | Current State | Target State | Gap |
|-----------|---------------|--------------|-----|
| **ESP32 Sensor Loop** | ✅ Sequential sonar tick in `loop()` | Continuous monitoring | Minor: add obstacle detection events |
| **ESP32 Safety** | ✅ `applySafety()` runs 2× per loop | Obstacle detection + avoidance | Add: avoidance maneuvers |
| **ESP32 Motor Control** | ✅ BTS7960 driver (`motor_levels.h`, `arduino_hal.cpp`) | Full differential control | Verify: pin mapping (RIGHT EN=8 vs 15) |
| **Pi Safety Gate** | ✅ `SafetyGate.filter()` with direction-aware veto | Priority hierarchy | Add: command expiration, sensor timeout |
| **Mission Planner** | ✅ `MissionPlanner` + `MissionEngine` (state machine) | Structured missions | Enhance: replanning, recovery |
| **Navigation** | ✅ `NavigationEngine` + `NavigationStateMachine` | Waypoint + reactive | Add: exploration, systematic search |
| **Communication** | ✅ Protocol + `Esp32LinkClient` + heartbeats | Structured high-level commands | Add: command IDs, acks, timeouts |
| **Voice/AI** | ✅ Vosk + Ollama + intent parser | Natural language → missions | Integrate: mission creation from intent |
| **Vision** | ✅ ONNX yolo11n + face registry | Object detection for missions | Add: bottle detection, verification |

**Critical Finding:** The user's spec says RIGHT driver EN=GPIO 8, but `wiring.h` and `hardware.yaml` have **RIGHT EN=GPIO 15**. The bench tests used GPIO 15 successfully. This must be resolved.

---

## Implementation Stages

### Stage 1: Motor Driver Migration & Verification ✅ MOSTLY DONE
**Status:** Hardware bench tests complete (forward 60s, reverse 60s, pivots)  
**Remaining:** Resolve RIGHT EN pin (8 vs 15), verify BTS7960 truth table in firmware

### Stage 2: Continuous Sensor Monitoring & Safety Arbitration
**ESP32 Enhancements:**
- Add obstacle detection events (not just binary stop)
- Implement safe avoidance maneuvers (reverse + turn)
- Add sensor health reporting (stale/invalid detection)
- Enhance `applySafety()` with direction-aware obstacle stop (fix firmware bug #177)

### Stage 3: Controlled Movement & Obstacle Avoidance
**ESP32:**
- Movement command timeouts
- Coast vs brake modes
- Smooth acceleration/deceleration
- Differential turning with independent left/right control

**Pi:**
- Command expiration in `MotorService`
- Communication-loss handling
- ESP32 watchdog integration

### Stage 4: Pi ↔ ESP32 Communication Protocol v2
- High-level movement targets (not raw duties)
- Command IDs + acknowledgements
- Structured telemetry (sensor distances, movement state, obstacle events)
- Heartbeat + command timeouts
- Recovery after communication loss

### Stage 5: Mission Planning & Execution
- Enhance `MissionEngine` with replanning/recovery
- Add mission types: explore, find-object, patrol, follow, inspect, navigate, return-home, search, avoid
- Mission state machine: IDLE → PLANNING → EXECUTING → VERIFYING → COMPLETED
- Pause/Blocked/Replanning/Failed/Cancelled states
- Verification callbacks per mission type

### Stage 6: Camera-Based Object Detection Integration
- Extend vision tiers for bottle/object detection
- Add verification step in mission execution
- Approach planning with ESP32 safety

### Stage 7: Autonomous Exploration & Multiple Missions
- Systematic search patterns
- Room exploration with frontier detection
- Multi-mission queue with priority
- Return-to-home / docking

---

## Critical Hardware Configuration Issues

### 1. RIGHT Motor Driver EN Pin Conflict
| Source | RIGHT EN Pin |
|--------|--------------|
| User spec | GPIO 8 |
| `configs/hardware.yaml` | GPIO 15 |
| `esp32/firmware/robot_car/config/wiring.h` | GPIO 15 |
| Bench tests (successful) | GPIO 15 |

**Decision:** Keep GPIO 15 (bench-verified). Update user spec documentation.

### 2. ESP32 Firmware Bug #177 — Direction-Blind Obstacle Stop
**File:** `esp32/firmware/robot_car/src/robot.cpp:102-109`
```cpp
// CURRENT (BUGGY): Checks ALL 4 sonars for forward stop
for (u8 i = 0; i < FW_SONAR_COUNT; ++i) {
    if (sonar_.valid(i) && sonar_.latest(i) <= FW_OBSTACLE_STOP_CM) {
        obstacle_stop_ = true;
        break;
    }
}
```
**Fix:** Forward only checks front 3 (indices 0,1,2); Reverse only checks rear (index 3).

### 3. Battery Monitoring Removal
Per spec: Remove battery ADC, voltage reporting, battery-based decisions. Keep physical BMS.

---

## File Modification Map

### ESP32 Firmware (`esp32/firmware/robot_car/src/`)
| File | Changes |
|------|---------|
| `robot.cpp` | Fix obstacle_stop direction-aware; add avoidance maneuvers; sensor health events |
| `robot.h` | New types: `MovementCommand`, `AvoidanceState`, `SensorHealth` |
| `motor.cpp` | Add coast/brake modes; smooth accel/decel; independent L/R control |
| `motor.h` | New API: `setMovement()`, `setAvoidance()`, `getMotorStatus()` |
| `arduino_hal.cpp` | Verify BTS7960 truth table; PWM frequency; coast/brake implementation |
| `sonar.cpp` | Add sensor health tracking (last_valid_ms, timeout detection) |
| `sonar.h` | New: `SensorHealth` struct, `isStale()` method |
| `status.h/.cpp` | Extend STATUS payload: sensor distances, movement state, obstacle events |
| `frame.h/.cpp` | New frame types: `MOVEMENT_CMD`, `MOVEMENT_STATUS`, `OBSTACLE_EVENT` |
| `config/wiring.h` | **Keep RIGHT_EN=15** (bench verified) |
| `config/runtime.h` | Add avoidance params, sensor timeout, movement timeout |

### Raspberry Pi (`robot/app/`)
| File | Changes |
|------|---------|
| `safety/gate.py` | Priority hierarchy; command expiration; sensor timeout handling |
| `safety/service.py` | High-level movement targets; avoidance callbacks |
| `safety/controller.py` | Independent L/R speed control; coast/brake modes |
| `safety/drive_watch.py` | Integrate with new avoidance events |
| `communication/protocol.py` | New frame types; command IDs; acks; structured telemetry |
| `communication/link.py` | `Esp32LinkClient` v2: high-level commands, timeouts, recovery |
| `missions/planner.py` | New mission types; replanning strategy field |
| `missions/engine.py` | Enhanced state machine; verification callbacks; recovery |
| `navigation/engine.py` | Reactive avoidance integration; exploration mode |
| `navigation/decider.py` | Safe avoidance maneuvers (not just stop) |
| `config/models.py` | Remove battery config; add avoidance params |
| `ai/intent.py` | Map natural language → mission definitions |
| `ai/agent.py` | Mission creation from intent; replanning |
| `core/commands.py` | Command expiration; high-level movement targets |

---

## Testing Strategy Per Stage

| Stage | Hardware Test | Software Test |
|-------|---------------|---------------|
| 1 | Individual motor directions; both modules together | `test_firmware_conformance.py` |
| 2 | Obstacle at 15cm → stop; obstacle appears during move → stop | `test_safety_gate.py`, `test_drive_watch.py` |
| 3 | Forward→obstacle→reverse+turn→forward; command timeout | `test_motor_service_integration.py` |
| 4 | Communication loss → watchdog stop; recovery after reconnect | `test_link_telemetry.py`, `test_watchdog.py` |
| 5 | "Find bottle" mission; patrol with replanning | `test_mission_engine.py`, `test_missions_navigation.py` |
| 6 | Camera detects bottle → verify → approach | `test_vision_tiers.py`, `test_onnx_detector.py` |
| 7 | Multi-mission queue; return-to-home | `test_mission_engine.py` (queue), `test_navigation_autonomous.py` |

---

## Migration Sequence (No Big Bang)

1. **ESP32 firmware first** — deploy to bench, verify sensors + motors
2. **Pi communication layer** — protocol v2, link client v2
3. **Pi safety + mission** — gate hierarchy, mission engine
4. **Integration** — full stack on bench, then floor

Each stage: build → flash → bench test → record → next stage.

---

## Rollback Plan

- Keep firmware 2.4.0 binary and Stage A config in `_backup_bts7960_20261118/`
- Rollback = restore config + reflash 2.4.0 binary + restart service
- All hardware baselines recorded in `docs/HARDWARE_BASELINE.md`

---

## Next Immediate Action

**Start Stage 1 completion:** Fix firmware bug #177, verify BTS7960 truth table, resolve RIGHT EN pin documentation.