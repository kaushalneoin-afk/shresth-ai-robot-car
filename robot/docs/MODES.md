# Modes of Operation

PieBot has exactly four operating modes, plus `auto`, which is a **resolver
input** and never a runtime mode (see its own section). Selected via
`$ROBOT_MODE`, `--mode`, or `configs/robot.default.yaml` (`mode` key).
Precedence: explicit `--mode` > `$ROBOT_MODE` > config file > `dev`. Both
`app.cli` and `app.main` (`python -m app.main`) respect this precedence.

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
- If a `hardware-test` boot fails **only** the drive-system checks, it does not
  die: see "Drive-fault fallback" below.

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
  inspection are exactly as strict as before. What changed is how a boot picks the
  unit: `systemd/shresth-vision.service` still carries
  `Conflicts=shresth-robot.service` plus `ConditionPathExists=!/dev/esp32`, and
  that pair was **measured failing** on 2026-10-18 (see "Boot-time unit selection"
  below). Its intended role is now **disabled-but-kept**: the file stays, as the
  documented manual fallback and rollback for a bench with a dead drive system.
  The disable itself is part of task #60, which is IN PROGRESS and has not been
  reboot-verified on the board.
- Run it: `ROBOT_MODE=vision-only PIEBOT_LLM_ENABLED=true /usr/bin/python3 -m app.main`,
  or `sudo systemctl start shresth-vision`. `llm.enabled: false` is the shipped
  safe default, so the env override is what turns the text model on for this unit.

## auto (a resolver input, never a runtime mode)

`auto` is accepted by the resolver (`app/core/modes.py`, `resolve_mode()`) and is
**replaced before anything else runs**, so every layer below still sees one of
the four real modes and keeps its own rules. `build_hardware()` still raises
`ValueError` on an unresolved `"auto"` - by design, and tested.

- It becomes **`hardware-test`** when the node at
  `hardware_config.controller.uart_port` exists, and **`vision-only`** when it
  does not. That node is the same one `factory.check_device()` gates on, so the
  resolver and the factory can never disagree; it is overridden by
  `$PIEBOT_UART_PORT` and falls back to `AUTO_FALLBACK_PATH` (`/dev/esp32`).
- The probe is `os.path.exists`, **not** `os.path.lexists`: `/dev/esp32` is a udev
  symlink, and a *dangling* one means the chip went away while the link stayed.
  Reading that as "drive system present" would boot a mode whose controller
  cannot answer.
- The journal names the choice it made: `auto mode: /dev/esp32 present ->
  hardware-test` / `auto mode: /dev/esp32 absent -> vision-only (motion
  unavailable)`.
- `"auto"` is in the `RobotConfig.mode` Literal because `$ROBOT_MODE` is written
  into that field by the loader before anything resolves it.
- Unit-tested in `tests/test_auto_mode.py` (**24 tests**, added 2026-10-18).

## Drive-fault fallback (a `hardware-test` boot whose chip never answers)

`auto` can pick `hardware-test` correctly and still get no drive system: the node
exists, the ESP32 behind it is silent. Killing the boot for that would switch off
cameras, microphone and AI that are working, so `app/main.py`
`_fall_back_to_perception()` handles it (added 2026-10-18, `drive_only_failure()`
is the gate):

- It only triggers when **every critical failure is a drive-system check**
  (`DRIVE_ONLY_CHECKS = esp32-link, battery`). Any other failure still aborts.
- The process shuts its registry down, then rebuilds **hardware, controllers and
  the `HealthMonitor`** as vision-only. Rebuilding the monitor matters: otherwise
  battery and sonar would keep being read through a link that was never opened.
- Motion stays **unavailable before planning**, exactly as in `vision-only`. No
  mock is constructed, so nothing can invent a voltage or a clearance.
- The safety gate is **never armed**. `drive_faulted = True` is set and is
  reported separately from `motion_available`, so "false" is never misread as
  "nothing is plugged in".
- The report gains a **NON-critical** `drive-fallback` check that names the failed
  checks, so the fault stays visible in the journal and on the screen. This is a
  recorded hardware fault, never a silent downgrade and never a simulation.
- **Status:** unit-tested (`tests/test_auto_mode.py`), **UNVERIFIED on real
  hardware** - no boot has yet been observed taking this path on the board.

## Boot-time unit selection

Measured on the board at **20:46 board time, 2026-10-18**, after a reboot with
both `shresth-robot.service` and `shresth-vision.service` enabled and `/dev/esp32`
present: the journal logged
`shresth-vision.service ... skipped, unmet condition check
ConditionPathExists=!/dev/esp32`, and `journalctl -b 0 -u shresth-robot.service`
answered `-- No entries --` - the robot unit received **no start job at all**.
`shresth-boot` and `shresth-kiosk` came up fine and the kiosk honestly reported
`WARNING: no robot service on /run/user/1000/shresth-status.sock ... nothing here
is faked.` The `Conflicts=` + condition pair therefore leaves a boot with **no
assistant in either half**, which is worse than the strict behaviour this document
previously claimed was "handed back to the strict unit".

Rule now: **ONE boot-time unit**, and the *program* decides the half with `auto`.
`shresth-robot.service` must carry no `ConditionPathExists` and no `Conflicts`, so
it always starts; `shresth-vision.service` is **disabled but not deleted**, kept as
the rollback and as a manual fallback for a bench whose drive system is dead.
Full journal evidence and the repo/live drift around this file are in
`docs/HARDWARE_BASELINE.md` (session 2026-10-17 → 2026-10-18). The merge is
**IN PROGRESS** (task #60): the repo unit is written, the device has not yet been
reboot-verified on it.

## Safe default

Any configuration error, missing device, or unknown mode degrades to `dev` or
raises a clear error — never silently to `hardware-test`. `auto` degrades the same
way in the other direction: no device node means `vision-only`, and a node whose
chip never answers means a **named** `drive-fallback` fault, never a quiet one.