# Modes of Operation

PieBot has exactly four operating modes. Selected via `$ROBOT_MODE`,
`--mode`, or `configs/robot.default.yaml` (`mode` key). Precedence:
explicit `--mode` > `$ROBOT_MODE` > config file > `dev`. Both `app.cli`
and `app.main` (`python -m app.main`) respect this precedence.

## dev (default)

- No physical hardware required.
- The hardware factory (`app.hardware.factory`) ALWAYS builds simulation
  backends; it refuses to touch hardware.
- Every reported value is labelled `simulated`.
- Camera frames are placeholders marked `SIMULATED`.

## simulation

- Same backend selection as `dev`, but intent is to drive scripted worlds /
  runnable demos (see `docs/SIMULATION.md`).
- Still 100% simulated, still labelled.

## hardware-test

- Requires the real Pi + ESP32 and the devices listed in
  `docs/HARDWARE_BASELINE.md`.
- Selected via `ROBOT_MODE=hardware-test` and/or `--mode hardware-test`.
- The hardware factory REFUSES to build real backends in any other mode, and
  REFUSES to run on a host that lacks the required devices
  (`app/hardware/real`). The Phase 1 runtime raises `HardwareUnavailableError`
  when `hardware-test` is requested on a non-Linux host.
- GPIO-page inspection happens ONLY here.

## vision-only

Real perception, no drive system. Added because `shresth-robot.service` cannot
come up at all without `/dev/esp32`, which left a bench holding two working
cameras, a microphone and a speaker with no way to use them.

- Builds the **real** camera, real microphone/speaker, the agent and the ONNX fast
  tiers (`REAL_PERCEPTION_MODES` includes `vision-only`), and refuses to build a
  drive system: `link=None`, `motion_available=False`, and
  `app/hardware/disabled.py` / `app/controllers/disabled.py` return objects that
  refuse or report unknown. A motor controller is never simulated here, so nothing
  can report success for a wheel that is not attached.
- Movement is refused *before* anything is planned. `DisabledMissionController`
  and `DisabledNavigationController` replace the simulated pair, so a request
  cannot produce a `MissionPlan`, a mission record, or a loaded route: `plan()`
  raises the planner's own refusal type, `route()` raises, and `tick()` reports
  `stopped` with zero velocity and `simulated=False`. `RobotRuntime.submit()` adds
  a guard in front of both (`CommandResult.motion_refused`), which is what lets
  the voice path speak the refusal instead of handing the turn to the language
  model. This holds for the agent too: `RuntimeMissionRequester` calls the
  mission controller it was handed, and in this mode that controller cannot plan.
  Chat, telemetry questions, the camera, the fast vision tiers and STOP/ESTOP all
  keep working - only physical movement is refused.
- The robot never presents itself as fully ready: the kiosk headline is
  `VISION ONLY`, and ESP32, Sensors and Safety each show `disabled` with the
  reason. `docs/HARDWARE_BASELINE.md` records the row-by-row live output.
- `hardware-test` is untouched. Its ESP32 requirement, device checks and GPIO
  inspection are exactly as strict as before; `deploy/systemd/shresth-vision.service`
  carries `Conflicts=shresth-robot.service` and `ConditionPathExists=!/dev/esp32`,
  so wiring the controller hands the bench back to the strict unit.
- Run it: `ROBOT_MODE=vision-only PIEBOT_LLM_ENABLED=true /usr/bin/python3 -m app.main`,
  or `sudo systemctl start shresth-vision`. `llm.enabled: false` is the shipped
  safe default, so the env override is what turns the text model on for this unit.

## Safe default

Any configuration error, missing device, or unknown mode degrades to `dev` or
raises a clear error — never silently to `hardware-test`.