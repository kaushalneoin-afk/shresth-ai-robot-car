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
`m12,13,14,15,10,11 s4,16,18,21,6,17,5,7 a9 e1 l2`.
The `m` field is **enable, RPWM, LPWM per side** — left first, then right. That
order is the wiring contract: `test_simulator_diag_pins_matches_generated_wiring`
compares the string against generated `config/wiring.h`, so a chip that answers a
different order is a chip that was flashed from a different config.
Board reality (ESP32-S3 N16R8, operator-inspected header): GPIO26/32/33/35 are
NOT exposed on this board; **GPIO15 IS exposed and is in use for the right
module's enable** — the earlier note claiming 15 was unexposed is what pushed
ENB onto GPIO 8, and GPIO 8 is not free either (a sensor on the bench, operator
report 2026-11-17, UNVERIFIED). GPIO19/20 (USB) and 0/3/45/46 (straps) stay
free; 43/44 are UART0 to the Pi. `Esp32ConfigHw` now refuses a config that
claims a strap pin, GPIO 8, or any pin twice.
See `docs/HARDWARE_BASELINE.md` for the verified/unverified split.

| Role | ESP32 pin | Notes |
| --- | --- | --- |
| BTS7960 LEFT enable (R_EN + L_EN joined) | 12 | OUT; held LOW at boot before `pinMode`. **UNVERIFIED against the new module** |
| BTS7960 LEFT RPWM / LPWM | 13 / 14 | OUT, LEDC @ 1 kHz; 13/14 proven stable on the old driver, reflash needed before they mean anything here |
| BTS7960 RIGHT enable (R_EN + L_EN joined) | 15 | OUT; held LOW at boot. **NEW, UNVERIFIED** |
| BTS7960 RIGHT RPWM / LPWM | 10 / 11 | OUT, LEDC @ 1 kHz; **NEW, UNVERIFIED** |
| HC-SR04 trig (FL, FC, FR, rear) | 4, 16, 18, 21 | OUT; 4 NEW, 16/18/21 driven all session, no crash |
| HC-SR04 echo (FL, FC, FR, rear) | 6, 17, 5, 7 | IN, **3.3 V only** (keep echo divider); 6 NEW, 17/5/7 stable |
| Battery ADC | 9 | IN, divider to <= 3.3 V; fullscale/divider UNVERIFIED |
| E-stop button | 1 | IN, pull-up, active low; frame path verified, button NEW/UNVERIFIED |
| Status LED | 2 | OUT, blink verified logic-side |
| UART (Pi) | USB-CDC | 115200 8N1 on `/dev/ttyACM0` (bench) |

BTS7960 notes (`src/motor_levels.h` is the authority; it is header-only so the
host test harness compiles and asserts this table, which the L298N mapping never
was):

| Enable | RPWM | LPWM | Module |
| --- | --- | --- | --- |
| 0 | 0 | 0 | unarmed / high-Z — also the ONLY state that releases a latched over-temperature |
| 1 | 0 | 0 | coast |
| 1 | PWM(d) | 0 | forward at duty d |
| 1 | 0 | PWM(d) | reverse at duty d |
| 1 | 1 | 1 | brake (slow decay) |

- The duty rides RPWM/LPWM, **never** the enable. All three lines are written
  with `analogWrite(pin, 0 | duty*scale | PWM_RANGE)` so there is one write path.
- **BRAKE means the enable is HIGH.** The L298N code wrote `analogWrite(en, 0)`
  with both INs HIGH, i.e. it reported a brake and performed a coast.
- Stop with duty 0 and brake=false is a coast; the safety holds use brake.
- Every coast/brake -> torque transition starts with a `FW_FAULT_CLEAR_MS` (50 ms)
  both-enables-LOW pulse, blocking, inside the frame handler. Accepted because the
  Pi's ACK timeout is 0.5 s and the chassis is standing still at a start; a pulse
  on *hold* entry was rejected (50 ms of coast on an obstacle stop).
- The firmware never outputs a duty outside [-100, 100]; the ESP32 clamps its
  OWN copy of every value regardless of what the Pi sent.
- Nothing connects to the module's VCC (see `BTS7960_DRIVE_SWAP_PLAN.md` §2.1).
  Meter VCC -> GND with the board powered and nothing attached: ~5 V is the
  onboard regulator's output and the pin stays open; 0 V / floating means it is a
  supply input, and then the 74AHC244 logic rail is missing, so STOP — the
  input thresholds in the table above are undefined without it.
- Without `R_IS`/`L_IS` current sense wired, a mid-run latched shutdown is still
  invisible: the chip ACKs and one wheel drags. Phase C of the swap plan.

HC-SR04 echo **MUST** be divided to 3.3 V before reaching the ESP32 pin.
The ECHO line idles at 5 V high; connecting it raw to an ESP32 GPIO damages the
GPIO. Use a two-resistor divider from the echo signal to GND (e.g. 1 k / 2 k /
3 x: R_high = 1K, R_low = 2K puts 5 V -> 3.33 V: verify with a multimeter and
record the actual values in HARDWARE_BASELINE.md). The firmware also delays 2 us
and pulls the echo pin LOW before `pulseIn`, and measures ONE sensor at a time
with a 20 ms settle window to prevent cross-talk.

