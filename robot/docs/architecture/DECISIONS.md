# SHRESTH AI — Architecture Decision Record (ADR)

**Repository:** `C:\Users\kaush\OneDrive\Desktop\ROBOT`
**Baseline:** `robot/docs/architecture/MIGRATION_BASELINE.md`
**Plan:** `robot/docs/architecture/MIGRATION_PLAN.md`
**Status:** Draft — awaiting approval

---

## ADR-001: Central Supervisor as Single Lifecycle Authority

**Status:** Proposed (code already written, unstaged)

**Decision:** The `Supervisor` class in `app/core/supervisor.py` is the single authority that starts, stops, health-checks, and recovers every module. Modules do not start themselves.

**Rationale:** The existing `RobotRuntime.start()` inline-starts voice, AI worker, face greeter, and roaming with no central coordination, dependency ordering, or bounded recovery. This causes duplicate processes and uncontrolled lifecycle.

**Consequences:**
- Existing modules are wrapped by `ManagedModule` adapters in `app/core/module_registry.py` rather than rewritten.
- `RobotRuntime.start()` is modified to call `supervisor.start_all()` instead of inline subsystem startup.
- Modules that previously self-started (voice service, roaming controller) are now started only by the Supervisor.

**Alternatives considered:**
- Keep inline startup in RobotRuntime: Rejected — no dependency ordering, no bounded recovery, no central visibility.
- Separate systemd unit per module: Rejected — too many processes, complex coordination, no single shutdown authority.

---

## ADR-002: ModuleState Enum with Guarded Transitions

**Status:** Proposed

**Decision:** `ModuleState` enum with states DISABLED, STOPPED, INITIALIZING, RUNNING, DEGRADED, FAILED, STOPPING. Transitions validated by `VALID_TRANSITIONS` table. Invalid transitions raise `ValueError`.

**Rationale:** Prevents modules from being in invalid states (e.g., RUNNING while stopped, DISABLED while active). Provides clear lifecycle visibility to the System Control Center.

**Consequences:**
- Every module state change is logged with old → new state and reason.
- Supervisor enforces transitions; modules cannot self-transition.
- BACKWARD COMPATIBILITY: Old code that directly sets state must be adapted to use `set_state()`.

---

## ADR-003: UNKNOWN/STALE Sensor State Never Promoted to CLEAR

**Status:** Proposed (partially implemented in prior session)

**Decision:** Sensor states are CLEAR, BLOCKED, UNKNOWN, STALE. UNKNOWN (never proven) and STALE (reading too old) never authorize movement. Only CLEAR (valid reading ≥ threshold) permits motion in that direction.

**Rationale:** The existing SafetyGate treats `None` (unproven sonar) as clear, which allows the robot to move forward when a sensor has never echoed. This is a safety violation per Directive §2.3.

**Consequences:**
- Forward motion blocked when any front sensor is UNKNOWN/STALE.
- Reverse blocked when rear sensor is UNKNOWN/STALE.
- Pivot blocked when either front or rear is UNKNOWN/STALE.
- BACKWARD COMPATIBILITY: Old `SafetyContext` with `front_clearance_cm=None` is treated as UNKNOWN and blocks forward motion. This may cause the robot to refuse motion where it previously moved — intentional safety trade-off.

**Alternatives considered:**
- Treat None as clear (existing behavior): Rejected — violates safety rule.
- Treat None as BLOCKED: Rejected — too aggressive; a proven empty beam (no_target) is CLEAR, only never-proven is UNKNOWN.

---

## ADR-004: Bounded NACK Recovery

**Status:** Proposed (partially implemented in prior session)

**Decision:** On ESP32 NACK: cancel pending movement → command stop/brake → record reason from STATUS telemetry → discard stale command → obtain fresh sensor readings → recalculate decision → bounded retry (max 3) with backoff → safe STOPPED state if limit exceeded.

**Rationale:** The existing `MotorService` retries NACKed commands on every tick indefinitely, causing the robot to repeatedly attempt the same rejected motion.

**Consequences:**
- Robot stops instead of endlessly retrying a blocked forward command.
- NACK reason is recorded from ESP32 STATUS flags (obstacle, sonar fault, watchdog, etc.).
- Recovery window (`blocked_recheck_interval_s`) prevents blind retry.
- Max 3 retries before requiring manual intervention.

**Alternatives considered:**
- Unbounded retry (existing): Rejected — causes NACK loop.
- Immediate permanent stop: Rejected — too aggressive; transient holds should recover.
- Bounded retry with backoff: Selected — balances safety and availability.

---

## ADR-005: HardwareManager Exclusive Ownership

**Status:** Proposed

**Decision:** `HardwareManager` in `app/hardware/manager.py` is the single gatekeeper for ESP32 serial, camera, microphone, speaker, motors, GPIO. Modules request access; manager grants or denies based on availability.

**Rationale:** The existing code has no enforcement — FaceGreeter and CameraController both access camera; voice listener and other consumers could conflict on microphone; any module could instantiate its own `Esp32LinkClient`.

