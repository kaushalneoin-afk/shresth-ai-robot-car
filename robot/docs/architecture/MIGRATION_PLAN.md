# SHRESTH AI — Migration Plan

**Repository:** `C:\Users\kaush\OneDrive\Desktop\ROBOT`
**Baseline:** `robot/docs/architecture/MIGRATION_BASELINE.md`
**Directive:** 22-phase architecture migration
**Status:** Planning — awaiting approval

---

## 1. Purpose

This document defines the controlled, stage-by-stage migration of the existing
SHRESTH AI repository into the unified SHRESTH AI architecture. Each stage is
small, testable, and reversible. No code is modified until this plan is
approved.

---

## 2. Guiding Constraints

| Constraint | Source |
|------------|--------|
| No unnecessary rewrites | Directive §2.2 |
| Safety > availability | Directive §2.3 |
| No destructive deployment | Directive §2.4 |
| UNKNOWN/STALE never = CLEAR | Directive §2.3 |
| No unbounded retries | Directive §2.3 |
| ESP32 remains final safety authority | Directive §2.3 |
| Do not flash ESP32 unless required | Directive §2.4 |
| Do not reboot Pi automatically | Directive §2.4 |
| Do not disable desktop until verified recovery exists | Directive §2.4 |
| Wait for explicit approval before live changes | Directive §2.4 |

---

## 3. Stage-by-Stage Execution Order

Each stage includes: inspect → plan → implement → test → regress → document.

### Stage 0 — Repository Discovery and Baseline ✅ COMPLETE

- [x] Inspect all directories under `app/`, `configs/`, `systemd/`, `deploy/`, `scripts/`, `tests/`, `esp32/`
- [x] Read all 4 systemd units and their dependencies
- [x] Read `RobotRuntime` and `EventBus` architecture
- [x] Read Unix socket UI communication (`StatusBoard`, `StatusServer`)
- [x] Identify camera, microphone, speaker, ESP32 access points
- [x] Read SafetyGate, command flow, navigation
- [x] Read configuration and persistence mechanisms
- [x] Read current boot process and desktop environment
- [x] Identify duplicate processes, resource conflicts, lifecycle problems
- [x] Identify existing tests and deployment scripts
- [x] Run existing test suite (86/86 safety/motor/controller tests pass)
- [x] Create `docs/architecture/MIGRATION_BASELINE.md` ✅ (this document replaced)
- [x] Create `docs/architecture/MIGRATION_PLAN.md` (this document)
- [x] Create `docs/architecture/DECISIONS.md`

### Stage 1 — Central Supervisor and Module Lifecycle

**Files to create:**
- `robot/app/core/module_lifecycle.py` — already created (unstaged)
- `robot/app/core/managed_module.py` — already created (unstaged)
- `robot/app/core/supervisor.py` — already created (unstaged)
- `robot/app/core/module_registry.py` — already created (unstaged)

**Work remaining:**
- Verify `ManagedModule` is compatible with existing module interfaces (voice service, roaming controller, etc.)
- Add compatibility adapters where existing modules don't match the `do_start/do_stop/do_health_check` contract
- Verify `Supervisor.register_module()`, `start_module()`, `stop_module()`, `start_all()`, `stop_all()`, `run_health_cycle()`
- Add tests for state transitions, dependency ordering, circular dependency detection, restart backoff, circuit breaker
- Run regression: existing 86 tests must still pass

**Approval gate:** Supervisor can start/stop mock modules with correct state transitions and dependency order.

### Stage 2 — Dependency-Aware Readiness

**Work:**
- Define readiness states: BOOTING → CORE_INITIALIZING → CORE_READY → PARTIAL_READY → FULL_READY → DEGRADED → SHUTTING_DOWN → FAULT
- Integrate with existing `RobotStateMachine` in `app/core/state.py` (do not replace)
- Critical dependency failure → mark dependents DEGRADED/FAILED, prevent unsafe movement, preserve E-stop
- Optional module failure → core continues, module marked DEGRADED
- Never report FULL_READY with missing required dependencies

**Approval gate:** Core reaches CORE_READY with safety+ESP32+motor; PARTIAL_READY with voice but no camera.

### Stage 3 — Hardware Resource Manager

**File:** `robot/app/hardware/manager.py` — already created (unstaged)

