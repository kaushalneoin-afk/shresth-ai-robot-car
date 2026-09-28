# ESP32 Firmware — wiring, flash, bench protocol

> **Status: BENCH IN PROGRESS.** The firmware is REAL on the bench ESP32-S3
> (flashed at `esp32:esp32:esp32s3:CDCOnBoot=cdc`), and bench steps 2, 3, 6 and
> the serial part of 7 are verified (see `docs/HARDWARE_BASELINE.md`). Pin
> numbers come from `configs/hardware.yaml` + generated `config/wiring.h`;
> electrically-verified status is recorded in `HARDWARE_BASELINE.md`.

## 1. Firmware layout

See `esp32/README.md`. Portability rule: all logic in `src/` is pure C++17
behind `pie::Hal`; `arduino/` is the only Arduino-touching glue; `robot_car.ino`
wires them together. Config comes from generated `config/wiring.h` +
`config/runtime.h` (regenerate with `scripts/gen_fw_config.py`).

## 2. Pin map (configs/hardware.yaml — bench-verified status below)

Current values are echoed back by the firmware as `diag PINS`:
`m12,13,14,8,10,11 s4,16,18,21,6,17,5,7 a9 e1 l2`.
Board reality (ESP32-S3 N16R8, user-inspected header): GPIO26/32/33/35 are NOT
exposed on the header and GPIO15 is not exposed, so the map was remapped to
exposed pins only; GPIO19/20 (USB) and 0/3/43/44 (straps / UART0) stay free.
See `docs/HARDWARE_BASELINE.md` for the verified/unverified split.

| Role | ESP32 pin | Notes |
| --- | --- | --- |
| L298N ENA (left PWM) | 12 | OUT, LEDC @ 1 kHz; pin proven stable |
| L298N IN1 / IN2 (left) | 13 / 14 | OUT; proven stable |
| L298N ENB (right PWM) | 8 | OUT, LEDC @ 1 kHz; NEW (motor-bench step 5) |
| L298N IN3 / IN4 (right) | 10 / 11 | OUT; NEW pins, UNVERIFIED (motor-bench step 5) |
| HC-SR04 trig (FL, FC, FR, rear) | 4, 16, 18, 21 | OUT; 4 NEW, 16/18/21 driven all session, no crash |
| HC-SR04 echo (FL, FC, FR, rear) | 6, 17, 5, 7 | IN, **3.3 V only** (keep echo divider); 6 NEW, 17/5/7 stable |
| Battery ADC | 9 | IN, divider to <= 3.3 V; fullscale/divider UNVERIFIED |
| E-stop button | 1 | IN, pull-up, active low; frame path verified, button NEW/UNVERIFIED |
| Status LED | 2 | OUT, blink verified logic-side |
| UART (Pi) | USB-CDC | 115200 8N1 on `/dev/ttyACM0` (bench) |

L298N notes:

- Direction per side: INx high + INy low = forward, reversed = reverse.
- STOP (duty 0): both IN low (coast). BRAKE: both IN high (fast stop).
- The firmware never outputs a duty outside [-100, 100]; the ESP32 clamps its
  OWN copy of every value regardless of what the Pi sent.

HC-SR04 echo **MUST** be divided to 3.3 V before reaching the ESP32 pin.
The ECHO line idles at 5 V high; connecting it raw to an ESP32 GPIO damages the
GPIO. Use a two-resistor divider from the echo signal to GND (e.g. 1 k / 2 k /
3 x: R_high = 1K, R_low = 2K puts 5 V -> 3.33 V: verify with a multimeter and
record the actual values in HARDWARE_BASELINE.md). The firmware also delays 2 us
and pulls the echo pin LOW before `pulseIn`, and measures ONE sensor at a time
with a 20 ms settle window to prevent cross-talk.

Battery ADC: the ESP32 sees at most 3.3 V. The divider ratio is
`battery_divider_x100` (default 200 = 2.00x) and full-scale is
`battery_adc_fullscale_mv` (default 3300). **Both are UNVERIFIED guesswork and
MUST be calibrated with a multimeter** — with the current defaults a real
7.4 V pack would read clamped at 6.6 V (permanently LOW). Update
`configs/hardware.yaml` + regenerate.

## 3. Safety contract (implemented)

Order inside `RobotBrain::loop()`:

1. battery sample (every 100 ms, EMA-smoothed);
2. sonar tick (one sensor per loop turn);
3. **safety evaluation + brake** (BEFORE commands, so holds apply to the next
   frame);
