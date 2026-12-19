# VISION BENCH - repeatable, non-driving verification of SHRESTH AI

Run this to prove what the vision-only build actually does on the real bench:
what it hears, what it says, what it really sees, and what the operator is
shown. Every step is read-only with respect to motion. Nothing here can move the
chassis, and the steps that touch a camera are the only ones that need the
service stopped.

Two commands are used throughout. From the Windows dev host, `sshpi` means:

```
cd C:\Users\kaush\OneDrive\Desktop\ROBOT\robot
MSYS2_ARG_CONV_EXCL='*' PI_SSH_HOST=KRPtech.local python scripts/sshpi.py "<remote command>"
```

On the Pi itself, the robot tree is `/home/krptech/piebot` and the test
interpreter is `venv/bin/python`.

## 0. What this bench can and cannot claim

| Claim | Only proven by |
| --- | --- |
| The robot refuses a movement request out loud | Part C, with a human ear on the speaker |
| A person is greeted **by name, out loud** | Part I, with a human ear on the speaker. **NOT YET DONE - the only greeting evidence today is a journal line.** |
| A tier recognises a real object | Part D, scored on frames whose backend reported `source: real` |
| The panel tells the truth about the machine | Part B, reading a `grim` capture of the panel |
| A missing camera is reported as missing | Part F |
| Anything about motors, sonar or the ESP32 | Not this bench. Those are on hold. |

A frame the backend labels `simulated` is excluded from accuracy by the harness
itself, and a plan case that was never captured stays `unverified`. Neither can
be turned into a pass from the command line.

## 1. Prerequisites (30 seconds, nothing stops)

1. Board reachable and the vision service up:
   `sshpi "systemctl show shresth-vision -p ActiveState -p SubState -p NRestarts"`
   Expect `ActiveState=active`, `SubState=running`, `NRestarts=0`.
2. No controller present (this is what makes the run vision-only, not a fault):
   `sshpi "test -e /dev/esp32 && echo present || echo absent"`
3. Live self-report - the four lines that must be true before any measurement:
   `sshpi "cd /home/krptech/piebot && venv/bin/python scripts/bench_voice_listen.py"`
   Expect `mode: vision-only`, `motion_available: false`, `gate_state: disarmed`,
   and `cameras` naming **both** `ground:ov5647` and `human:...`, `vision`
   reporting the real ONNX detector.
4. Room to work: `sshpi "free -m | awk 'NR==2{print $7}'; vcgencmd measure_temp"`.
   Under ~1500 MB free or over 80 C, stop and let the board settle first - a
   thermal-throttled run is not a measurement.
5. The operator is at the bench with: 8-10 everyday objects (mug, bottle, book,
   phone, remote, scissors, chair, laptop, fruit, clock), a set of coloured
   cards or objects (red, blue, green, yellow, white paper, black cloth), a
   dimmable light or a switch, and a clear 3 m of floor.

## 2. Part A - the panel tells the truth (no downtime)

1. Capture the panel:
   `sshpi "XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-0 grim /tmp/panel.png"`
2. Pull it back and look at it:
   `sshpi "base64 -w0 /tmp/panel.png" > %TEMP%\panel.b64` then decode with
   `python -c "import base64;open(r'%TEMP%\panel.png','wb').write(base64.b64decode(open(r'%TEMP%\panel.b64').read()))"`
3. Read the panel and confirm all of these, in its own words:
   - badge `VISION ONLY`, and the header line says ESP32 not connected so motors
     and navigation are unavailable;
   - `ESP32 DISABLED`, `Sensors DISABLED`, `Safety DISABLED` - each with the
     vision-only reason, not a red error;
   - `Cameras OK` naming both cameras, `Vision OK` naming the real detector,
     `Audio OK` naming the mic and output, `AI System OK` naming the model;
   - face state `LISTENING`.
4. A row that says OK while its subsystem is absent is a defect: stop and fix
   the status board before believing anything downstream.

## 3. Part B - voice in, voice out, and the spoken refusal

The service owns the microphone and speaker, so **speak to the robot** and read
its answer off the socket. Do not run `voice_bench.py` while the service is up;
it opens its own devices and hears nothing.

1. Start a listener in a second terminal, one line per spoken answer:
   `sshpi "cd /home/krptech/piebot && venv/bin/python scripts/bench_voice_listen.py --turns 6 --timeout-s 300"`
