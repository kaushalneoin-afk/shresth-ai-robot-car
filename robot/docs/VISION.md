# Vision Subsystem (Phase 2 production computer vision)

Status: **implemented, unit-tested, and running on the real device.** `shresth-
vision.service` on KRPtech answers spoken questions from real OV5647 + USB camera
frames through the ONNX tiers (measured 2026-10-16: colour 33-44 ms, fingers
204-248 ms, objects 735-920 ms, person 831 ms). **Accuracy is still UNVERIFIED** -
those are timings from an empty bench; ground truth for hands, objects and people
needs the operator (see the acceptance matrix in `HARDWARE_BASELINE.md`).
**Faces** are a separate, later feature: measured on the real board on
2026-10-17/18 (6/6 identities, 1.000 same-person, -0.012..0.247 cross-person,
100.9-172.5 ms per look) - see "Face recognition / name greeting" below. The
**spoken greeting is UNVERIFIED**: nobody has ever heard it.

## What exists

- `app/perception/vision/` — the whole pipeline:
  - `camera.py` — `CameraBackend` interface, `SimulatedCameraBackend`
    (numpy gradient generator), `PiCameraBackend` (picamera2/libcamera, only
    used when a camera is detected), `camera_detected()` probe,
    `build_camera_backend(config)`, `write_png` (pure-stdlib PNG writer).
  - `preprocess.py` — resize / luma / normalize (numpy only, no OpenCV).
  - `detection.py` — `Detector` interface + model registry
    (`detector_from_config`): `simulated` (deterministic blobs),
    `motion` (no-model background difference) and `onnx` (see `onnxdetect.py`).
    A detector that cannot load reports why; the fast tiers then say they could
    not look instead of returning an empty scene.
  - `onnxdetect.py` — `OnnxDetector`, YOLO-style ONNX through ONNX Runtime CPU
    (`ultralytics` is not a runtime dependency). Fixed input edge
    (`detection_input_size`), letterbox preprocess, hand-written decode of
    `[1, 84, 8400]`, class filtering, `Detection.label` carries the COCO name.
    First inference after a session load costs 3.6-4.4 s on the Pi, which is why
    the status prober warms it once rather than the first asker paying for it.
  - `stream.py` — one background thread owns the camera devices and every
    consumer reads the newest frame from it, with `stale` tracked so an old frame
    is never announced as "now". Two openers of the same USB camera have wedged
    this board; nobody else may open a device while the stream runs.
  - `multicam.py` — camera roles (`ground`, `human`) so a question can be pointed
    at the right device instead of whichever one opened first.
  - `hands.py`, `colour.py`, `tiers.py` — the deterministic fast tiers: finger
    counting, colour, person presence and object listing. They answer bounded
    questions in milliseconds without any language model, and refuse when they
    are not confident.
  - `faces.py` — `FaceRegistry` + greeter: YuNet detection (`cv2.FaceDetectorYN`)
    and SFace comparison (`cv2.FaceRecognizerSF`, `FR_COSINE`), both already in
    the board's OpenCV 4.10.0, so **no new package**. Identities are the
    filenames in `person/` and nothing else. Reads the shared `FrameStream` on
    the `human` role; never opens a camera of its own and never greets a
    simulated frame. Measured numbers and the two claims still outstanding are
    in the "Face recognition" section below.
  - `tracking.py` — IoU tracker assigning stable `track_id`s; drops stale
    tracks.
  - `counting.py` — per-class object counter (active + unique-seen ids).
  - `scene.py` — distils detections/tracks/counts into the published
    perception contract.
  - `monitor.py` — FPS window + CPU/RAM sampling (psutil or `/proc` fallback).
  - `pipeline.py` — `VisionPipeline` (capture -> preprocess -> detect ->
    track -> count -> scene -> `PerceptionReport`), reconnect + frame health.
- Structured output contract (`PerceptionReport.to_dict()`):

  ```python
  {"objects":[], "obstacles":[], "people":[], "tracked_objects":[],
   "scene_description":"...", "confidence":0.6, "simulated":true}
  ```

  Every detection carries `class`, `confidence`, `bbox` (normalized 0..1),
  `track_id`, `simulated`.
