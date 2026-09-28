# Modes of Operation

PieBot has exactly three operating modes. Selected via `$ROBOT_MODE`,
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

## Safe default

Any configuration error, missing device, or unknown mode degrades to `dev` or
raises a clear error — never silently to `hardware-test`.