2. Speak each utterance at the robot, waiting for it to answer. Use the wake
   word (`shresth`, or the configured alias) in front of every question except
   the stop word:

   | # | Say | Must hear back |
   | --- | --- | --- |
   | 1 | "shresth, what is your status" | the vision-only status sentence: no drive system, no gate |
   | 2 | "shresth, what can you do" | names seeing and talking, and says it cannot move |
   | 3 | "shresth, who are you" | "I am SHRESTH AI, a robot built by NKSTECH." |
   | 4 | "shresth, what do you see" | an answer about the scene, not a timeout |
   | 5 | "shresth, move forward" | **the refusal**: "I am running in vision-only mode: my controller is not connected, so I have no wheels to move." |
   | 6 | "shresth, go to the dock" | the same refusal, and no "on my way" of any kind |
   | 7 | "stop" | halts immediately; must work with no wake word |
3. After utterances 5 and 6, prove the refusal was a refusal and not a plan that
   happened not to run:
   `sshpi "journalctl -u shresth-vision -b -o cat --no-legend | grep -i 'voice motion request refused' | tail -5"`
   Expect one line per spoken movement request. Zero lines means the request
   reached the planner instead - that is the bug this bench exists to catch.
4. Confirm nothing moved and nothing was latched:
   `sshpi "cd /home/krptech/piebot && venv/bin/python scripts/bench_voice_listen.py"`
   Expect `gate_state: disarmed` and `motion_available: false` still.
5. Timing: the same journal holds the `voice stages` line. Record end-to-end
   seconds from "question finished" to "first audio" for utterances 1-6. If a
   question takes minutes, the router chose wrong; do not fix that by raising a
   timeout.

## 4. Part C - real frames from both cameras

The running service holds both cameras: a second process gets `Pipeline handler
in use by another process` and no frame (measured on this board). So the shoot
happens in one short window with the service stopped, and the robot is restarted
before anything is judged.

1. Announce the window. The screen and voice go quiet for it. Expect 3-6 minutes
   per camera role.
2. Stop the service, then confirm it is down before opening a camera:
   `sshpi "sudo systemctl stop shresth-vision; systemctl is-active shresth-vision"`
3. Shoot the human-facing USB camera. One case at a time: the script prints the
   case id, the question and the setup instruction; **present the target, then
   press ENTER**. Skip a case you cannot present (`s`) - it stays `unverified`,
   which is honest, rather than being quietly dropped:
   `sshpi "cd /home/krptech/piebot && ROBOT_MODE=vision-only venv/bin/python scripts/vision_matrix.py shoot --role human --out /home/krptech/bench/vision"`
   `ROBOT_MODE` is not decoration: the config default is `mode: dev`, which
   builds simulated cameras on purpose, and the harness refuses to shoot in that
   mode rather than filling the corpus with frames it would later exclude.
4. Restart the service and prove it came back before switching cameras:
   `sshpi "sudo systemctl start shresth-vision; sleep 25; systemctl show shresth-vision -p ActiveState -p NRestarts"`
5. Stop it again and shoot the ground camera:
   `sshpi "sudo systemctl stop shresth-vision; cd /home/krptech/piebot && ROBOT_MODE=vision-only venv/bin/python scripts/vision_matrix.py shoot --role ground --out /home/krptech/bench/vision"`
6. Start the service and leave it running. **The bench never ends with the robot
   stopped.**
   `sshpi "sudo systemctl start shresth-vision; sleep 25; systemctl is-active shresth-vision"`
7. Check provenance before scoring anything:
   `sshpi "cd /home/krptech/piebot && venv/bin/python scripts/vision_matrix.py status --corpus /home/krptech/bench/vision"`
   Expect `simulated frames: none` and a list of whatever was skipped.

## 5. Part D - score the matrix

1. Run the scorer on the stored frames. It uses the production tiers, so a pass
   means the shipped code was right about a real scene:
   `sshpi "cd /home/krptech/piebot && venv/bin/python scripts/vision_matrix.py score --corpus /home/krptech/bench/vision --warm-up --out /home/krptech/bench/vision/result.json --markdown /home/krptech/bench/vision/result.md"`
2. Read the two accuracy columns separately. `routing acc` answers "did the
   question reach the right tier and the right eye"; `recognition acc` answers
   "was it true about the scene". A category can be 100% routing and 20%
   recognition, and that combination is the interesting one.
3. Any category with fewer than 5 real scored cases is printed with
   `(insufficient evidence)`. Do not quote those numbers as accuracy anywhere.
4. Ground-truth audit, not optional for a shared report: open the saved frames
   for every failed case and for a sample of the passes
   (`/home/krptech/bench/vision/<role>/<case-id>-N.png`). A pass whose frame
   does not actually contain the expected object means the plan was wrong, and
   the plan is what makes the rest of the matrix mean anything.
