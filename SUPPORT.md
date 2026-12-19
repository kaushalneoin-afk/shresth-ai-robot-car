# Support & Troubleshooting

Need help setting up **SHRESTH AI (PieBot)** in simulation or on your Raspberry Pi 4B + ESP32 chassis?

## Documentation Resources

- **System Architecture:** [robot/docs/ARCHITECTURE.md](robot/docs/ARCHITECTURE.md)
- **Hardware Wiring & BOM:** [docs/HARDWARE.md](docs/HARDWARE.md)
- **Operating Modes (`dev`, `simulation`, `hardware-test`):** [robot/docs/MODES.md](robot/docs/MODES.md)
- **ESP32 Serial Frame Protocol:** [robot/docs/ESP32_PROTOCOL.md](robot/docs/ESP32_PROTOCOL.md)
- **Project Live Demo & Videos:** [kaushalpandey.co.in/projects/shresth-ai-robot-car](https://kaushalpandey.co.in/projects/shresth-ai-robot-car/)

## Quick Self-Diagnostics

```bash
shresth --mode dev env
shresth --mode dev diagnose
```

## Opening an Issue

- Use **Bug Report** for software regressions (attach `shresth diagnose` output, never raw passwords or LAN credentials).
- Use **Hardware & Wiring Inquiry** for BTS7960, ESP32 UART, HC-SR04, camera, or ALSA/PipeWire audio questions.
- Contact maintainer directly at **support@kaushalpandey.co.in** for academic, collaboration, or engineering inquiries.