- `VisionController` interface + `SimVisionController`, wired through
  `ControllerRegistry`. The vision subsystem **never touches motors**; it only
  produces data.

## How to run

From `robot/` (dev host or Pi; no camera => SIMULATED frames, clearly labelled):

```
python scripts/camera_test.py --frames 10
python scripts/camera_snapshot.py --out snap.png
python scripts/camera_stream.py --frames 30
python scripts/vision_diagnostics.py --frames 10 --model simulated
python scripts/vision_diagnostics.py --frames 10 --model motion
# or through the CLI:
python -m app.cli camera test
python -m app.cli camera vision --model motion
```

## Dependency footprint

- `simulated` and `motion` detectors, the colour tier and the finger tier: numpy
  only. That is the whole footprint when no real detector is configured, so a
  board with no `onnxruntime` still runs vision and says so honestly.
- `onnx` adds `onnxruntime` and `cv2` (letterbox + resize), both imported lazily
  inside the detector so importing the module never breaks a simulation-only
  start. On KRPtech these live in `/usr/bin/python3`'s user-site, which is the
  interpreter the services run under.
- No `ultralytics` at runtime: the ONNX graph is loaded directly and its output
  tensor decoded by hand.
- Optional psutil improves CPU/RAM reporting; falls back to `/proc`.

## Model installation (the `onnx` detector)

The 10.7 MB detector model is **not in git** - only its identity is:

```
/home/krptech/piebot/models/yolo11n.onnx
10,720,346 bytes
sha256 5ad2aa77f7f678c06880f024444cb02f5eb53f991b4a64c819805c6c701fc9b8
inputs images [1,3,640,640]   output [1,84,8400]
```

To put a board into this state:

1. Produce the file (or copy it from a device that already has it) and check it:
   `yolo export model=yolo11n.pt format=onnx opset=12`, then
   `sha256sum yolo11n.onnx` must match the hash above before you trust a bench
   number taken with it.
2. Install the runtime **into the interpreter the service actually uses.** On
   KRPtech that is `/usr/bin/python3`, whose user-site already held `vosk` and
   `pydantic`; the project venv has neither `onnxruntime` nor `sounddevice`.
   Writing `detection_model: onnx` without this step degrades silently to
   "detector unavailable", i.e. back to the VLM.

   `/usr/bin/python3 -m pip install --user --break-system-packages onnxruntime`
   -> onnxruntime 1.31.0 (+ protobuf, flatbuffers)
   Revert: `/usr/bin/python3 -m pip uninstall --break-system-packages -y onnxruntime protobuf flatbuffers`
3. Point the config at it with an **absolute** path and restart:

   ```yaml
   vision:
     detection_model: onnx
     onnx_model_path: /home/krptech/piebot/models/yolo11n.onnx
     detection_input_size: 640
     detection_threads: 2       # 4 threads bought nothing (804 ms) and cost 4C
   ```
4. Prove it with real frames before believing any answer:
   `ROBOT_MODE=vision-only /usr/bin/python3 scripts/vision_tier_questions.py --repeat 2`
   must print `source=real stale=False`, and the journal must show
   `route=fast-vision tier=...`.

`detector_from_config` stays the extension point: register a new detector there
and mark anything that is not a simulation `simulated = False`.

## Face recognition / name greeting (measured 2026-10-17/18 on the real board)

`app/perception/vision/faces.py`, config block `vision.face_greeting`
(`FaceGreetingConfig`). The method is OpenCV's own, not a new dependency:

- **YuNet** detection through `cv2.FaceDetectorYN`, **SFace** comparison through
  `cv2.FaceRecognizerSF` in `FR_COSINE` mode. Both classes are **already in the
  SYSTEM `/usr/bin/python3` OpenCV 4.10.0** the service runs under, so shipping
  this feature installed **ZERO new packages** on the board. That matters here:
  a stray `pip install` on this device once dragged OpenCV 5 + numpy 2.5.4 in
  and broke the running service (`docs/HARDWARE_BASELINE.md`).
- The only assets are two ONNX files, pointed at by config, never hardcoded:

  ```
  models/face_detection_yunet_2023mar.onnx    232589 bytes
  models/face_recognition_sface_2021dec.onnx  38696353 bytes
  ```

