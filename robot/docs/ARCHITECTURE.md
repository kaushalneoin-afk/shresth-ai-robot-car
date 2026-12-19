# PieBot Architecture

## Layers (strict ordering)

Motor intent may only ever flow this way **Pi-side → ESP32 → BTS7960**:

```
        [user]  ── voice / touch / web / CLI / AI text ──►
              │
              ▼
      app.ai.intent       FREE-TEXT ONLY (deterministic rules)
              │
              ▼
      mission planner     structured intent -> MissionPlan
              │
              ▼
      navigation / perception   (obstacle veto facts, motion primitives)
              │
              ▼
   app.safety.controller (DeterministicMotionController -> MotorCommand duties)
              │
              ▼
      app.safety.gate    (SafetyGate: the LAST Pi-side software check)
              │
              ▼
   app.communication.link (Esp32LinkClient -> protocol frames)
              │
              ▼
          ESP32          (independent clamp + approve, hardware watchdog)
              │
              ▼
          BTS7960 ──► motors       (2x 43 A, one module per side)
```

## Invariants

1. **No AI in the motor path.** The Ollama client (`app/ai/ollama_client.py`)
   returns *text only*. Any velocity an LLM mentions must be re-parsed by
   `IntentProcessor` (deterministic rules) and pass the safety gate.
2. **One motor object.** `MotorCommand` (in `app/safety/models.py`) is the only
   representation of motor intent. It is produced by the controller, approved
   or rejected by the gate, then encoded by the protocol.
3. **One outgoing path.** `Esp32LinkClient.send_motor()` is the only function
   that transmits MOTOR frames. There is no `raw_write` escape hatch.
4. **Simulated == labelled.** Every value from a mock/simulation backend sets
   `simulated=True`. Real hardware values are only produced in `hardware-test`
   mode and are asserted in `docs/HARDWARE_BASELINE.md`.
5. **ESP32 is the last line of defense.** The Pi gate is the Pi-side half; the
   ESP32 independently clamps duty to `[-100, 100]` and stops motors if the
   heartbeat is lost (`esp32.watchdog.heartbeat_timeout_s`). Neither is
   disabled.

## Package map

| Package | Responsibility |
| --- | --- |
| `app/config` | YAML -> pydantic (`robot.default.yaml`, `hardware.yaml`); env overrides |
| `app/config/environment` | `EnvironmentConfig`, `.env` loader, env-var validation |
| `app/core` | modes, event bus, lifecycle, state machine, command validation, watchdogs, persistent robot state |
| `app/diagnostics` | logging setup, health snapshot, battery thresholds, startup checklist |
| `app/controllers` | ten controller interfaces (+ `VisionController`) + simulated impls + `ControllerRegistry` |
| `app/hardware` | interfaces (`base`), factory, simulation mocks, real guards |
| `app/communication` | framing protocol + CRC, links (loopback/serial/simulated-ESP32), client |
| `app/safety` | motion controller, safety gate, models, `MotorService` |
| `app/navigation` | obstacle-avoidance decision, motion primitives |
| `app/perception` | ultrasonic wrapper + production vision subsystem (`vision/`: camera backend, detect/track/count/scene, monitor, pipeline) |
| `app/missions` | planner, JSON mission memory |
| `app/ai` | deterministic intent parser, Ollama text client |
| `app/voice`, `app/cli` | speech in, speech out, and the operator CLI |
| `app/ui` | the ONE user interface: the pygame kiosk and the status socket it reads (halt requests only) |
| `app/main` | `RobotRuntime` + `main()` entrypoint (signal-safe graceful shutdown) |

## Runtime (`app/main.py`)

`RobotRuntime` composes Phase 1 explicitly: environment config -> robot config ->
logging -> hardware -> controller registry -> state machine -> watchdogs ->
health monitor -> persistent state. `RobotApplication` owns the hardware bundle.
Commands enter only through `RobotRuntime.submit()` (validate -> dispatch), and
the blocking loop calls `tick()` which feeds the ESP32 heartbeat, runs watchdog
checks, and samples health (low/critical battery triggers a latched e-stop).

Shutdown ordering matters: on stop, non-motor controllers stop first, then the
motor controller sends its brake frame **while the ESP32 link is still open**,
and only then is the link closed.

## Modes

See `docs/MODES.md`. Default is `dev` (no hardware, everything simulated).

## Configuration

All tunables and GPIO numbers live in `configs/robot.default.yaml` and
`configs/hardware.yaml`. Never scatter magic numbers in source. Loaded via
`app.config.loader` with pydantic validation.

## Testing

See `docs/SIMULATION.md`. Run from `robot/`:

```bash
python -m ruff check .
python -m pytest tests -q
```

Current status (run in-session): `ruff check .` clean, **179 pytest cases pass**.
Static type checking with mypy: deferred (mypy not installed; will run in the
hardware-test phase).

## Topic keys

- `telemetry`, `estop`, `mission.state` — see `app/core/event_bus.py`.