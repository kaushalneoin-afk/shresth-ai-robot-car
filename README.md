# SHRESTH AI (PieBot) — Autonomous Robotics Platform

<p align="center">
  <img src="robot/assets/branding/shresth_logo.png" alt="SHRESTH AI Logo" width="96" />
</p>

<p align="center">
  <strong>Production-grade autonomous Raspberry Pi 4B + ESP32 voice-interactive robot with dual BTS7960 43A drivers, 4× HC-SR04 sonar array, local Ollama LLM, Vosk offline speech recognition, Pygame fullscreen portrait kiosk, and deterministic dual-authority <code>SafetyGate</code>.</strong>
</p>

<p align="center">
  <a href="https://github.com/kaushalneoin-afk/shresth-ai-robot-car/actions/workflows/ci.yml"><img src="https://github.com/kaushalneoin-afk/shresth-ai-robot-car/actions/workflows/ci.yml/badge.svg" alt="CI Status" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-54866A.svg" alt="MIT License" /></a>
  <img src="https://img.shields.io/badge/Python-3.10%20%7C%203.11%20%7C%203.12-3776AB?logo=python&logoColor=white" alt="Python Versions" />
  <img src="https://img.shields.io/badge/Hardware-Raspberry%20Pi%204B%20%2B%20ESP32-C51A4A?logo=raspberrypi&logoColor=white" alt="Raspberry Pi 4B + ESP32" />
  <a href="https://kaushalpandey.co.in/projects/shresth-ai-robot-car/"><img src="https://img.shields.io/badge/Live%20Demos%20%26%20Videos-kaushalpandey.co.in-F16D35" alt="Live Demo Videos" /></a>
</p>

---

<p align="center">
  <img src="docs/images/robot_front.jpeg" alt="SHRESTH AI Robot Car Front" width="32%" />
  <img src="docs/images/robot_back.jpeg" alt="SHRESTH AI Robot Car Back" width="32%" />
  <img src="docs/images/robot_top.jpeg" alt="SHRESTH AI Robot Car Top" width="32%" />
</p>