**Consequences:**
- `HardwareManager.request_resource()` / `release_resource()` API.
- `is_allocated()`, `get_owner()`, `get_module_resources()` for inspection.
- `release_all_for_module()` on module shutdown/failure.
- BACKWARD COMPATIBILITY: Existing `Esp32LinkClient` is not removed; new code routes through HardwareManager. Existing direct access is deprecated but not removed immediately.

**Alternatives considered:**
- Continue convention-only (documented but not enforced): Rejected — race conditions and duplicate access remain possible.
- HardwareManager as singleton with hard enforcement: Selected — single point of truth for resource ownership.

---

## ADR-006: EventBus Structured Events (Additive Enhancement)

**Status:** Proposed

**Decision:** Enhance `app/core/event_bus.py` with structured `Event` dataclass (event_id, topic, source, timestamp, command_id, priority, data, error, correlation_id). Existing `subscribe()`/`publish()` remain unchanged for backward compatibility.

**Rationale:** The existing EventBus has no message structure, no timestamps, no command IDs. Structured events enable tracing, debugging, and the System Control Center.

**Consequences:**
- `publish_event(Event)` and `publish(topic, source, data, error, priority)` both supported.
- `subscribe_prefix()` for topic-pattern subscriptions.
- `event_history()` with bounded retention (1000 events).
- `stats()` for per-topic event counts.

**Alternatives considered:**
- Replace EventBus with distributed message queue (Redis, MQTT): Rejected — over-engineering for single-process robot; existing in-process bus works.
- Add structure to existing EventBus: Selected — minimal change, backward compatible.

---

## ADR-007: Kiosk Remains Separate Process

**Status:** Proposed

**Decision:** The kiosk remains a separate systemd unit/process communicating via Unix socket (`shresth-status.sock`). It is NOT merged into the core robot process.

**Rationale:** The kiosk is a read-only observer (per `app/ui/status.py` docstring). Merging it into the core means a UI crash could take down motor safety. Separate process provides fault isolation.

**Consequences:**
- `shresth-kiosk.service` remains a separate systemd unit (initially).
- Core publishes status via Unix socket; kiosk reads and sends `estop`/`stop` commands.
- Kiosk never accesses ESP32 serial or motors directly.

**Alternatives considered:**
- Merge kiosk into core process: Rejected — fault isolation lost; UI crash = robot crash.
- Separate systemd unit (selected): Fault isolation preserved.

---

## ADR-008: Systemd Unit Design

**Status:** Proposed

**Decision:** New `shresth-core.service` replaces `shresth-robot.service` and `shresth-vision.service`. New `shresth-boot-splash.service` displays logo before core starts. `shresth-kiosk.service` remains separate initially.

**Rationale:** The existing 4-unit arrangement caused the "zero brain" boot failure when both robot and vision were enabled. A single core unit eliminates the conflict.

**Consequences:**
- `shresth-core.service` runs `python3 -m app.main --core --kiosk --fullscreen`.
- `shresth-boot-splash.service` runs before core, displays logo on framebuffer.
- `shresth-robot.service` and `shresth-vision.service` are disabled (not deleted) for rollback.
- Kiosk remains separate for fault isolation.

**Alternatives considered:**
- Single unit for everything (core + kiosk): Rejected — UI crash takes down core.
- Keep 4 separate units: Rejected — known "zero brain" failure mode.

---

## ADR-009: No ESP32 Flashing During Python Migration

**Status:** Proposed

**Decision:** Do not flash ESP32 firmware as part of this Python architecture migration unless an independently verified requirement makes it necessary.

**Rationale:** Directive §2.4 prohibits flashing without verified requirement. The ESP32 firmware changes from the prior session (sonar_fault_, SONAR_DIAG) are local only and not yet flashed.

**Consequences:**
- ESP32 firmware changes remain as uncommitted local modifications.
- Pi-side SafetyGate enforces safety independently of ESP32 firmware state.
- Firmware flashing is a separate deployment operation requiring explicit approval.

---

## ADR-010: Configuration Preservation

**Status:** Proposed

**Decision:** Preserve existing Pydantic config system and YAML files. Validate config before applying. Back up modified YAML files. Atomic writes. Preserve unknown compatible keys. Never silently replace working hardware settings.

**Rationale:** The existing config system works. Replacing it with a new format adds risk without benefit.

**Consequences:**
- `configs/robot.default.yaml` and `configs/hardware.yaml` are modified in place (already done in prior session).
- Backups should be made before further changes.
- `state/robot_state.json` is preserved (boot history, E-stop records).

---

## 11. Pending Decisions

| Decision | Status | Needed By |
|----------|--------|-----------|
| ADR-001 through ADR-010 | Proposed (code written, unstaged) | Approval before commit/deploy |
| systemd target: graphical vs multi-user | Pending | Stage 12 |
| Plymouth splash: yes/no | Pending | Stage 12 |
| Kiosk merge vs separate: final | Pending | Stage 8 |

---

## 12. Next Step

Awaiting explicit approval to:

1. Commit or revert the unstaged modifications from the prior session
2. Begin Stage 1 implementation (verify ManagedModule compatibility)
3. Proceed through stages in order

**No code will be modified further until approval is given.**
