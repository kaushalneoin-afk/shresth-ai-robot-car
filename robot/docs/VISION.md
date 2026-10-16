# Vision Subsystem (Phase 2 production computer vision)

Status: **implemented, unit-tested, and running on the real device.** `shresth-
vision.service` on KRPtech answers spoken questions from real OV5647 + USB camera
frames through the ONNX tiers (measured 2026-10-16: colour 33-44 ms, fingers
204-248 ms, objects 735-920 ms, person 831 ms). **Accuracy is still UNVERIFIED** -
those are timings from an empty bench; ground truth for hands, objects and people
needs the operator (see the acceptance matrix in `HARDWARE_BASELINE.md`).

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

## Truthfulness

- Every frame/report carries `simulated`; the pipeline forces `simulated=True`
  whenever the camera source is simulated, regardless of model backend.
- Do not claim object counts, distances, or detections as hardware truth until
  real capture is verified on hardware.