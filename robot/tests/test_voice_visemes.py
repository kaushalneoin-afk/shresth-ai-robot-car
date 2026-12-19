"""The viseme timeline: what the mouth is doing at every instant of a clip.

The brief's highest-priority requirement is that the mouth follows the *words*,
not the volume. Loudness cannot answer "which shape is the lip in right now", so
these tests hold the three claims this module makes:

* the sounds named in the brief (A E I O U M B P F V) each get their own shape,
  and the shapes are distinguishable - /i:/ and /u/ cannot be the same face;
* the timeline is built from the engine's own phonemes and the clip's own
  measured durations, it covers the whole clip without gaps or overlaps, and a
  measured silence beats the model wherever they disagree;
* nothing is invented past the end of the audio.
"""

from __future__ import annotations

from app.voice.visemes import (
    PHONEME_SHAPE,
    SHAPES,
    blend,
    build_timeline,
    decode_track,
    gaps_from_envelope,
    phonemes_to_shapes,
    sample_at,
    words_from_phonemes,
)

# What `espeak -x` writes for "tell me a joke about robots", measured off the
# engine on the Pi. The spelling is Kirshenbaum, not IPA: `dZ` is /dʒ/, `0` is
# the wedge, `@` is the reduced vowel.
UTTERANCE = "t'El m,i:; a# dZ'oUk a#b,aUt r'oUb0ts"
# The same six words' durations as `espeak` reports them when each is synthesised
# on its own, which is what the producer on the Pi measures per clip.
WORD_TIMES = [0.42, 0.31, 0.10, 0.55, 0.60, 0.55]


class TestShapeSet:
    def test_every_sound_named_in_the_brief_has_its_own_shape(self) -> None:
        # A E I O U M B P F V, spelled the way the engine spells them.
        for symbol, expected in (("A", "AA"), ("a", "AA"), ("e", "EE"),
                                 ("I", "IJ"), ("i:", "IJ"), ("o", "OH"),
                                 ("u:", "OU"), ("m", "MM"), ("b", "MM"),
                                 ("p", "MM"), ("f", "FF"), ("v", "FF")):
            assert phonemes_to_shapes(symbol) == [(expected, False)], symbol

    def test_spread_and_pucker_are_different_faces(self) -> None:
        # The single reason an envelope-only mouth cannot satisfy the brief: at
        # the same loudness, /i:/ pulls the corners back and /u/ rounds them.
        jaw, spread_i, pucker_i, _close, _lower = SHAPES["IJ"]
        _jaw, spread_u, pucker_u, _c, _l = SHAPES["OU"]
        assert spread_i > 0.5 and pucker_i == 0.0
        assert pucker_u > 0.5 and spread_u == 0.0

    def test_a_bilabial_holds_the_lips_shut(self) -> None:
        jaw, _s, _p, close, _l = SHAPES["MM"]
        assert close >= 0.9 and jaw <= 0.05

    def test_rest_is_a_closed_mouth(self) -> None:
        assert SHAPES["rest"][0] == 0.0

    def test_every_shape_is_a_full_lever_tuple(self) -> None:
        assert all(len(v) == 5 for v in SHAPES.values())
        assert all(name in SHAPES for name in set(PHONEME_SHAPE.values()))


class TestTimeline:
    def test_the_engine_output_splits_into_words(self) -> None:
        assert len(words_from_phonemes(UTTERANCE)) == 6

    def test_it_covers_the_clip_once_with_no_gap_or_overlap(self) -> None:
        spans = build_timeline(UTTERANCE, WORD_TIMES, 1.98)
        assert spans, "no shapes at all means no lip-sync"
        assert spans[0]["t0"] == 0.0
        assert abs(spans[-1]["t1"] - 1.98) < 0.05
        for a, b in zip(spans, spans[1:], strict=False):
            assert b["t0"] >= a["t0"]
            assert abs(a["t1"] - b["t0"]) < 1e-6, "a hole between two visemes"

    def test_measured_word_durations_beat_model_weights(self) -> None:
        even = build_timeline("A A", [0.5, 0.5], 1.0)
        skewed = build_timeline("A A", [0.05, 0.95], 1.0)
        assert (skewed[0]["t1"] - skewed[0]["t0"]) < (even[0]["t1"] - even[0]["t0"])

    def test_a_measured_silence_moves_the_boundary(self) -> None:
        # The model puts the word change at 0.45 s; the audio is quiet across
        # 0.40-0.50, and the audio is what the viewer is hearing.
        env = [1.0, 1.0, 1.0, 1.0, 0.0, 1.0, 1.0, 1.0, 1.0, 1.0]
        assert gaps_from_envelope(env, 10.0) == [(0.4, 0.5)]
        free = build_timeline("A A", [0.45, 0.55], 1.0, env=None)
        snapped = build_timeline("A A", [0.45, 0.55], 1.0, env=env, rate=10.0)
        assert abs(free[1]["t0"] - 0.45) < 1e-6
        assert abs(snapped[1]["t0"] - 0.4) < 1e-6

    def test_no_measurements_still_produces_a_mouth(self) -> None:
        spans = build_timeline(UTTERANCE, [], 1.98)
        assert len(spans) > 10
        assert abs(spans[-1]["t1"] - 1.98) < 0.05

    def test_an_unparseable_utterance_yields_no_timeline(self) -> None:
        assert build_timeline("", [1.0], 1.0) == []
        assert build_timeline("A", [1.0], 0.0) == []


class TestSampling:
    def test_a_shape_is_crossfaded_in_not_switched(self) -> None:
        spans = [(0.0, 0.5, "AA"), (0.5, 0.5, "IJ")]
        out, w_out, inc, w_in = sample_at(spans, 0.5 + 0.02, crossfade_s=0.045)
        assert (out, inc) == ("AA", "IJ")
        assert 0.0 < w_in < 1.0 and abs(w_out + w_in - 1.0) < 1e-9

    def test_past_the_end_of_the_track_there_is_no_shape(self) -> None:
        # "Do not animate the mouth simply because the audio system is active."
        spans = [(0.0, 0.2, "AA")]
        assert sample_at(spans, 0.9) == ("rest", 1.0, "rest", 0.0)
        assert blend(*sample_at(spans, 0.9)) == SHAPES["rest"]

    def test_the_track_survives_the_status_round_trip(self) -> None:
        spans = build_timeline(UTTERANCE, WORD_TIMES, 1.98)
        back = decode_track({"vis": spans})
        assert len(back) == len(spans)
        assert back[0][0] == spans[0]["t0"]
        assert back[0][2] == spans[0]["s"]
        assert decode_track(None) == []
        assert decode_track({"vis": [{"t0": 1.0, "t1": 0.0, "s": "AA"}]}) == []
        assert decode_track({"vis": [{"t0": 0.0, "t1": 1.0, "s": "NOTAShape"}]}) == []

    def test_a_missing_shape_name_falls_back_to_rest(self) -> None:
        assert blend("AA", 1.0, "garbage", 0.0) == SHAPES["AA"]
