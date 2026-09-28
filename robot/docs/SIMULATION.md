# Simulation Guide

PieBot supports full end-to-end runs with NO hardware. Everything is labelled
`simulated` per the truthfulness rules.

## Run the simulated drive demo

```bash
cd robot
python -m app.cli demo
```

The demo exercises the real code path end-to-end:

1. `DeterministicMotionController` converts a velocity to duties.
2. `SafetyGate` approves/refuses (e-stop, battery, obstacle vetos).
3. `Esp32LinkClient` encodes frames; the in-band `SimulatedEsp32` replies
   (ACK/NACK, battery, sonar) exactly like firmware would.

Verified demo output (session-run, dev mode):

```
forward: approved=True reason=approved last=(6, 6, False)
estop-close-obstacle: E-STOP latched, gate state=estop
gate state : estop
battery    : 7800 mV (simulated)
Demo complete. All values SIMULATED.
```

## Simulated backends

| Backend | Class | Values produced |
| --- | --- | --- |
| MotorDriver | `MockMotorDriver` | records duties, validates range, `simulated=True` |
| UltrasonicArray | `MockUltrasonicArray` | scripted distances, `simulated=True` |
| BatteryMonitor | `MockBatteryMonitor` | fixed mV, `simulated=True` |
| Camera | `MockCamera` | placeholder frame, `SIMULATED` note |
| ESP32 | `SimulatedEsp32` | ACK/NACK, battery, sonar, e-stop latch |

## Tests

From `robot/`:

```bash
python -m pytest tests -q
```

Current verified state: **88 passed** (ruff clean). Cover: protocol CRC +
codecs, deterministic controller, safety gate, modes/config/event bus, mission
planner + JSON memory, obstacle avoidance, intent parser, hardware factory
(simulation vs refusal), and motor-service round-trips through the simulated
ESP32.

## Always

- Run `python -m ruff check robot/app robot/tests` before declaring done.
- Never claim hardware behaved in a way you did not observe on hardware.