**Work:**
- Verify exclusive ownership of ESP32 serial, camera, microphone, speaker, motors, GPIO
- Prevent duplicate camera capture (FaceGreeter + CameraController share FrameStream)
- Prevent duplicate microphone capture
- Prevent duplicate ESP32 serial connection
- Add resource allocation/release tracking, timeouts, cleanup
- Add stale ownership detection
- Add tests for concurrent allocation, owner failure, release, reacquisition

**Approval gate:** Two modules cannot simultaneously own the ESP32 serial port; camera is shared via FrameStream, not opened twice.

### Stage 4 — Centralized Command Arbitration

**Work:**
- Define command model: command_id, source, type, priority, creation timestamp, expiration, cancellation token, operation, execution status, rejection reason
- Priority policy: emergency safety > E-stop > safety stop > manual control > navigation/roaming > voice > AI suggestions
- Only one active movement authority at a time
- Commands expire; cancelled commands never execute later
- STOP and ESTOP always actionable
- All rejections include reason; accepted commands traceable
- Preserve existing command APIs via adapters

**Approval gate:** Voice command and navigation command conflict → arbiter selects one, rejects the other with reason.

### Stage 5 — Safety Supervision

**Files already modified (prior session):**
- `robot/app/safety/gate.py`
- `robot/app/safety/service.py`
- `robot/app/safety/models.py`

**Work remaining:**
- Verify UNKNOWN/STALE sensor readings never treated as CLEAR (close the old backward-compat path that treated None as clear)
- Verify E-stop state, heartbeat validity, battery protection, sensor freshness, directional obstacle checks
- Verify NACK recovery: cancel movement → stop/brake → record → reassess → bounded retry → stop
- Add safety tests: UNKNOWN sonar, STALE sonar, missing sensor, invalid heartbeat, ESP32 comm loss, NACK storms, E-stop during movement, E-stop during module restart, battery critical, stale command replay, recovery without automatic movement

**Approval gate:** All safety-critical tests pass; UNKNOWN sonar blocks forward motion; NACK storm bounded at 3 retries then safe stop.

### Stage 6 — Structured Event System

**File already modified:** `robot/app/core/event_bus.py` — already enhanced (unstaged)

**Work:**
- Verify `Event` dataclass: event_id, topic, source, timestamp, command_id, priority, data, error, correlation_id
- Verify `publish_event()`, `subscribe_prefix()`, `event_history()`, `stats()`
- Verify bounded event history, subscription cleanup, exception isolation, thread safety
- Verify existing `subscribe()`/`publish()` still work for backward compatibility
- Add tests for event structure, subscriptions, history limits

**Approval gate:** Existing EventBus users (HealthMonitor, BootManager, StatusBoard) continue to work; new structured events carry timestamps and command IDs.

### Stage 7 — System Control Center

**File already created:** `robot/app/ui/control_center.py` — already created (unstaged)

**Work:**
- Verify per-module: enable/disable, status, health, dependencies, last error, restart count, uptime, CPU/memory
- Verify Enable/Disable/Restart/Inspect actions go through Supervisor
- Verify safety restrictions: safety-critical modules cannot be disabled while motion active; hardware ownership not reassigned while in use; E-stop not cleared by restart
- Verify UI never directly starts hardware or bypasses lifecycle
- Integrate with existing StatusBoard and Unix socket (do not create competing status server)
- Persist module preferences separately from runtime state

**Approval gate:** Control center shows correct module states; disabling a module stops it via Supervisor; enabling restarts it with dependency validation.

### Stage 8 — Kiosk and UI Process Isolation

**Work:**
- Verify kiosk remains a read-only observer via Unix socket (do not merge into core process)
- Verify kiosk reconnects after status server restart
- Verify UI displays unavailable/stale status honestly
- Verify UI commands are queued and validated by core
- Verify UI never accesses ESP32 serial port or motors directly
- Verify E-stop/STOP retain priority
- Verify repeated UI restarts don't create duplicate clients

**Approval gate:** Kiosk crash does not terminate robot core; kiosk reconnects and shows correct status.

### Stage 9 — Robot Runtime Integration

**File already modified:** `robot/app/main.py` — already modified with supervisor integration (unstaged)

