"""Phoneme strings -> a viseme timeline with real audio timestamps.

The kiosk needs to know, for every moment of a spoken sentence, *which shape the
lips are in*. Loudness alone cannot answer that: /i/ and /a/ are equally loud and
have nothing else in common, and /m/ is silent while the lips are doing something
very visible. So this module turns the phoneme string that eSpeak itself produced
for the utterance into a list of timed mouth shapes.

Where the timing comes from, in order of trust:

1. **Measured word durations.** Each word of the utterance is synthesised on its
   own, to memory, and its sample count is read. That is the same engine, voice
   and rate as the real clip, so the durations are the engine's own.
2. **The real clip's total length.** The word durations are rescaled to it, which
   absorbs the prosody that word-by-word synthesis loses at the boundaries.
3. **The measured envelope.** Word gaps in the 30 Hz envelope are the one ground
   truth that exists inside the finished audio; the timeline is slid so that its
   word boundaries land on those gaps. A viseme that would open the mouth across a
   measured silence is a lip-sync error the viewer reads instantly, so silence wins
   over the model.

Within a word, phonemes are placed by class duration and the stressed vowel is
pulled onto the loudest frame of that word's window. Everything here is pure:
no subprocess, no pygame, no state - the caller supplies the measurements. A
missing measurement degrades to an evenly divided timeline rather than failing,
because the mouth is better slightly wrong than frozen.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

# The shape set. Eleven shapes cover every English phoneme's visible effect on
# the lips; the brief's named sounds (A E I O U M B P F V) are AA EE IJ OH OU MM
# MM MM FF FF respectively.
#
# Each entry is (jaw, spread, pucker, close, lower):
#   jaw     how far the mandible drops, 0..1
#   spread  how far the corners draw back toward the ears, 0..1
#   pucker  how far the lips push forward into a round hole, 0..1
#   close   how hard the two lips press together, 0..1
#   lower   how far the lower lip lifts toward the upper teeth, 0..1
#
# `spread` and `pucker` are the two shapes the old envelope-only mouth could not
# make at all, which is why /see/ and /so/ looked identical.
SHAPES: dict[str, tuple[float, float, float, float, float]] = {
    "rest": (0.00, 0.00, 0.00, 0.12, 0.00),   # the natural closed mouth
    "AA":   (1.00, 0.30, 0.00, 0.00, 0.00),   # a, ah, the open start of "out"
    "EE":   (0.58, 0.72, 0.00, 0.00, 0.00),   # e, ay
    "IJ":   (0.40, 0.92, 0.00, 0.00, 0.00),   # i, ee, ih
    "OH":   (0.72, 0.00, 0.52, 0.00, 0.00),   # o, aw, short u in "cup"
    "OU":   (0.44, 0.00, 0.86, 0.00, 0.00),   # oo, uew, the end of "out"
    "MM":   (0.02, 0.00, 0.05, 1.00, 0.00),   # m, n, ng, b, p
    "FF":   (0.14, 0.30, 0.00, 0.10, 0.90),   # f, v
    "SS":   (0.18, 0.58, 0.00, 0.05, 0.10),   # s, z, t, d, l
    "TH":   (0.28, 0.42, 0.00, 0.00, 0.20),   # th
    "KH":   (0.24, 0.16, 0.22, 0.14, 0.00),   # k, g, ch, j, r
    "WW":   (0.26, 0.00, 0.94, 0.06, 0.00),   # w, y-glide
}

# eSpeak's Kirshenbaum mnemonics -> shape. Upper case matters: `I` is /ɪ/ while
# `i:` is /iː/, and `a` is /æ/ while `@` is the reduced vowel.
PHONEME_SHAPE: dict[str, str] = {
    # vowels and the single symbols that carry a diphthong's first half
    "i:": "IJ", "i": "IJ", "I": "IJ", "Q": "IJ",
    "e": "EE", "E": "EE", "@": "AA", "6": "AA",
    "a": "AA", "A": "AA", "A:": "AA", "V": "AA", "?": "AA",
    "o": "OH", "O": "OH", "O:": "OH", "0": "OH", "8": "OH",
    "u:": "OU", "u": "OU", "U": "OU", "3:": "OH", "3": "OH", "V:": "AA",
    "R": "KH", "r": "KH", "L": "SS", "l": "SS", "5": "SS",
    # consonants
    "m": "MM", "n": "MM", "N": "MM", "n:": "MM",
    "b": "MM", "p": "MM",
    "f": "FF", "v": "FF",
    "s": "SS", "z": "SS", "S": "SS", "Z": "SS",
    "t": "SS", "d": "SS", "tS": "KH", "dZ": "KH", "TS": "KH", "DZ": "KH",
    "T": "TH", "D": "TH", "C": "TH", "@=": "TH",
    "k": "KH", "g": "KH", "gZ": "KH", "x": "KH", "h": "KH", "H": "KH",
    "w": "WW", "j": "WW", "j@": "EE",
}

# Symbols that mean "this phoneme is longer", not "a different shape".
LENGTH_MARKS = (":",)
# Markers carrying no lip shape at all: stress, syllable and word boundaries.
IGNORED = set("'2#,_;!*~()[]{}\"")

# Relative durations by shape, in arbitrary units. Vowels carry the syllable, so
# they dominate; a stop is a closure you barely see. Tuned so a CVC word puts
# roughly 60 % of its time on the vowel, which is what measured speech does.
DURATION_WEIGHT: dict[str, float] = {
    "AA": 1.70, "EE": 1.55, "IJ": 1.50, "OH": 1.60, "OU": 1.45,
    "MM": 0.60, "FF": 0.70, "SS": 0.75, "TH": 0.75, "KH": 0.85, "WW": 0.80,
    "rest": 0.00,
}


def _classify(symbol: str) -> str | None:
    """One Kirshenbaum symbol -> shape name, or None for a marker."""
    if not symbol:
        return None
    if symbol in PHONEME_SHAPE:
        return PHONEME_SHAPE[symbol]
    stripped = symbol.rstrip(":")
    if stripped in PHONEME_SHAPE:
        return PHONEME_SHAPE[stripped]
    first = symbol[0]
    if first in IGNORED:
        return _classify(symbol[1:]) if len(symbol) > 1 else None
    if first in PHONEME_SHAPE:
        return PHONEME_SHAPE[first]
    return None


def phonemes_to_shapes(text: str) -> list[tuple[str, bool]]:
    """A word's phoneme string -> [(shape, is_stressed), ...].

    eSpeak writes primary stress as an apostrophe before the stressed syllable's
    vowel; that vowel is the one the loudness peak belongs to.
    """
    out: list[tuple[str, bool]] = []
    pending_stress = False
    for token in _tokenize(text):
        if token in ("'", "2"):
            pending_stress = token == "'"
            continue
        shape = _classify(token)
        if shape is None:
            continue
        out.append((shape, pending_stress))
        pending_stress = False
    return out


def _tokenize(text: str) -> list[str]:
    """Split a phoneme string into symbols, keeping the two-character affricates.

    The mnemonics are variable width (`tS`, `dZ`, `i:`, `3:`) and reading them one
    character at a time turns /tʃ/ into /t/ + /ʃ/, which is not wrong about the
    mouth but is wrong about the timing - affricates get one window, not two.
    """
    out: list[str] = []
    i = 0
    while i < len(text):
        two = text[i:i + 2]
        if two in PHONEME_SHAPE:
            out.append(two)
            i += 2
            continue
        three = text[i:i + 3]
        if three in PHONEME_SHAPE:
            out.append(three)
            i += 3
            continue
        ch = text[i]
        if ch in IGNORED and ch not in ("'", "2"):
            i += 1
            continue
        out.append(ch)
        i += 1
    return out


def words_from_phonemes(phoneme_text: str) -> list[str]:
    """Split eSpeak's whole-utterance phoneme output at the word boundaries.

    eSpeak separates words with spaces in `-x` output, so the word count of this
    split must match the word count of the text - the caller trusts it as such and
    pairs each group with that word's measured duration.
    """
    return [group for group in phoneme_text.split() if group]


def shape_spans(shapes: Sequence[tuple[str, bool]], start_s: float,
                dur_s: float) -> list[tuple[float, float, str]]:
    """Divide one word's window across its shapes by relative duration."""
    if dur_s <= 0.0 or not shapes:
        return []
    weights = [max(0.15, DURATION_WEIGHT.get(name, 1.0)) for name, _ in shapes]
    total = sum(weights)
    spans: list[tuple[float, float, str]] = []
    at = start_s
    for (name, _stress), weight in zip(shapes, weights, strict=True):
        width = dur_s * weight / total
        spans.append((at, width, name))
        at += width
    # Rounding leaves the last span a hair short of the window; make it meet.
    if spans:
        last = spans[-1]
        spans[-1] = (last[0], max(0.0, start_s + dur_s - last[0]), last[2])
    return spans


