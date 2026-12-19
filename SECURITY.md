# Security & Safety Disclosure Policy

Because **SHRESTH AI** controls physical 43A dual H-bridge motor drivers (`BTS7960`), onboard sensors, and Linux systemd daemons, security vulnerabilities and safety regressions are treated with top priority.

## Supported Versions

| Version | Supported | Notes |
| :--- | :--- | :--- |
| `2.4.x` (`main`) | Yes | Active maintenance & safety patches |
| `< 2.4.0` | No | Upgrade to `main` |

## Reporting a Vulnerability or Safety Bypass

Please **do not** open a public GitHub issue for security vulnerabilities or SafetyGate bypasses. Instead:

- Email **support@kaushalpandey.co.in** with `[SECURITY] shresth-ai-robot-car` in the subject line, **or**
- Open a private draft via **GitHub Security Advisories** (`Security -> Advisories -> New draft advisory`).

Include:
1. Reproduction steps or proof-of-concept input
2. Affected module (`app/safety/`, `esp32/firmware/`, `app/voice/`, or `install.sh`)
3. Hardware/simulation environment (`dev`, `simulation`, `vision-only`, or `hardware-test`)

We acknowledge security reports within **48 hours** and aim to release a verified fix within **7 days**.

## Operational Security Rules

- Keep `SARVAM_API_KEY` and SSH credentials outside version control (`/etc/shresth-ai/env`, mode `0600`).
- Local Ollama (`127.0.0.1:11434`) and Vosk run completely offline; never bind internal daemon ports to `0.0.0.0` without firewall rules.
- `SafetyGate` and ESP32 watchdog thresholds enforce hardware clamping independently of LLM output.
