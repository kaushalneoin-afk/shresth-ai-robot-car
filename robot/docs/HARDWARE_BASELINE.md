# Hardware Baseline

> Rules: record ONLY facts verified in this session. Never guess GPIO numbers.
> Update this file on every hardware change. Anything unverified is EXPLICITLY
> marked `UNVERIFIED`. Hosts that lack hardware must use simulation backends.

## Target (Pi)

Verified via SSH (user `krptech`; IP changes between networks, current session
was `10.199.149.245`):

| Fact | Value | Source |
| --- | --- | --- |
| Model | Raspberry Pi 4 Model B Rev 1.5 | `/proc/device-tree/model` |
| SoC / arch | aarch64 | `uname -m` |
| Hostname | `KRPtech` | `hostname` |
| IP (current session) | `10.199.149.245` | session-verified (`10.24.138.245` was the previous session) |
| OS | Debian (trixie lineage), Linux aarch64 | `uname -r` |
| Serial console UART | `/dev/ttyS0` (as `serial0`), held by console/agetty | `ls /dev/serial*` |
| GPIO chips | `gpiochip0`, `gpiochip1`, `gpiochip4` | `/dev/gpiochip*` |
| Power supply | none detected on the PCM bus | `/sys/class/power_supply` |
| ESP32 | **PRESENT**: `303a:1001 Espressif USB JTAG/serial debug unit` at `/dev/ttyACM0` | `lsusb` |
| Motors / L298N | **ELECTRICALLY CONNECTED AND DRIVEN** — see "Motor bench" below | bench, session 2026-09-28 |
| L298N jumpers | ENA and ENB jumper caps **removed** (PWM driven by ESP32) | user-confirmed |
| L298N supply | separate battery feed; L298N GND bonded to ESP32 GND | user-confirmed |
| Battery sense network | battery+ -> 1k -> GPIO9 tap -> 330 -> battery- ; second 330 unused | user-confirmed wiring |
| arduino-cli | installed at `/home/krptech/bin/arduino-cli`; ESP32 core 3.3.11 | session |
| Upload note | upload syncs WITHOUT holding BOOT when the current firmware is healthy | session |
| USB-CDC cable | **the bench USB cable was faulty** — a minimal echo sketch also produced 0 bytes through it; swapping the cable restored all comms | A/B test + cable swap |

## ESP32 module (bench-verified, session `2026-09-28`)

| Fact | Value | Source |
| --- | --- | --- |
| Chip | ESP32-S3 (`ESP-ROM:esp32s3-20210327`) | ROM banner |
| USB interface | USB-Serial/JTAG (CDC) on `/dev/ttyACM0` | `lsusb` product string |
| FQBN flashed | `esp32:esp32:esp32s3:CDCOnBoot=cdc` | arduino-cli upload log |
| Firmware | `piebot-esp32 2.0.0`, 318672 bytes at `0x10000` | upload log, `Hash of data verified` |
| Config-reported pins | motors `12,13,14,8,10,11`; sonars `t4,16,18,21 e6,17,5,7`; adc `9`; estop `1`; led `2` | DIAG PINS (config echo, not electrical) |
| Battery divider | `battery_divider_x100: 403` (1k/330 => 4.03x) | configs + DIAG, user wiring |
| Reported battery | 7200-7355 mV across the session, stable +/- 4 mV | DIAG SELF_TEST / BATTERY_RESP |

Bench protocol results so far (docs/ESP32_FIRMWARE.md):
`ping/status/codec` (steps 2-3) OK; heartbeat watchdog (step 6) OK, stops
during feeding are clear, re-latches ~1.7s after heartbeats cease (2s config),
auto-recovers on heartbeat; frame e-stop (step 7, serial part) OK: FT_ESTOP
latches, FT_RESET clears, motion NACKed while latched, brake frame always ACKed.

### Motor bench (session 2026-09-28, wheels LIFTED, motor power on)

Scripts on the Pi under `scripts/`: `bench4.py` (duty 5), `benchramp.py`
(duty 20/40 pulses), `leftrun.py` / `rightrun.py` (10 s sustained, duty 40),
`run52.py` (duty 52, 20 s), `fullspeed.py` (duty 100, 30 s with battery
cut-off abort). Every pulse/run: status gate (heartbeat healthy, no fault
flags, uptime not regressed) -> MOTOR frame -> hold -> hard brake -> status
re-check -> final brake in `finally`. No run was ever left un-braked.

