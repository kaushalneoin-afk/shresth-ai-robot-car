# Changelog

All notable changes to **SHRESTH AI (PieBot)** are documented in this file.

## [2.4.1] — 2026-12-19 (Open-Source Release)
### Added
- Root PEP 621 packaging (`pyproject.toml`) exposing global `shresth` and `piebot` Linux CLI entrypoints.
- Idempotent PEP-668-safe Linux installer (`install.sh`, `uninstall.sh`) with `--with-systemd` appliance mode.
- Native GitHub CLI plugin (`gh-shresth-ai-robot-car`) supporting `gh shresth install`, `demo`, `diagnose`, `sim-nav`, and `status`.
- Full open-source governance suite (`CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, `SUPPORT.md`, Issue/PR templates, `CODEOWNERS`, Dependabot, GitHub Actions CI).
- Hardware photography & full wiring specification in `docs/HARDWARE.md`.

### Changed
- Sanitized remote SSH helper defaults (`robot/scripts/sshpi.py`, `bootstrap_ssh_key.ps1`) to rely on environment variables cleanly without private LAN assumptions.
- Excluded runtime logs and personal biometric enrollment photos from repository tracking while keeping empty placeholders.

## Earlier Hardware & Software Milestones (Preserved in Git History)
- **BTS7960 Dual Driver Verification:** Verified dual 43A BTS7960 pinout (`wiring.h`) and ground-load starting profile (`0.4 s` right-side lead, `200 duty/s` ramp).
- **Unified SHRESTH AI Core Supervisor (`shresth-core.service`):** 14 managed subsystems with bounded restart backoff, `CommandArbiter`, and `HardwareManager` exclusive resource locking.
- **Fullscreen Kiosk UI & Voice Integration:** Animated Pygame face portrait on 7" HDMI display with lip-sync visemes, Plymouth splash screen, Vosk offline STT, and local Ollama LLM intent routing.
- **Phases 9–15:** Autonomous mission queue & `RoamingController`, persistent robot memory, offline-first diagnostics (`robot_doctor.py`), and 30-test physical validation harness.
