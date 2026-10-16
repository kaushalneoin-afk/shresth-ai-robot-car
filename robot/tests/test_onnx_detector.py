"""Unit tests for the ONNX detector decode path (numpy-only, runs anywhere).

The runtime itself (onnxruntime) is absent on the dev host, so these tests
cover the geometry that actually breaks in production: layout transposition,
letterbox un-scaling, objectness exports, NMS and honest empty results.
"""

from __future__ import annotations

import numpy as np
import pytest

from app.perception.vision.onnxdetect import (
    COCO_CLASSES,
    OnnxDetector,
    decode_yolo,
    letterbox,
)


def _raw_channels_first(box_xywh, cls=0, score=0.9, columns=84, anchors=8400):
    arr = np.zeros((1, columns, anchors), dtype=np.float32)
    arr[0, 0:4, 5] = box_xywh
    arr[0, 4 + cls, 5] = score
    return arr[0]


def test_letterbox_reports_geometry_for_a_wide_frame():
    image = np.zeros((480, 640, 3), dtype=np.uint8)
    blob, box = letterbox(image, 640)

    assert blob.shape == (1, 3, 640, 640)
    assert blob.dtype == np.float32
    assert box.scale == pytest.approx(1.0)
    assert box.pad_x == pytest.approx(0.0)
    assert box.pad_y == pytest.approx(80.0)
    assert (box.orig_w, box.orig_h) == (640, 480)


def test_letterbox_pads_with_grey_not_black():
    image = np.zeros((200, 400, 3), dtype=np.uint8)
    blob, box = letterbox(image, 640)

    # A 2:1 image leaves letterbox bands top and bottom at the 114 grey value.
    assert box.pad_x == pytest.approx(0.0)
    assert box.pad_y == pytest.approx(160.0)
    assert blob[0, :, 0, 0] == pytest.approx(114 / 255.0)
    assert blob[0, :, 320, 200] == pytest.approx(0.0)


def test_decode_maps_a_centred_box_to_normalised_half():
    image = np.zeros((480, 640, 3), dtype=np.uint8)
    _, box = letterbox(image, 640)
    raw = _raw_channels_first([320.0, 320.0, 100.0, 100.0])

    found = decode_yolo(raw, box, conf_thr=0.3)

    assert len(found) == 1
    det = found[0]
    assert det.class_id == "person"
    assert (det.x_min, det.y_min, det.x_max, det.y_max) == pytest.approx(
        (0.421875, 0.3958333, 0.578125, 0.6041667), abs=1e-4
    )
    assert det.simulated is False


def test_decode_accepts_both_output_layouts():
    image = np.zeros((480, 640, 3), dtype=np.uint8)
    _, box = letterbox(image, 640)
    channels_first = _raw_channels_first([320.0, 320.0, 100.0, 100.0])
    anchors_first = channels_first.T[np.newaxis, ...]

    a = decode_yolo(channels_first, box, conf_thr=0.3)
    b = decode_yolo(anchors_first, box, conf_thr=0.3)

    assert [d.box() for d in a] == [d.box() for d in b]


def test_decode_un_pads_both_axes_for_a_portrait_frame():
    image = np.zeros((480, 360, 3), dtype=np.uint8)
    _, box = letterbox(image, 640)
    assert box.pad_x == pytest.approx(80.0)
    assert box.pad_y == pytest.approx(0.0)
    raw = _raw_channels_first([320.0, 320.0, 100.0, 100.0])

    det = decode_yolo(raw, box, conf_thr=0.3)[0]

    assert det.center()[0] == pytest.approx(0.5, abs=1e-3)
    assert det.center()[1] == pytest.approx(0.5, abs=1e-3)


def test_decode_handles_a_normalised_box_export():
    """Some community exports emit 0..1 fractions instead of letterbox pixels."""
    image = np.zeros((480, 640, 3), dtype=np.uint8)
    _, box = letterbox(image, 640)
    raw = _raw_channels_first([320.0 / 640, 320.0 / 640, 100.0 / 640, 100.0 / 640])

    det = decode_yolo(raw, box, conf_thr=0.3, input_size=640)[0]

    assert det.center() == pytest.approx((0.5, 0.5), abs=1e-3)
    assert det.area() > 0.01


