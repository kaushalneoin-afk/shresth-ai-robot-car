# ESP32 firmware (robot_car)

Status: **IMPLEMENTED — SIMULATED/host-verified, NOT yet bench-verified.**

The firmware is written and its core logic (codec, watchdog, e-stop, obstacle
stop, motor contract, battery, sonar, DIAG) is covered by native host tests and
a byte-exact conformance cross-check against `app/communication/protocol.py`
(`pytest tests/test_firmware_conformance.py`). It has NOT been compiled for the
ESP32, flashed, or run with motors. Pin numbers remain UNVERIFIED proposals
until the bench checks in `docs/ESP32_FIRMWARE.md` are done.

## Layout

    firmware/robot_car/
      robot_car.ino             # Arduino entry: Serial + ArduinoHal + RobotBrain
      config/wiring.h           # AUTO-GENERATED: GPIO map (esp32-side pins)
      config/runtime.h          # AUTO-GENERATED: timing + thresholds
      arduino/arduino_hal.*     # ONLY file touching Arduino APIs
      src/                      # portable C++17 logic, fully host-testable
        hal.h                   # Hal abstraction (dev-host tests run the same code)
        frame.*                 # frame encode/decode + CRC-8/SAE-J1850 + resync
        status.*                # StatusFlags, Stats, ASCII reply builder
        motor.*                 # L298N differential drive, clamp [-100,100], brake
        sonar.*                 # sequential HC-SR04 scheduler (no cross-talk)
        battery.*               # ADC sampling + EMA + low/critical classifier
        watchdog.h              # heartbeat wall-clock (no heartbeat = no motion)
        robot.*                 # RobotBrain: protocol dispatch + safety holds
      tests/mock_hal.h          # host-test HAL (no Arduino)
      tests/host_main.cpp       # native assertions + ENC golden stream

## Regenerating config

    python scripts/gen_fw_config.py

Run after every wiring/threshold change; never edit `config/*.h` by hand.

## Building + testing (dev host)

    pytest tests/test_firmware_conformance.py   # compiles with g++, runs, checks bytes

Requires g++ (host path via `PIE_GXX` or discovered `g++`). Skipped if absent.

## Building for the ESP32 (hardware-test phase)

Requires arduino-cli on the Pi (or a desktop). Example:

    arduino-cli compile --fqbn esp32:esp32:esp32 \
      --build-property compiler.extra_flags="-DFW_" esp32/firmware/robot_car
    arduino-cli upload --port /dev/ttyUSB0 --fqbn esp32:esp32:esp32 \
      esp32/firmware/robot_car

## Hard rules enforced by the firmware

* Clamp duty to [-100, 100] independently of the Pi.
* Brake motors (both channels) whenever heartbeat is absent > timeout.
* Latch e-stop until a RESET frame; always ACK a pure-brake MOTOR frame.
* Obstacle stop is level-triggered: any sonar <= obstacle_stop_cm holds motors
  and NACKs motion until the reading clears (auto-recover, no RESET needed).
* Only ONE sonar triggered at a time, sequentially, to avoid cross-talk.
* Respond to every frame (ACK/NACK/PONG/BATTERY_RESP/SONAR_RESP/STATUS/DIAG_RESP).
* Reply seq echoes the request seq (transaction correlation).
* Bench test on a stand before any wheeled run.

See `docs/ESP32_FIRMWARE.md` for the wiring, flash, and bench-TEST protocol.