def stressed_index(shapes: Sequence[tuple[str, bool]]) -> int:
    """The shape the loudness peak of the word belongs to."""
    for i, (_name, stress) in enumerate(shapes):
        if stress:
            return i
    # No stress mark (a monosyllable eSpeak left unmarked): the longest vowel.
    best, best_weight = 0, -1.0
    for i, (name, _stress) in enumerate(shapes):
        weight = DURATION_WEIGHT.get(name, 1.0)
        if weight > best_weight:
            best, best_weight = i, weight
    return best


def gaps_from_envelope(env: Sequence[float], rate: float,
                       floor: float = 0.12) -> list[tuple[float, float]]:
    """(start_s, end_s) of every quiet stretch in the measured envelope.

    These are the only in-clip facts the timeline can be checked against: a word
    boundary that is not over a measured gap is a guess.
    """
    if not env or rate <= 0.0:
        return []
    gaps: list[tuple[float, float]] = []
    start: float | None = None
    for i, value in enumerate(env):
        quiet = value <= floor
        if quiet and start is None:
            start = i / rate
        elif not quiet and start is not None:
            gaps.append((start, i / rate))
            start = None
    if start is not None:
        gaps.append((start, len(env) / rate))
    return gaps


def _nearest_gap(target_s: float, gaps: Sequence[tuple[float, float]],
                 max_shift_s: float) -> float | None:
    """The edge of the gap nearest to `target_s`, if it is close enough to trust."""
    best: float | None = None
    best_distance = max_shift_s
    for lo, hi in gaps:
        for edge in (lo, hi):
            distance = abs(edge - target_s)
            if distance < best_distance:
                best, best_distance = edge, distance
    return best