def test_decode_keeps_a_real_pixel_box_when_scaling_is_off():
    image = np.zeros((480, 640, 3), dtype=np.uint8)
    _, box = letterbox(image, 640)
    raw = _raw_channels_first([320.0, 320.0, 100.0, 100.0])

    det = decode_yolo(raw, box, conf_thr=0.3, input_size=320)[0]

    assert det.center() == pytest.approx((0.5, 0.5), abs=1e-3)


def test_decode_folds_objectness_into_scores():
    image = np.zeros((480, 640, 3), dtype=np.uint8)
    _, box = letterbox(image, 640)
    arr = np.zeros((1, 85, 2100), dtype=np.float32)
    arr[0, 0:4, 7] = [320.0, 320.0, 100.0, 100.0]
    arr[0, 4, 7] = 0.5  # objectness
    arr[0, 5, 7] = 0.8  # person class score

    found = decode_yolo(arr, box, conf_thr=0.3)

    assert len(found) == 1
    assert found[0].confidence == pytest.approx(0.4, abs=1e-3)


def test_decode_returns_nothing_below_threshold():
    image = np.zeros((480, 640, 3), dtype=np.uint8)
    _, box = letterbox(image, 640)
    raw = _raw_channels_first([320.0, 320.0, 100.0, 100.0], score=0.2)

    assert decode_yolo(raw, box, conf_thr=0.35) == []


def test_decode_suppresses_duplicate_boxes():
    image = np.zeros((480, 640, 3), dtype=np.uint8)
    _, box = letterbox(image, 640)
    raw = np.zeros((84, 8400), dtype=np.float32)
    for anchor, score in ((5, 0.9), (6, 0.8)):
        raw[0:4, anchor] = [320.0, 320.0, 100.0, 100.0]
        raw[4, anchor] = score

    found = decode_yolo(raw, box, conf_thr=0.3, iou_thr=0.45)

    assert len(found) == 1
    assert found[0].confidence == pytest.approx(0.9)


def test_decode_keeps_two_separate_objects():
    image = np.zeros((480, 640, 3), dtype=np.uint8)
    _, box = letterbox(image, 640)
    raw = np.zeros((84, 8400), dtype=np.float32)
    raw[0:4, 5] = [120.0, 200.0, 80.0, 80.0]
    raw[4, 5] = 0.9
    raw[0:4, 6] = [520.0, 440.0, 80.0, 80.0]
    raw[4 + 39, 6] = 0.7  # bottle

    found = decode_yolo(raw, box, conf_thr=0.3)

    assert sorted(d.class_id for d in found) == ["bottle", "person"]


def test_decode_clips_boxes_to_the_frame():
    image = np.zeros((480, 640, 3), dtype=np.uint8)
    _, box = letterbox(image, 640)
    raw = _raw_channels_first([10.0, 10.0, 600.0, 600.0])

    det = decode_yolo(raw, box, conf_thr=0.3)[0]

    assert det.x_min >= 0.0 and det.y_min >= 0.0
    assert det.x_max <= 1.0 and det.y_max <= 1.0


def test_decode_labels_an_unknown_class_index_without_inventing_a_name():
    image = np.zeros((480, 640, 3), dtype=np.uint8)
    _, box = letterbox(image, 640)
    raw = np.zeros((len(COCO_CLASSES) + 8, 8400), dtype=np.float32)
    raw[0:4, 5] = [320.0, 320.0, 100.0, 100.0]
    raw[4 + len(COCO_CLASSES) + 3, 5] = 0.9

    det = decode_yolo(raw, box, conf_thr=0.3)[0]

    assert det.class_id.startswith("class_")


def test_decode_survives_a_malformed_output():
    image = np.zeros((480, 640, 3), dtype=np.uint8)
    _, box = letterbox(image, 640)

    assert decode_yolo(np.zeros((0, 0), dtype=np.float32), box) == []
    assert decode_yolo(np.zeros((3,), dtype=np.float32), box) == []


def test_detector_reports_unavailable_without_the_runtime_or_model(tmp_path):
    detector = OnnxDetector(tmp_path / "missing.onnx")

    assert detector.simulated is False
    assert detector.available() is False
    with pytest.raises((RuntimeError, FileNotFoundError)):
        detector.load()


def test_detector_detect_is_empty_on_a_blank_frame():
    detector = OnnxDetector("models/yolo11n.onnx")

    assert detector.detect(None) == []
    assert detector.detect(np.zeros((0, 0, 3), dtype=np.uint8)) == []
