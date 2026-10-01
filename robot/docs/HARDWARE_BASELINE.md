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