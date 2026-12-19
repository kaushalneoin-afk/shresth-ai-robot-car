# Contributing to SHRESTH AI (PieBot)

Thank you for helping improve **SHRESTH AI**! This guide covers local development, safety invariants, coding standards, and pull requests.

---

## Development Setup (No Hardware Required)

Every subsystem can be developed and tested safely on Linux, macOS, or Windows using simulated backends (`ROBOT_MODE=dev`):

```bash
git clone https://github.com/kaushalneoin-afk/shresth-ai-robot-car.git
cd shresth-ai-robot-car

python3 -m venv .venv
source .venv/bin/activate        # On Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"

# Verify CLI & simulated drive
shresth --mode dev diagnose
shresth --mode dev demo
```

Or on Linux in one command:

```bash
curl -fsSL https://raw.githubusercontent.com/kaushalneoin-afk/shresth-ai-robot-car/main/install.sh | bash
```

---

## Non-Negotiable Safety Rules

1. **AI Never Drives Hardware Directly:** Every motion intent from Ollama or voice control must pass `Intent -> MissionPlanner -> Controller -> SafetyGate -> Protocol Frame -> ESP32 Watchdog`.
2. **Fail-Closed Sensor Semantics:** Unknown, stale (`>500 ms`), or unhealthy ultrasonic (`HC-SR04`) readings must **never** permit forward drive.
3. **Zero Unattended Secrets:** Never commit `.env`, API keys (`SARVAM_API_KEY`), SSH passwords, private LAN IPs, or personal face-enrollment photos inside `robot/person/`.

---

## Running Checks & Tests

```bash
# Lint & formatting checks
ruff check robot/app robot/tests

# Core safety, controller, firmware protocol, navigation & diagnostics tests
pytest robot/tests/test_safety_gate.py robot/tests/test_controller.py robot/tests/test_protocol.py \
       robot/tests/test_firmware_conformance.py robot/tests/test_roaming.py robot/tests/test_estop_recovery.py -q
```

---

## Pull Request Workflow

1. Fork the repository and create a branch (`feat/...`, `fix/...`, or `docs/...`).
2. Follow [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`).
3. Ensure `ruff check` and safety tests pass locally before opening a PR.
4. Fill out the Pull Request template clearly, including simulated or bench verification details.