- **The identities are the filenames in `person/`** (`.jpg/.jpeg/.png`,
  case-insensitive; `aman sir.png` -> `Aman Sir`). Six photos, six identities. No
  person's name exists in source, so adding a person is adding a photo.
- Frames come from the shared `FrameStream` on the **`human` role** (USB GEMBIRD
  `1908:2310`). The greeter never builds its own pipeline - one thread owns each
  camera on this board or the stream wedges - and it **skips frames labelled
  simulated**, so a mocked frame can never greet anybody.
- Privacy is structural: everything runs on the board, no face image or
  embedding ever leaves it, and embeddings are not logged.

Measured numbers from the board (2026-10-17/18 IST, against the live service,
without stealing the camera from it):

| Quantity | Measured | Shipped value |
| --- | --- | --- |
| Reference photos encoded as distinct identities | 6 / 6 | - |
| Same-person score | 1.000 | - |
| All 15 cross-person pairwise scores | -0.012 .. 0.247 | threshold **0.800** |
| Session / model load | 2.33 s | - |
| Per-look cost, 640x480, one look every 2 s | 100.9 - 136.7 ms, worst observed 172.5 ms | `interval_s: 2.0` |
| Board during the run | 74-75 C, `throttled=0x50000` (not currently throttled) | - |
| 5-minute live sample | polls 150, no_face 150, no_frame 0, unknown 0 | - |

The threshold sits deliberately below OpenCV's published 0.872 SFace verification
cut, because that figure was measured on clean crops and this 640x480 USB camera
gives motion-blurred, soft frames at bench distance. The -0.012..0.247 spread is a
**photo-vs-photo** measurement: the number that decides 0.800 on a live face has
not been taken yet. `greet_unknown: false` is the shipped default, so below the
threshold the robot stays silent rather than guessing a name, and a 20 s cooldown
plus 5 s reentry mean one greeting per appearance.

**NOT VERIFIED - the two claims this section must never let anyone make:**

1. **No greeting has ever been HEARD spoken through the speaker.** The audible
   bench test is pending (someone has to stand at the GEMBIRD camera and listen),
   and AGENTS.md forbids calling a logged decision a heard sentence.
2. **`person/kaushal.jpeg` contains THREE faces.** One file stores one template,
   so the stored "Kaushal" identity may encode a bystander instead of the person.
   Multi-face selection is being fixed; that identity is UNVERIFIED until it is.

## Object awareness, spoken answers and seeking (measured 2026-10-19 on the board)

`app/perception/vision/awareness.py` turns the same loaded YOLO11n session into a
structured snapshot - names, scores, boxes, per-class counts, left/centre/right and
top/middle/bottom, IoU-deduplicated by `app/perception/vision/goal.py`'s tracker -
and `tiers.py` answers a place-or-finding ask from it. One session, one inference per
frame at most (`cache_max_age_ms: 1000`, single-flight under a lock), and a reason
code on every result (`ok | empty | low-confidence | simulated | detector-failed |
no-frame`) so an absence is never reported as a failure of the eye.

Measured on 13 real frames, `mode=real`, `unverified: false`, evidence in
`logs/vision_awareness_bench.json` and `logs/awareness_frames/` on the board:

| Quantity | Measured |
| --- | --- |
| Letterbox pre-process | median 32.5 ms, p95 47.0 ms (n=5) |
| Inference run | median 1054.8 ms, 960.6 - 1194.6 ms (n=5) |
| Answer cost, served from cache | median 0.6 ms |
| Answer cost, worst case (paid the inference) | 1441.4 ms |
| Questions answered / unavailable / errors | 12 / 0 / 0 per query |
| Board at the end of the bench | 85.2 C; 79.8 C afterwards, loadavg 2.07, 2695 MB free, probe peak RSS 287 MB |

Class coverage, and it is the honest limit of this feature: at confidence 0.40 the
detector named **nothing** on the 13 bench/hand frames, because the bench holds hands
and cables and COCO has no class for them. On the `person_live` frames it named
`person` at 0.90-0.94. 80 COCO classes are not "every object"; the answers refuse a
class the model cannot produce instead of inventing one.