| Fact | Value | Source |
| --- | --- | --- |
| duty 5 | **NO rotation observed**; faint motor beep only | user-observed |
| duty 20 / 40 (0.4 s pulses) | **BOTH left motors ran, then BOTH right motors ran together** | user-observed |
| duty 40, 10 s, left | ran; 4 consecutive runs telemetry-identical | user + DIAG |
| duty 40, 10 s, right | ran; battery draw matched left within 3 mV | user + DIAG |
| duty 52, 20 s, left | ran and **held steady** (sag 6875 -> 6825 mV over 15 s) | DIAG per-second |
| duty 100, 30 s requested | **ABORTED BY SAFETY at 1.12 s** — see battery sag table below | DIAG |
| Telemetry | every MOTOR frame ACKed; `mo=2` on sustained runs, `mo=9`/`mo=17` on pulse runs = exact counts | DIAG STATS |
| Link integrity | `ce=0 na=0 es=0` in EVERY run this session | DIAG STATS |
| Uptime | monotonic within and across all runs; **no unexpected resets** | STATUS |
| Safety flags | `0x88` (POWERED_ON + SONAR_FAULT) throughout; no MOTOR_FAULT, no ESTOP_LATCHED | STATUS |
| Watchdog | never latched during any run — heartbeat fed every 0.35-0.4 s | STATUS |

### Battery sag vs duty (measured, this session)

Rest reading 7266-7355 mV. Sag is reproducible and scales with duty:

| Duty | Duration | Battery under load | Sag | Outcome |
| --- | --- | --- | --- | --- |
| 40 | 10 s | 7076-7108 mV | ~230 mV | held steady |
| 52 | 20 s | 6825-6875 mV | ~450 mV | held steady |
| 100 | 30 s (requested) | **6330 mV at t+0.99 s** | **~936 mV, instant** | **`BATTERY_LOW` (0x98) -> aborted at 1.12 s** |

**Finding: the pack cannot support full speed.** The battery collapsed 936 mV
within one second at duty 100, crossing the 6600 mV caution threshold, and the
firmware's own cut-off stopped the run. The requested 30 s full-speed run is
physically not achievable on this hardware. Sag scaled roughly linearly to duty
52, where the driver held a stable steady state, so the top of the usable range
is a **supply limit (pack + wiring), not an obvious L298N failure** — the
driver managed duty 52 for 20 s without fault. No multimeter is available, so
pack internal resistance and supply wire gauge remain UNVERIFIED.

`UNVERIFIED` in the motor bench: rotation **direction** correctness per command
(user confirmed motion, not per-direction verdicts), per-motor individuation
(both motors of a side always moved together; nothing isolated one motor from
its mate), the "motors run on connecting GPIO9" observation, the user-reported
"one motor running too slow" (asymmetry consistent with two motors in parallel
fighting on one channel; full speed HID this rather than revealing it, since
the fast motor dominates and the slow one free-wheels), whether any motor kept
rotating after the brake frame, and motor-stall current vs the L298N
2 A/channel limit.

Still open: sonar wiring + hands (step 4), **physical e-stop button NOT
INSTALLED (see above)**, multimeter battery calibration (step 8), supply-wiring
current check, wheeled run (step 9).

### Board pin conflicts discovered this session (hardware truth)

| GPIO | Status | Evidence |
| --- | --- | --- |
| 19, 20 | **NOT usable** — USB-D-/D+ of the USB-Serial/JTAG | driving GPIO19 killed USB link; rewire away from pins 19/20 |
| 27 | **NOT usable** — pinMode(27, OUTPUT) crashes/panics the chip (reset loop, uptime resets, USB re-enumerates) | isolated: p27 sketch crash-loops; p26/p15/p2/each other pin stable alone |
| 0, 3, 45, 46 | strapping pins (documented) | datasheet, not electrically tested |
| 2, 12, 13, 14, 15, 26 | stable as OUTPUT (individual sketches) | p1/p2a/p26/p15 + long uptime runs |
| 32, 16, 18, 21, 33, 17, 5, 7 | driven every loop tick as sonar trig/echo all session, no crash | continuous uptime, sonar tick active (no sensors attached) |
| 35 | read as INPUT_PULLUP all session, no crash | continuous uptime |
| 9 | read as ADC all session, no crash (floating = ~0mV) | continuous uptime, battery None |

### Final board map (user-approved remap, ESP32-S3 N16R8)

Driven purely from `configs/hardware.yaml` (edited) -> regenerated `wiring.h`.
Motors `m12,13,14,8,10,11`; sonars `t4,16,18,21 e6,17,5,7`; adc `9`; estop `1`;
led `2`. Motivations: GPIO26/32/33/35 are NOT wired to this board's header and
GPIO15 is not exposed, so ENB 26->8, IN3 15->10, front-left 32/33->4/6 and
es-top 35->1 were required; GPIO19/20 remain forbidden (USB), as do 0/3/43/44
(straps / UART0). Endianness of ENA/ENB PWM duty is unchanged.