Battery ADC: the ESP32 sees at most 3.3 V. The divider ratio is
`battery_divider_x100` and full-scale is `battery_adc_fullscale_mv`
(default 200 = 2.00x); `configs/hardware.yaml` currently declares 1 k upper +
330 lower, i.e. **403 = 4.03x** against a 3300 mV full scale. The ratio in the
yaml is a component count, not a meter reading — it is **UNVERIFIED** and MUST be
confirmed with a multimeter at the pack before any battery figure is treated as
fact. Update `configs/hardware.yaml` + regenerate.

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
`POWERED_ON`, and `SONAR_FAULT` while any sensor has never echoed since boot.

### 3.1 What `SONAR_FAULT` means (changed in 2.3.0)

An HC-SR04 that is aimed at nothing returns no echo, and the HAL cannot tell that
from an unplugged echo wire - both are `pulseIn() == 0`. Before 2.3.0 the bit
therefore meant "a beam is not echoing right now", which put the brake on the
whole chassis in an open room and made empty space indistinguishable from broken
wiring. Since 2.3.0 the hold is on **liveness**: `sonar_fault_` is set while any of
the four channels has never produced an echo since the port opened, and a channel
that has proved itself once is allowed to fall silent as often as the room is
empty. The wire is unchanged - an empty beam still travels as `0xFFFF` with its
validity bit clear, because inventing a distance would be a fabrication - and the
Pi maps the same rule into `RealUltrasonic`, which publishes 400 cm (the sensor's
own ceiling) with `no_target` set only for a proven channel.

Limitation, stated plainly: the proof is a one-way latch for the length of the
boot. A sensor unplugged after it has echoed once will be read as an empty beam,
and no HC-SR04 on any controller can tell that apart from an empty room.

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

That file compiles the firmware core with a mock HAL **and** the real
`src/arduino_hal.cpp` against `tests/Arduino.h`, whose `LOW`/`HIGH` `#define`s
stand in for the Arduino core's. Run the host tests before you build: an
enumerator or identifier that collides with an Arduino macro compiles fine on
the host mock path and only fails as a chip build (this is how the 2.4.0 enum
`Line::LOW` reached a failed `arduino-cli compile`).

Pi — REQUIRES the ESP32 connected. `arduino-cli` lives at `$HOME/bin` and is
not on `PATH`, and the board is an **ESP32-S3 N16R8**:

    export PATH=$HOME/bin:$PATH
    arduino-cli compile --fqbn "esp32:esp32:esp32s3:CDCOnBoot=cdc" \
      --output-dir /home/krptech/piebot/esp32/firmware/staging-<ver> \
      /home/krptech/piebot/esp32/firmware/robot_car

Give the sketch path in absolute form. `~/esp32fw/robot_car` is a **stale 2.0.0
tree** that still sits on this box; building it silently produces old firmware.

A good S3 build is ~319 KB (24% of flash). `esp32:esp32:esp32` (without
`esp32s3`) builds ~290 KB for the wrong chip and cannot answer `/dev/ttyACM0` —
if you see that size, the artifact is discardable.

Then flash with esptool **directly**, not `arduino-cli upload`: `upload` has
been observed reusing a stale build cache and writing a binary that does not
match the source. Stop the service first because it holds the port.

    sudo systemctl stop shresth-robot.service
    ~/.arduino15/packages/esp32/tools/esptool_py/5.3.1/esptool --chip esp32s3 \
      --port /dev/ttyACM0 --baud 460800 write_flash 0x10000 \
      /home/krptech/piebot/esp32/firmware/staging-<ver>/robot_car.ino.bin
    sudo systemctl start shresth-robot.service

Expect `Hash of data verified` and `Hard resetting via RTS pin...`. Verify the
chip and not the build log — with the service stopped, `diag INFO` must show
the new version and `diag PINS` must show `m12,13,14,15,10,11`:

    ./venv/bin/python scripts/esp32_diag.py --port /dev/ttyACM0 diag INFO
    ./venv/bin/python scripts/esp32_diag.py --port /dev/ttyACM0 diag PINS

The Pi-side device node is USB-CDC `/dev/ttyACM0` (`/dev/esp32` is a symlink to
it, and it is what the running service opens). `/dev/ttyS0` is the Pi's serial
console and is not this link, whatever `controller.uart_port` claims.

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
5. **Motor polarity + stop**: at low duty (< 15) confirm each side spins the
   expected direction and `0,0` coasts; `MOTOR` with brake flag stops fast
   **and the module stays powered** — brake now holds the enable HIGH, which is
   the observable difference from the L298N build.
   [open — needs BTS7960 + supply + LIFTED stand]
5a. **Enable truth before wheels**: with the stand still lifted and each module's
   EN measured at the header, confirm 12/15 go LOW at boot (before `pinMode`) and
   that the first torque frame opens with the 50 ms `FW_FAULT_CLEAR_MS` pulse —
   both enables drop, then both rise. The pulse is the only recovery from a
   latched over-temperature, so a side that never repeats a start never proves it
   can recover. [open — NEW with 2.4.0]
5b. **Logic levels**: meter HIGH at 13/14/12 and 10/11/15 **at the module header**,
   not at the ESP32 pin. Accept > 3.7 V. Below that, the 74AHC244's VIH at a 5 V
   rail (~3.25 V) is not met by the ESP32-S3's VOH and commands will be
   half-understood — the fix is a 5 V 74AHCT buffer, never a resistor divider.
   [open — NEW with 2.4.0, gates 5]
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