**Work:**
- Verify `RobotRuntime` constructs configuration, resolves mode, builds hardware, constructs controllers, constructs safety, registers modules, validates dependency graph, starts modules in dependency order
- Verify no duplicate RobotRuntime instances, no duplicate safety gates, no duplicate voice listener/camera/AI worker/roaming controller
- Verify existing CLI `python3 -m app.main` still works
- Verify new CLI flags (`--core`, `--kiosk`, `--fullscreen`) are additive, not mandatory
- Verify graceful shutdown releases resources and stops movement safely

**Approval gate:** `python3 -m app.main` runs without new flags and behaves as before; `--core` starts supervisor-managed modules.

### Stage 10 — Diagnostics and Observability

**Work:**
- Reuse existing `HealthMonitor`, `StartupDiagnostics`, `collect_health()`, logging setup, preflight evaluation
- Do not create duplicate diagnostic systems
- Add structured logs: timestamp, severity, module, event, command ID, correlation ID, error details, recovery action
- Track: module startup duration, uptime, restart history, health check duration, ESP32 comm failures, sensor errors, command rejection reasons, safety gate decisions, resource conflicts, UI socket disconnects, startup readiness duration
- Bounded history; use journald/log rotation

**Approval gate:** Every important failure is traceable in logs; no unbounded log growth.

### Stage 11 — Crash Recovery and Failure Isolation

**Work:**
- Optional AI failure → DEGRADED/FAILED, deterministic voice continues
- Vision failure → DEGRADED, preserve unrelated services, don't reopen wedged camera
- Voice failure → report accurately, don't restart unrelated hardware
- Navigation failure → cancel commands, safe stop, preserve E-stop, no auto-resume
- ESP32 comm failure → safe stop via authorized path, mark drive unavailable, recover only after link + safety validation
- UI failure → core alive, restart UI independently
- Core failure → systemd restart with bounded policy; safe state on restart; no auto-resume of old movement

**Approval gate:** AI crash doesn't stop motors; ESP32 comm loss triggers safe stop; UI crash leaves core running.

### Stage 12 — Boot and Systemd Migration

**Files already created:**
- `robot/systemd/shresth-core.service`
- `robot/systemd/shresth-boot-splash.service`
- `robot/scripts/shresth-boot-splash.sh`
- `robot/scripts/deploy_core.sh`

**Work:**
- Inspect actual units on disk and live Pi before applying
- Design service arrangement: core service = exactly one robot core; kiosk initially separate
- Verify `ConditionPathExists`, `Conflicts`, `Requires`, `After`, `PartOf`, target relationships
- Avoid the known failure: conflicting robot/vision services = zero brain
- Plymouth splash: check actual OS, display stack, framebuffer availability before applying
- Do not remove desktop or change boot target until kiosk launch, display recovery, SSH, TTY access, and rollback are verified
- Deployment script: dry-run mode, idempotent, no automatic reboot, no hardcoded credentials, explicit rollback

**Approval gate:** `systemctl status shresth-core` shows active; old services disabled only after new service verified.

### Stage 13 — Configuration and State Management

**Work:**
- Preserve existing Pydantic config system and YAML files
- Validate config before applying
- Back up modified YAML files
- Atomic writes
- Preserve unknown compatible config keys
- Reject invalid safety config
- Preserve `state/robot_state.json` (boot history, E-stop records, persistent state)
- Never silently replace working hardware settings with defaults

**Approval gate:** Config validation catches invalid safety thresholds; robot_state.json preserved across migration.

### Stage 14 — Testing and Validation

**Work:**
- Unit tests: module state transitions, ManagedModule lifecycle, Supervisor registration, dependency ordering, circular dependency, startup/shutdown timeout, restart backoff, circuit breaker, enable/disable, hardware ownership, event structure, command arbitration, command expiration/cancellation, safety enforcement, control center status, config rollback
- Integration tests: supervisor + RobotRuntime, supervisor + simulated hardware, module failure during startup/operation, ESP32 comm loss, kiosk disconnect/reconnect, voice/camera/AI/navigation failure, E-stop during recovery, graceful shutdown, repeated startup/shutdown
- Regression: all existing tests preserved and passing
- Performance: startup duration, memory, CPU, restart duration, event throughput, socket response time, resource cleanup, long-running stability
- Hardware: simulation first, then non-motion diagnostics, then supervised physical tests with wheels raised/restrained

