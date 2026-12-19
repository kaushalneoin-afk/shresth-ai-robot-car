# Hardware Architecture, Wiring & Bill of Materials

> Physical robot photographs and verified pinouts from the **SHRESTH AI (PieBot)** hardware build.

<p align="center">
  <img src="images/robot_front.jpeg" alt="SHRESTH AI Front View" width="32%" />
  <img src="images/robot_back.jpeg" alt="SHRESTH AI Back View" width="32%" />
  <img src="images/robot_top.jpeg" alt="SHRESTH AI Top Wiring View" width="32%" />
</p>

## Bill of Materials (BOM)

| Subsystem | Component | Role |
| :--- | :--- | :--- |
| **Main Compute** | Raspberry Pi 4B | 14-module `shresth-core` Supervisor, Pygame Kiosk UI, Vosk STT, local Ollama / AI router, SafetyGate |
| **Safety MCU** | ESP32 DevKit | Real-time UART telemetry (`115200 baud`), PWM motor clamping, autonomous `WATCHDOG_TIMEOUT` stop |
| **Motor Drivers** | Dual BTS7960 (43A H-Bridge × 2) | Left & Right differential channels (`RPWM`, `LPWM`, shared `EN`) for 4WD chassis |
| **Ultrasonic Array** | 4× HC-SR04 Sensors | Front, Left, Right & Rear obstacle distance checks (fail-closed if `UNKNOWN` or `< stop threshold`) |
| **Vision** | USB Camera / OV5647 | Real-time landmark detection, object awareness, and hand-gesture diagnostics |
| **Display & Splash** | 7-inch HDMI Touchscreen (`1024×600`) | Fullscreen animated SHRESTH AI face kiosk + Plymouth boot splash |
| **Audio** | USB Microphone + Speaker | Full-duplex voice interaction with PipeWire echo cancellation + `espeak-ng` / optional Sarvam TTS |
| **Power** | 2S Li-Ion Pack + Buck Converter | Regulated 5V logic rail + high-current motor power rail with voltage telemetry |

## Reference Wiring Diagram

See exact firmware pin definitions in [esp32/firmware/robot_car/config/wiring.h](../robot/esp32/firmware/robot_car/config/wiring.h) and protocol framing in [robot/docs/ESP32_PROTOCOL.md](../robot/docs/ESP32_PROTOCOL.md).

<p align="center">
  <img src="images/esp32.jpeg" alt="ESP32 Controller" width="45%" />
  <img src="images/hcsr04_diagram.jpeg" alt="HC-SR04 Ultrasonic Sensor Array" width="45%" />
</p>

```text
Raspberry Pi 4B (/dev/esp32 UART 115200)
   ├── TX/RX + GND ──────► ESP32 Hardware Safety Controller
   │                         ├── Left BTS7960 (43A)  ──► Left Motors
   │                         ├── Right BTS7960 (43A) ──► Right Motors
   │                         └── 4× HC-SR04 Array    ──► Front / Left / Right / Rear
   ├── HDMI ─────────────► 7" Kiosk Display (1024x600 Animated Portrait)
   ├── CSI / USB ────────► Vision Camera
   └── USB Audio ────────► Mic + Speaker (PipeWire Echo Cancellation)
```