Bench status after remap: the previously-verified GPIOs that survived the map
(12, 13, 14, 16, 17, 18, 21, 5, 7, 9, 2) retain their prior evidence. GPIO
8 (ENB PWM), 10 (IN3), 11 (IN4) and 1 (e-stop input) — **8/10/11 are now
bench-verified** (both right motors moved on command). GPIO 4/6 (front-left
sonar) and 1 (e-stop button) remain NEW pending sonar step 4 / button step 7.

`GPIO11` (IN4) is **now verified on the bench**: it drove the right-side H-bridge
input together with ENB(8)/IN3(10) and both right motors moved. Pins in the 26-37
range remain suspect on this module but none are in the active map.

### Open anomaly: motors run on connecting GPIO9

Observed by the user: connecting the battery-divider tap to GPIO9 causes motors
to run. Firmware source has **no path** from GPIO9 to any motor pin — GPIO9 is
only read by `analogRead(FW_BATTERY_ADC_PIN)` in `arduino_hal.cpp`. Treated as a
physical/electrical coupling (L298N enable floating while the chip is in
reset/hung, plus a ~1.8 V tap near the enable rail) and remains **UNRESOLVED**.
Re-verify after the next power cycle with ENA/ENB jumpers confirmed removed.

### Serial quirk

Opening `/dev/ttyACM0` asserts DTR which (via USB-Serial/JTAG) resets the chip;
uptime restarts on each open. Harmless on a healthy firmware but means every new
bench connection resets the ESP32 (fresh WATCHDOG_STOP until the first
heartbeat). Arduino core panic traces go to UART0 (GPIO43/44), NOT the USB port,
so crash-loop firmware looks like "ROM boot banner + silence".

## Wiring (configs/hardware.yaml)

All pin numbers are the config single-source. Bench verification is in progress;
the electrically-verified set is listed above, everything else UNVERIFIED until
it is driven on hardware.

| Role | Pin (config) | Status |
| --- | --- | --- |
| L298N ENA/IN1/IN2 | 12/13/14 | **driven and verified**: both left motors moved on command at duty 20/40/52 |
| L298N ENB/IN3/IN4 | 8/10/11 | **driven and verified**: both right motors moved on command at duty 20/40 |
| Front-left/center/right HC-SR04 | trig 4/16/18, echo 6/17/5 | center/right pins safe; front-left 4/6 NEW (unverified until step 4); sensors + 3.3V dividers UNVERIFIED |
| Rear HC-SR04 | trig 21, echo 7 | pins safe; sensor UNVERIFIED |
| Battery ADC | 9 | divider 1k/330 wired, `battery_divider_x100: 403`; firmware reports 7.2-7.4 V; **no multimeter cross-check** |
| E-stop button | 1 | **NOT INSTALLED** — no physical button wired to GPIO1 (user-confirmed). Frame-based e-stop path verified only. See "Physical e-stop" below. |
| Status LED | 2 | pin safe; LED blink observed logic-side only |

### Physical e-stop — NOT INSTALLED / NOT VERIFIED

**No physical e-stop button exists on the build.** Nothing is wired to GPIO1.
The pin is configured `INPUT_PULLUP` and the firmware reads it **active low**
(`arduino_hal.cpp:18,102`; latch in `robot.cpp:58-62`). Because the input floats
high, the firmware never observes a press.

A press test was attempted before this was confirmed; it returned **no press
detected**, `es=0` in DIAG STATS, and a MOTOR frame issued during the "press"
window was **ACCEPTED rather than NACKed**. That is the expected result for an
unconnected pin and is not a firmware defect, but it means:

- **The physical e-stop is NOT a working safety device.** Do not rely on it.
- GPIO1 remains reserved for the future button; **the GPIO map is unchanged**.
- Only the **frame-based** e-stop (`FT_ESTOP`) is functional, and it is verified:
  it latches, `FT_RESET` clears it, motion is NACKed while latched, and the
  brake frame is always ACKed.
- Latching semantics for the future button: **release alone does not clear the
  latch**; recovery requires a `FT_RESET` frame (`robot.cpp:199`).

To close this item: install a button with one leg on **GPIO1** and the other on
**GND** (not 3.3 V), then re-run the press test. Expected pass criteria are
`SF_ESTOP_LATCHED` set on press, MOTOR NACKed while latched, and a successful
`FT_RESET` recovery. Until then the robot has **no physical emergency stop**.

## Known conflict

`/dev/ttyS0` is owned by the Pi's serial console (agetty). Wiring the ESP32 to
`serial0` needs the console login disabled (raspi-config) — do NOT modify system
services without explicit permission. Bench currently uses the USB-CDC link.

## What is simulated here

Every value produced without the real hardware (any mode except hardware-test)
must carry `simulated=True` or the text `SIMULATED` and be treated as **not
hardware truth**.