def build_timeline(phoneme_text: str, word_durations: Sequence[float],
                   total_duration_s: float, *, rate: float = 30.0,
                   env: Sequence[float] | None = None,
                   max_shift_s: float = 0.10) -> list[dict[str, Any]]:
    """The whole utterance as timed shapes: [{t0, t1, s}, ...].

    `word_durations` comes from the engine (one synthesis per word), `total_duration_s`
    from the clip that is actually playing, and `env` from the same clip. With no
    word durations the division falls back to phoneme weights alone; with no
    envelope nothing is snapped and the model is used as-is.
    """
    groups = words_from_phonemes(phoneme_text)
    if not groups or total_duration_s <= 0.0:
        return []

    shapes_per_word = [phonemes_to_shapes(group) for group in groups]
    if word_durations and len(word_durations) == len(groups):
        weights = [max(0.0, float(d)) for d in word_durations]
    else:
        weights = [sum(max(0.15, DURATION_WEIGHT.get(n, 1.0)) for n, _ in s) or 1.0
                   for s in shapes_per_word]
    total_weight = sum(weights)
    if total_weight <= 0.0:
        return []
    scale = total_duration_s / total_weight

    gaps = gaps_from_envelope(env or [], rate)
    spans: list[tuple[float, float, str]] = []
    at = 0.0
    for shapes, weight in zip(shapes_per_word, weights, strict=True):
        width = weight * scale
        # The word's own start is where the model says it is; if a measured gap
        # edge sits near that, believe the measurement over the model.
        snapped = _nearest_gap(at, gaps, max_shift_s) if gaps else None
        if snapped is not None:
            at = snapped
        word_spans = shape_spans(shapes, at, width)
        spans.extend(word_spans)
        # A word with no shapes still owns its slot in the timeline, so the next
        # word starts where this one ended rather than stacking on the last vowel.
        at = word_spans[-1][0] + word_spans[-1][1] if word_spans else at + width
    _pull_to_peaks(spans, shapes_per_word, env, rate)
    return [{"t0": round(s, 4), "t1": round(s + w, 4), "s": name}
            for s, w, name in spans]


