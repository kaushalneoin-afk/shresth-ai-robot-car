# PieBot — Raspberry Pi 4B Autonomous Robot

Production-grade autonomous robot built on a Raspberry Pi 4B, an ESP32 hardware
safety controller, a Pi Camera Module (OV5647), 4x HC-SR04 ultrasonics, an
L298N dual-channel driver, a 7" HDMI touchscreen, USB audio, 2S Li-ion power,
and a local Ollama LLM.

This repository is the Python codebase that runs **on the Pi**. Development and
simulation happen on a Windows host; hardware runs happen on the Pi in
`hardware-test` mode.

## Repo layout

```
pie/
  AGENTS.md                    # Non-negotiable project rules (read first)
  README.md
  robot/
    app/                       # Python package (all logic lives here)
      config/                  #   pydantic configuration system
      core/                    #   modes, event bus, lifecycle
      hardware/                #   abstraction + real/ and simulation/ backends
      communication/           #   ESP32 framing protocol + links
      safety/                  #   deterministic controller + safety gate (MUST gate all motors)
      navigation/              #   motion primitives, obstacle logic
      perception/              #   ultrasonic + camera front ends
      ai/                      #   Ollama client, intent processor
      voice/                   #   ASR/TTS abstraction (mock now)
      ui/                      #   touchscreen abstraction (headless now)
      dashboard/               #   FastAPI dashboard skeleton
      missions/                #   mission planner + JSON mission memory
      diagnostics/             #   logging, health, battery models
      cli.py                   #   `piebot` command line entry point
    configs/                   # hardware.yaml, robot.default.yaml
    docs/                      # architecture, hardware baseline, protocol, modes, roadmap
    esp32/                     # ESP32 firmware scaffold (Arduino)
    logs/                      # runtime logs (gitignored)
    scripts/                   # automation: sshpi.py, setup_pi.sh, ...
    tests/                     # pytest suite (run from robot/)
```

## Quick start (dev host)

```powershell
# create isolated venv (outside the OneDrive-synced repo is recommended)
python -m venv C:\Users\kaush\.venvs\pie-venv
C:\Users\kaush\.venvs\pie-venv\Scripts\python -m pip install -r robot\requirements-dev.txt

# run the suite
C:\Users\kaush\.venvs\pie-venv\Scripts\python -m pytest robot\tests -q
C:\Users\kaush\.venvs\pie-venv\Scripts\python -m ruff check robot\app robot\tests

# CLI
C:\Users\kaush\.venvs\pie-venv\Scripts\python -m app.cli env
C:\Users\kaush\.venvs\pie-venv\Scripts\python -m app.cli demo        # safe simulated drive
C:\Users\kaush\.venvs\pie-venv\Scripts\python -m app.cli diagnose
```

`dev` mode (default) requires **no hardware**. All sensor/motor/ESP32 backends
are simulated and every reported value is explicitly labeled `simulated`.
See `robot/docs/MODES.md` and `robot/docs/SIMULATION.md`.

## Hardware truth

Physical hardware status is recorded in `robot/docs/HARDWARE_BASELINE.md`. As of
the inspection in this phase: the Pi 4B and the 1024x600 HDMI display are
confirmed connected; the OV5647 camera, USB microphone/speaker, ESP32, L298N,
motors, ultrasonics, and 2S battery were **not present / not detected** during
inspection. Never assume hardware status — re-measure before each hardware run.

## Safety chain (non-negotiable)

```
user -> voice/touch/web -> INTENT PROCESSOR -> AI AGENT (Ollama)
  -> MISSION PLANNER -> NAVIGATION/PERCEPTION
  -> DETERMINISTIC CONTROLLER -> SAFETY GATE -> ESP32 -> L298N -> motors
```

The AI never writes motors or GPIO. Every motion is a typed `MotorCommand`
produced by `app.safety.controller`, vetted by `app.safety.gate`, and encoded
by `app.communication.protocol` for the ESP32, which clamps and approves
independently, and stops under its own watchdog.