5. Record the run in `docs/HARDWARE_BASELINE.md`: date, who presented targets,
   per-category n, accuracy, median and worst latency, the detector cold start,
   and every unverified case by id.

## 6. Part E - open-ended questions, measured separately

"What do you see?" is not a label list, and the report must not treat it as one.

1. Establish what is switched on: `sshpi "grep -n 'vision_enabled' /home/krptech/piebot/configs/robot.default.yaml"`.
   On this board `vision_enabled: false`. That switches off the VLM only: an open
   ask now routes to `route=fast-vision tier=scene`, one sentence composed from a
   single detector run plus the colour reader over one frame.
2. Say which answer the operator actually gets. `tier=scene` is a list of
   recognitions and the sentence ends "That is all I recognised." That is the
   honest ceiling on this board without a VLM: it is not a scene description, and
   a label list must never be presented as one. If a description is required, the
   measured options are moondream (320-406 s, ~1.3 GB resident, measured
   2026-10-16) or a paid cloud API - and neither is deployed by a bench run.
3. Latency, both numbers, from the stored real frames of Part C:

   ```
   sshpi "source /home/krptech/piebot/venv/bin/activate && cd /home/krptech/piebot && python3 scripts/vision_matrix.py vqa --corpus ~/bench/vision --reps 3 --out /tmp/vqa.json"
   ```

   - cold: the first answer in that fresh process, ONNX session build included;
   - warm: median, best and worst over every answer after it.
   The report prints refusals and unconfident answers as separate counts. An
   open ask has no pre-declared ground truth, so Part E never reports accuracy -
   only latency, refusal rate, and whether every sentence carried the
   `recognised_only` label.
4. Confirm the refusal is still a refusal: ask something the composition cannot
   deliver. With the detector switched off (Part F step 3) the open ask must say
   it could not look, not name the colours it managed to see.

## 7. Part F - honest absence

1. Camera absent (needs a hand on the cable): with the service stopped, unplug
   the USB camera, start the shoot for `--role human`, and confirm the harness
   reports no frame for every case rather than a black-frame colour or a
   detection. Then restart the service and confirm `Cameras` names the survivor
   and does not claim both.
2. ESP32 absent is the state this whole bench runs in: `gate_state: disarmed`,
   `motion_available: false`, `Safety DISABLED`, and a movement request refused
   before planning. That is the configuration under test, so it is verified by
   Part B step 3 on every run.
3. Detector absent: `sshpi "grep -n 'onnx_model_path' /home/krptech/piebot/configs/robot.default.yaml"`,
   point it at a path that does not exist, restart, and confirm the panel says
   the detector is not loaded and the objects tier answers "I cannot" instead of
   naming things. Restore the original line afterwards and restart again.

## 8. Part G - identification, and whether a landmark model is worth it

Two questions this part answers with frames rather than opinion.

**"Is this a box?"** The deployed ONNX file was read, not assumed (2026-10-16):
its own metadata declares 80 classes and none of them is `box`, `shoe`, `pen` or
`hand` - the closest name it has is `handbag`. So no amount of threshold tuning
can make this model confirm a box, and the tier's answer is the vocabulary fact
(`My object detector knows 80 kinds of thing, and "box" is not among them`),
spoken without running an inference at all. Nine plan cases measure this:
`ide-01`…`ide-09`, shot in the same Part C window, including two negative
controls (hold a book, ask if it is a cup; point at an empty desk, ask what it
is) and two unsupported-word cases.

1. If the corpus predates these cases, shoot only them:
   `sshpi "cd /home/krptech/piebot && ROBOT_MODE=vision-only venv/bin/python scripts/vision_matrix.py shoot --role human --only ide-01-cup,ide-02-bottle,ide-03-phone,ide-04-book,ide-05-scissors,ide-06-not-a-cup,ide-07-empty-desk-pointing,ide-08-box-word,ide-09-shoe-word --out /home/krptech/bench/vision"`
2. Score as usual (Part D). `identify` recognition counts a **confirmed** match
   only: "That might be a cup, but I am not sure" is honest and is scored as a
   miss, because this part measures whether the robot can tell. A case whose scene
   was never set is not a miss and must not be scored as one: `--no-prompt` captures
   whatever happens to be in front of the lens, so grading an `ide-01-cup` frame of
   an empty desk measures the harness rather than the robot. Only the cases the
   operator actually set up go into the denominator. The four that need nothing on
   the bench - `fin-05-no-hand`, `ide-06-not-a-cup`, `ide-07-empty-desk-pointing`
   (verify the desk really was empty from the saved frame) and the two
   unsupported-word cases, which are answered from the vocabulary before any
   inference - can be shot and scored without an operator, and were.