Two defects were found only by running real frames on real hardware, not by the unit
suite, and both are now fixed and re-proved on the board:

1. **A person ask for a place was answered as a headcount.** "where is the person?"
   and "find the person" both resolved to the headcount tier and came back "I see one
   person." `_position_tier()` in `tiers.py` now routes a place-or-finding ask to
   `where`/`seek` even when the thing named is a person; "how many people are there?"
   and "is there a person in front of you?" still belong to the headcount. Proved on
   a live frame: `find the person` -> "I have found a person - it is on the right side
   of my view. To bring it in front of me I would have to turn right, and I have not
   moved." with `align=turn right`, `offset_x=0.2327`, `seen=True`, `actionable=True`.
2. **The goal word was dropped between the command path and the planner.** `main.py`
   and `simulated.py` both rebuilt the `UserIntent` without `params`, so "find the
   bottle" reached the planner with no `goal_word` and planned a blind `grid-search`
   instead of `object-search` - the robot would have swept the room for nothing in
   particular. `tests/test_voice_answers.py` now asserts the strategy and the word
   survive the whole command path.

**NOT VERIFIED - what this section must never let anyone claim:**

1. **No object answer has been HEARD from the speaker.** The router produces the
   sentence and the TTS queue accepts it; audibility needs the operator at the bench.
2. **Patrol has never run on wheels.** `motion_ready: false` on the live device keeps
   the safety gate DISARMED and movement is refused before planning, in every state.
   The awareness snapshot feeds patrol facts, and a `None` snapshot means "no visual
   context", never "the way is clear".
3. **The identification tier hedges a pointed ask by design** - even at 0.92 it says
   "might be", because the *pointing* is unverifiable, not the score; the file records
   a real frame where `oven` scored 0.615 and was wrong.

Rollback: `/home/krptech/piebot/bak/20261019-awareness/` (per-file copies plus
`goalword/`) restored with `tar xzf live-before-awareness.tgz -C /home/krptech/piebot`
or plain `cp`, then `systemctl restart shresth-robot`. The live
`configs/robot.default.yaml` was never modified by this work.

## Pointed identification and the second-eye retry (measured 2026-10-19 on the board)

`app/perception/vision/tiers.py` - the `identify` tier now answers a pointed
"what is this?" by **naming the thing**, but only at the confidence the pixels
actually support. The hedged-by-design note in the section above describes the
earlier behaviour; the deployed tier splits a pointed ask into four outcomes,
each with its own wording, and a centred detection above the pointing bar is now
said as a fact.

| Outcome | Trigger | How it is spoken |
| --- | --- | --- |
| `named` | a centred detection above the pointing bar | "That is a bottle." (`confident: true`) |
| `below-point-bar` | the detection is right but under the bar | "That looks like a bottle." |
| `ambiguous-pointing` | two rivals in the middle half | both named, refuses to pick one |
| `off-centre` | the only sure reading is at the frame edge | hedges and tells the operator to hold it in front and ask again |

"Centred" means the middle half of the view in **both** axes
(`POINT_CENTRE_BAND` = 0.25 either side of 0.5), and a rival scoring within
`POINT_RIVAL_MARGIN` = 0.15 of the leader blocks a confident read - the pointing
itself is still unverifiable, so the geometry has to carry it. The band was a
sixth until four real frames of a person standing in front of the robot said
otherwise; see the measurement section below.

**Second-eye retry** (`_identify_other_eye`): a pointed ask the first eye could
NOT answer with confidence is read once more from the other camera, because the
USB GEMBIRD is so narrow it cuts a held object at the frame edge while the CSI
ov5647 covers the whole bench. Two savings keep the cost honest: a confident
answer is never paid for twice, and a word outside the detector's 80-class
vocabulary never triggers a second look (0 ms, no inference at all). The retry
reads with `direct=True` because the awareness inference cache is wall-clock
based and **not keyed per camera** - going through the cache would re-read the
first eye's snapshot and call that a second point of view. The retry is skipped
when the time left under `fast_tier_deadline_s` covers neither the flat
`IDENTIFY_RETRY_BUDGET_S` (1.0, against a measured retry cost of 967-1119 ms)
**nor the cost of the look just taken** - a second inference costs roughly what
the first one cost, so a slow first look cannot afford a second, and the skip is
recorded in the answer detail as `second_eye: skipped-no-budget` rather than
being silent.