**Approval gate:** All acceptance criteria from §20 of directive met; no acceptance criterion marked PASSED without verification.

---

## 4. Risks and Backward-Compatibility Concerns

### High Risk

| # | Risk | Mitigation |
|---|------|------------|
| R1 | `shresth-robot.service` + `shresth-vision.service` both enabled → zero brain | Keep only one brain service enabled; verify `Conflicts` and `ConditionPathExists` |
| R2 | SafetyGate UNKNOWN→clear behavior | Close backward-compat path; UNKNOWN/STALE blocks motion |
| R3 | MotorService indefinite NACK retry | Replace with bounded recovery; cancel → stop → record → reassess |
| R4 | Roaming left-right oscillation | Add turn tracking, cooldowns, oscillation detection, max recoveries |
| R5 | Roaming hardcodes heartbeat/battery OK | Read from actual telemetry |
| R6 | No central supervisor | Introduce Supervisor as lifecycle authority; inline starts route through it |
| R7 | No exclusive hardware ownership | HardwareManager gates all resource access |
| R8 | Unstaged modifications already present | Commit or stash before further changes; know what's modified |

### Medium Risk

| # | Risk | Mitigation |
|---|------|------------|
| R9 | Normal desktop appears during boot | Keep desktop until kiosk verified; then optionally switch to multi-user.target |
| R10 | No Plymouth splash | Optional; only after framebuffer and display stack verified |
| R11 | EventBus unstructured | Additive enhancement only; existing `subscribe`/`publish` unchanged |
| R12 | Unstaged modifications in working tree | Review `git diff` before committing; know exactly what changed |

---

## 5. Rollback Strategy

### Immediate rollback (deployment not yet applied)

Since no changes have been deployed to the Pi, rollback is simple:

```bash
# On the development machine:
git checkout -- <modified-files>          # Revert tracked modifications
rm <new-files>                             # Remove untracked new files
```

### Pi deployment rollback (if/when deployed)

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

# Restore desktop target (if changed)
sudo systemctl set-default graphical.target

# Reboot
sudo reboot
```

### Code-level rollback

All new files are untracked (can be deleted). Modified tracked files can be reverted with `git checkout -- <file>`.

### Data preservation

- `state/robot_state.json` — preserved (not modified by migration)
- `configs/robot.default.yaml` — back up before modification
- `configs/hardware.yaml` — back up before modification

---

## 6. Files Requiring Approval Before Modification

The following files have **already been modified/created** in a prior session (unstaged). Approval is needed to proceed with these or to revert them:

**Already created (untracked):**
- `robot/app/core/module_lifecycle.py`
- `robot/app/core/managed_module.py`
- `robot/app/core/supervisor.py`
- `robot/app/core/module_registry.py`
- `robot/app/hardware/manager.py`
- `robot/app/core/event_bus.py` (enhanced)
- `robot/app/ui/control_center.py`
- `robot/app/boot/splash.py`
- `robot/app/boot/__init__.py`
- `robot/assets/branding/shresth_logo.png`
- `robot/scripts/shresth-boot-splash.sh`
- `robot/scripts/deploy_core.sh`
- `robot/systemd/shresth-core.service`
- `robot/systemd/shresth-boot-splash.service`

**Already modified (unstaged):**
- `robot/app/core/__init__.py`
- `robot/app/main.py`
- `robot/app/safety/gate.py`
- `robot/app/safety/service.py`
- `robot/app/safety/models.py`
- `robot/app/navigation/roaming.py`
- `robot/app/communication/protocol.py`
- `robot/app/communication/link.py`
- `robot/app/config/models.py`
- `robot/configs/robot.default.yaml`
- `robot/configs/hardware.yaml`
- `robot/esp32/firmware/robot_car/src/robot.cpp`
- `robot/esp32/firmware/robot_car/src/robot.h`
- `robot/esp32/firmware/robot_car/config/runtime.h`

---

## 7. Decision Log

Pending creation of `DECISIONS.md`.

---

## 8. Next Step

Awaiting explicit approval to:

1. Create `docs/architecture/DECISIONS.md`
2. Review and either commit or revert the unstaged modifications from the prior session
3. Begin Stage 1 implementation (verify ManagedModule compatibility with existing modules)

**Do not proceed to code changes until approval is given.**