- **Live Working Videos & Engineering Showcase:** [kaushalpandey.co.in/projects/shresth-ai-robot-car](https://kaushalpandey.co.in/projects/shresth-ai-robot-car/)
- **Hardware Wiring & BOM:** [docs/HARDWARE.md](docs/HARDWARE.md)
- **Full System Architecture:** [robot/docs/ARCHITECTURE.md](robot/docs/ARCHITECTURE.md)

---

## Linux Terminal One-Command Install & GitHub CLI Plugin

Works on Ubuntu, Debian, and Raspberry Pi OS (isolated `.venv` — 100% PEP 668 compliant):

### Option 1: One-Line Linux Terminal Installer (`curl | bash`)
```bash
# Development & simulated showcase mode (no hardware required)
curl -fsSL https://raw.githubusercontent.com/kaushalneoin-afk/shresth-ai-robot-car/main/install.sh | bash

# Raspberry Pi OS hardware appliance mode with systemd units
curl -fsSL https://raw.githubusercontent.com/kaushalneoin-afk/shresth-ai-robot-car/main/install.sh | sudo bash -s -- --with-systemd --hardware
```

### Option 2: GitHub CLI (`gh`) Extension Plugin
```bash
gh extension install kaushalneoin-afk/shresth-ai-robot-car
gh shresth install
gh shresth demo
```

### Option 3: Direct Python / `pipx` Install
```bash
pip install git+https://github.com/kaushalneoin-afk/shresth-ai-robot-car.git
```

### Quick CLI Tour (Safe Simulated Mode — Zero Hardware Required)
```bash
shresth --mode dev env                                  # Show resolved runtime & configuration
shresth --mode dev diagnose                             # Run subsystem & environment health diagnostics
shresth --mode dev demo                                 # Execute safe simulated drive & SafetyGate check
shresth --mode simulation sim-nav --cycles 60 --json    # Autonomous simulated navigation telemetry
```

---

## Dual-Authority Deterministic Safety Architecture

SHRESTH AI enforces strict separation between **AI/Voice Intent** and **Physical Motor Actuation**: an LLM never touches GPIO pins or PWM duty directly.

```mermaid
flowchart LR
  Input["Voice (Vosk/ALSA) / Touch Kiosk / CLI"] --> Intent["Intent Processor"]
  Intent --> AI["Local Ollama LLM + Deterministic Router"]
  AI --> Planner["MissionPlanner & RoamingController"]
  Planner --> Ctrl["Safety Controller (MotorCommand)"]
  Ctrl --> Gate["Pi SafetyGate (Ultrasonic < Threshold / Stale / E-Stop)"]
  Gate --> Proto["Binary Framed UART Protocol (115200 baud)"]
  Proto --> ESP["ESP32 Watchdog & Clamping Firmware"]
  ESP --> Drivers["Dual BTS7960 43A H-Bridge Drivers -> 4WD Motors"]
```

### Key Engineering Capabilities
- **14-Module Core Supervisor (`shresth-core.service`):** Unified `INITIALIZING -> RUNNING -> DEGRADED -> FAILED` lifecycle with bounded backoff retries, exclusive `HardwareManager` arbitration, and persistent status socket control.
- **Deterministic Fail-Closed `SafetyGate` + ESP32 Watchdog:** Unknown, stale (`>500 ms`), or blocked sonar readings immediately halt forward motion (`SONAR_DIAG` per-sensor health checks + hardware E-stop latch).
- **Offline-First Edge Voice AI:** ALSA audio capture + PipeWire echo cancellation + Vosk streaming STT + local Ollama LLM intent routing + `espeak-ng` / optional Sarvam neural TTS fallback.
- **Fullscreen 7" HDMI Kiosk Face (`1024×600`):** Pygame animated portrait with real-time speaking lip-sync visemes, status overlays, and Plymouth boot splash branding.
- **Autonomous Roaming & Multi-Camera Vision:** `RoamingController` loop prevention paired with host-verifiable camera perception tiers and object-seek pipelines.
- **C++ Host-Testable ESP32 Firmware:** Full C++ motor, sonar, battery, and serial protocol state machine validated via mock HAL (`host_main.cpp`) + Python conformance tests.

---

## Repository Structure

```text
shresth-ai-robot-car/
├── pyproject.toml                   # PEP 621 package (`shresth` & `piebot` CLI entrypoints)
├── install.sh / uninstall.sh        # Idempotent Linux PEP-668-safe terminal installer
├── gh-shresth-ai-robot-car          # GitHub CLI (`gh extension`) Linux command plugin
├── .env.example                     # Sanitized configuration template
├── docs/
│   ├── HARDWARE.md                  # Physical wiring diagrams, BOM & robot photos
│   └── images/                      # Hardware build photographs (front, back, top, ESP32, sonar)
├── esp32/ & robot/esp32/            # C++ ESP32 firmware (`BTS7960`, `HC-SR04`, watchdog, mock HAL tests)
└── robot/
    ├── app/                         # Core Python package (ai, boot, core, safety, navigation, perception, ui, voice)
    ├── configs/                     # Validated Pydantic YAML defaults (`robot.default.yaml`, `hardware.yaml`)
    ├── deploy/ & systemd/           # Raspberry Pi OS systemd appliance service definitions
    ├── docs/                        # Architecture, modes, protocol spec & hardware baselines
    ├── scripts/                     # Setup, audio DSP, sonar calibration & diagnostic tools
    └── tests/                       # 80+ pytest suites covering safety, protocol, roaming, vision & voice
```

---

## Verification & Quality Gates

All core safety, controller, firmware protocol, roaming, watchdog, and diagnostics suites run automatically on Python `3.10`, `3.11`, and `3.12` alongside ESP32 C++ mock-HAL compilation in [GitHub Actions CI](.github/workflows/ci.yml).

```bash
# Python core safety & robotics suite
pytest robot/tests/test_safety_gate.py robot/tests/test_controller.py robot/tests/test_protocol.py \
       robot/tests/test_firmware_conformance.py robot/tests/test_roaming.py robot/tests/test_estop_recovery.py -q

# ESP32 C++ firmware host tests (Linux / g++)
g++ -std=c++17 -O2 -Irobot/esp32/firmware/robot_car/tests -Irobot/esp32/firmware/robot_car/src -Irobot/esp32/firmware/robot_car/config \
  robot/esp32/firmware/robot_car/tests/host_main.cpp robot/esp32/firmware/robot_car/tests/host_arduino_hal.cpp \
  robot/esp32/firmware/robot_car/src/*.cpp -o /tmp/esp32_host_tests && /tmp/esp32_host_tests
```

---

## Contributing, Security & License

- **Contributing:** See [CONTRIBUTING.md](CONTRIBUTING.md) & [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
- **Security & Safety Disclosures:** See [SECURITY.md](SECURITY.md) (`support@kaushalpandey.co.in`).
- **License:** Distributed under the [MIT License](LICENSE). Built by [Kaushal Pandey](https://kaushalpandey.co.in/) (`NKSTech`).
