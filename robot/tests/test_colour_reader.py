"""Tests for the deterministic colour reader (numpy only, no camera needed).

These lock the honesty behaviour as much as the arithmetic: a colour that is not
in the pixels must come back `unknown`, not a guess.
"""

from __future__ import annotations

import numpy as np
import pytest

from app.perception.vision.colour import (
    ColourRead,
    _band,
    colour_of,
    crop,
    dominant_colour,
    hsv_channels,
)


def swatch(rgb, height: int = 40, width: int = 40):
    """Solid tile. Arguments are RGB; the array is BGR, like the camera."""
    red, green, blue = rgb
    return np.tile(
        np.array((blue, green, red), dtype=np.uint8).reshape(1, 1, 3),
        (height, width, 1),
    )


def test_pure_hues_get_their_names():
    cases = {
        (255, 0, 0): "red",
        (255, 128, 0): "orange",
        (255, 255, 0): "yellow",
        (0, 200, 0): "green",
        (0, 255, 255): "cyan",
        (0, 80, 255): "blue",
        (150, 0, 255): "purple",
        (255, 100, 200): "pink",
    }
    for rgb, expected in cases.items():
        read = dominant_colour(swatch(rgb))
        assert read.name == expected, f"{rgb} read as {read.name}"
        assert read.confident is True


def test_achromatic_pixels_are_not_read_as_a_hue():
    assert colour_of(swatch((250, 250, 250))) == "white"
    assert colour_of(swatch((120, 120, 120))) == "grey"
    assert colour_of(swatch((10, 10, 10))) == "black"


def test_dark_saturated_brown_is_not_called_black():
    read = dominant_colour(swatch((120, 60, 20)))

    assert read.name in {"orange", "red", "brown"}
    assert read.value < 0.6


def test_too_few_pixels_is_unknown_not_a_guess():
    tiny = swatch((0, 0, 255), height=4, width=4)

    read = dominant_colour(tiny, min_pixels=240)

    assert read.name == "unknown"
    assert read.confident is False
    assert read.spoken() == "I cannot tell the colour from what I can see."


def test_an_empty_region_is_unknown():
    image = swatch((0, 0, 255))

    assert dominant_colour(image[0:0]).name == "unknown"


def test_a_half_and_half_scene_refuses_to_name_one_colour():
    image = np.concatenate([swatch((255, 0, 0), 40, 20), swatch((0, 0, 255), 40, 20)], axis=1)

    read = dominant_colour(image, confidence_fraction=0.6)

    assert read.confident is False
    assert read.fraction == pytest.approx(0.5, abs=0.02)


def test_box_selects_a_region_of_the_frame():
    image = np.concatenate([swatch((255, 0, 0), 40, 40), swatch((0, 0, 255), 40, 40)], axis=1)

    assert colour_of(image, box=(0.5, 0.0, 1.0, 1.0)) == "blue"
    assert colour_of(image, box=(0.0, 0.0, 0.5, 1.0)) == "red"


def test_crop_clips_a_box_that_runs_off_the_edge():
    image = swatch((0, 0, 255))

    region = crop(image, (0.9, 0.9, 1.5, 1.5))

    assert region.shape[0] == region.shape[1] == 4


def test_crop_of_a_box_outside_the_frame_is_empty_not_wrapped():
    image = swatch((0, 255, 0))

    assert crop(image, (2.0, 2.0, 3.0, 3.0)).size == 0


def test_simulated_source_stays_labelled():
    read = dominant_colour(swatch((0, 0, 255)), simulated=True)

    assert read.simulated is True


def test_hsv_channels_match_the_known_formula():
    hue, sat, val = hsv_channels(swatch((0, 0, 255)))

    assert float(hue[0, 0]) == pytest.approx(240.0)
    assert float(sat[0, 0]) == pytest.approx(1.0)
    assert float(val[0, 0]) == pytest.approx(1.0)


def test_hue_band_boundaries_are_consistent_with_the_scalar_lookup():
    """The vectorised tally and the scalar definition must never disagree."""
    for degrees in range(0, 360, 5):
        image = swatch(_hsv_rgb(degrees))
        hue, _sat, _val = hsv_channels(image)
        assert dominant_colour(image).name == _band(float(hue[0, 0]))


def _hsv_rgb(degrees: float) -> tuple[int, int, int]:
    """Full-saturation RGB for a hue in degrees (test helper)."""
    sector = int(degrees // 60) % 6
    ramp = int(round(255 * ((degrees % 60) / 60.0)))
    return (
        (255, ramp, 0),
        (255 - ramp, 255, 0),
        (0, 255, ramp),
        (0, 255 - ramp, 255),
        (ramp, 0, 255),
        (255, 0, 255 - ramp),
    )[sector]


def test_colour_read_spoken_phrase_names_the_colour():
    assert ColourRead("red", 0.9, 0.8, 0.7, 500).spoken() == "It looks red."