**Which eye answers** (`role_hint(question, tier, awareness_role=...)`): the
configured awareness eye moves the object family (`objects`, `identify`, `where`,
`seek`, `scene`) but deliberately **not `person`** - the USB eye is the only one
with a face in it, the same eye `FaceGreeter` reads directly, so moving the
person ask would silently break the greeter's premise.

**Config** (`app/config/models.py` + `configs/robot.default.yaml`): new
`vision.pointing_confirm_confidence`, shipped at **0.8**, and
`vision.awareness_camera` default flipped from `human` to `ground`.

Numbers, all measured on the Pi on 2026-10-19:

| Quantity | Measured |
| --- | --- |
| Dev-host suite `pytest -q` | 1629 passed, 10 skipped; `ruff check .` clean |
| Full suite ON THE BOARD after deploy | 1632 passed, 7 skipped in 121 s |
| Routing accuracy, `scripts/vision_matrix.py score` (49 cases, `score-20261019-pointing2.json`) | **100.0%** overall - it was 46.9% before the eye change, and identify alone was 0.0% |
| Matrix outcome | pass 5 / fail 5 / unverified 39 |
| Identify cost in the matrix | median 629 ms, worst 2202 ms |
| Replay: refusal after two looks | 1388 ms |
| Replay: hedged phantom after two looks | 1987 ms |
| Replay: out-of-vocabulary refusals | 0 ms (no inference) |
| Boot health after the restart | service `active`, both cameras opened, voice mic/speaker/stt/tts all `real`, safety gate DISARMED with `motion_ready=false` preserved, ESP32 heartbeat watchdog armed, no ERROR lines |

The 5 fails in the matrix are all `fingers` cases: on hold by instruction and not
caused by this change.

**Why the pointing bar moved from 0.70 to 0.80 - the honesty story.** A desk
holding nothing readable produced a centred `oven` detection at **0.7076** (and
0.6153 / 0.6351 on the neighbouring frames of the same burst). At a bar of 0.70
the robot said "That is an oven." about an empty desk. Meanwhile nothing actually
held up for the lens ever scored below 0.90 (a person at 0.90-0.94). The bar now
sits between the measured false ceiling and the measured true floor, and after
the change the same phantom frame scores 0.708 and is spoken as "That looks like
an oven.", `confident: false`.

Verified separately that the awareness path and a direct `detector.detect` call
return **byte-identical scores on the same pixels**, so a hedge from one path and
a reading from the other are comparable, and the 0.615-to-0.708 movement was
different frames of one burst, not a preprocessing difference. The caveat worth
writing down: in the live service the cached awareness snapshot can be up to
`awareness_cache_ms` (1000 ms) older than the fresh frame the retry reads, so the
two looks can legitimately be different moments.

### What the real camera frames then refused - and the two gates that fixed it

The first deploy was measured against stored frames from the live cameras
(`bench/object_verify.py`, 6 frames of a person standing at the CSI eye,
2026-10-19). Three of the seven questions were right and one was wrong in a way
only real pixels could show:

| Question | Before | After |
| --- | --- | --- |
| "What is this?" | "It is at the edge of my view..." (`off-centre`, person at **0.905**, centre x=0.733) | **"That is a person."** (`named`, 0.905-0.939 on all six frames) |
| "What objects do you see?" | "I can see a person." (correct) | unchanged |
| "How many people are there?" | "I see one person." (correct) | unchanged |
| Two-look answers | 2600-3900 ms against the 2500 ms tier promise | max 2442 ms single-look, 0 of 98 answers over the promise |

Both were the gate's fault, not the detector's, and each was fixed with the
smallest honest change:

- `POINT_CENTRE_BAND` 1/6 -> **0.25**. A person standing in front of the robot is
  not "at the edge of my view". The false readings the band exists to block were
  dead centre (phantom `oven` at x=0.489), and the 0.80 score bar already refuses
  them - re-measured after the widening: the same eight empty-desk / not-a-cup
  frames still produce only hedges (`oven` 0.605-0.708, `confident: false`).
