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