4. drain UART + dispatch (heartbeat/e-stop/reset/motor/polls/telemetry/diag);
5. safety evaluation + brake again (button e-stop, changed state).

Holds (any active -> motors braked, non-brake MOTOR frames NACKed):

| Hold | Behavior |
| --- | --- |
| E-stop (frame or button) | LATCHED until RESET frame; brake ACKed always |
| Heartbeat watchdog | motor movement refused until a heartbeat arrives; re-latches after 2 s without one |
| Obstacle (sonar <= 15 cm) | LEVEL-triggered, auto-recover; NACK while active |
| Battery critical (<= 6.2 V default) | LEVEL-triggered hold |

STATUS bit layout: see `docs/ESP32_PROTOCOL.md` (firmware always sets
`POWERED_ON`, and `SONAR_FAULT` while fewer than 4 sensors are valid).

## 4. DIAG commands (ESP32-side reference)

| Subcommand | Code | Reply (ASCII, <= 59 bytes) |
| --- | --- | --- |
| INFO | 0x01 | `piebot-esp32 2.0.0; uptime_ms=<ms>; crc=<n> frm=<n>` |
| PINS | 0x02 | `m<ena,..,in4> s<trig/echo...> a<adc> e<estop> l<led>` |
| STATS | 0x03 | `frx=<n> ce=<n> na=<n> es=<n> mo=<n>` (counters clamped) |
| WATCHDOG_CFG | 0x04 | `hb_to=<ms> obs=<cm> bav=<crit>/<low> pwm=<hz>` |
| SELF_TEST | 0x05 | `battery_mv=<n> sonar_valid=<n> halted=<yes/no>` |

Pi-side: `python scripts/esp32_diag.py --port /dev/ttyS0 diag STATS`
(or `--sim` against the simulator).

## 5. Build & flash

Dev host (Windows/Linux) — host tests only, no hardware:

    pytest tests/test_firmware_conformance.py

Pi / desktop with arduino-cli — REQUIRES the ESP32 connected:

    cd robot/esp32/firmware/robot_car
    arduino-cli compile --fqbn esp32:esp32:esp32 .
    arduino-cli upload --port /dev/ttyUSB0 --fqbn esp32:esp32:esp32 .

For a USB-connected ESP32 on the Pi the device node is typically
`/dev/ttyUSB0` (NOT `/dev/ttyS0` — that is the Pi's serial console and is not
for the ESP32 in this setup).

## 6. Bench test protocol (MANDATORY before any wheeled run)

Motors must be LIFTED OFF THE GROUND (bench/stand) for ALL of these. Record
every result in `docs/HARDWARE_BASELINE.md`.

1. **Blink/power**: upper LED blinks slowly; solid = e-stop latch active.
2. **UART bring-up**: `scripts/esp32_diag.py --port /dev/ttyUSB0 ping` -> ok;
   `status` -> flags `0x80` (POWERED_ON), uptime increasing; `diag PINS` prints
   the expected pins; `diag WATCHDOG_CFG` matches config. **[VERIFIED in-session
   over `/dev/ttyACM0`; flags also carry SONAR_FAULT + BAT low/critical until
   sonars/battery are wired]**
3. **Codec**: `diag STATS` counts `frx` growing on repeat; `crc` stays 0.
   **[VERIFIED in-session: frx grew, ce=0]**
4. **Sonar**: `diag SELF_TEST` -> `sonar_valid=4` with hands ~20 cm in front;
   `sonar` distance drops as an object approaches; obstacle stop trips below the
   configured threshold (MOTOR NACK + OBSTACLE_STOP in status). [open]
5. **Motor polarity + stop**: at low duty (< 15) confirm each motor spins the
   expected direction and `0,0` coasts; `MOTOR` with brake flag stops fast.
   [open — needs L298N + supply + LIFTED stand; also covers IN4 pin 11]
6. **Heartbeat watchdog**: run a heartbeat loop, then stop heartbeating: within
   2 s motors brake and `status` shows WATCHDOG_STOP. Resuming heartbeats
   un-gates (no reset needed). **[VERIFIED in-session: latch ~1.7 s, auto-recover]**
7. **E-stop**: press/latch e-stop (frame + physical button): motors brake,
   status ESTOP_LATCHED; MOTOR frames NACK; brake frame ACK; RESET clears.
   **[VERIFIED in-session for the frame path; physical button open]**
8. **Battery**: with a known supply, calibrate divider + fullscale so the
   reported mV matches the multimeter; record the real ratio. [open]
9. Only when 1-8 are green: brief wheeled run at low duty with hands on both
   e-stops.