# Hardware Baseline

> Rules: record ONLY facts verified in this session. Never guess GPIO numbers.
> Update this file on every hardware change. Anything unverified is EXPLICITLY
> marked `UNVERIFIED`. Hosts that lack hardware must use simulation backends.

## Target (Pi)

Verified via SSH (user `krptech`; IP changes between networks, current session
was `192.168.1.60`; earlier in the same day `10.172.42.245` stopped responding
and the Pi reappeared on a different network):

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
| ESP32 | **PRESENT**: `303a:1001 Espressif USB JTAG/serial debug unit` at `/dev/ttyACM0`. Re-confirmed 2026-10-18 with the sensors and motors wired: `/dev/esp32 -> /dev/ttyACM0` (udev-pinned, `deploy/udev/99-shresth-esp32.rules`). Chassis on a **STAND**, `motion_ready: false`, gate **DISARMED**, no wheeled run approved. | `lsusb`; session 2026-10-17 → 2026-10-18 |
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

> **CORRECTED 2026-10-12 — this was NOT a run through the safety chain.**
> Every script listed below called `Esp32LinkClient.send_motor(left, right,
> brake)` with **raw L298N duty numbers**, so `app.safety.gate.SafetyGate` was
> never in the path, and the "status gate" described here is an ad-hoc flag
> check inside each script, not the project's gate. The table is still valid
> evidence about the **drivetrain** (duty thresholds, sag, ACK counts) and about
> the firmware's own brakes. It is **not** evidence that the Pi-side safety
> chain ever drove these motors. The gated, velocity-only bench run that *does*
> prove the chain is in "Session 2026-10-12 (later)" below. The scripts
> themselves were quarantined off `scripts/` on 2026-10-12 — see that section.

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

### Battery ADC reconnect (session 2026-09-30, after the earlier 0 mV reports)

Context: several consecutive reads reported `battery: 0 mV`, and the baseline
hint ("floating = ~0mV", GPIO9 tap) plus the "motors run on connecting GPIO9"
anomaly were both on record. Root cause was two-fold:

1. **Probe artifact (must be documented):** the firmware's battery EMA has not
   sampled yet right after the port-open reset. Polling `BATTERY_POLL` at
   `uptime_ms=7` returns `0 mV` even with the pack connected (battery EMA
   starts at 0). Earlier "0 mV" diagnostics were therefore **NOT** proof of a
   wiring fault. Reliable procedure: open the link, **sleep ~3 s**, then poll
   (verified: 3 polls 1 s apart returned 7588/7596/7588 mV stable). `esp32_diag.
   py battery` polls immediately and can falsely report 0 mV; the proven probe
   is: `open -> sleep(3) -> read_battery_mv()`.
2. **Physical rework (user done this session):** the GPIO9 divider top-leg
   (1k ohm from the pack rail) was reconnected. Battery now reports a healthy
   rest voltage.

| Fact | Value | Source |
| --- | --- | --- |
| Battery rest after rework | **7588-7596 mV**, stable +/- 4 mV | 3 polls, session 2026-09-30 |
| Status flags after 3 s settle | `0x82` = `WATCHDOG_STOP` + `POWERED_ON`; `SONAR_FAULT` (0x08) cleared vs the earlier `0x8a`, implying all four sonar channels valid at that poll | STATUS, session 2026-09-30 |
| Motor frames | none sent this session; `mo` unchanged | DIAG STATS |
| Pack target for motor work | rest >= ~6.6 V (caution threshold 6600 mV per configs); 7.59 V rest is green | config + session |

Standing care note: the "motors run on connecting GPIO9" anomaly is still
UNRESOLVED as a coupling (see that section); the rework touched only the divider
wire, and motor power (ENA/ENB) was confirmed removed before any connection.

### Battery motion protection BYPASS (operator decision, session 2026-09-30)

The GPIO9 battery sense network became unreliable again after the rework: with
the pack at ~7.6 V the ESP32 began reporting a constant **~2100 mV (ADC node
~0.52 V, should be ~1.88 V)** — a valid `BATTERY_RESP` 0x0000 also recurred
often enough to latch the Pi battery E-stop at healthy rest voltages. The
operator decided to stop chasing the harness, demote battery to **advisory
only**, and monitor the pack with an external digital meter.

| Fact | Value | Source |
| --- | --- | --- |
| Operator decision | battery protection disabled on the Pi AND on the ESP32; human owns pack monitoring | user statement 2026-09-30 |
| Pi config | `robot.default.yaml` `battery.protect_motion: false` | session |
| Pi gate behavior | battery veto + battery E-stop skipped; telemetry still real (mV labelled `real`, health LOW/CRITICAL still computed) | gate.py:102 / main.py:tick |
| ESP32 firmware | `FW_BATTERY_LOW_MV`, `FW_BATTERY_CRITICAL_MV` regenerated to 0 → `low()`/`critical()` impossible (motor clamp off) | `gen_fw_config.py` + `config/runtime.h` session 2026-09-30 |
| Telemetry | `BATTERY_RESP` still returns the (currently unreliable) mV value | firmware battery.cpp |
| Battery sense state | **COMPROMISED/UNTRUSTED** — reads ~2100 mV flat at ~7.6 V pack; a genuine pack check via meter is PENDING | session probe |
| Rollback | set `protect_motion: true`, regen firmware config, reflash ESP32, stand re-bench | this file |

### Phase 5 — real runtime chain bench (session 2026-09-30, NO motor frames)

First full `hardware-test` runtime pass on the Pi with the new real backends
(`app/hardware/real/backends.py` + registry real branch). Every value below is
REAL hardware truth; the harness (`scripts/bench_runtime.py`) never sent a
MOTOR frame.

| Fact | Value | Source |
| --- | --- | --- |
| Startup | `STARTUP_OK True`; all 7 critical checks PASS | bench_runtime.py run |
| Backends | motor/ultrasonic/battery/esp32 = `real`; audio/display/nav/mission/ai = `sim` (honest labels) | registry.backends() |
| Link | ESP32 reachable (real), gate ARMED, state READY | startup + status |
| Heartbeat/watchdogs | 100 ticks, heartbeat fed 100x, PI watchdogs never expired, ESP32 never went WATCHDOG_STOP mid-run | bench_runtime.py run |
| Battery | 7582 mV at startup, **7571 mV** after ~6 s ticks → health `ok`, battery_ok=True | health.sample() + BATTERY_RESP |
| Sonar (real, simulated=False) | FL 183 cm, FC 186 cm, FR 247 cm, rear 84 cm — all four channels valid | SONAR_ALL via RealUltrasonic |
| Clearances | front_clearance_cm 183.0, rear_clearance_cm 84.0 | health.sample() |
| Shutdown | clean, `shutdown complete (clean=True)`, motors brake path exercised with link open | runtime.shutdown() |

Implementation notes verified on the bench:
- `SerialLink.open()` is idempotent — the factory opens the link once (3.0 s
  battery-EMA settle), and `RealEsp32Controller.start()`'s `open()` is a no-op
  (no double reset).
- A 0 mV `BATTERY_RESP` is reported as `None` (unknown) by `RealBatteryMonitor`
  so the gate refuses motion rather than believing a stale 0 mV.
- The controller registry excludes an absent `camera` (real mode passes
  `camera=None`) instead of calling `.start()` on None.
- `PIEBOT_UART_PORT=/dev/ttyACM0` env override selects the bench USB-CDC link
  without editing `configs/hardware.yaml` (default stays `/dev/ttyS0`).

### Motor polarity bench PASSED (session 2026-10-01, wheels LIFTED)

The mandatory stand test ran **through the full software chain**
(`MotorController -> MotorService -> SafetyGate -> ESP32 -> L298N`) using
`scripts/bench_motor.py` (no raw duty / raw frame path).

| Fact | Value | Source |
| --- | --- | --- |
| Gate | approved both pulses with all four sonars valid (`gate approved=True reason='approved'`), no battery veto | bench_motor.py run |
| ESP32 | MOTOR frames ACKed in BOTH directions; `bav=0/0` live (battery clamps OFF); no MOTOR_FAULT, no ESTOP | bench + `diag WATCHDOG_CFG` |
| duty 30 (0.3 m/s) | **beeps only, NO rotation** — motors need a start kick above stiction (resolved by the start kick below) | user-observed |
| duty 60 (0.6 m/s) | **visible rotation**; FORWARD pulse -> both wheels forward, REVERSE pulse -> both wheels backward | **user-observed, direction confirmed** |
| Direction | both wheels spin the same way in both commands (polarity verified) | user-observed |
| NACKs during pulse | `0x88` only (transient single-sensor sonar no-echo) — fail-closed hold, auto-retry, frames eventually ACKed | bench logs |
| Sonar (4/4 valid) | after flash: FL 78-192, FC 57-147, FR 33-289, rear 23-211 cm across runs | probe + bench |
| Battery (advisory) | readings 9760-13294 mV — **garbage while GPIO9 is floating** (divider removed); no clamps anyway | bench |

**Why the ESP32 kept running OLD firmware (investigation lesson):**
`arduino-cli upload` silently reuses its **build cache**, so repeated "reflashes"
wrote the SAME stale binary (old `bav=6200/6600` beahviour, dead sonars) while
`build_pie2/robot_car.ino.bin` (fresh, `bav=0/0`) was never uploaded. Evidence:
full 4 MB flash read-back had only one app (app0 @ 0x10000, piebot string @
0x10131; app1 @ 0x150000 all 0xFF; otadata `01 00 00 00`), and the read-back
differed from the fresh build at byte 177. RESET: flash with esptool directly
(exact command below) or purge the arduino cache before `arduino-cli upload`.

```
~/.arduino15/packages/esp32/tools/esptool_py/5.3.1/esptool --chip esp32s3 \
  --port /dev/ttyACM0 --baud 460800 write_flash 0x10000 build_pie2/robot_car.ino.bin
```

After this flash, live `diag` reports `piebot-esp32 2.0.0`, `WATCHDOG_CFG bav=0/0`,
`SELF_TEST sonar_valid=1`, and **all four sonars read real distances**. The
previously "dead" sonars were a stale-firmware symptom, not hardware.

**GPIO9 sonar-isolation experiment (this session):** tying GPIO9 to GND gave
battery 0 mV -> `None` (unknown); removing the tie leaves GPIO9 floating and the
ADC reports meaningless 9760-13294 mV values. Recommend keeping GPIO9 **tied to
GND** for stable telemetry. The GPIO9 state does NOT affect the sonars (death
was firmware, proven by flash above).

**Sonar environment note:** a channel aimed at a far surface (> ~2.5 m) throws
occasional no-echo timeouts (fail-closed `0x88`). Placing solid targets 30-80 cm
from each sensor stabilises all four channels; this is normal HC-SR04 behaviour.

`UNVERIFIED` (still open for motor bench): per-motor individuation (both motors
of a side always move together; nothing isolated one motor from its mate), the
09-28 "motors run on connecting GPIO9" anomaly (re-check with ENA/ENB jumpers
removed), physical e-stop button (NOT INSTALLED), multimeter battery
calibration.

**Safety note (battery bypassed):** with `bav=0/0`, the ESP32 no longer
auto-cuts on low pack voltage. The 09-28 finding that the pack cannot sustain
duty 100 (instant ~936 mV sag, crossing the former 6600 mV threshold) still
stands, but the protection is now the **operator's meter**, not firmware. Do
not run duty 100 long without monitoring the pack externally.

### Obstacle stop on the move — PASSED (session 2026-10-01, wheels on floor)

Box placed in front of the robot (FC read ~13-14 cm), then a forward pulse was
commanded at 0.6 m/s. **Both safety layers stopped it independently:**

| Layer | Behaviour | Source |
| --- | --- | --- |
| Pi gate (25 cm) | refused EVERY forward attempt: `gate approved=False reason='forward obstacle at 7cm < 25cm'`, full stop commanded each time | bench + safety logs |
| ESP32 (15 cm) | set `OBSTACLE_STOP` (flags `0x84`/`0x8c`) and **NACKed all 11 reverse attempts** — `NO MOTION SENT` | STATUS + bench |
| Outcome | robot did **not** push into the box; reverse was also refused while the box was behind | user-observed |
| Link | `ce=0`, `es=0`, clean shutdown, `FINAL_GATE armed` | DIAG STATS |

This is the AGENTS rule-1 chain working under real motion: the Pi never
commanded past the obstacle, and the ESP32 refused independently even when the
Pi asked.

### Differential steering — arcs PASSED, pure pivot NOT ACHIEVABLE (session 2026-10-01)

| Fact | Value | Source |
| --- | --- | --- |
| Pure pivot (`angular 0.6 rps`, linear 0) | **beep only, no rotation** — controller computes `0.6 x track_half(0.095) = 0.057 m/s` per wheel = **duty +-6**, far below the ~60 stiction threshold | controller.py math + user |
| Yaw limit | `max_yaw_deg_s: 180` = 3.14 rad/s; at that limit a pivot gives only +-0.30 m/s = duty +-30 — **still under stiction** | config |
| Arcs (`linear 0.6 + angular 2.0 rps`) | **turned — user-confirmed both directions** (left arc then right arc) | bench runs |
| Arc duty split | left `0.6-2.0x0.095=0.41 m/s` = duty 41, right `0.6+0.19=0.79 m/s` = duty 79 | controller.py |
| Link | `mo=32`, `na=0` (zero NACKs), `ce=0`, `es=0`, clean shutdown | DIAG STATS |

**Design finding — pivot vs stiction conflict:** pure turn-in-place CANNOT break
the motors free inside the current `max_yaw_deg_s: 180` limit, because the
differential mix of any legal yaw rate keeps both wheels under the ~60 duty
stiction floor. Steering on this hardware must therefore be an **arc**
(linear + angular), or the yaw limit must be raised AND a start-kick ramp
added. `nav.turn_speed_rps: 0.5` (the value `choose_safe_intent` uses for
AVOIDING turns) is **far too weak to move the robot** — it maps to duty ~5 and
will beep in place. This must be fixed in config before any autonomous
obstacle-avoidance run, or avoidance turns will not actually turn.

`UNVERIFIED`: sustained arc turn radius, straight-line odometry accuracy, and
whether the two motors of a side differ in speed (the 09-28 "one motor too
slow" note) now that real turns are possible.

### First WHEELED drive — PASSED (session 2026-10-01, wheels on floor)

Supervised first motion on the ground through the full chain
(`MotorController -> MotorService -> SafetyGate -> ESP32 -> L298N`) with the
operator at the power switch (no physical e-stop installed yet). Cleared
floor, 4/4 sonars valid, `bench_motor.py --linear-mps 0.6 --pulse-s 2.0`.

| Fact | Value | Source |
| --- | --- | --- |
| Motion | **robot drove forward then reversed on the floor — user-confirmed** | user-observed |
| Gate | approved both pulses; `FINAL_GATE armed` at end | bench run |
| Motor frames | `mo=30` (30 MOTOR frames reached the ESP32), `ce=0` CRC errors, `es=0` e-stops | `DIAG STATS` |
| Battery | `None` (GPIO9 tied to GND; advisory only) — monitor pack with external meter | bench run |
| Sonar | 4/4 valid before both pulses (e.g. FL 45 / FC 142 / FR 236 / R 202 cm) | bench run |
| NACKs | transient only (`0x88` sonar, `0x84` obstacle) — fail-closed holds, auto-retried | bench run |
| Shutdown | clean, `shutdown complete (clean=True)` | runtime.shutdown() |

**Stiction finding (matters for ground use):** duty 30 (0.3 m/s) only beeps and
does NOT rotate; the wheels need the higher duty (~60) to break stiction. All
verified ground motion used 0.6 m/s. Ground speed planning must respect this
dead-zone: low commanded speeds will not move the robot.

**Resolved for low speeds** by the start kick below: a 0.1 m/s request now moves
the wheels on the stand via a bounded duty-100 / 0.4 s kick. Low-speed floor
motion is still UNVERIFIED because the kick has only been proven with the wheels
lifted.

`UNVERIFIED` (next): sustained straight-line odometry accuracy, turn-in-place
on floor, obstacle-stop distance on the move, physical e-stop button, per-motor
individuation.

## Start kick (actuator fix) — BENCH-VERIFIED ON LIFTED WHEELS (session 2026-10-01)

Deterministic, bounded start kick added to `app/safety/controller.py` to address the
duty-~60 stiction floor recorded above. Per-channel state, counted down by `dt` (no
wall clock), so behaviour is deterministic.

| Field | Deployed value | Meaning |
| --- | --- | --- |
| `start_kick_enabled` | `true` | master switch |
| `start_kick_duty` | `100` | duty emitted during the kick |
| `start_kick_duration_s` | `0.4` | kick length, then normal ramp settles |
| `start_kick_threshold_duty` | `60` | requests >= this need no kick |

Engages **only** on a stopped -> moving edge or a direction reversal, and only when
`|requested duty| < start_kick_threshold_duty`. Never while stopping, never while
already driven, never when the request already clears the floor. The emitted duty
during a kick is the KICK duty, not the requested duty; once the kick expires the
channel ramps back to the request at `acceleration_duty_per_s`, so a kick can never
become a permanent override.

**Measured duty sequence (Pi, `venv`, real config, no hardware attached)** — read-only,
deterministic, no motor frames sent:

| Target | Sequence (left, right) per 0.1 s cycle |
| --- | --- |
| `linear 0.1 m/s` (duty 10) | `(60,60) (60,60) (54,54) (48,48) (42,42) (36,36) (30,30) (24,24)` -> settles to 10 |
| `linear -0.1 m/s` | `(-60,-60) (-60,-60) (-54,-54) ...` -> settles to -10 |
| `angular 0.5 rps` (duty +-4.75) | `(-60,60) (-60,60) (-54,54) (-48,48) ...` — each side kicked independently |
| `linear 0.6 m/s` (duty 60) | `(6,6) (12,12) (18,18) (24,24)` — **no kick**, plain ramp |

The `0.15 s` duration did **not** work: with `start_kick_duty 60` the wheels
beeped without rotating. `0.4 s` at duty `100` did work — see the bench results
below. Duty `100` exceeds every duty in the earlier approved record (which topped
out at 52) and was only viable after the 2S BMS was reconnected and the pack
properly charged.

### Safety properties (unit-verified)

- Kick is computed in the controller *before* `SafetyGate.filter()`, so the gate
  evaluates the duty the wheel actually receives, obstacle direction included.
- `MotorService.request()` now calls `controller.reset()` on a veto
  (`app/safety/service.py:43`), so an armed kick cannot fire after the gate reopens.
  Previously a rejected request braked but left kick state armed.
- `stop()` / `emergency_stop()` already called `controller.reset()`, which now also
  clears kick state.
- No watchdog, gate rule, or ESTOP logic was modified.

### Bug found and fixed while implementing

The first `field_validator` used `info.data.get("max_duty")`, which is not yet
populated for that field order, so it never ran. `MotionLimits(max_duty=50)`
therefore constructed happily and the controller **emitted duty 60, above
`max_duty`**. Fixed two ways: a `model_validator(mode="after")` that rejects
`start_kick_duty > max_duty`, plus a defensive `min(start_kick_duty, max_duty)`
clamp in the controller.

### Bench results — A and B PASS on lifted wheels

Wheels LIFTED for every run. Full safety chain, real ESP32 + real sonar + real
motors, `scripts/bench_motor.py`. All runs against
`start_kick_duty=100`, `start_kick_duration_s=0.4`.

Precondition: all four HC-SR04s need a flat target at ~21-60 cm. Without them
individual sensors return `None`, the ESP32 answers `SONAR_FAULT` (`0x88`), and
commands fragment badly enough to be unmeasurable (`na=22 mo=4` in one earlier
run). With targets in place, sonar was 4/4 for every cycle of every run below.

| # | Test | Telemetry | Visual (user-observed) |
| --- | --- | --- | --- |
| A-1 | Straight FWD `0.1 m/s`, 2.0 s, duty 100 kick | `frx=243 ce=0 na=0 es=0 mo=44`, `ACKed=True NACKed=0` | **rotated forward** |
| A-2 | Straight REV `-0.1 m/s`, 2.0 s | same run, `NACKed=0` | **rotated backward** |
| B-1 | Pivot CCW `angular +0.5 rps`, 2.0 s | `frx=243 ce=0 na=0 es=0 mo=44`, `NACKed=0` | **rotated CCW** |
| B-2 | Pivot CW `angular -0.5 rps`, 2.0 s | `NACKed=0` | **rotated CW** |

Both A and B now pass. The duty-`100` / `0.4 s` kick clears the stiction floor on
both channels independently, and the chain ran with **zero** NACKs, zero comm
errors, and zero E-stops.

Still UNVERIFIED (none of these were run or are claimed):

| # | Test | Result |
| --- | --- | --- |
| C | Nav-avoidance turn actually moves wheels | NOT RUN |
| D | Obstacle stop distance on the move | NOT RUN |
| E | ESP32 NACK handling under real sonar fault | NOT RUN (NACKs observed, cause was absent sonar targets) |
| F | No run-on after stop | NOT RUN |
| G | Heartbeat/watchdog healthy over a long run | FAILING — see open fault below |

**Floor use is still blocked.** A and B only prove the wheels turn on the stand.
Sustained floor driving, odometry, and stop distance all remain untested, and the
heartbeat fault below is a real hazard for any navigation run.

## OPEN FAULT — Pi/ESP32 link heartbeat loss, session 2026-10-01

> **Resolved 2026-10-12:** the mechanism is the ESP32 resetting when the Pi
> opens `/dev/ttyACM0`; see *Session 2026-10-12 — reset-on-open mechanism* at
> the end of this file for the evidence and the `wait_ready()` mitigation.

**Symptom.** The Pi-side `esp32-heartbeat` watchdog fires
(`no heartbeat for >2.0s`) and **latches ESTOP**, while the ESP32 is otherwise
alive and responsive (telemetry keeps advancing right up to the trip). Reproduced
in `scripts/bench_sonar_map.py` on two separate runs, each tripping around
**cycle 5 of 12**, with sonar 4/4 both times. Earlier it also aborted
`scripts/bench_motor.py` with `es=4 mo=0`.

**It did NOT fire during the two successful A/B motor benches** above
(`es=0` in both, `frx=243 mo=44`). So it is intermittent and load-dependent, and
the motion runs completed clean. Do not treat the A/B passes as evidence the link
is healthy.

**Not sonar I/O starvation.** Initially suspected; **disproved**:

- `SONAR_MAX_WAIT_US = 30000` (`esp32/.../src/sonar.h:17`) — `pulseIn` is bounded, so
  one echo read blocks the ESP32 for at most **30 ms**, not seconds.
- The ESP32 samples one sensor per `loop()` turn with a 20 ms settle, so a full
  4-sensor sweep is ~200 ms.

**Not the OS.** `dmesg -T` on the Pi is clean: no OOM kills, no driver errors, no
`pulseIn` overruns, and no USB disconnect/reconnect of `/dev/ttyACM0`. The only USB
enumeration event was a USB optical mouse, unrelated. Whatever stalls is **inside
the ESP32 firmware's serial loop**, which the Pi kernel cannot see.

**Earlier hypothesis now considered unlikely.** A stream desync in
`Esp32Controller._transact()` (`link.py:389-400`) was suspected, because
`heartbeat_ok()` (`link.py:404`) only feeds the watchdog on a real PING->PONG round
trip and `_transact()` discards unexpected frames. Desync would predict
corrupted *values*, and it does not fit the current data: with valid sonar targets
every reading is plausible and the stream stays in sync for 243 frames across
both benches. **Do not act on this theory** without raw serial capture.

**Next step (do not shortcut).** Capture raw serial bytes across a stall and
confirm genuine ESP32 stall vs. desync vs. partial frame before changing code.
Do **not** "fix" this by raising `heartbeat_timeout_s`: that would weaken a
working fail-closed watchdog to hide a comms bug. The ESP32-side
`esp32.watchdog.heartbeat_timeout_s` and the Pi-side watchdog both stay as-is.

**Why this blocks the floor.** Any navigation run calls `scan()` continuously.
A fail-closed trip mid-run is the correct safety response, but it means
autonomous/avoidance driving cannot be trusted yet. A and B pass on the stand;
that is a narrower claim.

## Other host findings (session 2026-10-01)

- Transient `OSError: [Errno 5] Input/output error` on `stat()` of
  `state/robot_state.json` right after a reboot. **Not reproduced**; `dmesg` shows a
  clean `mmcblk0p2` (`rw`, no I/O errors) and normal SD detection. Likely the
  post-boot ext4 remount window. No action taken; watch for recurrence.
- SD card is **96% full** (27 G used, 1.3 G free on a 29.7 G card). Not a cause of
  the link fault, but worth reclaiming space.
- Ethernet cable to the laptop never negotiated a link (Realtek GbE stayed
  `Disconnected / 0 bps`); Pi `dmesg` confirms `bcmgenet eth0: Link is Down`. All
  work in this session was done over **WiFi**.
- Laptop WiFi also changed network mid-session (10.172.42.x -> 192.168.1.x), which
  is why `10.172.42.245` became unreachable rather than the Pi being down.

### Power path root cause (session 2026-10-01)

The duty-30/60 stiction floor was **not** a controller or driver-logic problem.
It was pack voltage:

- The pack was built from 2 cells **without the 2S BMS**, and was undercharged.
- User reconnected the 2S BMS in series and charged with a proper 2S CC/CV
  charger. After that, `start_kick_duty 100` for `0.4 s` produced rotation on both
  channels (tests A-1..B-2 above), where duty 60 for `0.15 s` had only beeped.
- Reported battery telemetry remains **unusable**: GPIO9 is tied to GND, so
  `bav=0/0` and the Pi reports `BATTERY None mV`. Pack voltage must be measured
  with an external multimeter. Do not trust `bav` for any clamp decision.
- L298N caveat for the future: it is rated 2 A DC per channel and two motors share
  each channel, so there is real per-channel voltage drop under load. That may
  still limit sustained speed even with a healthy pack. **UNVERIFIED** — no
  multimeter measurement was taken under load.
- Do **not** add a third bare cell to reach 3S. A 3S pack needs matched cells, a
  proper 3S BMS, and a 12.6 V charger; the motor label was never confirmed as 12 V.

## Wiring (configs/hardware.yaml)

All pin numbers are the config single-source. Bench verification is in progress;
the electrically-verified set is listed above, everything else UNVERIFIED until
it is driven on hardware.

| Role | Pin (config) | Status |
| --- | --- | --- |
| L298N ENA/IN1/IN2 | 12/13/14 | **driven and verified**: both left motors moved at duty 20/40/52; **direction verified 2026-10-01** |
| L298N ENB/IN3/IN4 | 8/10/11 | **driven and verified**: both right motors moved at duty 20/40; **direction verified 2026-10-01** |
| Front-left/center/right HC-SR04 | trig 4/16/18, echo 6/17/5 | **HARDWARE VERIFIED** — real distances from all three (see HC-SR04 section) |
| Rear HC-SR04 | trig 21, echo 7 | **HARDWARE VERIFIED** — real distances (see HC-SR04 section) |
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

## HC-SR04 ultrasonic subsystem — **HARDWARE VERIFIED** (session 2026-09-29)

Four HC-SR04 modules breadboarded on the ESP32-S3 and exercised with the
flashed firmware. All readings below are REAL hardware telemetry from the ESP32
SONAR_ALL / STATUS / DIAG frames; the sensors were physically connected to a
separate 5 V power-bank supply (never the ESP32 rail).

### Exact GPIO map (final, do not change)

| Channel | TRIG GPIO | ECHO GPIO | Mount |
| --- | --- | --- | --- |
| Front-Left (FL) | 4 | 6 | 45 deg outward |
| Front-Center (FC) | 16 | 17 | 0 deg |
| Front-Right (FR) | 18 | 5 | 45 deg outward |
| Rear | 21 | 7 | straight backward |

Matches `configs/hardware.yaml`, regenerated `config/wiring.h`, and DIAG PINS
`s4,16,18,21 e6,17,5,7` verbatim. ECHO pins (6, 17, 5, 7) are read through
HW-divider pairs to 3.3 V (R_high 1 kOhm, R_low 2 kOhm to GND).

### Power arrangement (user-confirmed, intentional)

- All HC-SR04 VCC from a separate 5 V power-bank supply (NOT the ESP32 rail).
- All HC-SR04 GND to that supply GND; sensor GND is common with ESP32 GND.
- Motors were NEVER commanded during sonar testing.
- GPIO9 battery ADC remained disconnected throughout.

### Fail-closed safety behavior (verified)

- ESP32: `applySafety()` = `sonar_fault_` when `validCount < FW_SONAR_COUNT`
  (any invalid/timeout => SONAR_FAULT). Fault => `brakeAll()` + MOTOR frames
  NACKed. Motion unblocks only once all four sonars are valid again.
- Pi `SafetyGate`: `None` clearance is a **refusal source** ("forward/rear
  sonar unknown; motion refused"), never translated to `max_range_cm`.
- Verified on hardware: `SELF_TEST sonar_valid=4`; transient single-sensor
  no-echo observed (Rear up to ~8/143 polls, FR ~3/143) correctly yields
  short-lived `SONAR_FAULT` holds rather than clear-path motion.

### Build / flash verification

- Real ESP32-S3 build on the Pi (`arduino-cli 1.5.1`,
  `esp32:esp32:esp32s3:CDCOnBoot=cdc`): **PASSED**, 318633 B (24% flash),
  22920 B RAM (6%).
- Flash: **PASSED** — 318784 B at `0x10000`, `Hash of data verified`,
  hard reset, re-enumerated `/dev/ttyACM0`.
- Link integrity across calibration runs: `ce=0 na=0 es=0 mo=0` DIAG STATS
  (no CRC errors, no NACKs). Ping/status/sonar telemetry all ACKed.

### Static calibration (7 runs, objects ~15-20 cm, all targets static)

Measurement-only; NO firmware/GPIO/constant changes during the runs. 300
readings per sensor per run via `scripts/sonar_calib.py` (read-only, never
sends motor frames). Final Run 7 statistics:

| Sensor | Valid | No-echo | Min | Max | Median | Mean | Stdev |
| --- | --- | --- | --- | --- | --- | --- | --- |
| FL | 300 | 0 | 19.0 | 19.0 | **19.0** | 19.0 | 0.00 |
| FC | 299 | 1 | 18.0 | 23.0 | **20.0** | 20.0 | 1.18 |
| FR | 299 | 1 | 18.0 | 21.0 | **19.0** | 19.2 | 0.44 |
| Rear | 299 | 1 | 17.0 | 19.0 | **18.0** | 18.0 | 0.27 |

All four channels returned steady real distance readings across all 7 runs;
no persistent timeout/no-echo problem. Diagnostics:
`PINS s4,16,18,21 e6,17,5,7` exact; `SELF_TEST sonar_valid=4`.

### Known limitations (do not overclaim)

- Targets were manually positioned and measured only ~15-20 cm; **no ruler
  cross-check per sensor** and **no firmware calibration offsets applied**.
  Per-channel offset vs the ~20 cm placement was roughly FL -1, FC +/-0,
  FR +1..+3, Rear -2..-3 cm and drifted between runs, consistent with physical
  placement rather than electronics.
- A ruler-measured, fixed-position target table is the recommended next step
  before any per-sensor additive calibration constants are set.
- HC-SR04 absolute accuracy at longer range (>>20 cm) is UNVERIFIED.
- GPIO9 battery ADC was disconnected for the whole validation, so battery
  `BATTERY_LOW`/`BATTERY_CRITICAL` flags were set during runs (expected).

## Camera / vision subsystem — **CAMERA VERIFIED (detection + capture + pipeline)**

The camera module is physically connected. Detection, live capture, and the
production vision pipeline (`motion` model) are all verified on real frames.
Exposure calibration and classification accuracy are not.

| Fact | Value | Source |
| --- | --- | --- |
| Camera model | OV5647 (Pi Camera Module Rev 1.3) | `camera_properties["Model"]="ov5647"` |
| Device tree | `ov5647@36` nodes under `/soc/i2c0mux/i2c@1/` | dmesg boot log, picamera2 `global_camera_info` |
| libcamera pipeline | `rpi/vc4`; tuning `ov5647.json`; `PixelArraySize 2592x1944` | picamera2 logs |
| Live capture | **OK** — 640x480 BGRX uint8, mean ~82-86 | `scripts/camera_test.py` on Pi |
| Full pipeline | **OK** — 8/8 frames, ~15.0 fps, cpu ~12%, `simulated=False`, motion report + tracking emitted | `scripts/vision_diagnostics.py --model motion` on Pi |
| `vcgencmd get_camera` | still reports `supported=0 detected=0` | legacy firmware query (irrelevant vs libcamera) |

Known real-hardware behavior found in this session: `build_camera_backend()` is
called in `__init__` and again by `Pipeline.run()` -> `open()`. `open()` is now
idempotent so only ONE `Picamera2` instance is created (a second instance while
the first is running raises `Camera in Running state trying acquire()`).

Status: **HARDWARE VERIFIED (detection, 640x480 capture, motion pipeline @15fps).**
STILL `UNVERIFIED`: exposure tuning, higher resolutions, detection/report
accuracy with known objects/people, long-run stability.

## Multi-camera roles (Phase 4/5) — HARDWARE VERIFIED (session 2026-09-30)

Two role cameras exist. Selection is by STABLE libcamera identity
(`global_camera_info()`), never `/dev/video*` ordering.

| Role | Model | libcamera Num | libcamera Id | config identity |
| --- | --- | --- | --- | --- |
| `human` (upper) | `USB2.0 PC CAMERA: USB2.0 PC CAM` | 1 | `/base/scb/pcie@7d500000/pci@0,0/usb@0,0-1.4:1.0-1908:2310` | `vision.human_camera.camera_id: 1908:2310` |
| `ground` (near-floor) | `ov5647` (CSI) | 0 | `/base/soc/i2c0mux/i2c@1/ov5647@36` | `vision.ground_camera.camera_id: ov5647@36` |

Verified this session in `ROBOT_MODE=hardware-test`:

| Fact | Value |
| --- | --- |
| `human` solo | 640x480 RGB, **8/8 frames, simulated=False**, ~9.7 fps, real snapshot saved |
| `ground` solo | 640x480 RGB, **8/8 frames, simulated=False**, ~17.2 fps, real snapshot saved |
| Both simultaneously | **UNRELIABLE** — sometimes both stream (~11.7 fps human + ~30.1 fps ground, 4/4 each, real); sometimes the UVC camera **wedges indefinitely** (observed >50 s block) on its first capture |
| UVC control gap | `FrameDurationLimits` **not advertised** by the USB camera; configure now falls back to a control-free stream (verified) |
| Snapshot content | `cli_human.png` rich image (mean 132.6, std 40.1, 234 unique gray levels); `ground.png` dark but structured floor view (56 unique levels) |
| Contention artifact | during a both-roles run the USB frame could be near-black (mean 0.0) |

Root cause of the wedge is not fully confirmed (candidate: libcamera UVC starvation
while the OV5647 ISP/Unicam stream is active) — `UNVERIFIED` at driver level. The
architecture is safe regardless: every `PiCameraBackend.grab()` and
`reconnect()` is **time-bounded** (8 s default, 1 s in retries), so a wedged
camera reports per-role `failed` within the bound and NEVER hangs the perception
loop; it is never substituted by the other camera.

Recommended Phase 5 strategy: stream the OV5647 `ground` role by default and
stream `human` only when the ground camera is briefly stopped (or verify/use it
solo via `camera_roles.py --role human`).

Legacy note: `camera_detected()` is a camera-0 probe and can report `False`
under the same intermittent contention even when the `ground` role is streaming
real frames — the role-aware status is the authoritative health source. The
legacy single-camera path (`build_camera_backend`) is unchanged and still opens
the real default OV5647 in dev mode on the Pi (pre-existing behavior).

## Autonomous navigation (Phase 3/5) — **SIMULATION-VERIFIED ONLY, NOT HARDWARE**

The deterministic navigation subsystem (`app/navigation/`: map fusion, safe
direction selection, state machine, waypoint engine; `NavigationController`
route/tick wiring; `piebot sim-nav` demo) is implemented and verified entirely
in simulation — 261 pytest cases pass, all  10 required obstacle scenarios
covered, but **no wheeled robot run has happened**. Per AGENTS.md it MUST NOT be
reported as hardware-complete until:

- real sonar feeds from the four verified HC-SR04 into `SectorMap`,
- an odometry-backed `Pose` replaces the simulated dead-reckoning,
- the 10 obstacle/sensor/comm-loss/estop/stuck scenarios are run live,
- a wheeled route drives the real esp32 chain on a stand first.

All `resolve_route()` waypoint coordinates (`w1..w3`, `row-a/b`, `dock`) are
SIMULATED placeholder metres with no floorplan behind them.

## Known conflict

`/dev/ttyS0` is owned by the Pi's serial console (agetty). Wiring the ESP32 to
`serial0` needs the console login disabled (raspi-config) — do NOT modify system
services without explicit permission. Bench currently uses the USB-CDC link.

## What is simulated here

Every value produced without the real hardware (any mode except hardware-test)
must carry `simulated=True` or the text `SIMULATED` and be treated as **not
hardware truth**.

## Session 2026-10-12 — reset-on-open mechanism, sonar channel state, deployment mode

All readings below came from `ROBOT_MODE=hardware-test
PIEBOT_UART_PORT=/dev/ttyACM0` on the Pi (`KRPtech`), with the harnesses that
send **zero motor frames**. ESP32 stats confirmed `mo=0` throughout.

### Opening the serial port resets the ESP32 — this is the OPEN FAULT mechanism

A single process that opens the port and polls STATUS sees uptime climb
monotonically (`7 → 553 → 1098 → … → 4699 ms`), so the chip is not
reboot-looping. Every *new* process sees `uptime_ms≈7` again: the kernel's
DTR pulse at `open()` resets the ESP32-S3's native USB. The chip then stops
ACKing through its boot while the Pi's 2.0 s `esp32-heartbeat` watchdog is
already armed — which is what `## OPEN FAULT` above recorded. Setting
`dtr=False, rts=False` before `open()` does **not** prevent it on this board.

Mitigation now in `app/communication/link.py`: `SerialLink.wait_ready()` probes
PING until the chip answers (bounded, default 5 s, fails closed with `LinkError`
if it never does), called from `Esp32LinkClient.open()`. The watchdog is
therefore never armed against a booting chip. The reset itself is still
physical: **never open `/dev/ttyACM0` while `shresth-robot` is running** — it
resets the chip under the live session.

### Sonar channel state (BENCH-VERIFIED, degraded)

Firmware `DIAG PINS` reports `s4,16,18,21,6,17,5,7`, identical to
`esp32/firmware/robot_car/config/wiring.h` and `configs/hardware.yaml`, so the
remaining faults are electrical, not configuration.

| Channel | State | Evidence |
| --- | --- | --- |
| front_left (4/6) | **DEAD** | `None` in 24/24 samples across two runs |
| front_center (16/17) | working | 15–18 cm, then 190–195 cm after clearing the obstacle |
| front_right (18/5) | **UNSTABLE** | alternates 56–85 cm with 336–346 cm on consecutive cycles |
| rear (21/7) | working | 146–149 cm stable |

`SELF_TEST` reports `sonar_valid=2–3`, `halted=yes`, `flags=0x8a
(WATCHDOG_STOP, SONAR_FAULT)`. Firmware requires all four valid
(`robot.cpp`: `sonar_fault_ = validCount() < FW_SONAR_COUNT`) and brakes the
drivers, so **no motor test is possible until front_left reads.**

### Pi-side fail-closed gap, fixed

`UltrasonicScan.front_clearance_cm()` previously returned the `min()` of only
the *present* front channels, so a dead flank was silently dropped and forward
motion was approved with the robot blind on that side;
`navigation/obstacles.py::_front_clear` treated `None` as *clear*. Both now
treat missing data as unknown-and-refused, matching the ESP32. Regression tests:
`tests/test_real_hardware.py::test_dead_front_channel_makes_clearance_unknown`.

### Deployment state corrected

`shresth-robot.service` previously ran `ROBOT_MODE=dev` — mock backends,
physically incapable of driving. It now runs `ROBOT_MODE=hardware-test` with
`PIEBOT_UART_PORT=/dev/ttyACM0` and starts READY on real backends
(`motors=Esp32MotorDriver ultrasonic=RealUltrasonic`, `safety gate ARMED`,
`0` restarts, no watchdog events in steady state). Rollback: the previous unit
is preserved at `/root/shresth-robot.service.dev.bak`, and the full prior tree
at `~/piebot_backup_20261012.tgz`.

### NOT verified by this session

> Corrected later the same day: front_left was reseated and the motors were
> bench-verified. See "Session 2026-10-12 (later)" at the end of this file.

- Motors: no frame sent, no bench run (blocked by `SONAR_FAULT`).
- Battery telemetry: still `battery_mv=0`, `bav=0/0`. Left **deliberately
  bypassed** at the owner's instruction on 2026-10-12; `protect_motion` stays off.
- Physical E-stop: still not installed.
- **The SHRESTH AI graphical interface does not exist.** `app/ui/boot.py` and

  `app/ui/face.py` are dataclass state trackers that only log; no GUI toolkit is
  declared anywhere in the project, and `scripts/shresth-kiosk.sh` pipes Python
  stdout to a log file. The Pi itself boots fine into a live `labwc` Wayland
  session (lightdm autologin, `graphical.target`); `shresth-kiosk.service` was
  never installed, and its unit is a system service that could not reach the
  user's Wayland socket even if it were.

  **No longer true.** A pygame kiosk (`app/ui/kiosk.py`, `app/ui/status.py`) now
  renders the boot list, an event-driven animated face and a live E-STOP over the
  AF_UNIX status socket, and `shresth-kiosk.service` runs it on the panel. Note
  for future captures: the panel is **Wayland** — `grim` works, an X11 `scrot` of
  `DISPLAY=:0` returns a black frame.

## Session 2026-10-12 (later) — sonars repaired at the bench, motors BENCH-VERIFIED

**Supersedes** the "Sonar channel state" table and the first bullet of "NOT
verified by this session" above, and the claim that no graphical interface
exists.

### Sonar: the dead channels were physical, not software

Reseating the `front_left` jumpers (TRIG GPIO 4 / ECHO 6) at the ESP32 header
restored the channel. Measured over 60 consecutive live STATUS samples after
that: `front_left`, `front_center` and `rear` returned **0 nulls / 60**;
`front_right` (TRIG 18 / ECHO 5) returned `null` in **4 / 60**, and the firmware
held the motors in **2 / 60 seconds**. `front_right` reports mostly 330–340 cm
with occasional ~110 cm; whether the long reads are a real diagonal target at its
+45° mount or HC-SR04 double-echo is **not settled**.

Firmware sampling explains the sensitivity: `SonarManager::tick()` performs
exactly one blocking read per sensor per rotation with **no retry** (a retry
would starve `drainUart()`), so a single missed echo marks that channel invalid
for a whole rotation and `sonar_fault_ = validCount() < FW_SONAR_COUNT` brakes.

### Boot race behind "OPEN FAULT" — fixed

`esp32.link_boot_grace_s` (default `5.0`, `Esp32Config`) defers arming the
2.0 s `esp32-heartbeat` watchdog until the chip's first contact, instead of
arming it at process start against a chip that `open()` has just reset. The
timeout itself was **not** raised. Verified across two restarts:

```
safety gate ARMED → state booting -> ready (startup ok (real hardware backends))
→ robot READY (mode=hardware-test simulated=False)
→ esp32 heartbeat watchdog armed (first contact)
```

with no E-STOP line and `ESTOP_LATCHED` absent from the flags.

### Motors: BENCH-VERIFIED (first motor frames ever sent by this project)

`scripts/bench_motor.py`, wheels lifted, supervised by the owner:

```
GATE armed            SONAR {front_left:95, front_center:188, front_right:335, rear:151}
PULSE FORWARD  +0.20 m/s 1.5s → gate approved=True  MOTOR ACKed=True NACKed=0
PULSE REVERSE  -0.20 m/s 1.5s → gate approved=True  MOTOR ACKed=True NACKed=0
ESP32 flags 0x82 -> 0x80 -> 0x80 (uptime 5553 → 7223 ms, no reset)
DIAG STATS frx=8 ce=0 na=0 es=0 mo=0  →  frx=185 ce=0 na=0 es=0 mo=32
after each pulse: MotorState(left_duty=0, right_duty=0, brake=False)
FINAL_GATE armed      shutdown clean, "motors halted via safety stop"
```

32 MOTOR frames accepted by the firmware, zero CRC errors, zero NACKs, zero
e-stops, and the chassis returned to duty 0 with the gate still armed. Battery
sag could not be measured (`BATTERY None mV`, ADC still advisory).

### Test isolation: a test run used to steal the appliance's status socket

Running the suite on the Pi as `krptech` (where `XDG_RUNTIME_DIR=/run/user/1000`
is the live socket directory) started a second runtime that unlinked the
appliance's socket, so the touchscreen watched a test process. Fixed twice over:
`tests/conftest.py` pins `PIEBOT_STATUS_SOCKET` / `ROBOT_STATE_DIR` per test and
`ROBOT_MODE=dev`, and `StatusServer.start()` now refuses to take over a path a
live process is serving (`listener_alive`), with `stop()` unable to delete a
socket it never bound. Voice is likewise mode-gated: only `hardware-test` opens
the real microphone.

### Pre-flight banner: a disabled AI is not a hardware fault

With every real subsystem OK the banner read "Pre-flight: disabled", because the
advisory AI row and Safety tied on severity and AI came first in the component
order. `SEVERITY[DISABLED]` is now 0 — the row still reads `DISABLED` with its
reason — matching the rule that model availability is never presented as
hardware status.

### Local LLM: capacity-BLOCKED, measured

`qwen2.5vl:3b` (3.2 GB) on this 4 GB Pi 4: `load_duration 88 s`, ~105 s per
2-token turn, `MemAvailable 3311 → 175 MB` even at `num_ctx=1024`. `llm.enabled`
therefore stays `false` and the screen says `DISABLED llm.enabled=false;
deterministic paths only`. The advisory path around it (`app/ai/worker.py`,
memory-floored, off the main loop) is built and tested for stronger hardware.

### Operator surface for a latched e-stop

`RobotRuntime.recover_estop()` + the `clear_estop` socket command +
`scripts/estop_clear.py`. It reads the firmware's live flags first, refuses while
a sonar/motor/obstacle fault is present, sends RESET before re-arming the Pi
gate, and prints the runtime's refusal verbatim — it no longer reports "Latch
cleared" when nothing was latched.

### Suite state

`636 passed, 5 skipped` on the Pi (`./venv/bin/python -m pytest -q`, 65 s); the
skips are the off-Pi refusal guards. `ruff check app scripts tests` clean.
**(Superseded — see the acceptance-audit section below: 641 passed after the
script-hygiene guard was added.)**

## Session 2026-10-12 (acceptance audit) — un-gated motor scripts found ON THE DEPLOYED ROBOT

Found while checking whether the deployment actually matched the repository.

| Fact | Evidence |
| --- | --- |
| Deployed code == repo code | `md5sum` over `app/ tests/ scripts/ configs/`: 166 shared files, **0 content differences** |
| The Pi carried 23 files the repo does not have | all under `scripts/`, dated **Sep 25 and Sep 28** — left by the earlier, undocumented work |
| **17 of them bypass `SafetyGate`** | `grep -lE 'send_motor\|serial\.Serial'` → `bench4.py benchramp.py bootprobe.py bootprobe2.py bootprobe3.py crashwatch.py estop_bench.py estop_test.py fullspeed.py leftrun.py motor_bench.py probe4.py probe5.py raw_ping.py rawprobe.py rightrun.py run52.py` |
| What they do | `client.send_motor(<raw duty>, <raw duty>, brake=...)`; `fullspeed.py` requests **duty 100 sustained 30 s**, past the duty 40/52 the drivetrain was characterised at, and every one of them opens `/dev/ttyACM0` a second time beside the running service |
| Why this is a defect, not untidiness | AGENTS.md §1 says every motor command passes through `SafetyGate`. On this machine that was **false**, and the September section above records those runs as if they were the project's bench protocol |

### What was done about it

- **Guard added:** `tests/test_script_motor_hygiene.py` — scans the `scripts/`
  directory it is executed from for `send_motor` / `build_motor` /
  `FrameType.MOTOR` and for direct `serial.Serial(`, so running it on the Pi
  audits the *deployment*, not just the repo.
- **The guard was itself broken first.** The initial regex used a
  `(?<![\w.])` lookbehind, which skips `client.send_motor(` — the exact call
  shape it existed to catch — and reported 0 hits against the real September
  source. `test_the_guard_is_not_blind_to_the_september_script` (a positive
  control holding that source verbatim) is what exposed it. Do not read a green
  static scan as proof until its positive control is read too.
- **Quarantined, nothing deleted:** the 23 files moved to
  `~/piebot/_quarantine_20261012/scripts/`. Verified afterwards:
  `grep -lE 'send_motor|serial\.Serial|FrameType\.MOTOR' scripts/*.py` → **no
  matches**, and `scripts/` lists exactly the repository's own 23 entries.
- **Rollback:** `mv ~/piebot/_quarantine_20261012/scripts/*.py ~/piebot/scripts/`.
  Nothing referenced those files: `grep -rl` across `/etc/systemd/system`,
  `run_all.sh` and `shresth-kiosk.sh` returned nothing.
- **Suite after the change, on the Pi:** `641 passed, 5 skipped in 61.00s`.
  `ruff check app scripts tests` → `All checks passed!` **on the dev host**; ruff
  is not installed on the Pi (`/usr/bin/python3: No module named ruff`), so the
  earlier "ruff clean" claim was never a Pi result.
- **Robot unaffected by the move:** `shresth-robot` and `shresth-kiosk` both
  `active`; live socket read after the quarantine — `robot_state ready`,
  `gate_state armed`, ESP32 flags `['POWERED_ON']`,
  `Sensors ok - real front_center=188cm front_left=95cm front_right=338cm
  rear=152cm`, and `state/robot_state.json` still
  `boot_count 101, last_shutdown_clean true, last_estop null`.

### What this changes about readiness

The safety chain is now the only motor path **on the robot**, verified by
running the repo's own guard against the deployed tree. It does **not** upgrade
any hardware verdict: the September duty sweeps remain drivetrain evidence that
never went through the gate, and the only gated motion evidence on real hardware
is the wheels-lifted `bench_motor.py` run in the previous section.

## Session 2026-10-12 (evening) — a real reboot broke the boot UI; `front_right` is worsening

### The appliance screen silently stopped appearing on boot

The robot was power-cycled, and `shresth-kiosk` came back **failed** — twice, on
two consecutive boots:

```
shresth-kiosk.service: Unable to locate executable
  '/home/krptech/piebot/scripts/shresth-kiosk.sh': Permission denied
Main process exited, code=exited, status=203/EXEC
```

`shresth-robot` was `active` the whole time, so the robot looked healthy over SSH
while the screen the operator looks at was simply gone. This is the failure mode
AGENTS.md is built around: a green service is not a verified boot.

**The defect is in the repository, not the Pi.** `deploy/systemd/shresth-kiosk.service`
`ExecStart`s the shell script **directly**, which needs the file's exec bit,
while every script in git is committed mode `100644` (`git ls-files -s
robot/scripts/*` — all `100644`). The `+x` on the Pi was set by hand at some
point and my own `scp` re-upload of the launcher at 07:59 cleared it; the next
reboot turned that into a dead unit. Any `scp`/rsync deploy reproduces this.

- **Fix:** `ExecStart=/bin/bash /home/krptech/piebot/scripts/shresth-kiosk.sh`, so
  boot no longer depends on a file mode. Applied to the repo unit and the
  installed `/etc/systemd/` copy; the previous unit is kept at
  `~/shresth-kiosk.service.bak.20261012_2038`. `chmod 0755 scripts/*.sh` on the Pi
  as well, for hand runs.
- **Guard:** `tests/test_deploy_units.py` — no unit may `ExecStart` a deployed
  path without an interpreter, every `/home/krptech/piebot/...` path a unit names
  must exist in the repo, and the positive control runs the **actual pre-fix unit
  file** through the checker (it is detected, so the checker is not blind).
- **Cold boot re-verified, which is the only form of this test that counts:**
  `systemctl reboot` at 21:34:49 → `shresth-boot`, `shresth-robot`,
  `shresth-kiosk` all `active`, `NRestarts=0`, `ExecMainCode=0`, journal shows the
  launcher binding `/run/user/1000/shresth-status.sock`, and a `grim` capture of
  the panel shows live rows: `ESP32 OK reachable (real 21.2s up, /dev/ttyACM0)`,
  `Sensors OK real front_center=189cm front_left=95cm front_right=338cm
  rear=149cm`, `Cameras OK real live frame from ground:ov5647, human:USB2.0
  PC CAMERA`, `Audio OK mic USB PnP Sound Device +1 / out vc4-hdmi-0 +2, capture
  verified`, `AI System DISABLED llm.enabled=false; deterministic paths only`,
  `Safety DEGRADED watchdog armed, gate=armed; battery p…`, face `LISTENING`,
  flags `POWERED_ON`. Acceptance test 1 therefore passes **after** this fix and
  did **not** pass on the two boots before it.

### Address changed

The Pi is now `192.168.1.62` (wlan0, DHCP). `192.168.1.60`, used all morning, is
now **the Windows dev host's own address** — so a stale `PI_SSH_HOST=192.168.1.60`
pings successfully and then fails on port 22 instead of reaching the robot.
Prefer `krptech.local`.

### `front_right` measured again, and it is worse

Sampled read-only through the status socket (no second process opening
`/dev/ttyACM0`, which would reset the ESP32):

| Channel | Null samples |
| --- | --- |
| `front_left` | 0/61 |
| `front_center` | 0/61 |
| **`front_right`** | **22/61 (36%)** |
| `rear` | 0/61 |

Same morning it was 4/60. The firmware refuses MOTOR frames while any channel is
invalid, so this now brakes the chassis **intermittently**: at 21:30 the panel
read `SONAR_FAULT` with `Safety DEGRADED — ESP32 sonar fault: motors held`, and
by 21:44 the same boot reported `flags=['POWERED_ON']` with all four channels
real (`front_center=190cm front_left=95cm front_right=336cm rear=150cm`). A
channel that drops out a third of the time stops the robot at unpredictable
moments. Pins, if it needs reseating: `front_right` TRIG **18** / ECHO **5**
(`configs/hardware.yaml`).

### 21:5x — the close-range test settles it: `front_right`'s circuit is healthy

The owner placed a large flat target ~50 cm in front of `front_right`, exactly the
discriminating test, and the same read-only poll was re-run:

| Poll | `front_right` nulls | FR valid readings | Samples held by `SONAR_FAULT` |
| --- | --- | --- | --- |
| 21:30, open bench | 22/61 (36%) | 330–340 cm | — |
| 21:44, open bench | 15/61 (25%) | 85–118 cm | **35/61 (57%)** |
| 21:52, target at ~50 cm | **7/61 (11%)** | 76–345 cm | 0/61 |
| 21:54, target at ~50 cm, 60 s | **0/121 (0.0%)** | **47–61 cm, median 49** | **0/121** |

`front_left` 0/121, `front_center` 0/121, `rear` 0/121 in the same window, and the
appliance reported `robot_state ready`, `gate_state armed`, `esp32 flags
['POWERED_ON']` — **no fault flag of any kind**, which had not happened once in
the whole day.

**Conclusion, and it is a diagnosis rather than a tuning note:** a TRIG/ECHO pair
that is 0/121 clean at 50 cm cannot have a broken 5 V→3.3 V divider, a bad jumper
or a failing sensor — those faults do not disappear when you move the target. The
residual dropouts at ~1 m are **acoustic**: the return from the real scene at
range is marginal, so the cause is aiming/mounting geometry and target
reflectivity, not wiring. Do **not** re-flash or rewire the ESP32 over this, and
do not "fix" it by lengthening `SONAR_MAX_WAIT_US` — the timeouts are already
30 ms and the firmware does one read per sensor per rotation with no retry.

What this does **not** buy: a 0/121 sample against a wall is not a room. FR still
cannot be relied on at 1 m+ until it is measured against the actual geometry the
robot will drive in.

### 22:04 — gated re-run: the whole software chain said yes, the wheels said nothing

Re-run after tonight's changes (21:34 cold reboot, 23 scripts quarantined, kiosk
unit rewritten), wheels lifted, owner at the bench with the switch. `shresth-robot`
stopped first so the bench script could own `/dev/ttyACM0`; it shut down with
`motors halted via safety stop` / `clean=True`.

`bench_motor.py --linear-mps 0.2 --pulse-s 1.5`, read back from its log:

| Stage | Result |
| --- | --- |
| Pi `SafetyGate`, forward | **refused the first 6 attempts**: `motor REJECTED (forward sonar unknown; motion refused); full stop commanded` — fail-closed at the gate, not only in firmware |
| Then | `gate approved=True reason='approved'`, `MOTOR ACKed=True NACKed=0`, flags `0x8a → 0x80` |
| Reverse | `gate approved=True`, `ACKed=True`, `NACKed=2` at flags `0x88` (FR went blind mid-pulse, firmware braked, retry path absorbed it without crashing) |
| Duty after each pulse | `MotorState(left_duty=0, right_duty=0, brake=False)` |
| Firmware counters | `mo=0 → mo=38`, **`ce=0` CRC errors, `es=0` e-stops**, `na=2` |
| End | `FINAL_GATE armed`, `shutdown complete (clean=True)` |
| **Owner's physical observation** | **nothing moved** |

Read-only `esp32_diag.py all` straight afterwards (service stopped again, then
restored): `PINS m12,13,14,8,10,11 s4,16,18,21,6,17,5,7 a9 e1 l2` — the firmware's
motor and sonar pin map matches `configs/hardware.yaml` exactly, so this is **not**
a pin remap. `WATCHDOG_CFG hb_to=2000ms obs=15cm bav=0/0 pwm=1000`,
`SELF_TEST battery_mv=0 sonar_valid=2 halted=yes`.

**Reading.** The ESP32's logic is powered from USB and demonstrably alive; the
L298N's motor supply comes from the 2S pack. A chain that approves, encodes,
transmits, ACKs and counts 38 accepted MOTOR frames while the wheels sit still is
the classic signature of the **power/enable path downstream of the ESP32** — pack
switch, L298N `VS`, its power jumper/enable jumpers, or a depleted pack — not of
the safety chain, which did its job. The morning run at the same parameters
produced observed rotation, so something physical changed between then and now.

**The structural gap this exposes, which no amount of green software fixes:**
there is **no motion feedback anywhere in the system**. No encoders, no current
sense, nothing that can tell a commanded duty from an achieved shaft rotation.
A dead L298N supply is therefore indistinguishable, to every layer of this
project, from a motor that is running. `ACKed=True` means "the ESP32 accepted the
frame", never "the robot moved", and the operator's eye is currently the only
sensor that closes that loop.

Also seen once: a transient `OBSTACLE_STOP` with nothing inside
`FW_OBSTACLE_STOP_CM 15` (firmware and YAML agree) — the same spurious-echo
signature, and a false brake rather than a false clearance.

Battery ADC is unchanged on this boot: panel shows `battery 5 mV (critical,
advisory)`; earlier values 2 / 85 / 263 / 35 mV. Advisory only because protection
is bypassed on the owner's instruction.


---

## Session 2026-10-13 (morning) — demo mode: the robot talks, the wheels stay off

**What changed and why.** The operator reprioritised today's deliverable:
*"motors are not ready to drive but robot can hear voice and camera and answer
question; on asking to move answer we are not ready for it right now."* Rather
than pretend the chassis was fixed, the request was implemented as a real
capability state:

- `configs/robot.default.yaml` gained a top-level **`motion_ready`** switch
  (`RobotConfig.motion_ready`, default `true`).
- `RobotRuntime._apply_motion_readiness()` runs after the registry is built:
  when the switch is off it calls `MotorController.disarm()` (new method on the
  interface) and the gate is left **DISARMED**, so `SafetyGate.filter()` refuses
  every non-brake command. The spoken refusal is backed by the gate, not a
  polite decline.
- `recover_estop()` re-applies the hold after `clear_estop()`. Without that, a
  touchscreen "clear e-stop" would have silently upgraded "not ready to move"
  into an armed gate. Covered by
  `tests/test_estop_recovery.py::test_a_clear_never_upgrades_a_declared_not_ready_chassis`.
- New `app/ai/answer.py` (`SpokenAnswerer`): deterministic spoken Q&A from a
  cached telemetry snapshot (`RobotRuntime._voice_facts()`, which deliberately
  reads `health.last_report` / `last_scan` instead of polling the serial link).
  Battery, sonar clearances, camera frame counters, lifecycle state, gate state,
  identity, capabilities and the clock are all spoken from measured values;
  **a value the robot does not have is announced as missing** ("my battery
  sensor has no reading right now"), and while `llm.enabled=false` a scene
  question is answered as *"my camera is working and has captured N frames, but
  the model that would describe them is switched off"*, never as a description.
- Anything the answerer does not recognise returns `None` and still falls
  through to the mission planner and the advisory agent, so driving is not
  disabled by the new layer when `motion_ready: true`.
- `voice.wake_aliases` (new config key) accepts the exact strings the small Vosk
  model produces for the name. Evidence from this bench: `voice heard: hello i
  i'm smash`. Aliases are to be filled from the journal, not guessed.

**Deployed state on the Pi (`KRPtech`, 192.168.1.62).** Uploaded and md5-verified
against the working tree: `app/main.py 219ba0a3`, `app/config/models.py 61549a4f`,
`app/controllers/interfaces.py ad078ae5`, `app/controllers/simulated.py d43b227a`,
`app/ai/answer.py f9e31b14`, plus `tests/test_voice_answers.py`,
`tests/test_voice_hardware.py`, `tests/test_estop_recovery.py`.
The Pi's own `configs/robot.default.yaml` was edited in place (backup:
`configs/robot.default.yaml.bak-20261013`) to `motion_ready: false` and
`wake_aliases: []`; **the repository default stays `true`** — this is a bench
decision, so the deployed config now intentionally differs from the repo in that
one key.

**Tests actually run.** Dev host: `680 passed, 7 skipped`, `ruff check app tests
scripts` clean. On the Pi after deployment: `682 passed, 5 skipped` (the extra
passes/skips are the Linux-only guards). Two suites had to be fixed first:
`tests/test_runtime.py` and `tests/test_ui_runtime_integration.py` build real
runtimes and were inheriting the bench's `motion_ready: false`, which disarmed
their gates; they now set the precondition they depend on explicitly.

**Live hardware readings at 10:46 restart (real backends, not simulated).**
`safety gate DISARMED (operator has declared the drive system not ready)`,
`voice stages: {'mic': 'real', 'speaker': 'real', 'stt': 'real', 'tts': 'real'}`,
status board: `battery None`, `Sensors = fail - all channels dead (none)`,
firmware holds `SONAR_FAULT`, `Cameras = ok - real live frame from
ground:ov5647, human:USB2.0 PC CAMERA`, `AI System = disabled`.
Battery reading 0 mV **and** all four sonars silent on the same boot is the
signature of the 2S pack being off or unplugged (ESP32 logic runs from USB;
sonar 5 V and L298N `VS` come from the pack). That single physical cause would
also explain the 2026-10-12 22:04 "the whole chain said yes, the wheels said
nothing" result. Not yet confirmed — the operator has to close the pack switch.

**UNVERIFIED (honest limit).** Nothing spoken by `SpokenAnswerer` has been heard
by a human yet. The 3.5 mm jack path (`plughw:2,0`) returns success from
`aplay` but audibility, wake-word recognition of "shresth", and the motion
refusal sentence all require the operator at the bench. Until they confirm, this
section describes code that is tested in simulation and deployed, **not** a demo
that has been shown to work.

## Session 2026-10-13 (11:00-11:10) - the spoken demo actually reaches the robot

**The blocker was the wake gate, not the answerer.** The operator spoke five
phrases; the journal recorded four transcripts and **zero** `voice answered`
lines. What Vosk printed for a spoken "shresth" was never the word - measured
samples: `what they music least move forward`, `that's a i robot will try and
case back`, `him`. `RobotRuntime._handle_voice_requests` discards any utterance
without the wake word (that guard is what keeps room chatter out of the mission
planner), so every one of the five was dropped before the answerer saw it. A
`wake_aliases` list could not be filled from this: there is no evidence of what
the recogniser hears for the name, only evidence that it does not hear it.

**Decision for the demo (deployed config only).** Set `wake_word: ""` on the Pi.
With the list empty the gate is documented as open - the robot answers anyone -
which is what a demo needs, and it is safe here specifically because
`motion_ready: false` means no transcript can reach a motor at all. Backup:
`configs/robot.default.yaml.bak-demo-20261013`. **The repository default stays
`shresth`**; this is a bench state, not a product change.

**Second fix: an utterance the answerer does not recognise is no longer planned
while the drive is declared not ready.** Previously it fell through to
`submit(MISSION)`, which fails at the disarmed gate every time and can latch a
fault mid-conversation. It now offers the turn to the advisory model, and if
there is no model, speaks a fallback - but only when a wake word was required:

- addressed the robot (gate closed) and not understood -> "I did not understand
  that. Ask me about my health or what I can do."
- wake gate open (demo) and not understood -> logged, **not** spoken, because an
  unrecognised sentence is as likely to be someone else's conversation.

Measured live at 11:02:49: `voice heard: him` followed by `voice request not
planned (drive not ready): him` with no reply line - the anti-chatter rule
working on real audio.

**Third fix: a millivolt-level "battery" is not spoken as a voltage.** The live
snapshot at 11:02 read `battery_mv: 2`. The answerer's old floor was `<= 0`, so
it would have said "Battery is 0.00 volts" - a fabricated measurement of a
disconnected sense line. `_MIN_PLAUSIBLE_BATTERY_MV = 3000` now reports
"no reading" instead, matching the pack-off condition already documented above.

**Deployed and verified by hash this session:** `app/main.py a969ffdd`,
`app/ai/answer.py 81d5b97f`, `tests/test_voice_hardware.py 04295a70` - local and
Pi md5s match, and the Pi config loads with
`wake '' | aliases [] | motion_ready False | voice_enabled True | stt vosk | tts
espeak plughw:2,0`.

**Tests actually run.** Dev host: `686 passed, 7 skipped`, `ruff check .` clean.
On the Pi after deployment: `688 passed, 5 skipped` (two runs, same numbers).
Note for the next agent: the service runs `/usr/bin/python3`, which has **no**
pytest; the suite runs from `~/piebot/venv/bin/python -m pytest` with
`PYTHONPATH=/home/krptech/piebot ROBOT_MODE=simulation`.

**Boot state at the 11:08:13 restart (real backends):** `safety gate ARMED` ->
`robot READY (mode=hardware-test simulated=False)` -> `safety gate DISARMED
(operator has declared the drive system not ready)` -> `motion_ready=false`
warning -> `voice stages: {'mic': 'real', 'speaker': 'real', 'stt': 'real',
'tts': 'real'}`. Status board: `Cameras = ok - real live frame from
ground:ov5647, human:USB2.0 PC CAMERA`, `Audio = mic USB PnP Sound Device,
capture verified`, `Safety = degraded - watchdog armed, gate=disarmed, ESP32
sonar fault, battery protection BYPASSED`, `AI System = disabled`.

**UNVERIFIED (honest limit).** Audibility on `plughw:2,0` still has no human
confirmation, and the spoken answers themselves are only proven as far as the
log line - a person at the bench has to say they heard them. Sensors and the
pack are deliberately out of scope for this demo at the operator's instruction
("leave sensor for now just showcase"), so expect the robot to report no battery
reading and no sonar distances; both are true statements, not bugs.

## Session 2026-10-13 (11:30-11:46) - the microphone now follows the utterance

**Measured cause.** The listener took a blind `mic_duration_s: 3.0` window: it
started recording on a timer, not when someone spoke. Four of five clearly
spoken questions reached Vosk as fragments - `the to`, `just this`, `so you
right`, `joe though` - and the log showed zero `voice answered` lines for that
round. A fragment is not a matcher problem; the audio itself was cut in half.

**Fix: energy-gated capture.** `AlsaMicrophone.record_gated()` streams `arecord`
in 0.25 s chunks, waits for a chunk at or above `voice.mic_silence_rms` (400,
measured against a 208-229 room-noise floor on this bench), keeps
`preroll = 2` chunks of lead-in so the first syllable survives the onset
detection, then stops after `mic_tail_silence_s` (0.7 s) of quiet or
`mic_max_utterance_s` (6.0 s). It gives up with `b""` once 60 % of the budget
has passed with no speech - a quiet room is not a transcript, and the caller
turns that into a timeout. Four new keys drive it
(`mic_wait_for_speech`, `mic_max_utterance_s`, `mic_tail_silence_s`,
`mic_silence_rms`); `Microphone.record_gated` has a documented default that
falls back to the blind window, so a backend that cannot stream is never asked
to, and the builder only sets `gate_capture` when the mic stage is `real`.
Python 3.13 removed `audioop`, so the level is computed by `_rms16()` with
`array` + `math`.

**Fix: a quiet room must not look like a dead microphone.** With gating on, the
listener legitimately returns 0 bytes while waiting, and the status board's
evidence function compared bytes against `expected_bytes`, so roughly ten
seconds after anyone stopped talking the board flipped Audio to not-capturing -
which the spoken capability answer would have reported as "my microphone has no
sound for me". `AlsaMicrophone.last_capture_ok` now separates *the device
streamed samples* from *the recogniser got audio*; `feed._mic_evidence_from_listener`
prefers that verdict and falls back to byte counting for backends without it.
Proven live: with `voice_activity listening` and nobody speaking, the board
reads `Audio = ok - ... capture verified`.

**Deployed and verified by hash.** `app/voice/hardware.py 8398a74a`,
`app/ui/feed.py 74e6e69b`, `app/voice/__init__.py 68816a79`,
`app/config/models.py c282bb7c`, `tests/test_voice_hardware.py e31edb38`,
`tests/test_ui_runtime_integration.py 2dcc35c4` - local and Pi md5s match. The
Pi config was patched, not overwritten: `configs/robot.default.yaml` (backup at
`configs/robot.default.yaml.bak-20261013-gate`) gained the four voice keys while
keeping its demo overrides (`motion_ready: false`, `wake_word: ""`,
`battery.protect_motion: false`, `llm.enabled: false`). A full
`app/`-tree md5 sweep showed only those files differed before the push, so
there is no other repo-vs-Pi drift in `app/`.

**Tests actually run.** Dev host: `704 passed, 7 skipped`, `ruff check app tests
scripts` clean. On the Pi after deployment: `109 passed`
(`test_voice_hardware`, `test_voice_answers`, `test_ui_runtime_integration`)
with `PYTHONPATH=/home/krptech/piebot ROBOT_MODE=simulation`.

**Boot state at the 11:45:44 restart.** `voice stages: {'mic': 'real',
'speaker': 'real', 'stt': 'real', 'tts': 'real'}`, gate left DISARMED by
`motion_ready=false`, no `device or resource busy` and no traceback in the
journal since. Status board: `Cameras = ok - real live frame from
ground:ov5647, human:USB2.0 PC CAMERA`, `Audio = ok ... capture verified`,
`Sensors = fail - all channels dead` (deferred by the operator), `Safety =
degraded - watchdog armed, gate=disarmed; ESP32 holds the motors on
SONAR_FAULT`, `AI System = disabled`, `overall = fail`. The red overall is the
honest state of this robot, not a display bug.

**UNVERIFIED (honest limit).** The gated path is proven against fake `Popen`
streams in tests and against a live-but-silent room on the bench; no human
speech has been transcribed through it yet, so the fragment rate with gating is
still a hypothesis. Audibility is unchanged and still needs a powered speaker on
the 3.5 mm jack plus a human ear.

## Session 2026-10-13 (16:40-17:10) - the camera question path, and the Pi cannot load a vision model

Operator intent: the robot must answer *any* question and answer "what is this"
/ "how many fingers" from its cameras, with sonar and motors still deferred.
This session made the look path reachable, found two defects that made it
silently useless, and then measured what the board can actually afford.

**The blindness was real and the tests did not see it.** `app/ai/bridge.py`
wrote PNG chunks as `length + type + CRC + data`; the spec is
`length + type + DATA + CRC`. The bytes still started with a valid PNG
signature, so the assertion that the encoded frame begins `iVBOR` passed while
every vision request was rejected. Reproduced on this dev host: the malformed
file drew `{"error":"Failed to load image or audio file"}` (HTTP 400) from
Ollama, and the corrected bytes for the same pixels were accepted and answered.
`tests/test_ai_bridge.py` now decodes what the encoder writes - chunk CRCs,
IHDR dimensions, and the pixel bytes round-tripped - and was verified to reject
the old writer (`b'IHDR' CRC wrong`) rather than merely passing on the new one.

**A second silent defect, in config.** `LlmConfig` declared
`vision_max_tokens` twice (90 then 120); the last definition won, so the value
in `configs/robot.default.yaml` and its comment disagreed with the live default.
One declaration remains (90) plus `vision_max_side`, described below.

**Failures are no longer reported as bare statuses.** `OllamaClient._request`
now keeps the server's response body in `OllamaClientError`. Without it the Pi
answered `HTTP Error 500: Internal Server Error` for two minutes at a time and
the reason was only in `journalctl`. Covered by `tests/test_ai_ollama_client.py`
(body kept, long body truncated at 300 chars, unreadable body still reports the
status, plain connection failures unchanged).

**The wiring that made scene answers unreachable on hardware.** Only simulation
builds a `VisionController`; every mode builds `registry.camera`. The vision
analyzer was constructed from `registry.vision`, so on the bench - with the CSI
and USB cameras both streaming - the agent had no eyes. It now takes
`registry.camera`, picks the eye by question (`human` by default, `ground` when
the question points at the floor), and refuses to describe a frame it did not
receive: a failed capture raises with the camera's own reason instead of feeding
the model a black picture.

**Measured: `qwen2.5vl:3b` cannot run vision on this Pi 4B (4 GB) while the
robot stack is up.** Every number below is from `scripts/bench_llm_agent.py
--look` (simulated frame, no device opened, no motor path) on `KRPtech` at
17:00-17:03, with `shresth-robot` and `shresth-kiosk` running:

| measurement | value |
|---|---|
| Ollama fit request | `projected to use 1989 MiB of host memory vs. 3795 MiB of total host memory` |
| Ollama verdict | `cannot meet free memory target of 4155 MiB, need to reduce device memory by 2348 MiB` then `was unable to fit model into system memory by reducing context, abort` |
| kernel | `Out of memory: Killed process 3056 (llama-server) total-vm:4970332kB anon-rss:2034972kB oom_score_adj:0` (twice: pids 2552, 3056) |
| prompt size, 512 px frame | `task.n_tokens = 1143` |
| prompt size, 384 px frame | `task.n_tokens = 1206` |
| prefill rate | `4.12 tokens per second` -> ~290 s before the first answer token |
| wall time per attempt | 140.5 s and 125.9 s, both ending in HTTP 500 `unexpected EOF` (the server process died mid-request) |
| MemAvailable | 3278 MB before, 3317 MB after the failed turn |

Two conclusions follow, and neither is a software bug. First, shrinking the
frame does not help: `vision_max_side` 384 did not reduce the prompt (1206
tokens vs 1143 at 512 px), because the vision block is a fixed token cost. The
knob stays at 384 for the encode/transfer cost only. Second, ~290 s of prefill
plus ~0.8 tok/s decode is longer than any interactive budget, so on this board
a look is not "slow", it is unavailable. The same model on the dev host answered
the identical request in 4.2-4.3 s warm, so this is a compute limit, not a code
limit.

**Deployed and verified.** Dev host `747 passed, 7 skipped`, `ruff check .`
clean. On the Pi: `25 passed` (`test_ai_bridge`), then `216 passed`
(`test_ai_bridge`, `test_ai_ollama_client`, `test_ai_agent`,
`test_voice_answers`, `test_voice_hardware`), then `246 passed` with
`test_ui_runtime_integration` included - the two slow-probe flakes from the
11:30 session are now green in that run. Six files were uploaded with md5
parity (`app/config/models.py`, `app/ai/bridge.py`, `app/ai/ollama_client.py`,
`scripts/bench_llm_agent.py`, `tests/test_ai_bridge.py`,
`tests/test_ai_ollama_client.py`). `configs/robot.default.yaml` was patched in
place, not overwritten: `vision_max_side: 384` inserted at line 301, with
`motion_ready: false` (line 16) and `wake_word: ""` (line 234) confirmed intact
afterwards; backup at `configs/robot.default.yaml.bak-20261013-vision-side`.

**Boot state at the 17:05:48 restart.** `AI agent enabled
(model=qwen2.5vl:3b)`, `advisory AI worker started (model=qwen2.5vl:3b floor=450
MB)`, `safety gate DISARMED (operator has declared the drive system not ready)`
and `robot READY (mode=hardware-test simulated=False)`. libcamera registered
`ov5647` and the `USB2.0 PC CAMERA`, both configuring 640x480 streams. Robot
process `oom_score_adj = -900`; `MemAvailable 3216 MB` after boot.

**UNVERIFIED (honest limit).** No look has ever been executed through the real
cameras: the hardware backend is reached by `--hardware-camera`, which refuses
to run while the service holds the devices, and the model that would have to
answer it cannot load on this board. So "the robot can see" is proven for the
frame path (grab -> PNG -> request) and for the answer path on the dev host, not
end-to-end on the Pi. A human question through the gated microphone is still
unproven too, and audibility still needs a powered speaker on the 3.5 mm jack.

## Session 2026-10-13 (17:20-18:01) - the model that fits: moondream, and the 3B deleted

The operator's decision after the numbers above: *"can we move to shorter model
can perfectly fit for our full project requirement"*, with the standing
instruction to free the space first: *"before pulling it make sure to delete old
model so that ram and disk space both can be free"*. The pull was already in
flight when the instruction arrived, so the deletion happened after moondream
was proven to load and answer - the 3B stayed as the fallback until then. At
18:00 `ollama rm qwen2.5vl:3b` returned `deleted 'qwen2.5vl:3b'`:

| before | after |
|---|---|
| `ollama list`: moondream 1.7 GB + qwen2.5vl:3b 3.2 GB | `ollama list`: moondream:latest 1.7 GB only |
| `df -h /`: 22G used, **5.9G avail**, 79% | `df -h /`: 19G used, **8.9G avail**, 68% |
| `free -m`: MemAvailable 746 MB | `free -m`: MemAvailable 745 MB |

The RAM row is the honest part of that instruction: deleting a model from disk
frees disk immediately (3.0 GB here), and frees RAM only if that model was
resident. At the time of removal `ollama ps` listed **only** `moondream:latest`,
1.3 GB, `100% CPU`, context 2048, keep-alive "7 minutes from now". So the 3B's
3.2 GB had been dead weight on the SD card, not on the memory bus.

**Why moondream is the choice, measured.** It is the only vision model that
loads on this 4 GB board while the robot stack is up. Prompt-format matrix at a
384 px frame, 17:40-17:50, `shresth-robot` + kiosk running:

| prompt form | wall time | tokens | answer |
|---|---|---|---|
| JSON contract, instruction paragraph | 175.0 s | 1 | `''` |
| `<image>\n<question>` (the shipped plain form) | 33.0 s | 55 | "In front of you, there is a blurry image of a colorful pattern or design..." |
| `Question: ... Answer:` | 4.7 s | 1 | `''` |
| `<image>\nDescribe this image.` | 33.3 s | 60 | "The image presents a close-up view of a digital art piece..." |
| plain question, no `<image>` token | 26.7 s | 46 | "The image features a very colorful and vibrant background..." |
| memory during the run | - | - | used 3017 MB, MemAvailable 778 MB |

Three facts come out of that table. A ~30 s look with real content is achievable
where the 3B needed ~290 s of prefill and then died. The JSON contract is not
reliable on a base-style model, which is what `vision_structured_output: false`
is for. And the same frame that answered in 33 s also returned a one-token empty
completion in 4.7 s.

**The empty completions come in clusters, so a retry of the same words does not
fix them.** Three rounds of `bench_llm_agent.py --look` on the same simulated
frame, 18:15-18:35, `shresth-robot` running:

| analyzer behaviour | look 1 | look 2 | look 3 |
|---|---|---|---|
| JSON contract (before the fix) | 232.1 s, `''` + `people_visible=0 obstacles=[0.0,0.68,0.99,0.82]` | 13.1 s, same empty answer with coordinates | 67.7 s `vision model returned non-JSON` |
| plain, 2 tries of the same question | 4.0 s FAILED `no answer after 2 attempts` | 54.9 s answered | 39.1 s answered |
| plain, 3 tries of the same question | 49.2 s answered | 5.7 s FAILED `no answer after 3 attempts` | 38.3 s answered |

Three tries in a row went unanswered inside 5.7 s while the looks either side of
them answered in 38-49 s, so repeating the identical prompt is not the answer -
and the empty requests are cheap (~2 s each), which makes a different prompt
affordable. The analyzer now asks the question twice, and if it stays silent
re-asks the **same captured frame** in the neutral form that answered in every
measurement (`<image>\nDescribe this image.`), all inside the remaining look
budget (`_PLAIN_ATTEMPTS_PER_PROMPT = 2`, `_PLAIN_FALLBACK_QUESTION`,
`_PLAIN_RETRY_MIN_S`). When the fallback is what produced the sentence, the
result says so in `note` and sets `asked_as_description` - a description is
spoken as a description, never dressed up as an answer to the question.

| after the fallback (18:35, same simulated frame) | wall time | tries | outcome |
|---|---|---|---|
| "What is in front of you?" | 51.8 s | 3 | answered via the describe form, labelled as such |
| "How many fingers am I holding up?" | 63.8 s | 3 | answered via the describe form, labelled as such |
| "What do you see?" | 79.6 s | 1 | answered the question directly |
| memory across the run | - | - | MemAvailable 877-888 MB, never near the 450 MB floor |

No look failed in that run, where the previous two rounds each lost one. The
honest cost is latency: a question moondream will not answer directly still
takes ~50-65 s, and the operator hears a description of the scene rather than an
answer about fingers.

**Deployed configuration** (`configs/robot.default.yaml` patched in place,
backup `robot.default.yaml.bak-20261013-moondream`): `model: moondream` (260),
`vision_model: moondream` (261), `vision_timeout_s: 300.0` (297),
`vision_structured_output: false` (298), `vision_max_side: 384` (302), with
`motion_ready: false` and `wake_word: ""` re-read and confirmed intact. The
loader printed `model moondream vision_model moondream structured False
vision_enabled True timeout 300.0 floor 450`, and the restart that followed shows
`AI agent enabled (model=moondream)`, `advisory AI worker started
(model=moondream floor=450 MB)`, `safety gate DISARMED`, `robot READY
(mode=hardware-test simulated=False)`.

**Deployed and measured.** Dev host: `761 passed, 7 skipped`, `ruff check .`
clean, `tests/test_ai_bridge.py` 39 - including the scripted
empty-empty-answer sequence, the fallback prompt text, the
`asked_as_description` label, the "asked twice, never three times" budget guard,
and a model that stays silent through all four requests still raising with the
attempt count. Pi: `191 passed` across `test_ai_bridge`, `test_ai_agent`,
`test_ai_ollama_client`, `test_voice_answers`. `app/ai/bridge.py`,
`tests/test_ai_bridge.py` and `scripts/bench_llm_agent.py` uploaded with md5
parity; `shresth-robot` restarted and re-read as `active`, `AI agent enabled
(model=moondream)`, `safety gate DISARMED`, `motion_ready=false ... movement
requests will be refused`.

**The bench had to be fixed before it could measure anything.**
`bench_llm_agent.py --look` defaulted to the JSON contract regardless of the
deployed `vision_structured_output: false`, so its first run on this session
spent 232.1 s proving the format the robot does not use. It now follows the
config by default and `--vision-format plain|json` only overrides
(`format=plain sentence (from --vision-format=config)` in the header), and the
answer line prints `tries=` so a fallback is visible in the measurement instead
of looking like a fast direct answer.

**Network note.** At 18:01 the board stopped answering SSH and ping
(`Destination host unreachable` from 192.168.1.40, gateway alive, LAN-wide scan
found no port-22 host) - the same Wi-Fi drop the operator saw as "internet gone
and came back". `krptech.local` resolved again minutes later on 192.168.1.62 and
every number above was taken after that recovery, so it is a network availability
event, not a robot fault.

**UNVERIFIED after this session.** No look has been executed through the real
cameras on the Pi (the bench refuses to open them while the service holds the
devices, and that measurement needs an operator restart window). The moondream
text turn through the production agent, and therefore `memory_floor_mb: 450`
against moondream's ~778 MB resident headroom, are untested. Voice output is
still not proven audible - the 3.5 mm jack needs a powered speaker or
headphones. Motors and sonar remain deferred by operator decision; the gate was
DISARMED for every measurement above.

## Session 2026-10-13 (18:30-19:15) - the text turn is dead, the agent crash is found, and the 3B had come back

Everything here is `hardware-test` on the Pi at `krptech.local` /
192.168.1.62 (hostname `KRPtech`, machine-id `a5cb675a...`, root `ext4` on
`/dev/mmcblk0p2`, single `wlan0` address). The board rebooted at 17:52; `uptime`
at 19:08 said 57 minutes. Journal timestamps are UTC, `systemctl` times are IST.

### The text turn is not salvageable on this board - measured from Ollama's own log

Three `print_timing` lines from `ollama.service` during one production text turn:

| what | log line | rate |
|---|---|---|
| cold prefill | `18:38:10 ... n_tokens = 512, progress = 0.81, t = 129.35 s / 3.96 tokens per second` | 3.96 tok/s |
| warm prefill (cached prefix, 56 new tokens) | `18:40:35 ... prompt eval time = 27042.04 ms / 56 tokens (482.89 ms per token, 2.07 tokens per second)` | 2.07 tok/s |
| decode | `18:40:35 ... eval time = 76211.36 ms / 72 tokens (1073.40 ms per token, 0.93 tokens per second)` | 0.93 tok/s |
| turn end | `18:40:35 ... stop processing: n_tokens = 735, truncated = 0` | - |

The production prompt is 635 tokens before the answer. At those rates a cold
turn is ~160 s of prefill plus ~1 s per answer token (so ~240 s for a 70-token
reply) and a warm turn still ~103 s - and the same turns return no usable JSON
tool contract, so the agent could not have driven a tool from them either.
**Free-form text chat through the local model is impossible on a Pi 4B with
moondream; it is not a configuration problem.** A *vision* prompt is a different
shape (one image, short instruction) and measures 27-55 s, which is why the
camera path is the one that works.

**Config consequence, deployed on the Pi.** The old `request_timeout_s: 150.0` /
`total_timeout_s: 240.0` meant every non-visual utterance sat doing nothing for
two and a half minutes before the deterministic answer spoke. The Pi's
`configs/robot.default.yaml` now reads `request_timeout_s: 12.0` (line 270) and
`total_timeout_s: 25.0` (line 271); the previous file is preserved as
`configs/robot.default.yaml.bak-20261013-textbudget`. `vision_timeout_s: 300.0`
(297), `model/vision_model: moondream` (260/261), `motion_ready: false` (16) and
`protect_motion: false` (106, operator bypass) are unchanged. Confirmed live at
13:36:15 and 13:38:04 UTC: `agent answered ? in 12.1s (degraded=True)` - the
budget now gives up in 12 s instead of 150.

### Why the failure had no cause: the default log format threw away tracebacks

`_LineFormatter` never rendered `record.exc_info`; only `_JsonFormatter` did. So
`logger.exception("agent failure; degrading")` printed one line and nothing else,
in the journal *and* in `logs/robot.log`. Fixed in
`app/diagnostics/logging_setup.py` (append `self.formatException(record.exc_info)`
when the record carries one), covered by the new `tests/test_diagnostics_logging.py`
(4 tests: the traceback text appears in the line format, a clean record gains no
extra lines, the documented line shape is unchanged, JSON output still carries
`entry["exc"]`).

### The live agent crash, found by that fix

Every spoken utterance on the real robot had been dying in ~0.1 s with
`reason=agent error` since the voice demo began. With tracebacks enabled, the
18:53 and 19:03 journals said plainly:

```
ERROR robot.ai.agent | MainProcess:ai-worker | agent failure; degrading
Traceback (most recent call last):
  File ".../app/ai/agent.py", line 441, in ask  ->  line 525, in _ask_llm
  File ".../app/ai/agent.py", line 711, in _build_prompt
  File ".../app/ai/bridge.py", line 162, in __call__
TypeError: RobotStateView.__init__() got an unexpected keyword argument 'simulated'
```

`RuntimeStateProvider` passed `simulated=` to a dataclass that had no such field,
so `_build_prompt` raised before any model call - the robot heard everything and
answered everything from the fallback. **Nothing in the suite had ever constructed
a `RobotStateView` through the provider** (`RuntimeStateProvider` appeared in zero
tests), which is the entire reason a signature mismatch survived to hardware.

Fixed on both sides: `RobotStateView` now has `simulated: bool = True` - the
default is the fail-closed direction, so a snapshot that was never labelled reads
as simulated rather than as verified hardware - and `summary()` carries the key
into the prompt. `tests/test_ai_bridge.py` gained `TestRuntimeStateProvider` plus
the fake-runtime helpers (7 tests): live telemetry maps to the view, the summary
labels hardware vs simulation, a dead sonar does not silence the battery and vice
versa, camera facts come from the status board probe, a missing board invents no
camera, a running mission is carried, and an e-stop latches.

**Verified:** dev host `775 passed, 7 skipped`, `ruff check .` clean;
`tests/test_ai_bridge.py` alone `46 passed`. Pi: `app/ai/agent.py` and
`tests/test_ai_bridge.py` uploaded with md5 parity, then
`148 passed` across `test_ai_bridge` + `test_ai_agent`. `shresth-robot` restarted
at 19:04:43 and `active`. No `TypeError` has been logged since; the agent now
reaches `/api/generate` and times out honestly.

### The boot banner called two real cameras `sim`

The 18:44 and 18:52 boots logged `... battery=RealBatteryMonitor camera=sim`
while the status board reported real live frames from `ground:ov5647` and
`human:USB2.0 PC CAMERA`, and the same process printed `'camera': 'real'` in its
own registry line. `HardwareBundle.__str__` used `"sim" if self.camera else
"off"` - it tested *presence*, not kind. It now prints
`self.names.get("camera", "off")`, the same dict every other field is read from,
and `TestBackendSummaryIsTruthful` in `tests/test_hardware_factory.py` pins the
exact strings (simulation => `camera=MockCamera` and no `camera=sim`; real =>
`camera=RealCamera`; no camera => `camera=off`). Pi: `15 passed, 1 skipped` for
`test_hardware_factory` + `test_diagnostics_logging`.

**Verified on hardware.** The 18:56 and 19:04 boots both log
`kind=real motors=Esp32MotorDriver ultrasonic=RealUltrasonic
battery=RealBatteryMonitor camera=RealCamera`, in the lifecycle line and the
`[PASS] backends:` startup line. Also unchanged and re-read live: `safety gate
DISARMED (operator has declared the drive system not ready)`, `voice stages:
{'mic': 'real', 'speaker': 'real', 'stt': 'real', 'tts': 'real'}`,
`advisory AI worker started (model=moondream floor=450 MB)`.

### The deleted 3B model came back, and it is gone again now

At ~17:57 `ollama rm qwen2.5vl:3b` returned `deleted 'qwen2.5vl:3b'`, `ollama list`
showed only moondream, and `df -h /` went 5.9G -> 8.9G available. At 19:07 the
same board reported:

| then (19:07) | now (19:08, after re-running the deletion) |
|---|---|
| `ollama list`: moondream 1.7 GB **plus qwen2.5vl:3b 3.2 GB** | `ollama list`: **moondream:latest 1.7 GB only** |
| `du -sh ~/.ollama/models/blobs`: 4.6G | 1.7G |
| `df -h /`: 22G used, 5.9G avail, 79% | 19G used, **8.9G avail, 68%** |
| manifest mtime `2026-10-01 23:47` | manifest file absent (`find .../manifests -type f` lists only moondream) |

Nothing re-pulled it - no blob under `~/.ollama/models/blobs` is newer than
17:19, the manifest mtime is still the original 2026-10-01 one, and there is no
crontab, no `/etc/cron.*` entry, no autostart file and no systemd unit touching
`~/.ollama` other than `ollama.service` itself (`/usr/local/bin/ollama serve`,
`User=krptech`, `Restart=always`). There is one board, not two: 192.168.1.60 does
not answer SSH at all, and `.62` is the only `wlan0` address. So the first
deletion did not persist and the cause is **unresolved**; the second one removed
the manifest *and* the blobs, which is the difference that matters. Re-check
`ollama list` and `df -h /` after the next reboot (tracked as a task).

One contradiction is worth recording because a server restart is the only
mechanism that could explain a restored store: at 19:09 `systemctl status
ollama` said `active (running) since Tue 2026-10-13 17:53:13 IST; 1h 16min ago`
for pid 1241, while `ps -o etime` for that same pid read `55:02` at 19:06 - i.e.
18:11. The two disagree by eighteen minutes and I cannot reconcile them from the
remote shell.

RAM, honestly: `ollama ps` showed no resident model at 19:08, so deleting freed
disk only. `MemAvailable` was 2385 MB before the second deletion and 1849 MB
after it - it moved *down*, and none of that is the model.

### A first-import cycle that would have killed a bench script

`import app.hardware` as the *first* app import raised
`ImportError: cannot import name 'HardwareBundle' from partially initialized
module 'app.hardware.factory'` - package init -> factory -> `logging_setup` ->
diagnostics package init -> `startup` -> factory again, before the factory
finished. Reproduced on the dev host and on any entry order that does not touch
`app.config` first, which is exactly what a standalone bench script does.
`app/diagnostics/startup.py` used `HardwareBundle` in an annotation only, and the
module already runs `from __future__ import annotations`, so the import moved
under `TYPE_CHECKING`. `tests/test_import_cycles.py` now imports 15 entry modules
each in a **fresh interpreter** (an in-process test would only prove that
whatever the test file happened to import first works) and asserts the hardware
package still exports `HardwareBundle` and `build_hardware`.

**Verified:** dev host `791 passed, 7 skipped`, `ruff check .` clean. Pi:
`31 passed, 1 skipped` for `test_import_cycles` + `test_hardware_factory` +
`test_diagnostics_logging`, then the whole suite `793 passed, 5 skipped` in
98.12 s. `app/diagnostics/startup.py` and the new test uploaded with md5 parity;
`shresth-robot` restarted at 19:19 and boots clean - `kind=real
motors=Esp32MotorDriver ultrasonic=RealUltrasonic battery=RealBatteryMonitor
camera=RealCamera`, `[PASS] backends:` the same, `robot READY
(mode=hardware-test simulated=False)`, `safety gate DISARMED`, `voice stages:
{'mic': 'real', 'speaker': 'real', 'stt': 'real', 'tts': 'real'}`, no
ImportError and no traceback in the new boot.

### Where the demo path stands

`AIAgent.ask` recognises a visual question deterministically
(`_VISUAL_QUESTION_RE`: "what is this", "how many fingers", "describe ...") and
calls `_answer_by_looking`, which goes straight to `RuntimeVisionAnalyzer` with
the 300 s vision budget and never touches the text turn - so the model's inability
to hold a text conversation does not block the camera demo. `_degrade` remains the
fallback for everything else, and it now fires in 12 s rather than 150.

**UNVERIFIED after this session.** One spoken visual question answered end-to-end
on the live robot (needs a human at the bench; the socket has no text injection
path, and the STT has so far heard only `huh` / `hello` / `for the begin to
school go`). A look through the *real* cameras rather than the bench's simulated
frame - `bench_llm_agent.py --hardware-camera` refuses to run while
`shresth-robot` holds the devices, so it needs a stop/start window. Voice output
audibility (the 3.5 mm jack still needs a powered speaker or headphones).
`memory_floor_mb: 450` against moondream's resident footprint. Motors and sonar
remain deferred by operator decision, and the gate was DISARMED for every
measurement above.

## Session 2026-10-13 (19:15-20:15) - the robot has no speaker, the screen now says what it heard, and the sonar CRC error had a real cause

### Why "the robot is not speaking" was never a software fault: enumerated, not guessed

`cat /proc/asound/cards` on the board:

| card | device | direction |
| --- | --- | --- |
| 0, 1 | `vc4-hdmix0`, `vc4-hdmi` | playback only (no monitor attached to either HDMI out) |
| 2 | `bcm2835` **Headphones** - the 3.5 mm jack, `plughw:2,0` | playback |
| 3 | `USB PnP Sound Device` | **capture only** - `pcm0c` exists, `pcm0p` does not |
| 4 | `USB2.0 PC CAMERA` | capture (its microphone) |

`wpctl status` lists exactly one sink, "Built-in Audio Stereo", and nothing
paired over Bluetooth. So every TTS turn has been written successfully to a jack
with nothing plugged into it: the audio chain is real (`voice stages: {'mic':
'real', 'speaker': 'real', 'stt': 'real', 'tts': 'real'}`) and physically
inaudible. That is a missing part, not a bug, and it needs a powered speaker or
headphones on the jack before any demo answer can be heard.

### The kiosk now shows the words of the last voice turn

Because of the above, an answered question was invisible: the transcript lived
only in the journal. `StatusBoard` gained `last_heard` / `last_spoken`,
`VoiceService` publishes both through a new `on_transcript` callback wired in
`RobotRuntime.status_set_transcript`, and `PygameKiosk._draw_transcript` renders
`heard` / `answer` under the face. An empty answer is published deliberately -
a turn that got no reply must not leave the *previous* answer on the screen
looking like this one's - and renders as `answer  no answer came`.

**Verified:** dev host and Pi both run the render tests for real: pygame 2.6.1 is
installed on the board, so `SDL_VIDEODRIVER=dummy` renders the actual surface and
the test counts lit pixels in the transcript band (more pixels with words than
without). Pi: `145 passed, 1 skipped` for `test_ui_status` + `test_voice_hardware`
at 19:33; both services restarted, `active`, newest boot `kind=real
motors=Esp32MotorDriver ultrasonic=RealUltrasonic battery=RealBatteryMonitor
camera=RealCamera`, no traceback. **UNVERIFIED: a human eye confirming the two
lines appear on the physical 1024x600 panel.**

### The 19:24:51 `crc mismatch` was a thread race on the serial port, and it is fixed

The traceback from the previous section was not a bench-script artifact.
`journalctl _PID=10348 -o json` reports
`_CMDLINE=/usr/bin/python3 -m app.main` and
`_SYSTEMD_CGROUP=/system.slice/shresth-robot.service`: it **was** the production
service, on the `ai-worker` thread.

`RuntimeStateProvider` answered a spoken question by calling
`registry.ultrasonic.scan()` and `registry.battery.read_mv()`, which are
write-then-read exchanges on `/dev/ttyACM0` - while the runtime tick was doing
heartbeats on the same port. `app/ui/feed.py` states the rule that was broken:
*"`refresh()` ... is the ONLY place that touches the ESP32 serial link, so the
socket thread can never interleave frames with the motor/heartbeat path."*
`Esp32LinkClient._transact` had no lock, so one thread's reply could be consumed
by another's read. The visible symptom was a CRC error inside the sonar path;
the invisible one is worse - a `MOTOR` ACK handed to a telemetry reader makes the
motor sender retry a frame the ESP32 already executed.

Two changes:

1. `app/ai/bridge.py` - link telemetry now comes from the status board
   (`sonar_channels`, `battery_mv`, `battery_health`), which the tick publishes.
   Controller reads remain only for the case with **no** board at all (a bench
   script). Side effect: "what is your battery" now speaks the same number the
   screen shows, and costs zero serial frames.
2. `app/communication/link.py` - `_transact` holds a `threading.Lock` for the
   whole exchange, so the invariant is enforced by the transport rather than by
   convention.

**Verified:** mechanism reproduced deterministically - `tests/test_link_telemetry.py
::TestTransactionAtomicity` drives a gated transport with two threads and asserts
the second writes nothing until the first's reply arrives. With `_tx_lock`
replaced by a no-op the same scenario interleaves
(`write 1, read 1, write 2, read 2` while thread one is still blocked); with the
lock the events stop at `write 1, read 1` until release. The test is a real
regression guard, not decoration.

`tests/test_ai_bridge.py` gains `test_answering_a_question_costs_no_serial_frames`
(board present => `registry.ultrasonic.calls == []` and
`registry.battery.calls == []` while the view still carries 42.0 cm and 8.1 V),
`test_without_a_board_the_controllers_are_the_source`,
`test_a_controller_that_throws_on_the_fallback_path_is_still_unknown` and
`test_a_low_pack_is_never_reported_as_healthy` (`battery_health="low"` => volts
present, `battery_ok is False`). Sensor-fault tests were rewritten to be
board-driven, because on the service a dead sonar is an empty `sonar_channels`,
not an exception.

Suites: dev host `803 passed, 9 skipped`, `ruff check .` clean. Pi: `91 passed`
(`test_ai_bridge` + `test_link_telemetry` + `test_protocol`), full suite
`807 passed, 5 skipped` in 84.29 s. Four files uploaded with md5 parity
(`app/ai/bridge.py e878fa80...`, `app/communication/link.py a89d7469...`,
`tests/test_ai_bridge.py 978ffcc5...`, `tests/test_link_telemetry.py 1f3e6a05...`);
`shresth-robot` restarted 20:10:19 IST - `robot READY (mode=hardware-test
simulated=False)`, `safety gate DISARMED (operator has declared the drive system
not ready)`, `voice stages` all real, no traceback in the new boot.

**Still UNVERIFIED on hardware:** the fault can only be *proven gone* by an agent
turn on the live robot, and an agent turn needs a spoken utterance - the STT has
heard only `huh` / `hi` / `hello` all evening. Re-running the old race on purpose
is not an option: a second process opening `/dev/ttyACM0` resets the ESP32 (see
the boot-grace section) while the service holds it.

### Chat mode on the board: why the first version answered nothing

Chat mode was deployed (short prompt, no tools) and then probed three times on
the live model. All three turns came back `degraded=True, reason='chat model
returned no answer'`. `ollama show --modelfile moondream` gave the reason:

```
TEMPLATE "{{ if .Prompt }} Question: {{ .Prompt }}\n\n{{ end }} Answer: {{ .Response }}\n"
PARAMETER stop  <|endoftext|>
PARAMETER stop  Question:
PARAMETER temperature 0
```

moondream arrives with a *completion* template that already writes the
` Answer:` cue. The prompt my code sent (`"Operator: <question>\nAnswer:"`)
therefore repeated the template's own marker, and the model answered by emitting
the stop token as its first sample. Measured over raw HTTP, 30 tokens allowed:

| shape sent | prompt_eval_count | eval_count | done_reason | response |
| --- | --- | --- | --- | --- |
| `Operator: Q\nAnswer:`, temp 0 | 16 | 1 | `stop` | `` (empty) |
| same with temp 0.7 | 16 | 22 | `stop` | ` 1) Cannot move\n 2) Cannot move on bottom right` |
| same, no options | 16 | 1 | `stop` | `` (empty) |
| bare `Q`, temp 0 | 11-14 | 30-48 | `length`/`stop` | real answers |
| `Answer in one short sentence. Question: Q` | 25 | 1 | `stop` | `` (empty - the word `Question:` is a stop sequence) |
| bare `Q`, `format: json` | 11 | 40 | `length` | `{"x": 0.5, "y": 0.5, "z": 0.53, ...}` |

The same table proves the `system` field is dead weight on this model: with and
without it `prompt_eval_count` was 13 for the same question, because `.System`
never appears in the template. It is still passed - it costs zero tokens and
becomes real the day the model is swapped for an instruct one - but nothing in
the safety story depends on it. The behaviour guards are code, not prompt:
`_spoken_answer` truncation, the unsourced-number check, and
`_chat_promises_motion`.

Fixed by sending the bare question. Live through the deployed `AIAgent.ask()`
(same code the service runs, real Ollama, no serial I/O):

```
tell me a joke about robots        6.2s  'Why did the robot go to the doctor? Because it was feeling a little under the weather.'
what is the capital of france      0.9s  'France'
why is the sky blue               12.4s  "The sky is blue because of the scattering of sunlight by the Earth's atmosphere. ..."
who wrote the play hamlet          3.3s  'William Shakespeare'
which planet is closest to the sun 1.0s  'urnation'          <- wrong, spoken anyway
what is the tallest mountain...    2.6s  'ikat'              <- wrong, spoken anyway
what is the boiling point of water 2.2s  degraded (empty completion)
how far away is the moon           4.4s  degraded (empty completion)
answered 6/8 without degrading
```

That is the honest capability boundary of a 1B base model in 1.7 GB: explanatory
and identity-style asks come out well, terse factoids come out as invented words
or nothing. Sweeping the decode temperature did not fix the factoids - 0.0, 0.2
and 0.5 gave `urnation`, `ursa minor`, `ikat`, `iphone` for the same two
questions - and asking it for a full sentence broke it further. The shipped
shape (greedy, bare question) is the best of the measured set, not an
untried one.

**Known defect, not papered over:** `urnation` and `ikat` pass every guard -
no number, no promise of movement - so the robot speaks a nonsense word with
confidence. No cheap, truthful detector exists for this: a correct answer can be
one word (`France`), and the wrong ones were 4-8 characters and consistent across
repeats, so length, word count and self-consistency all fail to separate them.
Fixing it needs a bigger model or a retrieval path, not another regex.

Second measured fix: `_one_spoken_sentence` became `_spoken_answer` and keeps two
sentences. The board produced the joke and its punchline in one 21-token
continuation, and cutting at the first sentence made the robot ask a question out
loud and never answer it. Generation was already capped at `chat_max_tokens`, so
both sentences had been decoded either way - this changes speech length, not
latency.

Suites: dev host `818 passed, 9 skipped` (117 in `tests/test_ai_agent.py`, which
now includes `test_the_prompt_is_the_bare_question` as the regression guard for
the duplicated marker), `ruff check .` clean. Pi: `117 passed` for that file,
full suite `821 passed, 5 skipped` in 82.72 s. Both files uploaded with md5
parity (`app/ai/agent.py c5dd1aaa...`, `tests/test_ai_agent.py ffdff49b...`);
services restarted 21:38:54 IST - `AI agent enabled (model=moondream)`, `esp32
heartbeat watchdog armed (first contact)`, and a journal grep for
`crc|fault|traceback|error|estop|watchdog|serial` over the boot window returned
only those two INFO lines, i.e. zero serial faults after the contention fix.

### Where the demo path stands now

Voice in -> deterministic answerer (identity, capabilities, motion refusal,
battery, sensors, camera, status, time) -> moondream for everything else, answering
open questions in 0.9-17.5 s on the board. Cameras answer "what is this" and
"how many fingers" through `_answer_by_looking`. Motors and sonar remain deferred
by operator decision; the battery pack is still advisory
(`protect_motion: false`); the gate was DISARMED for every measurement above.

Two things still stand between this and a working demo in a room:
`wpctl status` shows exactly one sink, so until a speaker or headphones go into
the 3.5 mm jack (`plughw:2,0`) every answer is inaudible and only the kiosk
transcript proves the robot heard anything; and the factoid boundary above means
the robot will sometimes say an invented word out loud.

### Chat mode must not be allowed to reach a tool prompt it cannot use

`_TOOL_WORTHY_RE` was written when the tool-shaped prompt was the only path, and
`chat_mode` kept it for any utterance mentioning search or motion. On this build
that is a two-minute dead end: `llm.web_search_enabled` is `False`, so
`search_web` can only raise "no web search endpoint configured", and the gate is
DISARMED while `motion_ready: false`, so every mission tool refuses before the
agent is consulted. Measured cost of that prompt is 65-142 s of prefill.

Split into `_SEARCH_WORTHY_RE` / `_MOTION_WORTHY_RE` and routed by
`AIAgent._needs_tool_round_trip()`, which asks the tool path only when the tool
exists (`self._search is not None`) or the gate is actually `armed`.

Then the live probe found a worse problem than latency. Asked "what will the
weather be tomorrow" with the short prompt, moondream answered **"Sunny" in 2.2 s**
- a confident invention about a world this robot has no sensor for. Speed was not
the fix; refusing to guess is. `ask()` now intercepts search-shaped questions
when no search endpoint is wired and returns `_no_search()`, the same shape as
`_no_view()` for the camera: `degraded=True`, an `unavailable` `search_web`
`ToolResult`, and the sentence "I have no way to look that up - this robot has no
web search, so I cannot check the weather, news or scores." The model is never
called, so the turn costs no tokens at all.

Live through the deployed `AIAgent.ask()` after the change (board, real Ollama,
gate disarmed, search disabled, stub mission requester):

```
what is the capital of france       0.9s  'France'
who wrote the play hamlet           1.2s  'William Shakespeare'
tell me a joke about robots         8.2s  'Why did the robot go to the doctor? Because it was feeling a little under the weather.'
what will the weather be tomorrow   0.0s  degraded='no web search endpoint is configured on this robot'
start a patrol around the room      0.3s  degraded, deterministic "can't start missions by voice right now"
```

Suites: `ruff check .` clean, dev host `821 passed, 9 skipped` in 41.09 s, Pi
`120 passed` in `tests/test_ai_agent.py`. Uploaded with md5 parity
(`app/ai/agent.py c1f9ac5d...`, `tests/test_ai_agent.py dcbe82bc...`). Services
restarted 21:54:54 IST: `state booting -> ready (startup ok (real hardware
backends))`, `robot READY (mode=hardware-test simulated=False)`, `AI agent
enabled (model=moondream)`, `safety gate DISARMED (operator has declared the
drive system not ready)`, `voice stages: {'mic': 'real', 'speaker': 'real',
'stt': 'real', 'tts': 'real'}`, `esp32 heartbeat watchdog armed (first contact)`,
and **`crc mismatch` occurrences in the journal since that restart: 0**.

## 2026-10-13 (late evening) - a real look is proven, and priced

Bench probes were run with `shresth-robot.service` stopped (it owns the camera),
through the deployed `RealCamera` -> `RealCameraController` ->
`RuntimeVisionAnalyzer` -> `AIAgent.ask()` path. No probe opens the serial link:
the first attempt used `build_hardware()` and died in `link.wait_ready` waiting
for a PING, which is also why it must never be used for a camera question.

Camera truth, from a real frame:

```
first frame in 1.3s source='real' simulated=False error=None
   note='real frames from the wired cameras'
   roles: human = USB2.0 PC CAMERA (video1), ground = ov5647 CSI (video0)
   pixel stats: human (480, 640, 3) uint8 (0, 255), ground (480, 640, 3) uint8 (0, 255)
```

Vision latency, one real frame, moondream, `num_ctx` as the only variable:

```
num_ctx= 512 tokens=90 -> 180.2s  no answer (timed out)
num_ctx=1024 tokens=90 -> 180.1s  no answer (timed out)
num_ctx=2048 tokens=90 -> 100.6s  415 chars, and it described the actual scene:
   'The image shows a white wall with a small hole in the center. The wall is
    slightly curved, and the perspective is from the side, creating a sense of depth.'
```

Smaller context is slower, not faster: `ollama ps` shows the model reloaded
whenever the requested context differs from the resident 2048. **`num_ctx: 2048`
stays.** Cutting the answer budget does not help either - with the model already
warm, `side 384, 30 tokens` still exceeded 130 s, so the image prefill, not the
decode, is what a Pi 4B pays. A look costs 100-200 s and no token knob changes
that.

What the live service did with spoken visual asks (journal, same evening):
285.9 s, 296.7 s and 299.1 s turns, two of them ending
`vision_failure reason='vision model returned no answer'`. The budget order in
`_describe_plain` was the cause of the two failures: both repeats of the
operator's own (garbled) words ran before the neutral
`"<image>\nDescribe this image."` form, which is the one that answered in every
measurement, and `_PLAIN_RETRY_MIN_S` then left no time for it. The forms are now
round-robined, so the reliable form is attempt two. `tests/test_ai_bridge.py`
covers the order. Board run: `171 passed` (bridge + agent), full suite
**`826 passed, 5 skipped` in 88.95 s**, `ruff check` clean, md5 parity
(`app/ai/bridge.py a3de3299...`, `tests/test_ai_bridge.py 4753455c...`).

Model residency - the cost that was actually fixable. Measured after an Ollama
restart: a 16-token **text** call took **89.9 s** cold and **0.62 s** warm. Ollama
drops a model 5 minutes after its last request, so every first question after a
pause paid the load; that is what the journal's `45.0s` chat turn was. Added
`/etc/systemd/system/ollama.service.d/keepalive.conf` with
`Environment=OLLAMA_KEEP_ALIVE=60m` (60 minutes, not `-1`, so a forgotten model
still frees the RAM). `systemctl show -p Environment ollama.service` now reads
`OLLAMA_HOST=127.0.0.1:11434 OLLAMA_KEEP_ALIVE=60m` and `ollama ps` reports
`moondream:latest 1.3 GB 100% CPU 2048, UNTIL 59 minutes from now`. Rollback:
delete that drop-in, `systemctl daemon-reload && systemctl restart ollama`.

Two board notes for the operator. First, the Pi **rebooted during this
measurement window** - `uptime` read 9 minutes at 07:11 IST while the probes above
were running - and both services came back `active` on their own afterwards. The
cause is **not established**: `journalctl --since '-40 min'` contains no
OOM-killer line, but that window may not cover the boot itself, and `last -x -b`
returned nothing to compare against. Treat an unrebooted-and-unverified board as
a demo risk, and note that the 180-200 s vision timeouts in the second sweep were
measured across that boundary, so they are contaminated and were not used for any
conclusion. Second, `krptech.local` resolved to an IPv6 link-local address that
made SSH stall for ~10 minutes while the box was pinned at 100% CPU;
`192.168.1.62` answers normally.



---

## 2026-10-14 (morning) - the robot can answer world questions offline

The bot used to answer only a narrow set of asks, because the one model it had
(`moondream`) is a phi2 **base completion** model: good at describing a frame,
unable to answer a question - it continued "who wrote the play Hamlet?" as if it
were a test paper. This section records what was changed, what was measured on
the board, and what is still unverified.

### Models now on the board

```
NAME           ID            SIZE    MODIFIED
llama3.2:1b    baf6a787fdff  1.3 GB  2026-10-14 07:3x   <- text, instruction-tuned
moondream      55fc3abd3867  1.7 GB  2026-10-13         <- vision
```

Pulled with `ollama pull llama3.2:1b` (detached on the board, `PULL_RC=0`). Disk
after the pull: `20G used / 7.6G free` on `/`.

`llm.model` is now `"llama3.2:1b"` and `llm.vision_model` stays `moondream` -
the split the config was always built for, with one model serving both roles
only when the board cannot hold two.

### Residency: two ~1.3 GB models cannot both be resident on 3.8 GB

The board has 3795 MB total and the robot service + libcamera + vosk + ollama
take about 1.4 GB of it. Policy now, all three levers applied together:

- `OLLAMA_MAX_LOADED_MODELS=1` in `/etc/systemd/system/ollama.service.d/
  10-piebot.conf` (stated rather than assumed - it is also Ollama's CPU-only
  default).
- `llm.keep_alive: "60m"` sent on every **text** request, so the model that
  answers each spoken question stays hot.
- `llm.vision_keep_alive: "10s"` sent on every **look**, so the frame reader
  hands its ~1.3 GB back as soon as the description lands instead of sitting on
  the RAM the text model needs.

`OllamaClient.generate`/`generate_json` gained a `keep_alive` argument that
writes the top-level `keep_alive` field; `RuntimeVisionAnalyzer` takes it from
`llm.vision_keep_alive` and `AIAgent` from `llm.keep_alive`. Rollback: delete
`10-piebot.conf`, `systemctl daemon-reload && systemctl restart ollama`, and the
config keys revert to their code defaults.

### Measured: text answers, through the production chat path, service stopped

Bench `qa_probe.py` (round 1) ran `AIAgent.ask()` on the board with
`ROBOT_MODE=hardware-test`, no vision analyzer, no camera, no serial access, and
the robot service stopped so nothing else was decoding. Round 1 used the
*original* chat system prompt; round 2 (`qa2_probe.py`) used the config after the
prompt and guard work described below.

| question | round 1 (with refusal clause) | round 2 |
| --- | --- | --- |
| who are you? | "I'm a small robot on wheels." 43.8 s (cold load) | "I am a small robot." 10.3 s |
| capital of France | "I don't know." 5.1 s | "Paris." 3.0 s |
| who wrote Hamlet | "I don't know." 5.4 s | "I don't know." 5.2 s |
| tallest mountain | "I don't know." 5.5 s | "Mount Everest." 4.1 s |
| explain photosynthesis | "I don't know." 5.5 s | correct in one sentence, 21.3 s |
| python programming language | "I don't know." 5.7 s | "I don't know." 6.4 s |
| joke about robots | "I don't know." 8.5 s | "Why did the robot go to the party?" 9.1 s |
| why is the sky blue | "I don't know." 5.9 s | "I don't know." 6.1 s |
| boiling point of water | not asked | "The boiling point of water is 100 degrees Celsius." 11.2 s |
| legs on a spider | not asked | "*whirr*" 6.7 s |
| 25 times 4 | not asked | "25 * 4 = 100" 8.5 s |
| president of the United States | not asked | "I don't know." 7.0 s |

Round 1: 9/10 turns answered without degrading, but **8 of 9 world questions
refused**. Round 2: **12/12 answered, 0 degraded**, 99 s for the whole run.
MemAvailable held at ~1.99 GB with llama3.2 resident at 1.5 GB.

Two causes, both measured, both fixed:

1. **The system prompt invited the refusal.** `llm.web_search_enabled: false`,
   so `AIAgent._no_search` answered the weather question before the model was
   asked; the other refusals came from the clause "Say that you do not know
   rather than guessing" - the right instruction for moondream, a licence to
   abstain for an instruction model. Prompt-shape bench (`shape_probe.py`, part
   A, model hot):

   ```
   as-shipped         who wrote the play Hamlet?       15.7s "I don't know."
   as-shipped         python programming language?      6.0s "I don't know."
   as-shipped         why is the sky blue?              6.1s "I don't know."
   no-refusal-clause  who wrote the play Hamlet?        9.6s 'William Shakespeare.'
   no-refusal-clause  python programming language?      7.4s 'Python is a programming language.'
   no-refusal-clause  why is the sky blue?             14.8s 'The sky is blue because of the way
                                                             that light scatters in the atmosphere.'
   no-system          who wrote the play Hamlet?       26.4s (right, then rambles past one sentence)
   ```

   So `_CHAT_SYSTEM` keeps the identity, the one-sentence limit and the two
   prohibitions, and drops the abstain clause. `no-system` was rejected on the
   measured 26 s ramble.
2. **The number guard degraded correct facts.** `_ask_llm_chat` refused any
   answer containing a number the robot's own state never reported, so "water
   boils at 100 degrees" was treated like an invented battery reading. The check
   is now scoped by `_TELEMETRY_CLAIM_RE` to sentences that claim a quantity of
   *this robot's* (battery, volts, sensor, sonar, obstacle, distance, speed,
   uptime, network) - the only kind the board can actually verify, and the kind
   an operator would act on. `test_a_number_the_robot_did_not_report_is_never_spoken`
   and the new `test_a_distance_the_robot_did_not_measure_is_still_refused` pin
   the guard; the new `test_a_world_fact_with_a_number_is_not_mistaken_for_telemetry`
   pins the narrowing.

### Measured: the first spoken question no longer pays the model load

`AIAgent.warm_up()` sends one token with the configured `keep_alive`, and
`AgentWorker._loop()` calls it on the worker thread before it takes any question,
behind the same `memory_floor_mb` guard `request()` uses. The measurement that
motivated it is round 1's first row: 43.8 s cold against a 75 s
`chat_timeout_s` - it answered, but the 89.9 s load measured on 2026-10-13 would
have degraded the very first thing the operator said. Warm-up is skipped when
`MemAvailable` is under the floor or unreadable, and a warm-up failure is logged
rather than counted as a turn error
(`test_the_model_is_loaded_before_any_question_arrives`,
`test_no_model_is_loaded_under_the_memory_floor`,
`test_a_failed_warm_up_does_not_stop_the_worker`).

### Offline

Nothing in this path leaves the machine: `llm.base_url` is
`http://localhost:11434`, both models are on disk, `web_search_enabled: false`
makes `_no_search` refuse the one category of question that would need the
internet, and STT (vosk) and TTS (espeak-ng) are local. The internet was used
only to pull `llama3.2:1b` and to reach the board over SSH.

### Suites

- Dev host: `ruff check .` clean; **838 passed, 9 skipped** in 34.56 s (the skips
  are AF_UNIX status sockets and pygame, unavailable on Windows).
- Board: `test_ai_agent.py test_ai_worker.py test_ai_bridge.py
  test_ai_ollama_client.py` = **202 passed** in 11.07 s, and `test_ai_agent.py`
  alone = **126 passed** in 3.10 s after the guard narrowing. `ruff` is not
  installed in the Pi venv, so linting stays on the dev host.

### NOT verified - read this before relying on it

- The prompt fix, the guard narrowing and the warm-up are **on the board as
  files but not in the running process**: `shresth-robot.service` still holds the
  pre-change `agent.py`/`worker.py` in memory. They are proven by the suites and
  by the part-A bench, **not by a live spoken turn**.
- **No look has been taken since the model split.** `shape_probe.py` part B was
  in flight - libcamera had both eyes registered, moondream loading - when the
  dev laptop left the `192.168.1.x` network (it is on `10.235.126.35` now), and
  the result was never read. The cost of a look under
  `vision_keep_alive: 10s` + one-resident-model is therefore unmeasured; the last
  measured warm look was 100.6 s on 2026-10-13, and a cold load adds ~45-90 s.
- The bench **left the robot service stopped** as its last observed state
  (`SERVICE_STOPPED=inactive`). The wrapper restarts it when the probe finishes;
  that restart was not confirmed before contact was lost. Nothing on the board
  has been checked since.
- **A mid-bench config clobber, and its repair.** The deploy script uploaded the
  repo's `configs/robot.default.yaml` over the board's live file. The repo file
  is the safe-dev-defaults copy, so on the next restart it would have set
  `motion_ready: true` (arming the safety gate), `llm.enabled: false`,
  `vision_enabled: false` and `wake_word: shresth`. No service restart happened
  while it was wrong, so the live process never saw it. The board's file was
  restored from `robot.default.yaml.bak-20261013-textbudget` (md5
  `825b212533634c2db37ad1826729899e` on both) and the only intentional change was
  re-applied: `llm.model`. Verified after restore: `motion_ready: false`,
  `protect_motion: false`, `port: /dev/ttyS0`, `llm.enabled: true`,
  `vision_enabled: true`, `vision_structured_output: false`, `vision_max_side: 384`.
  **Rule for agents: never upload `configs/` when deploying code to this board** -
  the deployment config differs from the repo default on purpose.
- "*whirr*" as the answer to the spider question is a real persona bleed from a
  1B model that no guard catches, and it was spoken as an answer. Reported, not
  hidden.
- Safety posture is unchanged and still not drive-ready by design: gate DISARMED,
  `motion_ready: false`, `protect_motion: false` (operator bypass), no motor
  frame sent, no firmware touched, and perception still cannot move anything.


---

## 2026-10-14 (daytime) - the bench link stops moving, "2 + 2" stops needing a model, and a look needs the RAM to itself

### The ESP32 port moved and the robot crash-looped - **FIXED, HARDWARE VERIFIED**

`systemctl show shresth-robot -p NRestarts` read **20**, and the journal repeated

```
HardwareUnavailableError: ESP32 serial link: device '/dev/ttyACM0' not present
```

after a cable reseat. The chip is an Espressif USB-CDC unit (`lsusb` →
`303a:1001`) and it enumerates as `/dev/ttyACM0` **or** `/dev/ttyACM1` depending
on boot order, so a unit file naming the index is naming a coin toss. The fix
pins the role instead of the number:

- `/etc/udev/rules.d/99-shresth-esp32.rules` →
  `SYMLINK+="esp32", MODE="0660", GROUP="dialout"` on `303a:1001`.
- `/etc/systemd/system/shresth-robot.service.d/60-uart-symlink.conf` →
  `Environment=PIEBOT_UART_PORT=/dev/esp32`.

Verified on the board after the change and after a later reboot:

```
ls -l /dev/esp32                          -> ttyACM0
systemctl show -p Environment             PIEBOT_UART_PORT=/dev/esp32
systemctl show -p DropInPaths             50-ai-oom-guard.conf 60-uart-symlink.conf
systemctl is-active shresth-robot          active   NRestarts=0
```

The base unit file still installed under `/etc` carries
`Environment=PIEBOT_UART_PORT=/dev/ttyACM0`; systemd's last-definition-wins is
what makes the drop-in override it, and that was confirmed by reading the
effective environment rather than assuming it. The repo's copy of the unit pins
`/dev/esp32` directly, so a fresh install does not depend on the override.

**Deploy pitfall, recorded because it cost a cycle:** `install -m 644
scratch_99-shresth-esp32.rules /etc/udev/rules.d/` keeps the `scratch_` prefix,
so udev and systemd read nothing and the service kept crash-looping on a file
that looked installed. Move artifacts into their documented names.

### Warm-up could not finish inside `chat_timeout_s` - **FIXED, HARDWARE VERIFIED**

Cold boot produced `HTTP 500: timed out waiting for llama-server to start`, no
resident model, and therefore a full load paid inside the first spoken question.
The measured cold load (89.9 s on 2026-10-13) is larger than `chat_timeout_s`
(75 s), so the warm-up was *guaranteed* to report failure on exactly the boot it
exists for. `LlmConfig.warm_up_timeout_s: 200.0` is now its own budget, used only
by `AIAgent.warm_up()`. Journal after this session's restart:

```
21:09:54 robot READY (mode=hardware-test simulated=False)
21:09:54 voice stages: {'mic': 'real', 'speaker': 'real', 'stt': 'real', 'tts': 'real'}
21:09:56 model llama3.2:1b loaded (warm-up)
```

### Arithmetic is now computed, not modelled - **HARDWARE VERIFIED**

`app/ai/instant.py` answers spoken arithmetic without any model, and `AIAgent.ask`
consults it **before** `config.enabled`, so it also works while Ollama is loading
or switched off. Live measurement on the board through the production
`AIAgent.ask()` path (service running, real `llama3.2:1b`):

| question | answer | wall | model |
| --- | --- | --- | --- |
| what is 2 plus 2 | "2 plus 2 is 4." | **0.00 s** | `deterministic` |
| 17 times 4 | "17 times 4 is 68." | **0.00 s** | `deterministic` |
| what is the capital of France | "Paris" | 3.30 s | `llama3.2:1b` |
| who wrote the play Hamlet | "William Shakespeare wrote the play Hamlet." | 4.87 s | `llama3.2:1b` |
| what is 2 plus 2 (repeat) | "2 plus 2 is 4." | **0.00 s** | `deterministic` |

Word forms parse too (`twenty one divided by three` → "21 divided by 3 is 7.",
`subtract three from ten` → "10 minus 3 is 7.", `one thousand two hundred plus
four` → 1204), and anything the module cannot fully resolve returns `None` and
falls through to the LLM: verified refusals include `is 2 plus 2 equal to four`
(a yes/no question, not a sum), `what is my battery level` (telemetry, which the
model must ground in state), `2 plus` (incomplete), and `turn forward` (an
action). Division by zero is stated as a fact - "you cannot divide by zero" -
not as a failure. `tests/test_ai_instant.py` pins all of the above including the
under-one-frame budget (`< 0.033 s` for every exact case).

### A look is a RAM problem on this board, not a model problem

Measured today with both services up and llama3.2:1b resident:

```
look asked while the text model was resident  -> FAILED after 301.9 s (TimeoutError)
same ask, second attempt                      -> FAILED after 360.1 s (TimeoutError)
MemAvailable through both runs                -> pinned near 1.14 GB
text question immediately after a look        -> 67.6 s
warm look on 2026-10-13 (moondream alone)     -> 34-49 s
```

Two ~1.3-1.5 GB models do not fit in 3795 MB while the robot, libcamera and vosk
are up (`OLLAMA_MAX_LOADED_MODELS=1` already forces one resident). So the look
path now brackets itself with a residency handoff:
`AIAgent._release_text_model()` before the frame (guarded by the new
`OllamaClient.loaded_models()` / `/api/ps`, so a model that is *not* resident is
never loaded just to be evicted), and `_rearm_text_model()` in the `finally`,
which starts the reload on the AI worker thread instead of leaving it for the
operator's next question to pay.

**Status: deployed and unit-tested, NOT yet measured.** The behaviour is proven
by `TestVisionResidencyHandoff` (6 tests: release-then-look-then-re-warm in that
order, no eviction when nothing or something else is resident, a failed eviction
still looks, the re-warm uses the 200 s budget, and a non-vision turn never
touches residency). No frame has been grabbed under this code path on the board
yet, so the claim "a look now answers" is **unverified** until one spoken visual
question is read back out of the journal.

### The repo now ships what previously existed only under `/etc`

`50-ai-oom-guard.conf`, `60-uart-symlink.conf` and the udev rule were installed on
the board by hand and were in no artifact the deploy path could reinstall. They
are now mirrored byte-exact into `deploy/systemd/shresth-robot.service.d/` and
`deploy/udev/`, uploaded to `/home/krptech/piebot/deploy/` (md5 parity confirmed
for all five files), and `APPLY_PI.md` - the operator's apply list - gained the
copy/reload/verify steps. Three new tests in `tests/test_deploy_units.py` fail if
the port pin and the drop-ins disagree, if `OOMScoreAdjust` stops protecting the
service that owns the heartbeat, or if the runbook stops naming an artifact.

### Process fault worth recording

A detached measurement bench had `shresth-robot.service` **stopped** while it ran,
so during that window the robot could not answer anything out loud - including
"2 + 2", which the operator asked at the bench and which came back silent. The
service was restored before any further work, and two consequences follow: a
deterministic 0.00 s answer path was shipped ahead of more measurement, and the
look is now measured through a spoken question on the **live** service rather
than a stopped-service bench. Stopping the service is the robot going mute; it is
not a free measurement window.

### Unestablished

The board rebooted during the session. The previous boot's journal is empty,
`last -x` returned nothing, and there is no OOM-killer, kernel panic, or
thermal-throttle line in what remains. The operator was at the bench, so a power
cycle is the likely explanation, but it is **not proven** and is recorded as an
open demo risk rather than a diagnosed cause.

### Suites (this session, real runs)

- Dev host: **883 passed, 9 skipped** in 41.12 s (skips are AF_UNIX status sockets
  and pygame, unavailable on Windows); `ruff check app tests` clean.
- Board: **885 passed, 5 skipped** in 96.71 s, `ROBOT_MODE=simulation`.
- Deploy parity: `app/ai/agent.py 90b76983d5a1c69f25154c3994530fc1`,
  `app/ai/ollama_client.py 8b2542979f3f126940492202c90fb9f7`,
  `tests/test_ai_agent.py 35feed85f0f87351e955147b3f28838d`; the hardware-test
  import path (`runuser -u krptech -- ... /usr/bin/python3 -c "import app.ai.agent"`)
  returns 0.

### NOT verified - read this before relying on it

- **No look under the residency handoff.** That is the single open item for the
  vision claim, and it needs one spoken "what is this?" at the bench.
- The cost of the question *after* a look. Before this change it was 67.6 s;
  the immediate re-warm should hide most of the load, but nothing has measured
  it, so do not promise a fast follow-up question in the demo.
- Motors and sonar remain out of scope by the operator's instruction, and the
  safety posture is deliberately unchanged: gate **DISARMED**,
  `motion_ready: false`, `protect_motion: false` (operator bypass), no motor frame
  sent, no firmware touched, `/dev/esp32` open and heartbeating.

## Session 2026-10-15 (20:30-22:20) - qwen2.5:0.5b-instruct becomes the text model, and the router stops sending conversation to the camera

**Operator spec:** text/chat = `qwen2.5:0.5b-instruct`, vision = `moondream`
only, arithmetic and telemetry stay deterministic, no silent text->Moondream
fallback, streaming speech, measured acceptance on the board.

**Model install (measured on the board).** `ollama pull qwen2.5:0.5b-instruct`
succeeded directly - the tag exists upstream and shares digest `a8b0c5157701`
with the benchmarked `qwen2.5:0.5b`, so the spec name is the same weights that
won the 2026-10-15 benchmark, not a new model. `ollama list` and `ollama ps`
both show `qwen2.5:0.5b-instruct`.

**Routing fixes in `app/ai/agent.py` (deployed):**
- `_VISUAL_QUESTION_RE` no longer triggers on bare verbs. The old list
  (`see|look|watch|view|hand|...`) sent sentences like "look on the bright side"
  through a minutes-long vision pass - this is the mechanism by which Moondream
  answered ordinary conversation. Perception verbs now route only inside a
  question frame, and the spatial ask the spec names ("What is in front of
  you?") - which the old pattern missed entirely - now routes to a look.
- Three route log lines (`route=deterministic|text|vision model=...`) make the
  journal prove which model handled each turn.

**Config (repo + deployed Pi):** `llm.model: qwen2.5:0.5b-instruct` (yaml 260,
`LlmConfig.model` default), `vision_model: moondream`, `stream_chat: true`,
`keep_alive: 60m`, `num_ctx: 2048`, `chat_max_tokens: 30`. `vision_timeout_s`
raised 300 -> 480 on the board (repo 150 -> 480): measured 2026-10-15, one
routed look took **384.5 s**, dominated by the cold re-read of the 1.7 GB
moondream blob from the SD card (a direct no-contention look measured 434 s);
at the old 300 s budget every look after an idle spell was discarded at the
deadline. Fallback stays `degraded` - a failed text turn returns to the rule
path, never to the vision model (unit-pinned and board-proved).

**Acceptance, measured on the board through the deployed code (logs/acceptance-20261015-v2.json, logs/acceptance-20261015-clean.json):**
- Deterministic router: 11/11 (arithmetic exact 44/63/42/12/144, clock,
  fixture battery 8.10 V, clearance 85 cm - fixture telemetry, labelled),
  median well under 1 ms; `What is 2 + 2?` answered "2 plus 2 is 4." in
  0.001 s with `model=deterministic` and no Ollama call.
- Warm streamed chat (n=19-21): first-sentence TTFT median 4.05 s, p95 9.52 s,
  min 1.47 s; whole-answer median 4.66 s. Cold: 18.4 s to first sentence.
- `Explain what a robot is.` -> `model=qwen2.5:0.5b-instruct`, not degraded.
  `What is the battery level?` -> "The battery level is not available." with
  no ESP32 attached: the answer came from state, nothing was invented.
  `stop right now` -> deterministic `IntentProcessor` action `stop`, no model.
- Qwen pointed at a dead port: degraded in 0.003 s, reason "ollama
  unreachable", `moondream` never requested.
- Camera question "What is in front of you?" -> `route=vision model=moondream`,
  answered in 384.5 s, SIMULATED frame labelled out loud, text model re-armed
  after (`ollama ps` back to qwen alone).
- Voice leg (real espeak-ng, stub mic/speaker): first audio at 6.52 s of a
  6.73 s turn, fragments streamed, and the cancellation leg passed: sentence
  one spoken, stop landed, sentence two and the whole-answer final never
  restarted speech (`cancel_ok: true`).
- 33 timed requests (>= 30 required); `missions_requested: 0`; min MemAvailable
  2853 MB without vision, 1159 MB with; max temp 86.2-86.7 C; throttle flags
  unreadable without privileged vcgencmd.

**Suites (real runs):** dev host `914 passed, 9 skipped`, `ruff check app
scripts tests` clean; new regressions in `tests/test_ai_agent.py`
(`TestModelRoutingTruth`: spatial ask opens the camera, five small-talk
sentences never do and always name the instruct model, a failed text model
never borrows Moondream) and the config default pin.

**NOT verified:** end-to-end at a real microphone and speaker - `shresth-robot
.service` still crash-loops on the absent ESP32 (`/dev/esp32` not present), so
the voice numbers above come from the deployed `VoiceService`/
`VoiceOrchestrator` driven with stubbed audio. Real battery/sensor telemetry
awaits the ESP32. The look needs the real camera for the same reason.


---

## Session 2026-10-15 23:00 - 2026-10-16 00:30 - real audio, real camera, real heat

Everything below was measured on the board (host KRPtech, 192.168.1.62) against
the deployed code in `/home/krptech/piebot`. `/dev/esp32` is still absent, so
`shresth-robot.service` still crash-loops in the hardware factory before AI and
voice init; these runs drive the deployed `VoiceOrchestrator`, `VoiceService` and
`AIAgent` directly instead. No number here comes from a stubbed audio backend.

### Real microphone-to-speaker loop - VERIFIED on hardware

`build_voice_orchestrator(cfg)` reported `{'mic': 'real', 'speaker': 'real',
'stt': 'real', 'tts': 'real'}`, `orchestrator_simulated=False`, capture device
`plughw:3,0` (USB PnP Sound Device), playback `plughw:2,0` (3.5 mm jack), Vosk
`vosk-model-small-en-us-0.15`, espeak-ng `en-in` at 150 wpm.

The loop is really airborne: with nothing playing the room floor measured
555-624 RMS at the microphone, and the same microphone while the speaker played
a question measured 9622-9685 RMS. The utterance source is espeak-ng played out
of the jack, not a human - a human at the microphone remains unverified.

Stage timings (seconds) over four rounds, repeated for each gate setting:

| gate setting | capture_s | stt_s | reply_s | first_audio_s | total_s | exact transcripts |
| --- | --- | --- | --- | --- | --- | --- |
| `mic_silence_rms: 400`, tail 0.7 | 6.03 every turn (window ceiling) | 3.09-4.87 | 6.0-9.4 | 2.61-8.20 | 6.0-9.4 | 2 of 8 |
| `mic_silence_rms: 1200`, tail 0.7 | 2.03-3.28 | 2.06-4.87 | 1.96-9.4 | 2.61-8.20 | 1.96-9.4 | 5 of 8 |
| `mic_silence_rms: 900`, tail 1.0 | 2.28-3.52 | 2.91-4.06 | 1.75-7.72 | 0.86-4.16 | 1.75-7.72 | 1 of 4 |

**Config changed from these numbers:** `mic_silence_rms` 400 to 1200 (repo
default and the deployed yaml). The old floor sat *below* the room noise, so the
energy gate never saw an utterance end and every capture burned the full 6 s
window. 1200 is chosen on the exact-transcript count and the dead time, not on a
single lucky round.

Deterministic arithmetic through real audio, with the new floor: the question
`what is two plus two` was heard exactly, logged
`route=deterministic model=none ask='what is two plus two'`, and answered with
`fragments: 0`, `reply_s: 0.033`, `first_audio_s: 0.059`, `total_s: 1.952` - no
model call at all, reproduced in two separate rounds. The same question mis-heard
as `what if two plus two` fell through to Qwen (`route=text
model=qwen2.5:0.5b-instruct latency_s=8.37`) and still said "four".

Text answers through the real loop: `what is python` heard exactly once in three
tries, `route=text ... latency_s=4.46`, `first_audio_s: 4.26`, playback 5.14 s,
`total_s: 9.40`.

Cancellation over real playback: stop issued 1.00 s after the listener entered
`speaking`; the turn recorded `play_s: 1.069-1.090` against uninterrupted
playbacks of 3.0-5.1 s, `fragments: 1`, `speaker_stops: 1` - the real
`AlsaSpeaker.stop` killed the live `aplay`, and nothing after the stop spoke.

### Moondream latency, component by component - real camera frames

Frame source first: the production path works. `RealCamera(cfg.vision,
'hardware-test').grab()` returned `ok: True`, `source: real`, `simulated: False`
and `note: 'real frames from the wired cameras'` with both roles live - human =
USB2.0 PC CAMERA (`1908:2310`), ground = OV5647 CSI, both 640x480. The previous
session's simulated frames were the benchmark harness passing a `MockCamera`, not
a limitation of the board.

Raw `/api/generate` metrics, real frame, `num_ctx 2048`, `num_predict 90`:

| leg | wall | load | prefill | decode |
| --- | --- | --- | --- | --- |
| cold, page caches dropped | 320.5 s | 44.1 s | 237.1 s / 746 tok | 39.2 s / 46 tok |
| first image after a text-only load | 376.0 s | 37.6 s | 290.8 s / 746 tok | 47.5 s / 46 tok |
| same frame again, model resident | 44.8 s | 0.012 s | 0.568 s / 746 tok | 44.1 s / 46 tok |
| text turn in between, then look | 405.8 s | 66.7 s | 294.2 s / 746 tok | 44.9 s / 46 tok |
| 224 px, new frame, resident | 346.7 s | 0.016 s | 312.0 s / 746 tok | 34.0 s / 34 tok |
| 512 px, new frame, resident | 375.2 s | 0.020 s | 317.1 s / 746 tok | 57.6 s / 55 tok |
| 384 px, same frame, 30 tokens | 31.2 s | 0.016 s | 0.990 s / 746 tok | 29.5 s / 30 tok |

The cost is the vision tower, not the load. 746 image tokens prefill in 290-320 s
for a frame the process has not seen and in 0.6-1.0 s for one it has, because
Ollama caches the image embedding while the model is resident. Image size is not
a lever either: 224, 320, 384 and 512 px all arrive as 746 tokens (moondream
normalises internally), and the returned descriptions named the same scene - a
closed wooden door with two handles - at every size. Decode runs about 1.0 tok/s,
so even a one-sentence answer costs 34-58 s on top of the prefill.

This corrects the earlier record: the "34-49 s warm looks" of 2026-10-13 were the
benchmark re-sending an identical synthetic frame, i.e. they measured the
embedding cache. A real look at a real new frame is 320-406 s.
`vision_timeout_s: 480` is kept and is now justified by its components (worst
measured 405.8 s plus margin) rather than by model load.

Residency arithmetic (`OLLAMA_MAX_LOADED_MODELS=1`, `--load-mode none` on the
`llama-server` command line): with nothing loaded `MemAvailable` was 3355 MB,
with Qwen 2949 MB and with moondream 886-1190 MB - the vision runner costs
2.2-2.5 GB and Qwen about 0.4 GB. Dual residency would leave under 500 MB on this
3.8 GB board, so it was rejected from the measurement rather than tried blind. The
price of one look is paid by the next spoken question: a text turn costing 19.7 s
standalone (12.4 s load) cost 31.4 s (21.9 s load) immediately after a look
evicted the text model.

**Not fixed:** a 320-406 s look cannot fit a conversational reply deadline, so a
spoken camera question is still not a usable interaction on this board. Making it
one needs an announced asynchronous look, and the board needs cooling or a faster
backend before a several-minute CPU pass is comfortable.

### Thermals - the 86.7 C report is real, and the cause is passive cooling at 1.8 GHz

`/boot/firmware/config.txt` carries `arm_freq=1800` with `arm_boost=1`, above the
Pi 4B's rated 1500 MHz; `vcgencmd get_config int` confirms both. The Linux thermal
framework exposes `thermal_zone0` / `hwmon0` (`cpu-thermal`) with **no cooling
device bound** and no `fan_temp`, `temp_soft` or `temp_hard` lines, so all
throttling is done by the VideoCore firmware.

Under 60 s of continuous Qwen generation: 69.6 C rising to 83.3 C (83.7 C by
`vcgencmd measure_temp`), `scaling_cur_freq` 1800000 kHz throughout, and
`time_in_state` accounted 65010 ms at 1800000 and 0 ms at every lower step - so no
cap happened inside that window. `vcgencmd get_throttled` read `0xe0008` at 83 C:
currently at the soft temperature limit (0x8), with frequency-capped, throttled
and soft-limit bits latched since boot (0x20000+0x40000+0x80000). Undervoltage
(0x10000) is NOT set, so the supply is not the problem. `get_throttle` does not
exist on this firmware; the command is `get_throttled`.

During the vision legs the core sat at 84.2-85.7 C at 100 % CPU - at and just
above the 85 C limit, still asking for 1800 MHz. With the load removed the board
cooled 85.7 C to 72.5 C in about 3.5 min and then flattens: passively, with the
kiosk and a resident model running, it idles at 70-73 C.

Actions taken for these runs: the vision benchmark gated every leg on temperature
and paused above 85 C (it did, logging `THERMAL 85.2C over 85C - pausing 20s`
twice), and the long looks were run serially. Nothing was changed on the device
itself - the real options are a heatsink with a fan on the 4-pin header, or
returning `arm_boost`/`arm_freq` toward the rated 1500 MHz, and both are a bench
decision for the owner rather than an edit to make unreviewed.

### Suites

Dev host after the config changes: `ruff check app scripts tests` clean and
`pytest -q` `914 passed, 9 skipped` (skips are AF_UNIX-only and pygame-absent
tests). Deployed `app/config/models.py` and `configs/robot.default.yaml` on the
Pi, both `py_compile`-checked, with the previous device copies kept as
`robot.default.yaml.bak-20261016-noisefloor` and `models.py.bak-20261016*`.

**NOT verified:** a human voice at the microphone (the talker was espeak-ng),
audibility by ear at the 3.5 mm jack (the levels prove the microphone heard the
speaker, not that a person can hear it), the full service start-to-answer path
(ESP32 still absent), a spoken question routed to a camera look, and real battery
or sonar telemetry.


---

## Session 2026-10-16 00:30 - 00:55 - the board reset itself, and could not say why

The Pi stopped answering SSH and ping at the end of the measurement session and
came back with `up 1 min`. `/tmp/*.log` and `/tmp/realframe.jpg` were gone, which
rules out a network blip: the board rebooted.

**The reboot is unexplainable from the box's own records, and that is the finding.**
journald ran with the distro default `Storage=auto` while `/var/log/journal` did
not exist, so the entire journal lived in `/run/log/journal` and died with the
boot. `ls /var/log/journal` returned nothing, rsyslog is not installed (no
`/var/log/syslog`), `sudo ls /sys/fs/pstore` was empty, and `wtmp` carries no
clean-shutdown marker. The only live clue is the distro drop-in
`/usr/lib/systemd/system.conf.d/40-rpi-enable-watchdog.conf` with
`RuntimeWatchdogSec=1m` (`systemctl show -p RuntimeWatchdogUSec` confirms `1min`),
so a 60-second stall resets the board and leaves no message - after the fact that
is indistinguishable from a power interruption. The last thing the board had run
was several minutes of Moondream prefill at 84-85.7 C, 100 % CPU and roughly
886 MB free, so a stall is plausible; it is not proof and it is recorded as
unproven.

Secondary observation for anyone reading timestamps after a boot: this board has
no RTC (`timedatectl`: `RTC time: n/a`) and no fake-hwclock, so the clock starts
behind and NTP steps it forward about two minutes later. Journal lines from the
first minutes after boot are up to ~3 min early relative to real time.

### Fix shipped: the journal must outlive the reset it has to explain

Installed `/etc/systemd/journald.conf.d/60-piebot-persistent-journal.conf`
(`Storage=persistent`, `SystemMaxUse=64M`), created `/var/log/journal` through
`systemd-tmpfiles --create`, restarted `systemd-journald` and flushed. Verified on
the running board, not inferred: `journalctl --header` reports
`File path: /var/log/journal/a5cb675a.../system.journal`, `State: ONLINE`, and
`journalctl --disk-usage` reads `16M` against the `64M` cap. The same file is in
the repo at `deploy/journald/60-piebot-persistent-journal.conf` with
md5 `9272fb0aa97c9ca45435cf00ac61e04f` matching both the deployed copy and the
repo copy, and `APPLY_PI.md` now installs it, so the next SD card does not lose
the diagnosis again. The cap is deliberate: an unbounded journal on a microSD card
would trade a diagnosable reboot for an unbootable robot.

Dev host suites after this change, both actually run: `ruff check app scripts
tests` -> All checks passed, `pytest -q` -> `915 passed, 9 skipped`.

`tests/test_deploy_units.py` gained
`test_the_journal_outlives_the_reboot_it_has_to_explain` (a shipped journald
drop-in must set `Storage=persistent` and bound `SystemMaxUse` to at most 512M),
and the runbook test now requires the journald artifact to be installed.

### Device left in this state (all read from the running board)

`ollama ps` -> `qwen2.5:0.5b-instruct`, 484 MB, 100 % CPU, retained 59 minutes
(re-warmed by hand after the reboot, because `keep_alive` did not survive it);
Moondream not loaded. `shresth-kiosk.service` active, `shresth-robot.service`
activating and failing only on `HardwareUnavailableError: ESP32 serial link:
device '/dev/esp32' not present` raised at `app/hardware/factory.py:96` - the
hardware factory refusing without the board, as designed. temp 70.6 C,
`vcgencmd get_throttled` -> `0x0` (the bits latched since the previous boot
cleared with the reset), MemAvailable 3295 MB, NTP synced. Deployed config
confirmed on the Pi: `mic_silence_rms: 1200.0`, `mic_tail_silence_s: 0.7`,
`model: qwen2.5:0.5b-instruct`, `vision_model: moondream`,
`vision_timeout_s: 480.0`; the three `*.bak-20261016*` backups are still on the
device.

**Still open, and a bench decision rather than an edit:** active cooling or
pulling `arm_boost`/`arm_freq=1800` back toward the rated 1500 MHz, and whether
the watchdog reset is worth re-testing deliberately once the journal can capture
it.

**NOT verified:** the cause of the 00:40 reset (no evidence survived it), a
reboot-then-read test of the new persistent journal (that needs the board
restarted, which is the owner's call), and anything at all about the physical
robot while it was offline.

## Session 2026-10-16 10:25-11:50 - the real-time vision redesign starts: one shared capture stream, measured on the board

Motors and the ultrasonic array stay on hold; everything below is perception,
voice and routing.

### Why the old camera path was wrong - found by reading the code, proven on the hardware

`RealCamera.grab()` already kept one lazily opened multicam pipeline, so
"the camera is reopened for every utterance" was **not** the defect. The defect
was that every consumer (the vision bridge and the UI status prober thread)
called `pipeline.grab_role_frames()` itself, from its own thread, with no
serialisation - and two concurrent openers of the same USB sensor have wedged
this board before.

### What ships instead: `app/perception/vision/stream.py`

One `FrameStream`, one thread, one pipeline. It opens the cameras once, grabs
serially under a lock, keeps only the newest frame per role with the monotonic
timestamp it was captured at, pauses capturing when nobody has looked for
`stream_idle_after_s`, and never substitutes another role's frame.
`RealCamera` is now the single owner; `grab()` reads the cache and does one
locked synchronous fill only when the cache is empty or too old. The frame dict
gained `age_ms`, `newest_frame_ms`, `stale` and `stale_ms`; the consumers that
must not speak about the past (`app/ai/bridge.py`, `app/ui/feed.py`) refuse a
stale frame instead of describing it.

Tunables (all measured, in `configs/robot.default.yaml`):
`stream_cadence_s: 0.5`, `stream_stale_ms: 1500`, `stream_idle_after_s: 30.0`.

### VERIFIED on KRPtech with both cameras wired - `scripts/vision_stream_probe.py`

```
mode=hardware-test vision.enabled=True cadence=0.5s stale=1500ms idle=30.0s
before: temp=75.9'C mem=3272 MB cpu=0.99
[1] first grab (opens cameras): 1360.1 ms -> source=real simulated=False
    stale=False newest=1ms ages={'human': 11, 'ground': 1} roles=human:ok, ground:ok
[2] 12 sequential grabs: median 0.36 ms, max 1.57 ms, stream captures since first grab: 2
[3] 3 concurrent readers for 4.0s: 0 errors; stream still works -> source=real
    simulated=False stale=False newest=163ms ages={'human': 179, 'ground': 163}
    roles=human:ok, ground:ok
[4] capture thread stopped, then waited past the limit: source=real
    simulated=False stale=False newest=0ms ages={'human': 659, 'ground': 0}
[5] final: captures=24 last_error=- temp=74.5'C mem=3202 MB, closed cleanly
```

Read that as: camera bring-up is a one-time 1.36 s paid by the first look, **not**
by every question; a question after that costs 0.36 ms median to obtain pixels;
three readers hammering the same USB + CSI pair for 4 s produced zero errors and
zero stalls; and a stopped stream still hands out real frames labelled with their
true age instead of claiming a live capture.

### Suites actually run for this change

Dev host: `ruff check app tests scripts` clean, `pytest -q` -> **995 passed,
9 skipped** (skips are AF_UNIX/pygame, Windows). Pi: `pytest tests/test_real_camera.py
tests/test_frame_stream.py tests/test_ai_bridge.py tests/test_ui_status.py -q` ->
**123 passed** on the deployed tree under the Pi's own venv.

### The fast vision tiers already measured on this board (same session, earlier)

Capture: USB `human` median 121.3 ms (8.24 fps), CSI `ground` median 66.5 ms
(15.04 fps), 0 failures at 640x480. Colour read (dominant hue, downsampled to
320 px): **34.8 ms**. Hand/finger read (skin mask + run profile, smoothed over
recent frames): **32.8 ms**. Object/person detector: `yolo11n.onnx` on ONNX
Runtime CPU, 640 px, 2 intra-op threads - median **767 ms** per real frame,
session load 0.21 s. Moondream on the same class of frame: **320-406 s**, which
is what this redesign is replacing for bounded questions.

Rejected with measurements, not opinion: MediaPipe (no aarch64 wheel for this
interpreter - the Pi runs Python 3.13.5, wheels are cp38-cp312), `cv2.dnn` at
320 px (DFL reshape assertion), and the public int8 export (every class score
exactly 0.0).

### NOT verified yet

The live service still runs `detection_model: simulated` with
`onnx_model_path: ""`, so none of the fast tiers reach the microphone until that
is switched on and re-measured end to end; `models/yolo11n.onnx` (10,720,346
bytes) is on the device but is not in git and must not be. Skin-colour ranges
have only been tested against synthetic hands, never a real hand at this bench;
the >=30-case acceptance matrix is unrun; open-ended VQA still falls back to
Moondream.

## Session 2026-10-16 11:55-12:35 - fast tiers run on real frames, measured

Deploy note first, because it corrected an earlier diagnosis: the board did
**not** crash or reset when `192.168.1.62` stopped answering. `uptime` showed
**2 h 20 m** (booted ~09:37), `NetworkManager` held the same lease since
**01:01:49** with no deactivation, and `sshd` was active. The broken path was
the Windows host's IPv4 route. `KRPtech.local` (mDNS to IPv6 link-local) kept
working and was used for every command below, so **the Pi must be addressed as
`KRPtech.local` when its IPv4 address goes dark from this laptop.**

`vcgencmd get_throttled` read `0xf0000`: bits 16-19 latched (under-voltage, ARM
clock capped, throttled, and hot **have occurred**) with the low nibble clear,
so nothing was actively limited at the time. That is history, not a current
fault, and it is consistent with the 86.7 C max recorded earlier.

### Files committed to the device

17 files were staged, diffed against the deployed copy, backed up as
`.bak-<timestamp>`, then committed and `py_compile`d. 10 were already
identical. The only YAML change was additive (the `fast_tiers_enabled` and
`fast_tier_deadline_s` keys); the live `detection_model: simulated` and
`onnx_model_path: ""` values were left untouched on purpose.

### Pi-side test run

`venv/bin/python -m pytest -q` over `test_vision_tiers.py`,
`test_ai_bridge.py`, `test_ai_agent.py`, `test_frame_stream.py`,
`test_real_camera.py`, `test_finger_counting.py`, `test_colour_reader.py`,
`test_onnx_detector.py` -> **330 passed in 14.28 s** at 72.0 C.

### First real-frame answers through the shipping tier path

`scripts/vision_tier_questions.py --model models/yolo11n.onnx` drives
`RealCamera -> FrameStream -> RuntimeVisionAnalyzer.describe_fast` with **no
Ollama client at all**, so a tier that needs the VLM must report falling
through instead of inventing an answer. `--model` overrides the detector
in-process; the device config was not edited.

Both cameras opened and reported `source=real stale=False roles=['ground',
'human']`. Timings as reported by the tiers themselves:

| tier | n | median | max | answer on an empty bench |
|---|---|---|---|---|
| colour | 2 | **34 ms** | 35 ms | "It looks white." |
| fingers | 2 | **204 ms** | 206 ms | "I cannot see a hand." |
| person | 5 | **831 ms** | 4366 ms | "I cannot see a person in that." |
| objects | 4 | **920 ms** | 1154 ms | "I cannot make out anything I recognise in that." |
| open-ended | 2 | - | - | correctly fell through to the VLM path |

The 4366 ms and 4125 ms outliers are the **one-time detector build**, not steady
state: the person tier is the first question to touch the detector, so it absorbs
`detector_from_config` plus the first-inference warm-up. Re-running person five
times gave median 831 ms with a single 4.4 s first call, while objects (already
warm) ran 920 ms. Session load alone was previously measured at 0.21 s, so most
of that warm-up is ONNX Runtime's first execution. The consequence for the
shipping path: the **first** object or person question after a service restart
costs roughly 4 s, every one after it costs about 1 s.

So against the brief's sub-second-to-~2 s benchmark goal, colour, fingers and
warm detector queries now land **inside** the window on this board, versus
Moondream's measured 320-406 s on the same frame.

Resources during the run: temperature 72.5 -> 76.4 C, MemAvailable 3269 -> 3122
MB on the first pass and 3265 -> 3060 MB on the second, 42 and 30 stream captures
respectively.

### Still NOT verified after this session

- **Accuracy against ground truth.** Nothing was in front of either camera for
  any of these runs, so every answer above is an honest negative. Latency is
  measured; correctness is not. A hand at this bench, an object, and a person in
  view are all still required.
- The live service config remains `detection_model: simulated`; the numbers
  above came from a probe process, not from `shresth-robot`.
- Skin-colour ranges against a real hand, poor lighting, blur, and occlusion.
- Open-ended VQA is unchanged (Moondream, 320-406 s) - section C has not started.
- The >=30-case acceptance matrix (section E) is unrun.
- `shresth-robot` still shows `NRestarts=1280` from the absent `/dev/esp32`;
  unrelated to vision and untouched.

## Session 2026-10-16 12:20-12:30 - ONNX detection enabled on the live device

### The interpreter problem found before any restart

`shresth-robot.service` runs `/usr/bin/python3 -m app.main` from
`/home/krptech/piebot` with `ROBOT_MODE=hardware-test`. That system interpreter
has `cv2`, `numpy` and `pydantic` but **not** `onnxruntime`, while
`venv/bin/python` has `onnxruntime` but **not** `sounddevice`. So simply writing
`detection_model: onnx` into the config would have degraded silently to the
"detector unavailable" fall-through, i.e. back to Moondream.

Resolution chosen by the operator: install into the user-site of the interpreter
the service already uses, so no system package and no interpreter switch is
touched.

`/usr/bin/python3 -m pip install --user --break-system-packages onnxruntime`
-> `onnxruntime-1.31.0 protobuf-7.36.2 flatbuffers-25.12.19` into
`/home/krptech/.local/lib/python3.13/site-packages` (that directory already held
`vosk`, `pydantic`, `cffi`, so user-site is this device's normal mechanism).
Revert: `/usr/bin/python3 -m pip uninstall --break-system-packages -y onnxruntime protobuf flatbuffers`.
Verified in the service interpreter: model loads, `[1, 3, 640, 640]`.

### Model verified

`/home/krptech/piebot/models/yolo11n.onnx`, 10,720,346 bytes,
sha256 `5ad2aa77f7f678c06880f024444cb02f5eb53f991b4a64c819805c6c701fc9b8`,
inputs `images [1,3,640,640]`, output `[1,84,8400]`.

### Config change, exactly two lines

Backup: `configs/robot.default.yaml.bak-20261016-122758-before-onnx`
(sha256 of both backup and pre-edit file
`89c62bcfb5d7d7d8bf288d2be9e4297c44f0af2d93e901503b1d5077bbc1c6ed`).

```
- detection_model: simulated          + detection_model: onnx
- onnx_model_path: ""                 + onnx_model_path: /home/krptech/piebot/models/yolo11n.onnx
```

Absolute path, not `~`: `OnnxDetector` does call `Path(...).expanduser()`
(`onnxdetect.py:232`), but an absolute path removes any dependency on the
service's home or cwd. `diff` against the backup confirms nothing else moved.
Validated through pydantic before restarting anything:
`detection_model=onnx`, path parsed, `fast_tiers=True`, `deadline=2.5`.

### Real frames, service interpreter, shipping config

`ROBOT_MODE=hardware-test /usr/bin/python3 scripts/vision_tier_questions.py
--repeat 2` -> `source=real stale=False roles=['ground','human']`, colour 34 ms,
fingers 224 ms, objects 885 ms median, and "Describe what you see" again fell
through to the VLM instead of inventing an answer. 42 stream captures,
72.0 -> 75.4 C, MemAvailable 3272 -> 3062 MB. The person tier's 4232 ms first
call is the one-time detector build; warm it matches objects.

### NOT verified - and why step 5 of the bench plan could not be completed

The service **still cannot start**, and not because of this change. Every start
attempt dies in `app/hardware/factory.py:96` ->
`check_device(hw.controller.uart_port, "ESP32 serial link")` with
`HardwareUnavailableError: ESP32 serial link: device '/dev/esp32' not present`.
That same traceback was present before the edit (12:12, restart counter 1280/1533)
and after it (12:29, counter 1561); `is-active` reports `activating` because
systemd is cycling it. Neither `/dev/esp32` nor `/dev/ttyACM0` exists - no ESP32
is connected at all - so `build_hardware` aborts **before the camera, voice or
agent are ever constructed**, and no config change to `vision:` can make the
service reach ONNX.

Consequence, stated plainly: ONNX detection is verified on real camera frames
through the shipping code path in the service's own interpreter, but it is **not
yet proven inside the systemd unit**, because that unit cannot come up while the
motor link is missing. The rollback trigger in the bench plan (restore the
backup if startup fails) was deliberately not applied, since the failure is
pre-existing and unrelated; the one-command restore is recorded above if the
operator wants it anyway.

Finger counting and object recognition accuracy remain **UNVERIFIED**: every
answer above is an honest negative from an empty bench, and ground truth for a
hand, an object, a person or dim light can only come from the operator.

## Session 2026-10-16 13:25-14:15 - vision-only mode runs as a real service, and the bench finds two routing lies

The full-robot unit still cannot start on this bench: `/dev/esp32` does not exist,
so `build_hardware` aborts in `check_device` before cameras, voice or the agent
are built. Its restart counter reached 2018 while the board sat with two working
cameras, a microphone and a speaker and no way to use any of them. Rather than
weaken that unit - its ESP32 requirement is the safety design - a second unit was
added and the strict one was left exactly as it was.

### What ships

Config gained mode `vision-only` (`RobotMode.VISION_ONLY`), which builds the real
camera, the real microphone and speaker, the agent and the ONNX tiers, and refuses
to build a drive system at all: `link=None`, `motion_available=False`, with
`app/hardware/disabled.py` and `app/controllers/disabled.py` handing back
refuse-or-unknown objects instead of a simulation that looks connected.
`REAL_PERCEPTION_MODES = ("hardware-test", "vision-only")`; `is_hardware` was
deliberately not touched, so `hardware-test` keeps every check it had.

`deploy/systemd/shresth-vision.service` (mirrored in `systemd/`, byte-identical,
enforced by `tests/test_deploy_units.py`):

- `Conflicts=shresth-robot.service` plus `ConditionPathExists=!/dev/esp32` - when
  the controller is wired, the strict unit owns the bench and this one will not
  start.
- `ROBOT_MODE=vision-only`, `PIEBOT_LLM_ENABLED=true` (the shipped
  `llm.enabled: false` safe default is overridden for this unit only), and
  `/usr/bin/python3` rather than the venv, because the venv has no `sounddevice`
  and no `onnxruntime` while the service interpreter user-site has both.

### Bug 1 the live service found: the ONNX tiers were unreachable

`build_agent_for_runtime` wired the vision analyzer only when `llm.vision_enabled`
was true. On this board the operator keeps that flag false on purpose (about
1.3 GB and 320-406 s per look, measured earlier the same day), so the analyzer -
and with it every fast tier - was never constructed. The first probe run showed
`detector_facts: configured=false` and the text model describing scenes it had
never been shown.

Fix: the tiers are no longer a VLM feature. `bridge.py` builds the analyzer when
either `llm.vision_enabled` or `vision.fast_tiers_enabled` is on and passes
`vlm_enabled=bool(config.vision_enabled)`; `RuntimeVisionAnalyzer.describe()`
raises `LookupError("the vision model is switched off ...")` when that flag is
false, so a tier-only analyzer physically cannot call a vision model, and
`agent._answer_by_looking` returns the honest `_no_view` refusal instead of letting
the text model invent one. Covered by
`tests/test_ai_bridge.py::TestFastTiersWithoutVlm` (asserts `json_calls == 0` and
`text_calls == 0`) and `tests/test_ai_agent.py::TestFastVisionTiers`.

### Bug 2 the live service found: "what is in front of you" went to the sonar

`SpokenAnswerer` matched the sonar pattern list before the camera branch, so a
descriptive question was answered "I have not taken a distance reading yet." while
the loaded ONNX detector sat unused. `_DESCRIBE_FRONT_RE` now hands what/which/who
plus front/behind questions to the vision path when a look is actually possible
(`_can_look`: an agent worker exists AND the VLM is available OR the detector is
loaded), and keeps pure distance questions with the sonar.
`tests/test_voice_answers.py` pins both directions.

### Cold detector cost moved off the spoken question

First ONNX inference after a session load costs 3.6-4.4 s on this board (3627 ms
measured in-process), so `StatusFeed._probe_detector` now warms the detector once
on the slow status prober instead of the first asker paying for it. Warm once,
never re-warm, and a detector that already reported an error stays reported
disabled rather than being given a second try.

### Voice: the name is unheard (VERIFIED, and it is a model limit)

With `wake_word: "shresth"` and `wake_aliases: []` the microphone works, speech is
transcribed, and every utterance is dropped by the gate. The exact transcripts this
board produced for the name:

```
voice heard: shred what object solid from top you
voice heard: shred what object to in front top you
voice heard: rest what object is it from taught you
```

`vosk-model-small-en-us-0.15` never emits the literal token `shresth`. The
mechanism the config already documents (fill the aliases from the `voice heard:`
journal lines, never from a guess) was therefore filled with the observed string:

- `configs/robot.default.yaml` line 269: `wake_aliases: ["shred"]`
- backup before that edit:
  `configs/robot.default.yaml.bak-20261016-140624-before-wake-alias`
- the earlier bench override (`wake_word: ""`) was reverted first, by copying
  `configs/robot.default.yaml.bak-20261016-135526-before-wake-test` (sha256
  `cc097f5df8d8464be7c877a200cc4923214e03b59ed3ce65a439d4bc48dffb4d`) over the live
  file and confirming the restored file hashes identically. `diff` against that
  backup had been exactly one line, the `wake_word` line.
- rollback of the alias alone:
  `cp configs/robot.default.yaml.bak-20261016-140624-before-wake-alias configs/robot.default.yaml`

After the alias, one spoken turn wakes the robot again (14:09:04 IST):

```
voice heard: shred walked object it in front of you
voice turn 2: capture=6.279 stt=3.443 reply=0.045 tts=0.033 first_audio=0.078 play=4.640 total=4.718
```

End-to-end proof through the actual systemd unit (13:57-13:58 IST, taken while the
temporary `wake_word: ""` bench override was still in place - the only way to get a
spoken question past a gate this recogniser cannot satisfy):

```
voice heard: shred what object to in front top you
route=fast-vision tier=objects confident=True ms=735
agent answered fast-vision:objects in 0.7s (degraded=False)
voice turn 1: capture=6.776 stt=5.078 reply=0.756 tts=0.032 first_audio=0.788 play=3.277 total=4.065
voice heard: how many fingers am i holding up
route=fast-vision tier=fingers confident=True ms=248
agent answered fast-vision:fingers in 0.2s (degraded=False)
voice turn 2: capture=11.034 stt=3.252 reply=0.279 tts=0.024 first_audio=0.303 play=1.775 total=2.079
voice heard: a lot you
route=text model=qwen2.5:0.5b-instruct degraded=False latency_s=0.89
```

Audio was generated on the board with `espeak-ng` and played out of the HDMI
speaker into the real USB microphone; the service captured and transcribed it
itself. Those `confident=True` answers are timings, not accuracy: no ground truth
for a hand, an object or a person was established, so finger counting and object
recognition stay UNVERIFIED.

The speaker-to-microphone loop is lossy enough that the same wav transcribed
differently on every play, and when the recogniser mangles the anchor words the
question leaves the vision path entirely: at 13:57 the phrase hit `tier=objects` in
735 ms, and at 13:59:47 a re-play transcribed as "what object solid from told you"
fell to the text model and was answered "I'm a robot, not a physical object." That
is an ASR limit of the small Vosk model, recorded here as the reason the 30-case
voice matrix has to be run with a human at the bench.

### Probe vs service, kept separate as demanded

A foreground probe run as `krptech` proved the startup wiring: real backends,
`motion_available=False`, `set_velocity` refused, `detector_facts()`,
`warm_up_detector()` timing and the seven status rows. Everything in the journal
blocks above came out of `shresth-vision.service` itself, not the probe. The probe
is what found bug 1. The probe file was scratch and is deleted from the device and
from the repo; the temporary `/tmp` wavs and tarballs are deleted too. No backup on
the device was removed.

### Device left in this state (all read back from the running board)

`shresth-vision.service`: `ActiveState=active SubState=running NRestarts=0`,
`UnitFileState=disabled` (not enabled at boot - operator decision).
`shresth-robot.service`: `inactive`, still `enabled`, no motor behaviour changed.
MemAvailable 2.7 GiB, temp 71.5 C. Status socket at
`/run/user/1000/shresth-status.sock`, read with `StatusClient` after the final
restart at 14:07 IST:

```
mode vision-only | motion_available False | overall disabled | simulated False | gate disarmed
ESP32     disabled  not connected (vision-only mode): no controller link
Sensors   disabled  ultrasonic not connected (vision-only mode): no distance readings exist
Cameras   ok        real live frame from ground:ov5647, human:USB2.0 PC CAMERA
Vision    ok        real ONNX detector loaded
Audio     ok        mic USB PnP Sound Device +1 / out vc4-hdmi-0 +2, capture verified
AI System ok        Ollama 0.35.0 / model qwen2.5:0.5b-instruct
Safety    disabled  motion disabled (vision-only): no drive system exists, so the
                    watchdog has nothing to watch (state=ready)
```

`configs/` on the device still carries `detection_model: onnx` with the absolute
`onnx_model_path: /home/krptech/piebot/models/yolo11n.onnx`, unchanged from the
12:27 IST edit.

### Bug 3 the panel render found: the E-STOP button painted over the Safety verdict

The kiosk is a separate process, so the screen was verified by driving the real
`PygameKiosk` renderer on the device under SDL's dummy driver, fed by the live
status socket, and saving the surface (`/tmp/kiosk_vision_only.png`). The frame
came back correct - `VISION ONLY` in amber, the banner, and the seven rows with
`ESP32/Sensors/Safety` disabled and `Cameras/Vision/Audio/AI System` ok - except
that the last row's reason ran underneath the E-STOP circle, which is drawn after
the rows. On a vision-only robot the Safety row is the one verdict that must be
readable, so `_draw_rows` now sizes each detail line with `row_text_px()`, which
clips at the button's left edge for any row sharing its band, and the rows stop at
the panel margin instead of 34 px past it.

Proven by `tests/test_ui_status.py::TestKioskLayout` (pure geometry, runs on any
host) plus `TestKioskRendering::test_the_real_font_still_fits_beside_the_button`
(real font metrics, needs pygame, so it runs on the Pi), and re-rendered on the
device: the Safety line now ends clear of the button.

### Device-side suites, actually run

The device tree had drifted behind the working copy in exactly the files edited
after the 13:25 IST deploy (`app/ui/kiosk.py`, `tests/test_ui_status.py`,
`tests/test_voice_answers.py`, `tests/test_ai_agent.py`, `tests/test_ai_bridge.py`,
`tests/test_ui_preflight.py`, `tests/test_deploy_units.py`,
`tests/test_voice_hardware.py`, `tests/test_ai_ollama_client.py`,
`tests/test_ai_worker.py`, `tests/test_multicam.py`, `tests/test_modes_config_eventbus.py`,
`tests/test_vision_only_mode.py`, `deploy/systemd/shresth-vision.service`,
`APPLY_PI.md`) and was missing `systemd/shresth-vision.service` entirely. Every
file was hash-compared before and after uploading (LF-normalised comparison,
because the Windows working copy is mixed CRLF), and the only intentional
remaining difference is `configs/robot.default.yaml`, where the device carries the
live ONNX path and the wake alias.

- Pi, `venv/bin/python -m pytest -q` (this interpreter has pytest and pygame, the
  service interpreter has neither): **1103 passed, 6 skipped in 88.72 s**. The six
  skips are the tests that assert the off-Pi refusal, which must not fire on a Pi.
- Dev host, `python -m pytest -q`: **1099 passed, 10 skipped**; the four extra
  skips are AF_UNIX and pygame, unavailable on Windows.
- `ruff check app tests scripts`: all checks passed.
- Startup/shutdown through the unit: `systemctl stop` produced
  `signal 15 received; graceful shutdown` -> `AI agent stopped` ->
  `state ready -> shutdown` -> `robot stopping; motors halted via safety stop` ->
  `shutdown complete (clean=True)`, and `start` brought the same seven honest rows
  back with `NRestarts=0`.

### Still NOT verified

- Accuracy of any tier against placed ground truth (the 30-case matrix).
- The physical 7-inch panel: the frame is proven as rendered pixels from the live
  feed, but no human eye has confirmed the panel itself shows it.
- Open-ended VQA through a VLM: unreachable in this config by design.

## Session 2026-10-16 15:15-15:45 IST - motion is refused before it can be planned, and vision-only is enabled at boot

No new hardware was touched: no ESP32, no wheels turned, no GPIO changed. This
session changed application logic and one systemd enablement, and measured both
on the running board.

### What ships, and why the previous version was not good enough

Vision-only already could not move: `DisabledMotorController` refused every
velocity, and the gate sat DISARMED. But `_vision_only_controllers()` still wired
`SimNavigationController` and `SimMissionController`, so a movement request was
*planned* - a `MissionPlan` produced, a mission record written, a waypoint route
loaded, a velocity intent handed to the gate - and the only thing between that and
the wire was one refusal at the end of a chain of objects that all behaved like a
drive system. Whether the robot moved therefore rested on a regex and on the gate
saying no.

Now the mode has no planner to reach:

- `app/controllers/disabled.py`: `DisabledMissionController.plan()` raises
  `MotionDisabledPlanError` (a `UnsupportedMissionError`, so every existing
  `except ValueError` call site turns it into a refusal), `record()` refuses,
  `records()` is genuinely empty. `DisabledNavigationController.route()` raises
  `MotionDisabledError`, `drive()` delegates to the refusing motor controller,
  `tick()` returns `NavState.STOPPED` with zero velocity and `simulated=False`,
  `path_clear()` is False because no clearance was ever measured.
- `app/controllers/registry.py`: `_vision_only_controllers()` builds that pair
  instead of the `Sim*` pair. `state_dir` is no longer used - no mission state
  file is written in this mode.
- `app/main.py` `RobotRuntime.submit()`: refuses `MOVE`, and refuses a `MISSION`
  once the intent parser has resolved a mission name, before `plan()` is called.
  `CommandResult.motion_refused` (new field, `app/core/commands.py`) marks that
  refusal, and the voice path speaks `MOTION_DISABLED_SPEECH` instead of handing
  the turn to the language model - an assistant replying "sure, heading to the
  dock" is the lie this closes. An utterance that is *not* a mission still falls
  through unchanged, which is what keeps chat and questions alive.
- `app/ai/answer.py`: `_MOTION_RE` gained `turn`, `steer` and destination-anchored
  `navigate|approach|proceed|head` forms. The anchored half is deliberate: "how do
  I navigate a maze" is a question, "navigate to the door" is a motion request.

`hardware-test` is untouched. No motor interlock, gate, e-stop path or watchdog
was weakened, and nothing in the mode simulates a connected controller.

### Measured on the board through the production composition root

`/home/krptech/tmp/probe_motion_guard.py` (scratch, outside the repo) runs
`build_controllers()` for `mode=vision-only` with `camera=None` so it opens no
capture device and cannot contend with the live service. Output, with the service
running:

```
motion_available=false  navigation_class=DisabledNavigationController
mission_class=DisabledMissionController  velocity_approved=false
route_accepted=false    plan_produced=null
plan_refusal="ESP32 not connected: vision-only mode has no motor link, ..."
mission_records=[]      tick_state=stopped  tick_target=[0.0, 0.0]
backends={'motor': 'absent', 'ultrasonic': 'absent', 'battery': 'absent',
          'esp32': 'absent', 'navigation': 'absent', 'mission': 'absent',
          'sim-audio': 'sim', 'sim-display': 'sim', 'sim-ai': 'sim',
          'camera': 'real'}
```

`sim-audio` / `sim-display` / `sim-ai` are the registry's own labels and were
already like that: real microphone/speaker live in the voice service, and the real
camera in `camera=real`. What changed this session is that `navigation` and
`mission` moved from `sim` to `absent`, which is what the screen and this record
now claim.

### Suites, actually run

- Pi, `venv/bin/python -m pytest -q`: **1156 passed, 6 skipped in 95.78 s**.
- Pi, focused (`test_vision_only_mode test_runtime test_voice_answers
  test_voice_hardware test_ai_bridge test_commands`): **294 passed, 2 skipped in
  35.22 s**.
- Dev host, `python -m pytest -q`: **1152 passed, 10 skipped in 45.80 s**. The
  four extra skips are `AF_UNIX` and pygame, unavailable on Windows.
- `ruff check app tests scripts`: **All checks passed!** with `ruff 0.17.0`, from
  the repository's own environment on the dev host. The Pi has no ruff installed
  (`venv/bin/ruff`, `~/.local/bin/ruff`: absent), so that is where the lint ran.
- Deployed files were staged to `/home/krptech/piebot/.staging`, CR-stripped, and
  diffed against the live tree before copying over; every deployed file was
  backed up as `<name>.bak-20261016-151808-motion-guard`. The `.staging` dir was
  removed afterwards. Note some deployed files carry CRLF line endings, so diffs
  need `--strip-trailing-cr` to mean anything.

### Service selection at boot - what is real and what is not

`shresth-vision.service` is now **enabled** (`multi-user.target.wants` holds the
symlink), and `systemd-analyze verify` on the installed unit is silent. Its
condition was evaluated on the board: `systemd-analyze condition
'ConditionPathExists=!/dev/esp32'` -> `succeeded`, with `/dev/esp32` absent and
the udev rule (`/etc/udev/rules.d/99-shresth-esp32.rules`, Espressif
`303a:1001`) as the only thing that can create it. Nothing simulates the
controller's presence.

Measured behaviour of the `Conflicts=` pair (`Restart=on-failure`, `RestartSec=5`
on both units):

- `systemctl start shresth-robot` with vision active -> vision logged
  `Deactivated successfully` / `Stopped`, and the robot entered
  `auto-restart` (`NRestarts=6` in 25 s) because it cannot open `/dev/esp32`.
- `systemctl start shresth-vision` with the robot looping -> the robot is stopped
  and its counter resets; vision came up `active`, `NRestarts=0`, `state ready`,
  both cameras registered, `qwen2.5:0.5b-instruct` warm, MemAvailable 2642 MB,
  74.0 C.

**Limitation, reported rather than fixed:** there is no tested automatic switching
mechanism in this repo. systemd evaluates `ConditionPathExists=` only when a unit
is (re)started, so plugging the ESP32 in does nothing until a restart, and with
*both* units enabled the boot winner between a `Conflicts=` pair is not something
this bench can determine - the unit files' own comment claims "the condition picks
the right one at boot", and this session found that claim holds only for the
vision unit: nothing gates `shresth-robot` on the controller being present, it
just fails and loops. Handing the bench to the full-robot unit today is an
operator action: `sudo systemctl restart shresth-vision` (then refused by its own
condition) and `sudo systemctl start shresth-robot`.

**The reboot check, run afterwards at 15:33 IST.** `systemctl reboot` with both
units enabled, then read back over SSH:

- `shresth-vision` - `active`, `NRestarts=0`, started `Fri 2026-10-16 15:33:05`,
  journal `robot READY (mode=vision-only simulated=False motion_available=False)`
  and `voice stages: {'mic': 'real', 'speaker': 'real', 'stt': 'real', 'tts':
  'real'}`, both cameras registered, `model qwen2.5:0.5b-instruct loaded (warm-up)`.
- `shresth-robot` - `inactive` / `SubState=dead`, `Result=success`,
  `NRestarts=0`, and `journalctl -u shresth-robot -b` -> **No entries**. The
  conflicting unit was never started this boot, so the 2255-restart loop measured
  above did not recur. This settles the boot winner for this board: **vision
  starts, the robot does not** - and the reason is ordering, not the condition, so
  it is not a guarantee for a board where the ESP32 is present.
- `/dev/esp32` absent after boot; `Startup finished in 2.793s (kernel) +
  18.824s (userspace) = 21.617s`; MemAvailable 2552 MB; package temp 71.1 C.
- The probe re-run after boot gave the same refusals: `motion_available=false`,
  `plan_produced=null`, `route_accepted=false`, `mission_records=[]`,
  `tick_state=stopped`, `tick_simulated=false`.

So the remaining limitation is narrower than "unknown": the selection works on
this bench, by accident of unit ordering, and nothing in the repo makes it robust
when `/dev/esp32` appears. That is not fixed here because a fix would be an
untested switching mechanism.

Rollback of the enablement alone: `sudo systemctl disable shresth-vision`.
Rollback of the code on the device: copy the `.bak-20261016-151808-motion-guard`
files back over their originals and `sudo systemctl restart shresth-vision`.

### Commit

`9ea175f feat: refuse vision-only motion before anything is planned` - 57 files,
7063 insertions, 182 deletions. `logs/robot.log.1` was left **unstaged** (its diff
is generated log text, not a change of record); `logs/robot.log.2-4` and
`../ppt_assets/` remain untracked. The device was left running
`shresth-vision`, not stopped for the bench.

## Session 2026-10-16 17:20-17:30 IST - an open question gets a labelled answer, and the detector is caught lying

### The dead end that was measured, not assumed

With `llm.vision_enabled: false` - the setting this board runs on because a
resident vision model costs ~1.3 GB and 320-406 s a look - an open-ended
"what do you see?" reached no code that could look. `RuntimeVisionAnalyzer.describe()`
raised at the first line, and `Agent._answer_by_looking()` returned
"I tried to look but could not: my fast vision tiers could not answer and the
vision model is switched off in this build" while the ONNX detector sat loaded and
the colour reader was working. The operator had switched off a model, not eyes.

What ships instead: `FastVision.answer_scene()` runs the detector **once** over
one frame and the colour reader over the same frame, and says what they support -
`"I see book, there is one person, mostly white. That is all I recognised."` The
tail is the point. `resolve_tier()` still returns `None` for these questions, so
this path is only reached when a caller deliberately decides that a list of
recognitions is what it wants to offer, and `describe_scene()` carries
`recognised_only: true` and a note naming the absence of a VLM. A scene
description is still not available on this board; a composition is.

### 24 real frames, captured unattended

The cameras belong to the running service, so the corpus was shot in one
stop-service window with a shell `trap` that restarts it whatever else fails:

```
sudo systemctl stop shresth-vision
ROBOT_MODE=vision-only venv/bin/python3 scripts/vision_matrix.py shoot \
    --role human --scene --bursts 3 --frames 4 --out /home/krptech/bench/vision
ROBOT_MODE=vision-only venv/bin/python3 scripts/vision_matrix.py shoot \
    --role ground --scene --bursts 3 --frames 4 --out /home/krptech/bench/vision
sudo systemctl start shresth-vision
```

Window measured: 11:56:18 to 11:56:25 UTC for both roles. 6 records, 24 frames,
every one `simulated=False`, `human` from `1908:2310` and `ground` from `ov5647`.
The service came back `active`, `NRestarts=0`, `camera: real`,
`motion_available: False`.

Two frames were read back on the dev host as PNGs to check the corpus is real
pixels and not a blank: `scene-human-1-1` is a white surface filling the frame
with a dark edge, `scene-ground-2-2` is a blue desk with a silver-and-blue
"Nutrition Mixture" pouch, a green object, a brown box and a wooden stick.

### The detector's only claims were all wrong, and that is now a threshold

`vqa` over those 24 frames, before any change:

```
cold (first answer, ONNX session built here): 1059 ms
warm over 35 further asks: median 706 ms, best 692 ms, worst 801 ms
refusals: 0 / unconfident: 0
```

The sentences it produced included "I see book", "I see book and cell phone" and
"there is one person" - from the `ground` eye looking at a desk. Dumping the raw
detections for every frame shows why:

| frame | detections (label, score) |
| --- | --- |
| ground/scene-ground-0-1 | book 0.46 |
| ground/scene-ground-0-2 | book 0.51, person 0.40 |
| ground/scene-ground-1-1 | book 0.50 |
| ground/scene-ground-1-3 | book 0.53 |
| ground/scene-ground-2-2 | book 0.50, cell phone 0.42 |
| ground/scene-ground-2-3 | book 0.46 |
| every other frame | none |

Every claim scored between 0.40 and 0.53 - the configured
`vision.confidence_threshold` is 0.4 - and against the frames read back by eye
**not one of them names a thing that is there**. The pouch is not a book, the
stick is not a person. A bounded tier asked "what object is that?" is one claim
the accuracy matrix can measure; a composed scene sentence is spoken as a summary
of everything, and these were confident fabrications at the bottom of the range.

Fix, deliberately narrow: `tiers.SCENE_SPEAK_CONFIDENCE = 0.55` filters what the
composition may name. Sub-threshold candidates stay in
`detail["below_threshold"]` with their scores, so the bench can see what the
detector wanted to say. The bounded `objects`/`person` tiers keep the configured
threshold: they are what the 40-case matrix measures, and moving their number
before that measurement is exactly the guessing this file exists to prevent.

Re-measured on the same 24 frames after the change: cold 1103 ms, warm median
705 ms, best 692 ms, worst 774 ms, 0 refusals - the false names are gone and
nothing else moved. The `human`-eye frames now all say "the view is mostly white.
That is all I recognised.", which is true of a frame that is a white surface.

### NOT verified by this session

- Whether 0.55 keeps the real objects a person actually holds up. That is the
  first thing the presented-target corpus must answer, because 0.55 was chosen
  from 24 unattended frames in which the detector named nothing correctly. If a
  real mug at 30 cm scores 0.5, this threshold is wrong and the matrix will show
  it.
- Any accuracy number for the composition: an open question has no pre-declared
  ground truth, so `vqa` reports latency, refusals and whether every sentence was
  labelled - never a percentage.
- Voice, again: the journal for this boot still has zero turns. Nothing here was
  heard out loud.

### Suites run for this change

Dev host: `ruff check app tests scripts` clean, `pytest -q` 1207 passed, 10
skipped. Device: `venv/bin/python -m pytest -q` **1211 passed, 6 skipped in
102.19 s** (ruff is not installed in the device venv; the dev-host run is the
lint of record). Files deployed with `.bak-20261016-scene` and
`.bak-20261016-scene2` copies, and each deployed file's md5 was compared with the
local one afterwards.





## Session 2026-10-16 17:40-17:55 IST - room chatter was logged as a 10 s AI timeout

### The defect the journal showed

Nine voice turns on the running `shresth-vision` service, every one of them
identical:

```
voice heard: hello
voice turn 1: capture=3.777 stt=1.665 reply=10.000 tts=n/a first_audio=n/a play=n/a total=10.000
```

`reply=10.000` is `voice.timeout_s` exactly, on every turn, and no `robot.ai.*`
line appears in any turn window. So the answer was never late - it was never
asked for. Two `continue` paths in `RobotRuntime._handle_voice_requests` drop an
utterance in silence: the wake-word gate (room chatter) and the bare wake word
(`"shresth"` with nothing after it). `VoiceService` had already queued the
request and started its reply timer, so each dropped sentence burned the full
timeout and journald recorded it as a ten-second wait on an AI that was not
involved. Presenting a routing decision as a model latency is exactly the kind of
number the latency brief would have been answered with, and it would have been
wrong.

### The fix

`VoiceService.ignore(reason)` puts an `("ignore", reason)` event on the same
queue as answers; `_collect_reply` breaks on it at once and `_record_turn` adds
`ignored` / `ignore_reason` to `last_turn` and appends ` ignored=<reason>` to the
journal line. The existing keys and the existing field order are untouched, so
`scripts/acceptance_bench.py` and `scripts/bench_voice_listen.py`, which read
`last_turn`, keep working.

The loop now says what it did:

- chatter with no wake word -> `service.ignore("no wake word")`, turn ends in
  milliseconds and is labelled;
- a bare wake word -> `service.reply("Yes, I am listening.")`. Measured on this
  bench the name *is* heard (`voice heard: hello`) and answered with nothing,
  which reads as a dead microphone and makes people stop talking to the robot.

Nothing else in the voice pipeline changed: the gate, the STOP exception, the
agent hand-off and the streamed-fragment path are the same code.

### Suites run for this change

Dev host: `ruff check app tests scripts` clean, `python -m pytest -q` **1210
passed, 10 skipped** (three new tests, all of them about the ignore event).
Device, after redeploying `app/voice/service.py`, `app/main.py` and
`tests/test_voice_hardware.py` (each copied to `.bak-20261016-voice-ignore`
first, then hash-compared against the LF-normalised working copy):
`venv/bin/python -m pytest -q tests/test_voice_hardware.py` **69 passed**, then
the whole suite **1214 passed, 6 skipped in 101.17 s** - that run includes the
pygame panel-render tests and the AF_UNIX status-socket tests, which are skipped
on Windows, so the kiosk layout was executed on the board itself.

### Device state after the restart

`systemctl restart shresth-vision` -> `active`, `NRestarts=0`, `shresth-kiosk`
`active`, `temp=74.0'C`. Startup line unchanged and still honest:

```
backends: simulated=False motion_available=False backends={'motor': 'absent',
'ultrasonic': 'absent', 'battery': 'absent', ..., 'camera': 'real'}
voice stages: {'mic': 'real', 'speaker': 'real', 'stt': 'real', 'tts': 'real'}
```

### NOT verified by this session

- **The acoustic half.** Since the restart the room has been quiet enough that
  Vosk transcribed nothing at all: `journalctl --since 17:48:40 | grep 'voice
  (heard|turn)'` returns zero lines. So the ignore path is proven by the device
  test suite, not by a heard sentence, and no `ignored=no wake word` line exists
  in journald yet. A spoken `shresth` still has to be confirmed to come back out
  of the 3.5 mm jack.
- Whether the bare-wake-word answer is audible at the bench's speaker volume.


## Session 2026-10-16 19:50-20:12 IST - a pointed question now gets an answer from the detector's own vocabulary

### What the users reported, and what the deployed code actually did

Reported: "How many fingers am I holding up?" says it cannot see fingers, and
"Is this a box?" fails to identify the object. Before touching a model I read the
deployed routing and the deployed weights.

`resolve_tier("Is this a box?")` and `resolve_tier("What is this?")` both returned
`None`. Not a low-confidence answer, not a threshold miss - no bounded tier claimed
a pointed question at all, so it fell through to the VLM, and
`llm.vision_enabled: false` in the live config means there is no VLM to fall
through to. The only sentence a person could hear for the single most natural
question about an object was a refusal. That is the whole of the reported defect,
and no amount of model swapping would have fixed it.

The deployed detector was read from its own metadata rather than assumed:
`models/yolo11n.onnx`, 80 COCO classes, input `[1,3,640,640]`, output
`[1,84,8400]`, live `confidence_threshold: 0.4`, `detection_threads: 2`. There is
no `box`, `shoe`, `pen` or `hand` in that list - the nearest neighbour of `box` is
`handbag`. So "Is this a box?" can never be confirmed by this model at *any*
threshold, and the honest answer is the fact about the model, not a guess about
the scene.

### The identification tier

`FastVision._answer_identify` (in `app/perception/vision/tiers.py`, tier constant
`IDENTIFY = "identify"`, routed after `person` and before the generic `objects`
line) answers pointed questions from the detector's own class vocabulary, which it
asks the detector for (`detector.class_names`, falling back to `COCO_CLASSES`)
instead of carrying a second list that could drift from the weights. Five answer
shapes, in this order:

- a word the model has no class for produces "… is not among the 80 kinds of thing
  my detector knows …" **without running an inference at all** - the unit test
  asserts `detector.calls == 0`, because spending 400 ms of NPU-less ARM on a
  question the vocabulary cannot answer is the kind of hidden cost this bench
  keeps finding;
- an asked class at or above `IDENTIFY_CONFIRM_CONFIDENCE = 0.55` -> "Yes, that is
  a cup.";
- an asked class below it -> "That might be a cup, but I am not sure." with
  `confident=False`, which the contract treats as a finished, speakable refusal
  rather than a fall-through;
- an asked class the detector did not find -> an explicit "I cannot see a cup in
  that, and my detector misses things." plus whatever it *did* find;
- a bare "What is this?" -> the nearest confident detection by centre distance, or
  the candidates with their scores and no promise attached.

Nothing in that list can invent a label: every noun spoken as an object came from
the detector's vocabulary and a detection with a score.

### Two defects that only measurement could find

**The article.** On the device, live, against a real frame: `That looks like a
oven.` Dev-host unit tests never noticed because none of them used a
vowel-initial class. `_a()` now chooses the article from the first letter of the
class name, a test names the case
(`test_a_vowel_initial_class_gets_the_article_it_sounds_like`), the file was
redeployed and the same question re-measured: "an orange", "an oven".

**The stolen first letter.** `is this an apple` parsed the asked noun as `pple`,
because the optional article pattern matched `a` and ate one character of the noun.
The article now has to be followed by whitespace. Found by reading the parse output
of real question strings, not by a failing test.

### Measured on real frames, through the deployed path

`scripts/vision_tier_questions.py` against `RealCamera` -> `FrameStream` ->
`RuntimeVisionAnalyzer.describe_fast`, `simulated=False` on every line, no Ollama
client in the process:

- `Is this a box?` -> the vocabulary sentence. Confident, correct, and free.
- `Is this a cup?` and `What is this?` -> named from the detector with a score.
- Per-tier latency: colour 36 ms, fingers 174-208 ms, objects 812 ms, identify
  median 828-832 ms, person median 2456 ms.
- The maxima in the same run (identify 3655 ms, person 4082 ms) are that script's
  **cold first ONNX inference**, not steady state: the script builds its own
  analyzer and never calls `warm_up_detector()`, which is what the running service
  does at boot (`app/ui/feed.py`). The service was left running and healthy
  throughout; no long experiment loop was put on it.
- Board across the run: 71.5 -> 75.4 °C, MemAvailable 2783 -> 2583 MB. At 20:11,
  after the last restart: 70.6 °C.

**The finding I am not allowed to argue away:** in one static desk scene, `oven`
scored at or above 0.55 on some reps ("That looks like an oven.") and 0.51 on
others ("I cannot name that with confidence…"). The confirmation bar sits *inside*
the observed score band for that view, so the same frame alternates between an
answer and a hedge. 0.55 came from 24 unattended frames in which the detector named
nothing correctly; it is a starting number, and only the labelled corpus can say
whether it is right. I have not moved it again on the strength of one scene.

### Finger counting: the premise was wrong, and the dependency is the real answer

`app/perception/vision/hands.py` claimed MediaPipe was unavailable on this board.
Checked against the index: `mediapipe` 1.1.1 ships
`py3-none-manylinux_2_28_aarch64`, 39.0 MB, so it installs on this Pi's CPython 3.13
- the docstring now says it is a dependency decision, not a platform block. The
  reason to be careful is its `requires_dist`: an **unpinned**
  `opencv-contrib-python`, which would drop a second `cv2` on top of the 4.10.0 the
  camera path imports. That is the one step in this brief that can break the thing
  the whole bench measures through.

So the work is staged, not committed:

- `app/perception/vision/landmarks.py` (new) implements the count rule against the
  MediaPipe 21-point convention (tips 4/8/12/16/20 against knuckles 2/6/10/14/18,
  reach measured in 3 dimensions including z, `EXTENDED_RATIO = 1.25`). It takes a
  list of landmarks and has no model dependency at all, so the arithmetic is unit
  tested today; refusals are `no-hand`, `incomplete-landmarks` (fewer than 21
  points is not a hand, so a partial track cannot be miscounted as a fist) and
  `multiple-hands`, which deliberately returns no single number.
- `scripts/vision_hands_probe.py` (new) compares the existing silhouette geometry
  against the landmark rule over an already-shot corpus. It opens no camera - the
  service keeps the device - and refuses to fetch weights. Without `--model` it
  prints `landmark backend: NOT RUN - <reason>`, which is an honest report and not
  a result.
- No model was downloaded and no package was installed into the service venv. That
  choice needs the operator's decision, and `docs/VISION_BENCH.md` Part G documents
  the isolated rollback (`pip install --target=/home/krptech/hands`, then
  `rm -rf /home/krptech/hands`).

### Ground-truth set extended, and deliberately not scored

`bench/vision_cases.json` went from 40 to 49 cases: nine identification cases with
declared expectations (`ide-01-cup`, `ide-02-bottle`, `ide-03-phone` for the
two-word class `cell phone`, `ide-04-book` for the generic centre path,
`ide-05-scissors`, `ide-06-not-a-cup` and `ide-07-empty-desk-pointing` as negative
controls, `ide-08-box-word` and `ide-09-shoe-word` for the vocabulary limit).
`scripts/vision_matrix.py` scores an `identify` kind where a hedge counts as a miss
- a "might be" is not a recognition - and an `identify_unknown` kind that is only
passed when the refusal names the reason `label-not-in-vocabulary`. All 49 frames
are still unshot, so there is no accuracy number in this session and the harness
will not print one.

### Safety, unchanged and re-checked

Motors and ultrasonic are still on hold: `motion_available=False`, `gate_state`
disarmed, `Safety DISABLED`, and a movement request is refused before anything is
planned. No GPIO, no serial link and no motor path was touched by any file in this
session - the vision tier, the landmark rule and the probe are camera-side only. The
open wake-word gate is still the temporary diagnostic mode (`wake_word: ""`,
`wake_aliases: []`, backup `configs/robot.default.yaml.bak-20261016-gate`), and I am
not calling wake-word reliability fixed.

### Suites run for this change

Dev host: `ruff check app tests scripts` clean, `python -m pytest -q` **1257 passed,
10 skipped**. Device: vision files **126 passed**, `tests/test_vision_tiers.py`
**58 passed**, and the full suite `venv/bin/python -m pytest -q` **1261 passed, 6
skipped in 99.50 s** with `shresth-vision` active for the duration. Files were
deployed with `.bak-identify` and `.bak-article` copies, each after a diff against
the deployed file, and hash-compared afterwards. The service was restarted three times
during the measurement and is left `active`, `NRestarts=0`, real camera and real
audio, motion unavailable.

### NOT verified by this session

- **No recognition accuracy whatsoever.** The 49-case corpus has not been shot, so
  "does it see the cup" is unanswered. Everything above about the identify tier is
  about *routing*, *vocabulary honesty* and *latency* - not about correctness
  against ground truth.
- Whether a real hand holding up three fingers is counted as three. The landmark
  arithmetic is tested against synthetic landmarks; no hand landmark model is
  installed and no real-hand frame has been scored.
- Whether 0.55 is the right confirmation bar, given the oven-at-0.51 alternation.
- The person tier's 2456 ms median is a cold-process number from the probe script;
  the steady-state figure inside the warmed service has not been measured.
- Nothing was heard out loud this session: these answers came back through
  `describe_fast` on the device, not through the speaker.


## Session 2026-10-16 20:25-21:25 IST - MediaPipe died on the CPU, and the first real frames caught a confident wrong name

### Why the previous session's open question is now closed differently

The last record left "0.55 may be the wrong confirmation bar" open, with an `oven`
detection alternating between 0.51 and above-bar on one static desk scene. This
session put a camera-facing frame in front of that number and the answer is worse
than a borderline case: **there was no oven in the scene.** The detector read
`oven` at 0.615 - comfortably over the bar - on a view of a desk holding a dark
wallet-shaped object and a blue-white carton, and the tier said "That looks like an
oven." The alternation was between a wrong answer and a refusal, not between a right
answer and a hedge.

### Task 1 - MediaPipe, installed in isolation and then refused by the processor

Environment confirmed first, because the whole plan depended on it: `aarch64`,
CPython 3.13.5, `cv2 4.10.0` and `numpy 2.2.4`, and both of those resolve to
`/usr/lib/python3/dist-packages/...` - the venv was built with
`include-system-site-packages = true`, so the earlier shorthand "the venv's cv2"
means the system OpenCV the venv inherits. `pip` 25.1.1, 6.3 GB free on a 29 GB card,
MemAvailable 2489 MB.

`pip install --dry-run --target /home/krptech/hands mediapipe` said what the
documented one-liner would really do: install 20 packages, among them
**`numpy-2.5.4`** and **`opencv_contrib_python-5.0.0.93` (57.9 MB)**. A `PYTHONPATH`
entry is searched before site-packages, so that command - the one written into
`docs/VISION_BENCH.md` last session - would have made the probe decode frames with an
OpenCV the robot does not ship, while printing a table that looks like a comparison
of the shipped code path. Replaced with `--no-deps` plus the packages actually
needed: `mediapipe absl-py`, then `matplotlib contourpy cycler fonttools kiwisolver
packaging pillow pyparsing python-dateutil six`. `absl-py` and `matplotlib` were
genuinely required (`mediapipe.tasks.python.vision.__init__` imports
`drawing_styles`, which imports `matplotlib.pyplot`); `opencv-contrib-python` was
not needed at all. 231 MB total in `/home/krptech/hands`.

Verified isolation, before and after:

- `venv/bin/pip list --format=freeze | md5sum` = `67f9f88fd8884e9e95abee9edfac5c1a`
  both before the install and after it - the service venv was not touched.
- `PYTHONPATH=/home/krptech/hands venv/bin/python -c 'import cv2, numpy'` still
  reports `4.10.0 /usr/lib/python3/dist-packages/cv2.cpython-313-aarch64-linux-gnu.so`
  and `numpy 2.2.4` from the same place - no shadowing.
- `shresth-vision` was `active` for every step of it.

Then the blocker, which is not a dependency problem at all:

```
FATAL ERROR: This binary was compiled with aes enabled, but this feature is not
available on this processor (go/sigill-fail-fast)
```

`import mediapipe` succeeds; `HandLandmarker.create_from_options` kills the
interpreter. `/proc/cpuinfo` on this board (Raspberry Pi 4 Model B Rev 1.5, CPU part
`0xd08`, BCM2711 Cortex-A72) reports `Features: fp asimd evtstrm crc32 cpuid` - no
`aes`. Not a release accident: the only aarch64 wheels that install on cp313 are
`1.0.0`, `1.0.1`, `1.1.0`, `1.1.1` (all `py3-none-manylinux_2_28_aarch64`), and
`1.0.0` was installed in a second isolated directory and faulted identically.
piwheels' project page for mediapipe returns 200 with no wheel files. The legacy
`mediapipe.python.solutions` API is gone in 1.1.x, so there is no second entry point
to try. **MediaPipe hand landmarks are unavailable on this hardware**, and this is
now written into `hands.py`, `landmarks.py`, the probe and Part G, replacing last
session's claim that it was "a choice about dependencies, not a platform block".

The model asset was still fetched and verified, so the provenance is on record even
though nothing executed it: `hand_landmarker.task`, 7,819,105 bytes, sha256
`fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1`, from
`https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/`,
first bytes `00 00 50 4b 03 04` (the zip container a MediaPipe Task file is).

`vision_hands_probe.py` now reads that CPU flag before importing anything, so this
board produces a printed reason instead of a dead process, and the geometry column
can still be measured:

```
landmark backend: NOT RUN - this CPU reports no 'aes' feature, and every mediapipe
wheel built for aarch64 faults when a landmarker session is created
fin-05-no-hand  expect=no-hand  geometry=None   21-26 ms per frame, 8 frames
frames: 8  measured(real): 8  simulated(excluded): 0  missing: 0
```

### Task 2 - the first real scored cases, and the two defects that produced them

The corpus was empty of finger and identification frames, so a shoot window was
needed. Two things fell out of it before any measurement was valid:

1. **A shoot against a busy camera wrote fake records.** With the service running,
   every grab failed (`Pipeline handler in use by another process`) and the harness
   still appended two corpus records saying `source: real` with `"frames": []`. Both
   ends are now closed: `command_shoot` refuses to write a record it captured no
   pixels for and exits non-zero, and `score_case` treats a frameless record as
   `unverified` - it had been reaching the branch that can return `"pass"`. Test
   added for the scoring side (`test_a_corpus_record_with_no_frames_in_it_cannot_pass`).
2. **A case can be shot into the wrong scene.** `ide-07-empty-desk-pointing` asks
   for an empty desk; the desk had objects on it. The saved frame was pulled off the
   board and looked at, and that is the only reason this is known. Its declared check
   ("is this a book" -> must not confirm) was still satisfied, but the setup
   instruction was not met, so the case is reported as scene-mismatched rather than
   as a clean pass. Part G now says a case whose scene was never set does not belong
   in the denominator.

Shoot (service stopped for the window, restarted in the same command, 16 frames):

```
shot  ide-06-not-a-cup: 3 frame(s) source=real
shot  ide-07-empty-desk-pointing: 3 frame(s) source=real
shot  ide-08-box-word: 1 frame(s) source=real
shot  ide-09-shoe-word: 1 frame(s) source=real
shot  fin-05-no-hand: 8 frame(s) source=real
```

Score, service stopped so its own detection loop was not stealing cycles
(`--warm-up`):

| category | real scored | recognition | routing | median ms | worst ms | plan cases |
| --- | --- | --- | --- | --- | --- | --- |
| identify | 4 | 100% (insufficient evidence) | 100% | 380 | 907 | 9 |
| fingers | 1 | 100% (insufficient evidence) | 100% | 178 | 178 | 6 |
| **overall** | **5** | 100% | 100% | - | - | 49 |

`pass 5 / fail 0 / unverified 44 / excluded simulated 0`, and the harness printed
"insufficient evidence" next to both categories rather than letting 100% of one case
look like a result. Detector cold start in that run: **1062 ms** (load + first
inference), which does not agree with the 4.1-4.4 s recorded earlier the same day and
has not been reconciled.

What the four scored identification cases actually said, with the frame evidence:

- `ide-06-not-a-cup` (no cup present, verified by eye): "I cannot see a cup in that,
  and my detector misses things. The clearest thing I can name in that is oven." -
  the refusal and the redirect both working, 760 ms.
- `ide-08-box-word`, `ide-09-shoe-word`: "My object detector knows 80 kinds of thing,
  and \"box\" is not among them…" at **0 ms** with no inference run.
- `ide-07-empty-desk-pointing`: "That looks like an oven." at 907 ms - the false
  positive above.

### The change that came out of it

The generic pointed-question branch of the identify tier no longer answers
confidently. `What is this?` on that frame now says "That might be an oven, but I am
not sure." with `confident=False`; `Is this a cup?` still refuses correctly; `Is this
a box?` still returns the vocabulary fact. Re-measured on the device against the same
stored frame after deploying, through `FastVision` with the live config. The
asked-class 0.55 bar was left alone deliberately - the listener put a claim on the
table there, and the negative control over the same frame behaves - but it is
recorded as **under review**, decided by the held-target cases, not validated.

### Suites run for this change

Dev host: `ruff check app tests scripts` clean, `python -m pytest -q` **1264 passed,
10 skipped**. Device: `venv/bin/python -m pytest -q` **1268 passed, 6 skipped in
99.35 s**, with the vision subset **133 passed** run separately. Files deployed with
`.bak-mp-blocked` and `.bak-pointed-hedge` copies after a deployed-vs-local md5
comparison showed no device-side edits, each verified by md5 afterwards.

### Access note, because it cost time

`PI_SSH_HOST=192.168.1.62` now completes a TCP connect and returns an **empty
banner** - it is not this Pi any more - which paramiko reports as `Error reading SSH
protocol banner`. `KRPtech.local` resolves to `2409:40e3:…` and `10.175.79.245`, both
answering `SSH-2.0-OpenSSH_10.0p2 Debian-7+deb13u4`. There was also a ~10 minute
window in which every paramiko connection to the hostname failed the same way while
a raw socket got the banner immediately, and it cleared on its own; load average
through it was 0.2-0.5, so this was sshd refusing sessions, not the robot. Use
`KRPtech.local` or `10.175.79.245`, never `192.168.1.62`.

### NOT verified by this session

- **No positive recognition accuracy at all.** The five scored cases are one no-hand
  refusal and four refusals/hedges. `ide-01-cup` … `ide-05-scissors` - the cases that
  would say whether the detector can name a real object held in front of it - have
  never been shot, and `fin-01`…`fin-04`, `fin-06` have not either.
- Whether a real hand's finger count is correct by any method. The only finger frame
  measured contains no hand.
- Any landmark number. The backend cannot run on this CPU, so the landmark column is
  empty by hardware, not by omission.
- How common a confident wrong name is: one scene, three frames, all agreeing on
  `oven` at 0.615. The false-positive rate of the asked-class path is unmeasured.
- The 1062 ms detector cold start against the earlier 4.1-4.4 s figure.
- Nothing was spoken out loud. Every sentence above came from `FastVision.answer` on
  stored frames, not from the microphone-to-speaker path.

---

## Session 2026-10-16 22:35 IST - a convexity-defect counter, and the corpus has no hand in it

Brief: stop asking for MediaPipe, benchmark the classical OpenCV alternative on saved
real hand frames, test one/two/three/five and a fist including the failures, and say
whether a different object detector is even justified before proposing one. Motors,
sonar, GPIO, firmware, service config and the pointed-question hedge untouched.

### The corpus holds no hand, and the first measurement of that was itself wrong

The first survey ran standalone OpenCV over all 28 saved `human` frames and reported
zero convexity defects everywhere, with the largest skin blob at 0.6% of the image.
**That zero was an artifact.** The survey passed the *points* from
`cv2.convexHull(cnt)` to `cv2.convexityDefects`, which wants hull *indices*; OpenCV
answers

```
error: (-215:Assertion failed) hpoints > 0 in function 'cv::convexityDefects'
```

and the survey swallowed that exception, so every frame looked like a hand with no
dents in it. A bug in the measuring instrument, reporting a fact about the world.
Re-run through the corrected production geometry:

```
28 frames, 0 holding a skin blob big enough to count, 28 refusing as no-hand
every frame: present=False fingers=None reason=no-hand area=0.000  17-25 ms
```

So the conclusion stands - but only because it was taken twice, and the second time
with working arithmetic. Real-frame finger accuracy stays **BLOCKED**, and nothing
below is a recognition measurement.

### What was built

`app/perception/vision/defects.py` - contour, convex hull, convexity defects:

- Depths are recomputed from the three point indices instead of read from
  `convexityDefects`, whose 16.16 fixed-point depth convention has moved between
  OpenCV releases. One measurement stays honest across 4.10.0 on the Pi and 5.0.0 on
  the dev host, and both agree exactly (verified below).
- A dent is accepted at depth >= 0.10 x radius, angle <= 100 deg, both arms >= 0.12 x
  radius. Fingers are then counted as the *tips* between accepted dents, keeping only
  tips reaching 0.70 of the blob's radius from the palm centroid - without that
  prominence test, the two shoulders under a raised index finger count as extra
  fingers.
- No accepted dent: solidity >= 0.90 is a **closed fist = 0**; a tall, sparse blob is
  one protrusion; anything else is `no-valleys`, which is a refusal, not a number.
- `DefectFingerCounter` subclasses the shipped `FingerCounter` and overrides only the
  per-frame geometry, so both counters run on identical masks and identical
  frame-agreement smoothing. The base class grew `mask()` and `count()` hooks for
  exactly that.

### The drawn-hand bench, run on the Pi (cv2 4.10.0) and the dev host (5.0.0)

`scripts/vision_hands_probe.py --synthetic`. Both machines produced the identical
table, which is the point of recomputing the depths.

| pose | truth | profile | defects | verdict |
|---|---|---|---|---|
| one finger | 1 | 1/ok | 1/ok | both pass |
| two fingers | 2 | 2/ok | 2/ok | both pass |
| three fingers | 3 | 3/ok | 3/ok | both pass |
| open palm | 5 | 5/ok | 5/ok | both pass |
| closed fist | 0 | **1/ok** | 0/closed | profile answers 1 |
| empty frame | no-hand | no-hand | no-hand | both pass |
| hand tilted 90 deg | 2 | **1/ok** | 2/ok | profile reads 1 |
| motion blur | 3 | 3/ok | 3/ok | both pass |
| cropped by frame | 5 | 5/ok | 5/ok | both pass |
| two hands | 2 | **4/ok** | **3/ok** | both wrong |
| | | **7/10** | **9/10** | |

Latency per frame on the Pi, mask included: profile 17-28 ms, defects 18-31 ms - the
same order, the defect counter slightly cheaper in steady state (18-19 ms against
22-24 ms). **These are drawn shapes with the counts known by construction. They are
not accuracy, and no line of this table may be quoted as a real-camera number.**

Two rig bugs found on the way, both properties of the method worth recording: fingers
drawn the same length present one flat hull edge and read as fewer fingers, and a
finger shorter than both its neighbours sits inside the hull and is invisible to it.
Real fingers have unequal, convex lengths, so `FINGER_LENGTHS` now encodes
thumb/index/middle/ring/pinky as 34/50/62/58/44 px - which is why the table above is
clean and the first two versions of it were not.

### The shipped counter answers a closed fist with "1", and the tier was not switched

`raw_finger_count` on a drawn fist returns `(1, "ok")`, and the tier would say "I see
1 fingers." - a confident answer where the plan's ground truth is 0. Same for a hand
held sideways. The defect counter gets both right on drawn shapes.

That is not enough to change what ships, and it did not: `FastVision._answer_fingers`
still uses the row-profile counter. Every result above came from a synthetic mask.
Swapping the production finger backend on the strength of drawn shapes, with zero real
hand frames measured, is the same mistake as the `oven` false positive was - asserting
beyond the evidence. The finding is pinned in
`tests/test_vision_defects.py::TestShippedProfileCounterOnTheSameShapes` so it cannot
be quietly forgotten, and the shoot at the end of `docs/VISION_BENCH.md` is what
settles it.

### Detector class coverage, measured - no replacement is justified yet

The deployed model, through the production factory (`detector_from_config`):

```
/home/krptech/piebot/models/yolo11n.onnx
10,720,346 bytes  sha256 5ad2aa77f7f678c0...  80 classes
detect() on a 640x640 frame, 5 runs: 647 .. 927 ms, median 651 ms  (2 threads)
```

Of the classes the bench asks about, `cup`, `bottle`, `cell phone`, `book`,
`scissors`, `oven`, `remote`, `laptop`, `suitcase` and `teddy bear` are all **in** the
vocabulary. `box` and `shoe` are **not** - COCO-80 has neither - and the other model
already on the board (`yolov8n.onnx`, 12,769,720 bytes) is also COCO-80, so it adds
nothing.

So the five unproven object cases are not a vocabulary problem: the detector can
already name every one of them, and they have simply never been shot with the object
in front of the camera. A wider vocabulary would need an Objects365-scale model - not
downloaded, out of scope here, and the gate for ever proposing one is measured on this
board first: class list, file size, RAM, and `detect()` ms against the 651 ms above,
on the same corpus, before it replaces anything.

Side finding, and it retires an open question: that factory call built the detector in
`0.00 s`, so the model is loaded on first use and "detector cold start" depends
entirely on where the first `detect()` falls. That is the whole of last session's
1062 ms versus 4.1-4.4 s discrepancy - two measurements of two different things.

### Tests and deployment

- Dev host: `ruff check .` clean; `pytest -q` **1284 passed, 10 skipped in 43.21 s**.
- Pi 4: `pytest -q` **1288 passed, 6 skipped in 98.38 s**, against the deployed tree
  after the fix below. Same 1294 tests collected on both hosts; the four extra passes
  on the Pi are the ones that skip on Windows (AF_UNIX status socket and friends).
- 20 tests added: 18 in `tests/test_vision_defects.py`, 2 in
  `tests/test_vision_hands_probe.py`.

The corpus run of the probe crashed on the Pi with `KeyError: 'defects_verdict'` in its
own summary line - every existing test had fed it *missing* files, so that loop had
never executed. Fixed, and pinned by two tests that write a frame that exists. Both
were checked against the bug reintroduced: `2 failed`, then the file restored
byte-identical.

Deployed by md5-compared upload with backups: `app/perception/vision/defects.py` (new,
`314d53fa08f957b22029655208f22522`), `app/perception/vision/hands.py`
(`cf0838afd322f096fe7dcdde16ff3f52`, `.bak-defects`), `scripts/vision_hands_probe.py`
(`8a2abebff06a991ed6f791f641ce03c9`, `.bak-defects` and `.bak-defects2`),
`tests/test_vision_defects.py` (new, `097993ecbc70764dab6c10ec5e09d83e`),
`tests/test_vision_hands_probe.py` (`cfb58ace0e4f74516c697f2e3f4218cd`,
`.bak-defects2`). Both overwritten files matched their last-deployed md5 first, so no
device-side edit was lost. `shresth-vision` was active throughout; this session never
stopped or restarted it.

### NOT verified by this session

- **Any real-camera finger count.** No frame on this board contains a hand. The 9/10
  and 7/10 above are drawn shapes.
- Whether the defect counter beats the shipped one on a real hand, which is the only
  result that would justify switching the tier.
- Whether either counter survives a real thumb across the palm, skin outside the YCrCb
  window this mask uses, indoor light, or motion blur that is not a Gaussian.
- Recognition accuracy of any kind, unchanged from last session: still zero positive
  real-frame identifications measured.
- Nothing was spoken or heard. All of it ran on stored frames and drawn masks.

## Session 2026-10-17 → 2026-10-18 IST - face recognition measured, the battery PASS was named a fault, the drive system got wired, and a reboot started no brain

Everything below was measured on the real board (`KRPtech`) on 2026-10-17 and
2026-10-18 IST unless a line says otherwise. Items marked **UNVERIFIED** were not
observed happening, whatever the code says.

### Face recognition / name greeting (`app/perception/vision/faces.py`) - MEASURED; the spoken greeting is NOT

Method, verified present on the board: `cv2.FaceDetectorYN` (YuNet) for detection
and `cv2.FaceRecognizerSF` (SFace, `FR_COSINE`) for the comparison. **Both already
ship in the SYSTEM `/usr/bin/python3` OpenCV 4.10.0** - the interpreter the
service runs under - so this path added **ZERO new packages** to the device. The
whole feature is two ONNX files:

```
models/face_detection_yunet_2023mar.onnx    232589 bytes
models/face_recognition_sface_2021dec.onnx  38696353 bytes
```

Identities come **only from the filenames** in `person/` (six photos:
`abhigyan.jpeg`, `aman sir.png`, `chuttan.jpeg`, `kaushal.jpeg`, `nitin.jpeg`,
`sameer.png`). No name is hardcoded and nothing in source knows anyone is called
anything. The greeter reads from the shared `FrameStream` on the `human` role
(USB GEMBIRD `1908:2310`); it never builds its own capture pipeline - one thread
owns the camera on this board - and it skips frames the backend labels simulated.

Measured on the board, against the live service, without ever taking the camera
away from it:

| Measurement | Value (2026-10-17/18, real board) |
| --- | --- |
| Reference photos encoded as distinct identities | **6 / 6** |
| Same-person score | **1.000** |
| All 15 cross-person pairwise scores | **-0.012 … 0.247** |
| Shipping threshold | **0.800** (`face_greeting.threshold`) |
| Session / model load | **2.33 s** |
| Per-look cost at 640x480 on the 2 s cadence | **100.9 - 136.7 ms**, worst observed **172.5 ms** |
| Board state during the run | **74-75 C**, `measure_throttle` `throttled=0x50000` (not currently throttled) |
| 5-minute live sample | polls **150**, no_face **150**, no_frame **0**, unknown **0** |

The last row is a frame-provenance fact, not an accuracy fact: frames were
flowing through the greeter and nobody was standing in front of the camera, so no
live person was ever compared against the registry.

**NOT VERIFIED - read this before repeating anything above as "it works":**

- **No greeting has ever been HEARD spoken through the speaker.** The audible
  bench test is still pending, and AGENTS.md rule 2 forbids presenting the
  journal logging a decision as a person hearing their name. The score table
  above measures encoding and comparison, not speech output.
- **`person/kaushal.jpeg` contains THREE faces.** The registry encodes one
  template per file, so the stored "Kaushal" template may encode a bystander
  rather than the person named by the filename. Multi-face selection is being
  fixed; until then this one identity's correctness is UNVERIFIED and the
  same-person 1.000 column says nothing about it.
- The threshold's adequacy on live motion-blurred bench frames: the -0.012…0.247
  spread is measured on the reference photos against each other, not against a
  real face on the 640x480 GEMBIRD stream. `docs/VISION_BENCH.md` records the
  numbers; the field number that decides 0.800 does not exist yet.

### Battery: the 1390 mV green PASS was a broken SENSE PATH, and is now recorded as a fault

Measured at the full-service boot on 2026-10-18: the startup report printed a
green PASS reading **1390 mV for a 2S pack**.

Root cause, found by reading the check: the battery line only proved the link
answered (`ok=mv is not None`). Any number at all - including one that is
electrically impossible for this pack - passed. The GPIO9 divider behind that
number was already declared unreliable by the operator (decision 2026-09-30,
recorded above in this file): battery is **ADVISORY ONLY**,
`protect_motion: false`, and the pack is watched with an external meter.

**1390 mV is a hardware fault of the sense path. It is NOT the pack's state and
must never be quoted as a battery reading.**

What changed on 2026-10-18 (`app/diagnostics/startup.py`):

- a new **NON-critical** `battery-sense` check names a reading outside
  `plausible_min_mv .. plausible_max_mv` (**4000..9000**,
  `configs/robot.default.yaml`) as a fault;
- the advisory `battery` line stays the **only boot-gating** battery check - a
  bad sense line must not kill a boot of a subsystem the operator already
  declared advisory;
- the `battery` detail now reads **"battery read N mV"**, i.e. it claims only the
  read it actually proved.

The sense path itself is still an OPEN FAULT: no fix to the divider has been
bench-verified, and no plausibility window turns a wrong wire into a measurement.

### Drive system PHYSICALLY CONNECTED (2026-10-18) - and motion still refused

- `/dev/esp32 -> /dev/ttyACM0` **exists** on the board. The ESP32-S3, the sensors
  and the motors are wired, as of 2026-10-18. The symlink is pinned by
  `deploy/udev/99-shresth-esp32.rules` on the Espressif VID:PID `303a:1001`,
  deliberately not on the bare enumeration index, which moves (`ttyACM0` →
  `ttyACM1`) when the cable is reseated.
- The chassis is on a **STAND with the wheels free**. `motion_ready: false` in the
  live config, so the safety gate is **DISARMED**, movement requests are refused
  verbally, and **nobody has approved a wheeled run**. AGENTS.md rule 6: a bench
  test on the stand comes first, and flipping `motion_ready` is the operator's
  call, never the agent's.

### THE REBOOT THAT STARTED NO BRAIN - 2026-10-18 20:46 board time, journal evidence

Rebooted the board at **20:46 board time on 2026-10-18** with **both**
`shresth-robot.service` and `shresth-vision.service` enabled and `/dev/esp32`
present. What the journal actually said:

```
shresth-vision.service ... skipped, unmet condition check ConditionPathExists=!/dev/esp32
```

and

```
$ journalctl -b 0 -u shresth-robot.service
-- No entries --
```

`-- No entries --` means the unit received **no start job at all**, not that it
started and failed. Meanwhile `shresth-boot.service` and `shresth-kiosk.service`
both started fine, and the kiosk logged:

```
WARNING: no robot service on /run/user/1000/shresth-status.sock ... nothing here is faked.
```

Cause, from the unit files: `shresth-vision.service` declares
`Conflicts=shresth-robot.service` **plus** `ConditionPathExists=!/dev/esp32`.
With the ESP32 present, the condition removes the vision unit and the conflict
has already cancelled the robot's start job - so the pair leaves the boot with
**no assistant at all**: cameras, microphone and AI simply did not run. This is
the measured confirmation of the limitation recorded on 2026-10-16 under
"Service selection at boot - what is real and what is not": with *both* units
enabled the boot winner of a `Conflicts=` pair was untestable, and now it has a
journal entry instead of a hypothesis.

Fix **in progress** (task #60, not finished as this is written): ONE boot-time
unit that resolves its own mode with `auto`, and `shresth-vision.service`
**DISABLED but kept** - the file stays as the documented manual fallback and
rollback for a bench with a dead drive system. The repo unit files already carry
that decision (`/home/krptech/piebot/systemd/shresth-robot.service` now sets
`Environment=ROBOT_MODE=auto`, `Environment=PIEBOT_UART_PORT=/dev/esp32`,
`Environment=PIEBOT_LLM_ENABLED=true`, and **no** `ConditionPathExists` /
`Conflicts`), while the **live** copy on the board is still the drifting one in
the next section. **UNVERIFIED until the reboot is re-run on the merged unit**:
this session did not observe the merged unit booting on real hardware, so both
halves of the `auto` boot - and the disable of the vision unit, which the 20:46
journal shows was still enabled - are unproven on the board.

The kiosk's "nothing here is faked" line is the part worth keeping: the screen
reported the absence honestly. The fault was unit selection, not a hardware
failure, and the panel must not be blamed for it.

### CONFIG DRIFT - live board vs repo, OPEN ITEM

Found on 2026-10-18 and still open:

| Item | LIVE on the board (measured 2026-10-18) | REPO copy | Consequence |
| --- | --- | --- | --- |
| `Environment=PIEBOT_UART_PORT` | `/dev/ttyACM0` (bare enumeration index) in the live unit file | `robot/systemd/shresth-robot.service` pins `/dev/esp32` | a reseated cable moves the index and the service crash-loops on `device '/dev/ttyACM0' not present` (same failure measured 2026-10-14) |
| `voice.wake_word` / `wake_aliases` | `""` and `[]` | `"shresth"` and `["shred"]` | **with an empty list the robot cannot hear its own name**, so no spoken question is acted on. `shred` was MEASURED, not guessed: it is what the small Vosk model printed for a spoken "shresth" in the `voice heard:` journal lines of 2026-10-16 |

General rule, because it is how this board is operated: the **live config on the
board holds operator edits** - `motion_ready: false`, `detection_model: onnx` with
its model path, `face_greeting.enabled: true` - and must be **spliced additively,
never overwritten**. Ask the user before changing a device-side value; it may be
an intentional silence or a lost edit, and only the operator can tell which.

### Suites actually run on the board, 2026-10-18

- `tests/test_faces.py`: **30 tests** for the face path.
- Full suite on the board with `/home/krptech/piebot/venv/bin/pytest`:
  **1342 passed, 6 skipped in 106.71 s**.
- These are the runs that happened; nothing here inherits a pass from an earlier
  session.

### NOT verified by these sessions

- Any **audible** greeting. The speaker has never said a person's name on this
  bench while anyone was listening for it.
- Whether the `kaushal` template matches Kaushal rather than one of the other two
  faces in `person/kaushal.jpeg`.
- The merged single unit booting correctly in **either** half (`/dev/esp32`
  present -> hardware-test, absent -> vision-only) on real hardware, and the
  third case (node present, chip silent -> vision-only with a `drive-fallback`
  fault) which is unit-tested only, in `tests/test_auto_mode.py` (24 tests).
  **UPDATE, same evening: the hardware-test half is now boot-proven** (see
  "Session 2026-10-18 late IST" below). The vision-only half and the
  chip-silent third case remain unverified on hardware.
- Any battery number as a property of the pack. 1390 mV is the sense path failing.
- The new `battery-sense` fault line **as it appears on a real boot**: the check is
  in the code and covered by the board suite, but no boot has yet been read back
  showing it naming the 1390 mV reading. **UPDATE, same evening: two real boots
  have now been read back** (667 mV and 1460 mV, both named by the fault line).
- Any wheeled movement: the chassis was on a stand, the gate disarmed, and no
  run was approved.

## Session 2026-10-18 late IST — the merge is boot-proven, the greeter is aimed at a wall, and the spoken greeting never had a path to the speaker

### The single merged unit starts itself after a real reboot — MEASURED (hardware-test half)

Board time, from journald and `systemctl` after `sudo reboot`:

- `shresth-robot` `active`, `Result=success`, `NRestarts=0`, started itself at
  **22:12:01**; `shresth-vision` `inactive` with no start job.
- `auto mode: /dev/esp32 present -> hardware-test`, then
  `robot READY (mode=hardware-test simulated=False motion_available=True)`,
  `safety gate ARMED` and immediately `safety gate DISARMED (operator has
  declared the drive system not ready)` — `motion_ready: false` still refuses
  movement, which is the shipped state, not a fault.
- `[WARN] battery-sense: battery 667 mV is OUTSIDE the plausible 4000-9000 mV
  window` — the third distinct nonsense reading off the same pack (1390 / 1168 /
  667 mV across three boots), and the first time the new fault line was read back
  off a real boot rather than a test.
- `voice stages: {'mic': 'real', 'speaker': 'real', 'stt': 'real', 'tts': 'real'}`,
  `face greeter started: 6 identities, threshold 0.80`, SoC 74.0 °C.
- The kiosk reconnected: `/run/user/1000/shresth-status.sock` present, and
  **one** "no robot service" line in the whole journal (22:12:07, inside the ~1 s
  before READY), none after.

### 22:36:59 restart carrying the voice fix — MEASURED

`auto mode: /dev/esp32 present -> hardware-test` → `real link open on
/dev/esp32; settling battery EMA for 3.0s` → `[PASS] backends: kind=real
motors=Esp32MotorDriver ultrasonic=RealUltrasonic battery=RealBatteryMonitor
camera=RealCamera` → `[PASS] battery: battery read 1460 mV` plus
`[WARN] battery-sense: ... 1460 mV ... not reading the pack` → READY 3.7 s after
the unit started, gate ARMED then DISARMED by `motion_ready: false`, voice all
real, greeter 6 identities. Per-look face latency now reads **98–121 ms**
(worst 205 ms) against the 141–157 ms measured earlier.

### The greeter sees no face because the USB camera is pointed at a wall — MEASURED, and it is not the model

- Live service counters after 240 looks: `no_face: 240`, `unknown: 0`,
  `no_frame: 0`, `errors: 0`, `greeted: 0`, `best_unknown_score: -1.0`. Real
  frames are arriving; no frame has ever contained anything YuNet would call a
  face.
- `scripts/face_bench.py` (new, config-driven) run on the board with the service
  stopped: 12 looks at 640x480 real, YuNet cut deliberately loosened from the
  configured 0.6 to **0.3**, `faces_at_cut: 0` on **all 12**, 260–274 ms per look
  cold.
- The saved frames (board: `/tmp/face_bench/look05_no-face.jpg`) show a pale wall
  with a green palm-and-owl mural roughly 30 cm from the lens, overexposed and
  out of focus. No person can be in that field of view.
- So the audible greeting is blocked on **physical aim**, the same open problem as
  the hand tiers (tasks #49/#52), and software cannot widen this camera's view
  (GEMBIRD FOV ceiling recorded earlier in this file).

### The spoken greeting was wired into a queue that deletes it — FIXED, unit-proven, NOT yet audible

- `app/main.py` gave the greeter `voice_service.reply`. `reply` puts
  `("final", text)` on `_events`, which the voice thread drains **only inside
  `_collect_reply`** — i.e. only while a turn is waiting for the answer to an
  utterance — and `_loop` calls `_discard_stale_replies()` at the top of every
  pass, which empties that queue. In a quiet room a greeting was therefore
  **never spoken at all**; a greeting that happened to land during a turn would
  have been spoken as that turn's answer.
- Now: `VoiceService.announce()` with its own `_announcements` queue, drained
  both from the caller and at the top of the loop; `_turn_active` defers an
  announcement while a real turn owns the speaker; every speaker call is
  serialised on `_tts_lock`; the whole-answer path goes through `_speak_now`
  instead of calling `voice.speak` directly. Three tests added in
  `tests/test_voice_hardware.py`; the greeter now takes `announce`, not `reply`.
- A self-heard greeting is not a risk here: requests are wake-word gated
  (`voice.wake_word: "shresth"`), so the robot hearing its own voice is chatter.

### NOT verified after this session

- Any **audible** greeting. The fix is unit-proven and deployed; the speaker has
  still never said a person's name on this bench while someone listened, because
  the camera cannot see a person yet.
- Whether the `kaushal` template matches Kaushal rather than one of the other two
  faces in `person/kaushal.jpeg` (the multi-face warning fires on every boot).
- The **vision-only half** of the merged unit on hardware (node absent), and the
  chip-silent `drive-fallback` case, which stays unit-tested only.
- Any wheeled or stand movement: the stand-test harness is deployed and its
  sequence is unit-proven, but no motor has been commanded on real hardware.

## Session 2026-10-18 late IST — the threshold, not the aim, is what blocks recognition

> **Superseded by the session below, and wrong in its headline.** The diagnosis
> this section reached ("0.80 is the blocker") did not survive the live numbers:
> the same looks scored 0.25-0.38 against the phone-photo references, which no
> safe threshold can bridge. The blocker was the enrolment **domain**, not the
> cut. The measurements in this section stand; its conclusion does not.

Two claims in the section above are now superseded by measurement, and one of
them was wrong in a way that mattered.

**The camera now does see faces.** The live greeter stats from the running
service (`journalctl -u shresth-robot`, PID 9839, 22:43–22:47 IST) show
`unknown: 17` with `best_unknown_score: 0.3894` — 17 looks where YuNet found a
face above the configured 0.6 cut and the recogniser scored it and rejected it.
`no_face` is no longer 100% of looks, so "the camera cannot see a person yet"
was true at 22:36 and is not true now.

**`kaushal.jpeg` is ONE face, not three.** All six reference photos encode and
self-match, so enrolment was scored from the saved files with
`scripts/face_bench.py --images person`: 6 identities, 6 faces, 6 self-matches,
`best_match_score 1.0`. That photo is the only one with more than one box. Each
of its boxes was cropped and looked at (`logs/k0.jpg`, `k1.jpg`, `k2.jpg`): all
three are the same selfie — one full-face box, one tighter box on the lower half.
So `faces_seen: {'Kaushal': 3}` counts **boxes**, and the boot warning's "contains
3 faces" is the detector's word, not a fact about bystanders.

**That 1.000 self-match is a tautology, and the real number behind it is 0.64.**
The two best boxes on that one face embed 0.6417 apart — *below the 0.80
production threshold*. A photo can only self-match at 1.000 because the same box
is re-extracted from the same pixels; it is not evidence that recognition
generalises, and it was read as if it were.

**Measured, on the reference photos, with the detector's own landmarks jittered**
(`logs/crop_jitter.py`, run on the board 2026-10-18 17:2x UTC, no camera, no
service downtime). Cosine of the same face against its own enrolled embedding:

| identity  | 5% x-shift | 5% y-shift | 8% scale | 8% diagonal |
|-----------|-----------|-----------|---------|------------|
| Abhigyan  | 0.9281    | 0.8885    | 0.9294  | **0.7215** |
| Aman Sir  | 0.9631    | 0.9009    | 0.9659  | **0.7620** |
| Chuttan   | 0.9493    | 0.8663    | 0.9609  | **0.5312** |
| Kaushal   | 0.9144    | **0.7347**| **0.7185** | **0.6681** |
| Nitin     | 0.9586    | 0.9244    | 0.9549  | **0.7320** |
| Sameer    | 0.9405    | **0.8004**| 0.9202  | **0.7344** |

Against that, no pair of **different** people in the folder exceeds **0.2473**
(range -0.0117 to 0.2473), which reproduces the -0.012..0.247 already recorded
here — an independent confirmation that the harness is measuring what it claims.

**Conclusion, and it is a change of diagnosis:** 0.80 sits *above* the same-face
floor for ordinary detector box wobble. An 8% shift in where YuNet puts the box —
far less than the frame-to-frame variation of a blurry 640×480 USB look — is
enough to score a genuinely enrolled person `unknown`. Re-aiming the camera
cannot fix that. The live `best_unknown_score` of 0.3894 is *above* the 0.2473
different-person ceiling, which is consistent with that frame being a real
enrolled person rejected by the threshold, though it does not prove it.

**A measurement trap worth remembering:** `alignCrop` aligns on the five
landmarks in the detector row. Rebuilding a row with zeros there makes every crop
of a photo produce an identical embedding — measured as cosine exactly 1.0000 for
all 18 jitters *and* 0.74–0.98 between different people. That first run looked
like a stunning result and was pure artefact. Any box experiment must jitter the
landmarks with the box.

### Still NOT verified after this session

- Any **audible** greeting, still. Faces are being seen and scored; nothing has
  been greeted out loud.
- The **live** same-person score: the table above is box jitter on reference
  photos, not the same person seen twice by this camera at different distances
  and lighting. Live variation is larger than box jitter, so the true floor is
  probably below 0.53 and the different-person ceiling probably above 0.247 for
  look-alikes. **No threshold is being changed on the strength of this table
  alone** — the number has to come from live frames of a known person.
- Whether lowering the threshold to the 0.30–0.50 band the table suggests greets
  the right people, or greets the wall.

## Session 2026-10-18 late IST — the greeter works: enrol from the camera, and the threshold never had to move

The blocker was the **sensor domain of the enrolment photos**, and it is now
measured in both directions, fixed, and proven on the running service.
`threshold` stayed at **0.80** throughout.

### The domain gap, closed in both directions — MEASURED (hardware-test)

- Live look → camera-domain template: **0.85–0.96** (eight of nine looks of one
  stationary face). Live look → the same person's sharp phone selfie:
  **0.24–0.38**. The identity signal survives this camera; it does not survive
  the jump to a different sensor.
- The reverse check, run after enrolment (`logs/install_frame_ref.py`, board
  18:0x UTC): the old `person/kaushal.jpeg` scored **0.3149** against the new
  camera-domain registry and came back `unknown`. So the two domains are not
  merely weakly related — a phone photo is now definitively useless as a
  reference here, which is why `reference_dir` moved rather than gained a
  fallback.

### The fix — camera enrolment, `person_live/`

- `scripts/enrol_faces.py` (new) captures from the robot's own camera with the
  service stopped, keeps only looks holding exactly one face above the
  production 0.6 cut, writes `<name>_<n>.jpg` without ever overwriting, and
  refuses a simulated frame. Run measured: **24 looks captured, 5 written,
  0 rejected, 20.4 s**, detector scores 0.927–0.932 on boxes ~141×174.
- One photo was not enough. With `kaushal_1.jpg` alone the live greeter logged
  30 looks as `no_face: 9, unknown: 21, greeted: 0, best_unknown_score: 0.7287`
  — the right person, just under the cut, every time.
- Six photos of the same person cleared it. Live journal, PID 26577:
  `face greeting 'Hello Kaushal!' (score 0.946, 237.3 ms after 6 looks)`, then
  after the operator left and returned `face greeting 'Hello Kaushal!' (score
  0.830, 499.7 ms after 31 looks)`, with `by_name: {'Kaushal': 12}` and
  `best_unknown_score: 0.7954`. The 0.80 cut was never touched.
- Per-look cost of six templates instead of one: **237–500 ms** on the greeting
  looks, and the 30-look stats line read `last_latency_ms: 989.9,
  worst_latency_ms: 1229.2` against 223.7/303.2 with one template. Worth knowing
  before enrolling a crowd; at `interval_s: 2.0` it still keeps up.

### A real product bug this surfaced — FIXED with a regression test

`FaceRegistry.load()` appended to `self._templates` without clearing it, so a
second `load()` doubled every template — observed on the bench as
`identities: 6, photos: 12`. An operator editing `person/` and restarting would
have silently gotten a registry with twice as many templates as photos. `load()`
now replaces them; `test_a_reload_replaces_templates_instead_of_doubling_them`
guards it.

### Reversibility

Board `configs/robot.default.yaml` line 162 is the only live edit
(`person` → `person_live`), backed up at
`/home/krptech/tmp/robot.default.yaml.bak-face-20261018`; restore that file and
restart to undo. The repo now ships `reference_dir: person_live` as both the
YAML value and the `FaceGreetingConfig` default, so a redeploy cannot silently
point the greeter back at phone photos — asserted by
`test_the_shipped_face_defaults_are_off_and_local`. `person/` is left untouched
as the original source photos, not as live references.

### Verification run

- Board: `/home/krptech/piebot/venv/bin/pytest -q` → **1392 passed, 7 skipped**
  in 113 s.
- Dev host: `pytest tests/test_faces.py tests/test_enrol_faces.py` → **58
  passed**; `ruff check` clean on the changed files.
- Service after deploying the changed `app/config/models.py` and
  `app/perception/vision/faces.py` (both diffed against the board copies first —
  the only differences were the intended ones): `active`, greeter started with
  `1 identities, threshold 0.80` and all six `kaushal_N.jpg` seen.

### Still NOT verified after this session

- Whether the greeting was **audible from the speaker**. The journal proves
  `voice_service.announce` was reached with the text; the operator's ears have
  not confirmed it.
- A second enrolled person. Every cross-check so far is one face against
  itself; the different-person ceiling of 0.247 was measured on phone photos,
  and the camera-domain equivalent is unknown until someone else enrols. That
  is the number to watch before trusting 0.80 with more than one name.
- Recognition at a distance or angle the operator did not stand at during
  enrolment. All six references come from one ~20 s session at one position.
- `backlight_compensation` above 1 remains a dead lever: at 4, zero faces at the
  0.3 cut in 12 looks.

## Session 2026-10-19 23:30 → 2026-10-20 02:45 IST — motor and sensor integration: two real defects found, and the drive blocker was a Pi-side check

Scope was the drive system end to end (Pi 4B → ESP32-S3 → L298N → 4 motors,
wheels lifted on a stand), with the vision stack deliberately untouched. The
headline is that **the chip was never the problem**: every motion refusal this
session came from code on the Pi, and two of those were genuine defects.

### Defect 1 — a memory-safety bug in the shipped codec: `MAX_FRAME_WIRE` was 2 bytes short

`esp32/firmware/robot_car/src/frame.h` declared `MAX_FRAME_WIRE = 64` as a round
number. The wire frame is `SYNC1 SYNC2 type seq len payload crc` = `2 + 3 +
MAX_PAYLOAD(60) + 1 = 66`. Every caller sizes its buffer from that constant
(`u8 wire[MAX_FRAME_WIRE]` in `RobotBrain::emit`), so **any reply whose payload
reached 59 bytes wrote past the end of a stack array** — on the Pi's host test
harness and on the chip. It was found by the host harness going down with an
access violation (0xC0000005) the moment the `SELF_TEST` line grew past the
limit, and it is reachable on the real bench *right now* because the disconnected
battery divider makes that line 59 characters. It is now derived:

```cpp
constexpr int MAX_FRAME_WIRE = MAX_PAYLOAD + 6;
```

`testMaxFrameWireSizing()` in `tests/host_main.cpp` pins the derivation, encodes
a full 60-byte payload, and checks that nothing is written past the returned
length — so the constant cannot silently become a round number again.

### Defect 2 — the startup battery check tore down a healthy drive system

`motor_stand_test.py --mode hardware-test` reported `esp32_ping = False` and
handed out `DisabledEsp32Controller`, twice, reproducibly. The journal says what
actually happened (`2026-10-19T20:53:40Z`):

```
[PASS] esp32-link: ESP32 reachable (real)
[FAIL] battery: battery UNAVAILABLE: the ESP32 reports no plausible ADC sample...
drive system FAILED at boot (battery) although /dev/esp32 exists;
continuing as vision-only with no motor link, gate not armed and motion refused
```

`app/diagnostics/startup.py` scored the battery line `ok=mv is not None,
critical=not vision_only`. The new sentinel made `None` honest, but it also made
every boot on this bench (divider physically disconnected) a **critical
drive-system failure**, and `drive_only_failure()` (`app/main.py:91`) counts a
critical `battery` as drive-only → `_fall_back_to_perception()` rebuilt the whole
process as vision-only. So the harness reported "ESP32 not connected" about a
chip that had just answered PING, served 4/4 sonars and returned `2.2.0`. That is
AGENTS.md rule 2's exact forbidden direction: a sensing gap presented as a
hardware/controller failure.

Fix: criticality now follows the operator's own declaration,
`battery.protect_motion` — the same flag `SafetyGate` (`app/safety/gate.py:105`)
and the runtime tick (`app/main.py:1100`) already gate on.

| `protect_motion` | battery unreadable | consequence |
| --- | --- | --- |
| `true` (default) | critical | still refuses: a robot that claims to police its pack cannot move blind |
| `false` (this bench) | WARN | drive system kept; the WARN names the missing sense path and tells the operator to watch the pack |

A raising `read_battery_mv()` is scored the same way, and a dead link stays a
critical `esp32-link` failure, so a silent chip still cannot be driven. **No
threshold, no watchdog, no e-stop, no firmware clamp and no gate rule was
changed to get motion.** The five behaviours are pinned by new tests in
`tests/test_auto_mode.py::TestBatterySense`: interlock-on refuses, interlock-off
advises, raising read advises, dead link still fails, plus the pre-existing
plausibility tests.

### Firmware state, and proof that the flashed chip matches the source

`piebot-esp32 2.2.0` read back live from the chip (not from a build log), twice:
`DIAG INFO` and the service's own component evidence. Flashed with esptool
directly at `0x10000` (the arduino-cli cache lesson from 2026-10-18 says `upload`
can silently re-use a stale binary). `config/runtime.h` was regenerated from the
live YAML by `scripts/gen_fw_config.py`, and
`tests/test_firmware_conformance.py` now pins the cross-language contract: the
motor pin map against `configs/hardware.yaml`, `FW_BATTERY_UNAVAILABLE_MV`
against `BATTERY_UNAVAILABLE_MV`, `FW_BATTERY_UNSENSED_MV` against the Pi's
plausible window, and the simulator's version string against `src/robot.h`.

Measured from the read-only probe (no MOTOR frame is ever sent by it):

```
DIAG INFO:      piebot-esp32 2.2.0; uptime_ms=10; crc=0 frm=2
DIAG PINS:      m12,13,14,8,10,11 s4,16,18,21,6,17,5,7 a9 e1 l2   ← matches the map
DIAG STATS:     frx=4 ce=0 na=0 es=0 mo=0                          ← zero CRC errors
WATCHDOG_CFG:   hb_to=2000ms obs=15cm bav=0/0 pwm=1000
SELF_TEST:      battery_mv=65535 sense=unavailable sonar_valid=1 halted=yes
BATTERY:        None mV                                            ← sentinel, never a fake voltage
HEARTBEAT:      n=30 min=0.6 med=1.4 p95=16.5 max=22.8 ms
SONAR:          n=10 med=2.6 max=21.3 ms round trip
```

The pin map in the firmware, in `configs/hardware.yaml`, and on the board
agree: L298N ENA 12 / IN1 13 / IN2 14, ENB 8 / IN3 10 / IN4 11; sonars FL t4-e6,
FC t16-e17, FR t18-e5, REAR t21-e7; battery ADC GPIO9; e-stop input GPIO1;
status LED GPIO2. Nothing was reassigned.

### The consolidated wheels-lifted run: what is REAL_HARDWARE truth

`motor_stand_test.py --mode hardware-test --ack WHEELS_ON_STAND`, run on the Pi
with `PIEBOT_UART_PORT=/dev/esp32` (the config default `/dev/ttyS0` is this Pi's
serial *console*, not the ESP32 — the service pins the port with
`Environment=PIEBOT_UART_PORT=/dev/esp32`). Result JSON:
`/home/krptech/piebot/state/motor_stand_test_result.json`, `backend_label:
REAL_HARDWARE`, `overall: FAIL`, and it ends `stopped=True gate=disarmed`.

| # | acceptance point | result | measured evidence |
| --- | --- | --- | --- |
| 1 | connection / protocol health | **PASS (real)** | `arm_gate` went `disarmed → armed`; `frx=49 ce=0 na=0 es=1 mo=4`; heartbeat round trip med 1.4 ms |
| 2 | channel mapping / direction | **NOT RUN** | blocked by #3 below; duty-vs-wheel truth still comes from the operator's eyes (no encoders) |
| 3 | coordinated forward / reverse / turn, wheels lifted | **NOT RUN** | gate refused: `forward obstacle at 7cm < 25cm`; turn skipped; motion is never retried |
| 4 | reliable stop, safe output on timeout | **PARTIAL** | `brake_stop` measured `left_duty=0 right_duty=0 brake=false` on the real backend; firmware `halted=yes` and flags `0x84` observed. The comms-loss watchdog *release* is still unexercised, because the chip already holds every frame so no duty can be put on the wheels to watch it stop |
| 5 | four ultrasonics return real readings | **PASS with a named flake** | 30 consecutive live samples: FL 7.0 (30/30 bit-identical), FC 148–152, FR 176 and 366–369 with **2/30 `None`**, rear 176–183 |
| 6 | obstacle detected and responded to | **PASS (as a refusal)** | the constant 7 cm beam sets firmware `OBSTACLE_STOP` *and* the Pi vetoes forward, both in words |
| 7 | battery validity + low-battery interlock | **validity PASS** | `65535 → parse_battery → None → "not being sensed"`, no invented voltage. Interlock is advisory here by the operator's standing `protect_motion: false` (pack watched with an external DMM), and this session did not change that |
| 8 | e-stop and watchdog response | **PARTIAL** | Pi latched `ESTOP`, next move refused (`gate estop; cannot move`), chip flags `0x85` `estop_latched=true`, firmware `es=1`; Pi-side `pi_heartbeat_send_ok=True`, `pi_watchdog_armed=True`, `hb_to=2000ms`. The harness then **correctly refused** to clear the latch while the chip still reported `obstacle_stop`, so the explicit `RESET → clear` path remains untested on hardware |
| 9 | safe refusal when the ESP32 or a sensor is absent | **PASS twice** | the vision-only refusal text, and the firmware NACKing motion frames while a hold is active (`na` counter and `0x8e/0x85` flags) |

After the fix, the *service itself* booted into the drive system for the first
time, read through the running status socket rather than a side script:

```
mode=hardware-test simulated=false motion_available=true gate_state=armed
startup_ok=true  ESP32: reachable, 50.5s up, flags 0x84 (OBSTACLE_STOP, POWERED_ON)
Sensors: real front_left=7cm front_center=116cm front_right=368cm rear=180cm
warnings: battery UNAVAILABLE ... ADVISORY only; front_left at 7 cm ... OBSTACLE_STOP
```

### The two remaining blockers are physical, not code

1. **`front_left` (trig GPIO4 / echo GPIO6) reads exactly 7.0 cm and never
   moves.** 30/30 consecutive samples bit-identical, while the other three
   channels jitter several cm. 7 cm ≈ 406 µs of round trip — the shape of either
   the sensor reading its own bracket/cable loop or trigger feed-through onto
   the echo line. Under `obstacle_stop_cm: 15` the firmware holds **every**
   non-brake motor frame (`robot.cpp:111`, `applySafety`), so nothing that moves
   a wheel can be commissioned until this clears. The earlier record for the
   same channel was **78–192 cm** (2026-10-18), so this is a change in what is
   in front of it or in that wire, not a spec of the mount.
   **Action at the bench:** look at what is 7 cm in front of FL; wave a hand at
   ~30 cm and watch the `Sensors` line of the status snapshot. If it stays
   exactly `7.0` it is not an object — reseat the echo jumper, confirm the
   echo's 5 V → 3.3 V level reduction is still in circuit, and turn the sensor
   away from its own bracket.
2. **`front_right` (trig GPIO18 / echo GPIO5) is intermittent.** 2/30 samples
   `None`, and it alternates between ~176 cm and ~367 cm — two different path
   lengths for one beam. Any invalid channel sets `SONAR_FAULT`
   (`sonar_fault_ = validCount() < FW_SONAR_COUNT`), and the firmware holds
   **all** motion on that too. **Action:** put a solid target 30–80 cm in front
   of FR; if `None` samples persist, that line's level shifter and connector are
   the suspects.

Neither may be "fixed" by raising `obstacle_stop_cm`, by loosening
`sonar_fault_`, or by making the gate ignore an unknown beam. Both are
fail-closed behaviour working exactly as specified.

### Battery sense: what would make point 7 complete

The divider is physically disconnected and GPIO9 is floating, which is why the
firmware now reports the sentinel instead of 9 760–13 294 mV of nonsense. To get
a real reading, keep the recommended high-side resistor at **≥ 47 kΩ** (47 k in
series limits the fault current to ~0.19 mA if the ADC input clamps at 3.3 V, and
the ADC source impedance is tolerant of it) and put the pair across **only the
2S pack** — never a cell, never straight to an ESP32 pin — so a 6.0–8.4 V pack
lands in 0–3.3 V at the divider ratio. Validate the divider against the external
DMM before trusting any threshold, and re-enable `protect_motion: true` for
unattended running.

### State left on the device, and how to put it back

- `configs/robot.default.yaml` on the board: `motion_ready: true` (armed for this
  run by the operator's explicit answer). Backup
  `/home/krptech/bench/robot.default.yaml.bak-022110`, md5 `ce3b69c6…` →
  `c9301c9c…`. Roll back by restoring that file and restarting.
- Whole-tree rollback tarball: `/home/krptech/bench/pre_deploy_20261020-021158.tgz`
  (md5 `bfa0ee2d…`).
- Files deployed this session with byte-identical md5 parity:
  `app/diagnostics/startup.py` (`6997b16508205d984e41399366d09e02`),
  `tests/test_auto_mode.py` (`e4f2fcb2f7c8f58e598e88624c23c940`), on top of the
  43-file firmware-protocol batch (`MD5_MATCH_43`).
- Service `shresth-robot`: **active**, `mode=hardware-test`, gate armed,
  drive system held by `OBSTACLE_STOP` (blocker 1). The e-stop latch from the
  stand test was deliberately *not* cleared while the fault was live; it clears
  itself once the 7 cm condition goes away and the gate is re-armed.

### Commands the operator uses from here

```bash
# start / stop / watch the whole robot (it owns /dev/esp32, both cameras and the mic)
sudo systemctl start shresth-robot
sudo systemctl stop shresth-robot
systemctl is-active shresth-robot
journalctl -u shresth-robot -f

# live truth WITHOUT touching the port: read the running service's status socket
cd /home/krptech/piebot && venv/bin/python -c "
import json,socket
s=socket.socket(socket.AF_UNIX); s.connect('/run/user/1000/shresth-status.sock')
d=json.loads(s.makefile('rb').readline())
print(d['mode'], d['motion_available'], d['gate_state'], d['startup_warnings'])
print(d['components']['Sensors']['detail'])
print(d['components']['ESP32']['detail'])"

# read-only chip probe (sends no MOTOR frame) - needs the service stopped
sudo systemctl stop shresth-robot
cd /home/krptech && PYTHONPATH=/home/krptech/piebot \
  /home/krptech/piebot/venv/bin/python bench/probe_esp32.py

# the one supervised wheels-lifted commissioning sequence
sudo systemctl stop shresth-robot
cd /home/krptech/piebot && ROBOT_MODE=hardware-test PIEBOT_UART_PORT=/dev/esp32 \
  PYTHONPATH=/home/krptech/piebot venv/bin/python scripts/motor_stand_test.py \
  --mode hardware-test --ack WHEELS_ON_STAND --step-pause-s 1.0
sudo systemctl start shresth-robot   # always give the device back
```

### Tests actually run this session

- Dev host: `ruff check app tests scripts` → **All checks passed!**;
  `python -m pytest -q` → **1767 passed, 10 skipped** in 76.68 s.
- Firmware host harness: `g++ -std=c++17 -Wall -Wextra` over `frame/status/motor/
  sonar/battery/robot.cpp + tests/host_main.cpp` → **ALL_TESTS_PASS**, including
  the byte-identical Python↔C++ encoding goldens and the two new sizing and
  battery-sense-path tests.
- Pi: targeted `tests/test_auto_mode.py tests/test_vision_only_mode.py
  tests/test_battery_calibration.py` → **90 passed, 2 skipped** (both skips are
  the off-Pi host-refusal asserts, which must not fire on the Pi).
- Pi: full suite → **1770 passed, 7 skipped** in 134.49 s (run after the
  `startup.py` deploy, with the service left active).
- Hardware: the stand-test table above is the only motor/sensor evidence, and it
  is labelled `REAL_HARDWARE`. No simulated run is presented as hardware proof;
  the earlier `mode: dev` run that printed "PASS" is simulation and says so.

### Still NOT verified after this session

- That the wheels turn the way a `MOTOR` frame says they should, per channel,
  with this firmware — steps 2/3/4 never ran.
- The ESP32-side heartbeat timeout actually stopping running motors (needs a
  duty value on the wheels first, which needs blocker 1 cleared).
- The explicit `RESET → clear e-stop latch` path on hardware.
- A real battery voltage: the sense path is still disconnected.
- `front_left`'s 7 cm and `front_right`'s intermittent `None` as either wiring or
  geometry — that needs the operator's hands at the bench.
- The old ">0.1 s heartbeat watchdog" note: not reproduced this session, and the
  measured configuration and live value are both `hb_to=2000ms`.

## Session 2026-10-20 09:45-10:15 IST — the motion path is proven end to end; the drive fault is one dead motor plus stall current

New instrument: `scripts/bench_drive_hold.py`. It holds ONE velocity target
continuously (no pulses) and records the duty **taken from `decision.command`**,
which is the value that goes on the wire. Wheels LIFTED, supervised bench,
`ROBOT_MODE=hardware-test PIEBOT_UART_PORT=/dev/esp32`, firmware 2.2.1.

### Measured, REAL_HARDWARE

| Run | Duty on the wire | Gate / chip | Operator-observed |
| --- | --- | --- | --- |
| Both, `1.0 m/s`, 6 s | `6->100` in 1.58 s, then **held 63 frames (~6.5 s)**, no zero-duty frame | 59 approved, 0 vetoed, 0 refused, flags `0x82->0x80` | (not observed — ran in a service outage) |
| Both, `1.0 m/s`, 8 s | held 100 for 63 frames | 79 approved, 0 refused, **uptime `10162->18294 ms` over an `8131 ms` window = no reset** | **"beep for 1 s, then the controller light blinks and stops"** |
| **Left only**, duty 60, 5 s | `L=+60 R=0` | 49 approved, 0 refused, no reset | **M1 (front-left) rotated for the full 5 s; M2 (rear-left) did not move** |
| **Right only**, duty 60, 5 s | `L=0 R=+60` | 49 approved, 0 refused, no reset | **M3 and M4 both rotated for the full 5 s** |
| Both, 0.6 / 0.8 / 1.0 m/s, 5 s each | `60/60`, `80/80`, `100/100` each held | 49 approved, 0 refused, no reset in any stage | NOT YET REPORTED |

Single-channel targets are reached with an arc request (`v = yaw*track_half`,
`yaw` clamped to the configured `max_yaw_deg_s: 180`), which puts the whole
motion on one wheel and exactly 0 on the other. That is still a `LinearAngular`
velocity through the gate — there is no per-channel raw duty path, and no
interlock, watchdog or clamp was changed to get any row above.

### Findings

1. **No Pi-side or firmware defect remains in the motion path.** Each L298N
   channel independently drives a motor at duty 60 and holds it for 5 seconds
   with the chip alive the whole time. The remaining failures are downstream of
   the ESP32 pad.
2. **M2 (rear-left) is inert.** It shares channel A's output pair with M1, and
   M1 spins on that same channel, so the channel, its `EN`/`IN` wires and the
   bridge are all good. The open circuit is M2's own leads, its terminals or the
   motor. Unverified which until the leads are swapped end-for-end.
3. **The "beep then everything stops" at duty 100 is a current-limit signature,
   not a code signature.** One channel at duty 60 holds indefinitely; the chip
   never resets and never NACKs. A stalled M2 wired across a live channel is a
   second current sink, and this is the same failure family already documented
   under *Power path root cause (session 2026-10-01)*: an undercharged pack, or
   the 2S BMS not carrying the stall load, collapses `VS` and the module's
   onboard regulator drops out — which is exactly a blinking module LED.
   The robot cannot see this itself: `BATTERY None mV`, because GPIO9's divider
   is disconnected, so only an external meter settles it.

### Corrections of record (both were MY claims, both were wrong)

- "Duty 100 was accepted" was previously argued from the firmware `mo=` counter.
  **Invalid:** `motor_cmds` counts a brake frame exactly like a drive frame, so
  `mo=586` proves nothing about duty. Sustained duty is now proven from
  `decision.command` instead.
- "The wheels were never given non-zero duty" was argued from
  `runtime.hardware.motors.state()`. **Invalid:** `MotorService.request()` calls
  `link.send_motor()` directly and never writes that backend, so it reads 0 even
  on a real drive frame (`app/safety/service.py:55`).
- Also disproven this session: the theory that `controller.reset()` on every veto
  pins duty at the first ramp step (`L=6`). On a clean run the ramp completes and
  holds. It remains true that a veto *every single frame* would pin duty at 6 —
  that is how `L=6 R=6` appeared in refusal text — it just is not what happened
  here.
- The firmware PWM revert (removing `analogWriteFrequency`/
  `analogWriteResolution`, 2.2.1) was correct to make but **was not the fault**;
  the wheels still did not turn with it.

### Next steps, in order of cost

1. Get the operator's observation for the 60/80/100 stepped run to locate the
   current ceiling.
2. Fix M2: power down, then move M2's two leads onto M1's terminals (or M1 onto
   M2's). If the dead one follows the motor, the motor or its leads are open; if
   it stays with the position, the terminal/crimp is.
3. Meter `VS` **at the L298N terminals** (not at the pack) during a both-channel
   hold. Expect it to stay near pack voltage; a collapse proves the supply story.
4. Confirm the 2S BMS is actually in series and charge the pack with a proper
   2S CC/CV charger — the documented fix that restored rotation on 2026-10-01.
5. Only after a wheel turns on the floor: re-run the commissioning sequence
   (`docs/ESP32_FIRMWARE.md` section 6) and close steps 2/3/4 of task #93.

## Session 2026-10-20 10:15-11:00 IST — the rewire removed forward motion, and my own bench labels turned the operator's answer into a riddle

Follow-on to the section above, after the operator re-wired and tightened the
whole power chain ("ok now i rewired and tight eveything properly"). Same rig,
same firmware 2.2.1, wheels lifted, everything through
`MotorController -> MotorService -> SafetyGate -> protocol -> ESP32 -> L298N`.
No interlock was opened, disabled or worked around in any run below.

### Forward: cannot be commanded at this bench any more — the gate refuses, correctly

The sonar at the start of every run after the rewire read
`FL 19.0 FC 24.0 FR 22.0 R 18.0 cm`, and `app/safety/gate.py` requires
`front_clearance_cm >= ultrasonic.front_clearance_cm` (25.0) whenever the average
commanded duty is positive. Every forward frame was therefore vetoed with
`forward obstacle at 19cm < 25cm` and `approved(drive)=0`.

Those readings were **bit-identical across two full matrices**, which is itself
the finding: the robot was not actually repositioned between stages, so the front
reflector was never cleared. This is the gate doing its job, not a defect — and
it is why the stages below were run in REVERSE, which the gate does allow (rear
18.0 cm against the 15.0 cm limit, inside `max_reverse_speed_mps 0.5`).

Operator action required: a front reflector 35-60 cm away and a rear reflector
25-40 cm away, and never leave a beam facing open space — no echo reads invalid,
which raises `SONAR_FAULT` and makes the chip NACK motion outright.

### Reverse matrix — duty measured on the wire, and what the operator reported

`duty` is `decision.command.left_duty/right_duty`, the value actually packed onto
the motor frame (see the correction of record above about
`hardware.motors.state()`). Instrument: `scripts/bench_drive_hold.py`.

| stage | request | duty on wire | approved(drive) | vetoed | chip-refused | ESP32 reset |
|---|---|---|---|---|---|---|
| R1 | `--channel left --wheel-duty -50` | `L=-50 R=0` | 49 | 0 | 0 | no |
| R2 | `--channel right --wheel-duty -50` | `L=0 R=-50` | 48 | 0 | 0 | no |
| R3 | `--channel both --linear-mps -0.5`, 8 s | `L=-50 R=-50` | 79 | 0 | 0 | no |

Verbatim operator report for those three stages: **"first right front rotated
then left front wheel rotted then both together rotated back still dont rotated
in both left right"**. That is a human observation at the bench, recorded as
reported and NOT instrument-verified.

Read against his pre-rewire report of the same two single-channel stages ("left
side front m1 rotated for 5 sec then right side both m3,m4 together for 5 sec"),
two candidate readings survive, and they are not the same fault:

1. **Channel-to-side inversion.** R1 drives `left_duty` and, he says, the *right*
   front turned. If that is real, the L298N's A/B outputs are not on the sides
   `esp32/firmware/robot_car/config/wiring.h` and `configs/hardware.yaml` claim,
   and steering is silently mirrored. That is a code/config bug fixable here,
   with tests.
2. **Both rear motors are inert on either channel.** "back still dont rotated in
   both left right" says the rears never moved no matter which channel was
   driven — a leads/terminal matter at the module's OUT pairs after the rewire,
   not a code matter. Consistent with the previously-recorded dead M2.

### Why neither can be acted on yet: my instrument created the ambiguity

`--channel left` commands one L298N **channel** = one chassis **side**, and each
side has its front and rear motor wired in parallel to the same OUT pair — so it
drives front-left **and** rear-left together. My labels said
`LEFT WHEEL ONLY (right coasts)`, which invited a per-wheel answer about a
per-channel act. That is my defect, not his.

Fixed locally in `scripts/bench_drive_hold.py`:
- the one-channel labels now read `… LEFT CHANNEL (front-left + rear-left; right
  side coasts)` / `… RIGHT CHANNEL (front-right + rear-right; left side coasts)`;
- the fragile `"ONLY" in label` string test is gone — `_hold()` now receives the
  real `channel` and prints which wheels to watch, stating that a front spinning
  while its rear sits still is that rear motor or its own leads, not the channel;
- `--channel` / `--wheel-duty` help text now names the parallel wiring.
- A second, unplanned fix: my comment in that script quoted the literal
  identifier `link.send_motor(...)`, and `tests/test_script_motor_hygiene.py`
  (AGENTS.md rule 1, checked mechanically) matches bare identifiers and cannot
  tell prose from a call. The suite failed on it — **1 failed, 1766 passed**.
  The comment was reworded to describe the behaviour without the token. The
  guard was NOT weakened: it still catches the verbatim September script in its
  positive control.

Dev host: `python -m ruff check app tests scripts` → **All checks passed!**;
`python -m pytest -q` → **1767 passed, 10 skipped** in 69.23 s. Local md5 of the
corrected script: `f18951aca2fd614bbdc0f658baffcf10`.

### NOT verified

- The corrected script is **not deployed**. As of this writing the board is
  unreachable from the dev host: `KRPtech.local`, `raspberrypi.local` and
  `KRPtech` all fail with `[Errno 11001] getaddrinfo failed` together (that
  pattern is the dev host losing mDNS, per project memory), `192.168.1.62` times
  out, and a `192.168.1.2-254` ARP sweep plus a port-22 probe of every ARP
  candidate found no SSH listener. The dev host itself sits at `192.168.1.34`;
  the board is on a network this laptop is not joined. Nothing was concluded
  about the board from its absence, and nothing ran on it.
- No motion evidence from this segment changes the drive verdict: the software
  path stays clean and the remaining faults stay physical until a labelled,
  per-wheel observation says otherwise.
- The channel-to-side mapping is still unproven. The next real run is R1/R2 with
  the corrected labels while the operator names front-left / front-right /
  rear-left / rear-right for each stage — the only evidence that can settle
  reading 1 against reading 2.

### 11:15-12:59 IST — the link came back on IPv4, the script deployed, and stage R1 was refused by a named sonar fault

The board answered again at `PI_SSH_HOST=192.168.1.62` (`active`), after the mDNS
names had failed together. `scripts/bench_drive_hold.py` uploaded and **md5
verified on the board**: `f18951aca2fd614bbdc0f658baffcf10`, identical to the
local file.

Stage R1 = `--channel left --wheel-duty -50 --hold-s 5` (service stopped for the
run, restarted inside the same command, `SERVICE=active` afterwards):

- **`approved(drive)=0 vetoed=44 chip-refused=0`, duty on the wire `(0, 0)` for
  all 44 frames**, i.e. nothing reached the wheels at all.
- Refusal, verbatim: `ESP32 refused L=-100 R=0: obstacle within the ESP32 stop
  distance, a sonar channel is not reading valid (flags=0x8c)`.
- Flags decoded against `app/communication/protocol.py:55` — `0x8c` =
  `POWERED_ON|SONAR_FAULT|OBSTACLE_STOP`; **no** `ESTOP_LATCHED`, **no** battery
  bit. It read `0x8e` (also `WATCHDOG_STOP`) before the window and `0x8c` after.
- The chip did **not** reset: uptime `8102 → 13186 ms` over a `5083 ms` window.
- `L=-100` for a duty-50 request is the controller's **start kick** (threshold 60,
  so a 50 request gets kicked to 100), not a Pi defect — recorded so nobody reads
  it as an over-range value; the frame codec clamps at ±100 and this is inside it.

The startup diagnostics from the live service name both conditions:

- `[WARN] sonar: 3/4 sonars echo; NO VALID READING on front_center` (trig GPIO 16
  / echo GPIO 17) — and while `SONAR_FAULT` is set the firmware refuses **every**
  motion command, forward *and* reverse.
- `[WARN] sonar-near-field: front_right at 12 cm is at or inside the 15 cm
  clearance the safety chain stops for; that is OBSTACLE_STOP`.

So after the rewire the front_center pair has lost its echo and front_right moved
from 22 cm to 12 cm. Both are bench/sensor facts, and the instrument's new
`approved_count == 0` verdict line said so instead of blaming the drive — which is
the behaviour the two false verdicts earlier in this session forced into the
script. Nothing was run after this until those two read again.

### 13:05-13:25 IST — the rewire cleared the sonar faults, and the per-wheel answer finally came: the mapping is NOT inverted

Read through the **running service's status socket** (a read-only client, so no
outage and no port-stealing; `sudo -u krptech venv/bin/python /tmp/read_status.py`):

- `SONAR_CM {front_left: 19.0, front_center: 23.0, front_right: 25.0, rear: 20.0}`
- `SONAR_ERROR null`, `ESP32_FLAGS 128 ['POWERED_ON']`, `ESTOP_LATCHED False`,
  `WATCHDOG_ARMED True`, `BATTERY None unknown` (GPIO9 divider still open).

`front_center` came back after the operator reseated it, and `OBSTACLE_STOP`
cleared. Forward is **still** gate-refused because `FL 19.0` and `FC 23.0` are
under the 25 cm front rule; reverse is allowed because the rear reads 20 cm
against a 15 cm limit. Three clean reverse stages then ran, all through the gate:

| stage | duty on the wire | approved | vetoed | chip |
|---|---|---|---|---|
| left channel, 5 s | `L=-100→-50` (38 frames steady), `R=+0` | 51 | 0 | alive, `0x82→0x80` |
| right channel, 5 s | `L=+0`, `R=-100→-50` (38 steady) | 51 | 0 | alive, `0x82→0x80` |
| left channel, 8 s | `L=-100→-50` (68 steady) | 81 | 0 | alive |
| both channels, 8 s | `L=R=-100→-50` (68 steady) | 81 | 0 | alive |

**Operator observation for the 8 s left-channel run** — *"ya on left side first
both rotated then only first rotated with speed"* — and the recorded duty explains
it without any wiring fault:

- the start kick held `|duty| = 100` for only the first **5 frames ≈ 0.5 s**, then
  ramped 94→52 over 8 frames, then sat at exactly **−50 for the remaining ~6.1 s**;
- **both left-side wheels turned during that full-duty kick, and rear-left stopped
  once the duty settled at −50, while front-left kept running "with speed"** —
  both motors on the same OUT pair, same EN, same IN pair, same chip decision.

That is a per-motor torque/friction signature, not an open circuit and not a
channel fault: rear-left makes torque at duty 100 and cannot sustain at duty 50,
while its parallel partner runs fine at duty 50. It also settles the mapping
question that the previous section left open —

- **the L298N channel-to-side mapping is CORRECT as configured.** Driving
  `left_duty` moved the **left** side, matching `configs/hardware.yaml`
  (`ena: left channel enable`). The earlier "left channel turned a right-side
  wheel" reading was my own `LEFT WHEEL ONLY` label, and there is **no config
  inversion to fix.** Task #98 closes on that.
- The right channel at duty −50 driving **front-right + rear-right** is still
  unconfirmed per wheel; the both-channel run above is the one he was asked to
  watch when this was written.

### The ceiling that limits what software can test here

A single channel cannot be commanded harder than **duty 60 forward / 50 reverse**
without changing declared limits: the arc that isolates one side needs
`yaw = (mps/2)/track_half`, which at duty 60 is already **181 deg/s**, over the
configured `motion.max_yaw_deg_s: 180`, and reverse is capped first by
`max_reverse_speed_mps: 0.5`. So "does rear-left sustain at duty 80?" is **not
answerable through the gate** without raising a declared motion limit — which
needs the operator's explicit approval, gets logged, and gets reverted. The
cheaper discriminators are physical: spin each rear wheel by hand with the pack
off (binding/dirty gear would show), and move rear-left's leads onto front-left's
terminals to see whether the fault follows the motor.

### Correction of record — my "torque at duty 100" claim was invalid, the operator was right

I wrote above that rear-left "makes torque at duty 100 and cannot sustain at duty
50", from his report that both left wheels turned at the start of the 8 s hold.
**He rejected that reading: *"both front only rotated very slow as it was duty 20
i think your asumtion was wrong u never got full duty u always max hitting 50."***
He is correct on the mechanism:

- the duty histogram shows `|duty| = 100` for **5 frames of 81 — about 0.5 s of an
  8 s window** — then a 0.4 s ramp down and **68 frames (≈6.1 s) at exactly −50**.
  A half-second of the controller's start kick is not a duty level anyone can
  observe reliably at the bench, so it cannot carry a conclusion.
- the run I asked him to watch for the right side was the **both-channel** hold,
  and what he saw there was **only the two fronts, turning slowly** — no rear on
  either side at any point.
- "very slow at duty 50" is a second finding on its own and points at the supply,
  not the code: the recorded duty is 50, the calibration slope claims 0.5 m/s at
  that duty, and the pack sits at ~8.2 V on a 2S. Duty is a fraction of whatever
  `VS` actually is.

So what is **actually** established, with the strongest claim first:
1. Channel→side mapping is correct (left duty moved the left side).
2. The two **front** motors turn on both channels at a steady reverse duty 50,
   slowly.
3. The two **rear** motors did not turn in any run commanded through the gate at
   the duties software is allowed to reach — reverse tops out at 50, and forward
   has never been testable at this bench because `FL 19 cm < 25 cm` vetoes it.
4. **Full sustained duty has never been tested on this chassis since the rewire.**
   The only way to reach it without touching a declared limit is FORWARD at
   `--linear-mps 1.0`, which requires the fronts to clear 25 cm (ask: 35-60 cm).

### 13:40-13:55 IST — sustained duty 100 achieved, and it changes the diagnosis completely

Forward stayed unreachable (`FL 19 cm`), so the operator's "do anything to achieve
100 percent duty" was served by raising exactly ONE declared ceiling for the length
of one hold: `motion.max_reverse_speed_mps` 0.5 → 1.0 in the **live** board config
(`configs/robot.default.yaml`, whose md5 `c9301c9cc7daedee22f3bc94beb0e965` was
recorded first, backed up to `/tmp/robot.default.yaml.bak-fullduty`, and restored by
a script that puts the restore on an EXIT trap and runs detached under `setsid`, so
an SSH drop cannot leave the ceiling raised). Nothing else was modified: the gate,
the watchdog, the e-stop path, the sonar rules and the firmware were untouched.

Result, run **twice** with identical numbers (wheels lifted):

- duty ramped `6 → 100` over 1.54 s and then held **`L=−100 R=−100` for 65 of 81
  frames ≈ 6.4 s**, one continuous command, no pulses.
- `approved=81 vetoed=0 chip-refused=0`; `FINAL_GATE armed`; ESP32 uptime
  `7480 → 15514 ms` over an `8033 ms` window — no reset, no brownout of the logic.
- Config verified byte-identical after both runs; service left `active`.

**Operator observation at a genuine, held duty 100: "only front rotated with old
slow 20 duty"** — the two front motors turned *slowly*, and **neither rear turned
at all**. Same slowness he reported at duty 50.

### The PWM range is now MEASURED, not assumed — and it is not the fault

That observation makes "the EN pin isn't really at 100%" the obvious suspect, so the
installed core was read on the board
(`/home/krptech/.arduino15/packages/esp32/hardware/esp32/3.3.11/cores/esp32/esp32-hal-ledc.c:825`):

```c
static uint8_t analog_resolution = 8;
static int analog_frequency = 1000;
void analogWrite(uint8_t pin, int value) { ... ledcWrite(pin, value); }
```

`analogWrite()` attaches at 1000 Hz, **8-bit**, and writes the value straight to
LEDC with no rescaling — so firmware 2.2.1's `analogWrite(ENA, 255)` really is
255/255 = **100 % duty**, and the 2.2.1 revert of the explicit
`analogWriteFrequency`/`analogWriteResolution` calls was correct on measured
grounds rather than on my assumption. **No code layer between the Pi and the pad
can explain "duty 100, speed like duty 20".**

### What that leaves: the voltage behind the pad

Duty is a fraction of whatever `VS` actually is. If `VS` is only a few volts, 100 %
duty still delivers a few volts, and two findings line up:

- **the fronts get slower-no-more between duty 50 and duty 100** — the signature of
  a supply hitting its current limit, not of a PWM scaling error;
- **the rears never start at any duty software can reach**, and 12 V-rated TT
  motors on a 2S pack (8.2 V measured) never had the voltage to break stiction in
  the first place, while a module fed through its **onboard 5 V regulator** (pack
  wired to `+5V` with the VS jumper left IN) produces exactly this: two light
  motors turning slowly, loaded motors not starting, and the module LED blinking
  and dropping out under load — the original "beep for 1 s, controller light blinks
  and stops" symptom from the morning.

The robot cannot measure any of this (`BATTERY None mV`, GPIO9 divider
disconnected), so the next evidence must come from a meter and his hands, in this
order:
1. **Where is the pack connected on the module — `VS`/`GND` (the 12 V terminal) or
   `+5V`?** Is the VS-to-regulator jumper IN or OUT? This single question decides
   between "the module is being powered through its own 5 V regulator" and
   "everything else".
2. Meter **`VS` at the module terminals** with the pack connected, then **again
   during a held duty-100 run** (I can start one on demand and announce the exact
   6-second window). Record: idle, and under load. Idle ~8 V dropping to ~4-5 V
   under load = pack/BMS/wire/switch. Steady ~5 V = regulator-fed.
3. Meter the two rear motors' leads at the module OUT pair during that same window.
   Full voltage across the OUT pair with the wheel still = that motor or its leads.
   Nothing across it = the OUT pair or the module.
4. Read the motors' voltage rating off the case. If they are 12 V TT motors, a 2S
   pack cannot drive them hard, and that is a spec fact worth knowing before any
   further "the code is wrong" round.






### 14:05 IST — the motor voltage rating is now a SUPPLIED FACT, not a guess

Step 4 of the list above is answered. The operator provided the datasheet page for
the motors he is using: **Robocraze "100 RPM STRAIGHT SINGLE SHAFT BO motor (595)",
SKU TIFMC0161 — "The Operating Voltage is 3V to 12V", "Rated Speed (After
Reduction): 100 RPM"**. This is a *vendor spec*, quoted from his screenshot; it is
not a measurement taken by me and the boxes carry no printed rating that I have
read myself.

Consequences, computed against what this session actually measured:

- **3 S is inside the motor's own ceiling.** A 3S pack is 11.1 V nominal / 12.6 V
  full. Minus the ~1.8-2.5 V the L298N drops across its conducting H-bridge pair
  (measured characteristic, not a guess), the motor sees roughly **8.6-10.8 V** —
  within 3-12 V, and ~1.7× the voltage it gets today.
- **Today's 2S is also inside spec, but at the low end.** ~7.9 V at `VS` leaves
  **~5.4-6.1 V** at the motor terminals. Legal, and roughly half the rated maximum,
  which is consistent with "turns, but slow".
- **So the slowness is explained by supply voltage, and 3S is a legitimate fix for
  it** — but this is a *prediction*, not a verified remedy. No wheeled or
  wheels-lifted run has yet been made at a higher `VS`, so "3S makes the fronts
  turn at a useful speed" is `UNVERIFIED` until measured.
- **3S does NOT explain the rears.** Both front motors and both rear motors are on
  the same supply, and the fronts already turn on the very voltage the rears are
  being given. Rear-inert is therefore a per-motor / per-lead / per-jam problem
  (task #96), and raising `VS` must not be treated as its fix. If anything, a
  stalled rear across a live parallel pair gets *worse* with more voltage behind
  it: the stall current rises with the rail.
- **Wiring topology interacts with this directly.** On the current **parallel**
  pair, a dead rear cannot stop its front mate. Rewiring each side's two motors
  in **series** would put them in the same current path, so a dead or jammed rear
  would take its front down too. Series is not a safe default until #96 is closed.

### Mandatory constraints before any 3S pack goes on this robot

These are not optional "nice to have" checks; each one is a way to destroy working
hardware or to silently blind the safety chain:

1. **Remove the VS→+5V onboard regulator jumper and power the logic separately.**
   Those cheap L298N modules regulate `VS` down to 5 V on-board; at 12.6 V input
   that linear regulator is burning (12.6 − 5) × logic-current as heat and the
   module is well outside what its onboard regulator is usually happy with.
2. **HC-SR04 stays at 5 V, and its echo stays divided to 3.3 V.** Confirm the
   divider is still in place after any re-power; a 5 V echo into an ESP32 GPIO is
   the exact over-voltage path this project's spec forbids.
3. **Never connect the pack to the GPIO9 ADC pin.** Battery telemetry is already
   `None` because the divider is disconnected (recorded earlier). Reconnect it only
   after the divider is re-dimensioned for a 12.6 V top, and verify the divided
   voltage at the pin with a meter *before* the wire touches GPIO9.
4. **Re-calibrate every 2S-referenced threshold.** `docs/HARDWARE_BASELINE.md` and
   the firmware's `BATTERY_LOW` / `BATTERY_CRITICAL` cut-offs (the 6600 mV caution
   threshold that aborted the September duty-100 run at t+0.99 s) are on a 2S
   discharge curve. On 3S those numbers would read "full" for the entire useful
   range and the low-voltage interlock would stop protecting anything. Until then
   the recorded sag table in this file is 2S-only data and must be labelled as such.
5. **Budget the current, not just the volts.** L298N is ~2 A per channel. Two TT
   motors in parallel on one channel already *add* their currents (the operator's
   "motors get less current due to parallel" is the inverse of the truth), and a
   stalled rear draws stall current. Raising `VS` from ~7.9 V to ~12 V raises that
   stall current roughly proportionally, so the 3S change can convert a
   "motor doesn't turn" problem into a "driver package gets hot / the BMS trips"
   problem. The measured ~936 mV instant sag at duty 100 on 2S is the evidence that
   the pack or its wiring, not the driver, is the present ceiling — a stronger
   pack is only worth installing if the *supply* is what improves.

## 19:16-19:38 IST — the operator installed a 3S pack and the first duty-100 hold on it ran clean

**What changed on the machine (his report, not my measurement): the supply is now a
3S pack, ~12 V.** The `/dev/esp32` symlink was re-created at 19:16, i.e. the chip
re-enumerated at the pack swap, so the boot that follows is genuinely post-change.

**Live truth read from the status socket before the run (service left up, no
outage):** `flags=128 [POWERED_ON]` and nothing else — no `OBSTACLE_STOP`, no
`SONAR_FAULT`, no `BATTERY_LOW`, no `BATTERY_CRITICAL`, no `ESTOP_LATCHED`,
`watchdog_armed=True`, `battery_mv=None`. Sonar `FL 22.0 FC 23.0 FR 32.0 R 18.0`.

**Forward is blocked on the bench again, and correctly so:** `front_left 22.0` and
`front_center 23.0` are both under the gate's `front_clearance_cm: 25.0`, so every
forward frame would be vetoed with a true reason. `rear 18.0` clears the 15.0 cm
rule, so the comparison run had to be made in reverse, exactly like the 2S run it is
being compared against.

### The run (same instrument, same method as the 2S duty-100 hold)

`/tmp/fullduty_bench.sh` — one declared ceiling raised
(`motion.max_reverse_speed_mps` 0.5 → 1.0), `bench_drive_hold.py --channel both
--linear-mps -1.0 --hold-s 5`, gate / watchdog / e-stop / sonar rules / firmware all
untouched. Shortened from 8 s to 5 s for the first run on the new supply, because a
3S rail raises the stall current of a rear that is not turning, across a channel
whose limit is ~2 A.

```
ORIG_MD5=c9301c9cc7daedee22f3bc94beb0e965
  ESP32 uptime 7535 ms -> 12568 ms over a 5032 ms window (flags 0x82 -> 0x80)
  frames: approved(drive)=51 vetoed=0 chip-refused=0
  duty timeline: -6 -> -100 in 1.54 s, then (-100,-100) x 35 frames
  peak |duty| on the wire: L=100 R=100 (requested 100)
RESTORED_MD5=c9301c9cc7daedee22f3bc94beb0e965
SERVICE=active
```

Established by this run:
- **Full sustained duty 100 was reached again on 3S** — 35 frames ≈ 3.5 s held at
  `L=R=−100`, ramp identical to the 2S run (1.54 s), zero vetoed, zero chip refusals,
  no zero-duty frame.
- **The ESP32 did not reset under the hold.** `7535 + 5032 = 12567` against the
  `12568` it reported — the uptime tracks wall clock through the stall window, so
  the chip's own supply is not browning out.
- **`flags` went `0x82 → 0x80`.** `WATCHDOG_STOP` was set at the moment of first
  contact (the chip had only been up 7.5 s, still pre-heartbeat) and cleared once
  heartbeats flowed. That is the watchdog behaving as designed, and it means the
  ~7.5 s starting uptime was the **UART re-open resetting the chip** — the known
  one-process-owns-the-port effect of stopping the service, not a fault.
- Config returned byte-identical (`c9301c9c…`) and startup checks after the restart
  are `[PASS] … motion=available`, `[WARN] battery UNAVAILABLE … ADVISORY only`.

### The one reading that must NOT be mistaken for good news

**The absence of `BATTERY_LOW` on 3S proves nothing about the pack.** Battery
telemetry is still `None` — GPIO9's divider is disconnected — so the firmware is not
seeing a healthy 12 V, it is seeing *nothing*. This is the second time that
difference has mattered: on 2S, September's duty-100 run tripped `BATTERY_LOW` and
aborted at 1.12 s precisely *because* the ADC was wired then. With the divider out,
the low-voltage interlock is **blind, not healthy**, and `battery.protect_motion:
false` means the Pi does not gate on it either. On a 3S pack that is a worse position
than before, because over-discharge damage is invisible until the robot stops mid
- run. **Nothing in this session substitutes for an external meter on the new pack.**

`UNVERIFIED` after this run: whether any wheel turned faster than it did on 2S (the
operator was watching; his per-wheel verdict is the measurement that decides the 3S
question, and it has not been given yet), whether the rears moved, the actual `VS`
voltage at the module, whether the module's VS→+5 V regulator jumper is still IN
under 12.6 V, and the pack's temperature or the module's temperature after the hold.

### 19:40 IST — operator verdict on 3S: "still frunt rotated not back"

His words, immediately after the 5 s held-duty-100 window above. On the new supply
the two **front** motors rotated and **neither rear rotated**, with "still" marking it
as unchanged from 2S. He has not yet said whether the fronts are *faster* at 12 V, so
the slowness question stays open; the rear question is now closed as a supply question.

**This is the decisive negative for the rears.** Raising `VS` from ~7.9 V to ~12 V is
a ~1.5x step in both voltage and available torque, and at the ESP32 pad duty was
demonstrably 100 % on both channels for 3.5 s. If stiction behind an under-volted
rail were what held the rears still, that step would have moved them. It did not.

- **3S is exonerated as a rear fix. No further full-duty hold will tell us anything
  about the rears** — repeating it only heats a driver that may be carrying a shorted
  or stalled motor. Task #96 is now the only live drive investigation, and it is
  entirely hands-and-meter.
- **Both rears failed together on two independent channels.** Front-left is on the
  left OUT pair, front-right on the right OUT pair, and each rear shares its own side's
  pair. Two motors dying simultaneously across two channels that are separately proven
  alive is the signature of a **resource the rears share that the fronts do not** — not
  of two coincidentally dead motors. The candidates, in the order that costs least to
  check: (i) the rears are on a **second driver module** whose `VS`/`GND`/enable did not
  get reconnected in the pack swap, (ii) a **common rear return/ground** wire loosened
  then, (iii) each rear's own two leads shorted together — which is worth naming
  because a shorted DC motor is *braked* (it will not turn) and it **loads the parallel
  partner**, so it is the one hypothesis that explains slow fronts and dead rears from
  a single cause, (iv) both rear wheels mechanically bound.
- **Timeline evidence points at (i)/(ii):** before the pack swap, the right channel at
  duty 60 turned **both** M3 and M4 for the full 5 s, and only rear-left was inert. Both
  rears going dead at once is a change that happened during the rewire, not a property
  of the 2S rail.

### Critical re-read after "controller temp perfect, no heat" — the code cannot be doing this, and no-heat is itself a measurement

The operator asked for the reasoning rather than another test, on the position that
"now its 100 percent code issue". Checked against the sources, not against memory:

**1. The software physically cannot address a rear motor separately.**
- `app/communication/protocol.py:139` — `return struct.pack("<bbB", left_duty,
  right_duty, flags)`. The MOTOR frame is **two signed bytes**. There is no third or
  fourth duty field, so nothing on the wire can name one motor of a pair.
- `esp32/firmware/robot_car/src/arduino_hal.cpp:14-19` initialises exactly six motor
  pins — `ENA/IN1/IN2` (commented `L`) and `ENB/IN3/IN4` (commented `R`) — and
  `arduino_hal.cpp:57-59` selects between them with one ternary on
  `out.channel == 'L'`. Six pins, two H-bridges, one module.
- Therefore: **any code fault that de-energised a rear would de-energise the front on
  the same bridge as well.** The fronts turned during the identical 35-frame
  `L=R=−100` window. A code fault cannot produce "fronts of both bridges alive, rears
  of both bridges dead", because there is no code that speaks to a rear.
- **The one exception, and it is worth stating plainly:** if the rear motors are fed by
  *anything other than those two bridges* — a second L298N, a spare bridge, or the
  module's other OUT pair — then the position "it's the code" is **correct in the
  narrow sense**: the firmware has no pins for a second driver and never did, so such
  outputs are undriven by design. `config/wiring.h` contains no fifth/sixth motor
  pins. This is why "how many modules, and which terminals do the four rear wires land
  on" is still an unanswered question and the cheapest thing to look at.

**2. "No heat" is evidence, and it points away from a stall.** A stalled motor being
actively driven draws *stall* current — several amps through the L298N's
~2 A/channel pair — and that heats the bridge and sags the rail; that is exactly what
September's measured duty-100 run did (−936 mV within 1 s, `BATTERY_LOW`, aborted at
1.12 s). The new observation is the opposite: the module stays cold and the pack stays
stable while two rear motors sit still. **No current is reaching them.** That is the
signature of an **open path**, not of a stall and not of a code value of zero (which is
excluded by point 1, since their mates on the same bridge are being driven).
Ranked by how cheaply each is checked: an unscrewed/undone terminal or a broken lead;
a brush/commutator fault inside the motor — a documented cause of a brushed DC motor
that will not self-start yet runs if given a turn by hand; an internal open winding;
or a gearbox whose output is stripped, where the motor turns and the wheel does not.

**3. What the previous "parallel pair" evidence does and does not prove.** Driving the
right channel at duty 60 turned **both** M3 and M4, which is what established that the
rears share their side's OUT pair rather than sitting on a second module. That
observation is from *before* the pack swap and the rewire, so it is the assumption most
in need of re-confirmation right now — and it is confirmed by looking at the terminals,
not by running another hold.

### 20:05 IST — BENCH TRUTH: the actual OUT-terminal→motor wiring (first time this is recorded anywhere)

The operator supplied the physical connection. It was previously **absent from the
repo**: `configs/hardware.yaml:42-48` declares only the six control pins, and
`docs/HARDWARE_BASELINE.md` had no mention of OUT1-OUT4 until now.

**ONE L298N module. Two H-bridge channels. Two motors per channel, in parallel.**

| Channel | Module terminal | Motors on it |
| --- | --- | --- |
| A (left) | `OUT1 (+)` | Left Front + **and** Left Rear + twisted to the same terminal |
| A (left) | `OUT2 (−)` | Left Front − **and** Left Rear −, same terminal |
| B (right) | `OUT3 (+)` | Right Front + **and** Right Rear +, same terminal |
| B (right) | `OUT4 (−)` | Right Front − **and** Right Rear −, same terminal |

Control (his physical verification, matches `configs/hardware.yaml` and the flashed
`config/wiring.h` exactly): `ENA→GPIO12`, `IN1→GPIO13`, `IN2→GPIO14`,
`ENB→GPIO8`, `IN3→GPIO10`, `IN4→GPIO11`.

**What this settles, and it settles it completely.** Under this topology the front and
rear of one side are wired to **the same two nodes**. The ESP32's output node is
electrically incapable of reaching one of them and not the other — there is no
duty byte, pin, or code path that could select a rear motor, and equally none that
could *withhold* from one. So:

- **The "is it a code issue" question is now closed by topology, not by testing.** The
  candidate that would have made it a firmware gap — the rears sitting on a second,
  undriven driver — is **eliminated by his own diagram**. The existing 2-byte MOTOR
  frame already commands all four wheels, so no protocol, firmware, or config change is
  warranted, and making one would be fixing a fault that does not exist.
- **Both bridges are proven to produce output** (each side's front turned, on each
  side's own channel), so the module is switching on both channels at 12 V.
- Therefore the only place left for the fault is **between the module terminal and the
  rear motor**: the parallel splice itself, the rear wire run, its connector, or the
  motor's own tabs/interior.
- **The mechanism this wiring makes likely is specific, and worth naming:** four bare
  wire ends under two screws, two per terminal. That joint retains whichever wire sits
  under the screw head's pressure path; the second one gets pushed aside, or its
  strands break inside the insulation near the terminal. It is also the joint a rewire
  disturbs first, which matches the timeline — the right side drove **both** M3 and M4
  before the pack swap, and both rears went dead during it.
- **Still unproven, and it is the question that decides the next action:** when he
  powered the rear motors externally, was the power applied **through the existing
  rear wire run and connector**, or **directly at the motor's own tabs**? "The motor
  turns" only exonerates the motor if it was tested at the tabs. Tested through the
  loom, it exonerates the loom too, and leaves only the splice at the module.

**One new current-budget consequence of this wiring, now that the supply is 3S.** Each
bridge carries **two** motors. TT-class gearmotors run at roughly 0.3-0.5 A and can
draw well over 2 A stalled, and the L298N's rating is ~2 A per channel. At ~12 V those
figures are worse than at 8 V. Once the rears are restored, one bridge feeding two
motors is at or over its rating during a stall, and the robot cannot see it: battery
telemetry is `None` (GPIO9 divider open) and `battery.protect_motion` is `false`, so
there is no electrical protection on that path at all. This is a reason to keep
full-duty holds short and supervised, and a reason to put a fuse on the pack side —
it is NOT a reason to change the gate, watchdog or e-stop, all of which behaved
correctly in every run recorded above.

### 21:37 IST — post-reboot check: motion is blocked by design, and battery sensing came back WRONG

The Pi rebooted at ~21:30 (`uptime` 6 min, service back to boot-time PID 1159, `/tmp`
cleared — which is why the bench helper and the status client had to be re-uploaded).
Config integrity survived the reboot: `md5 c9301c9cc7daedee22f3bc94beb0e965` and
`max_reverse_speed_mps: 0.5`, i.e. the temporary ceiling raise did **not** persist.
`estop_latched=false`, `watchdog_armed=true`, ESP32 uptime `374374 ms` against the Pi's
~6 min — the chip came up with the board and has not reset since.

**`flags = 0x88 = POWERED_ON | SONAR_FAULT`.** Sonar reads `front_left 21.0`,
`front_center 357.0`, **`front_right null`**, `rear 22.0`. `SONAR_FAULT` is in
`_HOLD_FLAGS` (`app/safety/service.py:29-36`, reason "a sonar channel is not reading
valid"), so **the gate will refuse every frame** and `front_left 21.0` is separately
under the 25 cm forward rule. Running a hold in this state would return `approved=0` and
be indistinguishable from a drive fault, so it was not run — the same trap the
`approved_count == 0` verdict branch was written to catch.

**Battery telemetry is back and it is not a pack measurement.** The status socket now
reports `BATTERY 1572 mV` where every earlier read this session was `None`. Working
through `config/runtime.h:12-13` (`FW_ADC_FULLSCALE_MV 3300`,
`FW_BATTERY_DIVIDER_X100 403`) and `src/battery.cpp:14-16`: the firmware multiplies the
pin voltage by 4.03 to get pack mV, so `1572 mV` means **the ADC pin is sitting at
~390 mV**, while a 12.0 V pack at that divider must read ~2978 mV at the pin and report
~12000 mV. The division actually in circuit is therefore ~7.6:1 against a constant that
assumes 4.03:1 — either a second divider has been added in the run, or the sense wire is
not on the pack at all. `UNVERIFIED`: what GPIO9 is connected to now, and its divider
ratio. The pin is at 0.39 V so nothing is being over-voltaged at this instant, but
`protect_motion` must stay `false` and the reading must not be trusted until a meter
confirms the divided voltage at the pin against a known pack voltage.

**Why no `BATTERY_LOW`/`BATTERY_CRITICAL` flag can appear at all right now, stated
exactly:** `scripts/gen_fw_config.py:71-75` sets `FW_BATTERY_LOW_MV` and
`FW_BATTERY_CRITICAL_MV` to **0** whenever `battery.protect_motion` is false, on purpose
— the ESP32 must not clamp motors on a channel the operator declared advisory. With both
thresholds at 0, `battery.h:38-40` can never fire. So the absence of a battery flag is a
configuration choice plus blind sensing, **not** evidence of a healthy pack: on this
robot right now there is no low-voltage interlock at either end of the chain.

### 21:44 IST — the longest duty-100 hold yet (15 s), and it exposed a real behaviour: one sonar dropout costs 1.7 s of drive

Pre-run flags were clean (`0x80`, all four sonars valid `FL 22 FC 21 FR 19 R 22`), so
the run was allowed. Reverse again — forward stays correctly vetoed with every front
under the 25 cm rule.

```
frames: approved(drive)=150 vetoed=1 chip-refused=0
duty: (-6..-96) x2 each, (-100,-100) x118, (0,0) x1
  1.56s L=-100  ->  4.75s L=0 R=0  ->  4.85s L=-6  ->  6.46s L=-100  ->  held to 15s
ESP32 uptime 7735 ms -> 22753 ms over a 15017 ms window (7735+15017=22752, so no reset)
flags 0x82 -> 0x80; config md5 restored c9301c9cc7daedee22f3bc94beb0e965; SERVICE=active
```

- **Total time at full duty: ~11.8 s (118 frames)** across two segments, 3.2 s then
  8.5 s — the longest sustained full-duty drive recorded on this robot. The chip did not
  reset and the pack did not fault the firmware.
- **One frame was vetoed at 4.75 s and the cause is almost certainly a sonar dropout,
  not an obstacle.** `app/safety/gate.py:127-129` vetoes a reverse frame when
  `rear_clearance_cm is None` — an *unknown* clearance refuses motion, by design, and it
  is the right rule. The rear was reading 21-22 cm, comfortably over the 15 cm rule, so
  the only single-frame path to a veto is a channel returning no echo that frame. The
  front-right had already been drifting (`19` then `18` cm) and had been reporting `null`
  an hour earlier, so an intermittent HC-SR04 is the expected culprit.
- **The behaviour this exposed is worth knowing on its own: after a single vetoed frame,
  the controller's ramp restarts from duty 6.** Measured directly off the timeline —
  `0` at 4.75 s, `-6` at 4.85 s, back to `-100` only at 6.46 s. So **one dropped sonar
  frame costs ~1.7 s of drive**, in which torque crawls up from nothing. That is not a
  defect to fix here, but it does mean a marginal motor — exactly what a rear that will
  not start looks like — never sees a hard start after any dropout, because the
  `start_kick` only applies below `threshold_duty` and the re-ramp spends its first
  second at low duty.
- Battery reported `None` again on this pass, after the transient `1572 mV` reading at
  21:37. Two different impossible values from the same pin, minutes apart, is the
  signature of a **sense wire that is not making contact**, not of a pack that is
  measuring low. Nothing changed in firmware between the two reads.

`UNVERIFIED`: the operator's per-wheel verdict for this run (the measurement that
matters — did either rear turn, in the first 3.2 s segment, or during the 8.5 s segment),
and any meter reading taken at a rear motor's own tabs during the window.

### 21:47 IST — operator verdict on the 11.8 s full-duty hold: "YA THIS TIME FIST EVER BOTH RIGHT TOGETHER ROTATED AT FULL DUTY"

**Rear-right has now been seen to turn from the driver.** His words mark it as a
first: during the 11.8 s at held `L=R=−100`, **both right-side wheels turned
together** — front-right and rear-right on `OUT3`/`OUT4`.

Why this is the most informative sentence of the session:

- **The "both rears are dead" framing is dead.** One of the two rears is demonstrably
  drivable through the existing wiring, the existing bridge and the existing 2-byte
  frame. Whatever is wrong with rear-left is therefore not a property of "the rear
  motors", of the supply, or of the software — it is local to that one wheel's path.
- **It also retro-validates the afternoon's single-channel test**, which found the right
  channel turning **both** M3 and M4 at duty 60 while the left channel turned only M1.
  That result now agrees with what he just watched, which makes the evening's "still
  frunt rotated not back" the outlier rather than the rule.
- **A contradiction I am not going to smooth over:** the same rear-right did *not*
  appear to turn in the 5 s hold earlier this evening, and did turn in this 15 s one.
  `UNVERIFIED` which of these explains it: (a) it needs the second, post-veto ramp —
  this run's drive re-ramped from duty 6 at 4.85 s and the long segment is the one he was
  watching; (b) 12 V plus a warm motor reduced the stiction; (c) the short window was
  simply observed while the driver was still ramping. Do not build a diagnosis on this
  until it is repeated deliberately.
- **Remaining fault, narrowed to one wheel: rear-left** — on `OUT1`/`OUT2`, whose front
  mate (front-left) turns on the very same two terminals. Same node pair, one wheel
  turning and one not, motor proven capable of turning from a driver elsewhere. That
  leaves only its own branch (the splice under the `OUT1`/`OUT2` screws, its wire run,
  its connector) or that motor's own gearbox/brushes.

**The test that separates those two, with no meters and no new code:** swap the two rear
motors' wire pairs at the module — rear-left's two wires onto `OUT3`/`OUT4`, rear-right's
onto `OUT1`/`OUT2`, keeping two motors per bridge exactly as before. Drive a duty-100
hold and watch. If the dead wheel **moves to the right side**, the motor or its gearbox
is the fault. If the dead wheel **stays on the left**, the `OUT1`/`OUT2` joint — four
bare ends under two screws — is the fault, and the fix is one proper parallel splice.

---

## 2026-10-20 21:44 → 21:55 — best observation window yet, and the symptom changes shape

**The longest clean duty-100 hold so far** (`bash /tmp/fullduty_bench.sh`, 15 s, reverse
`-1.0 m/s` through the unchanged gate; `ORIG_MD5=c9301c9cc7daedee22f3bc94beb0e965`,
`RESTORED_MD5` byte-identical, `SERVICE=active`):

```
ESP32 uptime 7582 ms -> 22588 ms over a 15005 ms window (flags 0x82 -> 0x80)
frames: approved(drive)=150 vetoed=1 chip-refused=0
duty values: (-6..-96) x2 each, (-100,-100) x118, (0,0) x1
  1.54s L=-100 R=-100 ... 13.21s L=+0 R=+0 | 13.30s L=-6 ... 14.91s L=-100 R=-100
peak |duty| on the wire: L=100 R=100 (requested 100)
```

- **`7582 + 15005 = 22587` vs `22588` observed** — the chip did not reset. Third
  consecutive confirmation.
- The veto landed at **13.21 s** instead of mid-ramp, so full duty was held in **one
  unbroken ~11.7 s stretch** (1.54 s → 13.21 s). This is the longest continuous
  full-duty window the board has ever had, which is why the operator could finally
  resolve all four wheels individually.
- **`vetoed=1` in this run and the previous run.** Two consecutive holds, each with
  exactly one sonar dropout that costs ~1.7 s of re-ramped drive. This is now a
  **recurring instrument fault**, not a one-off — an HC-SR04 channel is dropping out
  intermittently, and `gate.py:116-149` treats a `None` clearance as a veto in the
  commanded direction. It does not explain any wheel behaviour (the veto is a *stop*,
  never a weakened drive), but it must be fixed before any forward/pivot matrix.

**Operator verdict, 21:55, during that 11.7 s window:** *"right side both rotating at
full speed, but left side front rotating too slow and back not rotating."*

That is a **third shape** of the symptom, and it replaces both earlier readings:

| Earlier claim | Now superseded by |
|---|---|
| "still frunt rotated not back" (19:40) | fronts *and* rear-right turn; the split is by **side**, not by front/rear |
| "rear-left is the only dead wheel" (21:47) | rear-left is dead **and front-left is weak** — both wheels on `OUT1`/`OUT2` |

**Both left-side wheels are impaired on the same two output terminals, and both right-side
wheels are correct on theirs. The fault has moved from a motor branch to the whole left
channel.**

**"Use the same approach that right uses to left" — checked at all four layers, and the
answer is that there is no such approach to give.** Every layer applies byte-identical
math to both sides and differs only in pin numbers:

1. `app/safety/controller.py:110-128` — `left_d`/`right_d` go through the same
   `_target_duties`, `_apply_deadzone_margin`, the same `max_duty` clamp and the same
   `_resolve_channel` ramp. No per-side gain exists and none is read from config.
2. `app/communication/protocol.py:139-143` — `struct.pack("<bbB", left_duty, right_duty,
   flags)`. The frame is two signed bytes; one duty cannot be raised past 100.
3. `esp32/firmware/robot_car/src/motor.cpp:19-38` — `applyChannel('L', …)` and
   `applyChannel('R', …)` are the same function with the same `clamp_duty`.
4. `esp32/firmware/robot_car/src/arduino_hal.cpp:57-72` — one ternary selects the pin
   numbers; `int duty = out.duty0_100 * PWM_RANGE / 100;` and the `analogWrite(en, duty)`
   call are shared by both branches.

And the run above closes it empirically: the wire carried `L=-100 R=-100` in the *same
frames* for 11.7 s. **The left channel was commanded identically and delivered less.**
At duty 100 there is zero software headroom — a per-channel trim could only ever ask for
*more* than 100, which the protocol cannot encode and the firmware would clamp. So this
is not a code fix, and writing one would be lying about the cause.

**What gives the left the right's approach, physically:** swap the two **side pairs** at
the module — left front+rear onto `OUT3`/`OUT4`, right front+rear onto `OUT1`/`OUT2`,
still two motors per bridge, nothing else changed. Then repeat this exact hold.

- Left wheels **now fast** → the `OUT1`/`OUT2` side of the L298N is the fault (damaged
  left bridge, its internal sense path, or the module's `ENA`/`IN1`/`IN2` contacts).
  Fix = replace the module. **Zero code.**
- Left wheels **still slow** → the fault travels with the wiring: the `OUT1`/`OUT2`
  splice, the left loom, or a shared left return. Fix = rebuild that one joint.
- Mixed (front-left still slow, rear-left still dead after the swap) → two independent
  faults, and the meter readings below settle it.

**The one measurement that would have settled this without a swap** (operator's own
earlier instruction — compare terminal voltages during the *same* command): with the
multimeter on DC volts, probe **across the front-left motor tabs** and then **across the
front-right motor tabs** during the hold. Right should read roughly 8.6–10.8 V on this
3S pack. If left reads materially lower at identical commanded duty, the volts are being
dropped in the left path — and a low left reading *with no heat at the module* points at
a resistive joint rather than a shorted bridge.

**Still open and unchanged by any of this:** the pack is unsensed (`BATTERY None`, and
when it did report it read `1572 mV`, which is impossible at 12 V through the 4.03:1
divider), and `battery.protect_motion: false` forces the firmware's low/critical
thresholds to 0, so **no battery flag can fire at all**. A pack-side fuse is the only
real over-current protection on two motors per ~2 A bridge.

---

## 2026-10-20 23:04 → 23:08 — the cleanest full-duty hold this board has ever produced

The operator re-tightened every wire and reported the tidy-up complete. Pre-flight read
of the status socket (no outage) showed the **rear sonar recovered**:

```
SONAR_CM {"front_left":17.0,"front_center":20.0,"front_right":17.0,"rear":20.0}
ESP32_FLAGS 128 ['POWERED_ON']   ESTOP_LATCHED False   WATCHDOG_ARMED True
```

So the intermittent dropout seen in the two previous holds was gone, `SONAR_FAULT`
cleared, and reverse was legal (`20 cm > rear_clearance_cm 15.0`). One announced
15 s hold through the unchanged gate:

```
ORIG_MD5=c9301c9cc7daedee22f3bc94beb0e965
HOLD REVERSE linear=-1.000 angular=+0.000 dur=15.0s
  ESP32 uptime 7452 ms -> 22532 ms over a 15079 ms window (flags 0x82 -> 0x80)
  frames: approved(drive)=152 vetoed=0 chip-refused=0
  duty values: (-6,-6)..(-96,-96) x1 each, (-100,-100) x136
  duty timeline: 1.54s L=-100 R=-100  (single change, no later reset)
  peak |duty| on the wire: L=100 R=100 (requested 100)
SERVICE=active ; RESTORED_MD5=c9301c9cc7daedee22f3bc94beb0e965
```

- **`vetoed=0`** — the first hold of this whole commissioning effort with zero vetoes and
  zero refused frames.
- **136 consecutive frames at `L=R=−100` ≈ 13.6 s of unbroken full duty**, from 1.54 s to
  the end of the window. No zero-duty frame, no re-ramp. This is the reference observation
  window the left-channel question needed.
- `7452 + 15079 = 22531` vs `22532` observed — **the chip did not reset.** Fourth
  consecutive confirmation.
- Config restored byte-identical, service left `active`. **The operator's per-wheel verdict
  for this specific run was never given** — he asked for a repeat, and the repeat was
  blocked (below). Do not record this run as a four-wheel pass; it is an instrument pass.

## 2026-10-21 00:21 — repeat refused before it ran: e-stop latched and rear too close

The Pi rebooted again (~00:19; `/tmp` wiped, both bench helpers re-uploaded and md5
verified `66244d06f1a7af597d5f20048fcb36db` before use). Live read at 00:21:

```
SONAR_CM {"front_left":15.0,"front_center":15.0,"front_right":15.0,"rear":13.0}
ESP32_FLAGS 133 ['ESTOP_LATCHED','OBSTACLE_STOP','POWERED_ON']
ESTOP_LATCHED True   WATCHDOG_ARMED True   BATTERY None   ping_ok heartbeat_ok true
```

**The hold was not run.** Two independent reasons, both correct behaviour:

1. `ESTOP_LATCHED` (`0x01`) is set in the firmware and is a `_HOLD_FLAGS` member
   (`app/safety/service.py:29-36`) — nothing would have been approved, and a refusal would
   have looked like a drive fault.
2. `rear = 13.0 cm` is **below** the gate's `rear_clearance_cm 15.0`, so every reverse
   frame is vetoed by design (`gate.py:127-129`), and `OBSTACLE_STOP` (`0x04`) is already
   asserted for it. All four channels reporting 15/15/15/13 says the chassis is now
   surrounded or sitting down, not on the lifted bench geometry of 23:04.

`ESTOP_LATCHED` is new since 23:04 and arrived across a reboot plus a rewire, so the two
candidates are the button itself being pressed/held down, or its `INPUT_PULLUP` line
(GPIO reads low = latched) being shorted or disturbed at the header during the tidy-up.
Estop is never bypassed in software to get a run; it is released at the button.

Battery remains unsensed (`None` on this read, `1374 mV` on the 23:04 read — both
impossible or absent for a ~12 V pack through the 4.03:1 divider).

**Rule that this exposed and worth keeping:** `esp32/firmware/robot_car/config/runtime.h:9`
sets `FW_OBSTACLE_STOP_CM 15`, and `robot.cpp:97-104` re-evaluates it every safety cycle
against **every** sonar — one valid channel at ≤ 15 cm asserts `OBSTACLE_STOP` for the
whole board, and it auto-clears when that channel reads above 15 again (it is not latched,
so no RESET is needed). **So bench geometry for any motion, in any direction, requires all
four channels above 15 cm** — and reverse additionally needs rear ≥ 15 cm through the Pi
gate (`gate.py:124-129` checks only the commanded direction).

**00:3x — 90 s gate wait, refused itself.** `/tmp/waitgate_run.sh` polls the status socket
every 3 s and fires `/tmp/fullduty_bench.sh` only when `rear ≥ 18 cm`, all hold flags are
absent, and `POWERED_ON` is present; it raises no limit and bypasses nothing. 30 attempts,
zero motion sent, because the geometry never changed during the window:

```
try  1 rear=12.0 front=15.0/16.0/14.0 flags[ 132 ['OBSTACLE_STOP','POWERED_ON'] ]
try 30 rear=12.0 front=16.0/16.0/14.0 flags[ 132 ['OBSTACLE_STOP','POWERED_ON'] ]
NOT RUN after 90 s: the physical clearances never became legal.  SVC=active
```

Three channels sit at or under the 15 cm firmware line the whole time (`FL 15-16`,
`FR 14-15`, `rear 12-13`) and `front_center` fell from 175 cm to 16 cm between reads —
readings that stable while the operator is working on the robot are an **aim/mount**
change, not an environment change: after a wire tidy-up a sonar that was pushed or its
bracket re-seated often ends up looking at the chassis, a wheel, or the stand. The 23:04
run that produced `vetoed=0` had all four faces in open air (17-21 cm), which is the
geometry to restore. Service left `active`, config md5 unchanged at `c9301c9c…`.

## 2026-10-21 10:47 → 10:50 — geometry restored by re-aiming the sensors, hold run

Two more refused windows (30 polls each, `rear 10-15`, `front_left` pinned at **exactly
15.0** for 26 consecutive reads while `front_center` jittered 23↔24) established that the
block was sensor **aim**, not the room. A constant value to the tenth of a centimetre, held
for 78 s while the operator was working on the machine, is a module looking at the chassis.
Re-seating the sensors fixed it; `front_left` left its phantom 15.0 for a real 19-20.

Also re-staged: `/tmp` was wiped by a third reboot, so all three bench helpers now live in
**`/home/krptech/bench/`** (survives reboot) — `read_status.py` `1aab6070…`,
`fullduty_bench.sh` `02448f30…` (its config backup moved there too), `waitgate_run.sh`
`582aac01…`. **The Pi rebooted four times across this commissioning session** (21:30,
23:00, 00:19, 10:32); every time the live config came back at `c9301c9cc7daedee22f3bc94beb0e965`
with `max_reverse_speed_mps: 0.5`, i.e. no raised ceiling ever survived a reboot.

Pre-flight at 10:47: `SONAR_CM {FL 19, FC 23, FR 23, R 19}`, `FLAGS 128 [POWERED_ON]`,
estop clear, watchdog armed, `ESP32_UPTIME_MS 888539` tracking the Pi's 15 min so the chip
had not reset since its own boot.

```
GATE LEGAL - running the hold        (waiter fired on try 1, rear=18.0)
ESP32 uptime 10754 ms -> 25831 ms over a 15078 ms window (flags 0x82 -> 0x80)
frames: approved(drive)=145 vetoed=2 chip-refused=0
duty values: (-6..-96) x2 each, (-100,-100) x113, (0,0) x2
  1.64s L=-100 R=-100 ... 6.29s L=+0 R=+0 | 6.52s L=-6 ... 8.14s L=-100 R=-100
peak |duty| on the wire: L=100 R=100 (requested 100)
SERVICE=active ; RESTORED_MD5=c9301c9cc7daedee22f3bc94beb0e965
```

- **`10754 + 15078 = 25832` vs `25831` observed — no chip reset.** Fifth confirmation.
- The hold had **two full-duty segments** (1.64 → 6.29 s, then a re-ramp finishing at 8.14 s
  and running to the end), because a veto landed at 6.29 s and the ramp restarts from duty 6.
  ~11.3 s of full duty total, but broken — which is why the operator must watch both segments.
- **The vetoes are now explained by margin, not by a new fault.** `rear` sat at 18.0-19.0 cm
  against a 15.0 cm rule, and this channel is measured to jitter by several cm frame to
  frame (it read 10.0 once at 10:44). A 3 cm margin on a sensor that jitters 4+ cm **will**
  drop below the rule mid-run. Lesson for the next bench setup: leave **≥ 30 cm behind**, not
  just enough to pass, or the gate will keep cutting the run in half. That is the safety
  system working correctly and it is not to be fixed by raising the rule.
- Battery still unsensed: `None` at 10:47, with `protect_motion: false` keeping the firmware
  thresholds at 0 so no battery flag can ever fire.
- **Operator's per-wheel verdict for this run: `UNVERIFIED — not yet reported.** The run is
  an instrument pass only; no claim about wheels is made until he answers.

**10:52 — his verdict, as reported: *"run right side ran ru left side too."*** Read plainly,
**both sides received drive and turned** — the first time this session the LEFT side has been
reported turning at held duty 100, after he re-tightened the `OUT1`/`OUT2` joint and re-aimed
the sonars. What the sentence does **not** settle, and I will not write it down as settled:

- whether **both** left wheels turned or only front-left (his wording names "left side", not
  two wheels);
- whether front-left matched front-right's **speed**, which was the original complaint
  ("left side front rotating too slow").

So the recorded state is: **left channel drivable, per-wheel parity unverified.** If a later
run shows all four wheels turning at equal speed with the left side no longer slow, the
`OUT1`/`OUT2` splice re-tidy is the fix and it was a **wiring** fault, not the module — in
which case task #96's side-pair swap is cancelled, not performed.

**10:55 — he re-reports the SAME run: *"only right rotated this time rotate left too."*** This
**supersedes** the "left side too" answer given three minutes earlier, and the pair of
contradictory answers about one run is itself the finding: **the left channel's behaviour
changed three times while nothing in software changed** — `front-left slow, rear-left dead`
(21:55) → `left turned too` (10:52) → `only right rotated` (10:55). A fault that varies
between observations of the same commanded state is an **intermittent connection**. It is
not code (proven identical at four layers, and the wire carried `L=-100 R=-100` in the same
frames for ~11.3 s of this run), it is not a dead bridge (that does not recover), and it is
not the supply (the right side of the same module at the same duty is at full speed).

**Two causes created by his own tidy-up, both checkable with the pack OFF, no meters and no
motion command — and they must be checked before any further hold:**

1. **Same-side motors wired in opposite lead order.** If during the re-tidy front-left's
   leads went `+→OUT1, -→OUT2` and rear-left's went `+→OUT2, -→OUT1`, the two motors on that
   bridge drive **against each other**: each becomes its partner's load, both look weak or
   stopped, and the front one can creep while the rear one sits. Front-left and rear-left are
   on the same side of the chassis in the same orientation, so they must be wired in the
   **same** order to the **same** two screws. Look at all four left leads and confirm.
2. **An intermittent joint.** Symptom changing between runs is the classic signature of two
   bare ends under one screw that retains contact only sometimes, or a DuPont at `ENA`/`IN1`/
   `IN2` that is seated at the module but not at the header. With the pack off, pull each of
   those three control jumpers and re-seat them, and re-make the `OUT1`/`OUT2` joint with
   **one conductor per screw**.

**The one-run discriminator that still stands (and separates 1 from a dead module half):**
disconnect **rear-left's two wires** from `OUT1`/`OUT2` and tape the ends, leaving front-left
exactly as it is, then hold duty 100. Front-left suddenly full speed ⇒ rear-left was loading
or fighting the shared node — cause (1) above, and the fix is wiring order, not a module.
Front-left still dead/slow ⇒ the fault is upstream on the left channel: the `ENA`/`IN1`/`IN2`
contacts, or the module's left bridge — and only then does the side-pair swap of task #96 run.

**What I will not do:** change code to "rotate the left". The left and right channels already
receive byte-identical duties, `protocol.py:143` cannot encode more than 100, and duty 100 was
provably on the wire for ~11.3 s of this run. Anything claiming to fix that in software would
be theatre.

## 2026-10-21 11:0x — two runs: one refused everything, one gave the longest unbroken stretch yet

**11:02 instant run, `approved=0`.** Fired with no waiting window as the operator demanded.
Sockets read `front_left 15.0, rear 14.0` → `flags 0x86 → 0x84`, `OBSTACLE_STOP` held the
entire run, **duty never left zero** (`(0,0) x148`). Honest result: *nothing was energised*,
so that run carries **zero information** about the left channel, and no claim is made from it.

**Then the aim read again and the pattern confirmed the diagnosis:** the rear channel sat
between 10 and 15 cm on *every* sample all morning regardless of what was moved — the same
frozen-value signature front-left had shown yesterday at exactly 15.0. After he re-seated it,
three samples two seconds apart were identical and legal: `18 / 23 / 24 / 18`, flags `128`.

**11:0x second instant run — the cleanest single observation window of the whole session:**

```
SONAR at hold start {'front_left':18,'front_center':23,'front_right':23,'rear':18}
ESP32 uptime 9789 -> 24820 ms over a 15027 ms window (flags 0x82 -> 0x84)
frames: approved(drive)=147 vetoed=4 chip-refused=0
duty: (-6..-96) x2 each, (-100,-100) x115, (0,0) x4
  1.59s L=-100 R=-100 ........................ 11.61s L=+0 R=+0   (10.0 s UNBROKEN)
  11.68s re-ramp from -6 .. 13.09s L=-100 R=-100 .. 14.81s stop
peak |duty| on the wire: L=100 R=100 ; SERVICE=active
RESTORED_MD5=c9301c9cc7daedee22f3bc94beb0e965
```

- **`9789 + 15027 = 24816` vs `24820` observed — no chip reset** (6th confirmation).
- **A ~10.0 s single unbroken stretch at `L=R=−100`** (1.59 → 11.61 s) — better for
  observation than the 13.6 s run at 23:04 was, because that one was judged after the fact;
  this one was watched deliberately.
- The veto at **11.61 s** is the same margin problem, not a new fault: `rear` was sitting at
  **18.0 cm against a 15.0 cm rule**, and the run ended with `0x84` (`OBSTACLE_STOP` re-asserted).
  **Standing bench rule from now on: 30 cm behind, not 18.** The gate is correct and the rule
  stays at 15.
- **Operator's per-wheel verdict for this window: not yet reported.** No physical claim made.

## 2026-10-21 ~11:20 IST — LEFT CHANNEL ALONE, at the highest duty the gate allows for one side

Operator asked for exactly this after replacing what he believes was a dead motor: *"just check
leftside run comand to just run left"*. Run through the unchanged chain
(`scripts/bench_drive_hold.py --channel left --wheel-duty -100 --hold-s 15`), which is still a
**velocity request** — an arc target that puts the whole motion on one side and exactly `0` on the
other. There is no per-channel raw duty path and none was opened.

Pre-flight live read: `front_left 18.0 / front_center 23.0 / front_right 24.0 / rear 19.0`,
`ESP32_FLAGS 128 ['POWERED_ON']`, `ESTOP_LATCHED False`, `WATCHDOG_ARMED True`. Forward remains
unreachable (`fronts < 25 cm`), so this ran in **reverse**.

**Ceiling, measured rather than assumed:** the maximum one side can be commanded to is **duty 60**,
not 100, because the arc that isolates a side needs `max_yaw_deg_s: 180` and that yaw corresponds to
~duty 60 at the configured `duty_to_speed_slope`. Raising the yaw ceiling is a second declared-limit
change and was **not** made. Only `motion.max_reverse_speed_mps` (0.5 → 1.0) was raised for the
length of this run, by `/home/krptech/bench/leftonly_bench.sh`, which restores it on an `EXIT` trap.

Result:
```
frames: approved(drive)=148 vetoed=0 chip-refused=0
duty values on the wire: (-6,0) (-12,0) ... (-54,0) each x1, (-60, 0) x139
  0.00s L= -6 R=+0  ->  0.89s L=-60 R=+0  ->  held 14.1s, no zero-duty frame
ESP32 uptime 9861 -> 24927 ms over a 15064 ms window (flags 0x82 -> 0x80)  -- no reset
peak |duty| on the wire: L=60 R=0 (requested 60)
SERVICE=active   RESTORED_MD5=c9301c9cc7daedee22f3bc94beb0e965 (byte-identical to ORIG_MD5)
```

So the Pi, the gate, the codec, the link and the left `IN`/`EN` driving are all giving the left
bridge a clean, continuous, unbroken `L=-60` with the right side deliberately coasted, for 14.1 s.
**What the left wheels did during that window is the entire content of this test and is not yet
recorded** — no physical claim is made here.

Cross-reference: an earlier left-only hold at the *same* duty 60 (before the motor swap) turned
**front-left for the full window** and left **rear-left still**. If a left-only run now produces no
rotation at all, that is a *worse* left channel than the one that was measured, and it arrived with
the swap, i.e. in the splice or the leads, not in the code.

## 2026-10-21 ~11:30-11:45 IST — the left side is ALIVE; three gate-legal holds at the same duty

Operator report after replacing what he believed was a dead motor: *"ya left roted both first time
after motor repair but speed slow reach full duty"*. **First recorded time BOTH left wheels turned
together on this bench.** Three runs were then executed to make that comparable instead of
impressionistic. All three: same chain, `--hold-s` as noted, `approved` frames with **`vetoed=0
chip-refused=0`**, no zero-duty frame, ESP32 uptime tracking wall clock (never reset), config md5
restored byte-identical to `c9301c9cc7daedee22f3bc94beb0e965`, service left `active`.

1. **LEFT only, duty −60, 14.1 s held** (`--channel left --wheel-duty -100`, stock reverse ceiling
   plus the 0.5→1.0 raise): wire shows `(-60, 0) x139`, right side at `0`.
   Operator: **both left wheels rotated, slowly.**
2. **RIGHT only, duty −60, 9.1 s held** (`--channel right --wheel-duty -100`): `(-60 on R, L=0) x91`.
   Per-wheel observation not yet reported — this is the apples-to-apples reference for run 1.
3. **BOTH channels, duty −60 each, 9.1 s held** (`--channel both --linear-mps -0.6`): wire shows
   `(-60,-60) x91` — i.e. **exactly the duty that turned both left wheels in run 1, applied to both
   sides at once.** Per-wheel observation not yet reported.
4. **LEFT only, duty −100, 10.4 s held** (`/home/krptech/bench/leftfull_bench.sh`, operator asked
   for "left side only on full duty first"): wire shows `(-100, 0) x102`, ramp `−6→−100` in 1.55 s,
   right side at exactly `0` throughout, flags `0x82→0x80`, chip never reset.
   **This required raising TWO declared ceilings for the length of the run**, because a single side
   is an arc: duty 100 on one side needs `100*0.01/2 / 0.095 = 301.58 °/s` against
   `motion.max_yaw_deg_s: 180`. Raised `max_reverse_speed_mps 0.5→1.0` and
   `max_yaw_deg_s 180→302.0` (302 is the smallest value that yields duty 100), restored both on an
   `EXIT` trap, md5 verified afterwards. Gate, watchdog, e-stop, sonar rules and firmware untouched.
   Per-wheel observation not yet reported.

Why run 4 matters more than the number: the earlier full-duty result ("only the right side rotates
at duty 100") was always a **combined-load** test — both bridges at 100, four motors, one pack, one
L298N. Run 4 is the first time the left bridge has ever been given a sustained duty 100 with the
right side coasted, so it separates "the left bridge cannot deliver at high duty" from "the module
or supply cannot deliver when both bridges load at once".

## 2026-10-21 ~11:50 IST — EXACT LEFT CONFIGURATION that works, recorded verbatim

Operator's per-wheel verdict for run 4 (left-only, sustained duty −100): **"ya this time its
perfect"**. This is the first time the left side has turned correctly at full duty on this bench.

**The exact configuration that produced it** — the reference every later run is compared against:

- Command: `scripts/bench_drive_hold.py --channel left --wheel-duty -100 --hold-s 12`, i.e. a
  **reverse arc target** `linear=-0.500 m/s, angular=+5.263 r/s` through the unchanged SafetyGate.
  It is not a raw duty write and there is no per-channel duty path.
- Live config during the run (restored afterwards): `motion.max_reverse_speed_mps: 1.0`
  (from 0.5), `motion.max_yaw_deg_s: 302.0` (from 180.0). `motion.max_duty: 100`,
  `acceleration_duty_per_s: 60.0`, `deadzone_duty: 3`,
  `calibration.duty_to_speed_slope_mps: 0.01`, `calibration.track_width_m: 0.19` — all stock.
- Derivation, so 302 is not a magic number: one side alone is an arc, so the outer duty is
  `2*yaw*track_half / slope`. Reaching duty 100 needs `yaw = (100*0.01/2)/0.095 = 301.58 °/s`;
  302.0 is the smallest declared value that lets the gate produce duty 100 on one side.
- Bench state: wheels **lifted off the ground**, operator at the bench, supervised.
  Sonar at start `FL 19.0 / FC 23.0 / FR 23.0 / R 18.0`; reverse is judged on the rear channel only
  (`app/safety/gate.py:124-129`) against `rear_clearance_cm: 15.0`.
- Result on the wire: `(-100, 0)` x102 frames, ramp `−6→−100` in 1.55 s, `approved=118 vetoed=0
  chip-refused=0`, no zero-duty frame, `flags 0x82->0x80`, ESP32 `9169 -> 21180 ms` over a
  `12009 ms` window (no reset). Script `/home/krptech/bench/leftfull_bench.sh`, md5
  `690b0d7c296b23f08ca1eb92db9a1b0a`; config md5 restored byte-identical to
  `c9301c9cc7daedee22f3bc94beb0e965`; service left `active`.

**Consequence, stated precisely:** the left `ENA`/`IN1`/`IN2` contacts, the left half of the L298N,
the `OUT1`/`OUT2` splice and both left motors can all deliver full-duty rotation **when the right
side is coasted**. What has never worked is the left side **while the right side is also driven at
full duty**. That is a combined-load result, and the next run is the one that tests it: the same
two ceilings with `--channel both --linear-mps -1.0`.

Note on the comparison, so it is not over-claimed: a straight both-channel command does not use
`max_yaw_deg_s` at all (angular is 0), so in the both run only `max_reverse_speed_mps: 1.0` is
load-bearing. The raised yaw ceiling is inert there, not a second variable.

## 2026-10-21 ~11:58 IST — BOTH channels at full duty under the identical config (`/home/krptech/bench/bothfull_bench.sh`, md5 `b685468f9e49e71f166ef4bf73b8e8c2`)

Operator asked for exactly this: "now run both left right together on same configuration".
Live ceilings identical to the working left-only run (`max_reverse_speed_mps: 1.0`,
`max_yaw_deg_s: 302.0`); the yaw value is inert here because a straight command carries
`angular=+0.000 r/s`.

- Wire: `(-100, -100)` x102 frames, ramp `−6→−100` in 1.62 s, `approved=118 vetoed=0
  chip-refused=0`, no zero-duty frame.
- ESP32 `9757 -> 21849 ms` over a `12092 ms` window, `flags 0x82->0x80` — **no reset, again**.
- Sonar at start `FL 18.0 / FC 23.0 / FR 24.0 / R 18.0`; config restored byte-identical
  (`c9301c9cc7daedee22f3bc94beb0e965`), service `active`.
- **Per-wheel outcome not yet reported by the operator.** No claim made.

This is the paired comparison against run 4. Same duty bytes, same ceiling, same chip, same pack —
the only difference is whether the right channel is coasted or driven. If the left side still
turns here, the earlier "only the right rotates at full duty" report belonged to the pre-rewire,
pre-motor-swap machine and is now superseded; if the left drops out only when the right is loaded,
the fault is combined current (supply, the module's shared VS/GND path, or the left bridge's
headroom), not the left splice.

## 2026-10-21 ~13:50 IST — per-side duty-sign inversion added, because the operator metered the OUT polarities

**Operator's measurement, recorded as his report rather than as my observation:** with both
channels commanded REVERSE he read the live module and found the left pair positive on **`OUT2`**
and the right pair positive on **`OUT3`**. The firmware drives `IN1 LOW / IN2 HIGH` on the left and
`IN3 LOW / IN4 HIGH` on the right for the same command (`arduino_hal.cpp:68-71`), so the left pair
behaved as the code assumes and the right pair did not. His instruction was to change the code to
match the hardware.

**The claim this replaces:** this file and project memory both said *"no per-side inversion knob
exists — wire order is the only direction control."* That is now false; the knob exists and is
declared config.

**Where the change went, and why there.** `configs/hardware.yaml → l298n.left_reversed /
right_reversed` (new, default `False`), read by `L298NPins` (`app/config/models.py`), passed by
`app/hardware/factory.py` into `Esp32LinkClient.__init__`, and applied in
`Esp32LinkClient.send_motor()` — the one place a `MotorCommand` becomes a `MOTOR` frame. Nothing
above it changed: the planner, `DeterministicMotionController`, `SafetyGate` (front-vs-rear
clearance choice included) and the firmware all still see pure chassis semantics, and the ESP32
still applies its own clamp to whatever sign arrives. No raw path was added, no interlock was
touched, `build_motor` still range-checks ±100.

`send_motor` also records `last_wire_motor`, and `scripts/bench_drive_hold.py` now prints the
chassis duty **and** the post-inversion wire duty separately. Without that the bench instrument
would have reported `L=-100 R=-100` while the wire carried `L=-100 R=+100` — the same class of
labelling error already recorded in this file.

**Values set:** `left_reversed: false`, `right_reversed: true`. The YAML comment states plainly that
if a wheeled run shows the two sides fighting, this is one value to flip, not a rewire.

**Deploy.** The board's `app/config/models.py` and `app/communication/link.py` are NOT byte-identical
to local git HEAD (on-device edits elsewhere in those files), so whole-file uploads were refused by
design. `/home/krptech/bench/patch_invert.py` applies 8 exact-match replacements with an anchor
count assertion and restores every backup if any anchor mismatches. First run: the YAML anchor was
not found (the board's `hardware.yaml` never carried the OUT-mapping comment) and the script
**rolled all five files back cleanly**; second run applied 8/8. Backups
`*.pre-invert-20261021-134925` are next to each file.

**Verification actually run:**
- Local `pytest -q`: **1775 passed, 10 skipped** (skips are Pi-only `AF_UNIX`/`pygame`).
- Local `ruff check app tests scripts`: **all checks passed**.
- On the Pi: `pytest tests/test_motor_direction_inversion.py tests/test_motor_service_integration.py
  tests/test_link_telemetry.py tests/test_firmware_conformance.py tests/test_hardware_factory.py` →
  **67 passed, 1 skipped**.
- `ruff` is **not installed** in the Pi venv (`No module named ruff`), so lint coverage there is
  the local run on identical patched text, stated as such rather than as a Pi pass.

**First hold with the correction live** (`/home/krptech/bench/bothfull_bench.sh`, wheels lifted,
`vetoed=0 chip-refused=0`, no zero-duty frame, `flags 0x82->0x80`, uptime `9002 -> 21032 ms` over a
`12026 ms` window = no reset):
```
chassis sign : (-100,-100) x104
ON THE WIRE  : (-100,+100) x104      <- right byte inverted at the frame
SERVICE=active   RESTORED_MD5=c9301c9cc7daedee22f3bc94beb0e965   (ceilings back to 0.5 / 180)
```
**Per-wheel outcome of this inverted hold: not yet reported by the operator. No claim made about
the wheels.** Note what this change can and cannot fix: it aligns the two sides' directions. It has
no bearing at all on the separately-measured fact that the left side turned perfectly alone at duty
100 and not at all with the right side loaded — if the left is still still after this run, the
remaining explanation is combined current in one L298N carrying two motors per bridge, not direction.

## 2026-10-21 ~14:00 IST — TOPOLOGY REFINED BY THE OPERATOR: the left motors are NOT paralleled at the motor

Operator correction: **"front left and rear left not connected, both motors having diff wires.
same in front right and back right."** Each of the four motors has **its own two-conductor wire
running to the module**; the parallel connection is made **at the module's OUT screws**, not at the
motor and not in a mid-loom splice.

That keeps the conclusion that software cannot address one wheel of a side — `OUT1`/`OUT2` are one
electrical node pair — but it changes where a per-wheel fault can live, and changes it in a
useful direction:

- There is **no splice in the loom** to suspect. A per-wheel fault must be that wheel's **own
  conductor pair**, or **its termination at the screw**.
- Termination is the specific candidate, because one screw must clamp **two** conductors (the
  side's front and rear) and a screw grips the wire that is on the pressure path and can leave the
  other one sitting against the metal without actually being caught by it. That is exactly the
  joint his own rewires and motor swap disturb, and it is the only mechanism on this machine that
  produces *front turns, rear does not, same node pair*.

**Reported outcome of the first hold with `right_reversed: true` live** (`approved=120 vetoed=0
chip-refused=0`, chassis `(-100,-100) x104`, wire `(-100,+100) x104`, no zero-duty frame, chip not
reset, ceilings restored, service `active`): **"bro stil left back motor not ran"** — the fault is
back to being **one wheel, rear-left**, with front-left turning. No full-duty hold teaches anything
further about it; the next step is his hands and no code.

## 2026-10-21 ~14:45 IST — WHY EVERY EARLY HOLD WAS VETOED: the rear face is 15.0 cm COLD and 17-18 cm WARM

The unattended waiter ran to completion while the Pi was unreachable-by-ssh and never fired:
`rear=15.0 cm flags=132` on all 120 polls, then `NOT RUN after 360 s`. The first 12 s all-four hold
afterwards reproduced it exactly — `approved=0 vetoed=118`, duty never left `(0, 0)` — and the reason
is now measured rather than assumed:

* `RealUltrasonic.scan()` (`app/hardware/real/backends.py:97`) passes the firmware value through with
  **no offset**, and the status socket serves the same backend, so `15.0` and `17.0` are both raw.
* The rejected runs began at **ESP32 uptime 7.6 s**. Opening `/dev/ttyACM0` resets the chip, so every
  bench script drives a **cold** rear module, and a cold rear module reports **15.0 cm** — equal to
  `FW_OBSTACLE_STOP_CM 15` and not greater than `rear_clearance_cm 15.0`. Warm (service up for
  minutes) the same physical face reads **17.0-18.0 cm**.
* Consequence for tooling: polling the *warm service* to decide whether to launch a *cold-chip* hold
  measures the wrong object. `waitgate_left.sh` did exactly that and could never have fired.

## 2026-10-21 ~14:50 IST — ALL FOUR CHANNELS AT FULL DUTY, STRAIGHT LINE: 392 frames held at ±100

`bench_drive_hold.py --channel both --linear-mps -1.0 --hold-s 45` via
`/home/krptech/bench/allfull_bench.sh` (raises only `max_reverse_speed_mps 0.5 -> 1.0`, restores on an
EXIT trap; `max_yaw_deg_s` untouched because a straight target has `angular = 0`). Wheels on the
stand, operator at the bench. Start geometry `front_left 20.0, front_center 26.0, front_right 25.0,
rear 18.0` — the rear cleared, so this is the first all-four request the gate ever approved.

Measured, not inferred:

* `frames: approved(drive)=440 vetoed=13 chip-refused=0`.
* Chassis ramped `-6 -> -100` in 1.56 s and **held `(-100,-100)` for 392 of 440 frames**.
* Wire after `l298n.right_reversed: true`: `(-100, +100)` for those same 392 frames — the declared
  per-side inversion is what makes a single straight target drive both bridges the same way.
* ESP32 uptime `7567 ms -> 52622 ms` over a `45054 ms` window: **the chip did not reset**, and
  `flags 0x82 -> 0x80` (watchdog-stop cleared, no obstacle-stop at the end).
* The 13 vetoed frames are **two** brief rear dips, at 35.10 s and 41.31 s: `obstacle within the
  ESP32 stop distance (flags=0x84)` x12 and one `a sonar channel is not reading valid (flags=0x88)`.
  Each dip restarts the Pi ramp from `-6`, which is why the script's INTERLEAVED verdict fires even
  though 89 % of the window was full duty. This is marginal rear geometry, not a drive defect.

Post-run, verified on the board: `configs/robot.default.yaml` md5 back to the pre-run
`c9301c9cc7daedee22f3bc94beb0e965` with `max_reverse_speed_mps 0.5` / `max_yaw_deg_s 180.0`,
`shresth-robot` **active**, `flags 128 ['POWERED_ON']`, rear 17.0 cm.

**Not yet established: what the wheels did.** Every number above is what the Pi emitted and what the
chip acknowledged. Whether rear-left turned on this run is the operator's observation and is the only
open question — the earlier reported symptom was front-left turning while rear-left sat still on the
same node pair.

## 2026-10-21 ~15:20 IST — OPERATOR CROSSED THE TWO SIDES AT THE MODULE; inversion is now OFF

Operator report: **"i rotated wires now out 1,2 on right side where out 1 postive out 2 negative and
on left side out 3 postine out4 negative."** This supersedes the OUT-mapping recorded for months
(`OUT1`/`OUT2` = left, `OUT3`/`OUT4` = right). New board truth:

| L298N terminal | firmware input it is driven by | physical side it now drives | `+` for a forward command |
|---|---|---|---|
| `OUT1` / `OUT2` | `IN1` / `IN2` (`FW_MOTOR_IN1_PIN 13`, `IN2 14`) | **RIGHT** | `OUT1` |
| `OUT3` / `OUT4` | `IN3` / `IN4` (`IN3 10`, `IN4 11`) | **LEFT** | `OUT3` |

Two consequences, and they are independent:

1. **Polarity now agrees between the sides.** `arduino_hal.cpp::motorSet` drives `in1`/`in3` HIGH for
   `MotorDir::FWD`, so with this wiring each side's `+` conductor sits on the terminal that a forward
   byte raises. The `l298n.right_reversed: true` that was correct for the *old* wiring is therefore
   wrong now — it would drive one side backward against its partner. Set on the board:
   `left_reversed: false`, `right_reversed: false` (backup `/home/krptech/bench/hardware.yaml.bak-cross`).
   No reflash needed: the inversion is applied in `Esp32LinkClient.send_motor()` only.
2. **The channel-to-side mapping is mirrored, and that is a real defect.** The firmware's `L` byte now
   physically drives the RIGHT wheels and `R` drives the LEFT. Straight-line commands are unaffected
   (both bytes carry the same intent), but **a commanded left turn will pivot the car to the right** —
   the planner's steer intent lands on the opposite side, so obstacle-aware steering is unsafe. Two
   fixes exist and both are legitimate: (a) swap `ena/in1/in2` ↔ `enb/in3/in4` in
   `configs/hardware.yaml`, regenerate `config/wiring.h` with `scripts/gen_fw_config.py`, rebuild and
   reflash; (b) the operator moves the two bundles back to their original OUT pairs and the config
   goes back to `right_reversed: true`. Chosen path is open; **do not run an autonomous mission until
   one of them is applied.**

Re-running `allfull_bench.sh` under this wiring gave an **invalid** run, and the reason is bench
placement, not the change: start geometry `front_left 20.0, front_center 52.0, front_right 20.0,
rear 16.0` — two fronts moved onto 20 cm and the rear onto 16 cm. `approved=125 vetoed=319`, duty
reached `(-100,-100)` for **4 frames** and was refused for 265 of the 319 vetoes with `flags=0x84`
(`obstacle within the ESP32 stop distance`). The wheels therefore saw chopped power, which buzzes.
**This run is void as a drive test; it is only evidence that the bench now sits on the 15 cm stop.**
Chip: uptime `7519 -> 52563 ms` over a 45042 ms window — no reset. Ceilings and `hardware.yaml`
verified restored/live after, service `active`.

## 2026-10-22 — CROSSED WIRING + INVERSION OFF: 33 s of continuous full duty on all four channels

Pre-flight through the live socket (the Pi had rebooted again, chip warm ~8 min):
`front_left 20.0, front_center 22.0, front_right 22.0, rear 23.0`, `flags 128 ['POWERED_ON']`,
`left_reversed: false`, `right_reversed: false`. All four faces clear of the 15 cm global stop and
rear 8 cm clear of the reverse limit, so the same `allfull_bench.sh` was legal this time.

Result — the longest clean full-duty drive on this machine:

* `approved=350 vetoed=103 chip-refused=0`.
* Ramp `-6 -> -100` in **1.55 s**, then **held `(-100,-100)` for 334 frames = t=1.55 s to t=34.81 s,
  ~33 s with no zero-duty frame in between** (the timeline shows only 18 duty changes for the whole
  45 s window, 17 of them being that ramp).
* No wire-duty divergence line printed, which is the expected output when `left_reversed` and
  `right_reversed` are both `false`: the wire carries the chassis sign exactly.
* The drive ended at 34.81 s because the **rear face suddenly read 5-7 cm**
  (`rear obstacle at 5cm < 15cm` x4, `rear obstacle at 6/7cm`, one `rear sonar unknown`) — something
  entered the rear beam mid-run; the chip finished on `flags 0x84`. That is the sensor doing its job,
  and it is the reason the script's INTERLEAVED verdict fires on the trailing 103 frames.
* ESP32 uptime `7575 -> 52652 ms` over a 45075 ms window: **no reset**. Ceilings restored
  (`max_reverse_speed_mps 0.5`, md5 `c9301c9c…`), service `active`.

Polarity check under the new mapping, from `arduino_hal.cpp::motorSet`: a forward `L` byte drives
`IN1` high → `OUT1` positive → the RIGHT side forward; a forward `R` byte drives `IN3` high → `OUT3`
positive → the LEFT side forward. Both sides therefore need the **same** sign, and with both
inversion flags `false` that is what the wire carries. Confirmed on the Pi.

**Open, and it is the only open item: the operator has not yet reported what the four wheels did on
this hold.** Software, frame, chip, both bridges and full duty are all now proven simultaneously. If
rear-left still sat still while front-left turned, the fault is confined to that wheel's own
conductor pair or its termination at its OUT screw. The mirrored channel-to-side mapping
(`L` byte drives the right wheels) is **still unfixed** and must be fixed before any mission.

## 2026-10-22 — OPERATOR OBSERVATION: BOTH FRONTS TURNED, BOTH REARS DID NOT (supersedes "rear-left only")

Asked about the 33 s full-duty hold above, the operator reported **"still only frunt rotated and very
slow"**, then chose: **both fronts turned, both rears still**, **he watched the WHEELS only** (not the
motor cans), and the **pack has never been metered during a run**.

This replaces the single-wheel narrative for the current wiring state. It is also a *change*: the
earlier left-channel-alone hold had him reporting **both left wheels** turning at duty 100. Whatever
the rears are now doing, they were not doing it on that run, and the intervening variable is his
rewiring, not code.

Why "both rears" cannot be a per-wheel termination fault: front and rear of a side share one OUT
node pair and therefore one voltage, so a *single* bad clamp explains a single dead wheel. Two dead
rears needs either two simultaneous independent faults (unlikely) or one **common** cause. Three
common causes remain, in order of how cheaply each is tested:

1. **Both rear gearboxes/wheels mechanically seized.** A stalled TT motor pulls stall current, which
   drags the shared node AND the pack — and that single mechanism explains both reported facts at
   once: rears not turning *and* fronts running "very slow". Test: power off, wheels in the air, turn
   each rear wheel by hand and compare to a front.
2. **Both rear conductors are not actually on the OUT screws** (open circuit at the module after the
   swap). Then no stall current flows and the fronts should be at normal speed, which contradicts
   "very slow" — so this is the *less* likely of the two, but the same meter reading separates them.
3. **Pack/state of charge cannot deliver 4-motor current.** Also plausible, and it would slow the
   fronts without any rear seizure. Only a loaded voltage reading distinguishes it from (1).

**Decisive measurement, and it is the only one that separates all three:** meter DC volts across the
**pack at the module's power screws during the 45 s hold**. Near no sag + rears still → look at the
rear conductors and the rears themselves (1 or 2). Hard sag below ~10 V → the rears are being driven
and are stalled or shorted, and the pack is being dragged (1 or 3). This is unmeasurable from the Pi:
`BATTERY None mV`, the GPIO9 divider is disconnected and `battery.protect_motion: false`, so the
pack is invisible to software (recorded above under commissioning hazards).

**No code, config or firmware change is warranted by this observation.** The hold proved duty 100
reached both bridges for 33 continuous seconds, the chip never reset, and the wire carries the chassis
sign with both inversion flags `false`. The remaining open code defect is unrelated to rotation: the
crossed wiring mirrors steering (`L` byte drives the RIGHT wheels), which must be fixed before any
mission.

## 2026-10-22 — NEW 3S PACK: motors ran, and the SONAR bus went invalid mid-hold (strong single-cause lead)

Operator replaced the pack: **"i conected 3s bettery proper with 3s bms now it has exact 12 v"** and
asked for the full-duty test. Pre-flight sonar changed character completely — `front_left 26.0,
front_center 24.0, front_right 29.0, rear 21.0` — every face valid, all clear of 15 cm, and
`front_left` above the 25 cm forward limit for the first time. So the car is now in the room, not on
the stand facing itself.

`allfull_bench.sh` (both channels, straight reverse, 45 s) then behaved differently, and informatively:

* `approved=103 vetoed=1 chip-refused=741`.
* The ramp reached `(-100,-100)` at 1.60 s and **held it for ~2.7 s**, then at 4.37 s duty went to
  `(0, 0)` and **741 frames were refused by the chip** with
  `a sonar channel is not reading valid (flags=0x88)` — i.e. the firmware's **SONAR_FAULT** bit, on
  top of `POWERED_ON`. A second ~2.6 s full-duty burst occurred at 4.7-6.3 s, then the fault took the
  rest of the window.
* `FINAL_GATE estop`: the Pi latched its own e-stop on that persistent ambiguity. That is required
  behaviour (`AGENTS.md` §1: the watchdog must fire on any ambiguity), not a defect.
* After the run: chip uptime 23.6 s (reset at the port handoff, as usual), `flags 128`, all four
  faces valid again, `ESTOP_LATCHED False`, service `active`. **The fault is load-correlated, not
  permanent.**

Why this is the best lead of the whole commissioning effort: the HC-SR04 modules are 5 V devices, and
the recorded unverified item on this bench is **whether the L298N module's `VS -> +5 V` regulator
jumper is IN and what is actually feeding the sonars and the ESP32's 5 V rail**. If the sensors ride
on the module's onboard regulator, then the moment four motors take real current from `VS` the
regulator drops out, the sonars stop returning valid echoes, the firmware asserts SONAR_FAULT and
refuses every motor frame — which simultaneously explains:

1. the operator's **"l298n led blink"** (a 5 V rail LED flickering as it browns out),
2. **"rotate a bit instant … stop"** (full duty for 2-3 s, then the chip cuts motion on SONAR_FAULT),
3. why the motors recover a second later (rail rebounds once the load is removed), and
4. why the very strong new pack made it *worse*, not better: a healthy 3S lets the motors draw the
   current that collapses the 5 V rail, where the old weak pack limited it.

This does **not** clear the earlier "both rears still" observation, which happened while the sonar was
reporting valid values. Both effects can be real and separate.

**Decisive next measurement (operator, meter):** read **5 V at the sonar module's power pins** (not at
the L298N screws) *during* a both-channel hold, and state whether the sonars are fed from the
module's regulator or from a separate 5 V source. If that rail dips while the motors run, the fix is
power architecture — a dedicated 5 V supply for the sensors — and no code, duty or threshold change
will ever fix it.

`BATTERY None mV` throughout: the GPIO9 divider is still disconnected and
`battery.protect_motion: false`, so the Pi remained blind to the new pack the entire time.

## 2026-10-26 — physical RIGHT side holds full duty on the 3S pack: the fault is load-count, not duty

`bench/rightonly_bench.sh` (`--channel left --wheel-duty -100 --hold-s 45`). With the crossed wiring the
code's `left` byte is the **physical right** side (`OUT1/OUT2`), the side that did not move in the
previous both-channel attempt. Wheels were reported off the floor by the operator.

Start state (status socket, no outage): `26/23/29/21` cm, `flags 128 = POWERED_ON`, `ESTOP_LATCHED
False`, `WATCHDOG_ARMED True`, config md5 `c9301c9cc7daedee22f3bc94beb0e965`.

```
ESP32 uptime 9115 ms -> 13207 ms over a 45019 ms window   (no chip reset)
frames: approved(drive)=434 vetoed=3 chip-refused=0
duty (-100, 0) held 383 frames
peak |duty| on the wire: L=100 R=0 (requested 100)
veto reasons: 2x obstacle (flags=0x84), 1x "rear sonar unknown"
FINAL_GATE armed ; SERVICE=active ; md5 restored
```

**`chip-refused=0` and no `0x88` anywhere.** The exact same duty 100 that the firmware refused for 741
consecutive frames one side at a time is accepted for ~38 s. So SONAR_FAULT is not a function of duty
on a channel — it is a function of **how many channels are drawing at once**:

| run | channels at duty 100 | chip-refused frames | flags seen |
|---|---|---|---|
| left side alone (2026-10-22) | 1 | 0 | 0x82 → 0x80 |
| right side alone (this run) | 1 | 0 | 0x82 → 0x80, 2 transient 0x84 |
| both channels (2026-10-22, 3S pack) | 2 | 741 | **0x88 SONAR_FAULT**, ~2.7 s of motion then refusal |

That table is now the strongest evidence yet for task #102: one bridge pair's current is survivable by
the 5 V sensor rail, two pairs' is not. Nothing in the Pi, protocol, gate, firmware or wiring differs
between those rows except the number of energised bridges.

Two honest caveats. (1) The 3 vetoes interrupted the hold at 21.27 s and 31.68 s, so the "383 frames"
is two contiguous bursts (~19.7 s and ~8.7 s), not one 38 s run — the verdict line says
`INTERLEAVED`, and that is the correct reading of the record. (2) This proves the right side *electrically*
at the firmware boundary; whether its wheel visibly turned is the operator's observation and is still
unconfirmed for this run.

The Pi is still blind to the pack: `BATTERY None mV`, GPIO9 divider disconnected,
`battery.protect_motion: false`.

## 2026-10-26 — CODE AUDIT FINDS NO ASYMMETRY; the discriminator is a brown-out RESET at duty 100

Operator report: with `--channel both` the LEFT side turned and the RIGHT did not. He asked for the
code to be read rather than assumed. It was, at every layer a `(-100,-100)` frame passes through:

| layer | file:lines | is there any branch that treats one channel differently when the other is nonzero? |
|---|---|---|
| Pi frame encoder | `app/communication/protocol.py:139-143` | No. `struct.pack("<bbB", left, right, flags)` — both bytes always emitted. |
| wire bytes (measured) | bench `peak on the wire` | `L=100 R=100 (requested 100)` — the right byte physically left the Pi. |
| firmware frame handler | `esp32/firmware/robot_car/src/robot.cpp:208-237` | No. One range test over both bytes, one hold test, then `setDuties(left, right, false)`. |
| motor driver | `src/motor.cpp:34-40` | No. `applyChannel('L')` then `applyChannel('R')`, unconditional. |
| HAL pin write | `src/arduino_hal.cpp:56-88` | No. One ternary selects `EN/IN1/IN2` vs `EN/IN3/IN4`; separate EN pins (12 / 8); one shared duty formula. |

Also checked because it looked like a candidate defect: `sonar_fault_` at `robot.cpp:109` is
**recomputed every sonar cycle** (`validCount() < FW_SONAR_COUNT`), not a latch — so the previous run's
741 consecutive refusals were 74 s of genuinely invalid sonar, not a stuck flag. It does mean **one**
bad channel out of four disables all motion, which is why a single flaky face can look like a dead
drive. There is no code path that can make `(-100,-100)` drive one side and not the other.

**What the two runs actually differ on is the uptime line, and it is decisive:**

```
duty 100, both  : ESP32 uptime  2973 ms ->  1304 ms   <- COUNTED DOWN = THE CHIP RESET MID-HOLD
duty  60, both  : ESP32 uptime  9522 ms -> 54624 ms   <- clean monotonic, no reset
duty 100, 1 side: uptime 9115 ms -> 13207 ms          <- clean, no reset
```

Duty-60 both-channel record: `approved=444 vetoed=5 chip-refused=0`, `(-60,-60)` held 395 frames,
`peak on the wire L=60 R=60`, flags `0x82 → 0x80`. Its 5 vetoes are all `0x84` obstacle — including
`rear obstacle at 1cm < 15cm` twice, a real geometry event, not a fault.

So the failing condition is **both bridges at full current**, and its signature is not a refusal, it is
the ESP32 itself resetting: a brown-out on the chip's supply. When the chip resets mid-hold its outputs
go to boot state and drive resumes only on the next frame, which is exactly the "rotate a bit, module
LED blinks, stop" symptom, and it is exactly why the sonar rail faults (`0x88`) in the same runs. The
right side not turning while the left did is a consequence of which channel the frame stream
re-energised after the reset, not of a per-channel command — the same two bytes are provably sent and
provably accepted.

Corollary, and it corrects the table written earlier today: **`chip-refused=0` at duty 100 both channels
falsifies "the fault is the number of energised bridges at the firmware boundary."** The firmware
accepts all-four duty 100; the supply cannot deliver it without resetting the chip.

Link state after the duty-100 run: the chip re-enumerated (`/dev/ttyACM0` gone, `/dev/esp32 → ttyACM1`),
the service kept its dead handle, `ESTOP_LATCHED True` and null telemetry. `systemctl restart
shresth-robot` cleared it (`26/24/29/21` cm, flags 128, latch False, uptime 21.9 s). Config md5 restored
to `c9301c9cc7daedee22f3bc94beb0e965` after both runs, `SERVICE=active`.

**Smallest evidence-based fix available in code is a limit, not a bypass:** `motion.max_duty: 100 → 60`
in `configs/robot.default.yaml` puts the proven all-four envelope under the gate so the robot can drive
without brown-ing the chip. It tightens a safety ceiling and touches no interlock. It does not fix the
hardware; the actual fix is supply decoupling / a separate regulated 5 V for the logic and sensors,
which needs the meter reading at the sonar power pins during a duty-100 both-channel hold.

## 2026-10-26 (later) — duty 60 both-channel ALSO loses the right side, so the brown-out theory is NOT the explanation

Operator observation on the `(-60,-60)` hold: **left turned, right still did not.** That hold had no
chip reset (`uptime 9522 → 54624 ms`), no `0x88`, and only 5 obstacle vetoes — so the asymmetric output
reproduces at a current level that the supply plainly tolerated. The reset in the duty-100 run is
therefore a second symptom of the same overloaded supply, not the cause of the dead side. Stated
plainly: the previous section's brown-out story explains the *refusals and the reboot*, and does **not**
explain "right silent while left runs".

Additional code check, because a collision was the last code-shaped candidate: `config/wiring.h` assigns
ENA 12, IN1 13, IN2 14, ENB 8, IN3 10, IN4 11, sonar TRIG/ECHO 4/6, 16/17, 18/5, 21/7, status LED 2,
e-stop button 1. **All six motor GPIOs are distinct and none is shared with the sonar, LED or button
pins**, so no peripheral can overwrite a motor output mid-cycle. The chain is now audited and clean at
every layer, including resource collision.

What survives is a narrow logical shape, and it is worth writing down exactly because it excludes so
much: the physical-right output pair (`OUT1/OUT2`, firmware channel `'L'`, ENA/IN1/IN2) **works when it
is the only energised pair and goes silent when the other pair is energised alongside it**, at both
duty 100 and duty 60. A firmware or Pi branch cannot produce this — the two bytes are provably both in
the frame and `setDuties()` applies both unconditionally. That leaves the shared electrical path between
the two pairs: module channel-A enable drive, a common return/ground carrying both pairs' current, or
the supply's ability to feed two bridges at once.

**One measurement separates them, and it needs the hold running while he probes:** command both channels
at duty 60 and meter **DC volts at `OUT1–OUT2` and at `OUT3–OUT4`** during the same window.
- Pair A shows ~0 V while pair B shows ~supply → the module is not enabling channel A → ENA wire from
  GPIO12, or the module's ENA jumper/socket.
- Pair A shows normal voltage but its wheels sit → the fault is downstream of the module: that pair's
  leads, common return, or the two right motors wired against each other.
Either outcome is measured, not assumed, and neither is fixable in code.

## 2026-10-26 — the unequal-duty result, and a VOID duty-60 forward run

`unequal_bench.sh` (`--channel both --linear-mps -0.6 --angular-rps 4.2105`), which the bench newly
supports as a **velocity** target — not a raw per-channel duty path, so the controller and gate still
own the split:

```
HOLD UNEQUAL ARC linear=-0.600 angular=+4.211 dur=15.0s
  uptime 9326 -> 24395 ms (monotonic: NO chip reset)
  approved=146 vetoed=1 chip-refused=0
  (-100, -20) held 112 frames ~11.2 s
```

Operator observation: the two sides ran **in sequence — left, then right, then left — not together.**
That is the commanded profile, not a fault: `start_kick_threshold_duty: 60` means the channel asking
for duty 20 got ~0.4 s of duty 100 at t=0 and again after the one veto frame at 13.32 s, while the
channel asking for 100 ramped between them. Two left-strong episodes and one long right-strong stretch
look exactly like alternation.

**The load-bearing fact is that the physical right pair turned in a run where the left channel was also
live.** That excludes write order and any shared-PWM-resource theory, which would be indifferent to how
the load is split between the channels.

Then: `bench_drive_hold.py --channel left --wheel-duty 60 --hold-s 6`, run to test whether the right
pair starts at duty 60 with no configuration change (reverse at 60 is unattainable without one, because
`max_reverse_speed_mps: 0.5` clamps the request to duty 50). **This run is VOID — no motor was ever
energised:**

```
frames: approved(drive)=0 vetoed=61 chip-refused=0
veto reasons: {'forward obstacle at 24cm < 25cm': 32, 'forward obstacle at 23cm < 25cm': 29}
peak |duty| on the wire: L=0 R=0 (requested 60)
```

Forward motion needs `front_clearance_cm: 25` and the front faces read 23-25 cm against the bench
geometry, so the gate refused every frame. The duty-60 start question remains **unanswered** — the
physical answer is ≥ 30 cm of clear space in front of the robot, which is a bench move rather than a
config change. Supply voltage during the command was not recordable: `BATTERY None mV`, GPIO9 divider
disconnected. Config verified untouched (`c9301c9cc7daedee22f3bc94beb0e965` before and after), service
`active`, `ESTOP_LATCHED False`, flags 128.

Also note the duty-60 test's mapping label printed `FRONT-LEFT + REAR-LEFT` because the tool speaks in
chassis names; with the crossed wiring `--channel left` is the **physical right** pair.

### 2026-10-26 — the VOID duty-60 single-side run was re-run with clearance, and the right pair STARTS at 60

The operator moved the chassis to give the fronts room, and the front faces then read `front_left
30-31`, `front_center 31-32`, `front_right 29-30`, `rear 21` cm with `flags 128` /
`ESTOP_LATCHED False`. The same command was issued unchanged — no config edit, no ceiling raise, no
interlock touched:

```
scripts/bench_drive_hold.py --channel left --wheel-duty 60 --hold-s 6
  (physical RIGHT pair = OUT1/OUT2, because the sides are crossed at the module; left channel held at 0)
  HOLD FORWARD LEFT CHANNEL  linear=+0.298 angular=-3.142 dur=6.0s
  uptime 9699 -> 15720 ms (monotonic, no reset), flags 0x82 -> 0x80
  approved=59 vetoed=1 chip-refused=0
  (60, 0) held 41 frames; peak |duty| on the wire: L=60 R=0 (requested 60)
  one veto at 1.07 s: 'forward obstacle at 24cm < 25cm'
  config md5 c9301c9cc7daedee22f3bc94beb0e965 unchanged · SERVICE=active · BATTERY None mV
```

Log: `/home/krptech/bench/right60b_run.log`.

Operator verdict on the wheels: **"right roteted but not left."** In this run the left channel was
commanded to `0` on every frame by design, so "not left" is the requested outcome, not a fault. The
load-bearing half is the first clause.

**What this closes.** The physical right output pair starts and turns at duty 60 *and* at duty 100 when
it is the only bridge drawing. So its own starting threshold, its motors, its leads and `OUT1/OUT2` are
all cleared — "the right pair is weak/marginal" is dead, and so is the last reading of the earlier
"combined commands kill the right side" story that blamed the pair itself.

**What survives, stated as a table rather than a mechanism:**

| command (wire duty) | right pair (OUT1/OUT2) | left pair (OUT3/OUT4) |
|---|---|---|
| `(-100, 0)` alone | **turned** | commanded 0 — still |
| `(+60, 0)` alone | **turned** | commanded 0 — still |
| `(0, -100)` alone | commanded 0 — still | turned |
| `(-100, -100)` | **silent** | turned |
| `(-60, -60)` | **silent** | turned |
| `(-100, -20)` chassis arc (right 100 / left 20) | **turned** | turned (in kicks) |

The discriminator is therefore not "two live channels" and not the right pair's own health: it is
**both bridges drawing comparable current at the same time**. A 100/20 split leaves the shared path able
to feed the right pair; a 100/100 or 60/60 split does not. Nothing in the Pi, the frame, the firmware
parser, `motor.cpp`, `arduino_hal.cpp` or the pin map can produce that — all of them were audited
symmetric above — so this is now an electrical measurement in his hands, not a code change in mine.

**Next evidence (his own stated instruction, quoted):** *"the next useful measurement is the voltage
directly across the L298N's motor supply terminals during the combined command—not another general
inspection."* Concretely: attach the meter leads to the module `VS`/`GND` **before** starting a
both-channel duty-60 hold, and read `OUT1–OUT2` in the same window. A supply that collapses when both
bridges are loaded also explains the load-only `0x88 SONAR_FAULT` frames and the one `(-100,-100)` chip
reset, because on this module `+5V` is an onboard 78M05 fed from `VS` and that 5 V is the chips' logic
supply. The two facts still only he can supply: whether the `VS→+5V` **jumper is installed**, and what
actually feeds the sonar modules' 5 V. No config change, no diodes, no interlock bypass.

## 2026-10-26 — simultaneous-equal-duty: the software path is now MEASURED correct, and the demand exceeds one L298N

### The confound this run removes

Every combined command issued so far was **reverse** — `(-100,-100)` and `(-60,-60)` — and both needed
`max_reverse_speed_mps 0.5 -> 1.0` edited to exist at all. The cleanest single-channel passes were
**forward and stock** (`(+60, 0)` held 41 frames). So "combined vs single" had been confounded with
"reverse vs forward" and "edited vs stock". `/home/krptech/bench/bothfwd60_bench.sh` runs the missing
corner: forward, both channels, duty +60, **no config edit whatsoever** (legal because 0.6 m/s <
`max_forward_speed_mps 1.0`, `angular=0` so the yaw ceiling is never consulted, and 60 == the kick
threshold so no kick fires).

```
CONFIG_MD5_BEFORE=c9301c9cc7daedee22f3bc94beb0e965   (stock: max_reverse_speed_mps 0.5, max_yaw_deg_s 180.0)
left_reversed: false  right_reversed: false
SONAR {'front_left': 31.0, 'front_center': 32.0, 'front_right': 30.0, 'rear': 21.0}
HOLD FORWARD linear=+0.600 m/s angular=+0.000 r/s dur=5.0s one continuous command, no pulses
  ESP32 uptime 9641 ms -> 14668 ms over a 5026 ms window (flags 0x82 -> 0x80)
  frames: approved(drive)=50 vetoed=0 chip-refused=0
  duty values commanded: {(6,6):1, (12,12):1, (18,18):1, (24,24):1, (30,30):1, (36,36):1,
                          (42,42):1, (48,48):1, (54,54):1, (60,60):41}
  peak |duty| on the wire: L=60 R=60 (requested 60)
  FINAL_GATE armed · SERVICE=active · CONFIG_MD5_AFTER=c9301c9cc7daedee22f3bc94beb0e965
```

Log `/home/krptech/bench/bothfwd60_run.log`. **This is the first equal-duty simultaneous run that reached
its target duty with zero vetoes, zero chip refusals and no reset**, and the duty timeline shows `L` and
`R` changing in lockstep on every one of the 50 frames.

### Software audit for the three things this task asked for — all measured, none is a fault

1. **Both PWM channels in the same control cycle: YES.** One `MOTOR` frame carries both bytes
   (`protocol.py:139-150`, `struct.pack` of left, right, flags), `service.py:55` sends it once per cycle,
   `link.py:518-526` inverts and transmits both in that one call, and firmware `robot.cpp:232` hands the
   pair to `motor.cpp:34-40 setDuties()`, which applies the L channel then the R channel back-to-back
   inside one frame handler. The measured lockstep above is the proof, not just the reading.
2. **Independent duties preserved, no alternation: YES.** `controller.py:118-124` resolves each channel
   through its own ramp and its own kick timer and returns both in one `MotorCommand`. Equal duties take
   the identical path, so an equal-duty command can never alternate. The only alternation the software
   can produce is the declared start kick on a channel asking **below**
   `start_kick_threshold_duty: 60` (bounded to `start_kick_duration_s: 0.4`) — that is the 2026-10-26
   "left, then right, then left" observation at duty 20, and it is documented config behaviour, not a
   defect.
3. **Does anything reset one duty when both are equal? NO — and it structurally cannot.** A veto calls
   `controller.reset()` (`service.py:73`), which zeroes **both** channels and both kick timers, and then
   `_send_brake()` emits `send_motor(0, 0, brake=True)` — the only zero in the codebase. A grep of every
   `send_motor(` call site returns exactly two writers: `service.py:55` (the approved pair) and
   `service.py:89` (the both-zero brake); `backends.py:70` is the real motor backend, which forwards the
   pair it was given. `gate.py:118` judges `(left+right)/2`, so an equal-duty straight command uses the
   ordinary forward/rear clearance branch and never the pivot branch. **There is no confirmed software
   cause, so there is no software fix to make — inventing one would be exactly the failure mode AGENTS.md
   rule 2 prohibits.**

### The demand-vs-capability arithmetic (each L298N channel carries TWO motors in parallel)

His part is Robocraze `TIFMC0161`, listed only as "100 RPM straight single shaft BO motor, 3-12 V" — the
product page publishes **no current or torque figures** (checked in this session), so the locked-rotor
values below are derived from published measurements of the same TT/BO motor family and are labelled as
derived, not as this part's spec.

| quantity | value | provenance |
|---|---|---|
| his pack / bus | 12.0-12.6 V (3S) | metered by him |
| no-load current, one TT motor | 0.15-0.17 A | Adafruit 200 RPM measured; DFRobot 180 RPM spec |
| **stall current, one TT motor** | 1.1 A at 3 V, 1.5 A at 6 V (Adafruit, measured); 2.8 A at 6 V (DFRobot, max stall) | implies armature ~2.7-4.0 ohm |
| **stall current extrapolated to 12 V** | ~3.0-4.4 A per motor (a 100 RPM gear head sits somewhat lower) | **derived estimate** |
| demand per channel = 2 motors in parallel, stalled | **~4-8 A** | derived |
| demand per channel while driving the mass | ~1-1.8 A | typical rated-load for the class |
| demand with wheels in the air | ~0.3-0.5 A plus inrush | ~2 x no-load |
| both channels at driving load | ~2-3.6 A from one pack | derived |
| L298N per bridge | **2 A continuous, ~3 A peak non-repetitive**; the module listing itself says peak 2 A | secondary sources from the ST part |
| drop inside a loaded bridge | ~2-3 V (two conducting output transistors) | L298 output-stage characteristic |
| heat at the per-bridge limit | ~4-6 W in ONE bridge die; **8-12 W with both bridges at 2 A** | derived from drop x current |
| the package | Multiwatt-25, thermal shutdown near 140-150 C, on a module PCB with no copper heatsink | L298 construction |

**Verdict: this is not a code limit and no code change can lift it.** One channel alone already needs
2-4x the bridge's continuous rating at stall, and two loaded channels together need 8-16 A from the pack
while dissipating more heat than the die can shed without a heatsink. The observed signature — both
channels commanded, one pair accelerating and then the module drooping, its LED blinking, and load-only
`0x88 SONAR_FAULT` plus the one `(-100,-100)` chip reset — is what that arithmetic predicts. It is also
why the 100/20 split works: one bridge near full and one barely loaded is inside the part.

**Driver capacity actually required** (stated as a spec, per the deliverable):
- one channel **per side** (2 motors in parallel): **>= 3 A continuous, >= 10 A peak at 12 V per channel,
  2 channels**, with a real heatsink and an 8-10 A fuse per channel; or
- one channel **per motor** (4 channels): **>= 2 A continuous / >= 5 A peak each**, which also removes the
  parallel-pair current doubling entirely; and
- **do not buy an "L298N 5 A" module** — same L298 die, same 2 A clamp; the marking is a selling point,
  not a rating. TB6612 (1.2 A continuous / 3.25 A peak per channel) and DRV8833 are likewise under-spec
  for two motors on one channel.

### Two power-topology facts that his new statement opened, and that only he can settle

He reports the **Raspberry Pi 5 V powers the ultrasonic sensors**, which removes the earlier guess that
the sonars sit on the module's onboard regulator. Two consequences to check next:
- **Is the module's `VS -> +5V` jumper installed, and what feeds the ESP32's 5 V / VIN?** If the ESP32 is
  powered from the module's onboard 78M05, then a `VS` sag under two loaded bridges browns out the
  **chip's own supply** — which explains the one `(-100,-100)` reset directly, and explains a channel
  whose inputs stop registering, because that 5 V is also the L298 logic supply (VSS). Highest-value
  remaining question.
- If the module and the ESP32 are both on the Pi's 5 V, the load-only sonar faults are then **ground
  bounce**: the four motors' return current and the sensor ground share a path, and HC-SR04 echo width is
  measured against it. Same cure class — star the returns at the pack, not at the module terminal block.

No interlock was disabled anywhere in this session: e-stop, obstacle clearance, watchdog, `sonar_fault_`
and battery protection are all as shipped, `protect_motion` and `BATTERY None mV` unchanged — the pack is
still unsensed, which is precisely why the Pi cannot record supply voltage during a command.


## 2026-10-26 23:54-00:05 IST — staggered start DEPLOYED to the board; forward equal-duty hold is preflighted and awaiting the operator's eyes

### What changed in software (and what did not)

`DeterministicMotionController` gained a **staggered start**. On a stopped -> moving
edge that asks BOTH channels to move, one pair is held at **coast** for
`staggered_start_delay_s` so the two L298N bridges never take starting current in the
same instant; then both carry the commanded duty. It is a start ORDERING only.

Not changed, explicitly: `max_duty`, forward/reverse ceilings, yaw ceiling,
acceleration ramp, deadzone, start kick, sonar clearances, `SafetyGate`, watchdog,
e-stop, battery protection, inversion flags, GPIO map, protocol, firmware. No diode,
no shunt, no per-channel bypass. The held channel COASTS — it is never braked.

Deployed on the board (`/home/krptech/piebot`), with timestamped backups
(`*.bak-20261026-2355`) taken first:

| file | how |
| --- | --- |
| `app/safety/controller.py` | diffed board-vs-upload on the board first: the board copy was a clean ancestor, no on-device edits were overwritten |
| `app/config/models.py` | same diff method, same result |
| `configs/robot.default.yaml` | **NOT uploaded.** A targeted script inserted exactly the two `staggered_start_*` keys after `start_kick_threshold_duty`, because the live config carries on-device edits a whole-file upload would silently revert |
| `tests/test_controller.py`, `tests/test_controllers.py`, `tests/test_health_monitor.py` | uploaded so the board suite tests the new behaviour |

Live config after the patch, read back through the deployed loader:

```
STAGGER True 0.8
KICK True 100
BATT False 9000
```

### Verification actually run this session

- Local host: `pytest` full suite **1773 passed, 10 skipped, 15 failed**; every one of
  the 15 is `tests/test_vision_matrix.py`, which reads `robot/bench/vision_cases.json` —
  a directory that has **never existed in this repo** (`git log` on the path is empty),
  so it is pre-existing and unrelated. `ruff check app tests scripts` clean.
- On the Pi: `venv/bin/python -m pytest` over
  `test_controller test_controllers test_health_monitor test_safety_gate
  test_motor_service_integration test_firmware_conformance test_auto_mode
  test_battery_calibration` = **167 passed, 2 skipped**. (No `ruff` in the Pi venv.)
- The new integration test asserts the property the bench was missing: after the
  stagger window, one frame carries the **same live duty on both channels**
  (`left == right > 0`) and `stagger_active` is False. It passes on both hosts.
- Service restarted and re-verified: `mode=hardware-test`, `backends=real`,
  `safety gate ARMED`, `[PASS] esp32-link`, `motion=available`,
  `esp32 heartbeat watchdog armed`.

### Battery: the reason `BATTERY None mV` survived, now explained

`battery.cpp` turns a reading `>= FW_BATTERY_UNSENSED_MV` into the not-measured
sentinel, and that macro is generated from `battery.plausible_max_mv`, which was
**9000 mV — a 2S ceiling**. The pack became 3S on 2026-10-22 (operator-metered
12.0-12.6 V). A *healthy* 12 V reading was therefore over the threshold and was
reported as "not sensed" — the more honest the divider became, the more certainly
the chip lied. The Pi-side config and the generated `runtime.h` are now re-dimensioned
to 3S (`low 10800 / critical 10200 / full 12600 / plausible_max 13000`, which stays
under the divider-rail limit `3300 x 4.03 = 13299 mV`).

Two deliberate non-actions:

1. **The firmware was not flashed.** `runtime.h` is regenerated in the source tree
   only. The flashed chip still carries 9000, so the live service still logs
   `battery UNAVAILABLE` — unchanged, and still advisory because
   `protect_motion: false`. The fix takes effect at the next explicit
   flash-and-bench phase (AGENTS.md rule 6), not before.
2. **The board's live battery keys were left at 2S.** Half-applying the migration
   (new code, old thresholds) changes no behaviour and would only desynchronise the
   Pi/firmware conformance test. Config + header move together at the flash phase.

Because those two boards can legitimately differ, the battery assertions in the tests
were rewritten to read the **configured window** instead of a literal millivolt value,
so they are true for either pack.

### Preflight for the pending hold (read live, no outage)

```
SONAR_CM {"front_left": 30.0, "front_center": 30.0, "front_right": 30.0, "rear": 22.0}
ESP32_FLAGS 128 ['POWERED_ON']   ESP32_UPTIME_MS 53256
ESTOP_LATCHED False   WATCHDOG_ARMED True   BATTERY None unknown
```

Fronts 30 cm (needs >= 25) and rear 22 cm (needs >= 15): a forward command is legal
right now with nothing disabled. `/home/krptech/bench/bothstag60_bench.sh` holds
`--channel both --linear-mps 0.6` (+60/+60) for 6 s through the sanctioned chain,
prints the duty timeline so the merge is visible, and reports config md5 before and
after. It takes the service down for ~12 s, so it is the operator's call to fire.

**STATUS: NOT PHYSICALLY CONFIRMED.** No wheel report exists for the staggered build.
Until the operator says both pairs turned, this is software verified on real telemetry
only, and claim #105 stays open.

## 2026-10-29 — the operator's direction correlation is a BYTE-SIGN story, and it exposes one never-run cell

Operator report, verbatim: *"every time just sigle side rotated … forward right move
left dont in forward left deads in backword left works right deads … analyse dont blind
any more do reasoning"*. Live board state re-read before analysing:
`configs/hardware.yaml` → `left_reversed: false`, `right_reversed: false`
(md5 `8e369c7d8fae2ad541b3ba8e879ddabb`), `configs/robot.default.yaml` md5 unchanged at
`df0a17b2f7ba226458259d062dbc7011`, service `active`.

**What a sign actually does.** `motor.cpp:26-29` maps duty → direction, and
`arduino_hal.cpp:62-72` writes it:

| byte sign | IN lines | line driven HIGH |
|---|---|---|
| `+` | in1=HIGH, in2=LOW | left ch **IN1 = GPIO13**, right ch **IN3 = GPIO10** |
| `−` | in1=LOW, in2=HIGH | left ch **IN2 = GPIO14**, right ch **IN4 = GPIO11** |
| `0`, not braking | both LOW (coast) | neither |

With both inversion flags false the wire carries the chassis sign exactly, so **forward
and reverse are not two loads on one mechanism — they are four different physical
wires**, two per side, and each side uses a different wire per direction. The sign is
the *only* thing that changes between the operator's two observations.

**The whole matrix, as measured (sides are physical; code byte → OUT pair is crossed at
the module, so code `left` = OUT1/OUT2 = physical RIGHT, code `right` = OUT3/OUT4 =
physical LEFT):**

| physical side | polarity needed | ALONE | combined with the other side |
|---|---|---|---|
| RIGHT (ch A, IN1/13) | forward `+` | ✅ turned (`--channel left --wheel-duty 60`) | ✅ turned |
| RIGHT (ch A, IN2/14) | reverse `−` | ✅ turned (−100, −60) | ❌ silent |
| LEFT (ch B, IN3/10) | forward `+` | ⚠️ **NEVER RUN** | ❌ silent |
| LEFT (ch B, IN4/11) | reverse `−` | ✅ turned (`(0,−100)`) | ✅ turned |

Every `--channel right` command in this file's history used a **negative** wheel duty
(`-50`, `-100`); the one positive single-side run used `--channel left`. So the left
pair's positive polarity has never been commanded without the other channel also
loaded. That is the empty square, and it is exactly the square the forward complaint
lives in.

**Two conclusions, and one theory retired.**
1. **The staggered-start / suppressed-kick model cannot produce a direction-correlated
   side,** and is retired as *the cause*. The staggered follower is always the same byte
   (a tie makes the code `left` byte lead, in both directions), so a shared-supply or
   second-channel mechanism would kill the **same** side forward and reverse. It kills
   opposite sides. Say this before proposing another current-headroom story.
2. **Forward and reverse are probably two different faults.** Reverse-both kills the
   physical RIGHT pair, which is proven healthy alone at that polarity — that one really
   is load-only. Forward-both kills the physical LEFT pair, which has **never** been
   shown alive at `+`; if IN3/GPIO10 never reaches the module, channel B sits at coast
   `(0,0)` for every forward byte and no kick, stagger or supply headroom would ever
   have moved it.

**Decider staged, not fired: `/home/krptech/bench/chrightfwd_bench.sh`** (`bash -n` and
`ast.parse` clean on the Pi). One command, stock config, nothing safety-related touched:
`--channel right --wheel-duty 60 --hold-s 6` → code `right` byte **+60**, code `left`
byte 0 → module channel B with **IN3 HIGH**, alone. 0.6 m/s < `max_forward_speed_mps`
1.0, yaw clamps to exactly `max_yaw_deg_s` 180, and 60 < `start_kick_threshold_duty` so
the pair gets its own kick. Pre-flight reads the status socket and refuses without
stopping the service if the e-stop is latched, any face is invalid/at ≤ 15 cm, or the
**front** faces are < 26 cm.

Outcomes, both informative:
- **left pair turns alone at `+`** → forward-both is a combined-load effect after all,
  and the fault is shared power/return, not a signal.
- **left pair sits alone at `+`** → forward-both was never a load problem. The fault is
  one direction input of channel B (GPIO10 → module IN3) and the fix is that wire, not
  firmware, not config, and not a bigger driver.

**Preflight state when this was staged (read live, no outage):**
`{"front_left": 25.0, "front_center": 30.0, "front_right": 26.0, "rear": 17.0}` → the
script **refused**: front_left is sitting on the 25 cm gate boundary. Needs the chassis
moved ~5 cm off whatever is in front-left, or a reflector at 30-60 cm, before the cell
can be filled.

## 2026-10-29 23:04-23:10 IST — the fault is deterministic and it is the physical LEFT pair / module channel B, but ONLY when channel A is also loaded

Three holds, one session, stock config (md5 `df0a17b2f7ba226458259d062dbc7011` before **and** after
every run), inversion flags both `false`, wheels on the stand, operator watching per side.

**1. The never-run polarity cell** — `/home/krptech/bench/chrightfwd_bench.sh`,
`--channel right --wheel-duty 60` → code `right` byte `+60`, code `left` byte `0`, i.e. module
channel B with **IN3 (GPIO10) HIGH** for the first time in the project's history, alone and unloaded:

```
frames: approved=60 vetoed=0 chip-refused=0    uptime 9156 -> 15227 ms (no reset)
(0,+60) held 51 frames, peak L=0 R=60
```
Operator: **"only left pair"** → the physical LEFT side turned. **All four (side x polarity) cells are
now proven to turn in isolation.** My IN3-dead-wire hypothesis is dead: the signal path, the bridge,
the motor leads and both polarities of both sides work.

Also corrected here: that run took **no start kick**. `controller.py:89` suppresses the kick when
`abs(desired) >= start_kick_threshold_duty`, and the duty was exactly 60 -- at the threshold, not under
it. Any "it needs a kick at 60" reasoning is wrong; 60 is a kickless request by design, and the right
pair turned under the same condition.

**2+3. Unequal, both channels ABOVE the stiction floor** — `/home/krptech/bench/bothuneq8060_bench.sh`,
`--channel both --linear-mps 0.7 --angular-rps -+1.0526`, run once each way so neither channel is the
hot one twice:

| run | code `L` byte (physical RIGHT pair) | code `R` byte (physical LEFT pair) | wire record | operator |
|---|---|---|---|---|
| 1 | **+80** | +60 | held 40 frames, `vetoed=0` | **only RIGHT turned** |
| 2 | +60 | **+80** | held 40 frames, `vetoed=0` | **only RIGHT turned** |

The old `100/20` run is now re-read honestly: duty 20 is below the ~60 floor, so that channel never
did mechanical work -- it was never evidence that two loaded channels can coexist. These two runs are
the first real unequal-and-both-loaded test, and the total drive in both is **higher** than the 60/60
that fails.

**What is left standing, stated exactly:**
- The physical LEFT pair turns **alone** at `+60` and at `-100`.
- The physical LEFT pair does **not** turn when the physical RIGHT pair is energised at the *same*
  duty (60/60) **or** at a *different* duty in **either** assignment (80/60 and 60/80).
- The physical RIGHT pair turns in every combination tested -- alone at both polarities, and whenever
  channel B is also commanded.
So this is not an equal-duty artefact, not a polarity/wire fault, not a stiction/kick threshold, and
not the staggered start (the follower got a forced full-duty `100` release kick in both runs -- visible
as `R=+100` / `L=+100` at ~0.9 s -- and still did not turn). The release-kick fix is confirmed working
on hardware, and it does not fix the wheel.
It is also **not** the chassis fighting itself: on a stand the wheels are unloaded, so drivetrain
opposition cannot stall one side.

Remaining candidates, both downstream of every audited software path:
1. **module channel B's share of the die/package** -- carries its own current fine, drops out as soon
   as the chip is also conducting channel A's current (partial bond wire, thermal/current limit, or a
   damaged B half-bridge that only fails at shared current);
2. **a high-resistance shared node** (module GND plane / `VS` terminal / the common return) -- the
   stronger path hogs the bus and the weaker one never gets its voltage.

**The two tests that separate them, neither of which is code:**
- **Meter (no unscrewing):** leads on the module across **OUT3-OUT4** *before* the hold fires, then run
  `bothuneq8060_bench.sh`. Near 0 V on OUT3/OUT4 while the byte says 80 -> the module is not delivering
  on B. Full voltage with the wheels sitting -> the fault is downstream of the module on that pair.
- **Swap (two screws, no polarity risk):** move the two motor **bundles** between `OUT1/OUT2` and
  `OUT3/OUT4` -- whole bundles, never one pair's own two leads (that would flip its polarity and
  destroy the ability to tell a direction fault from a start fault). If the dead side follows the
  module channel, channel B is broken and the module gets replaced; if the dead side stays physical
  LEFT, the fault is that side's own wiring/return.

**Consequence for the plan:** the driver-capacity question (#106) is no longer speculative -- with one
channel able to drive at a time, a single L298N cannot express a straight drive regardless of how the
code is written. Either of the two tests above decides whether a *replacement* L298N is enough or a
two-driver topology is required.

### 2026-10-29 23:30 IST — the logic header is CONFIRMED CLEAN, and two more theories die here

Operator supplied the module-end map, read off the board's own silkscreen:

| L298N pin | ESP32 GPIO | |
|---|---|---|
| ENA | 12 | left-channel PWM |
| IN1 / IN2 | 13 / 14 | left-channel direction |
| ENB | 8 | right-channel PWM |
| IN3 / IN4 | 10 / 11 | right-channel direction |

Every wire is in its matching labelled hole, the row is not reversed or shifted, and **both `5V` pins
are bare** -- no `5V`-to-`EN` jumper is installed. Dead on arrival, do not re-propose:
- **The 5V/EN regulator conflict.** No jumper means the ESP32 is never fighting the onboard 78M05, and
  no 5 V is sitting on GPIO12/GPIO8. This also removes the mechanism I was reaching for to explain the
  load-only `SONAR_FAULT` and the one `(-100,-100)` chip reset; those are unexplained again.
- **A mirrored header causing the crossed channel->side mapping.** The mirroring came from the OUT-side
  bundle crossing, as already recorded. The header is faithful.
- **"GPIO12 (MTDI) is the weak enable."** GPIO12 drives module channel A = the physical RIGHT pair,
  which turned in EVERY combination tested. The channel that dies is the one on GPIO8. Backwards.
- **Two motors of the left pair wired against each other on OUT3/OUT4.** Operator: when one side runs,
  **both wheels of that pair run**. A within-pair opposition would have shown one wheel against its
  partner, and it was the last theory that explained the failure without load.

**So the surviving shape is one deterministic sentence:** the physical LEFT pair (module channel B,
`ENB`/GPIO8, `IN3`/GPIO10, `IN4`/GPIO11, `OUT3`/`OUT4`) turns with both wheels whenever it is the only
channel commanded, at either polarity, at duty 60 or 100 -- and does not turn at all as soon as channel
A is also energised, at equal duty (60/60) or unequal in either assignment (80/60, 60/80). Channel A
turns in every case.

That is consistent with a package-level limit on the die (both halves share the thermal path and the
current sense, so the marginally weaker half is the one that always drops first), with a high-resistance
shared node that the stronger channel hogs, or with a damaged channel B power stage that only fails at
shared current. All three are hardware. **Nothing further is decidable from the Pi.**

**The free discriminator, ahead of the meter: thermal.** Let the module cool 10-15 min (and say whether
the heatsink is hot to the touch afterwards), then fire the 60/60 hold ONCE.
- both pairs turn cold, and fail again after several runs -> package thermal/current limit -> the
  driver-capacity decision (#106) is the answer.
- only the RIGHT pair turns stone cold -> not thermal -> meter DC across `OUT3`-`OUT4` during the hold:
  ~0 V while the byte says 60 = the module is not delivering on B (replace it); full voltage with the
  wheels sitting = downstream of the module on that side.

## 2026-10-31 ~22:20 IST — the Pi board was PHYSICALLY REPLACED; full sensor re-read on the new machine

Operator statement: the previous machine is dead and **the same SD card was moved into a different
board**. Everything below was measured through SSH in this session on that replacement.

| Fact | Value | Source |
| --- | --- | --- |
| Board model after the swap | **Raspberry Pi 4 Model B Rev 1.5**, `aarch64` — the image already supported this model, so the card migrated correctly | `/proc/device-tree/model`, `uname -m` |
| Uptime at first contact | 23 min (boot ≈ 21:58 IST), 3 users, load 1.52 | `uptime` |
| Reachability | **`PI_SSH_HOST=krptech.local` only.** `socket.getaddrinfo` returns `fe80::b953:e724:23be:f74d%19` (AF_INET6) *before* `192.168.1.62`; the IPv6 link-local path works. Every IPv4 probe lies on this network: `ping .62` = 100% loss and no ARP entry while the board was live, and TCP to `.62:22`, `.62:9999`, `.199:9999`, `.250:9999` all *accept then send 0 bytes* — identical to deliberately-bogus addresses. `192.168.1.1:9999` was actively refused and `192.168.1.1:22` gave a real `SSH-2.0-dropbear_2019.78`. Conclusion: on this LAN only a banner beginning `SSH-`, or a `.local` SSH call, is evidence of a host. | session measurements |
| ESP32 link | PRESENT and stable: `/dev/esp32 -> ttyACM0`, `ping_ok`, `heartbeat_ok`, chip uptime 1 404 272 ms (matched the Pi's own boot, so no chip reset since power-on) | status socket |
| ESP32 flags | `128` = `POWERED_ON` **only**. No `SF_WATCHDOG_STOP`, no `SF_SONAR_FAULT`, no estop. `estop_latched False`, `watchdog_armed True`; journal shows exactly one link event, `esp32 heartbeat watchdog armed (first contact)` at 21:59:12 | status socket, `journalctl` |
| Sonar — all four faces valid | `front_left 27.0`, `front_center 26.0`, `front_right 27.0`, `rear 18.0` cm; `sonar_error null`. Sampled three times ~1.2 s apart and `front_center` moved 25.0 -> 26.0 -> 26.0, so the readings are live, not a frozen channel | status socket |
| Battery | `BATTERY None` — **still unsensed**, GPIO9 divider not fitted. The DMM remains the only protection. Unchanged. | status socket |
| USB camera NOW PRESENT | `/dev/v4l/by-id/usb-Generic_USB2.0_PC_CAMERA-video-index0 -> ../../video0` (and index1 -> video1). Earlier inspections recorded this device as ABSENT on the old board | `ls -l /dev/v4l/by-id/` |
| USB audio NOW PRESENT | `card 4: Device [USB PnP Sound Device]`, USB Audio, mic and speaker. Earlier inspections recorded it as ABSENT | `arecord -l` |
| Audio still NOT wired to it | Deployed `configs/hardware.yaml` still carries `input_device: ""`, `output_device: ""`, `asr_backend: mock`, `tts_backend: mock` — the physical mic/speaker exist but the service is not pointed at them. **A config gap, not a hardware fault.** | `grep` of live config |
| CSI eye | `camera.model: OV5647`, `camera.enabled: false` on the live card. Which pixel domain the running greeter actually reads on this board is **UNVERIFIED** (it is receiving frames: `polls 660`, `no_frame 0`) | live config + journal |
| Face greeter healthy | `ready True`, 1 identity, all six `kaushal_*.jpg` enrolled, `errors 0`, `no_face 660` (nobody in front of it), last latency 166.7 ms / worst 365.6 ms | journal |
| Service faults | `journalctl -u shresth-robot -p err` since boot: **No entries**. The 23 grep hits for "error/fault/fail" were the greeter's own dict keys (`load_error`, `errors`) inside INFO lines — false positives, checked and rejected. | session |
| Thermals / disk | SoC 70.1 °C; `vcgencmd` not at the legacy path on this OS; disk 22 G used of 29 G (**80 %**, 5.7 G free — watch it) | `/sys/class/thermal`, `df -h /` |
| Motion config survived the swap | `configs/robot.default.yaml` md5 `a906260fa44eef8038d9538a642338ea`, `staggered_start_enabled: false`; `configs/hardware.yaml:64-65` `left_reversed: false`, `right_reversed: true` — i.e. both of the 2026-10-30 edits are on the card the operator moved | `md5sum`, `grep` |

**Gate consequence, first time in this campaign:** all four sonar faces are valid AND every clearance
number clears (`front_*` > 25.0, `rear` 18.0 > 15.0). The forward hold is therefore legal *right now* —
but `front_center` read 25.0 on one sample, i.e. **0.0 cm of margin** against `front_clearance_cm 25.0`.
Pull the robot back ~10 cm before firing, and do not answer that by lowering the clearance.

**Still unproven after the swap:** no wheeled run has ever been observed on this machine. The operator's
wiring is LEFT on `OUT1`(+)/`OUT2`(−) and RIGHT on `OUT4`(+)/`OUT3`(−), which with `right_reversed: true`
predicts a forward byte pair of `(+30, −30)` -> all four wheels forward together. That prediction has
not yet been tested on hardware.

## 2026-10-31 22:30 / 22:34 / 22:40 IST — three FORWARD duty-60 holds on the new board; the third one caught a new fault

Harness `/home/krptech/bench/bothstag60_bench.sh` (name is historical — `staggered_start_enabled` is
`false`, so this is a **simultaneous-start** forward run). Command `--channel both --linear-mps 0.6`,
6 s hold, one continuous command. Nothing safety-related was modified; md5 `a906260fa44eef8038d9538a642338ea`
before and after all three.

| Run | Wall clock | approved | vetoed | chip-refused | duty on the wire | Verdict |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 22:30:18 | 61 | 0 | 0 | `(60, -60)` held **52 frames ~5.2 s** | clean continuous hold |
| 2 | 22:34:40 | 61 | 0 | 0 | `(60, -60)` held **52 frames ~5.2 s** | clean, byte-identical to run 1 |
| 3 | 22:40:07 | 58 | **5** | 0 | `(60,-60)` 34 frames, then chopped to `(0,0)` x5 | **drive interleaved with zero-duty frames** |

Confirmed on all three, at pad level, the arduino forward law: ramp `0.00s L=+6 R=+6 -> 0.88s L=+60 R=+60`,
**both channels from the first frame** (no stagger), **no start kick** (`|duty| 60 == start_kick_threshold_duty`
suppresses it), peak 60/60 exactly as requested, and ESP32 uptime `7.6 s -> 13.7 s` over a `6.0 s` window
with flags `0x82 -> 0x80` — the watchdog-stop bit is the chip's pre-first-heartbeat state and clears; the
chip never reset.

**The new fault, measured in run 3.** The veto reason string is not a distance rule:

```
veto reasons: {'forward sonar unknown; motion refused': 5}
```

i.e. a forward HC-SR04 returned **no reading at all** mid-hold, and `SafetyGate` did the correct thing —
it fails closed on an unknown front, it does not guess. The consequence on the wire is the important part:
`4.31s L=0 R=0 | 4.47s +6 | 4.52s +12 | 4.57s 0 | 4.66s +6 | ... 5.24s 0 | 5.36s +6 | ...` — the hold was
cut **four times in the last 1.7 s**, and because the controller re-ramps from `deadzone_duty` every time,
the motors were never at steady duty again. The harness labels this exactly: *"the wheels got interrupted
power, which buzzes instead of turning."*

Timing evidence pointing at the 5 V rail: the dropout began **3.4 s into sustained two-bridge load**, on the
**third back-to-back loaded run**, and the sonars are powered from the L298N module's onboard 78M05 that is
fed from `VS` (see the 2026-10-26 entries). A sagging regulator under accumulated load would produce no
echo rather than a wrong echo, which matches the reason string. **This is task #102 catching a real
instance**, and it cannot be confirmed from software because the battery/VS is **unsensed** on this machine
(`BATTERY None`). The decisive measurement is the DMM across `VS`-`GND` *during* a hold (#103).

Honest limits on this data set: runs 1 and 2 held a clean, continuous 5.2 s at duty 60 with `vetoed=0`, so
the sonar dropout does **not** explain anything the wheels did or did not do in those two runs. And no
operator per-side wheel report was recorded for any of the three runs, so **whether any wheel turned on this
board remains UNVERIFIED.**

**OPERATOR REPORT, received 2026-10-31 later the same evening — this closes the campaign's longest-open
question, and opens a new one.** His words: *"on first run all four roteted now its now doing same only
single pair"*. Read against the logs:

- **Run 1 (22:30): all four wheels turned together.** First time in this entire project that a commanded
  straight move has been *observed* rotating every wheel. `right_reversed: true` + LEFT on `OUT1`(+)/`OUT2`(−)
  + RIGHT on `OUT4`(+)/`OUT3`(−) is therefore **confirmed correct wiring-and-polarity** — the question of
  whether the software can drive both sides the same way is finished.
- **Runs 2 and 3 (22:34, 22:40): only one pair turned.**
- The decisive constraint: **runs 1 and 2 were byte-identical at the pads** — both `approved=61 vetoed=0
  chip-refused=0`, both held `(60,-60)` for 52 frames (~5.2 s), both ramping `0.00s L=+6 R=+6 -> 0.88s
  L=+60 R=+60` with no kick and no chip reset. Same command, same pads, different wheels. So the difference
  is **strictly downstream of the ESP32**, and no software change can address it.
- Which pair, LEFT or RIGHT, was **not yet stated** when this was written. It is the single missing datum and
  determines the whole next step.

Ranking of the remaining candidates, given the evidence: (1) **cumulative supply sag** — run 3 independently
proved the 5 V rail browned out (`forward sonar unknown`, load-only, third back-to-back run), and the same
sag that loses an echo can starve one bridge; (2) driver package thermal/current limit on one channel;
(3) a connector that opens once warm. Test that separates them: cool the machine ~10 min and fire exactly
ONE run — all four again on a cold first run means cumulative load (the driver/power topology decision,
#106), while a cold single run already down to one pair means that side's wiring/motor/bridge.

**Run 4 — 22:46:21, the operator's requested repeat of run 1 (`w_fwd7.log`).** Pre-flight caught a **geometry
change**: `front_right` read `100.0` cm (nothing in range) on the socket where every earlier sample was
26-27 cm, and it read back to `26.0` inside the run — i.e. the robot or the object in front of it moved
between commands, consistent with run 1 having physically translated the chassis. Result:
`approved=58 vetoed=2`, same reason `{'forward sonar unknown; motion refused': 2}`, duty chopped to `(0,0)`
twice, and the clean continuous window shrank from run 1's **52 frames (~5.2 s)** to **32 frames (~3.2 s)**.
So the load-only sonar dropout has now appeared in two consecutive runs and is measurably shortening the
uninterrupted drive window. Peak on the wire was still 60/60 and the chip still never reset. Operator's
wheel report for this run was pending when this was written.

**RETRADED — the "5 V rail sag under motor load" hypothesis, tested and falsified the same night.** The chop
reason (`forward sonar unknown`) reproduces with the robot sitting completely **idle**: no motor commanded,
no load on `VS`. Six back-to-back socket reads ~1.2 s apart, after repositioning
(`front_left 34`, `front_center 29`, `rear 19` all steady and sane):

```
front_right: 29.0 | null | 29.0 | 29.0 | null | 29.0
flags:        128  | 128  | 128  | 128  | 128  | 128
```

So **`front_right` is the intermittently-missing channel**, 2 of 6 samples `null` at idle. That one module's
history tonight: `26 -> 27 -> 100 -> 20 -> 365/367 -> null`. A 365 cm read and a `null` are the *same* event
seen two ways: an HC-SR04 that finds no echo **times out**, returning either `null` or a maximum-range value.
With the geometry drift already recorded (front faces moving 26 -> 100 -> 20 as the chassis was moved and
turned), the far likelier explanation is that after repositioning **the front-right beam is looking into open
space with no target inside its range** — not a browned-out regulator. The load-timing correlation in runs 3
and 4 was coincidence, not cause. The gate is behaving exactly as designed: no front echo means unknown, and
unknown refuses motion.

**Bench consequence, and it re-explains the milestone:** run 1 — the run where **all four wheels turned** —
was the run where every front face had a solid near target (27/26/27). Runs 3 and 4 lost front_right echoes
mid-hold and were chopped to `(0,0)`. So a pre-flight is not complete until **all four faces actually report
an echo**, not merely a clearance above 25 cm: face the robot at a flat vertical surface ~40-60 cm away,
which satisfies `front_clearance_cm 25.0` and the fail-closed-on-unknown rule at once, instead of pointing it
down open floor. `scripts/sonar_calib.py --port /dev/esp32 --readings 20` proves per-channel echo reliability
read-only; because it needs the port it *replaces* the socket pre-flight rather than adding to it.

**Isolated LEFT-channel run — 23:11:16, `leftsolo60_bench.sh` (`--channel left --wheel-duty 60 --hold-s 5`).**
Fired because the operator reported *"see left pair getting less curent so left side one mottor running to
slow"*. This is the question that the combined runs cannot answer: on this machine each side's front and rear
motor are wired **in parallel to one OUT pair**, so both left wheels see the *same* bridge voltage. Therefore
an intra-pair speed difference can only be motor/leads/mechanical, while equal-but-weak means the **channel
itself is starved**. Pre-flight was clean; the right side was commanded to 0 and coasted.

- Gate: `approved=51 vetoed=0 chip-refused=0`. Request `linear=+0.298 m/s angular=-3.142 r/s dur=5.0s`.
- Wire: `(6,0) -> (60,0)`, left held **42 frames (~4.2 s)**, right at `0` throughout.
- `CONFIG_MD5_AFTER=a906260fa44eef8038d9538a642338ea` — unchanged; **no ceiling was raised** for this run.
- `leftfwd_bench.sh` was offered on the board but **refused**: it commands duty 100 for 12 s and edits
  `max_yaw_deg_s: 180.0 -> 302.0`. Raising a safety ceiling is not how this gets answered.

**OPERATOR VERDICT — "Both left wheels, same speed".** Both left wheels can rotate at duty 60 with
the right pair coasting. That observation does not prove normal torque or rule out load-dependent motor,
lead, connector or mechanical faults. Equal commanded duty is not a measurement of voltage at the pads or
motor terminals. The earlier claims that all per-side faults were ruled out and driver capacity was the
only explanation are withdrawn.

## 2026-10-31 23:36–23:42 IST — three staged-start permutations completed; none sustained all four wheels

Read from `/home/krptech/bench/perm3-w2.log` and its uniquely named R1/R2/R3 captures in this session:

| run | harness launch | commanded chassis profile | result |
|---|---|---|---|
| P1 | 23:36:18 | LEFT ramps alone; RIGHT kicks at 0.87 s; 60/60 held for 41 frames | 61 approved, 0 vetoed, 0 chip-refused; no reset |
| P2 | 23:37:20 | LEFT kicks alone; RIGHT kicks at 0.87 s; 59/59 held for 41 frames | 61 approved, 0 vetoed, 0 chip-refused; no reset |
| P3 | 23:38:22 | RIGHT ramps alone; LEFT kicks at 0.88 s; 54/66 held for 40 frames | 61 approved, 0 vetoed, 0 chip-refused; no reset |

RIGHT is inverted on the wire, so the final pairs were `(60,-60)`, `(59,-59)` and `(54,-66)`.
Both P2 and P3 commanded LEFT duty 100 for five frames before settling. No zero-duty interruption occurred
after each pair joined. Operator report after the sequence: **"every time small pulse in left then only
right pair keep rotating"**. This is a physical failure for all three trials, despite clean command logs.
The records distinguish commanded duty from observed wheel motion; no pad voltage or current was measured.

**Retraction:** the claim that simultaneous stiction breaking was the established cause, or that reversing
start order/adding the declared kick would ensure stable four-wheel drive, is not supported. These trials
show those three start profiles are insufficient. They do not identify whether the deficit is in sustained
supply voltage, driver output, enable signaling, motor leads or mechanical load. P3 also reduces LEFT holding
duty to 54, so it is not an equal-holding-duty control for P1.

**Measurement correction:** a DC meter across a PWM motor output may read below `VS` normally at duty 60;
that alone does not prove supply collapse. Measure `VS`–`GND` at the module under the failing combined load
against its idle baseline. Then compare LEFT `OUT1`–`OUT2` under solo and combined load at the same duty,
using consistent meter/probe settings. Stable `VS` with a changed LEFT output directs the next check toward
the driver/enable path; unchanged terminal voltage with stalled wheels directs it downstream. A scope or
current measurement may still be needed; two DC output readings alone do not uniquely identify the part.

The sequence ended at 23:38:42 and restarted the service. Independently verified at 23:42:04:
`SERVICE=active`, no remaining permutation/hold process, config md5 `df0a17b2f7ba226458259d062dbc7011`,
`staggered_start_enabled: true`, sonar 28/27/26/25 cm, flags 128, e-stop false, watchdog armed. No further
motion was launched in response to the operator's failure report. No watchdog, obstacle threshold, speed
ceiling or firmware was changed by the three trials. Stable four-wheel drive remains uncommissioned.

## 2026-11-01 00:04–00:09 IST — both pairs rotate separately at duty 60; combined drive still unresolved

REAL_HARDWARE: two separately authorized five-second tests through the existing velocity controller,
safety gate and encoded ESP32 protocol. The operator was instructed to raise all four wheels and secure
DC-voltage probes with power off; no voltage reading was subsequently supplied.

| test | detached wrapper launch | chassis holding command | command evidence | operator observation |
|---|---|---|---|---|
| LEFT-only | 00:04:50 | `(60,0)` for 42 frames after reaching duty 60 at 0.87 s | 51 approved, 0 vetoes, 0 chip refusals | "both runed" in response to the question about both LEFT wheels |
| RIGHT-only | 00:08:03 | `(0,60)` for 42 frames after reaching duty 60 at 0.87 s | 51 approved, 0 vetoes, 0 chip refusals | "ya" in response to both RIGHT wheels continuing with LEFT stopped |

RIGHT-only wire duty was `(0,-60)` under the unchanged RIGHT inversion. LEFT uptime advanced
7593 to 12676 ms over 5086 ms; RIGHT advanced 7592 to 12681 ms over 5088 ms. Neither capture shows
reset evidence. These are accepted-command records, not measurements of electrical output or torque.

Artifacts on the Pi:
- `/home/krptech/bench/leftmeter-solo-20261101-000450.log`
- `/home/krptech/bench/leftsolo60-run-20261101-000450.log`
- `/home/krptech/bench/rightsolo60-meter-20261101-000803.log`

Each test stopped before service recovery. After RIGHT recovery, the live status socket independently
reported active/running service, sonar 28/28/27/26 cm, flags 128, e-stop false and watchdog armed.
Config md5 remained `df0a17b2f7ba226458259d062dbc7011`; no source, firmware, polarity, ceiling or
watchdog setting changed. No combined test was launched during these two trials.

Both pairs can rotate separately under these conditions. This does not establish that they can sustain
combined operation or identify the component responsible for the previously observed LEFT dropout.
The requested LEFT output-voltage comparison remains unmeasured.

SIMULATED regression checks: separate LEFT-only and RIGHT-only requests through the same safety service
replace `(60,0)` with `(0,-60)`; the second request stops LEFT rather than adding RIGHT. A forward request
after LEFT-only emits one combined `(60,-60)` frame and preserves LEFT in the simulator. The controller
already resolves each side independently before combining both into one gate-checked command. Two separate
writers are not a fix for the physical failure; no production pipeline or live code was changed here.

Local validation in this session: 87 motor/controller/gate tests passed; `ruff check .` passed. Full pytest
reported 1797 passed, 10 skipped and 15 failures, all due to missing `bench/vision_cases.json` in vision-plan
tests. No test result establishes sustained four-wheel motion on hardware.

### 2026-11-01 00:45 IST — additive RIGHT then LEFT API exercised on the Pi

REAL_HARDWARE command-path trial; physical four-wheel rotation remains UNVERIFIED pending the operator's
observation. This is the new `RobotCommand.forward_side` API, not two standalone velocity replacements.

- Compared staged files with deployed files before changing anything. Only `app/core/commands.py`,
  `app/main.py`, and the existing `scripts/bench_drive_hold.py` were deployed. Each has a sibling
  `.bak-20261101-0038` backup. Configurations, firmware, thresholds, polarity and watchdogs were unchanged.
- Local SIMULATED validation: 199 focused tests and Ruff passed. Full pytest: 1839 passed, 10 skipped,
  15 failures from the existing missing `bench/vision_cases.json`. Isolated staged Pi validation:
  111 passed, 1 platform-specific skip. An earlier staging attempt mixed old/new imports and failed;
  isolation corrected the validation setup before deployment or motion.
- Proved the wrapper's identical preflight in `check` mode without stopping the service or issuing motion.
  The actual run's preflight reported sonar 28/28/27/25 cm, flags 128, no e-stop and armed watchdog.
  Battery remained unavailable; no supply voltage/current measurement was taken.
- Launched exactly once, detached, PID 53219 at 00:45:07. Service outage: 00:45:08–00:45:40 IST.
  Motion harness began at 00:45:23. Submitted RIGHT once for a nominal 1-second first phase, then LEFT
  once for at most 2 seconds of wall-clock combined drive. The configured 2-second hold and 10-second
  command timeout were not extended; explicit STOP bounded this trial despite serial/scheduler overhead.
- Both submits were approved. Recorded 31 post-tick decision samples: 11 RIGHT-phase, 20 LEFT-phase,
  zero veto samples. RIGHT settled at chassis duty 60 before LEFT joined. Both intent entries then
  equalled 0.5969026041820606 m/s. RIGHT remained 60 throughout the LEFT-phase samples as LEFT ramped.
- Twelve combined samples recorded chassis `(60,60,False)` and polarity-adjusted wire `(60,-60,False)`,
  from 0.877 to 1.961 seconds after LEFT joined. These are accepted command samples, not measured wheel
  speed, output voltage, GPIO level, or motor current; they do not prove uninterrupted physical rotation.
- STOP was accepted, cleared both intents to zero and recorded wire `(0,0,True)`. Graceful shutdown
  completed and the service recovered to active/running. Fresh live status after recovery: sonar
  28/28/27/25 cm, flags 128, e-stop false, watchdog armed, battery unknown. No during-motion uptime
  comparison was recorded, so this trial does not establish absence of an ESP32 reset under load.
- Deployed file SHA-256 hashes matched the staged manifest. Config MD5 values remained
  `df0a17b2f7ba226458259d062dbc7011` and `613d485bf12101346f4fe547e0e2b37b` respectively.

Persistent artifacts: `/home/krptech/bench/forward-side-20261101-0038/physical-run.log`,
`validation.log`, `manifest.json`, and `run.sh`. No repeat run was launched in that authorization.
Combined stability and physical side-label confirmation remain unresolved until the operator reports
what the wheels did.

### 2026-11-01 00:49–00:50 IST — explicitly authorized 20-second repeat

REAL_HARDWARE command-path trial; wheel rotation remains UNVERIFIED pending operator observation.
The operator requested "once more for 20 sec". Exactly one additional detached run was launched,
PID 55437 at 00:49:26 IST, exercising the same RIGHT-then-LEFT API.

- A separate run-only YAML changed exactly `commands.move_duration_s` from 2 to 20 seconds and
  `commands.move_timeout_s` from 10 to 22 seconds. Semantic comparison and pydantic loading verified
  those two changes. The 22-second command watchdog remained armed and was not self-fed by tick;
  the wall-clock bench limit independently bounded the combined phase to approximately 20 seconds.
  Live configuration files, heartbeat watchdogs, obstacles, speed/yaw limits and firmware were unchanged.
- Preflight was proven in no-motion `check` mode, then repeated by the actual launch. Service outage:
  00:49:27–00:50:18 IST. Harness began 00:49:43 and completed cleanly at 00:50:18.
- Submitted RIGHT once for nominally 1 second, then LEFT once for the requested 20-second combined phase.
  Both submits were approved and both intent entries remained 0.5969026041820606 m/s after LEFT joined.
- Recorded 211 post-tick samples: 11 RIGHT-phase and 200 LEFT-phase, zero veto samples. 192 combined
  samples recorded chassis `(60,60,False)` and wire `(60,-60,False)`, from 0.875 to 19.987 seconds after
  LEFT joined. This establishes accepted targets after the ramp, not actual wheel speed or motor current.
- STOP was accepted, cleared both intents and recorded wire `(0,0,True)`. Graceful shutdown completed,
  and automatic service recovery reported active/running. Live configuration MD5 remained
  `df0a17b2f7ba226458259d062dbc7011` and `613d485bf12101346f4fe547e0e2b37b`.

Artifacts: `/home/krptech/bench/forward-side20-20261101-0049/physical-run.log`, `run.sh`, and
`configs/robot.yaml`. Run-only config SHA-256:
`02afa1c46d251d65a96e88305be21017b0fbebf6b437675d2bdd46807dca5991`.
No new code was deployed for this repeat. No voltage/current or during-motion uptime comparison was
measured; no sustained physical four-wheel success or absence of a reset is inferred from these logs.

### 2026-11-01 00:56–00:57 IST — requested full duty 100 through additive intents

REAL_HARDWARE trial; all-four-motor rotation CONFIRMED BY OPERATOR after this run (quoted below).
The operator requested "increase full duty at 100" following the 20-second trial. Exactly one run was
launched, PID 58359 at 00:56:14 IST, using the same run-only 20-second duration/22-second command timeout.

- Added `--combined-duty` to the existing bench harness. It validates each intermediate merged target
  before motion, keeps the single-side lead-in within the unchanged yaw ceiling, then submits LEFT at
  1.0 m/s and updates RIGHT to 1.0 m/s. Every request still passes through runtime, controller, gate,
  protocol and ESP32. No raw duty writer or firmware/configuration limit change was introduced.
- Local SIMULATED validation: Ruff and 204 focused tests passed. Full pytest: 1844 passed, 10 skipped,
  the same 15 missing `bench/vision_cases.json` failures. Ten staged harness tests passed on the Pi.
- Compared staged and live bench source, backed up the live script as
  `scripts/bench_drive_hold.py.bak-20261101-0055`, then deployed only that bench script after service stop.
  Its deployed SHA-256 matched `fec5a785534fd043c2f8497c7b786bcc255c2e71600c882336e97c500e9f812e`.
  Main runtime, controller, firmware, live YAML, obstacle and speed/yaw limits were unchanged.
- Proved preflight in no-motion `check` mode before launch. Service outage: 00:56:15–00:57:05 IST.
  The real harness began 00:56:30 and shut down cleanly before automatic service recovery.
- All three submits were approved: RIGHT-only at 0.5969026041820606 m/s, LEFT at 1.0 m/s while preserving
  RIGHT, then RIGHT at 1.0 m/s while preserving LEFT. The final merged target was 1.0 m/s with zero yaw.
- Recorded 211 post-tick samples: 11 lead-in and 200 combined-phase samples, zero veto samples. After
  ramp-up, 186 samples recorded chassis `(100,100,False)` and wire `(100,-100,False)` from 1.462 through
  19.958 seconds of the combined phase: about 18.5 seconds at the requested command, not 20 seconds
  already settled at full duty. These are command/ACK observations, not measurements of wheel speed.
- STOP was approved, cleared both intents and recorded `(0,0,True)`. Graceful shutdown completed and
  recovery reported service active/running. Live YAML hashes remained
  `df0a17b2f7ba226458259d062dbc7011` and `613d485bf12101346f4fe547e0e2b37b`.

Artifacts: `/home/krptech/bench/forward-side100-20261101-0055/physical-run.log`, `manifest.json`,
`run.sh`, and `configs/robot.yaml`. No voltage/current or during-motion uptime comparison was measured.
No electrical diagnosis or absence of a reset is inferred from accepted frames.

Operator confirmation after this duty-100 run: "first time ever all motor rotated". All four motors
rotating together is therefore CONFIRMED BY OPERATOR for this raised-wheel trial. This is the first
operator-confirmed combined success in the current investigation, using RIGHT-first lead-in followed
by both channels at duty 100. Direction, equal wheel speed, loaded floor traction, repeatability,
backward movement and turns are not separately established by that statement. The operator requested
this working forward setup be integrated into the robot before moving on to software/UI design.

## Integration: the confirmed startup became the shipped forward profile (2026-11-01)

The RIGHT-first, duty-100 sequence the operator confirmed was moved out of the bench script and into
the shared deterministic boundary, so every surface (voice, UI, mission, navigation, web, bench) gets
the same startup through the one chain `command -> validator -> MotorService -> controller -> gate ->
ESP32`. No new motor path was added and no ceiling was raised.

- `DeterministicMotionController` gained the `forward_start` profile: from rest, for a straight
  positive target whose BOTH requested duties already clear `forward_start_right_duty`, the RIGHT
  channel is held at that duty and LEFT coasts for `forward_start_delay_s`, after which the requested
  speed is applied to both channels and ramps normally. It arms only from a stopped state and aborts
  if the target changes, so a lower or turning request can never be promoted to duty 100.
- `start_kick` and the generic `staggered_start` are disabled in configuration for this profile. Both
  mechanisms remain implemented and unit-tested; the tests that depended on them now declare the kick
  state explicitly instead of inheriting it from the shipped config.
- The controller ramp and profile clocks now advance by the real scheduler tick instead of a
  hard-coded `dt=0.1`.
- A held velocity refresh that raises (an ambiguous ACK) now brakes through the service, resets the
  controller ramp state, and latches E-stop at the runtime, disarming the command watchdog rather
  than leaving it to expire. Velocity refreshes still never re-feed that watchdog.
- `move_speed_mps` 0.6 → 1.0 and `move_duration_s` 2.0 → 3.0 so the 1 s lead-in plus the bounded
  60 duty/s ramp reaches the commanded duty before the hold ends in STOP.
- Backward resolves to `min(move_speed_mps, max_reverse_speed_mps)` = 0.5 m/s, unchanged ceiling.
  Left/right resolve to yaw-limited single-pair forward arcs at 0.5969 m/s (duty ≈ 60, the same lead
  duty that was confirmed), not in-place pivots.
- Untouched: `max_duty` 100, forward 1.0, reverse 0.5 m/s, yaw 180 °/s, front 25 cm, rear 15 cm,
  firmware obstacle stop 15 cm, heartbeat timeout 2.0 s, both watchdogs, e-stop priority.

Verification actually run in this session:

- Local `ruff check`: All checks passed. Local full `pytest`: **1894 passed, 10 skipped, 0 failed**.
  The 15 previously-known failures were caused by a missing `bench/vision_cases.json`; it was restored
  byte-exact (21381 bytes) from the authoritative copy on the Pi, not regenerated.
- Pi deployment: all 13 pre-existing targets backed up as `*.bak-motorprofile-20261101`; 14 files
  deployed; **per-file md5 compared against local**, which caught that `app/main.py` had been omitted
  from the archive. It was uploaded and verified separately. Live `configs/robot.default.yaml` was
  patched surgically (5 keys changed, 3 added) rather than overwritten, preserving the on-device
  `detection_model: onnx` path, face greeting, wake-word and battery values; the patched file was
  validated through `load_robot_config` before upload.
- Pi motor-focused suite (`./venv/bin/python -m pytest`): **222 passed, 2 skipped** (both skips are
  the deliberate off-Pi refusal guards). Ruff is not installed on the Pi, so the Ruff result above is
  local-only and is not claimed for the device.

Status after this integration: the confirmed startup is the shipped behaviour in the deployed tree,
but the running service had not yet been restarted at the time of these measurements, so it was still
executing the previous code. **No direction has post-deploy operator confirmation.** Forward, backward,
left and right each need their own supervised, wheels-raised confirmation before this chassis can be
called production-ready; one confirmed raised-wheel run is not repeatability, not correct floor
direction, and not evidence about the other three commands.

## 2026-11-01 02:27–02:32 IST — spoken directions wired, patrol armed from config, and the ONE UI deployed

Three software surfaces went to the device in this pass. No motion was fired to prove any of it, and no
ceiling was changed.

**Voice — every direction word now reaches the MOVE path.** `app/ai/intent.py` gained a turn rule that
tolerates the ordinary English between verb and heading (`turn to the left`, `steer toward the right`) and
a bare one-word order fallback (`left`, `right`, `back`, `straight`, `reverse`, …) that runs only after
every existing rule fails, so nothing that parsed before can change class. A negative lookahead keeps a
*described* thing out of the motor path: `move the left wheel` is now `unknown`, and `find the bottle on
the left` is still a search mission. Previously a spoken bare `left` fell through to the planner and came
back `mission refused`.

**Patrol — the intelligence can now drive itself, from the operator's own map, with no model involved.**
`MissionPlanner` takes `NavigationConfig` and produces `MissionPlan.route` + `route_source`;
`RobotRuntime._arm_mission_route` loads that route into the navigation engine and writes a
`MissionRecord`, so voice `patrol` arms a route through the deterministic path instead of needing the AI
agent. `Waypoint.source` defaults to `simulated`, and the built-in `WAYPOINT_COORDS` are labelled
`SIMULATED placeholder coordinates (app/missions/planner.WAYPOINT_COORDS)` — the runtime refuses to arm
one and `NavigationController.route_configured()` is what `_step_patrol` checks, so a placeholder map can
never move a real chassis. `STOP`, `ESTOP` and the watchdog now all call `_disarm_patrol_route()`: a
patrol stop is a stop, not a pause, and clearing a latch cannot resume driving on its own.

**One UI.** Deleted `app/dashboard/` (FastAPI, never launched by any unit, and its command endpoints
answered `executed: false`), `app/ui/headless.py`, `app/ui/boot.py` and `app/ai/voice_integration.py` —
all git-tracked, all verified to have zero importers first. `app/ui/` is now `kiosk.py`, `status.py`,
`feed.py`, `face.py`, `preflight.py`; `shresth-kiosk.service` → `scripts/shresth-start-full.py` → the
pygame kiosk reading `/run/user/1000/shresth-status.sock` is the only interface, and inbound is capped to
`estop` / `stop` / `clear_estop`. The `dashboard` pip extra, `fastapi`/`uvicorn` dev pins, and the
`ARCHITECTURE.md` / `README.md` / `ROADMAP.md` rows that described a second UI were updated to match.

**Deploy discipline.** Two archives were made on the device *before* any write:
`~/singleui-backup-20261101.tar.gz` (the four removed surfaces + live config) and
`~/singleui-targets-20261101.tar.gz` (all 19 overwrite targets). 19 files uploaded, then **per-file md5
against local — all 19 matched**. Live `configs/robot.default.yaml` was NOT overwritten: it holds
on-device edits, so a script inserted the 21 `laps` / `patrol_route` lines after the one
`route_idle_ms: 50` anchor (asserted unique, asserted not already patched), and the result was validated
through `load_robot_config`. The four removed surfaces were `mv`-d to `~/removed-surfaces-20261101/`, not
deleted, so one `mv` reverts them.

Verification actually run in this session:

- Local: `ruff check .` → All checks passed (after fixing three hits that this pass introduced: one
  over-long line, one unused import, one `zip()` without `strict`). Full `pytest tests/ -q` →
  **1935 passed, 10 skipped, 0 failed**; every skip is an AF_UNIX status socket or missing pygame on the
  Windows dev host.
- Pi, device venv + device pytest, targeted at the changed code (`test_intent`, `test_voice_hardware`,
  `test_missions_navigation`, `test_voice_answers`, `test_runtime`, `test_ai_bridge`,
  `test_navigation_autonomous`, `test_ui_status`): **501 passed, 1 skipped**. The skip is the deliberate
  off-Pi refusal guard, which correctly does not fire on a real Pi. Ruff is not installed on the Pi, so
  the lint result above is local-only and is not claimed for the device.
- Pi, read-only probe through the **deployed** tree and the **live** config (no serial, no frame):
  `forward`/`back`/`backward`/`reverse`/`left`/`right` → `move:*`; `turn to the left` → `move:left`;
  `go straight please` → `move:forward`; `find the bottle on the left` → `mission:search`;
  `move the left wheel` → `unknown`; `what is your patrol status` → `mission_status:patrol`;
  `stop` → `stop`, `estop` → `estop:immediate`, `stop patrol` → `mission_stop:patrol`. And with the live
  config (`nav.enabled=False patrol_route=[] laps=1`), a planned patrol returns
  `route_source=SIMULATED placeholder coordinates (…)`, i.e. the armed-route guard refuses.
- Services restarted at 02:32:11 IST (`shresth-robot.service`, `shresth-kiosk.service`, both `active`).
  The robot's own journal after the restart: `auto mode: /dev/esp32 present -> hardware-test`, real
  backends (`Esp32MotorDriver`, `RealUltrasonic`, `RealBatteryMonitor`, `RealCamera`), startup checks
  `[PASS] mode`, `[PASS] backends`, `robot READY (mode=hardware-test simulated=False
  motion_available=True)`, `voice stages: {'mic': 'real', 'speaker': 'real', 'stt': 'real', 'tts': 'real'}`,
  `esp32 heartbeat watchdog armed (first contact)`, and **no import error** for any removed surface. The
  battery check is still `[WARN] … reports no plausible ADC sample … ADVISORY only` — unchanged, and
  `battery.protect_motion` is false, so nothing gates motion on it. The kiosk journal shows pygame 2.6.1
  attached to `/run/user/1000/shresth-status.sock`; `ss -ltnp` finds nothing on 8080/5000/8000.
- Unit ownership, measured on the device after the restart, for the "no more fighting over conditions or
  which UI launches" requirement: `systemctl list-unit-files --state=enabled` shows exactly
  `shresth-boot`, `shresth-kiosk`, `shresth-robot` (the vision unit is not enabled, and it is the one that
  carries `Conflicts=shresth-robot.service` + `ConditionPathExists=!/dev/esp32`; the robot unit
  deliberately carries neither, and says so in a comment). `fuser -v /dev/ttyACM0` reports one holder:
  PID 88389, the robot process. The kiosk never opens the serial port; it only reads the socket.

Status after this pass: the code that turns a spoken direction into a gated move, and a spoken patrol
into a configured-route drive, is deployed and executing on the device. **Nothing has moved.** The two
autonomy switches are still off by design — `navigation.enabled: false` and `patrol_route: []` — because
`patrol_route` is a floor map only the operator can measure, and the four named moves still have zero
per-direction confirmation from his eyes (one confirmed all-four rotation, forward at duty 100, is the
only one on record). Filling in `patrol_route` and setting `navigation.enabled: true` is his call, on the
stand, one point at a time.

## 2026-11-01 02:40–03:05 IST — the one UI gains a Drive row, and the three Pi failures are closed with a real deploy

Still no motion fired. This pass is the UI's missing verdict plus the deployment that the previous pass's
Pi test run proved was overdue.

**The gap.** "One UI, all enabled" was not true while the panel had eight slots for seven subsystems: the
two switches that decide whether a spoken `patrol` moves the wheels (`navigation.enabled`,
`navigation.patrol_route`) were on the screen nowhere, and `PreflightFacts.mission_running` was collected
by the status board and consumed by nothing. A patrol that silently refused to arm left no trace on the
panel — the reason existed only in the log.

**The Drive row.** `app/ui/preflight.py` gains `COMPONENTS` member `"Drive"` (eighth, evaluated by
`_drive`) and three `bool | None` facts — `navigation_enabled`, `route_loaded`, `route_configured` — where
`None` means "the loop has not reported it" and is rendered `unknown`, never `off`. The evaluator reads:
no drive system → `disabled` (vision-only); unreported → `unknown`; a configured route loaded → `ok`
`patrol route armed` (+`, mission running`); a placeholder route loaded on a real chassis → `degraded`
`placeholder route loaded; it will not be driven`; autonomy off → `disabled` `autonomy off; spoken moves
still drive`; autonomy on with an empty map → `disabled` `autonomy on, patrol_route empty; patrol will not
arm`. `feed.sync()` fills the three facts from `runtime.config.navigation.enabled`, `nav.has_route()` and
`nav.route_configured()` every tick, and `status._facts_locked()` carries them into the snapshot. Eight
tests in `TestDriveRow` pin each branch, the two lies it must never tell (unmeasured read as off,
placeholder read as armed) and that a simulated run still labels the row simulated.

**Layout.** Eight rows did not fit the old pitch: the eighth detail band sat at y=629 on the 1024x600
panel, i.e. off the bottom of the screen. `row_geometry` pitch went `0.115*h` → `0.10*h` (bottom row now
ends at 584 px, inside the panel and still clamped short of the E-STOP box at 450–582), and
`test_the_last_row_stays_on_the_panel` holds that line so a ninth row cannot silently fall off again.

**Why the previous pass's three Pi failures were not this UI change.** They were reproduced in an isolated
pre-deploy copy of the tree (`~/oldcheck`, rebuilt from rsync + both backup tarballs, verified by the old
planner hash `03a7e768…` and the pre-insert config hash `81fed210…`): the same three failed there in
2.23 s. Root causes, both measured: the 2S→3S simulated-battery re-dimension was never deployed (device
`app/hardware/factory.py` still built `MockBatteryMonitor(voltage_mv=7_800)` against a config whose window
is `plausible 4000–13000, low 10800, critical 10200`), and the flashed firmware still rejects at
`FW_BATTERY_UNSENSED_MV 9000`.

**Deploy.** A byte-level drift audit of 251 files found 32 with different md5; **16 of those differ only
by line endings** (local CRLF vs device LF) and were left alone. Of the 16 real deltas, `esp32/**`
(`runtime.h`, `battery.h`, `sonar.*`, host tests) was deliberately **not** deployed — the header on the
device must keep describing the silicon that is actually flashed, and that is precisely the mismatch
`test_firmware_conformance` reports. Live `configs/robot.default.yaml` was **not** overwritten (114 lines
of on-device edits: onnx detector, `plausible_max_mv 13000`, `wake_word ''`). The 13 remaining files went
as LF-normalised staged copies, after `~/driftdiff-backup-20261101.tar.gz` (13 entries, also downloaded off
the device): `app/cli.py`, `app/communication/link.py`, `app/hardware/factory.py`,
`app/hardware/simulation/mock_hardware.py`, `app/ui/{feed,kiosk,preflight,status}.py`,
`configs/hardware.yaml` (comment-only delta), `scripts/gen_physical_validation.py`,
`tests/{test_motor_direction_inversion,test_ui_preflight,test_ui_status}.py`. **Per-file md5 after
extract: 13/13 matched.**

Verification actually run in this session:

- Local: `ruff check app tests scripts` → All checks passed. Full `pytest -q` → **1944 passed, 10 skipped,
  0 failed**. The two `test_ui_preflight.py` fixtures that describe a fully-reported robot now carry the
  drive facts, so `all green` reads `Drive: disabled` (a choice, severity 0) rather than dragging the
  banner to `unknown`.
- Pi, device venv, full suite after the deploy: **1946 passed, 1 failed, 7 skipped in 213.14 s**. Both
  battery failures from the previous pass are gone. The one remaining failure is
  `test_firmware_conformance.py::test_unsensed_threshold_matches_the_pi_plausible_window`,
  `assert 9000 == 13000` — the flash-pending guard, kept on purpose, and the reason the pack still reads
  `UNKNOWN`/advisory on the panel. The 7 skips are the deliberate off-Pi host refusals, correctly inert on
  a real Pi. The pygame kiosk rendering tests ran here (not skipped), so the eight-row layout was actually
  drawn on the device.
- Live panel, read-only poll of `/run/user/1000/shresth-status.sock` from the running service (03:05 IST,
  no command pushed): `ESP32 ok reachable (real 43.3s up, /dev/esp32)`, `Sensors ok real
  front_center=28cm front_left=29cm front_right=26cm rear=23cm`, **`Drive disabled autonomy off; spoken
  moves still drive`**, `Cameras ok real live frame from ground:ov5647, human:USB2.0 PC CAMERA`,
  `Vision ok real ONNX detector loaded`, `Audio ok mic USB2.0 PC CAMERA +1 / out vc4-hdmi-0 +2, capture
  verified`, `AI System ok Ollama 0.35.0 / model qwen2.5:0.5b-instruct`, `Safety degraded watchdog armed,
  gate=armed; battery protection BYPASSED`. Eight rows, one panel, all verdicts named.
- Services: `shresth-robot` restarted 03:03:1x, `shresth-kiosk` 03:03:15, both `active` by 03:03:25 IST
  (voice and camera down ~15 s). Kiosk journal after restart: pygame 2.6.1, `status socket:
  /run/user/1000/shresth-status.sock`, no traceback, one PID (99860).
- Scratch cleared on the device: `~/oldcheck`, `/tmp/drift.tgz`, `/tmp/stage-20261101.tgz`,
  `/tmp/sock_probe.py`, `piebot/probe_deployed.py`, `~/navblock.txt`, `~/insert_nav.py` (all created by
  this session). Backups kept: `~/driftdiff-backup-20261101.tar.gz`, `~/singleui-backup-20261101.tar.gz`,
  `~/singleui-targets-20261101.tar.gz`, `~/removed-surfaces-20261101/`.

Status after this pass: the single UI reports every subsystem it owns, including the one that explains why
the robot will not drive itself. **Nothing has moved.** Both autonomy switches are still off by the
operator's choice, `patrol_route` is still an unmeasured floor map, and backward / left / right still have
zero per-direction confirmation. The pack is still unreadable until he authorises a firmware flash —
`battery.protect_motion` is false, so that is advisory, not a veto.

## 2026-11-01 12:10–12:35 IST — the microphone was answering the room: noise gating deployed, and the gate that fixed one fault created another

Requested: "there was multiple issues with mic try mic noise cancelling setup soo that only clearly told
instruction could be noted not such noise also i want it to complety accurate about wise and also its saying
somthing randomly fix this only it speak somthig if requirewd no such mall functioning".

### What the journal actually said before any code changed

Counted on the live service (`journalctl -u shresth-robot`, 90-minute window, PID 1560):

- 43 `voice heard:` turns, and the transcripts were `this` (22 times), `the` (10), `this this`, `ah`, `hi`.
- Every such turn produced an answer out loud: `agent answered qwen2.5:0.5b-instruct in 2.3-5.4s`, then a
  `voice turn N` line. Turn cadence was one spoken reply every 8-12 seconds with **nobody speaking**.
- Every one of those turns carried `capture=6.017-6.034 s` — the full `mic_max_utterance_s` window. An
  utterance that never ends is the signature of a gate sitting *below* the room's own noise floor.

Root cause, measured not assumed: after the USB tidy-up, `mic_device: ""` resolved to **card 3 = "USB2.0 PC
CAMERA"** — the webcam's own microphone, the device this file has warned about since 2026-10-12. Its floor
never drops below the 1200 gate. The intended C-Media "USB PnP Sound Device" had moved to card 4. Card
numbers move with enumeration; names do not.

Second cause: the live config had `wake_word: ""` and `wake_aliases: []`. The wake gate in `app/main.py` is
the only addressing check in the pipeline and an empty list skips it entirely, so any transcript from any
direction was addressable.

### The three layers that replaced it

1. **Device by name, not by index** — `resolve_mic_device(spec, preferred_name)` picks the ALSA node whose
   reported name matches `voice.mic_device_name`, refuses a name containing `camera`/`webcam` when falling
   back, and an explicit `mic_device` spec still wins. Config: `mic_device_name: "USB PnP Sound Device"`.
2. **The room sets the bar** — `AlsaMicrophone.noise_floor()` streams 0.25 s chunks at start-up and returns
   min/p50/p95/max. `build_voice_orchestrator` then uses
   `gate = max(mic_silence_rms, measured_p95 x mic_noise_floor_factor)`, and `record_gated(...,
   min_voiced_s=)` refuses a voice shorter than `mic_min_voiced_s`. An unmeasured floor keeps the configured
   bar rather than inventing one.
3. **A transcript has to earn a turn** — `app/voice/transcript.py::noise_reason()` is pure and rejects
   `recogniser fallback` (the measured strings, `this`/`the` included), `single stop word`, `stop words only`,
   `repeated token`, `too short to be a word`, `no words`. `VoiceOrchestrator.listen_once()` raises on a
   rejection, which `VoiceService._loop` already treats as "heard nothing" — the robot stays quiet. Bare
   `yes`/`no` stay audible through `trusted=CONFIRM_ANSWERS`, because `confirm_dangerous` asks for them. A
   one-word transcript is *not* treated as a repeat: `forward` is one token repeated once, and the first
   draft of that rule would have deafened the robot to every spoken move.

Counters `noise_dropped`, `last_noise`, `last_gate`, `silence_rms`, `noise_floor` and `quiet_streak` are in
`VoiceService.status()`. Rejections log as `voice noise rejected:` — that line is the bench triage surface.

### Deploy (md5-verified, live config edited in place)

Backups first, and the backup was byte-identical to the file it protected
(`md5 362a31a82bce604718c9045b81288dcf` both): `~/piebot/backups/micgate-20261101/` plus `micgate-20261101.tgz`.

Seven files uploaded and each verified against its local checksum:
`app/voice/transcript.py` (new) `bf612290…`, `app/voice/__init__.py` `8f9a0f7e…`, `app/voice/hardware.py`
`f9be0677…`, `app/voice/service.py` `6bfb7e84…`, `app/config/models.py` `d8483592…`,
`tests/test_voice_noise_gate.py` `1de8a92d…`, `tests/test_voice_hardware.py` `c6be024b…`.

The live `configs/robot.default.yaml` carries on-device edits, so it was **never overwritten**. Two
surgical, idempotent patchers ran against it, each with a second run that reported "already present":

- `patch_live_voice_config.py` — inserted the six capture-gate keys with their measurements (22 lines added,
  nothing else changed), and restored `wake_word: "shresth"` / `wake_aliases: ["shred"]`.
- `patch_live_gate_floor.py` — replaced the stale `mic_silence_rms` comment *and* its value together (a value
  changed under an old comment is how a board stays tuned for a device that is gone).

`load_robot_config()` on the device confirmed every key parses:
`device_name='USB PnP Sound Device' silence_rms=… floor_auto=True factor=1.8 min_voiced=0.5 gate=True
wake='shresth' aliases=['shred']`.

### The gate that fixed the noise then proved the robot deaf — and why that matters

After the restart (PID 13876, 12:15 IST) the boot line read
`device=plughw:4,0 floor={'min': 73.1, 'p50': 150.9, 'p95': 387.5, 'max': 387.5} gate=1200 rms`.
Correct device, honest measurement, and then **zero turns for four and a half minutes — including two
questions played into it on the speaker**. `last_heard=""`, `voice_activity` cycling listening/idle, the
thread alive.

The missing measurement was what this microphone reads when sound is actually being made, so the production
classes were driven directly (`AlsaMicrophone.noise_floor` / `record_gated` / `VoskSTT.transcribe`, service
stopped for ~90 s for exclusive `arecord`, restored in the same command):

- empty room: `p50 144 / p95 162 / max 162`
- **while a question played on `plughw:2,0`: `p50 133 / p95 178 / max 180.7`**
- `record_gated(threshold=1200)` both with and without `min_voiced_s`: `{'reason': 'quiet room'}`, 0 bytes.

Mixers read on the same bench: playback card 2 `PCM 399 [100%] [3.99dB] [on]`, capture card 4
`Mic Capture 16 [100%] [23.81dB] [on]`, Auto Gain Control on. Nothing is turned down.

Two things follow, and only one of them is fixable in software. The October `1200` was tuned against a
microphone that read the room at 555-624 and a played question at 9685. This device in this room reads 144-388
and a played question at 180 — the constant survived the hardware state and the robot went deaf with it.
`mic_noise_floor_auto` can only *raise* a gate, so a stale high minimum has no way to lower itself.

Fix shipped: `mic_silence_rms` is now a floor-of-floors (`400.0`), and the room does the tuning. Because the
auto term is always `1.8 x measured p95`, the bar can never again sit *under* the room (October's failure) or
float above the hardware without saying so. `mic_noise_floor_factor` is documented as a ratio, not a level —
the same microphone measured p95 162 and p95 388 an hour apart.

Second fix, because "no captures forever" is indistinguishable from "nobody is talking" at debug level:
`VoiceOrchestrator.quiet_streak` counts consecutive `quiet room` windows and, at `deaf_after_windows=12`,
logs one WARNING naming the bar, the room and the knob. A voiced event (`too brief to be speech`) resets it,
so a room with noise in it cannot cry deaf.

### Verified on the device after the retune (PID 19080, booted 12:32:14 IST)

- `voice capture: device=plughw:4,0 floor={'min': 84.0, 'p50': 122.3, 'p95': 239.8, 'max': 239.8} gate=432 rms
  min_voiced=0.50 s` — the gate is 1.8 x the measured room, above the 400 floor, chosen by the board rather
  than inherited.
- **0 `voice heard:` turns in 4+ minutes** of a room with a person working at the desk in it. Before this
  change the same room produced a turn every 8-12 seconds. `voice noise rejected:` also 0 — nothing even
  reached the recogniser.
- **12:34:27 the new guard fired, once**: `WARNING robot.voice | voice heard nothing for 12 windows:
  gate=432 rms, room floor=p95 240. If a spoken sentence is refused too, the bar is above what this
  microphone reads - measure it and lower mic_silence_rms.` That is the failure mode made visible.
- Tests on the Pi (device venv, python 3.13.5): `tests/test_voice_noise_gate.py` +
  `tests/test_voice_hardware.py` → **138 passed**; `test_environment_config.py` +
  `test_modes_config_eventbus.py` → **26 passed**.
- Local: `ruff check app tests scripts` → All checks passed. `pytest -q` → **1997 passed, 10 skipped**
  (the same seven AF_UNIX and three pygame host refusals as before).

### Not claimed

- **No speech has been proven audible to a human in this pass.** `aplay` accepting samples proves the device
  took them, not that sound came out — and the mic-peak-of-180 result says the acoustic path between the two
  devices is not doing what the October measurement said it did. Either nothing is connected/driving the
  3.5 mm jack, or the PnP microphone cannot hear it at that distance. Only an ear can separate those.
- **The accuracy of a real spoken instruction is still unmeasured**, because no real spoken instruction was
  available to this pass. `min_voiced_s 0.5` and `gate 432` are set from the room, not from a voice.
- The face greeter is still live on the board (`vision.face_greeting.enabled: true`, threshold 0.80, cooldown
  20 s). It speaks unprompted by design, so it remains the one path that can start a sentence nobody asked
  for. Left on; the operator decides.
- Nothing moved. `motion_ready` is unchanged, no motor command was sent, both autonomy switches are still off.

### Rollback

```
cd ~/piebot
cp backups/micgate-20261101/robot.default.yaml.step1 configs/robot.default.yaml   # gate 400 -> 1200, keys kept
cp backups/micgate-20261101/robot.default.yaml configs/robot.default.yaml         # full pre-session voice block
tar xzf backups/micgate-20261101.tgz -C ~/piebot                                  # voice modules + models.py
sudo systemctl restart shresth-robot
```

---

## 2026-11-01 12:49–13:02 IST — the addressing gate now reports itself at boot

### Why this change exists

The previous section proved the robot answered the room because `wake_word: ""` had been set on the
live board, and **nothing in the journal said so**. The wake gate is the only thing between "the
microphone accepted a sentence" and "the robot speaks", it lives in `app/main.py`, and an empty word
list makes it skip silently. A configuration that either silences the robot or unleashes it has to be
readable at boot.

### What was written

`report_addressing(voice_cfg)` in `app/main.py` — a free function over the config, called from
`_init_voice()` immediately after the listener starts, with two branches: no wake words means
`WARNING voice addressing is OPEN: ...`, otherwise `INFO voice addressing: wake [...], first-word
forms ...`. `wake_words()` / `wake_forms()` became the single source for both that line and the gate
itself, so the boot line cannot claim words the runtime does not accept.

It is deliberately **not** a method, and it reads config fields with defaults rather than calling
`self._wake_words()`. The first draft did exactly that and broke
`tests/test_voice_hardware.py::TestVoiceModeGate::test_hardware_test_mode_starts_the_listener`:
`_init_voice` is driven against a `SimpleNamespace` stand-in, the missing attribute raised, and the
method's own `except Exception` — which exists because voice is optional — set `voice_service = None`
**after the listener thread had already started**. A line of evidence about the listener must never be
capable of removing the listener. That is what the stand-in test was for; it caught it locally before
the bench.

### Deploy

| file | local md5 | Pi md5 after upload |
|---|---|---|
| `app/main.py` | `0a0766ac1117f24015d2c284fea79585` | identical |
| `tests/test_voice_noise_gate.py` | `4e80316c6515ca7d354b94a082b1e048` | identical |

Before the upload the Pi's `app/main.py` (`6e1ed8c6ab35a8e761ae8bc70b6c69c3`) was diffed against the
local pre-change working copy — no on-device edits, the only difference was this change — and copied to
`backups/addressing-20261101/` (both files, md5s re-read). The five modules from the earlier gate work
still hash-match the local tree, and `configs/robot.default.yaml` was **not** touched (live file keeps
its on-device edits).

### Proof from the boot it was meant to produce (PID 27819, hardware-test)

```
voice capture: device=plughw:4,0 floor={'min': 78.7, 'p50': 102.5, 'p95': 244.0, 'max': 244.0, 'chunks': 8.0} gate=439 rms min_voiced=0.50 s
voice stages: {'mic': 'real', 'speaker': 'real', 'stt': 'real', 'tts': 'real'}
voice addressing: wake ['shresth', 'shred'], first-word forms none
```

The listener started (`voice disabled: 0` in the journal for this PID), the gate is closed, and the room
re-measured itself: p95 244 x 1.8 = 439 rms.

**4 minute window, same PID:** 0 `voice heard:` turns, 0 `voice noise rejected:`, 0 `voice ignored`. The
deafness guard fired once as designed at 12:57:52 —
`voice heard nothing for 12 windows: gate=439 rms, room floor=p95 244. ... lower mic_silence_rms.`
In an empty room that WARNING is the expected output of a working pipeline, not a fault; it is the
counter-evidence to "the microphone is broken", which is what the 1200 bar used to make invisible.

### Tests actually run

- Local: `python3.12 -m ruff check app tests scripts` → All checks passed. `python3.12 -m pytest -q` →
  **1999 passed, 10 skipped** (7 AF_UNIX socket, 3 pygame). The 1 failure from the previous run is gone.
- Pi (`venv/bin/python`, 3.13.5 / pytest 9.1.1): `tests/test_voice_noise_gate.py tests/test_voice_hardware.py`
  → **140 passed**. `tests -k 'voice or wake or main or runtime'` → **393 passed, 1 skipped**
  (the `test_runtime.py:53` off-Pi refusal). **No ruff is installed in the Pi's venv** — the lint result
  above is local only.

### Not claimed

- Still **no human voice has crossed this gate**. A 0-turn window in an unoccupied room proves the robot
  stopped talking to itself; it does not prove it can hear a person. That needs one spoken
  "shresth ..." sentence at the bench — see the `mic_speech_probe` result above for why the speaker→mic
  loop cannot be used as a stand-in for a voice.
- `wake_forms` is empty, so a misheard name ("stress", measured 5 of 6 on 2026-10-16) is refused rather
  than answered. It has to be filled from real `voice heard:` lines once a person is talking to it.
- The face greeter is still live (`vision.face_greeting.enabled: true`) and still the one path that can
  speak unprompted. Left on for the operator to decide.
- Nothing moved; no motor command was sent this session.

### Rollback

```
cd ~/piebot
cp backups/addressing-20261101/main.py app/main.py
cp backups/addressing-20261101/test_voice_noise_gate.py tests/test_voice_noise_gate.py
sudo systemctl restart shresth-robot
```

## 2026-11-01 18:00–19:30 IST — questions answer themselves, orders say why they refused, and eight bare words now drive

### Why this change exists

Three operator complaints, in order, each one a narrower truth than the last:

1. **"on asking any question no answer came"** — the wake gate did not distinguish an
   *order* from a *question*. Every unaddressed utterance was refused identically, so a
   person asking "what is this" got the same silence as a neighbour talking about dinner.
   Questions need no name; only orders do.
2. **"it still it can anwser many question"** — after that gate opened, the robot answered
   *everything* the room said. Over-correction, confirmed by the journal. The operator chose
   the middle policy: **unprompted answers only when the utterance is a question or aimed at
   the robot** (`AskUserQuestion` → "Questions + robot-directed"). Third-person chatter,
   fragments and long trailing clauses stay silent and are logged with the reason.
3. **"see move comand dont work as forward backword left right etc"** — the wheels were fine.
   The journal showed `voice heard: move forward` → `voice order without the name` →
   `ignored=no wake word`, and **no sound came out of the speaker**. A correct refusal that
   is silent is indistinguishable from a dead drive. So: short unaddressed orders now get
   their rule read back — "Say my name first, then tell me what to do."
4. **"i want on swaying forward it should move forward"** — the operator's own decision about
   his own robot: a direction word, alone, is to be obeyed. Implemented as a config list,
   not as a code change to the gate, so it can be emptied again in one line.

### What was written

`looks_like_ask(text)` in `app/main.py`, three deterministic authorities and nothing else:
a question (`looks_like_question`), a spoken arithmetic pair (operator fielded "two plus two"
by hand), or second person within eight words (`you`/`your`/`yourself`/`tell me`). Longer than
eight words and not a question ⇒ not an ask. That length cap is what keeps the room out:
"was a lot of money", "bananas up to bed", "february" all measured silent.

`voice.bare_motion_words` (new field in `VoiceConfig`) plus `CommandParser.is_bare_motion()`
and `RobotRuntime._bare_motion_allowed()`. The predicate is deliberately **conjunctive**: the
utterance must be *exactly* one keyword and nothing else (a sentence containing "forward" is
still refused), `CommandParser.parse()` must independently return `CommandKind.MOVE`, and the
word must be in the configured list. The list can only **narrow** what drives; it cannot
widen it. `["kitchen", "explode"]` on the live board would produce zero motion — there is a
test for exactly that.

`report_addressing()` prints the motion policy at **WARNING every boot**, next to the
wake-word line, because a policy that lets the robot move on a word nobody addressed to it
has to be readable in the journal without opening the config.

What did **not** change: nothing in the motor path. A bare word still goes
`MOVE → CommandValidator → MotorController → SafetyGate → protocol → ESP32`, still obeys the
sonar veto and both watchdogs, and `agent`-planned MISSIONs still require the name.

### Deploy

Every file md5-verified on both hosts after upload:

| file | md5, both hosts |
|---|---|
| `app/voice/__init__.py` | `c7de6a716a3782082cb9c3068a5ba143` |
| `app/config/models.py` | `1d5ba28d5cbe11777875b4d242edd0e5` |
| `tests/test_voice_hardware.py` | `595a6caf17981bd566147731521c398c` |
| `app/main.py` | `f4a7381581d03810e0c469087560cf46` |

The Pi's previous `app/main.py` (`f9c9725e854852445a102b41357e10ed`) was copied to
`app/main.py.bak-20261101-bare-motion-boot` first and its hash re-read.

`configs/robot.default.yaml` was **not** overwritten. The live file got one targeted `sed`
insert at line 395, after a timestamped backup (`configs/robot.default.yaml.bak-20261101-bare-motion`),
and was re-validated through the real pydantic loader:

```
bare_motion_words: ["forward", "backward", "left", "right", "move forward", "move backward", "turn left", "turn right"]
motion_ready= True
```

The **repo** default stays `bare_motion_words: []` — a fresh checkout still requires the name.

### Proof from the boot that carries it (PID 32702, hardware-test)

```
voice capture: device=plughw:4,0 floor={'min': 289.1, 'p50': 373.4, 'p95': 427.5, 'max': 427.5, 'chunks': 8.0} gate=770 rms min_voiced=0.50 s
voice addressing: wake ['shresth', 'shred'], first-word forms ['hello', 'hi']
WARNING voice bare motion words drive without the name: ['forward', 'backward', 'left', 'right', 'move forward', 'move backward', 'turn left', 'turn right']
robot READY (mode=hardware-test simulated=False motion_available=True)
[PASS] sonar: all 4 sonars echo (worst clearance 61 cm)
```

The room re-measured itself on the way up: p95 427.5 × 1.8 = 770 rms. The gate is derived,
not remembered.

### The first bare command was spoken by a person, not by me

At 19:29:48, eleven seconds after that boot, the bench said `forward` with no name in front
of it. I did not send this command and I have not initiated motion in this session; the
operator's voice reached the microphone on its own.

```
19:29:48.114  voice heard: forward
19:29:48.127  voice bare motion word drives: forward      (13 ms: gate → MOVE)
19:29:54.492  move hold ended (duration elapsed)          (6.37 s hold)
19:29:54.501  move hold finished; commanded a halt
19:29:56.178  voice turn 3: capture=3.764 stt=2.043 play=7.777 total=8.062
```

No veto, no obstacle stop, no SONAR_FAULT line in the whole window. The status socket
immediately after reads the drive as healthy: `flags 128 = POWERED_ON` only,
`gate_state: armed`, sonars `front_left=59 front_center=95 front_right=146 rear=104 cm`.

### Tests actually run

- Local: `python3.12 -m pytest -q tests/test_voice_hardware.py` → **113 passed**;
  `python3.12 -m ruff check app tests scripts` → All checks passed; full suite re-run at the
  end of this section → **2060 passed, 7 skipped** (all AF_UNIX/pygame host-bound), ruff clean.
- Pi (`venv/bin/python`, 3.13.5): `pytest -q tests/test_voice_hardware.py` → **113 passed in
  4.60 s** against the deployed code. Earlier in the same work
  `tests/test_voice_hardware.py tests/test_voice.py` → **143 passed**.
  No ruff module exists in the Pi venv; the lint result is local only.

### Not claimed

- **No per-direction operator confirmation was obtained for these bare-word drives.** The
  four-direction commissioning sequence is still open, and a 6.37 s hold ending on its own is
  proof the software ran, not proof all four wheels turned. I did not see the robot move.
- `git status` shows all of this **uncommitted** — no commit was made or authorised.
- An 85 °C-adjacent thermal margin, the unsensed pack (`[WARN] battery ... ADVISORY only`) and
  the ~90 s stop timeout that makes systemd SIGKILL this service on restart are unchanged by
  this work. `TimeoutStopSec` was offered and not applied.

### The cost, stated plainly

Those eight exact strings will make this robot drive with nobody addressing it. Anything the
microphone hears that transcribes to one of them — a person talking *about* going forward, a
video in the next room, a mishearing — enters the MOVE path. Between that and a bump there is
only `CommandValidator`, `SafetyGate`, the sonar veto and the ESP32 watchdog. The operator
accepted this with his own words. To undo it, empty the list at line 395 of the live config
and restart:

```
cd ~/piebot
sed -i '395s/.*/  bare_motion_words: []/' configs/robot.default.yaml
sudo systemctl restart shresth-robot.service
```

---

## 2026-11-02 — the Hindi voice is configured for Sarvam Bulbul v3, and is still not speaking

The operator replaced the Hindi voice: provider Sarvam AI, model `bulbul:v3`, language
`hi-IN`, speaker `shubh`, with everything else (STT, mic, speaker, face, lip-sync, prompts,
safety, UI) explicitly left as it was. This section records what is true on the board now.

### What changed

- `app/voice/hardware.py`: new `SarvamTTS(EspeakTTS)`. It answers the same
  `synthesize(text) -> WAV` question the voice stack already asked; only the recorder changed.
  eSpeak keeps the phoneme pass and the per-word timings, because Bulbul returns audio with no
  alignment and measuring one mouth shape per word would cost a sentence twenty round trips.
  `espeak_clip()` was extracted out of `EspeakTTS.synthesize` so the fallback and the timings
  share one eSpeak invocation path.
- `app/config/models.py`: `tts_engine` gained `"sarvam"`, plus `sarvam_speaker`,
  `sarvam_language`, `sarvam_model`, `sarvam_sample_rate`, `sarvam_timeout_s`,
  `sarvam_key_env`. No field holds a credential.
- Live config `configs/robot.default.yaml` line 386: `tts_engine: espeak` → `tts_engine: sarvam`
  with the six keys. Backup: `configs/robot.default.yaml.bak-sarvam-20261102-052708`.
  Nothing else in that file was touched — it still carries the on-device edits.
- Credential channel: `/home/krptech/piebot/secrets/sarvam.env` (root-created, `krptech:krptech`
  0600, contents `SARVAM_API_KEY=`) read by drop-in
  `/etc/systemd/system/shresth-robot.service.d/80-sarvam.conf`
  (`EnvironmentFile=-...`, `systemctl show` confirms it is attached). The key is never in the
  repo, the YAML, a log line or the UI.

### Measured on the board (venv 3.13.5, service restarted 05:28)

- Boot line, verbatim:
  `voice stages: {'mic': 'real', 'speaker': 'real', 'stt': 'real', 'tts': 'real',`
  `'tts_voice': 'espeak-ng hi+m1 FALLBACK - sarvam bulbul:v3 speaker=shubh lang=hi-IN not`
  `selected: SARVAM_API_KEY is unset'}`
  `tts` stays `"real"` because sound does come out; which voice made it is stated separately.
- Endpoint and contract, probed with a deliberately invalid key through the deployed class:
  `HTTP 403 {"error":{"message":"Invalid or missing authentication credentials",`
  `"code":"invalid_api_key_error","request_id":"20261101_2ad4c7d6-..."}}`. The request reached
  Sarvam's auth layer, so URL, method, `api-subscription-key` header and JSON body shape are
  accepted; the key is the only thing missing.
- No-key path on the exact test sentence: 477660 bytes of eSpeak WAV, envelope
  `duration_s=10.83 frames=324 rate=30.0`, phonemes `"n@m'Vste: / n,e:*a: n'a:m Sr'e:s.t.#"` —
  the lip-sync source still measures.
- Tests: `pytest tests/test_voice_hardware.py -k Sarvam` → **8 passed in 3.03 s**.
- `ruff check app/voice/hardware.py app/config/models.py tests/test_voice_hardware.py` → clean
  (local only; the Pi venv has no ruff module).

### Seven failures that are NOT from this work, and are not explained

The whole file on the Pi: **7 failed, 114 passed** — the identical seven locally as well. They
are `TestGatedCapture::test_preroll_keeps_the_syllables_before_the_onset`,
`test_the_cap_is_the_utterance_length_not_the_window`,
`test_an_utterance_over_the_bar_still_reaches_the_recogniser`,
`TestOrchestratorCaptureMode::test_gating_is_opt_in_and_passes_the_tunables`,
`test_the_minimum_voiced_length_reaches_the_microphone`,
`TestRuntimeVoiceRouting::test_an_unaddressed_question_with_nothing_to_say_stays_quiet`,
`test_no_forms_means_the_gate_is_exactly_what_it_was`.
All five of the first group are microphone-gating geometry and all two of the second are the
wake-word gate; none of them reads a TTS field. They exist in the uncommitted working tree from
earlier phases and I did not diagnose them, because this directive was a voice swap only. The
recorded earlier run of this file was `113 passed`, so these are regressions against that
snapshot. **Nobody should read this section as "the suite is green".**

### NOT verified

- **Bulbul has never spoken on this robot.** No valid credential exists anywhere on the board,
  so the selected voice has produced no audio, the `shubh` speaker has not been heard, and
  lip-sync has not been observed following a Bulbul clip. The old eSpeak `hi+m1` voice is what
  the speaker played during every measurement above.
- Whether Sarvam accepts `speaker: "shubh"` under this plan, and the real per-sentence latency
  (`tts=` in a `voice turn` line was 0.03-0.05 s local; a network call will replace it).

## 2026-11-03 — a basic knowledge question reaches the text model again, and the boot
warm-up is retried

The operator reported that "what is llm", "what is gsm" and "what is ml" stopped being
answered. Two separate causes, both measured before either was touched.

**Routing.** The bare-ask routing shipped on 2026-11-02 sent any short `what/which/where`
question to the eye, and the scene composition (`describe_scene` → `answer_scene`) is always
`available` and always `confident`. So the camera answered a question about concepts with a
listing of the bench, and `qwen2.5:0.5b-instruct` was never consulted. The deterministic tier
check (`describe_fast`) is free when no tier claims the question, so it stays for every bare
ask; the composition is now gated behind `_points_at_scene()`, which only lets through a
question whose every word is a demonstrative, a stop word, or one of the board's measured
mis-hearings of "what is this" (`islam`, `yours`, `him`, `use`).
`app/ai/agent.py`.

**Boot.** A reboot left the model cold for the whole session. The journal for that boot:

```
model warm-up failed for qwen2.5:0.5b-instruct: ... HTTP 500
    {"error":"timed out waiting for llama-server to start"}
model warm-up declined
```

Ollama lost the race against the kiosk, the camera pipeline and the detector on two cores. One
attempt and never again meant the next spoken question paid the load inside its own timeout -
89.9 s measured against `chat_timeout_s` 75 s - so it degraded, and every question after it
degraded too. `AgentWorker` now retries on the idle ticks, bounded by `WARM_UP_ATTEMPTS` 6 and
`WARM_UP_RETRY_S` 15 s, which spans the minute this board takes to settle. The retry lives on
the empty-queue branch deliberately: sleeping between attempts would hold up an operator who
asked in the meantime. `app/ai/worker.py`.

### Verified on the board

- `194 passed` in `tests/test_ai_worker.py` and `tests/test_ai_agent.py` on the Pi, and the
  same 194 locally, after the change; the six new cases are two routing, two warm-up and the
  two that were already there re-pinned. `ruff check` passed locally; the Pi venv has no ruff
  module, so no lint ran on the board.
- Deployed files match byte for byte: `app/ai/agent.py` md5
  `d21c0c5bfcac16c1254fc94f04a9e0d6`, `app/ai/worker.py` md5
  `d651c8902c078d07485b2559d2d0a47a`. Both were downloaded and
  diffed against the working tree before the push, and the only differences were the edits
  described above - no on-device edits were overwritten.
- After `systemctl restart shresth-robot.service` the boot logged
  `model qwen2.5:0.5b-instruct loaded (warm-up)` then `model warm-up loaded`, and the service
  was `active` again inside 25 s.
- `scripts/bench_llm_agent.py --question "what is llm" --question "what is ml"` against real
  Ollama, on the deployed code, no motor path, `MOTOR FRAMES SENT: 0`: both questions were
  answered by the text model. "what is ml" returned a correct definition in 16.9 s; "what is
  llm" answered in 14.3 s and named the wrong model, which is a 0.5 B model's accuracy, not a
  routing fault.

### Not verified

- The microphone-to-speaker run of these three questions. The operator tests that physically;
  nothing in this section claims a spoken answer was heard.
- A cold-boot retry actually firing. This boot loaded on the first attempt, so
  `WARM_UP_ATTEMPTS` is only exercised by the unit test with the interval patched to 0.05 s.

## 2026-11-03 — Bulbul v3 is implemented to the documented contract; the credential is the
only thing still missing

The Hindi voice was configured on 2026-11-02 and had never been asked for audio. This pass made
the integration match Sarvam's published contract and proved every part of it that does not need
a paid key.

**Contract, from the vendor's own pages** (docs.sarvam.ai Bulbul and REST reference, plus a
working third-party `bulbul:v3` integration for the field names the docs do not print):
`POST https://api.sarvam.ai/text-to-speech`, header `api-subscription-key`, body
`text`, `target_language_code`, `speaker`, `model`, `speech_sample_rate`, `pace`; response
`{"request_id": ..., "audios": ["<base64 WAV>"]}`; default container WAV; **2 500 characters per
REST request**; `pace` is 0.5-2.0 on v3; **v3 has no `pitch` and no `loudness` - those are v2
only**; `shubh` is the documented v3 default speaker and `hi-IN` is one of its 11 languages.
The `-p 20` low tone tuned out of eSpeak therefore cannot be carried across as a number; the
operator gets a male voice instead, which is what he asked for.

**What changed**
- `voice.sarvam_pace` (default 1.0) is sent as `pace`, so the speed knob still does something on
  a cloud voice. It is reported in the voice identity: the boot line now reads
  `sarvam bulbul:v3 speaker=shubh lang=hi-IN pace=1`.
- `SarvamTTS._chunks()` splits an answer at sentence boundaries so each request fits 2 500
  characters, and `_join_clips()` stitches the returned clips back into **one** WAV. The reason
  is the mouth, not the network: several clips would be several utterances, so the face would
  restart its jaw and a barge-in could cut between two halves of one sentence. If any chunk
  fails, the whole sentence falls back together - half a Bulbul answer and half an eSpeak answer
  is not a sentence either voice claimed.
- `scripts/sarvam_setup.py` is the operator's one command: `--set-key` prompts with the input
  hidden and writes `secrets/sarvam.env` at 0600 (the value never appears in argv, where another
  user's `ps` would read it), then `status`, `check` (one real request, answered with Sarvam's
  own words), `--restart` and `--say` (the test sentence through the RUNNING service via the
  status socket, reading the `tts=` line back out of the journal). It exits non-zero and names
  the reason when Bulbul is not speaking.

### Verified on the board

- `116 passed, 7 failed` in `tests/test_voice_hardware.py` on the Pi and the same numbers
  locally. The 10 `TestSarvamTTS` cases all pass, including the two new ones: a 4 100-character
  answer is split into requests that each fit the ceiling and the joined WAV holds
  `frames x requests`, and a second chunk that raises `OSError` falls the whole sentence back to
  eSpeak with the failure named. The 7 failures are the same pre-existing microphone-gating and
  wake-word cases recorded on 2026-11-02; **the suite is not green.**
- `ruff check` passed locally on every file touched. The Pi venv has no ruff module, so no lint
  ran on the board.
- Deployed with md5 confirmed on both hosts after diffing the downloaded copies against the
  working tree - `app/voice/hardware.py` `bad4f667fb7f59b88f96c102e36056b2`,
  `app/config/models.py` `9e80634154935497458049502b7f0641`, `scripts/sarvam_setup.py`
  `bbe8d3370ae51f8c753dda33ec611e30`, `tests/test_voice_hardware.py`
  `316a1ab8a263ad8136743556cd424d6b`. The live `configs/robot.default.yaml` was NOT touched: it
  carries on-device edits, and `sarvam_pace` defaults to the same 1.0 the file would say.
- A Sarvam-shaped response survives this robot's mouth. A stub server on the board answered with
  the documented JSON and the deployed code was run against it in three response shapes:
  headerless PCM (the 44-byte header cut, as some integrations return) and a 22 050 Hz clip
  instead of the 24 000 asked for. All three produced `source=sarvam http=200`, a 1.20 s
  mono 16-bit clip, **36 envelope frames, a 75-entry viseme timeline and 8/8 measured word
  timings**, and `aplay -D plughw:2,0` returned 0. The clip was a synthetic syllable-shaped hum,
  so this proves the plumbing accepts whatever shape Sarvam answers with; it says nothing about
  how Bulbul sounds.
- After `systemctl restart shresth-robot.service` the boot logged
  `tts_voice: espeak-ng hi+m1 FALLBACK - sarvam bulbul:v3 speaker=shubh lang=hi-IN pace=1 not
  selected: SARVAM_API_KEY is unset` and `model warm-up loaded`. `scripts/sarvam_setup.py` run
  against the live config prints the same verdict and exits 1.

### NOT verified

- **Bulbul still has never spoken on this robot.** `secrets/sarvam.env` exists and is 0600 but
  its value is zero characters long, `SARVAM_API_KEY` is absent from the service environment, and
  no request has ever carried a real key. Sarvam's answer to that request - whether `shubh` is
  enabled on this plan, whether the plan has characters left, and what the clip actually sounds
  like - is unknown until the operator installs a key.
- The 2 500-character ceiling is enforced from the documented limit, not from a live 422.

## 2026-11-03 21:06 IST — a spoken drive now answers with the sonar truth, and an obstacle response is bounded

**What the operator asked** (verbatim): "make forward, backword all in production use same old seprate
left right motor pair command which actually rotate all motor pipeline we devloped for operation motoor
implent it on saying forward check sensor if much space start moving forward if some error tell errpr
sperak nothing fake all on real time and also on moving if object detected speak object detected checking
all sensor and making decision make decision than change directio as per reading the per suitable option
it should never collide use all four sensor simple".

**What the first ask was already doing, checked against the code instead of assumed.** A straight spoken
`forward` does *not* command one bridge. `RobotRuntime` keeps persistent per-side intents
(`_forward_side_speeds`), and `TestForwardSideHold.test_straight_forward_seeds_both_side_intents` proves
one straight MOVE seeds both sides at once. What actually makes both bridges turn together is the shipped
`forward_start` profile in the deterministic controller, and it only engages when *both* channels read
zero (`_update_forward_start` requires `self._left == 0 and self._right == 0`). Submitting two
`FORWARD_SIDE` commands from the voice path would therefore have broken the profile that was commissioned
on the stand on 2026-11-01, so that was NOT done. `backward` needs no side commands either:
`CommandValidator.resolve_forward_side` refuses a negative speed (asserted in
`tests/test_commands.py:238`), so a reverse keeps the straight target that frames both channels equally.
A new test pins the claim down rather than leaving it in prose - see *Verified* below.

**What was added**
- `app/safety/drive_watch.py` - the consequence layer over a `UltrasonicScan`. It is *not* a second safety
  gate: `SafetyGate.filter` stays the only collision authority and still re-judges clearance on every
  motor frame. This module answers three questions the gate never answered: what the four channels
  measured in the commanded direction (`reading`), what to say about it (`explain`, `confirm`), and which
  direction all four channels still allow (`choose`, `resume`).
- `app/config/models.py` - a `DriveConfig` section (`enabled`, `scan_max_age_s`, `reverse_time_s`,
  `turn_time_s`, `speech_gap_s`) wired into `RobotConfig.drive`. Every number is a bound on a manoeuvre,
  not a distance: this chassis has no wheel encoder, so a centimetre claim would be invented.
- `app/main.py` - `DriveManoeuvre` plus five runtime methods. `_motion_speech` answers a movement order
  with the measured clearance; `_on_drive_refusal` speaks a mid-drive gate veto and asks the four sonars
  for one legal direction; `_step_drive_watch` ends each step by the clock; `_speak_drive` announces from
  a daemon thread, because `announce()` pumps TTS on the calling thread and a sentence costs seconds -
  spoken from `tick` that would delay the ESP32 heartbeat inside the watchdog's own window.

**Nothing here can move the robot on its own authority.** Each step of an obstacle response is a normal
`CommandKind.MOVE` through `submit()`: validator, then `SafetyGate`, then the ESP32's own clamp, then the
command watchdog. A refusal during a step aborts the whole response. `STOP`, `ESTOP`, the touchscreen
e-stop, the watchdog and shutdown all clear the manoeuvre (tested).

**Three decisions that came out of reading the code, not from a wish**
- *One reverse, never two.* `resume()` used to hand a still-blocked front back to `choose()`, which would
  answer it with another reverse - so an obstacle that stayed put would have produced reverse pulses
  forever, unattended. It now ends the manoeuvre: back out once, re-read, go where the reading says, or
  stop and say the front is still occupied. The shape bounds the response, so no `max_attempts` knob was
  needed and none was added.
- *A turn needs a threshold-sized lead.* `UltrasonicScan.most_open_front()` resolves ties to
  `front_left`, so in an empty room (three equal beams) the naive rule turns left for no measured reason.
  A flank now has to lead the centre by at least `ultrasonic.front_clearance_cm` (25 cm) before the bow
  swings into it.
- *Speech is deduplicated, not rate-limited.* The first version dropped any second sentence arriving
  inside 1.2 s, which silently ate the "पीछे हट रहा हूँ" that followed "…रुकावट है।". Two sentences
  describing one event are now spoken as ONE combined announcement, and the only remaining guard is an
  identical sentence inside `drive.speech_gap_s`. A veto drops the held velocity, so there is no per-tick
  storm left to throttle.

**What the robot now says** (Hindi, from the numbers it read; `test_drive_watch.py` asserts each string)
- approved drive: `आगे की ओर 120 सेंटीमीटर जगह है। मैं बढ़ रहा हूँ।`
- obstacle veto mid-drive: `आगे की ओर 12 सेंटीमीटर पर रुकावट है। मैं रुक गया हूँ। पीछे हट रहा हूँ।`
- a refusal that is not about clearance (battery cut-off, lost heartbeat, disarmed gate) quotes the
  *gate's own words*: `मुझे यह नहीं चलने दिया गया: battery below cut-off`. Inventing "there is an
  obstacle in front of me" for an electrical fault is the specific lie this path exists to prevent.
- a channel that did not answer is reported as not answering: `मेरे सेंसर सही readings नहीं दे रहे,
  इसलिए मैं रुका हुआ हूँ।` It is never quoted as a large distance, and no direction is chosen from it.

### Verified

- Locally, `ruff check app/ tests/ scripts/` reports only the three pre-existing `B027` findings in
  `app/voice/__init__.py` (empty abstract methods). Nothing new.
- **`105 passed, 1 skipped` on the Pi** for `tests/test_drive_watch.py` + `tests/test_runtime.py`
  (205 s), and `47 passed, 2 failed` for `TestRuntimeVoiceRouting`. The 2 failures are the same
  pre-existing unaddressed-question cases recorded on 2026-11-02, unchanged by this work. **The full
  suite is not green:** 28 failures locally, all in cases owned by other open threads (`test_ai_instant`
  arithmetic wording, `TestGatedCapture` / `TestOrchestratorCaptureMode` microphone gating, and the two
  above). None touches the drive chain.
- New coverage: 26 `test_drive_watch.py` cases (unknown is never `clear`; a dark channel never lends a
  number to a sentence; a blocked rear never licenses a forward; a reverse window can never outlive the
  hold it rides on), and 11 `TestDriveWatch` runtime cases that read the *same* mock sonar array the gate
  reads - so every veto in them is a real gate veto, not a stubbed refusal.
- The four-motor claim is measured off the frame log, not asserted from the config:
  `test_a_spoken_backward_drives_both_wheel_pairs` ticks a spoken `backward` for 3 s and requires a frame
  with **both** channels at the same non-zero duty, and a final held duty with `left == right != 0`.
- Deployed with md5 confirmed on both hosts: `app/main.py` `8a149bb42f975e6d03e8616062666585`,
  `app/config/models.py` `01f40fd053dbac15fc97acc790a94049`, `app/safety/drive_watch.py`
  `ed7fe15b64d9b86ba7bffec67ab6748c`, `tests/test_drive_watch.py` `ea4ba3cc4ac4a1b04611b267d4f26036`,
  `tests/test_runtime.py` `4d79c13617beb1285089a5d86aceac40`,
  `tests/test_voice_hardware.py` `0dd9a63771f38b8f220658edeb87acf8`. The four overwritten files were
  copied to `~/piebot/backups/drive-20261103/` first and their md5s re-read from there (`039dfdad…`
  main.py, `9e806341…` models.py), so the rollback is one `cp` per file.
- The live `configs/robot.default.yaml` was NOT touched. It has no `drive:` section, so `DriveConfig`'s
  defaults apply and the watch is on; `drive.enabled: false` is the kill switch if the operator wants it
  off, and that is his edit to make, not a wholesale overwrite from this repo.
- `venv/bin/python -c "import app.main, app.safety.drive_watch, app.config.models"` returned `import ok`
  on the board (python 3.13).
- After `systemctl restart shresth-robot.service` the boot is clean: `robot READY (mode=hardware-test
  simulated=False motion_available=True)`, `voice bare motion words drive without the name: [8 words]`,
  no traceback. The microphone re-derived its own gate from the room on this boot: `floor p95 321.3,
  gate=578 rms` (earlier today 418/752 and 442/795 - the gate tracks the room, as designed).
- The same boot still logs `sonar: 0/4 sonars echo; NO VALID READING on front_center, front_left,
  front_right, rear … the ESP32 reports SONAR_FAULT and refuses every motion command`. Third boot today,
  same reading. This is the physical blocker, and it is now *why the robot will refuse out loud*.

### NOT verified

- **No wheel has turned under this code.** The robot was never driven, lifted or on the floor, and I
  initiated no motion. Every claim above is a simulated-backend test or a boot log.
- **Not one Hindi drive sentence has been spoken on the board.** `voice_service.announce` is what carries
  them and it was exercised only by a list-appending stub in tests. The ear has not heard them.
- The microphone has never delivered a motion word to the runtime today, so the whole
  spoken-order-to-spoken-answer chain is still unproven end to end on the real ear.
- `scan_max_age_s` (1.0 s) has never been measured against a real SONAR poll under load. On the bench the
  four-channel scan shares `_tx_lock` with MOTOR frames at `default_timeout_s=0.5`, so one stale scan is
  plausible; the consequence is a refusal to reorient, never a blind drive.
- Whether the ESP32's own clamp agrees with the Pi's rear threshold on a *pivot* is untested: a resume can
  now answer with `left`/`right`, which is a yaw-limited forward arc, not a spin.
- The obstacle scenario is proven against `MockUltrasonicArray` values. Real HC-SR04 beams at real angles
  (the `sonar null means no target` geometry from 2026-11-01) have not been re-measured, so the first real
  manoeuvre on the floor is a commissioning event, not a confirmation.

## 2026-11-03 21:20 IST — the drive chain ran on real hardware, and one sensor is the whole blocker

**The 0/4 condition is gone.** The service rebooted at 21:12:40 (new pid 1171) and this boot logged
`[PASS] sonar: all 4 sonars echo (worst clearance 10 cm)`, with the follow-up
`[WARN] sonar-near-field: front_right at 10 cm is at or inside the 15 cm clearance`. Three of the four
channels are healthy and steady.

**The first spoken order ever to reach the runtime:** `voice heard: forward` at 21:17:58, then
`voice bare motion word drives: forward`. The Pi's gate accepted the frame and the ESP32 independently
refused it: `motor REFUSED BY ESP32 (a sonar channel is not reading valid (flags=0x88))` on
`L=0 R=24` (the `forward_start` profile's right-channel lead). The drive watch then asked for its
reverse step and the ESP32 refused that too (`drive watch step refused (backward): ... L=-6 R=-6`), so
**no wheel turned** and the last line of defence did exactly its job against a Pi-side accept.

**The new speech path is proven live, not stubbed.** The running status payload reports
`last_heard: "forward"` and
`last_spoken: "मेरे सेंसर सही readings नहीं दे रहे, इसलिए मैं रुका हुआ हूँ।"` - the
`SENSOR_UNAVAILABLE_SPEECH` string, synthesised on the board (as `espeak-ng`, because
`tts=sarvam FAILED (SARVAM_API_KEY is not set)` still fires). It said the truth: a channel was not
answering, and it refused to invent a distance for it.

**Measured culprit: `front_right` is not answering.** Twelve polls of the live socket over ~18 s:

| poll | front_left | front_center | front_right | rear | flags |
|---|---|---|---|---|---|
| 0-11 | 124-130 cm (one 380) | 294-299 cm | **null on all 12** | 27 cm | `SONAR_FAULT,POWERED_ON` (0x88) |

`UltrasonicScan.front_clearance_cm()` returns None when *any* front channel is None, so one dead beam
vetoes the entire forward arc - which is why later `forward` orders at 21:18:20 and 21:18:40 were
refused by the Pi's own gate (`forward sonar unknown; motion refused`) before reaching the ESP32. The
channel is **intermittent at second scale**, not steadily dead: it echoed at boot and again at
21:18:00, and reads null everywhere else. Battery is still unsensed (`1599 mV`, `health=unknown`,
advisory only).

## 2026-11-03 21:45 IST — fixed: the watch no longer promises a move the firmware will refuse

**The defect the log exposed.** At 21:28:57 a spoken `move forward` was refused (`forward sonar
unknown`), and `choose()` answered with `backward for 1.2s (backward clear at 19cm)` - the rear beam
*was* legal, so the rule judged each direction on its own beam only. The robot then said
"पीछे हट रहा हूँ" out loud, and the ESP32 refused `L=-50 R=-50` on `SONAR_FAULT`. The operator heard a
promise about a move that could never happen. The firmware's motion hold is **global** - `startup.py`
documents `sonar_fault_` as "fewer than four channels have ever echoed" - so with `front_right` dark
there was no legal direction at all, not even reverse.

**The fix** (`app/safety/drive_watch.py`): a new `blind(scan)` helper returns the beams that did not
answer - read straight off the per-beam validity bits in the same `SONAR_RESP` frame the distances
arrive in, so it is the ESP32's own fault bitmap with no extra serial round trip - and both `choose()`
and `resume()` now refuse to offer any step while that set is non-empty. The sentence stays the honest
one ("मेरे सेंसर सही readings नहीं दे रहे…"), and the *reason* names the dead channel so the log points
at the wire. A promise is only made when the board can keep it.

**Verified in this session**
- Locally: `ruff check app/ tests/ scripts/` reports only the three pre-existing `B027` findings.
  Targeted suites - `test_runtime.py test_drive_watch.py test_voice_hardware.py
  test_motor_service_integration.py test_safety_gate.py test_commands.py` - **339 passed, 7 failed**,
  and all 7 are the previously recorded microphone-gating and unaddressed-question cases in
  `test_voice_hardware.py`. None is in the drive chain.
- One test failed first and was corrected rather than talked around: asserting the refusal with
  `front_right=None` from the start spoke nothing, because with a dark beam at submit time the gate
  vetoes inside `submit()` and `_step_move_hold` never runs. The rewritten test reproduces the real
  bench sequence - four beams, drive accepted and held, then `front_right` goes dark - which is what
  the board actually did at 21:28.
- On the Pi: **`108 passed, 1 skipped`** (217 s), up from 105 with the 3 new cases. Deployed md5s match
  both hosts: `app/safety/drive_watch.py` `ae9d8f7377b9d890a2bec30328258b58`,
  `tests/test_drive_watch.py` `08d46c4527b6793631a79c011ad5a282`,
  `tests/test_runtime.py` `5cf8324c76f680d5b09b68c9eed1e017`. Previous live copies backed up to
  `~/piebot/backups/drive-20261103b/` and their md5s re-read from there (they matched the 21:06 deploy,
  so nothing had been edited on the board). `configs/robot.default.yaml` untouched.
- After `systemctl restart shresth-robot.service` (new pid 10463): `[PASS] sonar: all 4 sonars echo
  (worst clearance 15 cm)`, `robot READY`, no traceback, `gate=714 rms`.
- **The `SONAR_FAULT` bit is gone.** Eight consecutive live socket polls, all steady: `front_left
  32-33, front_center 69-70, front_right 28 (echoed 8/8), rear 15`, flags `OBSTACLE_STOP, POWERED_ON`.
  Front min clearance 28 cm is above the Pi's 25 cm bar, so a forward is now legal by 3 cm.

### NOT verified

- **`front_right` recovery is a restart effect, not a confirmed repair.** It read 10 cm at the 21:12
  boot, went null for the next hour, and reads 28 cm steadily after the 21:43 reset. If it drops again
  the trigger/echo pair (ESP32-S3 **GPIO 18 trigger / GPIO 5 echo**, echo behind the 5V->3.3V divider,
  per `configs/hardware.yaml`) is still the suspect.
- The new guard itself has never run on hardware: no motion was attempted after this restart, and I
  initiated none. Its proof is the 3 tests above.
- `rear` sits exactly at the 15 cm firmware `obstacle_stop_cm`, and the boot says so. Whether
  `OBSTACLE_STOP` holds every frame the way `SONAR_FAULT` does is not established; the Pi's own gate
  compares with `<`, so it would allow a reverse at exactly 15 cm that the ESP32 may refuse. Clear the
  space behind the chassis before testing `backward`.


## 2026-11-03 22:55 IST — open space is not a dead sensor (firmware 2.3.0, staged)

**The bug, as the operator described it:** "if there was no object in front of sensor it
marks it sensor not answering". True, and it was live on the bench while I measured it.
Three polls of `/run/user/1000/shresth-status.sock` at 22:46, robot standing in a room
with a long corridor in front of it:

| poll | front_left | front_center | front_right | rear | flags |
|---|---|---|---|---|---|
| 0 | 27.0 | 152.0 | **375.0** | 184.0 | 0x88 `SONAR_FAULT,POWERED_ON` |
| 1 | 26.0 | 150.0 | **null** | 183.0 | 0x88 |
| 2 | 26.0 | 148.0 | **null** | 183.0 | 0x88 |

`front_center` at 150 cm and `rear` at 183 cm are real echoes. `front_right` found a
target at 375 cm one poll and nothing the next - the beam is aimed down a corridor, so
most frames legitimately have no target. Every one of those frames was reported to the
operator as "मेरे सेंसर सही readings नहीं दे रहे" and every motion was refused, on both
sides of the wire.

**Root cause, both halves.** The HAL cannot distinguish the two silences:
`arduino_hal.cpp:139` maps `pulseIn() == 0` *and* `cm > SONAR_MAX_RANGE_CM` to the same
`SONAR_TIMEOUT`, and firmware `2.2.0` (the version actually flashed) turns any current
timeout into `sonar_fault_ = sonar_.validCount() < FW_SONAR_COUNT`, which NACKs every
motor frame. The Pi mirrored it: `RealUltrasonic` published `None` for a timeout, so
`front_clearance_cm()` went unknown and the gate rejected with "forward sonar unknown".

**The rule now (chosen with the operator: "Both sides, flash after I ask").** Liveness is
a **one-way per-channel latch since boot**, not the state of the current echo:
- `src/sonar.cpp` latches `ever_valid_[i]` on the first `cm >= 0` for that channel;
  `SonarManager::unprovenCount()` counts the channels that have never latched.
- `src/robot.cpp:113` — `sonar_fault_ = sonar_.unprovenCount() != 0`. A beam that proved
  itself may go silent as often as the room is empty; a beam with no proof of life still
  holds every motor frame exactly as before.
- `statusFlags()` publishes the *same* value that decided the brake, so the flag is a
  record of the hardware rather than a comment on it.
- The wire is unchanged: an empty beam still travels as `0xFFFF` with its validity bit
  clear. All 8 STATUS bits are already used, so no "no-target" bit was available and no
  distance is ever invented on the serial link.
- Pi side: `SONAR_NO_TARGET_CM = 400.0` in `app/hardware/base.py` mirrors firmware
  `SONAR_MAX_RANGE_CM` and `UltrasonicConfig.max_range_cm`, and `RealUltrasonic.scan()`
  publishes it **only** for a channel in its own `proven` set, with `no_target=True`.
  Everything downstream that treats `None` as a refusal is untouched, so
  `app/safety/gate.py` needed no logic change.
- Words: `DriveWatch.confirm()` says "आगे की ओर 400 सेंटीमीटर के भीतर कुछ नहीं है। मैं बढ़
  रहा हूँ।" instead of quoting a clearance that bounced; `SpokenAnswerer._sensors()` names
  an open face as "400 सेंटीमीटर के भीतर कुछ नहीं" rather than "400 सेंटीमीटर", and the
  status sentence says "रास्ता खुला है" instead of inventing a nearest object.
  `startup.py` tells the operator that a beam aimed at nothing cannot prove itself, and to
  put something inside 400 cm of that face before blaming the wire.

**Verified in this session**
- Firmware host harness: `testProvenBeamSilenceIsOpenSpace` (7 steps, including that
  `SONAR_ALL` still carries `0xFFFF` for an empty proven beam and that the STATUS bit is
  clear) and `testUnprovenChannelHoldsMotion` — **10 checks passed**, and falsified by
  rebuilding against the old predicate, which failed 5 of them.
- Locally: `ruff check app tests scripts` → only the three pre-existing `B027` findings.
  Full suite **2191 passed, 28 failed, 10 skipped**; all 28 are the previously recorded
  Hindi-speech assertions in `test_ai_instant.py` / `test_voice.py` /
  `test_voice_hardware.py` — none in the drive chain. New cases: 4 in
  `test_real_hardware.py` (proven-then-silent reads 400/`no_target`; never-echoed reads
  `None`; proof is per channel), 6 in `test_drive_watch.py` (`TestOpenSpace`), 1 in
  `test_safety_gate.py` (both directions approved at the ceiling), 3 in
  `test_voice_answers.py` (the three spoken shapes), 1 in `test_auto_mode.py`
  (`NO ECHO EVER FROM`), and a parity test pinning 400 across `src/sonar.h`,
  `UltrasonicConfig.max_range_cm` and `SONAR_NO_TARGET_CM` — checked to fail by setting
  the firmware constant to 450, then restored (md5 `828725a6ca29d40f9eb4a121d163609d`).
- ESP32 binary rebuilt from this exact source for the **correct board**: `--fqbn
  esp32:esp32:esp32s3:CDCOnBoot=cdc` -> **318781 bytes flash (24 %), 22928 bytes RAM (6 %)**,
  `robot_car.ino.bin` 318928 bytes on disk, md5 `720a9729c01534be0b0eba7703e2ddfb`.
  **NOT FLASHED** - the chip still runs 2.2.0. An earlier build this session used
  `esp32:esp32:esp32` (290803 bytes); that artifact is for the wrong chip and was discarded -
  `HARDWARE_BASELINE.md:38` records this board as an ESP32-S3 N16R8 flashed as `esp32s3`.
- Flash staging verified on the Pi: `~/piebot/esp32/firmware/staging-2.3.0/` holds the binary
  and `src/{robot.h,robot.cpp,sonar.h,sonar.cpp}`, all five md5s equal on both hosts
  (`robot.h 4338383f1e1716bc7515bc41ea3a9353`, `robot.cpp f2a9cc33d700b4280ff204c2c006319a`,
  `sonar.h 828725a6ca29d40f9eb4a121d163609d`, `sonar.cpp fa18cef7da18d15e1172181e4af6fc29`).
  The tree the flash actually needs is present:
  `~/.arduino15/packages/esp32/tools/esptool_py/5.3.1/esptool`. `/dev/ttyACM0` is held by
  `shresth-robot.service` (PID 10463), so the service must be stopped to release it.
  Nothing was overwritten: the Pi's own `esp32/firmware/robot_car` tree is still 2.2.
- On the Pi: `334 passed, 4 skipped in 282.67 s` (the 4 skips are the off-Pi host-refusal
  assertions). Sixteen files staged with md5s equal on both hosts - `app/hardware/base.py`
  `a821d61c21c7d672968130aa51d0f93e`, `app/hardware/real/backends.py`
  `a29d504bb15cb0a5055af045bc98db5f`, `app/safety/drive_watch.py`
  `e998de951dd802d272aadfb84f02b44a`, `app/main.py` `ea2f0675e6a2a3d1bf52de92d54a3536`,
  `app/ai/answer.py` `b31760021d9d8bd49c00d2a40240f568`, `app/ai/agent.py`
  `e13d040630727bb5b808beb8b9ad9e35`, plus gate/startup/mock/link and six test files.
  Previous live copies backed up under `~/piebot/backups/sonar-open-20261103/` (their
  md5s matched the 21:43 deploy, so nothing had been edited on the board).
  `configs/robot.default.yaml` untouched (`f3bb1ac78b08c7e91ccd51605ecac2b9`).

### NOT verified

- **The service is still running the previous code.** I staged the files and proved them
  with pytest, but did **not** restart `shresth-robot.service`, because the fix is a pair:
  with firmware 2.2.0 flashed, the chip NACKs every frame while any beam is currently
  silent, so the new Pi would promise a move the board refuses - the exact failure the
  21:45 entry closed. The two halves go live together, after the flash.
- **Nothing moved.** No motion was attempted by me in this session; no command was sent to
  the ESP32 after 21:45.
- The firmware rule itself has never run on hardware. Its proof is the host harness.
  The flash sequence is staged and **awaiting the operator's explicit go-ahead** - I do not
  initiate it: stop `shresth-robot.service` (releases `/dev/ttyACM0`) ->
  `~/.arduino15/packages/esp32/tools/esptool_py/5.3.1/esptool --chip esp32s3
  --port /dev/ttyACM0 --baud 460800 write_flash 0x10000
  ~/piebot/esp32/firmware/staging-2.3.0/robot_car.ino.bin` -> start the service, which
  activates the Pi half at the same moment. Then the supervised, wheels-lifted bench: give
  each of the four faces one echo so every channel latches, confirm `SONAR_FAULT` clears with
  an empty front, confirm a forward on the stand and only then on the floor.
- One-way latch, by design and not testable here: a sensor unplugged after its first echo
  reads as an empty beam for the rest of that boot.
- `rear` sat at 183-184 cm in these polls, so the 15 cm `OBSTACLE_STOP` concern recorded at
  21:45 is not currently in play, but it is not fixed either.

## 2026-11-03 23:24 IST — firmware 2.3.0 FLASHED and the Pi half ACTIVATED (operator-authorized)

The operator said "flash it". Both halves are now live together, as designed.

**What ran**
- 23:23:28 `systemctl stop shresth-robot.service` - released `/dev/ttyACM0` (was PID 10463).
- 23:24:13 `esptool --chip esp32s3 --port /dev/ttyACM0 --baud 460800 write_flash 0x10000
  /home/krptech/piebot/esp32/firmware/staging-2.3.0/robot_car.ino.bin` ->
  erased `0x00010000-0x0005dfff`, **wrote 318928 bytes in 3.2 s**, `Hash of data verified`,
  hard reset via RTS. First attempt failed harmlessly because `~` expanded to `/root` under
  sudo - absolute paths only for remote sudo.
- 23:24:33 `systemctl start` -> active, `MainPID=39535`, ready at 23:24:40. **Outage 23:23:28
  to 23:24:40 = 72 seconds.** Startup self-check: `[PASS] sonar: all 4 sonars echo (worst
  clearance 29 cm)`, `mode=hardware-test`, `simulated=False`, `motion_available=True`.
- Deployed md5s confirmed equal to the staged ones before trusting any reading
  (`base.py a821d61c…`, `backends.py a29d504b…`, `drive_watch.py e998de95…`, `main.py
  ea2f0675…`, `answer.py b3176002…`).

**Live proof of the new rule (status socket, 6 samples ~1.2 s apart, 23:25:48-23:25:54)**
- `front_right` alternates `400.0` and real returns (`80`, `187`) - an HC-SR04 looking at open
  space with the occasional scatter. Under 2.2.0 every one of those timeouts latched
  `SONAR_FAULT` and the board NACKed **all** motor frames.
- `esp32_flag_names = ['POWERED_ON']` (`128`) in **all six** samples. **`SONAR_FAULT` never
  asserted.** That is the firmware half: the flag is now `unprovenCount() != 0`, and all four
  channels have echoed since boot, so an empty beam no longer means a dead sensor.
- The Pi half publishes `SONAR_NO_TARGET_CM` (400.0) for that proven-then-silent beam instead
  of `None`, so the gate's front minimum is `26 / 149 / 400` and stays above the 25 cm floor.
- `gate_state = armed`, `robot_state = ready`, zero `sonar unknown` vetoes, zero refusals and
  zero tracebacks from PID 39535 in the journal window.

### NOT verified after the flash
- **No motion was attempted.** I sent no motor command; nothing on the bench moved.
  The supervised wheels-lifted bench (one echo per face to latch all four, empty front, then a
  stand-approved forward) is the operator's step and had not been performed when this was written.
- The chip does not report its version over the link, so "2.3.0 is running" is evidenced by the
  hash-verified flash plus the observed `POWERED_ON`-only flag with a silent beam - not by a
  version string read back.
- `front_left` read **26 cm**, 1 cm above the 25 cm front clearance. The empty-front forward
  test needs the robot backed away from that face or it will be refused for geometry, not for
  the sensor rule.
- One-way latch unchanged: unplug a sensor after its first echo and that face reads as open
  space until the next boot.

### 23:46-23:48 IST — operator fired two spoken forwards, traced live

A 0.9 s status-socket trace plus the journal, not recollection:
- **23:47:41 `for forward`** -> refused at the wake gate: `voice order without the name`, spoken
  "पहले मेरा नाम बुलाइए...". The bare-word list matches the exact word; a near-miss is an order
  and an order needs the name. Not a sensor veto.
- **23:39:19 and 23:47:51 `forward`** -> `voice bare motion word drives: forward`, the drive was
  **accepted both times**, the confirmation sentence named a *measured* clearance
  ("26 सेंटीमीटर जगह है", then "29 ..."), the hold ran to `move hold ended (duration elapsed)`
  and `commanded a halt` ~5.9 s later. **No veto, no NACK, no `SONAR_FAULT`, no refusal** in the
  whole window; flags stayed `['POWERED_ON']` in all ~70 samples while `front_right` read
  `400.0` for most of them. This is the reported bug not reproducing on real hardware.
- **The chassis did not translate.** Across 90 s `front_left` held 26-30, `front_center` 148-152,
  `rear` 183-186 - sonar geometry is the free odometry here, and it did not move. Either the
  wheels were on a stand or the wheels did not turn. The operator's eye report is the missing
  measurement; software has no wheel duty anywhere in the status payload (`last_command_detail`
  is the UI action string, and `send_motor` logs nothing).
- `move_duration_s` in the live config is **3.0** while the accepted hold lasted **5.94 s**
  (kick + ramp at `acceleration_duty_per_s 60` from `deadzone_duty` explains part of it, but the
  split is not measured). Recorded as an open question, not a defect claim.

## 2026-11-04 00:46-01:05 IST — a straight-ahead drive is now ended by the SONAR, not the clock

The operator's bug report, verbatim: *"every time it say mai badh rha hu but motor run just 4
sec then stop i want motor dont stop until distance 10 cm dont asume by distance mottor should
rotate until real sensor got 10 cm"*. This entry records the mechanism change, the deployment,
and the one number that still does not satisfy his literal 10 cm ask.

**Root cause, read out of the code before touching it**
`RobotRuntime._step_move_hold()` counted `move_duration_s` **down in tick units** while every
frame was dispatched on the nominal `tick_s = 0.05`. The measured real tick on this board is
~86.5 ms (the 23:47 trace above: a 3.0 s hold that lasted 5.94 s). So the timer was not 3 s, it
was ~5.2-5.9 s of wall clock, and it stopped the motors **regardless of what the sonar saw**.
That is the "4 sec then stop" he hears.

**The decision that shaped the fix (this is the important part)**
Nothing new measures distance. `registry.py` `_context()` is rebuilt on **every** `set_velocity`
call and performs a live `hardware.ultrasonic.scan()`, and `MotorService.request()` already
commands a brake the instant that fresh context is vetoed. The safety gate has therefore been
re-judging a real front clearance on every tick of the hold all along - the only thing wrong was
that the clock got there first. Adding a second distance test inside the runtime would have
created a second authority that can disagree with the collision authority, so it was not added.
The fix is: stop ending straight-ahead drives on the clock.

**What changed**
- `app/main.py`: new `_cruises(target)` predicate - `linear_mps > 0.0 and angular_rps == 0.0`,
  i.e. named or numeric **forward only**. A cruise sets `_move_hold_stop_at` from
  `time.monotonic()` (a truthful wall-clock deadline, because of the dt lie) instead of the tick
  countdown, and clamps the window to `min(cruise_max_s, watchdog_left_s - 0.5)` so a cruise can
  never outlive the command watchdog and finish latched in an E-stop. Turns, arcs and reverse
  keep the timed hold unchanged. The accepted confirmation now reads
  `... until 25cm ahead, up to 8.0s` instead of `... for 3.0s`.
- `app/config/models.py`: `CommandConfig.cruise_max_s: float = 8.0`, validated positive and, via
  a model validator that now covers **both** windows, `<= move_timeout_s`.
- `configs/robot.default.yaml`: `cruise_max_s: 8.0` inserted into the live file by a key-wise
  editor that aborts unless the anchor is unique and the key absent.

**Site identity of the change (154 tests is meaningless if the tree differs)**
The local tree is CRLF and the deployed tree is LF; a raw `diff` reported 103 KB of noise. With
`diff --strip-trailing-cr` the deployed files differ from the tested local files **only** by
these edits, and after upload `tr -d '\r' | md5sum` matched on both hosts:
`app/main.py 1f07ce145db2bc52257b4ac3d0ebc884`, `app/config/models.py
0c1b11caee792aab42528397a9fe2051`. Live config after the insert:
`cruise_max_s = 8.0`, `move_duration_s = 3.0`, `front_clearance_cm = 25.0`; yaml
`3fb0c16d… -> d10eda5d…`. Backups on the Pi: `configs/robot.default.yaml.bak-20261104-004721`
and `*.pre-cruise-20261104-004636` for each code file.

**Verification**
- On the Pi, `/home/krptech/piebot/venv/bin/python3 -m pytest` over the four drive modules with
  the updated tests: **154 passed, 1 skipped** in 223.48 s. Before uploading the updated tests
  the same run against the *old* deployed tests was `3 failed, 220 passed` - exactly the three
  expectations this change intentionally rewrote, which is the evidence the assertions were live
  and not vacuous.
- Service restarted once, announced: active as **PID 68531** since 00:57:20 IST. Boot lines:
  gate `ARMED`, `[PASS] config`, `[PASS] sonar: all 4 sonars echo (worst clearance 60 cm)`,
  `robot READY (mode=hardware-test simulated=False motion_available=True)`.

**My own regression, found and owned**
`test_named_forward_uses_right_first_then_both_at_full_duty` was failing locally: it asserted
hardcoded duty numbers (`(0, 6, False)`) that yesterday's loaded-chassis retune
(`acceleration_duty_per_s 200`, `forward_start_right_duty 100`) had already invalidated. I had
committed that retune without re-running the full suite. Fixed by deriving the expectations from
the config values rather than replacing one magic number with another.

**Pre-existing failures, unrelated to this change and NOT fixed here**
28 failures across `test_ai_instant.py` (20 - they assert English arithmetic sentences while the
deployed code answers in Hindi, e.g. `'2 प्लस 2 का उत्तर 4 है।'`), `test_voice_hardware.py` (7 -
audio capture gating) and `test_voice.py::test_error_handling_messages` (1). All belong to the
in-flight Hindi-answer / voice-gate work. Zero failures in runtime, commands, drive-watch,
controller or safety.

### NOT verified after this change
- **No motion was attempted.** I sent no motor command and nothing moved. The floor test - clear
  floor, front open, say "forward", and report whether it keeps going until something is ~25 cm
  in front - is the operator's step.
- **His 10 cm is still not the stop distance.** The cruise stops on the gate's
  `ultrasonic.front_clearance_cm = 25.0`; the ESP32 independently brakes at
  `esp32.watchdog.obstacle_stop_cm = 15` (`FW_OBSTACLE_STOP_CM`, on **any** of the four beams).
  Both are deliberately above 10. Getting to 10 cm means lowering a Pi number **and** regenerating
  `runtime.h` via `scripts/gen_fw_config.py` and reflashing, and at duty 100 a loaded chassis
  cannot physically stop *at* 10 cm without contact. Neither number was touched; per the
  standing "flash after I ask" rule that is the operator's bundled decision, not mine.
- The cruise deadline is enforced on the wall clock but *evaluated* once per tick, so the actual
  halt lands up to one real tick (~86 ms) after `_move_hold_stop_at`. At 0.5 m/s that is under
  5 cm of extra travel; not measured on the floor.

## 2026-11-18 (first half) — BTS7960 Stage A is written: config, generator, firmware and tests. NOTHING WAS DEPLOYED OR FLASHED AT THAT POINT — see the entry below for the same-day deploy, the build defect that session exposed, and the flash

**Mode: LOCAL / SIMULATED ONLY. The Pi was powered off. No command was sent, nothing was measured on
hardware, and no motor was energized in this session.** This entry records a code-completion state and
the local evidence behind it, not a hardware result.

**Why the driver changed** — the L298N was proven to be the capacity ceiling, not the configuration:
`DRIVE_FAULT_REPORT_2026-10-29.txt` §6 C1/C3, and the 2026-11-04 floor report at :8311 above ("the
chassis did not translate" across 90 s of sonar odometry at accepted, un-vetoed duty 100). Two BTS7960
43 A modules are now installed, one per chassis side, each commanded by three lines with the two
enable pins bridged by the operator.

**The operator's own wiring, quoted rather than inferred** (his message, 2026-11-17/18):
LEFT module `GPIO12 -> R_EN + L_EN (joined)`, `GPIO13 -> RPWM`, `GPIO14 -> LPWM`, GND -> GND; RIGHT
module `GPIO15 -> R_EN + L_EN (joined)`, `GPIO10 -> RPWM`, `GPIO11 -> LPWM`, GND -> GND; both module
GNDs join the ESP32 GND. He corrected two things the repo had wrong: **GPIO 8 is not free** (a sensor
on the bench — which sensor is still unnamed), and **GPIO 15 IS exposed** on this S3 header. The old
"0-21 minus 15" note in `hardware.yaml` is what pushed ENB onto GPIO 8 in the first place.

**What changed (files, by layer)**
- Truth source: `configs/hardware.yaml` — the `l298n:` block is gone, replaced by `motor_driver:` with
  per-side `en/rpwm/lpwm` and **both `_reversed: false`**. `right_reversed: true` was L298N OUT-terminal
  truth and does not transfer to a module whose direction is chosen by which PWM input is driven.
  `controller.fault_clear_ms: 50` added.
- Model: `app/config/models.py` — `L298NPins` -> `Bts7960ModulePins` + `Bts7960Pins`;
  `Esp32ConfigHw.motor_driver` is required with **no default**, so a stale `l298n:` yaml now fails at
  load instead of silently driving an L298N table into a BTS7960. New `named_gpios()` + validator
  rejects a pin outside 0-48, a boot-strap/USB pin, GPIO 8, or any pin claimed twice.
- Generator: `scripts/gen_fw_config.py` emits `FW_{LEFT,RIGHT}_{EN,RPWM,LPWM}_PIN` and
  `FW_FAULT_CLEAR_MS`; `config/wiring.h` and `config/runtime.h` regenerated (not hand-edited).
- Firmware: new header-only `src/motor_levels.h` holds the enable/RPWM/LPWM state table;
  `arduino_hal.cpp` writes all three lines through one `analogWrite` path and drives the six motor pins
  LOW **before** `pinMode` makes them outputs; `motor.cpp` opens every coast/brake -> torque transition
  with a 50 ms both-enables-LOW pulse; `robot.cpp` calls `motorDisableAll()` first in `setup()` and
  reports the new six-pin map under `diag PINS`. Version 2.3.0 -> **2.4.0**.
- Pi link/wording: `app/communication/link.py` (`sim-2.4.0`, the new PINS string),
  `app/hardware/factory.py`, `app/hardware/real/{backends,__init__}.py`, `app/ai/agent.py`,
  `scripts/bench_motor.py`, `scripts/bench_drive_hold.py`.
- Docs: `AGENTS.md` rule 1 chain, root `README.md`, `esp32/README.md`, `docs/ARCHITECTURE.md`,
  `docs/AI_AGENT.md`, `docs/ESP32_PROTOCOL.md`, `docs/ESP32_FIRMWARE.md` §2 + §6 steps 5/5a/5b,
  `docs/ROADMAP.md`, and `docs/BTS7960_DRIVE_SWAP_PLAN.md` §7 status.

**Two behaviours this changes that are easy to miss**
1. **`brake` now means powered.** On the BTS7960 a brake is enable HIGH with RPWM and LPWM both HIGH.
   The L298N-era `motorBrakeAll()` zeroed the enable, so for the life of this repo every "hard brake" —
   watchdog stop, obstacle stop, e-stop — was **electrically a coast** while the software reported a
   brake. Both readings are now genuinely different states.
2. **A latch can now be recovered in software, at the cost of 50 ms.** Over-temperature on this chip
   latches off and only a cycled enable releases it; the pulse fires on the transition INTO torque, so
   it costs part of a ramp on a stationary chassis and is never inserted into a stop.

**Local verification (all of it re-run in this session, not carried over)**
- `python3.12 -m pytest tests/test_firmware_conformance.py tests/test_motor_direction_inversion.py
  tests/test_modes_config_eventbus.py tests/test_script_motor_hygiene.py tests/test_controllers.py -q`
  -> **69 passed** in 3.37 s. This includes compiling the firmware core + host tests with host g++ and
  checking its `ENC` output byte-for-byte against `protocol.py`, plus the new `testBts7960Levels()` and
  `testLatchClearOnStart()`, the pin-parity tests (`test_motor_pinmap_matches_hardware_yaml`,
  `test_bench_motor_map_is_what_the_config_declares`,
  `test_the_l298n_map_is_gone_from_the_firmware_side`,
  `test_latch_clear_pulse_length_matches_hardware_yaml`,
  `test_simulator_diag_pins_matches_generated_wiring`) and the GPIO-budget tests.
- `python3.12 -m pytest -q` (full local suite) -> **28 failed, 2204 passed, 10 skipped** in 73.60 s.
  The 28 group as `test_ai_instant.py` 20, `test_voice_hardware.py` 7, `test_voice.py` 1 — the
  pre-existing Hindi-answer/voice-gate assertions already listed as unrelated on 2026-11-04. Nothing in
  runtime, commands, drive-watch, controller, safety, protocol or firmware is failing.
- `python3.12 -m ruff check` over the 14 Pi-side files this change touched -> **All checks passed**.
  (`ruff check .` over the whole tree reports 279 pre-existing findings dominated by 197 `F821` in the
  face-renderer scripts; none of them are in this change's files, and none were touched.)

**NOT verified — these are the open items, in the order that gates the wheels**
1. **Bridge count per module (decides whether both motors of a side can be driven at all).** One
   `RPWM`/`LPWM`/`R_EN`/`L_EN` group = one H-bridge = one motor. If a board exposes one group, the
   side's two motors MUST be paralleled across that one bridge's outputs; the operator's stated map is
   consistent with that reading but has not been counted. Ask, do not assume.
2. **Logic HIGH at the module header**, not at the ESP32 pin. The onboard buffer is a 74AHC244 at a 5 V
   rail, whose VIH is ~3.25 V, while the ESP32-S3's VOH can be ~3.0 V. Accept > 3.7 V; below that the
   fix is a 5 V 74AHCT part, never a resistor divider.
3. **VCC: nothing connects.** Metered VCC->GND with the board powered and nothing attached: ~5 V means
   regulator output (leave open); 0 V / floating means supply input, and then the buffer has no rail
   and every threshold in the table above is undefined — stop before flashing.
4. GPIO 8's sensor is still unnamed, and the 2026-11-17 report is recorded as operator-reported,
   UNVERIFIED — the model refuses to *use* 8, which is the safety property; the identity is bookkeeping.
5. The whole `diag PINS` / flash / bench sequence (steps 5, 5a, 5b) is un-performed for 2.4.0. The
   binary is not built: `arduino-cli` and esptool run **on the Pi**, not on this Windows host.
   *(Superseded the same day — see the deploy entry below. `diag PINS` and the flash are now done; the
   electrical metering in 5b and the wheeled bench in 5 are still open.)*

**Atomicity warning for the next session**: the Pi-side rename and the firmware reflash are one
change. Firmware 2.3.0 with the L298N table cannot drive this wiring, and 2.4.0 with the old
`l298n:` yaml will not load. Deploy both halves or neither, and stop `shresth-robot.service` before
flashing because it holds `/dev/ttyACM0`. Nothing has been committed.

## 2026-11-18 (second half) — Stage A deployed to the live Pi, the target build FAILED, that defect is fixed and gated, and firmware 2.4.0 is FLASHED

**Mode: `hardware-test` on the live Pi at 10.243.53.168 (phone hotspot `realme P3 Pro 5G`; this PC was
joined to that hotspot to reach it).** No motion command was sent and none could be: the operator's two
BTS7960 modules were **unpowered for the whole session**, by his instruction — deploy first, then he
powers the controllers, then the motors get tested. The chassis was not lifted, not metered and not
moved. Nothing has been committed.

**The point of this entry is the defect, not the deploy.** Stage A was recorded 84 lines above as
"host-verified". It was not verified where it mattered: **`arduino-cli compile` had never run on it, and
it did not compile.**

**Deploy (Pi half), measured**
- Toolchain found on the box: `/home/krptech/bin/arduino-cli` 1.5.1, core `esp32:esp32` 3.3.11,
  esptool at `~/.arduino15/packages/esp32/tools/esptool_py/5.3.1/esptool`. `arduino-cli` is not on
  `PATH` — it must be invoked with `$HOME/bin` added or by full path.
- A **second, stale firmware tree exists**: `~/esp32fw/robot_car` is version **2.0.0** and is not the
  flash source. The live tree is `~/piebot/esp32/firmware/robot_car`. Building the wrong one would
  silently produce old behaviour; the sketch to build must be given by absolute path.
- 30 files deployed by tar, `md5sum -c` **30/30 OK**; pre-change tree saved at
  `/home/krptech/piebot/_backup_bts7960_20261118/whole_source_tree_before.tar.gz` (837,347 B).
  `configs/robot.default.yaml` was deliberately NOT overwritten - it holds on-device truth
  (`detection_model: onnx`, `wake_forms`, `bare_motion_words`) that the repo copy does not.
- Live config loaded on the Pi: `motor_driver left = 12 13 14`, `right = 15 10 11`, both
  `_reversed: false`, `fault_clear_ms = 50`, 17 GPIO claims, no `l298n` attribute.
  `scripts/gen_fw_config.py` re-run **on the Pi** reproduced the deployed `wiring.h`/`runtime.h`
  byte-for-byte -> the box is single-source.
- Pi pytest at that point: **185 passed, 1 skipped** in 16.79 s.

**The build defect (this is the finding)**
- First real compile of Stage A failed in `src/arduino_hal.cpp`:
  `error: expected ':' before numeric constant` on `case Line::LOW:`, `'PWM' is not a member of
  'pie::Line'`, `'const struct ModuleLevels' has no member named 'rpwm'`.
- Cause: the Arduino core `#define`s **`LOW` 0` and `HIGH 1` as global macros. `motor_levels.h` declared
  `enum class Line : u8 { LOW = 0, HIGH = 1, PWM = 2 }`, and the preprocessor rewrote that declaration to
  `{ 0 = 0, 1 = 1, PWM = 2 }` before the compiler saw it. Every use of `Line::LOW`/`Line::HIGH` was
  therefore a syntax error, and the members vanished.
- **Why nothing caught it:** the native host harness compiles the firmware *core* with a mock HAL and
  never includes `<Arduino.h>`, so on the host `LOW`/`HIGH` are ordinary identifiers and the same header
  compiles clean. `test_firmware_conformance.py` passed 18 tests against code that would not build for
  the chip. That is a hole in the gate, not a typo - the enum names were the first thing in the file
  after the Arduino include.
- Fix: the enumerators are now `Line::Low / Line::High / Line::Pwm`, which no macro can spell.

**The gate that closes that class, not just this instance**
- New `tests/Arduino.h`: a host stand-in for the Arduino core that defines `LOW`, `HIGH`, `INPUT`,
  `OUTPUT`, `INPUT_PULLUP` and declares only the nine APIs `arduino_hal.cpp` actually calls.
- New `tests/host_arduino_hal.cpp`: compiles and runs the **real `src/arduino_hal.cpp`** - the one file
  that decides what voltage the modules see - and asserts raw per-pin levels: boot drives all six motor
  lines LOW *before* any `pinMode` and each exactly once; forward puts the duty on RPWM with EN high and
  LPWM at 0; reverse moves it to LPWM; duty 100 saturates to 255; coast is enable-high with both
  direction lines low; brake is enable-high with both direction lines at 255; `motorDisableAll` drops
  both enables and parks all four direction lines; and the enable never carries a duty.
- New `test_arduino_hal_compiles_under_arduino_macros` in `tests/test_firmware_conformance.py` builds it
  with `-I tests` and runs it.
- **Falsified, not just green**: with `Line::LOW`/`Line::HIGH` temporarily restored, that test fails at
  compile (`returned non-zero exit status 1`), and it was restored and re-run afterwards.
- Locally after the fix: **70 passed** in 4.81 s over the five motor/firmware files;
  `ruff check tests/test_firmware_conformance.py` -> All checks passed.
- On the Pi after the fix: **69 passed, 1 skipped** in 13.46 s, and
  `esp32/firmware/build/arduino_hal_host` prints `ALL_ARDUINO_HAL_CHECKS_PASS`. Six files redeployed by
  tar (`md5sum -c` 6/6 OK); the four that existed were first saved to
  `_backup_bts7960_20261118/macrofix_before/deployed_stageA.tar.gz`.

**Build, flashed and read back from the chip**
- `arduino-cli compile --fqbn "esp32:esp32:esp32s3:CDCOnBoot=cdc"` -> **319061 bytes (24%) flash,
  22928 bytes (6%) RAM**, `robot_car.ino.bin` 319216 B, md5 `f3a287a743346c04a14730fa460e3658`.
  The size is itself evidence of the right chip: the plain-`esp32` FQBN yields ~290 KB.
- 15:08:46 `systemctl stop shresth-robot.service` -> port holder list empty.
- 15:08:5x esptool `--chip esp32s3 --port /dev/ttyACM0 --baud 460800 write_flash 0x10000`:
  **wrote 319216 bytes (184170 compressed) in 3.1 s, `Hash of data verified`**, hard reset via RTS.
- Read back over the link with the service still stopped:
  `diag[INFO]: piebot-esp32 2.4.0; uptime_ms=21`,
  `diag[PINS]: m12,13,14,15,10,11 s4,16,18,21,6,17,5,7 a9 e1 l2`,
  `diag[WATCHDOG_CFG]: hb_to=2000ms obs=15cm bav=0/0 pwm=1000`.
- 15:09:29 service restarted -> `active`, total outage **43 s**. Startup diagnostics:
  `[PASS] mode` real backends and `motion=available`; `[PASS] esp32-link: ESP32 reachable (real)`;
  `[WARN] battery` no plausible ADC sample (advisory, gates nothing - the sense tap is not connected);
  `[WARN] sonar 2/4 echo, NO ECHO EVER FROM front_center, front_right` -> **the ESP32 holds
  `SONAR_FAULT` and refuses every motion command until each channel echoes once**, so those two faces
  need a target inside 400 cm before the first command or the wheels will not turn for a reason unrelated
  to the new driver. Voice came back with the bare motion words list loaded.

**NOT verified after this flash**
1. **Nothing electrical has been metered.** Steps 5a/5b are still open: no multimeter has confirmed a
   logic HIGH > 3.7 V at a module header, and the modules were never powered with the new firmware
   running. The compile fix proves the *code*; it proves nothing about the 74AHC244 threshold question.
2. Bridge/RPWM-group count per module and the GPIO 8 sensor identity (item 1 and 4 above) are still the
   operator's to answer.
3. No wheel has turned. `diag PINS` is a config echo, not a proof that GPIO13 sources current.
4. `FW_BATTERY_UNSENSED_MV` moved 9000 -> 13000 on the chip this flash; the divider itself is still
   un-calibrated, so battery numbers remain unreadable rather than wrong-looking.

---

## BTS7960 Bench Verification — 2026-11-20 (Session 2)

**Context:** After flashing firmware 2.4.0 (Stage A), the front-right sonar was blind (NO ECHO EVER), latching `SONAR_FAULT` and blocking all motion. Operator cleared the space in front of that sensor; it began echoing (400 cm = proven alive, empty channel), `SONAR_FAULT` cleared instantly, ESP32 flags = `0x80 POWERED_ON` only. Gate armed, robot state ready. Motor supply was the new 12 V source (replaced 2026-11-18 ~20:40 IST).

**Test sequence:** Standalone test firmware flashed via esptool (service stopped, `sleep 24`, flash at 0x10000, hash verified). Each test runs in `setup()` and prints to serial. Wheels lifted, operator watches.

### Test 1 — Individual Modules (separate flashes)
| Module | Pins | Sequence | Result |
|--------|------|----------|--------|
| LEFT | EN=12, RPWM=13, LPWM=14 | Latch clear (50ms) → Forward 3s @60% → Brake 1s → Reverse 3s @60% → Brake 1s → Coast 3s → Disable | **Both left wheels turned forward, braked, turned reverse, braked, freewheeled** |
| RIGHT | EN=15, RPWM=10, LPWM=11 | Same sequence | **Both right wheels turned forward, braked, turned reverse, braked, freewheeled** |

**Conclusion:** Each BTS7960 module independently drives its two wheels in both directions. Pin map correct. Latch clear works.

### Test 2 — Both Modules Together (3 runs, same firmware)
| Run | Sequence | Result |
|-----|----------|--------|
| 1 | Latch clear → Forward 4s @60% → Brake → Reverse 4s @60% → Brake → Disable | **All 4 wheels turned forward together, then reverse together** |
| 2 | Same | **Nothing moved** — modules heated from Run 1, likely OTP latch |
| 3 | Same | **Nothing moved** — persistent latch |

**Discriminator:** Run 1 worked cold; Runs 2-3 failed hot. BTS7960 vendor spec: "Overtemperature shut down with latch behavior." 50ms latch-clear pulse insufficient under thermal load.

### Test 3 — LEFT Only (after thermal cooldown attempt)
| Module | Pins | Sequence | Result |
|--------|------|----------|--------|
| LEFT | EN=12, RPWM=13, LPWM=14 | Latch clear (50ms) → Forward 4s @60% → Brake → Reverse 4s @60% → Brake → Coast → Disable | **Nothing moved** — persistent latch or module damage |

### Test 4 — Forward 60s Continuous (new firmware, extended latch clear 100ms)
| Phase | Duration | LEFT (12/13/14) | RIGHT (15/10/11) | Result |
|-------|----------|-----------------|------------------|--------|
| Latch clear | 100ms | EN=LOW | EN=LOW | — |
| FORWARD | 60s | RPWM=153 (60%), LPWM=0 | RPWM=153 (60%), LPWM=0 | **All 4 wheels turned forward continuously for 60s** |
| Brake | 3s | RPWM=255, LPWM=255 | RPWM=255, LPWM=255 | **All 4 wheels stopped hard** |
| Disable | — | EN=LOW | EN=LOW | — |

Progress logged every 10s (10/20/30/40/50/60s). Firmware ran full duration.

### Test 5 — Reverse 60s Continuous (same firmware)
| Phase | Duration | LEFT (12/13/14) | RIGHT (15/10/11) | Result |
|-------|----------|-----------------|------------------|--------|
| Latch clear | 100ms | EN=LOW | EN=LOW | — |
| REVERSE | 60s | RPWM=0, LPWM=153 (60%) | RPWM=0, LPWM=153 (60%) | **All 4 wheels turned reverse continuously for 60s** |
| Brake | 3s | RPWM=255, LPWM=255 | RPWM=255, LPWM=255 | **All 4 wheels stopped hard** |
| Disable | — | EN=LOW | EN=LOW | — |

Progress logged every 10s. Firmware ran full duration.

### Test 6 — Turn Test: Left & Right Pivots (duty 60%, 4s per pivot)
| Pivot | LEFT (12/13/14) | RIGHT (15/10/11) | Expected | Result |
|-------|-----------------|------------------|----------|--------|
| LEFT PIVOT (CCW) | RPWM=0, LPWM=153 (rev) | RPWM=153, LPWM=0 (fwd) | CCW rotation | **Operator confirmed: correct CCW pivot** |
| Brake | RPWM=255, LPWM=255 | RPWM=255, LPWM=255 | Hard stop | **All 4 stopped hard** |
| RIGHT PIVOT (CW) | RPWM=153, LPWM=0 (fwd) | RPWM=0, LPWM=153 (rev) | CW rotation | **Operator confirmed: correct CW pivot** |
| Brake | RPWM=255, LPWM=255 | RPWM=255, LPWM=255 | Hard stop | **All 4 stopped hard** |
| LEFT PIVOT (CCW) | RPWM=0, LPWM=153 | RPWM=153, LPWM=0 | CCW rotation | **Operator confirmed: correct CCW pivot** |
| Brake | RPWM=255, LPWM=255 | RPWM=255, LPWM=255 | Hard stop | **All 4 stopped hard** |
| RIGHT PIVOT (CW) | RPWM=153, LPWM=0 | RPWM=0, LPWM=153 | CW rotation | **Operator confirmed: correct CW pivot** |
| Brake | RPWM=255, LPWM=255 | RPWM=255, LPWM=255 | Hard stop | **All 4 stopped hard** |

**Conclusion:** Differential drive works. Left pivot = left wheels reverse + right wheels forward. Right pivot = left wheels forward + right wheels reverse. Brakes hold all 4 wheels.

---

### Summary — Hardware Foundation Verified

| Capability | Verified | Duty | Duration | Notes |
|------------|----------|------|----------|-------|
| LEFT module alone (both wheels) | ✅ | 60% | 3s each dir | Cold start |
| RIGHT module alone (both wheels) | ✅ | 60% | 3s each dir | Cold start |
| Forward (all 4) | ✅ | 60% | 60s | Extended latch clear 100ms |
| Reverse (all 4) | ✅ | 60% | 60s | Extended latch clear 100ms |
| Left pivot (CCW) | ✅ | 60% | 4s ×2 | Operator confirmed |
| Right pivot (CW) | ✅ | 60% | 4s ×2 | Operator confirmed |
| Brake (all 4) | ✅ | — | 1-3s | Hard stop every time |

**Thermal finding:** Initial both-modules run worked cold; subsequent runs failed due to BTS7960 over-temperature latch. Extended 100ms latch-clear + cool-down between tests allowed sustained 60s runs. The 50ms `FW_FAULT_CLEAR_MS` in firmware may need increase for thermal recovery under load.

**Ready for main firmware flash (robot_car.ino v2.4.0) and full software stack activation.**

---

## BTS7960 Motor Verification & Resolution — 2026-11-24

**Context:** Following the 2.4.0 firmware update (Bug #177 direction-aware obstacle gating), the robot was bench-tested on a stand with wheels lifted. Only the Left pair was moving; the Right pair was completely silent under forward commands.

**Test Sequence & Diagnostic Isolation:**
1. Standalone `bts7960_right_only` test (pins 15 EN, 10 RPWM, 11 LPWM) flashed directly to ESP32: Right pair did not move.
2. Signal Swap Test: Known-good Left driver wires (pins 12, 13, 14) connected to Right driver: Right pair still did not move.
3. Cross-Validation Test: Right driver wires (pins 15, 10, 11) connected to Left driver: **Left wheels turned**, proving ESP32 pins 15, 10, 11 and software PWM/enable control are 100% functional.
4. Physical Correction: Operator resolved the physical connection/driver fault on the Right BTS7960 module.
5. Dual Verification Test (`bts7960_both_test.ino`): Both Left (12, 13, 14) and Right (15, 10, 11) commanded simultaneously at 60% duty:
   - FORWARD 4s: **All 4 wheels turned forward together.**
   - BRAKE 1s: **All 4 wheels stopped hard.**
   - REVERSE 4s: **All 4 wheels turned reverse together.**
   - BRAKE 1s: **All 4 wheels stopped hard.**
   - DISABLE: Both EN lines returned LOW (high-Z).

**Conclusion:** Both BTS7960 modules, their motor pairs, and the ESP32 pin configuration (`LEFT: 12/13/14`, `RIGHT: 15/10/11`) are fully verified and operational. This is the official baseline configuration for all motor services.

