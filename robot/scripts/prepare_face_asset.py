#!/usr/bin/env python3
"""Bake the kiosk portrait asset from a source photograph.

Build tooling, not runtime logic: the kiosk loads the finished PNG and never
processes a photograph. This exists so the shipped asset is reproducible from its
source and its grading is written down instead of living in somebody's image
editor - the same rule that makes the firmware versioned.

What it does, in order:

1. Crops to head and shoulders (the bench photo's wall carries a calendar poster
   that must not end up on the appliance's face).
2. Keys the flat white wall out of the subject by brightness and saturation,
   keeping only the parts of that key which touch a frame edge, and replaces it
   with the deep navy ground the interface is drawn on.
3. Paints the cyan rim light along the subject's contour so the head separates
   from that ground the way the rest of the screen does.
4. Grades the subject cool, melts the shoulders into the ground so the crop has
   no visible hem, and vignettes the frame.

The eye and mouth anchors in the JSON are measured in *source* pixels and rebased
into the baked image, because the runtime warps this portrait rather than
detecting anything in it.

Usage:
  python3 scripts/prepare_face_asset.py SOURCE.jpg OUT.png --anchors anchors.json
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

import numpy as np
from PIL import Image, ImageFilter

try:
    import cv2
except ImportError as exc:  # pragma: no cover - build-time dependency, not runtime
    raise SystemExit(f"this build tool needs opencv for the matte: {exc}") from exc

# The interface ground. Kept in step with the panel colours in app/ui/kiosk.py so
# the head sits *in* the screen rather than pasted on top of it.
GROUND_TOP = (7, 12, 28)
GROUND_BOTTOM = (11, 18, 40)
BLOOM_COLOR = (18, 62, 96)
RIM_COLOR = (60, 170, 255)
RIM_STRENGTH = 0.34
BOTTOM_MELT = 0.14
# Where the photograph's beige tee becomes the interface's dark garment. 0.79 is
# just below the measured chin, so the ramp can never reach the face.
GARMENT_TINT = (16, 26, 52)
GARMENT_START = 0.775
GARMENT_FULL = 0.95
GARMENT_STRENGTH = 0.92


def _float(image: Image.Image) -> np.ndarray:
    return np.asarray(image.convert("RGB"), dtype=np.float32) / 255.0


def _to_image(plane: np.ndarray) -> Image.Image:
    return Image.fromarray(np.clip(plane * 255.0 + 0.5, 0, 255).astype(np.uint8))


def wall_mask(rgb: np.ndarray) -> np.ndarray:
    """Raw colour key: 1.0 where a pixel has the lit wall's signature.

    A white wall is bright *and* unsaturated, which is enough to separate it from
    skin, hair and a beige shirt without a trained matting model. The threshold is
    deliberately narrow: lifting it starts eating the forehead highlight.
    """
    lum = rgb.mean(axis=2)
    spread = rgb.max(axis=2) - rgb.min(axis=2)
    return ((lum > 0.70) & (spread < 0.13) & (rgb[..., 2] > 0.62)).astype(np.uint8)


def matte(rgb: np.ndarray) -> np.ndarray:
    """Soft 0-1 subject matte: the person, solid, and nothing else.

    The raw colour key is only a starting point. Four repairs make it safe to
    composite against a dark ground:

    * a closing pass absorbs the scuffs and nail holes the wall actually has;
    * only key regions touching a frame edge count as background, so a bright
      forehead or an eye specular - interior, and unmistakably the person - is
      never keyed out;
    * holes are filled and everything but the largest blob is dropped, so no
      grey island is left floating in the navy where the wall was;
    * a small dilation keeps the feather from biting into the hair.
    """
    key = cv2.morphologyEx(wall_mask(rgb), cv2.MORPH_CLOSE,
                           cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))
    count, labels = cv2.connectedComponents(key, connectivity=4)
    if count > 1:
        border = set(np.unique(np.concatenate([
            labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1]])))
        border.discard(0)
        key = np.isin(labels, list(border)).astype(np.uint8)
    person = 1 - key
    person = cv2.dilate(person, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    count, labels = cv2.connectedComponents(person, connectivity=4)
    if count > 2:
        sizes = np.bincount(labels.ravel())
        sizes[0] = 0
        person = (labels == int(sizes.argmax())).astype(np.uint8)
    holes = 1 - person
    count, labels = cv2.connectedComponents(holes, connectivity=4)
    if count > 1:
        border = set(np.unique(np.concatenate([
            labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1]])))
        border.discard(0)
        enclosed = np.isin(labels, list(border)) ^ (labels > 0)
        person = np.where(enclosed, 1, person).astype(np.uint8)
    return feather(person.astype(np.float32), radius=2)


def feather(mask: np.ndarray, radius: int = 3) -> np.ndarray:
    values = np.clip(mask * 255.0 + 0.5, 0, 255).astype(np.uint8)
    if values.ndim == 3:
        values = values[..., 0]
    image = Image.fromarray(values).filter(ImageFilter.GaussianBlur(radius=radius))
    return np.asarray(image, dtype=np.float32) / 255.0


def _rgb(triple: tuple[int, int, int]) -> np.ndarray:
    """A 0-255 design colour as the 0-1 plane math the rest of this file uses."""
    return np.array(triple, dtype=np.float32) / 255.0


def ground(height: int, width: int) -> np.ndarray:
    """Vertical navy gradient with a soft cyan bloom behind the head."""
    y = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    plane = (1.0 - y) * _rgb(GROUND_TOP)[None, :] + y * _rgb(GROUND_BOTTOM)[None, :]
    plane = np.repeat(plane[:, None, :], width, axis=1)
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    glow = np.exp(-(((xx - width * 0.5) / (width * 0.42)) ** 2
                    + ((yy - height * 0.38) / (height * 0.30)) ** 2))
    return plane + glow[..., None] * _rgb(BLOOM_COLOR)[None, None, :] * 0.55


def rim_light(subject: np.ndarray, radius: int = 9) -> np.ndarray:
    """A cyan glow hugging the contour from the *ground* side.

    Kept off the subject's own pixels on purpose: a light painted along the edge
    of the head reads as a cut-out sticker, while the same light bleeding into the
    background behind it reads as a lit set.
    """
    outside = feather(cv2.dilate(subject.astype(np.uint8),
                                 cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                                           (radius, radius))).astype(
                        np.float32), radius=radius // 3) - subject
    band = np.clip(outside * 2.4, 0.0, 1.0)
    return band[..., None] * _rgb(RIM_COLOR)[None, None, :] * RIM_STRENGTH


def grade_subject(rgb: np.ndarray) -> np.ndarray:
    """Cool the skin slightly and lift contrast, leaving the likeness intact."""
    out = rgb.copy()
    shadows = out.mean(axis=2, keepdims=True)
    contrast = (out - 0.5) * 1.10 + 0.5
    out = np.where(shadows < 0.45, contrast, out * 0.96 + contrast * 0.04)
    out[..., 0] *= 0.965
    out[..., 2] = np.clip(out[..., 2] * 1.075, 0.0, 1.0)
    # The bench flash leaves a greasy sheen on the forehead; rolling the top of the
    # luminance off keeps the skin reading as skin under the panel's own glow.
    sheen = np.clip(shadows - 0.66, 0.0, 1.0)
    return out - sheen * np.array((0.30, 0.26, 0.16), dtype=np.float32)[None, None, :]


def garment(rgb: np.ndarray) -> np.ndarray:
    """Blend the casual tee below the chin into the interface's navy.

    The photograph's shirt is a beige everyday tee; left as-is it is the one
    element on screen that does not look designed. The ramp starts below the chin
    and only reaches full strength where the bottom melt has already taken over,
    so it never touches the face.
    """
    height, width = rgb.shape[:2]
    y = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    ramp = np.clip((y - GARMENT_START) / (GARMENT_FULL - GARMENT_START), 0.0, 1.0)
    ramp = (ramp * ramp * (3.0 - 2.0 * ramp)) * GARMENT_STRENGTH
    ramp = np.repeat(ramp, width, axis=1)[..., None]
    return rgb * (1.0 - ramp) + _rgb(GARMENT_TINT)[None, None, :] * ramp


def melt_bottom(plane: np.ndarray, ground_plane: np.ndarray) -> np.ndarray:
    """Fade the shoulders into the ground so the crop has no visible hem.

    A hard bottom edge is what makes a keyed portrait look pasted on. The ramp is
    a smoothstep over the last slice of height, so the figure dissolves into the
    same navy the panel behind it is drawn with.
    """
    height = plane.shape[0]
    y = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    start = 1.0 - BOTTOM_MELT
    t = np.clip((y - start) / BOTTOM_MELT, 0.0, 1.0)
    alpha = (t * t * (3.0 - 2.0 * t))[..., None]
    return plane * (1.0 - alpha) + ground_plane * alpha


def vignette(plane: np.ndarray, height: int, width: int) -> np.ndarray:
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    d = np.sqrt(((xx - width / 2) / (width / 2)) ** 2
                + ((yy - height / 2) / (height / 2)) ** 2)
    return plane * np.clip(1.18 - 0.34 * d, 0.0, 1.0)[..., None]


def prepare(source: str, anchors: dict[str, Any], target_height: int) -> np.ndarray:
    image = Image.open(source)
    crop = anchors["crop"]
    left, top = int(crop[0]), int(crop[1])
    right, bottom = int(crop[2]), int(crop[3])
    box = (left, top, min(right, image.width), min(bottom, image.height))
    image = image.crop(box)
    if image.height != target_height:
        scale = target_height / float(image.height)
        image = image.resize((max(1, int(round(image.width * scale))), target_height),
                             Image.LANCZOS)
    rgb = _float(image)
    height, width = rgb.shape[:2]
    ground_plane = ground(height, width)
    subject = matte(rgb)
    plane = garment(grade_subject(rgb)) * subject[..., None]
    plane = plane + ground_plane * (1.0 - subject)[..., None]
    plane = plane + rim_light(subject)
    plane = melt_bottom(np.clip(plane, 0.0, 1.0), ground_plane)
    return vignette(plane, height, width)


def scaled_anchors(anchors: dict[str, Any], source_box: tuple[int, int, int, int],
                   factor: float) -> dict[str, Any]:
    """Move source-pixel anchors into the baked image's coordinates."""
    left, top = source_box[0], source_box[1]

    def point(pair: list[float]) -> list[float]:
        return [round((pair[0] - left) * factor, 2), round((pair[1] - top) * factor, 2)]

    def box(values: list[float]) -> list[float]:
        return [round((values[0] - left) * factor, 2), round((values[1] - top) * factor, 2),
                round((values[2] - left) * factor, 2), round((values[3] - top) * factor, 2)]

    out: dict[str, Any] = {"eyes": [], "mouth": {}}
    for eye in anchors["eyes"]:
        out["eyes"].append({
            "box": box(eye["box"]),
            "lid_rest_y": round((eye["lid_rest_y"] - top) * factor, 2),
            "lid_closed_y": round((eye["lid_closed_y"] - top) * factor, 2),
            "skin_strip_h": round(eye["skin_strip_h"] * factor, 2),
        })
    mouth = anchors["mouth"]
    out["mouth"] = {
        "box": box(mouth["box"]),
        "lip_line_y": round((mouth["lip_line_y"] - top) * factor, 2),
        "upper_lip_y": round((mouth["upper_lip_y"] - top) * factor, 2),
        "jaw_pivot_y": round((mouth["jaw_pivot_y"] - top) * factor, 2),
        "corners": [point(c) for c in mouth["corners"]],
    }
    out["source_size"] = [round((source_box[2] - source_box[0]) * factor, 2),
                          round((source_box[3] - source_box[1]) * factor, 2)]
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    parser.add_argument("out")
    parser.add_argument("--anchors", required=True,
                        help="JSON with the measured source-pixel crop and anchors")
    parser.add_argument("--height", type=int, default=1000,
                        help="baked height in pixels; the kiosk scales it down again")
    parser.add_argument("--emit-anchors", default="",
                        help="write the rebased anchor JSON for the runtime here")
    args = parser.parse_args(argv)

    anchors = json.load(open(args.anchors, encoding="utf-8"))
    plane = prepare(args.source, anchors, args.height)
    _to_image(plane).save(args.out)
    print(f"wrote {args.out} {plane.shape[1]}x{plane.shape[0]}")
    if args.emit_anchors:
        crop = anchors["crop"]
        image = Image.open(args.source)
        box = (crop[0], crop[1], min(crop[2], image.width), min(crop[3], image.height))
        factor = args.height / float(box[3] - box[1])
        rebased = scaled_anchors(anchors, box, factor)
        rebased["display"] = anchors.get("display", {})
        json.dump(rebased, open(args.emit_anchors, "w", encoding="utf-8"), indent=1)
        print(f"wrote {args.emit_anchors} (scale {factor:.4f})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
