# Vision Subsystem (Phase 2 production computer vision)

Status: **implemented and unit-tested; real capture UNVERIFIED** because the
camera module is not physically installed (see `HARDWARE_BASELINE.md`). All
current outputs are `SIMULATED` frames.

## What exists

- `app/perception/vision/` — the whole pipeline:
  - `camera.py` — `CameraBackend` interface, `SimulatedCameraBackend`
    (numpy gradient generator), `PiCameraBackend` (picamera2/libcamera, only
    used when a camera is detected), `camera_detected()` probe,
    `build_camera_backend(config)`, `write_png` (pure-stdlib PNG writer).
  - `preprocess.py` — resize / luma / normalize (numpy only, no OpenCV).
  - `detection.py` — `Detector` interface + model registry
    (`detector_from_config`): `simulated` (deterministic blobs) and
    `motion` (no-model background difference). Extensible for Onnx/CV-DNN
    models later.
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

- Runtime: numpy only (plus picamera2 on the Pi once a camera is attached).
- No OpenCV is used anywhere in the current code path; detection/tracking
  (motion model) is pure numpy so it runs comfortably on the Pi.
- Optional psutil improves CPU/RAM reporting; falls back to `/proc`.

## Model installation (Pi, when connecting the camera)

The lightweight default is the no-model `motion` detector. Swapping in a real
classifier is behind the `Detector` interface + `detector_from_config`:

1. Add your model path/name to `configs/robot.default.yaml` under `vision:`.
2. Register a new detector in `detector_from_config` that loads the model
   (e.g., a TFLite/MobileNet-SSD or an ONNX runtime model) and returns
   `Detection`s. Mark non-simulated detectors `simulated = False`.
3. Verify FPS/CPU/RAM with `scripts/vision_diagnostics.py --model <name>`.

Performance targets to verify on the Pi once the camera is attached:

| Item | Target | How to measure |
| --- | --- | --- |
| Capture+depend loop FPS | >= 10 FPS at 640x480 | `vision_diagnostics.py` `fps=` column |
| CPU (motion model) | < 60% on Pi 4 | monitor `cpu=%` (psutil) |
| RAM (motion model) | < 150 MB | monitor `ram=%` |
| End-to-end latency | < 150 ms per report | timestamp in `FrameHealth` |

Nothing above is verified yet — no camera hardware.

## Truthfulness

- Every frame/report carries `simulated`; the pipeline forces `simulated=True`
  whenever the camera source is simulated, regardless of model backend.
- Do not claim object counts, distances, or detections as hardware truth until
  real capture is verified on hardware.