def _pull_to_peaks(spans: list[tuple[float, float, str]],
                   shapes_per_word: Sequence[Sequence[tuple[str, bool]]],
                   env: Sequence[float] | None, rate: float) -> None:
    """Slide each word's stressed vowel onto that word's loudest frame, in place.

    Deliberately small: the vowel is stretched toward the peak rather than jumped
    to it, because a shape that teleports across the word is visible as a stutter.
    Mutates `spans` (the tuples are replaced, the list identity is kept).
    """
    if not env or rate <= 0.0:
        return
    index = 0
    for shapes in shapes_per_word:
        count = len(shapes)
        if not count:
            continue
        group = spans[index:index + count]
        index += count
        peak = stressed_index(shapes)
        lo = group[0][0]
        hi = group[-1][0] + group[-1][1]
        if hi <= lo:
            continue
        frames = range(max(0, int(lo * rate)), min(len(env), int(hi * rate) + 1))
        if not shapes[peak][1] or not frames:
            continue
        best = max(frames, key=lambda f: env[f])
        target = best / rate
        start, width, name = group[peak]
        centre = start + width / 2.0
        shift = max(-width * 0.5, min(width * 0.5, (target - centre) * 0.6))
        if abs(shift) < 1.0 / rate / 2.0:
            continue
        group[peak] = (start + shift, width, name)
        spans[index - count:index] = group


def sample_at(spans: Sequence[Sequence[Any]], t_s: float,
              crossfade_s: float = 0.045) -> tuple[str, float, str, float]:
    """The shape holding at `t_s`, and the one it is leaving.

    Returns (outgoing, weight_out, incoming, weight_in). Two shapes are returned
    rather than one because a real mouth is never between phonemes instantly: the
    co-articulation tail of the previous vowel is what makes "may" not read as two
    separate faces.
    """
    if not spans:
        return ("rest", 1.0, "rest", 0.0)
    current = None
    for span in spans:
        if span[0] <= t_s < span[0] + span[1]:
            current = span
            break
    if current is None:
        return ("rest", 1.0, "rest", 0.0)
    start, width, name = current[0], current[1], current[2]
    into = t_s - start
    if width > 0 and into < crossfade_s:
        previous = _before(spans, start)
        weight = into / crossfade_s
        return (previous if previous else "rest", 1.0 - weight, name, weight)
    return (name, 1.0, name, 0.0)


def _before(spans: Sequence[Sequence[Any]], t_s: float) -> str | None:
    best_start, best = None, None
    for span in spans:
        if span[0] < t_s and (best is None or span[0] > best):
            best, best_start = span[0], span[2]
    return best_start


def blend(shape_a: str, weight_a: float, shape_b: str,
          weight_b: float) -> tuple[float, float, float, float, float]:
    """The five lever values for a weighted pair of shapes."""
    a = SHAPES.get(shape_a, SHAPES["rest"])
    b = SHAPES.get(shape_b, SHAPES["rest"])
    total = max(1e-6, weight_a + weight_b)
    return tuple((a[i] * weight_a + b[i] * weight_b) / total for i in range(5))  # type: ignore[arg-type,return-value]


def decode_track(payload: dict[str, Any] | None) -> list[tuple[float, float, str]]:
    """The `vis` field of a speech payload back into (t0, width, shape)."""
    if not payload:
        return []
    track = payload.get("vis")
    if not isinstance(track, list):
        return []
    out: list[tuple[float, float, str]] = []
    for entry in track:
        if isinstance(entry, dict):
            t0 = float(entry.get("t0", 0.0))
            t1 = float(entry.get("t1", t0))
            name = str(entry.get("s", "rest"))
        elif isinstance(entry, (list, tuple)) and len(entry) >= 3:
            t0, t1, name = float(entry[0]), float(entry[1]), str(entry[2])
        else:
            continue
        if name in SHAPES and t1 > t0 >= 0.0:
            out.append((t0, t1 - t0, name))
    return out
