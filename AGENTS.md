# AGENTS.md — PieBot Autonomous Robot Project Rules

These rules bind every developer and AI agent working in this repository.
They are non-negotiable. If a task conflicts with a rule, stop and ask the user.

## 1. Safety (absolute)
- The LLM / AI agent MUST NEVER directly control motors, GPIO, or send raw
  frames to the ESP32. Motor intent flows only through:
  `AI agent -> MISSION PLANNER -> DETERMINISTIC CONTROLLER -> SAFETY GATE -> ESP32 -> BTS7960`.
- Every motor command must pass through `app.safety.gate.SafetyGate` and be
  encoded by `app.communication.protocol`. There is no `raw_write` path to motors.
- Handle an emergency stop with the highest priority everywhere in the chain.
- Hardware watchdog: the ESP32 stops motors if it does not receive a heartbeat
  within `esp32.watchdog.heartbeat_timeout_s`. The Pi side e-stops if its
  heartbeat/ACK is lost. Never disable either watchdog.
- Never present AI/model failures as hardware status. The watchdog must fire on
  any ambiguity.

## 2. Truthfulness (absolute)
- NEVER claim a test passed unless you actually ran it in this session.
- NEVER fabricate sensor readings, motor responses, camera results, battery
  voltages, or hardware status. If hardware is absent, use the simulation
  backend and label every reported value as `simulated`.
- Record hardware truth in `docs/HARDWARE_BASELINE.md`; update it on every
  hardware change, never guess GPIO numbers.
- Every asset produced without physical hardware must be marked
  `SIMULATED` / `UNVERIFIED` in logs and reports.

## 3. Modes of operation
- `dev` (default) / `simulation`: no physical hardware required; all backends
  are simulated and clearly labeled.
- `hardware-test`: requires the real Pi + ESP32. Selected via
  `ROBOT_MODE=hardware-test` and `--mode hardware-test`. The hardware factory
  REFUSES to build real backends in any other mode and refuses to run on a host
  that lacks the required devices.
- GPIO page inspection happens ONLY in `hardware-test` mode.

## 4. Configuration and structure
- All pin numbers, ports, and tunables live in `configs/hardware.yaml` and
  `configs/robot.default.yaml`. NEVER scatter magic GPIO numbers in source.
- Config is loaded through `app.config.loader` (pydantic validation).
- Keep modules in `robot/app`; do not create one-off scripts in place of
  modules. Scripts under `robot/scripts` are for automation, not logic.
- Symlinks / running from OneDrive on Windows are unsupported for hardware use;
  hardware code targets Linux on the Pi.

## 5. Development process
- Write automated tests for new logic (`pytest`, run from `robot/`).
- Run `ruff check` and `pytest` before declaring a task complete.
- Do not delete existing work without inspecting it and, for destructive
  filesystem operations, asking the user first.
- Do not commit unless the user explicitly asks.
- Keep the system recoverable: default configs, documented rollback steps,
  versioned firmware, and mission memory in a JSON state file.

## 6. ESP32 relationship
- ESP32 is the LAST line of hardware defense. The Pi may never issue a motor
  value the ESP32 has not independently clamped and approved.
- Any disagreement between Pi safety gate and ESP32 results in a stop.
- Firmware changes require an explicit "flash and bench test" phase; bench
  testing on a stand is mandatory before any wheeled run.

## 7. Credentials
- Do not hardcode SSH passwords or secrets in the repo. `scripts/sshpi.py`
  reads credentials from environment variables for this project.