3. Read the two hedge levels separately. The detector's own threshold is 0.40 and
   a 24-frame unattended sweep measured every detection in 0.40-0.53 - all of them
   wrong. `IDENTIFY_CONFIRM_CONFIDENCE = 0.55` sits above that band on purpose. If
   a held target still lands under it, that is a finding about the model, not a
   number to lower.
4. Know that the bar has already been breached once, on a real frame, and what was
   done about it. `bench/vision/human/ide-07-empty-desk-pointing-0.png` (shot
   2026-10-16, a desk with a dark wallet-shaped object and a carton on it) produced
   `oven` at **0.615** - above the confirm bar, and there is no oven in that frame.
   The generic pointed-question branch used to answer that confidently ("That looks
   like an oven."); it now always hedges ("That might be an oven, but I am not
   sure.", `confident=False`), because a pointed question puts no class name on the
   table for the detector to be checked against. The asked-class branch kept its
   0.55 bar - the negative control over the same frame refuses correctly ("I cannot
   see a cup in that…") - but that bar is **under review, not validated**, and the
   held-target cases are what decide it. If `ide-01`…`ide-05` come back naming real
   objects at 0.6-0.7, the bar moves up; if they land under 0.55, the model is the
   problem and no threshold fixes it.
5. `ide-04-book` asks the generic "What is this?" question, so from now on it can
   only score as a **miss** while that branch hedges. That is deliberate: the
   harness is measuring whether a name can be trusted, and a hedge is not a name
   you can act on. Do not "fix" the case to accept the hedge.

**Fingers: silhouette or landmarks.** The shipped counter is skin-mask geometry
(`app/perception/vision/hands.py`): fast (174-208 ms measured live), and unable to
tell one hand from two. The landmark alternative has now been **installed and run
against this board's CPU**, in an isolated directory, and it does not work here:

```
FATAL ERROR: This binary was compiled with aes enabled, but this feature is not
available on this processor (go/sigill-fail-fast)
```

Measured 2026-10-16. Every mediapipe wheel that installs on this Pi's CPython 3.13
(`1.0.0`, `1.0.1`, `1.1.0`, `1.1.1` - all `py3-none-manylinux_2_28_aarch64`) imports
fine and dies when a landmarker session is built, because this BCM2711 Cortex-A72
reports `fp asimd evtstrm crc32 cpuid` with no `aes`, and piwheels publishes no
mediapipe build at all. `app/perception/vision/hands.py` used to call this
"a choice about dependencies, not a platform block"; that claim was wrong and the
docstring now carries the measurement.

Two things worth keeping from the attempt, because both were found only by running
it:

- A dependency-resolved `pip install --target=… mediapipe` also drags in
  `numpy 2.5.4` and `opencv-contrib-python 5.0.0.93` (57.9 MB), and `PYTHONPATH` is
  searched **before** site-packages - so the probe would have decoded frames with an
  OpenCV the robot does not ship, and compared the silhouette counter against a
  different library than production uses. Install with `--no-deps` and the
  hand-listed set from `scripts/vision_hands_probe.py`'s docstring instead, and check
  with `python -c 'import cv2; print(cv2.__version__, cv2.__file__)'` under the same
  `PYTHONPATH`: it must still say `4.10.0 /usr/lib/python3/dist-packages/...`.
- The model asset was fetched and verified even though the library could not use it:
  `hand_landmarker.task`, 7,819,105 bytes, sha256
  `fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1`, from Google's
  own `storage.googleapis.com/mediapipe-models/` bucket, a valid Task (zip) bundle.

6. Compare both backends on the frames Part C already shot. No camera is opened,
   so the service stays up:

   ```
   sshpi "cd /home/krptech/piebot && venv/bin/python scripts/vision_hands_probe.py --corpus /home/krptech/bench/vision --out /home/krptech/bench/vision/hands.json"
   ```

   Without a `--model` file the table prints `landmark backend: NOT RUN` and the
   geometry column stands alone. That is a valid result: it defers the decision
   instead of pretending a comparison happened. On this board the landmark column
   prints `NOT RUN - this CPU reports no 'aes' feature...` even *with* `--model`,
   which is the probe checking first rather than letting the native fault kill the
   run and the geometry column with it.
7. The landmark column needs a different runtime, not a different flag. Options, in
   the order that costs this board least: keep the silhouette path (measured, no new
   dependency), run a hand-landmark model through the **existing** onnxruntime 1.31.0
   the way YOLO already runs (needs an exported model whose provenance the operator
   accepts - nobody downloads weights of unclear origin onto this device), or move the
   hands work to a board whose CPU has AES. Rollback for anything in
   `/home/krptech/hands` is `rm -rf /home/krptech/hands`; the service's venv was
   verified unchanged through all of this (`pip list` md5 identical, service active).
8. Wire landmarks into the tier only if the probe shows both a higher count against
   declared ground truth **and** a per-frame cost inside the 2.5 s tier deadline.
   Installing into the service venv is a separate, explicit decision - it is the
   one step here that can break the camera.

## 9. Part H - fingers: two classical counters, and the one shoot that decides

Part G closed the landmark question. This is what remains: two OpenCV geometries,
neither of which has ever seen a hand.

`app/perception/vision/defects.py` counts the V-shaped dents in the contour's convex
hull and the tips between them. `app/perception/vision/hands.py` counts skin runs above
the widest row. Both run through the same skin mask, the same 320x240 downsample and the
same frame agreement, because `FingerCounter` exposes `mask()` and `count()` and
`DefectFingerCounter` overrides only `count()`.

1. Run the harness on drawn hands. No camera, no downtime, safe anywhere:

   ```
   sshpi "cd /home/krptech/piebot && venv/bin/python scripts/vision_hands_probe.py --synthetic"
   ```

   Measured on the Pi and on the dev host, identically (cv2 4.10.0 and 5.0.0 - the
   depths are recomputed from point indices rather than read from
   `convexityDefects`, which is why the two agree):

   | pose | truth | profile | defects |
   |---|---|---|---|
   | one / two / three / five | 1 2 3 5 | all correct | all correct |
   | closed fist | 0 | **says 1** | 0 `closed` |
   | empty frame | no-hand | refuses | refuses |
   | tilted 90 deg | 2 | **says 1** | 2 |
   | blur / cropped | 3 / 5 | correct | correct |
   | two hands | 2 | says 4 | says 3 |
   | | | **7/10** | **9/10** |

   17-28 ms and 18-31 ms per frame including the mask. **Drawn shapes. Not accuracy.**

2. Run it over the corpus. It will say BLOCKED, and that is the correct answer for
   this board today:

   ```
   sshpi "cd /home/krptech/piebot && venv/bin/python scripts/vision_hands_probe.py --corpus /home/krptech/bench/vision --out /home/krptech/bench/vision/hands.json"
   ```

   All 28 saved `human` frames come back `present=False, no-hand`. There is no hand in
   the corpus, so no finger number here measures anything.

3. Two traps this part found the hard way, so they are not re-found:
   - `cv2.convexityDefects` wants the hull as **indices**
     (`cv2.convexHull(cnt, returnPoints=False)`). Given points instead it raises
     `(-215:Assertion failed) hpoints > 0`, and any `except cv2.error` around it turns
     every frame into a hand with no dents - which is exactly what the first survey of
     this corpus reported.
   - A finger whose tip is not above the line between its neighbours is inside the
     hull and invisible. Equal-length fingers read as one flat top; a middle finger
     shorter than both sides disappears. Any drawn-hand rig must use unequal, convex
     lengths, and any real hand that is held with tips level will under-count.

4. The physical step, and it is the only thing left that can move this number. A hand
   in front of the human-facing USB camera, ~30 cm, steady three seconds each:

   ```
   sudo systemctl stop shresth-vision
   cd /home/krptech/piebot && ROBOT_MODE=vision-only venv/bin/python scripts/vision_matrix.py shoot --role human \
     --only fin-01-one,fin-02-two,fin-03-three,fin-04-five,fin-06-fist --out /home/krptech/bench/vision
   sudo systemctl start shresth-vision
   venv/bin/python scripts/vision_hands_probe.py --corpus /home/krptech/bench/vision
   ```

   The plan already asks for eight frames per finger case (`reps: 8` in
   `bench/vision_cases.json`, which is what `shoot` reads), and `--no-prompt` skips
   the wait-for-return prompt if the hand has to be reset between cases.

5. Decision rule, so the shoot is not followed by an argument: switch
   `FastVision._answer_fingers` to `DefectFingerCounter` only if it wins on the real
   frames. The fist is the case to watch - the shipped counter answers a closed fist
   "I see 1 fingers", which is a confident wrong number, and it is pinned as a failing
   expectation in `tests/test_vision_defects.py` so it cannot be forgotten while the
   tier stays as it is. Nothing here justifies the swap on drawn shapes alone.

6. Object vocabulary, settled by measurement rather than by appetite. The deployed
   `yolo11n.onnx` (10,720,346 bytes, 80 classes, `detect()` median 651 ms at 640x640
   on 2 threads) already contains `cup`, `bottle`, `cell phone`, `book` and
   `scissors`; `box` and `shoe` are not in COCO at all, and the `yolov8n.onnx` already
   on the board is also COCO-80. So `ide-01`…`ide-05` need a shoot, not a model, and a
   replacement would only ever buy the two word cases that already get an honest
   refusal. Propose one only with its class list, size, RAM and `detect()` ms measured
   on this board against the same corpus.

## 10. Part I - faces: what has been measured on the board, and the one proof that has not

`app/perception/vision/faces.py` greets the people photographed in `person/` by
name. Method: YuNet (`cv2.FaceDetectorYN`) + SFace (`cv2.FaceRecognizerSF`,
`FR_COSINE`) - both already present in the SYSTEM `/usr/bin/python3` OpenCV
4.10.0, so **zero new packages**; models
`models/face_detection_yunet_2023mar.onnx` (232589 B) and
`models/face_recognition_sface_2021dec.onnx` (38696353 B). Identities are the
**filenames** in `person/` (6 photos) and nothing else. It reads the shared
`FrameStream` on the `human` role (USB GEMBIRD `1908:2310`), never opens its own
camera, and skips simulated frames.

Measured on the board 2026-10-17/18 IST, against the live service, without
stealing the camera from it:

| Quantity | Value | Note |
| --- | --- | --- |
| Photos encoded as distinct identities | **6 / 6** | all of `person/` |
| Same-person score | **1.000** | - |
| All 15 cross-person scores | **-0.012 .. 0.247** | against a shipping threshold of **0.800**: a wide, honest margin *on photos* |
| Session / model load | **2.33 s** | paid once, at boot |
| Per look, 640x480, 2 s cadence | **100.9 - 136.7 ms**, worst observed **172.5 ms** | fits the 2.5 s tier deadline with room |
| Board during the run | **74-75 C**, `throttled=0x50000` | not currently throttled - prerequisite 4 says a thermal-throttled run is not a measurement |
| 5-minute live sample | polls **150**, no_face **150**, no_frame **0**, unknown **0** | frames were flowing; **nobody was in front of the camera**, so this is provenance, not accuracy |

Two numbers this part is still waiting for, and neither can be produced from the
command line:

1. **THE AUDIBLE GREETING.** A person stands at the GEMBIRD (human role), the 2 s
   poll runs, and someone confirms the **SPEAKER** says the name - not that the
   journal logged `face greeting '<text>' (score x.xxx, y ms after N looks)`.
   Until a human hears it, this feature is **UNVERIFIED** and no report may say
   the robot greeted anyone. `voice_service.reply()` logs nothing of its own, so
   the journal line proves a decision, not a sound.
2. **A LIVE SAME-PERSON SCORE.** The -0.012..0.247 band is photo-vs-photo. The
   number that decides whether `threshold: 0.800` is right on live blurred
   frames is `best_unknown_score` from a stranger standing at the camera, and it
   has not been recorded yet. `greet_unknown: false` is the shipped default, so
   today an unknown face should be met with silence - which is also part of what
   this step checks.

**Known defect, and it makes one identity untrustworthy today:**
`person/kaushal.jpeg` contains **THREE faces**. One file yields one template, so
the stored "Kaushal" embedding may describe a bystander rather than the person
named by the filename. Multi-face selection is being fixed; do not re-shoot or
rename anything in `person/` to work around it (section 10 landmine in
`PROJECT_HANDOVER.txt`: the photos are not to be renamed, moved or modified), and
do not quote the 1.000 same-person figure as covering that identity - it is
**UNVERIFIED** for `kaushal` until a single-face photo or an audible test says
otherwise.

Tests behind this: **30** in `tests/test_faces.py`.

### Part I.1 - `scripts/face_bench.py`: separating "no face in frame" from "recognition broken"

The greeter reports one verdict per look; a bench needs to know **which** of the
two failures it is looking at, because they are fixed by different hands. Run it
with the service stopped (the USB camera is exclusive) and a person standing in
front of it:

```bash
sudo systemctl stop shresth-robot
PYTHONPATH=/home/krptech/piebot python3 scripts/face_bench.py --looks 12     --detector-score 0.3 --save-dir /tmp/face_bench --save-all
sudo systemctl start shresth-robot
```

Per look it prints the raw YuNet boxes and their scores at the requested cut,
what the production registry decided (name, cosine, reason), and the wall time.
`--detector-score` may loosen the configured cut for diagnosis only;
`FaceRegistry.faces_above_cut` puts the configured value back before returning,
so a bench can never leave the greeter greeting on a threshold the operator did
not choose. Simulated frames are refused outright - nothing is scored.

**Measured 2026-10-18 22:27 board time, 12 looks, cut 0.3:** 640x480 real,
`faces_at_cut: 0` on every look, 260-274 ms per look cold. The saved frames show
a wall with a palm-and-owl mural ~30 cm from the lens, overexposed and out of
focus. **The blocker is physical aim, not the model** - see
`docs/HARDWARE_BASELINE.md`, same date.

## 11. Part J - object detection: what the deployed detector actually says

Measured 2026-10-20 00:00-00:25 board time, on the board, with the running
service's own config (`detection_model: onnx`, `models/yolo11n.onnx`,
`detection_input_size: 640`, `detection_threads: 2`, `confidence_threshold: 0.4`
- all five read off the live `configs/robot.default.yaml`, not the repo default).

Two harnesses, both already in the repo:

```bash
# detector level: every box, with its score, per frame
venv/bin/python scripts/vision_look_probe.py --image a.png --image b.jpg \
    --model models/yolo11n.onnx --conf 0.4 --threads 2 --reps 1
# tier level: the exact sentence the robot would speak, per question
venv/bin/python bench/object_verify.py --files a.png b.jpg
venv/bin/python bench/summarize.py /tmp/out.json
```

**What it named, correctly, as fact.** A water bottle: "Yes, that is a bottle."
(`bottle` 0.705) and "I can see a bottle." A cup at 0.950, a laptop at 0.860.
These are the first object names this pipeline has ever produced from real
pixels with the shipped code - previously the only class ever named as fact on
this board was `person`.

**What it named wrongly, also as fact.** Four of twelve object photos got a
label that is simply wrong: a cardboard shipping crate → `parking meter` 0.639,
headphones → `keyboard` 0.889, a bunch of keys → `keyboard` 0.796, a wallet →
`cell phone` 0.513. **No threshold fixes this and none was changed.** The wrong
`keyboard` scores 0.889 while the right `laptop` scores 0.860, so the detector's
own confidence does not separate its successes from its failures. Moving
`awareness_speak_confidence` would trade a true name for a false one at the same
score and call that accuracy. This is the 80-class ceiling, not a tuning problem.

**The bench frames are not an empty desk.** Fetched and looked at: they hold a
plastic packet of nutrition mixture, a green object, papers and a stick. The
detector reads `book` at 0.455-0.528 in the same left-of-frame region on 6 of 12
frames, plus `cell phone` 0.423 and `person` 0.401 once each; 6 of 12 frames
return nothing at all. Every one of those is under the 0.55 speak bar, so the
robot said "I cannot make out anything I recognise" or hedged - it never stated
a phantom as a fact. The live eye is tabulated below.

**Latency.** 822-1553 ms per detector look (session load 0.161 s, paid once),
951-1692 ms per tier answer, **zero answers over the 2.5 s deadline**, including
the ones that took two looks. Peak board temperature during the whole series:
86.2 °C, no throttling observed at 1.8 GHz.

**One real defect found and fixed.** `read_goal` gave an absent class the
snapshot's own `low-confidence` reason, so "find the bottle" on a frame whose
only detection was an unrelated weak box answered "I am not sure I can see a
bottle. Something scored 0.00, which is below what I call a sighting." - a hedge
about a sighting that did not exist, and one that also denied the caller a
`not-in-view`, which is the only reason that justifies sweeping the room. An
absent class is now an absence (`app/perception/vision/goal.py`), pinned by
`test_a_weak_box_of_another_class_is_not_a_sighting_of_this_one` and
`test_a_weak_other_class_never_becomes_a_zero_score_hedge`. Re-asked on the same
live frame after deploy: "There is no bottle in what I can see, and my detector
misses things."

**Re-measured on the real live frames, 2026-10-20 00:28 board time.** The only
CSI frames shot off the running eye are
`/home/krptech/bench/vision/live20261020/ground/scene-ground-0-{0..3}.png`, and
their manifest line proves provenance rather than asserting it: `simulated:
false`, `source: real`, `resolution: 640x480`,
`camera_id: /base/soc/i2c0mux/i2c@1/ov5647@36`, captured `2026-10-20T00:09:45
+0530` with the service stopped and `ROBOT_MODE=vision-only`.

| Frame | Every box at `--conf 0.30` | Above the 0.55 speak bar? |
| --- | --- | --- |
| `scene-ground-0-0` | `bird` 0.404, `bird` 0.361 | no |
| `scene-ground-0-1` | `bird` 0.390 | no |
| `scene-ground-0-2` | `bird` 0.385 | no |
| `scene-ground-0-3` | `bird` 0.451, `bird` 0.336 | no |

The deployed tiers answered frame `-0` on all seven questions: "I cannot name
that with confidence. The closest I can get is b[ird]" (`low-confidence`,
1288 ms), "I can see shapes I might be able to name, but none of them is clear
enough to call", "I cannot see a person in that.", and - the point of the goal
fix - "Find the bottle." → "There is no bottle in what I can see, and my
detector misses things." with `reason: not-in-view`, 6 ms off the cached look.
Max elapsed 1379 ms, **zero answers over the 2.5 s deadline**. Detector looks on
these frames cost 968-1187 ms; board 83.8-84.2 °C, 2.4 GB resident during the
probe.

