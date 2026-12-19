# BTS7960 drive swap — GPIO pinning and migration plan

**Status: DRAFT / UNBUILT / UNVERIFIED.** Written 2026-11-17. No code in this repo has been
changed for this plan, no firmware has been built or flashed, and nothing has moved. Every pin
number below is a **proposal** until it is measured on the bench and recorded in
`docs/HARDWARE_BASELINE.md`, per AGENTS.md §4 ("NEVER scatter magic GPIO numbers in source" and
"never guess GPIO numbers").

Target hardware: **two BTS7960 modules, one per chassis side**, each driving that side's front
and rear motor. Replaces the single L298N (`configs/hardware.yaml -> controller.l298n`).

---

## 1. Why this is the right change (and what it will NOT fix)

Our own records already ruled out software:

- `docs/DRIVE_FAULT_REPORT_2026-10-29.txt` §6 C1/C3: "THE L298N MODULE CANNOT SUPPLY THE
  REQUIRED CURRENT" (~2 A absolute per channel, `HARDWARE_BASELINE.md:537-542`).
- `HARDWARE_BASELINE.md:6508`: "do not buy an 'L298N 5 A' module".
- `HARDWARE_BASELINE.md:6765`: "a single L298N cannot express a straight drive regardless of how
  the code is written" — and the same file's STEP 3 already recommended 2× BTS7960, one per side.
- The floor report of 2026-11-04: the ramp timing was broken, got fixed (full duty now arrives at
  0.9 s of the hold instead of 2.7 s), **and the loaded chassis still did not translate**.

The mechanism is concrete. The L298N is a bipolar driver: each conducting output leg drops on the
order of 1.4–2 V, so a commanded "duty 100" never delivers the battery to the motor, and the
dissipation at stall-class currents is tens of watts in a package with a 2 A/channel rating. The
BTS7960 module is MOSFET: **16 mΩ path resistance at 25 °C** (vendor spec, below). An H-bridge
conducts through two switches, so at 10 A that is ~0.32 V of drop and ~3 W — the motor gets
essentially the pack voltage, and the current limit is electronic instead of thermal luck.

