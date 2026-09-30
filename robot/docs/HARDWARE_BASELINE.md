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