- The retry budget became **adaptive**: the second look is only taken while the
  time left covers both `IDENTIFY_RETRY_BUDGET_S` and the cost of the look just
  taken. Consequence stated plainly rather than hidden: at the board's real
  single-look cost of 1.3-1.7 s, that gate refuses the retry, and in the 98
  real-frame answers above the second eye was consulted **0 times** and
  `skipped-no-budget` fired 22 times. The retry now only runs when the first look
  is quick (matrix identify median 713 ms), where the worst two-look answer came
  in at 2649 ms - still 149 ms past the promise, because an ONNX run cannot be
  preempted mid-inference. `vision.fast_tier_deadline_s` is the knob that trades
  that bound for retry coverage; it was left at 2.5.

Numbers, all measured on the board after this second step
(`bak/20261019-pointing/step3/` holds the files it replaced):

| Quantity | Measured |
| --- | --- |
| Dev-host suite | 1631 passed, 10 skipped; `ruff check .` clean |
| Full suite ON THE BOARD | 1634 passed, 7 skipped in 132 s |
| On-device constants | band 0.25, retry budget 1.0 s, bar 0.8, eye ground, deadline 2.5 s, motion_ready false, detector onnx |
| Band behaviour on device | real person centre (0.733, 0.58) accepted; true corner (0.1, 0.1) refused; phantom oven still inside the band (only the score bar stops it) |
| 6 real person frames, 42 answers | 6 confident `named` ("That is a person."), max 1536 ms, none over the deadline |
| 8 honesty-control frames, 56 answers | 0 confident names; every hedge kept; max 2442 ms |
| Matrix re-score (`score-20261019-pointing3.json`) | routing **100.0%**, identify recognition 100.0% (4 cases, marked insufficient evidence), identify median 713 ms / worst 2649 ms, overall median 1834 ms; pass 5 / fail 5 (all fingers) / unverified 39 |
| Boot health after restart | `active`, safety gate DISARMED with `motion_ready=false`, both cameras opened, voice mic/speaker/stt/tts all `real`, ESP32 heartbeat watchdog armed, no ERROR-level lines; temp 82.3 °C under the bench load, 1.4 GB free of 3.8 GB |

**NOT VERIFIED - what this section must never let anyone claim:**

1. **No held object has ever been named as a fact.** Six real camera frames of a
   person standing at the CSI eye are now named as fact ("That is a person.",
   0.905-0.939), but nothing has been *held up* for the lens and named - the
   corpus has no bottle, cup or tool frame above the 0.8 bar, so the case the
   pointing gate was built for is still unproven.
2. **No object answer has been HEARD from the robot's own speaker.** Everything
   above was measured through the code path, not through the audio output.
3. **The corpus replay hands both camera roles the SAME stored frame**
   (`vision_matrix.py`'s grab ignores the hint), so the retry's second look is
   measured as a cost in replay, not as a genuinely different view. The real
   two-eye difference can only be measured on the bench with the service stopped.
4. **The second look has never been taken on real pixels.** After the adaptive
   budget, 0 of 98 real-frame answers consulted the other eye and 22 recorded
   `skipped-no-budget`: the skip branch is now proven on real frames, and the
   branch that actually reads the second camera is the one that is only covered
   by unit tests and by replay.
5. **The corpus itself is thin:** 16 records, only 4 identify cases with frames,
   so identify accuracy percentages in the matrix are marked insufficient
   evidence.

Rollback: previous copies of every deployed file are in
`/home/krptech/piebot/bak/20261019-pointing/live/` (pre-pointing), `.../step1/`,
`.../step2/` and `.../step3/` (each intermediate step; `step3` is what the band
and budget change replaced); restoring them and restarting `shresth-robot`
returns the board to the earlier behaviour. The knobs are
`vision.pointing_confirm_confidence`, `vision.awareness_camera` and
`vision.fast_tier_deadline_s`, and the live `configs/robot.default.yaml` on the
board was **not** overwritten by this deploy - every value above comes from the
schema defaults.

## Truthfulness

- Every frame/report carries `simulated`; the pipeline forces `simulated=True`
  whenever the camera source is simulated, regardless of model backend.
- Do not claim object counts, distances, or detections as hardware truth until
  real capture is verified on hardware.