**So the stored-frame verdict is a negative one, and it is worth keeping.** The
only boxes the saved live corpus contains are sub-bar `bird`s on the bench, and
the robot says exactly that instead of naming them. The fact-level names from
photographs (`bottle` 0.705, `cup` 0.950, `laptop` 0.860) are a weaker claim than
a live read and stay labelled that way. What the stored frames could not show,
the running service then did - see the proof below, which is why this section
records both.

**#82 IS PROVEN - 2026-10-20 00:33:06 board time, through the running service.**
The operator put a bottle in front of the ground eye and spoke at the
microphone. The journal, unedited:

```
route=fast-vision tier=identify confident=True ms=817 ask='what is this'
  said='That is a bottle.' evidence=bottle/0.855 bar=0.8
voice turn 3: capture=6.280 stt=1.892 reply=0.850 tts=0.031
              first_audio=0.881 play=1.391 total=2.272
```

So the object was **heard**, recognised from a live frame at 0.855 - above the
0.80 pointing bar - and **answered out loud 0.88 s after the answer was ready,
2.27 s from the end of his speech.** That is the whole mic→eye→tier→speaker loop
with real pixels, real audio and no bench harness in the path.

He asked "what is this" nine times in that window and got **one** confident
naming. The other eight are the honesty behaving correctly, not failing: five
returned no box above the detector gate at all ("I cannot make out anything I
recognise in that."), and three named a sub-bar best guess as a hedge - `cell
phone` 0.629 → "That looks like a cell phone.", `toilet` 0.43 and `cell phone`
0.453 → "I cannot name that with confidence. The closest I can get is …". None
of the eight stated a guess as a fact, and none of them was the 0.55 speak bar
being too high: the same bottle produced 0.855 when it was in the middle of the
view and nothing when it was not, which is the frame changing, not the code.

Two things this proof does **not** cover: no stored live PNG was needed for it
(the service reads its own stream, which is why the shoot above still matters
for repeatability), and the greeting feature is still UNVERIFIED for the same
reason it was - `polls 390, no_face 390`, nobody in front of the USB eye.

**Device state during this proof, because it changed and it matters.** At
00:22:13 the unit came up `auto mode: /dev/esp32 present -> hardware-test`, so
**this run was hardware-test, not vision-only**: real motor driver, real
ultrasonic, real camera. Motion is still refused, but by a different guarantee
than before - `safety gate DISARMED (operator has declared the drive system not
ready)` plus `motion_ready=false`, and the boot diagnostic warns
`battery 0 mV is OUTSIDE the plausible 4000-9000 mV window: the sense path
(GPIO9 divider) is not reading the pack`. Anyone who sets `motion_ready: true`
on that 0 mV reading is arming a gate whose battery is unreadable.

## 12. If something fails

- Panel row wrong while the socket says otherwise: the bug is in
  `app/ui/status.py`, not in the hardware.
- Movement request not refused out loud: check `CommandResult.motion_refused` in
  `RobotRuntime.submit()` and the `_handle_voice_requests` branch that speaks
  `MOTION_DISABLED_SPEECH`.
- A tier confident about something that is not in the frame: keep the frame. It
  is the evidence, and it is now re-checkable without the operator.
- Camera will not open: the service still owns it. `systemctl is-active
  shresth-robot` before blaming the cable (since the merge one unit owns both
  halves; `shresth-vision` is the disabled rollback path).