**What it does not fix:** we still have never measured the pack's delivery or the motors' stall
current under load (open tasks #103, #106, #112). The BTS7960's *switched-mode current
limitation* will absorb that question instead of answering it — the symptom disappears and the
number still does not exist. So the first runs after the swap must have an ammeter in the pack
lead. Second: the drivetrain gets current it was previously being denied, so the wiring,
connectors and switch between the pack and the modules become the weak link. Check their gauge and
fuse them before the first floor run.

---

## 2. The board — vendor spec, quoted

From the product page for the module in hand, "Double BTS7960 43A H-Bridge High-Power Stepper
Motor Driver Module" (robu.in SKU 456144, note on the page: *"HW-039 on board working remains
same"*):

| Item | Value as published |
|---|---|
| Input voltage | 6 – 27 V |
| Maximum current | 43 A |
| **Input level** | **3.3 – 5 V** |
| Duty cycle | 0 – 100 % |
| Path resistance | 16 mΩ at 25 °C |
| Quiescent current | 7 µA at 25 °C |
| PWM | "capability of up to **25 kHz** combined with active freewheeling" |
| Protection | "Switched mode current limitation", "**Overtemperature shut down with latch
  behavior**", "Overvoltage lockout", "Undervoltage shut down", "adjustable slew rates",
  "dead time generation" (no external interlock needed) |
| Input buffer | "**74AHC244** Schmitt-trigger octal buffer/line driver for ESD protection" |
| Diagnosis | "Status flag diagnosis with current sense capability" |

Control pin names as published (roles per **one** bridge):

| Pin | Published function |
|---|---|
| `RPWM` | "forward level or PWM signal input, active high" |
| `LPWM` | "reverse level or PWM signal input, active high" |
| `R_EN` | "forward drive enable input, high-level enable, low level off" |
| `L_EN` | "reverse drive enable input, high-level enable, low level off" |
| `R_IS` | "forward drive current alarm output" |
| `L_IS` | "reverse drive current alarm output" |
| `VCC` | "+5 V power output, 5V power supply connection with the microcontroller" |
| `GND` | "signal common low end" |

Chip-level reference (Infineon BTS 7960 datasheet): `IS` is a **combined current-sense and error
flag** output — "a current source is connected to the status pin" in normal operation, with
k_ILIS = I_L / I_IS (the ratio quoted varies by variant and by the board's burden resistor; 8500
is quoted in the field). **Treat the mV-per-amp of these modules as unknown until calibrated**,
and note the sense ratio quoted for the silicon is not necessarily what this board's resistor
gives.

### 2.1 Three board facts that must be settled on the bench before any wire is crimped

These decide the pin map, so they are Step 0, not a footnote:

1. **How many bridges per board?** The page names one bridge's pins but the product is called
   "Double". Count the BTS7960 packages: **4 chips = 2 independent bridges** (→ one board can
   drive that side's two motors independently); **2 chips = 1 bridge** (→ one board = one side,
   motors in parallel, exactly like today). Photograph the silkscreen and count.
2. **Is `VCC` an output or an input?** "+5 V power output" and "5 V supply connection with the
   microcontroller" read like both. If it is a regulator **output**, feeding 5 V into it from the
   Pi/ESP32 side fights that regulator. Measure with the board unpowered (diode check) and again
   powered, and record which it is.

   **Answered for the wiring question (2026-11-18), still open for the measurement:** either way,
   **nothing connects to `VCC` in this design.** The ESP32-S3 is powered from its own USB/5 V side
   and has no 5 V net to offer, and the only mandatory wire between controller and module besides
   the signal lines is `GND` (both module grounds bonded to ESP `GND`, already done by the operator).
   The single measurement that must still be taken, because it decides §2.2:

   - Board **powered** from the motor rail, **nothing** on the `VCC` pin, meter `VCC → GND`.
   - **~5 V** → it is a regulator output. Leave it open. Done.
   - **0 V / floating** → it is a supply **input**, so the 74AHC244 has no rail and its input
     thresholds are undefined. Then the module must be fed 5 V (from the Pi's 5 V pin, never 3.3 V)
     **before** any logic-level conclusion in §2.2 can be drawn, and no motor is attached until then.
3. **Do the `R_EN`/`L_EN` pins exist separately and are they internally bridged?** Reported in the
   field as *"R_EN & L_EN … are not normally connected. They must be bridged manually while wiring
   the device."* A module whose enable is left floating is a module that may not turn on at all —
   or turn on at boot. This is the same failure class as our own open anomaly "motors run on
   connecting GPIO9" (`HARDWARE_BASELINE.md:148-155`, L298N enable floating).

### 2.2 The logic-threshold risk, stated plainly

The input buffer is a **74AHC244 powered from the module's 5 V**. For the AHC family at VCC = 5 V,
the minimum recognised high input is about 0.65 × VCC ≈ **3.25 V**, while an ESP32-S3 GPIO high is
nominally 3.3 V and can sit nearer 3.0 V under load. The vendor's "input level 3.3–5 V" claim and
that family threshold are therefore in tension: the input may be **marginal, not wrong**. Most IBT-2
/ BTS7960 boards do run off ESP32 GPIOs, but we must not ship on "most".

**Required measurement:** with the module powered and the ESP32 driving each control line high,
measure the voltage *at the module header pin*. Accept > 3.7 V. If any line reads under ~3.4 V,
insert a 5 V **74AHCT**-family buffer (the `T` suffix: VIH ≈ 2.0 V) between ESP32 and module — not
a 3.3 V part, and not a resistor divider. A marginal input would show up as exactly the symptom we
have already been chasing: an accepted command, no NACK, and a wheel that does not turn.

---

## 3. Control model — the state table the firmware must write

The L298N table we implement today (`esp32/firmware/robot_car/src/arduino_hal.cpp:56-88`,
contract in `src/motor.h:1-9`) is:

| Intent | L298N (today) |
|---|---|
| forward | `IN1=1 IN2=0`, PWM on `ENx` |
| reverse | `IN1=0 IN2=1`, PWM on `ENx` |
| coast  | `IN1=0 IN2=0`, `ENx=0` |
| brake  | `IN1=1 IN2=1`, `ENx=0` |

The BTS7960 module is a different machine: PWM goes on the **direction inputs**, the enables are a
separate on/off, and duty-0-on-an-enabled-bridge is *not* the same state as enable-low.

Proposed table (to be **confirmed with a meter on the bench, outputs unloaded, before motors are
connected** — clones vary and our own module silkscreen has already lied to us once):

| Intent | `R_EN`/`L_EN` | `RPWM` | `LPWM` | Bridge result |
|---|---|---|---|---|
| disabled / boot | 0 | x | x | high-Z, chip off |
| forward at duty d | 1 | PWM(d) | 0 | drive, active freewheel |
| reverse at duty d | 1 | 0 | PWM(d) | drive, active freewheel |
| coast | 1 | 0 | 0 | high-Z (rolls freely) |
| **brake** | 1 | 1 | 1 | slow decay, both low sides on |
| thermal fault | — | — | — | **latched off until the enable is cycled low** |

Three consequences that are design decisions, not details:

- **Brake needs the enable HIGH.** Our safety contract (`robot.cpp:115-120` `applySafety()`, and
  the protocol's "always-ACK brake", `docs/ESP32_PROTOCOL.md:95-107`) commands a *brake* on every
  hold. So a hard "cut the power" (`EN=0`) and "stop as hard as possible" (`EN=1, RPWM=LPWM=1`)
  are different states and both must exist in firmware. Today they collapse into one.
- **Coast is now a real state at duty 0**, not "EN=0". On a loaded chassis on a slope, coast means
  it rolls. The runtime's existing coast-vs-brake convention (`app/safety/controller.py`, tested by
  `test_controller.py:216-237` "a held-off channel coasts, it is never braked") becomes physically
  meaningful and must be re-reviewed with that in mind.
- **Overtemperature latches.** Per the vendor's own feature list, an over-temperature shutdown on
  this chip **stays latched** until the enable is taken low. If `EN` is hard-wired to 5 V, no
  software action can ever recover that channel, and we will be back to "one side turns, one side
  doesn't, commands all accepted, no fault anywhere" — a fault we could not diagnose on the L298N.
  **So `EN` must be on a GPIO, with a 10 kΩ pull-down**, and the firmware must gain an explicit
  "enable-off pulse" in its recovery path (`FT_RESET`, `robot.cpp:210-213`) that clears the latch.

---

## 4. GPIO budget — the actual constraint

Everything below is derived from our own records, not from a datasheet of a devkit we do not have:

- Exposed on this board's header: **GPIO 0–21 plus 43/44** — with GPIO 15 included, which is an
  operator correction of 2026-11-17. The repo previously asserted 15 was *not* exposed, and that
  assertion is the recorded reason ENB moved 26→8 and IN3 15→10
  (`configs/hardware.yaml:32-41`, `docs/ESP32_FIRMWARE.md:20-22`, `HARDWARE_BASELINE.md:133-136`).
  All three now need a dated correction, and the "15 not exposed" entry in
  `HARDWARE_BASELINE.md:119-127` should be re-measured rather than overwritten from memory.
- Forbidden: 19/20 (USB — "driving GPIO19 kills the USB link", verified), 0/3/45/46 (boot straps),
  26/32/33/35 (reported not exposed), 36/37 (octal PSRAM). 43/44 are UART0 and are only usable if
  the Pi link turns out to be USB-CDC.
- In use today: motor 12/13/14/8/10/11, sonar trig 4/16/18/21 + echo 6/17/5/7, battery ADC 9,
  e-stop 1 (**NOT INSTALLED** — `HARDWARE_BASELINE.md:560-576`), status LED 2.
- **Corrected by the operator 2026-11-17: GPIO 8 is NOT free — a sensor is connected to it.** The
  repo has no record of any sensor on 8, so either the live on-device config differs from the repo
  copy or a sensor was added since the last audit. Which sensor, and on which side of the chassis,
  is an open item; it must be named before GPIO 8 appears in any config or plan again.

**Free today, with certainty: 12, 13, 14, 10, 11 (the old motor lines, minus GPIO 8) plus 15 on
the operator's word — 6 pins.** That is the whole budget for a zero-audit swap, and it is exactly
enough for Stage A.

Possibly reclaimable, each needing a physical check:

| Pin | Claim | Check required |
|---|---|---|
| 43, 44 | listed as UART0 to the Pi | But the service talks to the chip on **`/dev/ttyACM0`** (USB-CDC, per the flash memory note `CDCOnBoot=cdc`). If the Pi link is genuinely USB, UART0 is unused and these two are free. Confirm by reading `hardware.yaml controller.uart_port` against what the running service has open. |
| 1 | e-stop, never installed | AGENTS.md wants a highest-priority e-stop; **the correct last-line e-stop for a 43 A drive is a physical switch or contactor in the motor supply lead, not a GPIO.** Re-justify GPIO1 as a monitored input or spend it. |
| 2 | status LED | `HARDWARE_BASELINE.md:558` records it configured; the firmware blinks it for state (`robot.cpp:64-71`). If nothing is physically attached outside the onboard LED, the pin is usable and the diagnostic blink moves to the onboard RGB. |

**Maximum realistic budget: 10 GPIO** (6 + 43 + 44 + 1 + 2), all of them needing the audit above.

Note that GPIO 1 and 2 are also the *only* spare ADC1 pins (ADC1 = GPIO 1–10), which is what
limits current sensing (§ 6).

---

## 5. Proposed pinning

All numbers below are **PROPOSED / UNVERIFIED**. They deliberately reuse pins our own records
already prove were driven as stable outputs (`HARDWARE_BASELINE.md:119-127`: "2,12,13,14,15,26
stable OUTPUT").

### Stage A — operator's chosen wiring: one bridge group per side, **6 GPIO**

Recorded from the operator on 2026-11-17 as the wiring he is physically doing. It supersedes my
proposal below it, and it is the first wiring in this project that puts each module's own enable on
a GPIO he controls — which is what makes the latched over-temperature fault recoverable (§ 3).

| Side | ESP32-S3 GPIO | IBT-2 pin |
|---|---|---|
| **LEFT** (left front + left rear) | 12 | `R_EN` + `L_EN` **joined** |
| | 13 | `RPWM` |
| | 14 | `LPWM` |
| | GND | `GND` |
| **RIGHT** (right front + right rear) | **15** | `R_EN` + `L_EN` **joined** |
| | 10 | `RPWM` |
| | 11 | `LPWM` |
| | GND | `GND` |

Two corrections to our own records fall out of this map, both **operator-reported on 2026-11-17 and
not yet meter-verified**, so they must be settled and dated in `HARDWARE_BASELINE.md` before the
config is written:

| Claim in this repo | Operator report | Consequence |
|---|---|---|
| "GPIO 15 is not exposed on this header" — and this was the *stated reason* ENB moved 26→8 and IN3 15→10 (`configs/hardware.yaml:32-41`, `docs/ESP32_FIRMWARE.md:20-22`, `HARDWARE_BASELINE.md:133-136`) | GPIO 15 **is** available; he is connecting to it | § 4's exposed-pin set is wrong. GPIO 15 is not a strapping pin on the S3 (those are 0/3/45/46), so it is safe as a digital output. Its iomux default is U0RTS, which is inert unless the link uses UART flow control — our firmware does not, and GPIO16 (U0CTS) has been driven as a sonar trigger for months without incident. |
| GPIO 8 = L298N `ENB`, therefore free once the L298N is out | **GPIO 8 is not free — a sensor uses it** ("left side connected on right side", his words; which sensor is not yet named) | The repo's pin table has an undocumented occupant. Name it and record it, or the first config edit that reuses 8 collides with it silently. If 15 is genuinely exposed, GPIO 8 is no longer needed for motion at all — it just must not be claimed a second time. |

Also note this is a **3-pin-per-module** map, which carries a hard implication about the board:

> ⚠️ **One `RPWM`/`LPWM`/`R_EN`/`L_EN` group = one H-bridge = ONE motor.** Joining `R_EN`+`L_EN`
> per his table is correct and is the enable for that one bridge — it does **not** enable two
> motors. If these boards really are 2-bridge ("Double") modules, then with only one group wired
> **the second motor of each side is simply not driven**, and the symptom is a side that runs on
> one wheel: which is precisely the "small pulse in left then only right pair keep rotating" report
> and the chronic left-side weakness we have never been able to explain from software.
> So before anything is flashed, count the control groups on each module's header:
> - **1 group per board** → his map is complete; each side's two motors must be wired in parallel
>   across that one bridge's output terminals.
> - **2 groups per board** → the unused group must be dealt with explicitly, either wired to the
>   side's second motor (per-wheel; needs 3 more GPIO per side → Stage B) or **paralleled** with
>   the first (tie its `RPWM` to 13, `LPWM` to 14, its `R_EN`+`L_EN` to 12 — CMOS inputs are ~µA,
>   one GPIO fans out fine) for roughly double current and half the resistance per side at **zero
>   extra GPIO**. Paralleling is the option to prefer if the schematic allows it, because the left
>   side is the one that has always been short of torque.

If bench question 2.1(1) comes back as "4 chips = 2 bridges", Stage A can additionally **parallel
both bridges of a board onto that side's motors** (tie the two `RPWM`s together, the two `LPWM`s
together, one enable) for roughly double the current and half the resistance per side, at zero
extra GPIO. Confirm that the board's schematic allows paralleled outputs before doing it; do not
assume it from the price.

### Stage B — independent per-wheel control, **10 GPIO, blocked on the § 4 audit**

Per side: 1 shared `EN` + `RPWM`/`LPWM` for each of that board's two bridges = 5 GPIO. Each
bridge's outputs go to one motor, so left-front and left-rear become separately addressable.

Given the operator's Stage A map, the six proven-available pins are **12, 13, 14, 10, 11 and 15**
(GPIO 8 is now reported as a sensor pin and must not be claimed). Stage B therefore needs **four
more** from the pending set, and the allocation is exact — there is no spare:

| Function | LEFT | RIGHT |
|---|---|---|
| shared `EN` (pull-down 10 kΩ) | 12 | 15 |
| bridge A `RPWM` / `LPWM` (front) | 13 / 14 | 43 / 44 |
| bridge B `RPWM` / `LPWM` (rear) | 10 / 11 | 1 / 2 |

**Two defects in that table, recorded rather than quietly kept:**

1. **43/44 are claimed by two owners.** `configs/hardware.yaml` excludes them as
   "UART0 = Pi link TX/RX" because `controller.uart_port` still says
   `/dev/ttyS0`, but the bench link is USB-CDC on `/dev/ttyACM0` and the running
   service has that device open. So on the flashed chip GPIO43/44 carry nothing —
   *if* the S3 was built with `CDCOnBoot=cdc`, which is exactly how it was flashed.
   Before Stage B, settle this once: either `uart_port` becomes the truth and
   43/44 stay forbidden, or the ttyS0 claim is deleted from the yaml and 43/44 join
   the usable set. Do not discover the answer by watching the link die.
2. **1 and 2 are already spoken for**: GPIO1 is `estop_button_pin` and GPIO2 is
   `status_led_pin`. Stage B as written would take the e-stop input and the status
   LED. That is a safety-surface change, not a pin swap, and the budget validator
   in `Esp32ConfigHw` now refuses it — it raises "GPIO 1 already claimed by"
   on the very first config edit that tries it.

Stage B is **not** a pin-map change. It breaks the 2-duty contract at every layer, and this repo
has deliberately built its shape around those two duties:

- `configs/hardware.yaml:49-54` — "each side's front and rear motor are bolted to the SAME node
  pair, so no software path can address one wheel without the other". That comment is retired.
- `app/safety/models.py:18-20` `MotorCommand(left_duty, right_duty, brake)` — the "only motor
  value object" (`docs/ARCHITECTURE.md:40`).
- `app/communication/protocol.py:139-150` `build_motor` = `struct.pack("<bbB", l, r, flags)`, and
  the firmware's mirror in `robot.cpp:149-158` with its `payload_len != 3` NACK.
- The wire protocol becomes v2 (4 duties), the ESP32 payload grows, and both sides of the NACK
  logic change. Per AGENTS.md §6 that is an explicit flash-and-bench-test phase.
- `scripts/bench_drive_hold.py:70-75` (`--channel`, "never one wheel") gains a real meaning.

Recommendation: **do Stage A now, floor-test it, and only then decide on B** — because the whole
point of the swap is torque, and A delivers that. B buys per-wheel observability and skid-steer
symmetry, which is genuinely what we need for the open left-side tasks (#96, #112, #113, #116),
but it is a protocol redesign and should not be bundled with a hardware swap.

### Wiring hygiene (both stages)

- **10 kΩ pull-down on each joined enable line — GPIO 12 for LEFT, GPIO 15 for RIGHT** — so an
  un-driven ESP32 (boot, reset, crash-loop, reflash) means *disabled*, never *enabled*. This is a
  requirement, not a preference: the ESP32's GPIOs are not output-low during reset, and the
  module's buffered input can drift high and start driving motors before any firmware runs. Pair
  it with the firmware writing both enables low **before** `pinMode` releases them as outputs
  (`arduino_hal.cpp:13-19`). This is the same failure class our own records already hold: "Open
  anomaly: motors run on connecting GPIO9", `HARDWARE_BASELINE.md:148-155`, the L298N floating
  enable.
- Motor supply (6–27 V window; our pack is 3S at 12.0–12.6 V, `DRIVE_FAULT_REPORT:15-17`) straight
  from the pack through the physical e-stop, with bulk capacitance at the module terminals.
- **Single star ground.** Logic GND, module GND and pack negative must share one bond; the field
  advice is to take the MCU ground to the battery negative rather than daisy-chain it through the
  driver.
- Do **not** connect an ESP32 3.3 V rail to `VCC` until 2.1(2) is answered.
- **`R_IS`/`L_IS` are 5 V-referenced outputs and the ESP32 ADC absolute maximum is 3.3 V.** Never
  connect one directly; a divider (and a series resistor) is mandatory, same rule as the sonar
  echo pins (`ESP32_FIRMWARE.md:45-51`).
- Re-derive the polarity instead of re-using the flags: today
  `configs/hardware.yaml:65-66` says `left_reversed: false, right_reversed: true`, which exists
  only because the two sides were wired oppositely into one L298N, and
  `DRIVE_FAULT_REPORT_2026-10-29.txt:42-51` contradicts it (claims both false) while its §1 also
  records a software-left→physical-right naming trap. **With one module per side, swap the motor
  leads at the terminals until both sides run forward on a positive duty, then set both flags
  false and delete the trap.** Do not carry the inversion into the new wiring.
- `battery_cells: 2` in `configs/hardware.yaml:82` disagrees with the 3S pack in the fault report
  and the baseline. Fix during this migration; the firmware battery sentinels are derived from it.

---

## 6. Current sensing — what we gain, and the honest limit

`R_IS`/`L_IS` are per-bridge current-sense **and** fault-flag outputs. This is precisely the
instrument whose absence has made the last two weeks of this investigation circular (tasks #103
"meter the motor supply DURING a hold", #106, #112 "measure each pair's minimum holding duty",
#114). Two facts constrain us:

- **No ADC1 pins are free.** ADC1 = GPIO 1–10; today 4/5/6/7/8/9/10 are sonar, motor or battery.
  Only 1 and 2 are candidates, and § 5 wants them for Stage B PWM.
- **The scaling is unknown until calibrated.** k_ILIS is a silicon figure and this board's burden
  resistor is not documented on the page.

So current sensing is **Phase C**, not part of the swap, and it has three candidate shapes:

1. **Bench instrument (do this regardless):** a clamp/temporary ammeter on the pack lead and on
   each motor lead during the first stands. This produces the numbers we have been missing,
   needs no GPIO, and validates the modules.
2. **IS as a boolean fault, not a number:** read `IS` through a divider + threshold so an
   over-current or latched over-temperature becomes a *reported flag* in the status payload. Cheap
   (one GPIO per side, any digital pin) and closes the "silently latched side" hole permanently.
   Needs the datasheet's error-flag behaviour (pulse/duty signalling) read properly first.
3. **IS as an analog number:** needs 2–4 ADC1 pins, so it must be traded against Stage B. If per-
   wheel is deferred, GPIO 1 + 2 with dividers give left-bridge-A and right-bridge-A current, and
   the battery ADC stays on 9.

Add one guard either way: publish per-side duty **and** the measured/estimated current in the
status socket, since `HARDWARE_BASELINE.md:8313-8315` records that "software has no wheel duty
anywhere in the status payload" — the operator's eye is still the only wheel sensor we own.

---

## 7. Software change list, file by file

Nothing here needs the hardware present except the final flash and bench. Ordered so the Pi-side
and firmware-side halves can be reviewed separately.

> **Status 2026-11-18 — items 1-11 are written, host-verified, DEPLOYED to the Pi and FLASHED as
> firmware 2.4.0.** "Host-verified" needs the correction that matters: the host suite passed while
> `arduino-cli compile` **failed**, because the mock-HAL harness never includes `<Arduino.h>` and so
> cannot see `#define LOW 0` eating the `Line::LOW` enumerator. That defect, its fix
> (`Line::Low/High/Pwm`) and the new gate (`tests/Arduino.h` + `tests/host_arduino_hal.cpp`, which
> compiles and runs the real `arduino_hal.cpp` under those macros) are recorded in
> `docs/HARDWARE_BASELINE.md`, in the 2026-11-18 second-half entry.
> Two deliberate deviations from this list, both made while implementing:
> - **Item 3's `FW_MOTOR_DRIVER_BTS7960 1` was not emitted.** Nothing reads it: a macro that no
>   `#if` consumes cannot catch a stale config, and the six `FW_{LEFT,RIGHT}_{EN,RPWM,LPWM}`
>   macros are already asserted against `hardware.yaml` by
>   `test_firmware_conformance.py::test_motor_pinmap_matches_hardware_yaml`, which fails the build
>   if the two disagree. A `l298n:` section in the yaml now fails at load time in pydantic, because
>   `Esp32ConfigHw.motor_driver` is required with no default — which was the point of item 2.
> - **Item 7's pulse lives at the START of a move, not in `reset()`/recovery.** A pulse on hold
>   entry would insert 50 ms of coast into an obstacle stop. `MotorDriver::setDuties()` fires it on
>   the coast/brake -> torque edge only, so it costs part of a ramp on a stationary chassis and
>   never costs a stop. See `testLatchClearOnStart()` in `tests/host_main.cpp`.
>
> Item 12 (re-tune the profile) stays explicitly undone: no duty, ramp or stagger was touched,
> because none of them has been observed driving the new modules yet.

**Config (single source of truth, AGENTS.md §4)**
1. `configs/hardware.yaml` — replace the `l298n:` block (`:42-66`) with `motor_driver:` naming the
   module model, per-side `en/rpwm/lpwm` pins, an `enable_pull_down_ohm` note, and the polarity
   flags. Rewrite `:49-54` (the "same node pair" truth) once Stage B lands.
2. `app/config/models.py:917-931` — `L298NPins` → `Bts7960Pins` (or a neutral `MotorDriverPins`);
   `:952` `Esp32ConfigHw.l298n` → `motor_driver`, keep it **required with no default** so a stale
   config fails loudly rather than silently driving an L298N table into a BTS7960.

**Generator**
3. `scripts/gen_fw_config.py:43-65` `render_wiring()` hard-codes `c.l298n.*` and the six
   `FW_MOTOR_ENA_PIN … FW_MOTOR_IN4_PIN` macros. It must emit `FW_{LEFT,RIGHT}_{EN,RPWM,LPWM}` plus
   a `FW_MOTOR_DRIVER_BTS7960 1`. **A new `l298n:` section will NOT flow to firmware by itself** —
   this is the file that makes config-to-silicon real.
4. Regenerate `esp32/firmware/robot_car/config/wiring.h` (never hand-edit; it says so in its own
   header).

**Firmware**
5. `src/arduino_hal.cpp:56-88` `motorSet()` — the new state table; `:90-100` `motorBrakeAll()` —
   must brake, not coast; `:13-19` constructor — `EN` output, written **low before** `pinMode`
   releases it as an output, and `:17` PWM setup (`analogWrite` on `RPWM`/`LPWM`).
6. `src/motor.h:1-9` contract comment and `src/hal.h:24-30` `MotorOut` — the `brake` flag now maps
   to a distinct pin state; add an explicit `disable`/`off` intent for the latch clear.
7. New: an **enable-off pulse** (e.g. ≥50 ms, value to be decided from the datasheet and verified
   on the bench) in the reset/recovery path, `robot.cpp:210-213`, so a latched over-temperature
   channel can be recovered without power cycling. Report the event.
8. `robot.cpp:299-309` `diag PINS` — new layout; bump `FW_VERSION` in `src/robot.h` (this is
   **2.4.0**, and §6 of AGENTS.md means a flash-and-bench phase, wheels up, before any wheeled run).
9. Keep PWM at the Arduino-core default for the first build. `FW_PWM_FREQUENCY_HZ` is currently
   **reported but never applied** (`robot.cpp:322-326`) after the deliberate 2.2.1 revert
   (`HARDWARE_BASELINE.md:4747-4760`, `:5027-5038`). Raising toward 25 kHz is a separate,
   single-variable experiment once the chassis moves. Also fix the false claim in `src/robot.h:29-31`
   that frequency/resolution "are set explicitly".

**Pi side**
10. `app/communication/link.py:338-341` — the simulator's hard-coded `"m12,13,14,8,10,11 …"` must
    come from the new layout or be asserted against it, and `:245-387` `SimulatedEsp32` must model
    brake/coast/disable distinctly.
11. `app/hardware/real/backends.py:8-10,56-85`, `app/hardware/real/__init__.py:10-12`,
    `app/hardware/factory.py:120-125` — rename L298N references; the duty model is unchanged in
    Stage A.
12. **Re-tune the motion profile after, never before, the first successful floor run.** The
    existing numbers (`acceleration_duty_per_s 200`, `deadzone_duty`,
    `forward_start_right_duty 100`, staggered-start disabled) were calibrated against a driver
    that was withholding volts. The RIGHT-first asymmetry exists to compensate for a weak channel
    and should probably be deleted once 43 A is available. That is `configs/robot.default.yaml`
    plus `test_commands.py`'s profile-saturation tests.

**Docs that state the L298N chain as law** (each must be amended or they become lies):
`AGENTS.md:9` (rule 1 literally ends `-> ESP32 -> L298N`), `docs/ARCHITECTURE.md:5,32,40,64`,
`docs/ESP32_PROTOCOL.md:19,55,95-107`, `docs/ESP32_FIRMWARE.md:16-58` (pin table + "L298N notes"),
`docs/AI_AGENT.md:29`, `docs/ROADMAP.md:65,94`, `README.md:78`, `esp32/README.md:16-17,23,52-60`,
plus a new dated `HARDWARE_BASELINE.md` entry. And correct
`DRIVE_FAULT_REPORT_2026-10-29.txt:236-242`, which asserts BTS7960 needs *"no firmware change,
only the pin map"* — wrong: the truth table, the enable semantics, the latched fault recovery and
the generator all change.

---

## 8. Tests

**Close a hole we already have.** `tests/test_firmware_conformance.py:66-76` compiles
`frame status motor sonar battery robot` + `host_main.cpp` — **`arduino_hal.cpp` is compiled by
nothing**, so today the actual IN1..IN4 bit pattern, the coast-vs-brake choice and `duty*255/100`
have zero automated coverage. A new truth table must not ship the same way.

1. Factor the pin-level table out of `arduino_hal.cpp` into a pure, host-compilable function
   (`intent × duty → {en, rpwm, lpwm}`), and assert in
   `esp32/firmware/robot_car/tests/host_main.cpp`: forward, reverse, coast, brake, disabled;
   duty 0 while enabled = coast and **never** a drive; `motorBrakeAll()` = brake with the enable
   high; the disable pulse exists; and one hostile case — **an intent that is not one of the five
   states cannot produce a drive**.
2. `tests/test_firmware_conformance.py`: `test_motor_pinmap_matches_hardware_yaml` (`:237-257`)
   renamed for the new macros; extend
   `test_sonar_pins_have_no_gpio_conflicts` (`:194-217`) into a whole-budget test that asserts
   (a) no pin used twice across motor+sonar+ADC+e-stop+LED and (b) **every** used pin lies in the
   allowed exposed set — i.e. encode § 4's forbidden list (0/3/45/46 straps, 19/20 USB, 15/26/32/33/35
   unexposed, 36/37 PSRAM) as an executable rule so a future pin edit fails CI instead of killing
   the USB link. Bump `test_simulated_firmware_version_tracks_the_source` (`:303-317`) with 2.4.0.
3. `tests/test_motor_direction_inversion.py` (whole file): the class, flags and pin literals
   (`:119-137`) move with the config. Add the assertion that a freshly wired module needs **both**
   flags false, so the polarity fix is recorded rather than remembered.
4. `tests/test_modes_config_eventbus.py:72-76` and `tests/test_link_telemetry.py:119-124`
   (`diag PINS` assertions) follow the rename.
5. Keep green, as regression proof of an unchanged safety contract: `test_protocol.py::TestMotorCodec`,
   `test_controller.py` coast-vs-brake (`:216-237`, `:368-390`), `test_safety_gate.py`,
   `test_estop_recovery.py`, `test_runtime.py`, `test_script_motor_hygiene.py` (no script sends a
   raw frame), `test_motor_stand_test.py`. Note honestly: 28 pre-existing failures in
   `test_ai_instant.py` / `test_voice_hardware.py` / `test_voice.py` are from the Hindi voice work
   and are **not** this change's to fix.
6. `ruff check` + `pytest` from `robot/` before anything is declared done, and pytest on the Pi's
   `venv/bin/python3` against the **live** config, per the last two sessions' practice.

---

## 9. Bench commissioning — operator-run, numbered, wheels off the ground

AGENTS.md §6 makes this mandatory; the plan is not "done" at step 12 and I will not initiate any
of it without your word.

1. Power **off**. Photograph both modules' silkscreen and control headers. Answer § 2.1's three
   questions and record them in `HARDWARE_BASELINE.md`.
2. Meter the pack lead, the switch and the connector ratings; choose and fit a fuse. Confirm wire
   gauge will survive the current the L298N was denying.
3. Fit the 10 kΩ EN pull-downs. With the ESP32 unpowered, confirm each `EN` measures low.
4. Bond grounds at one star point. Bulk cap at the module terminals.
5. Power the module **without** the ESP32 signal wires: confirm `VCC` behaviour, confirm nothing
   drives, record VS.
6. Connect one control wire at a time; measure the high level **at the module header** (§ 2.2).
   Record the numbers. Buffer decision made here, not later.
7. With the ESP32 running the **new** firmware, motors still unplugged: verify § 3's state table
   with a meter on the output terminals (forward / reverse / coast / brake / disabled), one side at
   a time. This is the step that retires the "clones differ" risk.
8. Motors connected, **wheels lifted**, one side alone, low duty: does that side's both wheels
   turn? Then both sides. Record a per-side wheel report (this is the report tasks #96, #112, #113,
   #138 have been asking for).
9. Polarity walk: positive duty on both sides → chassis direction consistent → set both `_reversed`
   flags false or swap leads, whichever the observation says.
10. Brake and e-stop: command a drive, then brake; watch it stop hard. Then the physical e-stop in
    the supply lead. Then the heartbeat watchdog (kill the service; the chip must stop on its own).
11. Stall/thermal: hold a wheel at duty 100 briefly, confirm the module limits rather than smokes,
    and **confirm the enable-off pulse actually recovers a latched channel**. This is the test that
    proves the design decision in § 3.
12. Ammeter readings for every step above → closes #103/#106/#112 with real numbers.
13. Only then: wheels down, clear floor, one bounded hold. Then re-tune the profile (§ 7.12).

## 10. Rollback

Keep firmware 2.3.0's binary and the L298N's `l298n:` config block in history (do not delete the
module, keep it wired aside). Rollback = restore the previous `configs/hardware.yaml` section,
`scripts/gen_fw_config.py` regenerate, rebuild, reflash the previous versioned binary, restart the
service. Both halves are dated entries in `HARDWARE_BASELINE.md`, so the state to return to is a
documented fact rather than a recollection.

## 11. What is settled, and what I still need

**Settled by the operator on 2026-11-17:** the Stage A pin map (§ 5), each module's `R_EN`+`L_EN`
joined onto one GPIO (12 LEFT, 15 RIGHT), GPIO 8 is unavailable (sensor), GPIO 15 is available.

**Still needed before I write the config**, in priority order:

1. **How many `RPWM`/`LPWM`/`R_EN`/`L_EN` *groups* does each module's header actually have?** This
   is now the highest-stakes open question in the project, not a formality: if a board has two
   groups and only one is wired, **that side's second motor is not driven at all**, and the
   resulting behaviour — one wheel per side, commands accepted, no fault reported — matches the
   left-side weakness and the "small pulse in left then only right pair keep rotating" report
   exactly. Either parallel the two groups onto the same three GPIOs (recommended, no extra GPIO) or
   wire the second group to its own motor (Stage B, needs four more GPIO).
2. **Which sensor is on GPIO 8, and on which side?** The repo has no record of one; the live
   on-device config may differ from this copy. It needs naming before 8 is mentioned in any plan
   again, and before the pin-budget guard test (§ 8.2) can be written honestly.
3. **`VCC` on these modules: output or input?** (§ 2.1(2)) — decides whether anything may be
   connected to it.
4. The § 2.2 logic-high measurement at the module header, on GPIO 13/14/12 and 10/11/15.

Then your word to write the code, and separately your word to flash. I will not send a motor
command.
