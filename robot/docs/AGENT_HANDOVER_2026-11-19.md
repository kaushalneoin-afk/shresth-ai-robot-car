# AGENT HANDOVER — 2026-11-19

**Written for the incoming AI agent ("Metron 3 Ultra").** It records the current state of this
project, what is *proven*, what is *assumed*, and the single open problem that must be worked next.
Everything marked **MEASURED** was run and read in the session that produced this file. Everything
marked **REPORTED** is the operator's own physical observation, which in this project outranks logs.
Everything marked **OPEN** is unknown — do not treat it as solved, and do not re-derive it from the
older docs, which are frequently out of date about the motor side.

Read in this order: `AGENTS.md` (binding rules) → this file (**§3A if you cannot reach the Pi, §3B if
you are about to deploy, §3C if you are about to flash**) → `docs/BTS7960_DRIVE_SWAP_PLAN.md` →
`docs/HARDWARE_BASELINE.md` (append-only truth log, ~8,500 lines, search it, don't read it linearly).

---

## 1. What this project is

A voice-first, vision-equipped humanoid-faced robot ("SHRESTH" / PieBot) running a Python service on
a **Raspberry Pi 4** that talks to an **ESP32-S3** over UART. The ESP32 owns all real-time electrical
control: four HC-SR04 sonars, battery ADC, and two motor driver modules. The Pi runs perception
(camera, face ID, object naming), speech (Vosk STT + TTS), an Ollama LLM router, and a pygame kiosk
face on an HDMI panel.

Repo root: `C:\Users\kaush\OneDrive\Desktop\ROBOT` (Windows dev box). Runtime target: Linux on the Pi
at `/home/krptech/piebot`. **Windows is only a development host — the code is never run against
hardware there.**

---

## 2. Non-negotiable rules (from `AGENTS.md` plus operator instructions given in-session)

These are not style preferences. Several were written after a specific failure.

1. **Never bypass the motor chain.** `AI → MISSION PLANNER → DETERMINISTIC CONTROLLER → SafetyGate →
   protocol → ESP32 → BTS7960`. There is no `raw_write` path and no script may create one.
   `tests/test_script_motor_hygiene.py` enforces this repo-wide.
2. **Never claim a test passed that you did not run.** No fabricated sensor, motor, camera or battery
   values. Label simulated output as simulated.
3. **Never initiate motion on your own authority.** Every drive in this project is operator-ordered,
   one step at a time, with him watching the wheels. He is the only sensor for wheel behaviour.
4. **Never change a safety margin yourself.** `ultrasonic.front_clearance_cm` (Pi, 25 cm) and
   `FW_OBSTACLE_STOP_CM` (ESP32, 15 cm) are **his** decisions. Lowering them to make a test pass is
   forbidden, and so is working around them.
5. **Never remove, reflash or rewire anything without his explicit word.** He has said this directly:
   *"dont remove any thing keep everthing as it is."*
6. **Reason before firing another bench run.** He stopped me twice for this (*"dont blind any more do
   reasoning"*). If a run cannot produce a new discriminator, do not run it — say what is missing.
7. **Keep the live device usable.** The service holds the cameras, mic and `/dev/esp32` exclusively.
   Measure through the running service via the status socket; take it down only when necessary, and
   **announce the outage with a time estimate before you do.**
8. **Back up before overwriting anything on the Pi**, and diff staged vs deployed first — the live
   config carries edits that do not exist in this Windows copy.
9. **Do not commit unless he asks.** (See §11 — the tree is currently very dirty, that is intentional.)
10. **No secrets in code, logs or UI.** Provider credentials come from the existing systemd drop-in
    mechanism (`/etc/systemd/system/shresth-robot.service.d/80-sarvam.conf`), never a source file.
11. **Report a missing provider honestly.** If the selected voice/API is unavailable, say so and name
    the fallback that actually spoke. Silently substituting a different voice and claiming the
    requested one is active is explicitly forbidden.
12. **Wheels-lifted bench test before any wheeled run** (firmware §6). On the floor, a straight drive
    is a sonar-ended cruise; that is the only place this is enforceable.

---

## 3. Access and tooling (this is where a new agent loses the most time)

**The Pi is reached over SSH through a `scripts/sshpi.py` wrapper. Always run it from the repo root,
not from `robot/`** — the path is relative to the repo root and a drifted cwd produces a confusing
"can't open file …robot/robot/scripts/sshpi.py".

```bash
cd /c/Users/kaush/OneDrive/Desktop/ROBOT
MSYS2_ARG_CONV_EXCL='*' PYTHONIOENCODING=utf-8 PI_SSH_HOST=10.243.53.168 \
  python3.12 robot/scripts/sshpi.py --timeout 60 '<remote command>'
```

- **Credentials are read from the environment** (`PI_SSH_*`); never hardcode them (rule 7 of AGENTS.md).
- **The host is volatile.** It was `10.243.53.168` on a phone hotspot on 2026-11-18. The persistent
  name is `PI_SSH_HOST=krptech.local` (IPv6 link-local). **IPv4 ping, ARP and port sweeps on this LAN
  return false negatives** — do not conclude "Pi is dead" from a failed ping; try the wrapper.
- `sudo -n` is passwordless on the box.
- **A launch command that returns `SSH error:` may still have run.** Never re-fire a motion command
  after a timeout — read the journal and verify first. (Read-only commands are safe to retry.)
- Service: **`shresth-robot.service`** (one merged unit; `auto` mode picks the drive half). It owns
  `/dev/esp32`. `sudo -n systemctl stop shresth-robot` before using the link from a script.
- **Read live status without stopping anything:**
  `timeout 6 nc -w 4 -U /run/user/1000/shresth-status.sock`
  or on the box: `venv/bin/python /home/krptech/bench/read_status.py` (prints `SONAR_CM`,
  `ESP32_FLAGS`, `ESTOP_LATCHED`, `ROBOT_STATE`).
- Bench harness (the sanctioned held-drive instrument): `/home/krptech/piebot/scripts/bench_drive_hold.py`.
- **The ESP32 re-enumerates after the service releases the port.** An open attempted inside that
  window commands zero frames and the run is void. **`sleep 24` after stopping the service** — 12 s
  was measured to be too short (it produced `SerialException: device reports readiness to read but
  returned no data`).
- Firmware builds/flashing are done **on the Pi**, board is an **ESP32-S3 N16R8**: build for
  `esp32s3:CDCOnBoot=cdc`, esptool write at `0x10000`, service stopped. A plain-`esp32` build yields a
  ~290 KB binary that is discardable. See `[[esp32-s3-flash-method]]` in memory / `docs/ESP32_FIRMWARE.md`.
- Screenshots of the live face panel: `grim` with a **positional** filename as user `krptech` on
  `wayland-0`. `scrot` on `:0` returns a blank frame.

### 3A. Connecting the Pi to your agent, from a cold start

The agent does not run on the Pi. It runs on the **Windows dev box** and drives the Pi through
`robot/scripts/sshpi.py` — a non-interactive paramiko executor. Steps in order:

1. **Tooling on the box:** Python 3.12 available as `python3.12`, with `paramiko` installed
   (`python3.12 -c "import paramiko"`). Everything below is run from the **repo root**.
2. **Credentials come from the environment only** — never a source file, never committed:
   `PI_SSH_HOST` (required), `PI_SSH_USER` (defaults to `krptech`), `PI_SSH_PASS`,
   `PI_SSH_PORT` (22), `PI_SSH_BANNER_TIMEOUT` (40). **If `PI_SSH_PASS` is unset the script calls
   `getpass` and blocks on a prompt** — an agent will just appear to hang. There is also a
   gitignored local credentials file mechanism (see `robot/scripts/README.md`).
3. **Get the address from the Pi, not from a scan.** The hotspot hands out a fresh DHCP lease, so the
   IP changes between sessions. Ask the operator, read the IP the panel displays (the status payload
   carries the real device address), or read it on the Pi's own screen.
   **Do not run an IPv4 ping / ARP / port sweep to "find" it — on this network those return false
   negatives and will convince you the Pi is dead.**
4. **Verify the channel with a read-only command:**
   `python3.12 robot/scripts/sshpi.py --timeout 35 'echo PING_OK; hostname; systemctl is-active shresth-robot'`
5. **Decode the three failure modes you will actually hit:**
   - exit **4** `SSH error: timed out` → wrong/volatile host, or the Pi is powered down. Retrying a
     *read* is safe. **Never re-fire a command that launches motion** — a `setsid` launch that returned
     `SSH error:` **did run**. Read the journal instead.
   - exit **4** `[Errno 11001] getaddrinfo failed` → `krptech.local` is not resolving (Windows has no
     mDNS responder here, or the Pi is offline). Fall back to the IP.
   - exit **3** `SSH authentication failed` → `PI_SSH_PASS` wrong or rotated. Ask; don't retry in a loop.
6. `--retry N` re-runs the whole operation on connectivity errors. **Use it only for read-only
   commands** — it will duplicate anything that moves hardware.
7. `--sudo` exists (it pipes `PI_SSH_PASS` into `sudo -S`), but **`sudo -n` is passwordless for
   `krptech` on this box — prefer `sudo -n systemctl …`**. That is what every command in this project uses.
8. **Remember what the service holds exclusively:** `/dev/esp32`, the CSI camera and the microphone.
   `SerialException: … multiple access on port` means **`shresth-robot` owns the port**, not that the
   chip is dead. Stop the service first (and restart it afterwards — see §10).

### 3B. Deploying code to the Pi — the exact procedure used for BTS7960 Stage A

The deploy target is `/home/krptech/piebot`. **The live tree and the live config are ahead of this
Windows copy in places**, so the sequence is: diff → back up → copy → **verify by checksum** → test →
restart → read back.

1. **Diff staged vs deployed first** (`md5sum` both sides, or `tar` a listing). Never assume the box
   matches the repo.
2. **Back up on the box before any overwrite**, and record the path so it can be rolled back:
   ```bash
   sudo -n mkdir -p /home/krptech/piebot/_backup_<tag>
   sudo -n tar czf /home/krptech/piebot/_backup_<tag>/whole_source_tree_before.tar.gz \
     -C /home/krptech/piebot app configs scripts esp32
   ```
   Stage A's backup: 837,347 B at `_backup_bts7960_20261118/`. The macro-fix deploy first saved the
   four files it would replace into `_backup_bts7960_20261118/macrofix_before/deployed_stageA.tar.gz`.
3. **Copy as one `tar` stream over the SSH channel, not per-file `scp`.** 30 files went as one tarball
   for Stage A; 6 for the macro fix. Note `sshpi.py --upload` takes **exactly one LOCAL REMOTE pair** —
   extra pairs on one call are **silently dropped**, which is how a partial deploy happens.
4. **Never overwrite `configs/robot.default.yaml` wholesale.** The live copy carries on-device truth the
   repo does not have: `detection_model: onnx`, `wake_forms`, `bare_motion_words`. Push specific keys,
   or push the file only after diffing it against the device. Same for `configs/hardware.yaml`.
5. **Verify with checksums on both hosts** — `md5sum -c` on the Pi. Stage A: **30/30 OK**; macro fix:
   **6/6 OK**. A deploy you cannot checksum is a deploy you cannot claim.
6. **If firmware config changed, re-run the generator on the box** and prove it is single-source:
   `venv/bin/python scripts/gen_fw_config.py` reproducing `esp32/firmware/robot_car/config/wiring.h`
   and `runtime.h` **byte-for-byte** is the check that was used. Never hand-edit those headers.
7. **Test on the Pi before touching systemd** (AGENTS.md §5):
   `venv/bin/python -m pytest -q` (Stage A: **185 passed, 1 skipped** in 16.79 s) and `ruff check`.
   For **any firmware change the target build is mandatory** — the host harness links no `Arduino.h`
   and let a non-compiling build pass 18 conformance tests once (§11).
8. **Restart with an announced timer and verify**:
   `sudo -n systemctl restart shresth-robot; systemctl is-active shresth-robot` then read the status
   socket and check the startup diagnostics for `[PASS] backends kind=real`, `[PASS] esp32-link`,
   `[PASS] sonar: all 4 sonars echo`, and the expected `[WARN] battery`. **Measured reference outage for
   a full stop → flash → start cycle: 43 s.** Anything much longer than ~60 s is a fault, not a deploy.
9. **Rollback** = extract the backup tarball over the tree, re-checksum, restart the service. That is
   why the tarball is taken first.

### 3C. Building and flashing the ESP32 — only on the operator's explicit word

Everything here runs **on the Pi**, which has the toolchain installed:

- `arduino-cli` **1.5.1** at `/home/krptech/bin/arduino-cli` — **not on `PATH`**, so prefix
  `PATH=$HOME/bin:$PATH` or use the full path. Core `esp32:esp32` **3.3.11**.
  `esptool` at `~/.arduino15/packages/esp32/tools/esptool_py/5.3.1/esptool`.
- **There is a stale second firmware tree: `~/esp32fw/robot_car` is version 2.0.0 and is NOT the flash
  source.** The live tree is `~/piebot/esp32/firmware/robot_car`. Always pass an **absolute** sketch
  path — building the wrong tree produces old behaviour silently.
- Build for the **S3**, `CDCOnBoot=cdc`:
  `arduino-cli compile --fqbn "esp32:esp32:esp32s3:CDCOnBoot=cdc" /home/krptech/piebot/esp32/firmware/robot_car/robot_car.ino`
  Reference output for 2.4.0: **319,061 B flash (24%), 22,928 B RAM (6%)**, `robot_car.ino.bin` 319,216 B.
  **A ~290 KB binary means the plain-`esp32` FQBN was used — discard it.**
- `sudo -n systemctl stop shresth-robot.service`, confirm nothing holds the port, then
  `esptool --chip esp32s3 --port /dev/ttyACM0 --baud 460800 write_flash 0x10000 robot_car.ino.bin`
  → expect `Wrote 319216 bytes … Hash of data verified` and a hard reset via RTS.
- **Read the chip back over the link before starting the service** (`scripts/esp32_diag.py`):
  ```
  diag[INFO]  piebot-esp32 2.4.0; uptime_ms=21
  diag[PINS]  m12,13,14,15,10,11 s4,16,18,21,6,17,5,7 a9 e1 l2
  diag[WATCHDOG_CFG] hb_to=2000ms obs=15cm bav=0/0 pwm=1000
  ```
  That line is the pin map (`m` = motor EN/RPWM/LPWM per side, `s` = 4×trig then 4×echo, `a` = battery
  ADC, `e` = e-stop, `l` = status LED) and the chip's own safety numbers. **Compare it to the wiring you
  believe exists — a mismatch here explains a wheel that will not turn, and no Pi-side change can fix it.**
- Start the service and check the sonar diagnostic: `2/4 echo, NO ECHO EVER FROM front_center,
  front_right` means **`SONAR_FAULT` is latched and every motion command is refused** until each blind
  face gets a target once. That is a physical fix, not a code fix.

---

## 4. The motor chain, with the files that actually decide things

| Layer | File | What to know |
|---|---|---|
| Pi velocity intent | `robot/app/controllers/*` | named moves resolve to a `LinearAngular` target |
| Pi ramp/clamp | `robot/app/motion/…DeterministicMotionController` | acceleration profile, duty from `duty_to_speed_slope_mps` |
| Pi gate | `robot/app/safety/gate.py` | veto on front clearance; **brake is approved in any state, including disarmed** (`:100-113`) |
| Pi hold loop | `robot/app/main.py:_step_move_hold` (`:1401-1461`) | a spoken straight drive re-issues velocity every tick until the gate vetoes or `cruise_max_s` elapses; turns/reverse stay bounded by `move_duration_s` |
| Wire format | `robot/app/communication/protocol.py`, `link.py` | frame classes incl. MOTOR and BRAKE |
| **The refusal site** | `robot/esp32/firmware/robot_car/src/robot.cpp:239-243` | `held = estop \|\| watchdog_expired \|\| obstacle_stop \|\| sonar_fault \|\| battery_critical`; if held and the frame is not a brake → `++nacks; emit(FT_NACK); return` — **`driver_.setDuties()` is never reached.** This is why no Pi-side script can ever "ignore sensors and just spin the wheels". |
| Firmware safety | `robot.cpp:102-126 applySafety()` | see §8 — this holds an open defect |
| Truth table | `robot/esp32/firmware/robot_car/src/motor_levels.h` | header-only, host-tested. `enable=1, RPWM=PWM, LPWM=0` forward; `enable=1, both HIGH` brake; `enable=0` is the **only** state that releases a latched over-temperature trip |
| HAL write path | `robot/esp32/firmware/robot_car/src/arduino_hal.cpp` | all lines written via `analogWrite` (8-bit, 1 kHz defaults) except `EN`, which is `digitalWrite`. **Do not add `analogWriteFrequency()`/`analogWriteResolution()` calls** — that change once produced accepted frames, zero NACKs and no rotation. Boot order deliberately writes every motor line LOW *before* `pinMode(OUTPUT)`. |
| Latch-clear pulse | `robot/esp32/firmware/robot_car/src/motor.cpp:41-55` | a coast/brake→torque edge costs 50 ms of both ENs LOW (`FW_FAULT_CLEAR_MS`). It happens **once per start**, so a fault that latches mid-run stays dead for the rest of that window |

**Flag bits** (`SF_*`): `0x80 POWERED_ON`, `0x08 SONAR_FAULT`, `0x04 OBSTACLE_STOP`, plus `0x02` which
clears once the Pi's first heartbeat arrives. So `128`/`0x80` = healthy and idle; `132`/`0x84` =
obstacle stop active; `136` = sonar fault; `130` = boot/pre-heartbeat.

**Sonar liveness rule (firmware ≥2.3.0, verified live):** `sonar_fault_ = sonar_.unprovenCount() != 0`.
It is a **per-channel one-way latch on "has this beam ever echoed"** — a beam that has proven itself
and then goes silent is an *empty channel* (`SONAR_NO_TARGET_CM = 400` on the Pi), not a fault. It
clears the instant a blind face gets a target, **no reboot needed**. This is what unblocked motion on
2026-11-18 after days of `SONAR_FAULT`.

---

## 5. Hardware truth as of 2026-11-19

- **Motor driver: two BTS7960 43 A modules, one per chassis side** (front + rear wheel of that side in
  parallel on one OUT pair). This replaced the L298N, which was proven to be the capacity ceiling, not
  a config problem. Board: "Double BTS7960 43A H-Bridge" (robu.in SKU 456144, silkscreen "HW-039").
  Both module grounds bonded to ESP GND by the operator; the two enable pins per side are bridged by him.
- **Pin map (firmware 2.4.0, `diag PINS` reads `m12,13,14,15,10,11`):**
  LEFT `EN 12`, `RPWM 13`, `LPWM 14` — RIGHT `EN 15`, `RPWM 10`, `LPWM 11`.
- **Sonars:** front_left trig 4 / echo 6, front_center 16/17, front_right 18/5, rear 21/7. Battery ADC
  GPIO 9. `estop` declared on GPIO 1, status LED on GPIO 2 — **neither is physically installed.**
  GPIO 1 and 2 are therefore free and are the natural candidates for the two modules' `ST` readback.
- **Motor supply:** was ~12 V; **on 2026-11-18 ~20:40 IST the operator replaced the 12 V power source**
  because the old one was unstable. It powers the whole robot — swapping it **power-cycled the Pi and
  the ESP32** (MEASURED: boot 20:42:09, service PID 1233 up 20:42:33).
- **Battery voltage is NOT sensed.** `battery_mv: null`, `battery_health: unknown`, and the boot
  warning `battery UNAVAILABLE: the ESP32 answers but reports no plausible ADC sample`.
  `battery.protect_motion: false`, so **nothing gates motion on it** — it is advisory only. Consequence
  you must plan around: **supply sag under load is invisible from software.** Watch the pack with an
  external meter.
- **Camera:** CSI `ov5647` is the working eye (`ground:ov5647`, ONNX detector loaded). USB GEMBIRD is
  used for faces only and its FOV cannot be widened by software.
- **Live config values read off the Pi on 2026-11-18** (this Windows copy may differ — always re-read):
  `commands.cruise_max_s: 8.0`, `ultrasonic.front_clearance_cm: 25.0`, `move_duration_s: 3.0`,
  `motion.max_duty: 100`, `max_forward_speed_mps: 1.0`, `max_reverse_speed_mps: 0.5`,
  `max_yaw_deg_s: 180`, `calibration.duty_to_speed_slope_mps: 0.01`,
  `hardware.yaml obstacle_stop_cm: 15`, `controller.fault_clear_ms: 50`.

---

## 6. THE OPEN PROBLEM: commands are accepted, the wheels do not turn

This is the front line. Read this section before touching anything motor-related.

**Headline: no wheel rotation has ever been observed on the BTS7960 modules.** Every historical
"the wheels turned / all four rotated / right pair is healthy" report in `HARDWARE_BASELINE.md` and in
memory belongs to the **L298N era**. Do not carry those conclusions over.

### MEASURED — every hold this session, with the operator watching the wheels

| Run | Command | Frames approved | Chip refusals | Duty actually held | Operator report |
|---|---|---|---|---|---|
| old supply | LEFT only, 4.08 s @60 | 40 | 0 | continuous | "nothing moved" |
| old supply | RIGHT only, 20 s @60 | 206 | 0 | continuous | "nothing moved" |
| old supply | **BOTH @100, ~6.3 s** | 78 | **0** | `L=100 R=100` held 62 frames | "nothing moved" |
| old supply | BOTH @100, 8 s (rear on the line) | 62 | **11 × `OBSTACLE_STOP`** | never — 11 ramp restarts | void run |
| **new supply** | **LEFT only, 8 s** | **80** | **0** | `L=60 R=0` held ~7.8 s, 3 duty changes total | **not yet reported** |

So the ESP32 has been proven, repeatedly, to drive all six GPIO lines with exactly the requested
numbers, with no NACKs and no watchdog resets, on both supplies.

### What is therefore ruled OUT (do not re-investigate)
- Sensor/state vetoes as the cause (0 refusals in the clean runs).
- The Pi↔ESP32 link, the protocol, the Pi `SafetyGate`, the command watchdog.
- The pin map being wrong (the chip reports it back).
- Configuration values as the blocker.
- "The software needs one more change." **Another uninstrumented run is not a discriminator.**

### What is NOT ruled out — the three meter readings that decide it
All between the ESP32 pad and the BTS7960 die. Between them sits a **74AHC244** input buffer that we
have never confirmed has a rail. `docs/BTS7960_DRIVE_SWAP_PLAN.md` §2.2 predicted this symptom in
writing: *"an accepted command, no NACK, and a wheel that does not turn."*

1. **`VCC → GND` on each module, board powered from the motor rail, nothing attached to VCC.**
   ~5 V → it is a regulator *output*, leave it open, cleared.
   0 V / floating → it is a supply *input*, so the 74AHC244 has **no rail**, no input signal reaches
   the chip, and **no duty at any level has ever been able to move a wheel.** Fix: feed that pin 5 V
   from the **Pi's 5 V pin, never 3.3 V**, and no motor attached until that is done.
2. **Continuity, boards unpowered: `R_EN ↔ L_EN` on the same side.** These boards are documented as
   *not* internally bridged — "they must be bridged manually." A floating enable = a module that may
   never turn on (or turns on at boot).
3. **Logic HIGH *at the module header*, not at the ESP32 header** — with a buffer in between, 3.3 V at
   the ESP32 tells you nothing. Accept **> 3.7 V**; under ~3.4 V the fix is a 5 V **74AHCT**-family
   buffer (the `T` suffix, VIH ≈ 2.0 V) — **not** a resistor divider, **not** a 3.3 V part.
   Safe way to hold the lines HIGH for this measurement with **zero torque**: a **BRAKE frame** is the
   one frame class the ESP32 accepts while any hold is active, and under the truth table it drives both
   `EN` lines and all four direction lines HIGH. Chassis cannot move.

### Still unproven, and cannot be seen without a `ST` wire
Over-temperature on this chip **latches** until the enable cycles LOW. Firmware does give a 50 ms
release pulse at every start, but that is one pulse per start, not a diagnosis. **A latched fault is
invisible to the Pi today.** The offer on the table, awaiting the operator's word: wire the two
modules' `ST`/status outputs to **GPIO 2 and GPIO 1** (declared, uninstalled) in firmware **2.5.0** so
a trip raises a real flag instead of silence.

---

## 7. Open firmware defect #177 — direction-blind obstacle stop

**MEASURED 2026-11-18 ~20:50 IST.** `applySafety()` (`robot.cpp:102-109`) sets `obstacle_stop_ = true`
if **any** of the four channels reads `<= FW_OBSTACLE_STOP_CM` (15 cm) — **including the rear beam.**
`robot.cpp:239-243` then refuses every torque frame. Net effect:

> **Something behind the robot stops it from driving forward.**

Proof: with `rear=15cm` / `flags 0x84`, an 8 s forward hold took **11 chip refusals**, each one
collapsing the duty ramp back to 20, so it never held full duty; three minutes later with `rear=17-18`
and `flags 128`, the same style of hold ran **80 frames with 0 refusals**. This single reading also
voids any conclusion drawn from a run whose pre-flight shows `rear <= 20` — **check the rear before
every bench run, and if it is near 15 cm, ask the operator to clear the floor behind the chassis
rather than firing a run you already know is void.**

Fix (needs the operator's word to flash): make the veto direction-aware — forward held by the three
front beams, reverse held by the rear. **Do not change the 15 cm value.** Note the Pi side already
treats the rear separately (it only judges `front_clearance_cm` for forward), so the chip is currently
the stricter, dumber authority.

---

## 8. Known defects and honesty items that are live right now

- **The requested Hindi voice is NOT speaking.** Repeatedly in the journal:
  `tts_voice: 'espeak-ng hi+m1 FALLBACK - sarvam bulbul:v3 speaker=shubh lang=hi-IN pace=1 not
  selected: SARVAM_API_KEY is unset'`. Tasks #161/#163. Per rule 11 this must always be stated as a
  fallback, never presented as Sarvam Bulbul. The key belongs in the existing systemd drop-in, not in
  any file in the repo.
- **Voice gate is room-derived and drifts.** MEASURED boot line: `gate=527 rms, room floor p95 293`.
  An older boot read `gate=897`. Never copy a stale threshold — **read the boot `gate=` line before
  tuning**, or you will deafen the robot. (The mic scale dropped ~50× since October; a stale 1200
  already did exactly that.)
- **Bare direction words drive with no wake name** by the operator's explicit authorisation:
  `['forward','backward','left','right','move forward','move backward','turn left','turn right']`.
  Do **not** "fix" that as noise. The list lives only on the Pi.
- **A `forward` spoken during a service stop is silently dropped** (MEASURED 20:49:53: heard, then
  `robot stopping; motors halted via safety stop`). Expect this whenever you are restarting around a test.
- **`bench_drive_hold.py`'s `VERDICT` line can mislead.** It counts *any* zero/brake frame as
  "INTERLEAVED — the wheels got interrupted power". In the duty-100 run that line fired because of a
  single sonar sample that read `0cm` at t=2.39 s while the drive itself was continuous. **Read
  `duty timeline` and `veto reasons` for the truth, not the VERDICT sentence.**
- **`_on_drive_refusal` / cruise bookkeeping:** `move hold ended (cruise window elapsed)` means a full
  `cruise_max_s` (8 s) of accepted frames with no veto — a genuinely clean drive. A veto instead logs
  `move hold stopped by the gate: …`. Production logs prove *acceptance*, not duty level; only the
  bench harness prints duty. Do not claim duty numbers from the journal.
- **One-sided commands are yaw-capped at duty 60.** `--wheel-duty 100` on `--channel left` lands at
  **L=60 R=0** because the pivot exceeds `max_yaw_deg_s: 180` and the harness clamps instead of
  exceeding a configured limit. **Only `--channel both` can put duty 100 on a module.** Say this to
  the operator before a left/right test so a 60-duty run is not read as a full-duty one.
- **The 10 cm wish is unmet and is the operator's decision.** He asked that motion continue until a
  *real* 10 cm reading. 10 cm is **below both** current margins (Pi 25, ESP32 15), so it cannot be
  honoured without him lowering them and reflashing. Never do that unprompted. Tasks #168/#169/#170.
- `docs/HARDWARE_BASELINE.md` **has not yet been updated with the 2026-11-18 evening BTS7960 bench
  runs.** AGENTS.md §2 requires it. Deliberately deferred pending the meter numbers — do it as soon as
  they land, including the runs table in §6 above.

---

## 9. What is working — do not re-build this

- **Voice loop is real end to end**: mic → Vosk STT → deterministic-aware AI router → TTS → speaker.
  Proven earlier at **0.855 confidence, 2.27 s mic→speaker** naming an object aloud ("That is a
  bottle."). STT decode was the whole latency. Hindi speech into the English model arrives as garbage
  and is dropped as "not an ask"; `small-hi` was trialled, works (12/15 Devanagari) but decodes at
  ~4× realtime and was **reverted on purpose** — do not re-litigate without measuring.
- **Face UI**: blinking and lip-sync are **panel-verified by measurement off the physical display**.
  Two cosmetic defects remain open (see project memory `face-animation-panel-verified`).
- **Vision**: CSI `ov5647` + ONNX `yolo11n` loaded and answering object questions through the
  conversation path; face registry greets one enrolled identity (6 photos, threshold 0.80).
- **Startup pre-flight is healthy** when it reads: `[PASS] backends kind=real`, `[PASS] esp32-link`,
  `[PASS] sonar: all 4 sonars echo`, `[WARN] battery` (expected).

### Dead ends — proven, do not retry (each cost hours)
- **YOLO-World**: too slow and hallucinates on empty frames. **MobileCLIP** naming scores cannot
  separate an empty desk from a real pen. Both measured, both rejected.
- **`yolo11n` has exactly 80 slots**: box / lock / headphones / pen can never be named. Moondream is
  not a fallback for fact-naming.
- **Colour/luma finger segmentation on the CSI eye**: the hand is *cooler* than the bench, so no colour
  or luma rule can segment it. White balance cannot help. Proven.
- **MediaPipe landmarks**: the CPU has no `aes` feature; every wheel faults at session create. Never retry.
- **USB camera FOV**: GEMBIRD has no zoom/focus/crop; 640×480 YUYV is its max.
- **Any Pi-side script that skips sensor reads**: cannot work — `robot.cpp:239-243` NACKs before
  `setDuties()`. There is no blind/ignore-sonar knob in the firmware; do not go looking for one.
- **"One side starts before the other"**: that is a designed profile (`forward_start` leads RIGHT),
  not a fault. Check the flags before believing a side report.
- **Motion finger tier needs ~2 min of hand-free uptime after every restart** before it answers.
  "Not seen this place empty" ≠ broken.

---

## 10. Reproducing a bench run (the exact shape, used 5 times on 2026-11-18)

```bash
cd /c/Users/kaush/OneDrive/Desktop/ROBOT && \
MSYS2_ARG_CONV_EXCL='*' PYTHONIOENCODING=utf-8 PI_SSH_HOST=<current-ip> \
python3.12 robot/scripts/sshpi.py --timeout 280 '
  cd /home/krptech/piebot || exit 1
  venv/bin/python /home/krptech/bench/read_status.py 2>&1 | grep -E "SONAR_CM|ESP32_FLAGS|ESTOP_LATCHED"
  # ABORT if OBSTACLE_STOP / SONAR_FAULT / ESTOP, or if rear <= 20 cm
  sudo -n systemctl stop shresth-robot; sleep 24          # tell the operator: ~60 s outage
  sudo -u krptech -E HOME=/home/krptech ROBOT_MODE=hardware-test \
    PIEBOT_UART_PORT=/dev/esp32 PYTHONPATH=/home/krptech/piebot \
    venv/bin/python scripts/bench_drive_hold.py --channel both --linear-mps 1.0 --hold-s 8 \
    > /home/krptech/bench/run.log 2>&1
  grep -E "HOLD|frames:|veto reasons|duty values|duty timeline|peak|VERDICT|EXPECTED|ESP32 uptime" /home/krptech/bench/run.log
  sudo -n systemctl restart shresth-robot; systemctl is-active shresth-robot'
```

Always: pre-flight → announce the outage → `sleep 24` → one run → **restart the service** → verify
`active` → then ask the operator what the wheels did and report refusals honestly, including any
transient `0cm` sonar sample. Useful flags: `--channel {both,left,right}`, `--wheel-duty`,
`--named-move {forward,backward,left,right}` (exercises the shipped startup profile exactly as voice
does; mutually exclusive with `--channel`), `--angular-rps` (both-channel only).

---

## 11. Repo state — read this before you touch git

**233 uncommitted paths** on `main` (HEAD = `7c545ee docs: record the boot that vision-only won…`).
Uncommitted and un-backported-to-git: **the entire BTS7960 Stage A migration** (config models, pin
generator, `motor_levels.h`, `arduino_hal.cpp`, tests, docs), the merged single service, the AI
router, voice retuning, vision tiers, face rig, and the **deletions** of `app/dashboard/*` and
`app/ai/voice_integration.py`.

- **Do not commit.** Rule 9. It is also unsafe right now: the live Pi carries config edits that this
  copy does not, so a commit would freeze a tree that disagrees with the running robot.
- Before trusting any file here, **diff it against `/home/krptech/piebot`** on the box.
- `ruff check` and `pytest` run from `robot/`. **A firmware change is not verified until the target
  build actually runs** — the host harness links no Arduino headers, and that exact gap let a build
  fail on the chip while the suite was green (`Line::LOW` colliding with Arduino's `#define LOW 0`).

---

## 12. Task ledger — the ones that are actually live

The repo's task list has ~180 entries and most are stale or completed. The frontier is:

- **#176** *(in progress, the front line)* — meter the BTS7960 logic path: VCC rail, EN level at the
  module header, `R_EN↔L_EN` bridge. See §6.
- **#171** — control-group count per module (count the BTS7960 packages: 4 chips = 2 independent
  bridges → per-wheel control becomes possible; 2 chips = 1 bridge = one side per board). Also: name
  the sensor on GPIO 8, and settle VCC direction.
- **#172** — the 3.3 V logic-high verification at the module inputs (= §6 item 3).
- **#177** — direction-aware `obstacle_stop` in firmware. Needs his word to flash.
- **#168/#169/#170** — the wheels-lifted commissioning sequence, startup duty for a loaded chassis,
  and the sonar-closed-loop cruise. All blocked behind #176.
- **#161/#163** — Sarvam Bulbul v3 properly end to end (currently the espeak-ng fallback).
- **#93/#168** — the first wheels-lifted 2.4.0 bench report, still owed.
- Plus the standing offer: **`ST` → GPIO 1/2 readback in firmware 2.5.0.**

---

## 13. First six things for the incoming agent

1. Ask the operator for the **current** Pi address, set `PI_SSH_HOST`/`PI_SSH_PASS` in your
   environment, and run the §3A step-4 read-only ping before anything else. Never hunt the Pi with a
   network scan.
2. `cat` the live config and status socket before believing anything in §5 — the Pi is the truth.
2. Ask the operator: **"what did the four wheels do during the 8 s left-channel hold at duty 60?"**
   That answer picks the branch and is the only missing datum from 2026-11-18 21:41 IST.
3. Then get §6's three meter readings. **Take no further motion runs until one of them changes the
   picture** — the chain is proven and another run cannot tell you anything new.
4. Write the results into `docs/HARDWARE_BASELINE.md` with probe locations and timings, and into
   `docs/BTS7960_DRIVE_SWAP_PLAN.md` §7 status.
5. Never fire a run without a pre-flight sonar read and an announced outage, and never, ever move a
   safety margin to make a test pass.

*Compiled 2026-11-19 from the 2026-11-18 session. Live bench state as of the last command in that
session: firmware 2.4.0, `flags 128 POWERED_ON`, all 4 sonars echoing, gate `armed`,
`robot_state ready`, service `active`.*
