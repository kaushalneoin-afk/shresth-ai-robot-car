# ESP32 firmware (robot_car)

Status: **IMPLEMENTED — host-verified; bench-verified except the new motor path.**

The firmware is written and its core logic (codec, watchdog, e-stop, obstacle
stop, motor contract, battery, sonar, DIAG) is covered by native host tests and
a byte-exact conformance cross-check against `app/communication/protocol.py`
(`pytest tests/test_firmware_conformance.py`). It HAS been compiled and flashed
for the bench ESP32-S3 (2.3.0 on 2026-11-03) and its codec, watchdog and e-stop
paths are bench-verified; the motor path is NOT — see `docs/HARDWARE_BASELINE.md`
for the verified/unverified split per pin. The 2.4.0 BTS7960 build below has been
host-compiled and host-tested only: it has never been flashed, and its six motor
pins are UNVERIFIED against the new modules until the bench steps in
`docs/ESP32_FIRMWARE.md` §6 (5, 5a, 5b) are done.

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
        motor.*                 # BTS7960 per-side drive: clamp [-100,100], brake, latch-clear pulse
        motor_levels.h          # THE truth table: intent -> enable/RPWM/LPWM line states (header-only, host-compiled)
        sonar.*                 # sequential HC-SR04 scheduler (no cross-talk)
        battery.*               # ADC sampling + EMA + low/critical classifier
        watchdog.h              # heartbeat wall-clock (no heartbeat = no motion)
        robot.*                 # RobotBrain: protocol dispatch + safety holds
      tests/mock_hal.h          # host-test HAL (no Arduino)
      tests/host_main.cpp       # native assertions + ENC golden stream
      tests/Arduino.h           # Arduino-core stand-in: LOW/HIGH/OUTPUT #defines, 9 APIs
      tests/host_arduino_hal.cpp # compiles + runs the REAL arduino_hal.cpp, asserts raw pin levels

## Regenerating config

    python scripts/gen_fw_config.py

Run after every wiring/threshold change; never edit `config/*.h` by hand.

## Building + testing (dev host)

    pytest tests/test_firmware_conformance.py   # compiles with g++, runs, checks bytes

Requires g++ (host path via `PIE_GXX` or discovered `g++`). Skipped if absent.

Hard rule: **no identifier in `src/` may be spelled like an Arduino macro**
(`LOW`, `HIGH`, `INPUT`, `OUTPUT`, `INPUT_PULLUP`, `CHANGE`, `RISING`,
`FALLING`). The mock-HAL harness does not include `<Arduino.h>`, so a collision
compiles green on the host and fails the chip build. `Line` is `Low`/`High`/`Pwm`
for exactly this reason, and `tests/Arduino.h` re-creates the macros so
`test_arduino_hal_compiles_under_arduino_macros` keeps that true.

## Building for the ESP32 (hardware-test phase)

Requires arduino-cli on the Pi (or a desktop). The board is an **ESP32-S3
N16R8**, so the FQBN must carry `CDCOnBoot=cdc` — plain `esp32:esp32:esp32`
builds a ~290 KB binary for the wrong chip that cannot answer `/dev/ttyACM0`:

    arduino-cli compile --fqbn "esp32:esp32:esp32s3:CDCOnBoot=cdc" \
      esp32/firmware/robot_car
    arduino-cli upload --port /dev/ttyACM0 --fqbn "esp32:esp32:esp32s3:CDCOnBoot=cdc" \
      esp32/firmware/robot_car

Flashing happens **on the Pi**, not on a Windows host. Stop
`shresth-robot.service` first: it holds `/dev/ttyACM0`.

## Hard rules enforced by the firmware

* Clamp duty to [-100, 100] independently of the Pi.
* Brake motors (both channels) whenever heartbeat is absent > timeout.
* Latch e-stop until a RESET frame; always ACK a pure-brake MOTOR frame.
* Obstacle stop is level-triggered: any sonar <= obstacle_stop_cm holds motors
  and NACKs motion until the reading clears (auto-recover, no RESET needed).
* Only ONE sonar triggered at a time, sequentially, to avoid cross-talk.
* Both BTS7960 enables are driven LOW at boot, before `pinMode` makes them
  outputs, so no bootstrap glitch can arm a bridge.
* Every coast/brake -> torque transition opens with a `FW_FAULT_CLEAR_MS`
  both-enables-LOW pulse: over-temperature on this chip latches off and only a
  cycled enable releases it.
* Respond to every frame (ACK/NACK/PONG/BATTERY_RESP/SONAR_RESP/STATUS/DIAG_RESP).
* Reply seq echoes the request seq (transaction correlation).
* Bench test on a stand before any wheeled run.

See `docs/ESP32_FIRMWARE.md` for the wiring, flash, and bench-TEST protocol.