"""Task-specific fast vision tiers: answer a bounded question without a VLM.

Why this exists: measured on the Pi 2026-10-16, Moondream needed 320-406 s on a
real 640x480 frame, while the deterministic tiers below cost 33-770 ms on the
same board. "How many fingers am I showing?" is a geometry question, not a
language-model question, and answering it with a VLM made the robot mute for
five minutes.

Bounded tiers, chosen by the shape of the question:

- `fingers`  - a silhouette cut from what the eye saw when nothing was in shot
  (`motion.py`), counted by convexity defects and smoothed over recent frames
  (`hands.py`, `defects.py`). Read from the lower ground eye, where a hand held
  over the bench is in view. `fingers_segmentation: skin` puts the colour rule
  and the row profile back, which is the rollback, not the recommendation.
- `colour`   - HSV band histogram of the centre of the view (`colour.py`).
- `person` / `objects` / `where` - YOLO-nano on ONNX Runtime CPU (`onnxdetect.py`),
  read through one structured look (`awareness.py`), so a count is deduplicated by
  track and a position comes from the same inference the name came from. Which eye
  answers these is `awareness_camera`: the CSI bench camera by default, because it
  is the one that actually covers the things on the bench. `person` stays on the
  USB eye whatever that setting says - it is the only eye with a face in it.
- `count`    - "how many cups?", counted from the same structured look, so one
  thing tracked across frames is one cup and not two. A count is the one visual
  answer an operator can check at a glance, which makes it the answer that must
  never be guessed: a class the model cannot produce is refused, not counted as
  zero.
- `identify` - "is this a cup?" against the detector's own class vocabulary.
- `seek`     - "find the bottle": the same structured look, read as a goal
  (`goal.py`), so the reply is a finding or an honest absence, plus how far off the
  middle of the view the thing sits for anything that drives.

Anything else ("describe what you see") is genuinely open-ended and is left to
the VLM by returning tier `None`.

Truthfulness rules, enforced here rather than at the call site: a tier refuses
out loud when it is not sure, only names from the detector's own class vocabulary
are ever spoken as objects, an unavailable tool is reported as unavailable (so the
caller can fall back), and a frame the backend labels simulated stays labelled
simulated.

Perception only: this module never touches motors, GPIO or the serial link.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.perception.vision.basic_objects import (
    BASIC_OBJECT_SYNONYMS,
    BASIC_OBJECTS_VOCABULARY,
    get_object_proxies,
    resolve_basic_object,
)

logger = logging.getLogger("robot.vision.tiers")

FINGERS = "fingers"
COLOUR = "colour"
PERSON = "person"
OBJECTS = "objects"
IDENTIFY = "identify"
# "Where is the bottle?" - the object is known, its place in the view is asked for.
WHERE = "where"
# "Find the bottle." - the object is asked for, and whether it is in view at all is
# the answer. Same structured look, different thing to say: a position question has
# a thing to place, a seek may honestly report that there is nothing to place.
SEEK = "seek"
# "How many cups are there?" - the same structured look read as a tally. Every
# count comes from the gated awareness counts, so a thing seen across frames is
# one sighting, not one per frame.
COUNT = "count"
# The composed, model-free answer to an open-ended look. `resolve_tier` still
# returns None for these questions: a caller has to decide deliberately that a
# list of recognitions is what it wants to offer.
SCENE = "scene"

# A hand question, phrased however a person actually says it.
_FINGERS_RE = re.compile(
    r"\b(finger|fingers|digits?)\b|\bhow many (fingers|digits)\b", re.I)
_COLOUR_RE = re.compile(
    r"\b(colou?r|colou?red|hue)\b|\bwhat (colou?r|shade)\b", re.I)
_PERSON_RE = re.compile(
    r"\b(person|people|human|humans|somebody|someone|anyone|anybody|man|woman|"
    r"girl|boy|child|kids?)\b", re.I)
_OBJECT_RE = re.compile(
    r"\b(object|objects|thing|things|item|items|toy|toys|car|cars|cup|cups|"
    r"bottle|bottles|book|books|phone|phones|dog|dogs|cat|cats|"
    r"box|boxes|pen|pens|knife|knives|mobile|mobiles|key|keys|keychain|keychains|"
    r"key ring|key rings|carton|cartons|package|packages)\b", re.I)
# A tally question. Kept separate from `_OBJECT_RE` because "how many cups" is a
# count, not a request for a list of every name in view - and because the count
# tier answers a class the list tier would silently average into a sentence.
_COUNT_RE = re.compile(r"\b(how many|how much|count|number of)\b", re.I)
# A demonstration held up to the camera: the question points instead of naming a
# category. "Is this a box?" names nothing `_OBJECT_RE` looks for, so it used to
# reach no tier at all, and open-ended questions then go to a VLM this board has
# switched off. Deliberately narrow: "is it" and "do you see" are not here,
# because those are questions about the frame, not about one held-up thing.
_IDENTIFY_RE = re.compile(
    r"\b(?:is|are|was|were)\s+(?:this|that|these|those|it)\b"
    r"|\b(?:what|which)\s*(?:'s|\s+is|\s+does|\s+are|\s+was|\s+were)?\s+(?:this|that|these|those|it)\b"
    r"|\b(?:what|which)\s+(?:this|that|these|those|it)\s+is\b"
    r"|\b(?:identify|name|tell\s+me)\s+(?:what\s+)?(?:this|that|the|it)\b"
    r"|\bwhat\s+(?:do\s+you\s+see|am\s+i\s+holding|is\s+in\s+my\s+hand)\b"
    r"|\b(?:do\s+you\s+see|can\s+you\s+see|is\s+there)\s+(?:a|an|the\s+)?[\w' -]+"
    r"|\bwhat\s+object\b", re.I)
# The words after the demonstrative are what the operator is pointing at. One
# regex covers both shapes, because "what is this object" contains "is this".
# The article has to be followed by a space, or "are these apples" loses the
# first letter of the noun to a stolen "a".
_ASKED_RE = re.compile(
    r"\b(?:is|are|was|were)\s+(?:this|that|these|those|it)\s+(?:(?:a|an|the)\s+)?"
    r"(?P<asked>[\w' -]*)"
    r"|\b(?:do\s+you\s+see|can\s+you\s+see|is\s+there)\s+(?:(?:a|an|the)\s+)?"
    r"(?P<asked_see>[\w' -]*)", re.I)
# "What is in front of you" is a scene question about objects, not a request for
# a paragraph of description.
_IN_FRONT_RE = re.compile(r"\b(in front of (you|me|the robot)|what.s in front)\b", re.I)
# "Where is the bottle?" names a thing and asks for its place in the view. Kept
# separate from `_IDENTIFY_RE` because the answer is a position, not a yes or no,
# and separate from a place question because "where are we" has no detection in it.
_WHERE_RE = re.compile(r"\bwhere(?:'s| is| are| was| were)?\s", re.I)
# "Find the bottle." is an order to look rather than a question about a place: the
# true reply is "I have found one, on the right" or "there is none in my view", and
# the second one is the fact a caller needs before it decides to look elsewhere.
# `find out` is excluded because it is idiom for "learn", and a sentence about
# learning has no thing in it to look for.
#
# Anchored at the front of the sentence, with only politeness in front of the verb:
# "you will find that running is fun" carries the same verb and names nothing the
# camera could hold, and replying about the detector's vocabulary there would be a
# non sequitur read out loud.
_SEEK_RE = re.compile(
    r"^\s*(?:(?:please|kindly|now|then|and|can\s+you|could\s+you|will\s+you|"
    r"would\s+you|go\s+ahead)\s+)*"
    r"(?:find|finds|locate|locating|spot|spots|seek|seeking|search|searches|"
    r"searching|look\s+for)\b(?!\s+out\b)",
    re.I,
)
# A seek that is not about the bench. "search the web for news" and "what is the
# meaning of life" both name nothing this camera could hold, and the second branch
# of the robot's routing owns them; stealing either would turn a lookup into a
# statement about what the detector cannot see.
_NOT_A_SEEK_TARGET_RE = re.compile(
    r"\b(web|internet|online|news|google|meaning|weather|word|definition)\b", re.I)
# The words a seek says without naming anything to find. Without this filter
# "search for my keys" refuses on "search" as though it were a class the detector
# had failed to recognise, and the sentence blames the model for a verb.
_NOT_A_SEEK_WORD = frozenset({
    "find", "finds", "finding", "locate", "locates", "locating", "located",
    "spot", "spots", "spotting", "seek", "seeks", "seeking", "search",
    "searches", "searching", "look", "looks", "looking", "for",
})
# Which eye answers: only a question about the floor beneath the robot switches
# to the CSI camera. "Is there a person in front of you?" is about the operator,
# who is in the human camera's view.
_GROUND_RE = re.compile(
    r"\b(ground|floor|road|path|under|beneath|wheel|wheels|behind the robot)\b",
    re.I)
# Open-ended asks must keep reaching the VLM; recognising them explicitly stops
# "describe the room" from being swallowed by a detector that only knows 80 names.
_OPEN_RE = re.compile(
    r"\b(describe|explain|read|text|write|story|scene|surroundings|room|"
    r"background|details?)\b", re.I)

# What a composed sentence is allowed to name. Measured on this board 2026-10-16
# over 24 unattended real frames: every detection the detector offered scored
# 0.40-0.53, and every one of them was wrong - a nutrition-pouch on a desk became
# a "book", and a wooden stick became a "person". A bounded tier is asked about
# one thing and the accuracy matrix measures it; a composed scene answer is
# spoken as a summary of everything, so it only names what the detector is
# noticeably surer about than that.
SCENE_SPEAK_CONFIDENCE = 0.55

# An identification is only spoken as fact above this. A named target is a
# stronger prior than a composed scene sentence, but the same measurement that
# set `SCENE_SPEAK_CONFIDENCE` applies: this detector's own threshold is 0.40,
# and at 0.40-0.53 it was wrong about every one of 24 real frames. Between the
# two numbers the honest answer is "might be", never "that is".
IDENTIFY_CONFIRM_CONFIDENCE = 0.55
# The bar a pointed ask has to clear before the tier says "that is". Two measured
# numbers bracket it, both from the stored bench corpus: a desk holding nothing
# readable at all produced a centred `oven` at 0.7076 (and 0.6153, 0.6351 on its
# neighbouring frames), while every thing actually held up for the lens scored
# 0.90-0.94. 0.80 is above the false ceiling and below the true floor, and
# `vision.pointing_confirm_confidence` moves it when the bench has more held-target
# frames than the handful that set it.
IDENTIFY_POINT_CONFIDENCE = 0.80
# How near the middle a box has to be to count as the thing being pointed at - the
# middle HALF of the view, in both axes. A detector read in a corner is a fact about
# the corner, not about the object in the operator's hand.
#
# This band was a sixth of the view until the stored frames said otherwise: a person
# standing in front of the robot was detected at 0.905-0.939 with its centre at
# x=0.72-0.73 (four real camera frames, 2026-10-19), which is not a corner and is
# certainly the thing being pointed at, yet the tier refused it as "at the edge of my
# view". Widening it costs no truth: the false readings this gate is supposed to
# block were dead centre (the phantom `oven` sat at x=0.489), and it is the score bar
# that catches those.
POINT_CENTRE_BAND = 0.25
# A second label this far behind the leader is not competition. Without the margin
# a 0.95 bottle and a 0.62 shadow of a cup would both be "sure and centred", and
# the tier would refuse to name the thing clearly being held up.
POINT_RIVAL_MARGIN = 0.15
# What a second-eye identify look costs, measured on the board the day it shipped
# (967-1119 ms per retry against the stored corpus). The retry is only taken while
# this much of `deadline_s` is still left, so a hedged answer never turns into a
# late one: with the default 2.5 s deadline one look always fits, two fits only when
# the first was quick.
IDENTIFY_RETRY_BUDGET_S = 1.0

# Spoken word -> the name this model gives that thing. Only synonyms that differ
# from a class name need an entry; a word that already equals a class is matched
# against the vocabulary directly, so a custom model gets its own labels.
_SYNONYMS = {
    **BASIC_OBJECT_SYNONYMS,
    "mug": "cup", "glass": "wine glass", "wine": "wine glass",
    "phone": "cell phone", "mobile": "cell phone", "smartphone": "cell phone",
    "screen": "tv", "television": "tv", "monitor": "tv", "telly": "tv",
    "table": "dining table", "sofa": "couch", "fridge": "refrigerator",
    "freezer": "refrigerator", "bike": "bicycle", "motorbike": "motorcycle",
    "plane": "airplane", "aeroplane": "airplane", "jet": "airplane",
    "ship": "boat", "plant": "potted plant", "flower": "potted plant",
    "teddy": "teddy bear", "ball": "sports ball", "dryer": "hair drier",
    "hydrant": "fire hydrant", "bag": "handbag", "purse": "handbag",
    "rucksack": "backpack", "burger": "sandwich", "doughnut": "donut",
    "kitten": "cat", "puppy": "dog", "watch": "clock", "computer": "laptop",
    "notebook": "book",
}

# Words that appear in a demonstrative question without naming a thing. Without
# this filter "what is this called" would be answered as though `called` were an
# object the detector failed to recognise.
_NOT_AN_OBJECT = frozenset({
    "a", "an", "the", "this", "that", "these", "those", "it", "is", "are", "was",
    "were", "one", "thing", "things", "object", "objects", "item", "items",
    "kind", "type", "sort", "of", "my", "your", "his", "her", "our", "me", "you",
    "there", "here", "really", "just", "what", "which", "for", "right", "now",
    "please", "called", "call", "name", "mean", "looks", "look", "like", "to",
    "in", "on", "front", "robot", "holding", "up", "showing", "see", "think",
})
# Extra words a position question says without saying what it is about. Kept apart
# from `_NOT_AN_OBJECT` because "name" is filler in "what is this called" and a
# real class in "where is the name tag" only the second filter is safe to widen.
_NOT_A_PLACE_WORD = frozenset({
    "where", "where's", "whats", "what's", "side", "sides", "view", "views",
    "place", "spot", "corner", "corners", "middle", "centre", "center", "area",
    "put", "puts", "putted", "kept", "placed", "went", "gone", "hidden", "hid",
    "can", "could", "would", "should", "did", "does", "you're", "yours",
})


def _class_for_word(word: str, vocabulary: frozenset[str]) -> str | None:
    """The class name this detector would emit for a spoken word, or None."""
    alias = _SYNONYMS.get(word)
    if alias is not None and alias in vocabulary:
        return alias
    resolved_basic = resolve_basic_object(word)
    if resolved_basic is not None and resolved_basic in vocabulary:
        return resolved_basic
    if alias is not None:
        return alias if alias in vocabulary else None
    if word in vocabulary:
        return word
    # "bottles" is asked about a "bottle". Only the plain plural is tried, so a
    # word like "grass" is never quietly renamed to "gras" and matched.
    singular = word[:-1] if word.endswith("s") and len(word) > 3 else ""
    if singular:
        resolved = _class_for_word(singular, vocabulary)
        if resolved:
            return resolved
        # "buses" and "glasses" add -es to a stem the plain -s rule leaves short.
        # Tried only after that rule, so the common plural stays the common path.
        if word.endswith("es") and len(word) > 4:
            return _class_for_word(word[:-2], vocabulary)
    return None


def _asked_classes(question: str, vocabulary) -> list[tuple[str, str | None]]:
    """(word, class name or None) for the objects an identification asks about.

    The head noun of a spoken demonstrative is the last word of the phrase, so
    "is this a water bottle" resolves through `bottle` and does not report
    `water` as an unknown class. A `None` class is not a failure of the parser:
    it is a fact about the deployed model - a label it can never produce.
    """
    names = frozenset(str(name).lower() for name in vocabulary)
    match = _ASKED_RE.search(str(question or "").lower())
    phrase = ""
    if match:
        phrase = (match.group("asked") if match.group("asked") is not None
                  else match.group("asked_see") or "").strip()
    if phrase:
        phrase_clean = re.sub(r"^(a|an|the)\s+", "", phrase).strip()
        resolved_phrase = _class_for_word(phrase_clean, names)
        if resolved_phrase:
            return [(phrase_clean, resolved_phrase)]

    words = [word for word in re.findall(r"[a-z']+", phrase)
             if word not in _NOT_AN_OBJECT] if phrase else []
    found: list[tuple[str, str | None]] = []
    for index, word in enumerate(words):
        resolved = _class_for_word(word, names)
        if resolved is None and index != len(words) - 1:
            continue
        if (word, resolved) not in found:
            found.append((word, resolved))
    return found


def _asked_nouns(question: str) -> list[str]:
    """The things a question names, in the order spoken.

    A position question has no fixed shape ("where is the bottle", "where did you
    put the remote"), so this takes every content word that is not a stopword and
    lets the vocabulary decide which of them the detector could ever produce.
    """
    words = re.findall(r"[a-z']+", str(question or "").lower())
    seen: list[str] = []
    for word in words:
        if word in _NOT_AN_OBJECT or word in _NOT_A_PLACE_WORD or len(word) < 3:
            continue
        if word not in seen:
            seen.append(word)
    return seen


def _asked_targets(question: str) -> list[str]:
    """The things a seek is after, with the seeking words themselves removed.

    A seek has no fixed shape either ("find the bottle", "can you locate my cup"),
    so this starts from every content word and drops the verbs of looking: leaving
    `search` in would have the refusal blame the detector for a word the operator
    only used to ask.
    """
    return [word for word in _asked_nouns(question) if word not in _NOT_A_SEEK_WORD]


# Words a tally question says without naming what to tally. `_asked_nouns` already
# drops the grammar; these are the count grammar - "how", "many" and "count" are
# three letters or more and would otherwise be read as classes.
_NOT_A_COUNT_WORD = frozenset({
    "how", "many", "much", "count", "counts", "counting", "number", "numbers",
    "total", "totals", "tell", "see", "can", "could", "would", "do", "does",
    "did", "there", "they", "them", "have", "has", "got",
})
# A tally names one thing and, very often, where it sits: "how many cups on the
# table". Everything after the place word says where to look, not what to count,
# so it is cut off - otherwise "how many glasses are on the table" counts the
# table too, and a perfectly good detection turns into a wrong sentence.
_COUNT_PLACE_WORD = frozenset({
    "on", "in", "at", "under", "behind", "near", "beside", "inside", "outside",
    "above", "below", "by",
})


def _asked_count_targets(question: str) -> list[str]:
    """The things a tally question asks to count, in the order spoken."""
    words = re.findall(r"[a-z']+", str(question or "").lower())
    cut = next((index for index, word in enumerate(words)
                if word in _COUNT_PLACE_WORD), len(words))
    targets: list[str] = []
    for word in words[:cut]:
        if word in _NOT_AN_OBJECT or word in _NOT_A_PLACE_WORD or len(word) < 3:
            continue
        if word in _NOT_A_COUNT_WORD or word in targets:
            continue
        targets.append(word)
    return targets


_NUMBER_WORDS = (
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight",
    "nine", "ten", "eleven", "twelve",
)
_PLURAL_IRREGULAR = {
    "person": "people",
    "sheep": "sheep",
    "fish": "fish",
}


def _spoken_number(count: int) -> str:
    """`two` rather than `2`, because this text is read out loud.

    Beyond twelve the numeral is clearer than a long word, and a detector that
    counted thirteen cups has earned the right to say the digits.
    """
    if 0 <= count < len(_NUMBER_WORDS):
        return _NUMBER_WORDS[count]
    return str(count)


def _plural(name: str) -> str:
    """The plural of a class label, including its last word in a compound.

    COCO labels are not all simple nouns - "wine glass", "sports ball", "teddy
    bear" - and "two wine glass" is the kind of sentence that makes a correct
    count sound wrong.
    """
    head, _, last = str(name).rpartition(" ")
    lowered = last.lower()
    if lowered in _PLURAL_IRREGULAR:
        word = _PLURAL_IRREGULAR[lowered]
    elif lowered.endswith(("glasses", "sunglasses", "scissors", "jeans", "pants",
                           "shorts", "trousers", "pliers", "chopsticks")):
        word = last
    elif lowered.endswith(("s", "x", "z", "ch", "sh")):
        word = last + "es"
    elif len(lowered) > 1 and lowered.endswith("y") and lowered[-2] not in "aeiou":
        word = last[:-1] + "ies"
    else:
        word = last + "s"
    return f"{head} {word}" if head else word


def _counted_phrase(name: str, count: int) -> str:
    """`a cup` for one, `two cups` for more - the shape a tally is spoken in."""
    if count == 1:
        return _a(name)
    return f"{_spoken_number(count)} {_plural(name)}"


def _position_tier(text: str) -> str | None:
    """The tier that answers a place-or-finding ask, or None when it is not one.

    Kept as one function because the same two shapes have to be recognised twice:
    once to stop the headcount tier answering "where is the person", and once in
    the main order. Seeking wins over positioning, because "find the bottle" wants
    a verdict on whether there is one in view at all before it wants a side.
    """
    if _SEEK_RE.search(text) and not _NOT_A_SEEK_TARGET_RE.search(text) \
            and _asked_targets(text):
        return SEEK
    if _WHERE_RE.search(text) and _asked_nouns(text):
        return WHERE
    return None


def resolve_tier(question: str) -> str | None:
    """Pick the tier that can answer this question, or None for the VLM.

    Order matters: a finger question is about hands even when it mentions
    "person", and a description request stays with the VLM even when it names an
    object, because "describe the room" has no fast answer to give. Identification
    is checked after `person` (which already answers "is that a person?") and
    before `objects`, because a pointed question deserves a yes or no rather than
    a list of everything in view. A place-or-finding ask is checked after
    identification, because "where is the box in front of you" is answerable about
    a class this detector cannot produce, and the vocabulary refusal is the true
    answer to that - except when the ask is about a person, which the headcount
    tier used to swallow.
    """
    text = str(question or "")
    if not text.strip():
        return None
    if _FINGERS_RE.search(text):
        return FINGERS
    if _COLOUR_RE.search(text):
        return COLOUR
    if _OPEN_RE.search(text):
        return None
    # Measured on the Pi 2026-10-19 against six real frames: "where is the person?"
    # and "find the person" both reached the headcount tier and were answered "I see
    # one person." A headcount is not a place, and a seek order needs the alignment
    # the goal read carries, so an ask that names a thing and wants its position or
    # its finding is answered by those tiers even when the thing is a person.
    if _PERSON_RE.search(text):
        asked_place = _position_tier(text)
        if asked_place is not None:
            return asked_place
        return PERSON
    if _IDENTIFY_RE.search(text):
        return IDENTIFY
    # Both of these are tested before the object list, because a sentence naming a
    # bottle is not automatically a request for every name in view. Measured on the
    # routing table 2026-10-19: with `objects` first, "where is the bottle?" and
    # "find the cup" both resolved to the list tier, so an acceptance question that
    # asks for one thing's place got a sentence about everything instead.
    asked_place = _position_tier(text)
    if asked_place is not None:
        return asked_place
    # A tally is not a list: "how many cups" must count cups, not recite every
    # class in view. The raw object words cover "how many objects", whose only
    # target is the word "objects" itself, which the noun filter deliberately
    # throws away.
    if _COUNT_RE.search(text) and (_asked_count_targets(text)
                                   or _OBJECT_RE.search(text)):
        return COUNT
    if _OBJECT_RE.search(text) or _IN_FRONT_RE.search(text):
        return OBJECTS
    return None


# Which eye answers a tier whose question does not name one.
#
# The operator's camera split, stated 2026-11-23: "lower ground camera should
# see hand, upper USB camera just for human face recognize". The USB GEMBIRD is
# the face eye: fixed focus, narrow, and the only eye that sees the operator
# standing in front of the robot, which is what a greeting, a person count and a
# face-to-face conversation need. The CSI ov5647 is the lower, ground eye and
# covers the bench and a hand held over it, so every question about a thing -
# fingers, colour, an object, what this is - is answered from it.
# `bench/vision_cases.json` was repointed to match: 43 of its 49 cases are shot
# at the CSI eye.
#
# Measured live 2026-11-23 22:30: "how much fingers" answered "I cannot see a
# hand" from the ground eye while the hand was up by the face, outside that
# eye's view. The hand has to be over the bench where this eye sees it.
#
# `person` is deliberately absent: it falls through to the USB eye, the only one
# with a face in it.
TIER_ROLE: dict[str, str] = {
    FINGERS: "ground",
    COLOUR: "ground",
    IDENTIFY: "ground",
    OBJECTS: "ground",
    COUNT: "ground",
    WHERE: "ground",
    SEEK: "ground",
    SCENE: "ground",
}


def role_hint(question: str, tier: str | None = None, *,
              awareness_role: str | None = None) -> str:
    """Which camera should answer this question.

    A place named out loud wins, because the operator is asking about a specific
    eye. Otherwise the tier decides: it knows what it is looking for, and "what
    is this" is a question about the bench whether or not anyone says so.

    `awareness_role` is the eye `vision.awareness_camera` puts the object family on,
    and the running service always passes it: without it this function answers with
    the pre-awareness default, which is how the acceptance matrix ended up shooting
    object cases at one eye while the robot answered them from the other.

    `person` is not in that set, on purpose. It is a question about who is standing
    there, and the USB GEMBIRD is the only eye with a face in it - the same reason
    the face greeter reads it directly. Moving the object family must not silently
    move the operator.
    """
    text = str(question or "")
    if _GROUND_RE.search(text):
        return "ground"
    if awareness_role is not None and tier in (OBJECTS, IDENTIFY, WHERE, SEEK,
                                               SCENE, COUNT):
        return str(awareness_role)
    return TIER_ROLE.get(str(tier or ""), "human")


@dataclass
class TierAnswer:
    """What a fast tier concluded, with the evidence a caller needs to be honest."""

    tier: str
    text: str
    confident: bool
    available: bool = True
    elapsed_ms: int = 0
    role: str = ""
    simulated: bool = False
    detail: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "tier": self.tier,
            "answer": self.text,
            "confident": self.confident,
            "available": self.available,
            "elapsed_ms": self.elapsed_ms,
            "camera": self.role,
            "role": self.role,
            "simulated": self.simulated,
            "detail": self.detail,
        }
        # The reason a tier could not answer is the first thing a router or a
        # log line needs, so it is not buried inside `detail` alone.
        if self.detail.get("reason"):
            out["reason"] = self.detail["reason"]
        return out


def _centred(centre: tuple[float, float]) -> bool:
    """Is this box in the middle half of the view?

    The shape a pointed ask needs: "what is this" means the thing in front of the
    lens, and a detection parked at the frame edge is evidence about somewhere else.
    """
    return (abs(float(centre[0]) - 0.5) <= POINT_CENTRE_BAND
            and abs(float(centre[1]) - 0.5) <= POINT_CENTRE_BAND)


def _a(name: str) -> str:
    """`a` or `an`, decided by the first letter of the class name as spoken.

    Measured on the Pi 2026-10-16, live on a real frame: the tier said "That looks
    like a oven." A robot that mis-names its own article sounds broken even when
    the object is right, and several COCO classes start with a vowel sound
    (orange, umbrella, airplane, oven, ice cream).
    """
    return f"an {name}" if str(name)[:1].lower() in "aeiou" else f"a {name}"


def _list_sentence(names: list[str]) -> str:
    """`a person, a bottle and a chair` - the shape a spoken list takes.

    Three names is the most a listener holds. Anything longer is reported as a
    count of how many more there are, which is true, rather than read out and
    truncated by the speaker.
    """
    named = [_a(str(name)) for name in names]
    if not named:
        return "nothing I recognise"
    if len(named) == 1:
        return named[0]
    return ", ".join(named[:-1]) + " and " + named[-1]


def _join_phrases(parts: list[str]) -> str:
    """Join already-spoken phrases: `two cups and a bottle`."""
    if len(parts) <= 1:
        return "".join(parts)
    if len(parts) == 2:
        return f"{parts[0]} and {parts[1]}"
    return ", ".join(parts[:-1]) + f" and {parts[-1]}"


def _place_phrase(item) -> str:
    """Where an awareness item sits, in the words an operator expects.

    "on the right side of my view" is the phrasing the acceptance questions were
    written against; the vertical clause is only said when the thing is actually
    near an edge, because "in the middle" twice in one sentence is noise.
    """
    side = {"left": "on the left side of my view",
            "centre": "in the centre of my view",
            "right": "on the right side of my view"}.get(
        str(item.side), "in the centre of my view")
    vertical = {"top": ", near the top",
                "bottom": ", near the bottom"}.get(str(item.height))
    if str(item.side) == "centre" and not vertical:
        return "in the middle of my view"
    return side + (vertical or "")


class FastVision:
    """Runs the bounded tiers against whatever the shared stream last captured.

    `grab(hint)` must return `(pixel array, role label, simulated)` for the eye
    the question needs, and must raise `LookupError` when there is nothing real
    to look at - the same contract `RuntimeVisionAnalyzer._grab` already has.
    It reads the stream cache, so calling it repeatedly in a smoothing loop is
    cheap and picks up newly captured frames instead of forcing captures.
    """

    # The detector is expensive to build (0.2 s) and cheap to keep (~50 MB), so
    # it is loaded once and reused for every question, never reloaded per ask.
    _DETECTOR_UNAVAILABLE = "the object detector is not configured on this build"

    def __init__(
        self,
        grab: Callable[[str | None], tuple[Any, str, bool]],
        *,
        config: Any = None,
        detector_factory: Callable[[], Any] | None = None,
        deadline_s: float = 2.5,
        wide_vocabulary: bool | None = None,
    ) -> None:
        self._grab = grab
        self._config = config
        self._detector_factory = detector_factory
        self._deadline_s = float(deadline_s)
        if wide_vocabulary is not None:
            self._wide_vocabulary = bool(wide_vocabulary)
        elif config is not None:
            self._wide_vocabulary = bool(getattr(config, "wide_vocabulary", True))
        else:
            self._wide_vocabulary = False
        self._detector: Any = None
        self._detector_tried = False
        self._detector_error = ""
        self._detector_warmed = False
        self._counter: Any = None
        self._counters: dict[str, Any] = {}
        self._stream: Any = None
        # Which silhouette owns the finger tier; see `VisionConfig`.
        self._motion_fingers = (
            str(getattr(config, "fingers_segmentation", "motion")) == "motion"
        )
        # One awareness layer over the one reused detector session, so two
        # questions in the same breath cost one inference. See `_awareness_instance`
        # for why inference is never on the capture thread.
        self._awareness: Any = None
        self._awareness_error = ""
        self._awareness_role = str(getattr(config, "awareness_camera", "human"))
        self._speak_confidence = float(getattr(config, "awareness_speak_confidence",
                                               SCENE_SPEAK_CONFIDENCE))
        self._awareness_cache_ms = int(getattr(config, "awareness_cache_ms", 1000))
        self._awareness_max_items = int(getattr(config, "awareness_max_items", 12))
        # What "what is this?" has to be sure of before it drops the hedge. Read
        # from config rather than hard-coded, because the bar was set from four
        # held frames and the bench is going to move it.
        self._point_confidence = float(getattr(config, "pointing_confirm_confidence",
                                               IDENTIFY_POINT_CONFIDENCE))
        # Objects he SHOWED the robot and named (`vision.learned_objects`). Off in
        # config by default, because an appearance matcher is only safe to speak
        # once it has been silenced on the bench - see `app.perception.vision.learned`.
        self._learned: Any = None
        self._learned_tried = False

    # -- tools ---------------------------------------------------------------

    def _hint_for(self, question: str, tier: str | None) -> str:
        """Which eye answers this question, with the awareness camera applied.

        A place named out loud still wins: "what is on the ground" is a question
        about the driving camera whatever the config says. Otherwise the object
        tiers follow `awareness_camera`, which is how the human-facing USB eye can
        be given object awareness without moving the finger or colour tier off the
        CSI eye.

        This is one line because the rule has to be the same one the acceptance
        matrix checks against; two copies of it drifted once already, and the
        measurement that looked like a recognition failure was an eye mismatch.
        """
        return role_hint(question, tier, awareness_role=self._awareness_role)

    def _awareness_instance(self):
        """The structured scene layer, or None when there is nothing to build it on.

        Deliberately driven by questions, never by the capture loop. Measured on
        this board: one 640px inference is ~767 ms and the shared stream cadence is
        0.5 s, so an observer that detected every frame would make capture the
        slowest thing on the Pi and add steady heat for answers nobody asked for.
        The cache window is what keeps repeat questions cheap instead.
        """
        detector = self._detector_instance()
        if detector is None:
            return None
        if self._awareness is None:
            from app.perception.vision.awareness import ObjectAwareness

            self._awareness = ObjectAwareness(
                detector,
                speak_confidence=self._speak_confidence,
                max_items=self._awareness_max_items,
                cache_max_age_ms=self._awareness_cache_ms,
            )
        return self._awareness

    def _scene(self, array, role: str, simulated: bool, *,
               timestamp_ms: int = 0):
        """One structured look at one frame, or None when awareness cannot run.

        None is not "an empty table": it means the object tool is unavailable or
        raised, and the caller must fall back or report that, exactly as the other
        tiers do.
        """
        awareness = self._awareness_instance()
        if awareness is None:
            return None
        try:
            return awareness.observe(array, role=role, simulated=simulated,
                                     timestamp_ms=timestamp_ms)
        except Exception as exc:  # noqa: BLE001 - a crashing tool is a fact to say
            self._awareness_error = f"{type(exc).__name__}: {exc}"
            logger.warning("object awareness failed: %s", exc, exc_info=True)
            return None

    def _failed_look(self, tier: str, snapshot, started: float,
                     role: str, simulated: bool) -> TierAnswer | None:
        """A snapshot from a crashed detector is not a snapshot of an empty room.

        Returning `available=False` is what keeps AGENTS.md §2 true here: the caller
        then reports a tool fault as a tool fault, and never as "there is nothing in
        front of me", which is a claim about the bench that was never measured.
        """
        if snapshot is None or snapshot.reason != "detector-failed":
            return None
        error = str(self.awareness_status().get("error") or "")
        return TierAnswer(tier=tier, text=snapshot.summary, confident=False,
                          available=False,
                          elapsed_ms=int((time.perf_counter() - started) * 1000),
                          role=role, simulated=simulated,
                          detail={"reason": f"the object detector failed: {error}"
                                if error else "detector-failed", "error": error})

    def awareness_status(self) -> dict[str, Any]:
        """What object awareness can currently say about the scene. Sees nothing."""
        awareness = self._awareness
        return {
            "camera": self._awareness_role,
            "speak_confidence": self._speak_confidence,
            "cache_ms": self._awareness_cache_ms,
            "error": self._awareness_error,
            "detector": self._detector_instance() is not None,
            **(awareness.status() if awareness is not None else {"built": False}),
        }

    def awareness_snapshot(self) -> dict[str, Any] | None:
        """The newest honest look, for anything that drives. Reads, never looks.

        A mission needs the same facts a spoken question gets, and it must not pay
        for them: 640px inference is ~767 ms on this board, and the patrol and
        status paths are not allowed a model's latency in the loop that answers the
        operator (AGENTS.md rule 1). So this hands back whatever the last question
        already computed, and `None` when nothing has been looked at yet - which is
        "no visual context", never "the way is clear".

        `objects` is the gated name list, repeated once per sighting the tracker
        counted, so a reader gets a count without re-deriving it from boxes.
        """
        awareness = self._awareness
        if awareness is None:
            return None
        snapshot = awareness.latest()
        if snapshot is None:
            return None
        data = snapshot.as_dict()
        data["objects"] = list(snapshot.names())
        # The same definition `read_goal` uses, so the mission and the voice cannot
        # disagree about one picture: awareness marks every cache hit `stale` because
        # no new frame was run, and a hit inside the window is still the current
        # answer. What a reader needs is "too old to act on", which is not that flag.
        data["stale"] = bool(snapshot.stale
                             and snapshot.frame_age_ms > self._awareness_cache_ms)
        data["from_cache"] = bool(snapshot.stale)
        return data

    def _counter_instance(self, role: str = "ground"):
        """The finger counter for one camera role, built once per role.

        Motion segmentation needs a memory of the scene, so the counter is not a
        per-question object any more: it holds a background model, and a question
        only clears its own votes. With `fingers_segmentation: skin` the previous
        single colour-path counter comes back, which is the documented rollback.
        """
        if not self._motion_fingers:
            from app.perception.vision.hands import FingerCounter

            if self._counter is None:
                self._counter = FingerCounter()
            return self._counter
        if role not in self._counters:
            from app.perception.vision.hands import MotionFingerCounter
            from app.perception.vision.motion import MotionSegmenter

            counter = MotionFingerCounter(MotionSegmenter())
            self._counters[role] = counter
            if self._stream is not None:
                self._watch(role, counter.segmenter)
        return self._counters[role]

    def _watch(self, role: str, segmenter) -> None:
        stream = self._stream
        if stream is None:
            return
        stream.add_observer(
            lambda array, simulated: segmenter.update(array, simulated=simulated),
            role=role,
        )

    def attach_stream(self, stream) -> bool:
        """Take the frames the finger tier must remember to answer at all.

        Returns whether the feed is live. Nothing here pays for an extra capture:
        the tier learns from frames the stream is producing anyway, which is why a
        background can still be missing when the first question arrives.
        """
        if not self._motion_fingers or stream is None:
            return False
        self._stream = stream
        for role in getattr(stream, "roles", ()):
            self._counter_instance(role)
        return True

    def finger_status(self, role: str = "ground") -> dict[str, Any]:
        """What the finger tier can currently measure. Learns nothing, captures nothing.

        "no-background" and "cannot see a hand" have to stay tellable apart, so the
        state of the memory behind the silhouette is a fact worth reporting; it is
        put in every finger answer as well.
        """
        if not self._motion_fingers:
            return {"segmentation": "skin", "backend": "row-profile",
                    "feed": False, "ready": False}
        segmenter = getattr(self._counters.get(role), "segmenter", None)
        return {
            "segmentation": "motion",
            "backend": "convexity-defects",
            "feed": self._stream is not None,
            **(segmenter.status() if segmenter is not None else {"ready": False}),
        }

    def _detector_instance(self):
        if self._detector is not None:
            return self._detector
        if self._detector_tried and self._detector_factory is None:
            return None
        self._detector_tried = True
        if self._detector_factory is not None:
            self._detector = self._detector_factory()
            return self._detector
        # Default: build it from the vision config, exactly as the runtime
        # detection pipeline does, so the fast tier and the scene loop agree.
        from app.perception.vision.detection import detector_from_config

        if self._config is None or not getattr(self._config, "onnx_model_path", ""):
            return None
        try:
            self._detector = detector_from_config(
                "onnx",
                getattr(self._config, "confidence_threshold", 0.4),
                onnx_model_path=str(self._config.onnx_model_path),
                input_size=int(getattr(self._config, "detection_input_size", 640)),
                threads=int(getattr(self._config, "detection_threads", 2)),
            )
        except Exception as exc:  # noqa: BLE001 - unavailable is a fact to report
            self._detector = None
            self._detector_error = str(exc)
        return self._detector

    def detector_ready(self) -> bool:
        return self._detector_instance() is not None

    def _detector_reason(self) -> str:
        """Why the object tier cannot answer. A load failure is not a missing
        configuration: saying "not configured" while the model sits on disk and
        fails to load sends the operator hunting for a setting that is fine."""
        return self.detector_status()["error"] or self._DETECTOR_UNAVAILABLE

    def detector_status(self) -> dict[str, Any]:
        """The detector's state as a fact for the screen. Loads nothing, ever.

        Three cases must stay distinguishable on display: no model configured, a
        model that can run, and a model that is configured but cannot. The last
        one is the easy one to miss, because an ONNX wrapper builds happily
        around a file that is not there - so the detector is asked, not assumed.
        """
        path = str(getattr(self._config, "onnx_model_path", "") or "") if self._config else ""
        configured = bool(path) or self._detector_factory is not None
        detector = self._detector
        loaded = detector is not None
        error = self._detector_error
        if loaded:
            check = getattr(detector, "load_error", None)
            if callable(check):
                reason = str(check() or "")
                if reason:
                    loaded, error = False, reason
        return {
            "configured": configured,
            "loaded": loaded,
            "warmed": self._detector_warmed,
            "error": error,
        }

    def warm_up_detector(self) -> dict[str, Any]:
        """Load and run the detector once, outside a spoken question.

        Measured on the Pi 2026-10-16: building the ONNX session takes 0.21 s but
        the FIRST inference takes 4.1-4.4 s. Paid during a question, that is the
        robot going silent for four seconds after "let me look"; paid here it is
        invisible to the operator.
        """
        if self._detector_warmed:
            return self.detector_status()
        started = time.perf_counter()
        detector = self._detector_instance()
        status = self.detector_status()
        if detector is None or not status["loaded"]:
            # Nothing to warm. Marking an unloadable model as warmed would put a
            # "detector ready" line on the screen about a model that cannot run.
            return status
        try:
            array, _role, _simulated = self._grab(None)
            list(detector.detect(array))
        except Exception:  # noqa: BLE001 - an unloaded frame is not a failed warm-up
            logger.debug("detector warm-up had no frame to run on", exc_info=True)
        self._detector_warmed = True
        status = self.detector_status()
        status["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
        return status

    # -- tiers ---------------------------------------------------------------

    def answer(self, question: str, *, tier: str | None = None) -> TierAnswer | None:
        """Answer `question` with a fast tier, or None when the VLM is needed."""
        chosen = resolve_tier(question) if tier is None else tier
        if chosen is None:
            return None
        started = time.perf_counter()
        hint = self._hint_for(question, chosen)
        try:
            array, role, simulated = self._grab(hint)
        except LookupError as exc:
            return TierAnswer(tier=chosen, text="", confident=False, available=False,
                              elapsed_ms=int((time.perf_counter() - started) * 1000),
                              detail={"reason": str(exc)})
        if chosen == FINGERS:
            result = self._answer_fingers(array, role, simulated, started, hint=hint)
        elif chosen == COLOUR:
            result = self._answer_colour(array, role, simulated, started)
        elif chosen == IDENTIFY:
            result = self._answer_identify(array, role, simulated, started, question)
            result = self._identify_other_eye(result, question, started, role)
        elif chosen == WHERE:
            result = self._answer_where(array, role, simulated, started, question)
        elif chosen == SEEK:
            result = self._answer_seek(array, role, simulated, started, question)
        elif chosen == COUNT:
            result = self._answer_count(array, role, simulated, started, question)
        else:
            result = self._answer_objects(array, role, simulated, started, chosen)
        return result

    def _identify_other_eye(self, result: TierAnswer, question: str, started: float,
                            role: str) -> TierAnswer:
        """Read the other camera when this one could not say it with confidence.

        Measured on this bench: the USB GEMBIRD is so narrow it cuts a held hand at
        the frame edge, and the CSI ov5647 covers the whole table. Nobody showing the
        robot an object knows which of the two is pointed at it, so a pointed ask the
        first eye only hedged is read once more from the other eye - which is also
        the case that most needs it, because "at the edge of my view" is a fact about
        this lens, not about the object. A look that already cleared the bar is never
        paid for twice, and neither is a word the model has no class for, because no
        camera can supply that.
        """
        if not result.available or result.confident:
            return result
        if result.detail.get("reason") == "label-not-in-vocabulary":
            return result
        elapsed = time.perf_counter() - started
        remaining = self._deadline_s - elapsed
        if remaining < IDENTIFY_RETRY_BUDGET_S or remaining < elapsed:
            # No budget for a second inference. The first hedge stays, and says it
            # stayed on purpose so a bench read can tell this from a missing camera.
            # The second condition is the one the board taught: a look costs roughly
            # what the first look cost, so a 1.9 s first look under load leaves 0.6 s
            # for a retry that will need 2 s - and the answer arrives at 3.9 s, past
            # the tier's own promise. Skipping is the honest half of that deal.
            result.detail["second_eye"] = "skipped-no-budget"
            return result
        other = "ground" if role == "human" else "human"
        try:
            array, role2, simulated2 = self._grab(other)
        except LookupError:
            return result
        retry = self._answer_identify(array, role2, simulated2, started, question,
                                      direct=True)
        first_score = float(result.detail.get("score") or 0.0)
        if not retry.available or (not retry.detail.get("label")
                                   and first_score > 0.0):
            # The other eye had no reading of its own to add. Say what the first one
            # said, once, with both eyes recorded in the detail so a bench read can
            # tell "looked twice and still nothing" from "looked once".
            result.detail["looked_with"] = [role, other]
            result.detail["both_eyes_empty"] = True
            return result
        if not retry.confident and float(retry.detail.get("score") or 0.0) <= first_score:
            # Both eyes hedged and the first hedged harder or equal: keep the first
            # sentence rather than trade it for a weaker reading of another frame.
            result.detail["looked_with"] = [role, other]
            return result
        retry.detail["looked_with"] = [role, other]
        retry.detail["first_eye"] = {"role": role, "reason": result.detail.get("reason"),
                                     "score": first_score or None}
        retry.elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.info("identify answered from the %s eye after the %s eye said %s",
                    role2, role, result.detail.get("reason") or "nothing")
        return retry

    def _answer_fingers(self, array, role: str, simulated: bool,
                        started: float, *, hint: str = "ground") -> TierAnswer:
        from app.perception.vision.hands import HandRead

        counter = self._counter_instance(role)
        counter.reset()
        counter.observe(array)
        read: HandRead = counter.reading()
        polls = 1
        # One frame is not evidence: the counter wants several independent
        # observations, and the shared stream supplies a new one every
        # cadence_s. Stop as soon as the reading is stable, so a steady hand
        # costs one poll and an ambiguous one costs the deadline, not more.
        deadline = started + self._deadline_s
        while not read.confident and time.perf_counter() < deadline:
            try:
                array, role, simulated = self._grab(hint)
            except LookupError:
                break
            counter.observe(array)
            read = counter.reading()
            polls += 1
            time.sleep(0.05)
        answer = TierAnswer(
            tier=FINGERS,
            text=read.spoken(),
            confident=read.confident,
            available=True,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
            role=role,
            simulated=simulated,
            detail={"fingers": read.fingers, "reason": read.reason,
                    "confidence": round(read.confidence, 3), "polls": polls,
                    # So a refusal can be told apart from a missing hand afterwards:
                    # "no background" is a memory that is not built yet.
                    "vision": self.finger_status(role)},
        )
        self._save_finger_evidence(role, array, answer, simulated)
        return answer

    def _save_finger_evidence(self, role: str, array, answer: TierAnswer,
                              simulated: bool) -> None:
        """Keep the frame and numbers a finger answer was made from.

        A spoken "I cannot see a hand" is only checkable against the pixels that
        produced it: measured 2026-11-23, three rounds of bench guesswork about a
        background that had learned a hand could not say what the eye had actually
        seen. One PNG plus one JSON, overwritten every ask, in /tmp (RAM here).
        Evidence must never break an answer, so every failure is dropped.
        """
        if array is None or getattr(array, "size", 0) == 0:
            return
        try:
            import json
            import tempfile
            from pathlib import Path

            from app.perception.vision.camera import write_png

            base = Path(tempfile.gettempdir()) / f"finger_{role}"
            write_png(base.with_suffix(".png"), array)
            base.with_suffix(".txt").write_text(
                json.dumps({"simulated": simulated, "role": role,
                            "frame": list(array.shape),
                            "detail": answer.detail},
                           indent=2, default=str),
                encoding="utf-8")
        except Exception:  # noqa: BLE001 - an evidence write is never the answer
            logger.debug("finger evidence could not be written", exc_info=True)

    def _answer_colour(self, array, role: str, simulated: bool,
                       started: float) -> TierAnswer:
        from app.perception.vision.colour import dominant_colour

        read = dominant_colour(array, simulated=simulated)
        return TierAnswer(
            tier=COLOUR,
            text=read.spoken(),
            confident=read.confident,
            available=True,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
            role=role,
            simulated=simulated,
            detail={"colour": read.name, "fraction": round(read.fraction, 3),
                    "saturation": round(read.saturation, 3),
                    "samples": read.samples},
        )

    def _answer_objects(self, array, role: str, simulated: bool, started: float,
                        chosen: str) -> TierAnswer:
        """What is in view and how many of them, from one structured look.

        Counts come from the awareness snapshot, which counts distinct tracks, so
        one person stepping out of frame and back is not two people. Only
        detections above the speak bar are named; everything the detector returned
        still travels in `detail`, because an answer that hides what it threw away
        cannot be audited afterwards.
        """
        detector = self._detector_instance()
        if detector is None:
            return TierAnswer(tier=chosen, text="", confident=False, available=False,
                              elapsed_ms=int((time.perf_counter() - started) * 1000),
                              detail={"reason": self._detector_reason()})
        snapshot = self._scene(array, role, simulated)
        elapsed = int((time.perf_counter() - started) * 1000)
        if snapshot is None:
            return TierAnswer(tier=chosen, text="", confident=False, available=False,
                              elapsed_ms=elapsed, role=role, simulated=simulated,
                              detail={"reason": self._awareness_error
                                      or "object awareness did not run"})
        failed = self._failed_look(chosen, snapshot, started, role, simulated)
        if failed is not None:
            return failed
        scene = snapshot.as_dict()
        # `label`/`score` keep the shape the screen and the acceptance matrix
        # already read; `side`, `height` and `track_id` are what awareness adds.
        objects = [{"label": item.name, "score": round(item.confidence, 3),
                    "box": [round(value, 4) for value in item.box],
                    "side": item.side, "height": item.height,
                    "track_id": item.track_id}
                   for item in snapshot.items[:8]]
        if chosen == PERSON:
            count = int(snapshot.counts.get("person", 0))
            seen = [round(item.confidence, 3) for item in snapshot.items
                    if item.name == "person"]
            if not count and seen:
                # A person the detector is not sure about is not a refusal to see
                # one, and "I cannot see a person" would be the wrong kind of
                # honest when something scored 0.46.
                text, confident = "That might be a person, but I am not sure.", False
            elif not count:
                text, confident = "I cannot see a person in that.", True
            elif count == 1:
                text, confident = "I see one person.", True
            else:
                text, confident = f"I see {count} people.", True
            return TierAnswer(tier=PERSON, text=text, confident=confident,
                              elapsed_ms=elapsed, role=role, simulated=simulated,
                              detail={"people": count, "scores": seen,
                                      "scene": scene})
        names = snapshot.names()
        if not names:
            if snapshot.reason == "low-confidence":
                return TierAnswer(
                    tier=OBJECTS,
                    text=("I can see shapes I might be able to name, but none of "
                          "them is confident enough to say out loud."),
                    confident=False, elapsed_ms=elapsed, role=role,
                    simulated=simulated, detail={"objects": objects,
                                                 "scene": scene},
                )
            return TierAnswer(
                tier=OBJECTS,
                text="I cannot make out anything I recognise in that.",
                confident=True, elapsed_ms=elapsed, role=role, simulated=simulated,
                detail={"objects": [], "scene": scene},
            )
        extra = (f", and {len(names) - 3} more I can name"
                 if len(names) > 3 else "")
        return TierAnswer(
            tier=OBJECTS,
            text=f"I can see {_list_sentence(names[:3])}{extra}.",
            confident=True,
            elapsed_ms=elapsed,
            role=role,
            simulated=simulated,
            detail={"objects": objects, "counts": dict(snapshot.counts),
                    "summary": snapshot.summary, "scene": scene},
        )

    def _answer_count(self, array, role: str, simulated: bool, started: float,
                      question: str) -> TierAnswer:
        """Answer "how many cups?" from the same structured look as the list tier.

        A count is the one visual answer an operator can check at a glance, so it
        gets the strictest honesty rule in this module: a class the model cannot
        produce returns `available=False` with `label-not-in-vocabulary` instead
        of a zero, because "none" is a claim about the bench and an untrained
        label is a fact about the model. The caller falls back rather than speak
        either as the other.
        """
        detector = self._detector_instance()
        if detector is None:
            return TierAnswer(tier=COUNT, text="", confident=False, available=False,
                              elapsed_ms=int((time.perf_counter() - started) * 1000),
                              detail={"reason": self._detector_reason()})
        vocabulary = frozenset(str(name).lower()
                               for name in self._class_vocabulary(detector))
        asked = _asked_count_targets(question)
        wanted: list[str] = []
        for word in asked:
            resolved = _class_for_word(word, vocabulary)
            if resolved and resolved not in wanted:
                wanted.append(resolved)
        if asked and not wanted:
            quoted = ", ".join(f'"{word}"' for word in asked[:2])
            verb = "is" if len(asked[:2]) == 1 else "are"
            return TierAnswer(
                tier=COUNT, text="", confident=False, available=False,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                role=role, simulated=simulated,
                detail={"reason": "label-not-in-vocabulary", "asked": asked[:2],
                        "vocabulary_size": len(vocabulary),
                        "note": f"{quoted} {verb} not among this model's classes"},
            )
        snapshot = self._scene(array, role, simulated)
        elapsed = int((time.perf_counter() - started) * 1000)
        if snapshot is None:
            return TierAnswer(tier=COUNT, text="", confident=False, available=False,
                              elapsed_ms=elapsed, role=role, simulated=simulated,
                              detail={"reason": self._awareness_error
                                      or "object awareness did not run"})
        failed = self._failed_look(COUNT, snapshot, started, role, simulated)
        if failed is not None:
            return failed
        counts = dict(snapshot.counts)
        scene = snapshot.as_dict()

        if not wanted:
            # "How many objects?" - the sum of every class above the speak bar.
            total = sum(counts.values())
            if total:
                parts = [_counted_phrase(name, count)
                         for name, count in list(counts.items())[:3]]
                more = (f", and {len(counts) - 3} other kinds I can name"
                        if len(counts) > 3 else "")
                text = (f"I can see {_spoken_number(total)} thing"
                        f"{'' if total == 1 else 's'} I recognise: "
                        f"{_join_phrases(parts)}{more}.")
                return TierAnswer(tier=COUNT, text=text, confident=True,
                                  elapsed_ms=elapsed, role=role,
                                  simulated=simulated,
                                  detail={"counts": counts, "total": total,
                                          "scene": scene})
            if snapshot.items:
                return TierAnswer(
                    tier=COUNT,
                    text=("I can see shapes I might be able to name, but none of "
                          "them is confident enough to count."),
                    confident=False, elapsed_ms=elapsed, role=role,
                    simulated=simulated,
                    detail={"counts": {}, "scene": scene},
                )
            return TierAnswer(tier=COUNT,
                              text="I cannot see anything I recognise to count.",
                              confident=True, elapsed_ms=elapsed, role=role,
                              simulated=simulated,
                              detail={"counts": {}, "scene": scene})

        if len(wanted) == 1:
            name = wanted[0]
            count = int(counts.get(name, 0))
            if not count:
                for proxy in get_object_proxies(name):
                    p_cnt = int(counts.get(proxy, 0))
                    if p_cnt:
                        count = p_cnt
                        break
            seen = [item for item in snapshot.items if item.name == name]
            if not seen:
                for proxy in get_object_proxies(name):
                    p_seen = [item for item in snapshot.items if item.name == proxy]
                    if p_seen:
                        seen = p_seen
                        break
            if count:
                if count == 1:
                    item = snapshot.find(name)
                    if item is None:
                        for proxy in get_object_proxies(name):
                            item = snapshot.find(proxy)
                            if item is not None:
                                break
                    where = f" {_place_phrase(item)}" if item is not None else ""
                    text = f"I see one {name}{where}."
                else:
                    text = f"I see {_spoken_number(count)} {_plural(name)}."
                confident = True
            elif seen:
                text = (f"I might see {_a(name)}, but I am not sure enough to "
                        "count it.")
                confident = False
            else:
                text = f"I do not see any {_plural(name)} in that."
                confident = True
            return TierAnswer(tier=COUNT, text=text, confident=confident,
                              elapsed_ms=elapsed, role=role, simulated=simulated,
                              detail={"counts": counts,
                                      "tally": {name: count}, "scene": scene})

        parts: list[str] = []
        hedged = False
        for name in wanted:
            count = int(counts.get(name, 0))
            if count:
                parts.append(_counted_phrase(name, count))
            elif any(item.name == name for item in snapshot.items):
                parts.append(f"maybe {_a(name)}")
                hedged = True
        if parts:
            text = f"I can see {_join_phrases(parts)}."
            confident = not hedged
        else:
            text = ("I cannot see any of these in that: "
                    + ", ".join(_plural(name) for name in wanted) + ".")
            confident = True
        return TierAnswer(tier=COUNT, text=text, confident=confident,
                          elapsed_ms=elapsed, role=role, simulated=simulated,
                          detail={"counts": counts,
                                  "tally": {name: int(counts.get(name, 0))
                                            for name in wanted},
                                  "scene": scene})

    def _answer_where(self, array, role: str, simulated: bool, started: float,
                      question: str) -> TierAnswer:
        """Answer "where is the bottle?" out of the structured scene.

        Four outcomes, and each says which: the thing was found and placed; it is
        in view but under the speak bar, so the position comes out as a maybe; it
        was not seen at all; or the word names something this detector can never
        produce, which is knowledge about the model rather than about this frame.
        The last one matters most here - "where is the box" has no true positional
        answer from a model with no `box` class, however well the box is lit.
        """
        detector = self._detector_instance()
        if detector is None:
            return TierAnswer(tier=WHERE, text="", confident=False, available=False,
                              elapsed_ms=int((time.perf_counter() - started) * 1000),
                              detail={"reason": self._detector_reason()})
        vocabulary = self._class_vocabulary(detector)
        names = frozenset(str(name).lower() for name in vocabulary)
        asked = _asked_nouns(question)
        known = [(_class_for_word(word, names), word) for word in asked]
        wanted = [cls for cls, _word in known if cls]
        elapsed = int((time.perf_counter() - started) * 1000)
        if asked and not wanted:
            quoted = ", ".join(f'"{word}"' for word in asked[:2])
            verb = "is" if len(asked[:2]) == 1 else "are"
            return TierAnswer(
                tier=WHERE,
                text=(f"My object detector knows {len(vocabulary)} kinds of thing, and "
                      f"{quoted} {verb} not among them, so I cannot tell you where one "
                      f"would be."),
                confident=True, elapsed_ms=elapsed, role=role, simulated=simulated,
                detail={"reason": "label-not-in-vocabulary", "asked": asked[:2],
                        "vocabulary_size": len(vocabulary)},
            )
        snapshot = self._scene(array, role, simulated)
        if snapshot is None:
            return TierAnswer(tier=WHERE, text="", confident=False, available=False,
                              elapsed_ms=elapsed, role=role, simulated=simulated,
                              detail={"reason": self._awareness_error
                                      or "object awareness did not run"})
        failed = self._failed_look(WHERE, snapshot, started, role, simulated)
        if failed is not None:
            return failed
        scene = snapshot.as_dict()
        for cls in wanted:
            item = snapshot.find(cls)
            if item is None:
                for proxy in get_object_proxies(cls):
                    item = snapshot.find(proxy)
                    if item is not None:
                        break
            if item is None:
                continue
            where = _place_phrase(item)
            sure = float(item.confidence) >= self._speak_confidence
            text = (f"The {cls} is {where}." if sure
                    else f"There is something that might be {_a(cls)} {where}, "
                         f"but I am not sure.")
            return TierAnswer(tier=WHERE, text=text, confident=sure,
                              elapsed_ms=elapsed, role=role, simulated=simulated,
                              detail={"label": cls, "score": round(item.confidence, 3),
                                      "side": item.side, "height": item.height,
                                      "box": [round(value, 4) for value in item.box],
                                      "track_id": item.track_id, "scene": scene})
        named = sorted({item.name for item in snapshot.items
                        if item.confidence >= self._speak_confidence})
        redirect = (f" The clearest thing I can name in that is {named[0]}."
                    if named else "")
        return TierAnswer(
            tier=WHERE,
            text=(f"I cannot see {_a(wanted[0])} in that, and my detector misses "
                  f"things.{redirect}"),
            confident=False, elapsed_ms=elapsed, role=role, simulated=simulated,
            detail={"reason": snapshot.reason, "asked": wanted, "scene": scene},
        )

    def _answer_seek(self, array, role: str, simulated: bool, started: float,
                     question: str) -> TierAnswer:
        """Answer "find the bottle" as a goal read rather than a position report.

        The difference from `where` is what an absence means. "Where is the bottle?"
        assumes one is in view and asks where; "find the bottle" has to say whether
        there was anything to find at all, and only some of the reasons for not
        finding one justify looking elsewhere. `goal.py` keeps that split, and this
        tier speaks it instead of inventing a flatter one.

        Nothing here promises a movement. The off-centre clause is written as what
        centring the thing *would* take, because a mode with no wheels available
        that says "turning left now" has just lied about its hardware.
        """
        from app.perception.vision.goal import ALIGN_CENTRED, ALIGN_LEFT, read_goal

        detector = self._detector_instance()
        if detector is None:
            return TierAnswer(tier=SEEK, text="", confident=False, available=False,
                              elapsed_ms=int((time.perf_counter() - started) * 1000),
                              detail={"reason": self._detector_reason()})
        vocabulary = self._class_vocabulary(detector)
        names = frozenset(str(name).lower() for name in vocabulary)
        asked = _asked_targets(question)
        known = [(_class_for_word(word, names), word) for word in asked]
        wanted = [(cls, word) for cls, word in known if cls]
        elapsed = int((time.perf_counter() - started) * 1000)
        if asked and not wanted:
            quoted = ", ".join(f'"{word}"' for word in asked[:2])
            verb = "is" if len(asked[:2]) == 1 else "are"
            return TierAnswer(
                tier=SEEK,
                text=(f"My object detector knows {len(vocabulary)} kinds of thing, and "
                      f"{quoted} {verb} not among them, so searching my view for one "
                      f"would only ever come back empty."),
                confident=True, elapsed_ms=elapsed, role=role, simulated=simulated,
                detail={"reason": "label-not-in-vocabulary", "asked": asked[:2],
                        "vocabulary_size": len(vocabulary)},
            )
        snapshot = self._scene(array, role, simulated)
        if snapshot is None:
            return TierAnswer(tier=SEEK, text="", confident=False, available=False,
                              elapsed_ms=elapsed, role=role, simulated=simulated,
                              detail={"reason": self._awareness_error
                                      or "object awareness did not run"})
        failed = self._failed_look(SEEK, snapshot, started, role, simulated)
        if failed is not None:
            return failed

        cls, word = (wanted[0] if wanted else (None, asked[0] if asked else ""))
        read = read_goal(snapshot, word, cls,
                         min_confidence=self._speak_confidence,
                         max_age_ms=self._awareness_cache_ms)
        scene = snapshot.as_dict()
        detail = {"goal": read.as_dict(), "scene": scene, "reason": read.reason,
                  "asked": cls or word}
        if read.simulated:
            # A simulated frame is not a room the robot looked at, so it can neither
            # confirm a find nor license a search for the thing.
            return TierAnswer(tier=SEEK, text=snapshot.summary, confident=False,
                              elapsed_ms=elapsed, role=role, simulated=True,
                              detail={**detail, "reason": "simulated"})
        # Before the sighting, and deliberately: "I have found a bottle" spoken from
        # a picture the robot looked at two seconds ago is the exact failure the
        # brief rules out, and the sighting is the tempting thing to answer with.
        if read.stale:
            return TierAnswer(
                tier=SEEK,
                text=(f"I will not say whether a {_a(cls or word)} is there: my last "
                      f"look is {read.frame_age_ms} ms old, which is too old to speak "
                      f"as now."),
                confident=False, elapsed_ms=elapsed, role=role, simulated=simulated,
                detail={**detail, "reason": "stale"},
            )
        if read.seen and cls is not None:
            item = snapshot.find(read.class_name)
            where = _place_phrase(item) if item is not None else "in my view"
            text = f"I have found {_a(read.class_name)} - it is {where}."
            if read.align != ALIGN_CENTRED:
                side = "left" if read.align == ALIGN_LEFT else "right"
                text += (f" To bring it in front of me I would have to turn {side},"
                         f" and I have not moved.")
            return TierAnswer(tier=SEEK, text=text, confident=True,
                              elapsed_ms=elapsed, role=role, simulated=simulated,
                              detail=detail)
        if read.reason == "low-confidence" and cls is not None:
            return TierAnswer(
                tier=SEEK,
                text=(f"I am not sure I can see {_a(cls)}. Something scored "
                      f"{read.confidence:.2f}, which is below what I call a sighting."),
                confident=False, elapsed_ms=elapsed, role=role, simulated=simulated,
                detail=detail,
            )
        named = sorted({item.name for item in snapshot.items
                        if item.confidence >= self._speak_confidence})
        redirect = (f" The clearest thing I can name in that is {named[0]}."
                    if named else "")
        sure = read.can_sweep
        target = cls or word
        return TierAnswer(
            tier=SEEK,
            text=(f"There is no {target} in what I can see, and my detector misses "
                  f"things.{redirect}" if sure else
                  f"I could not look for {target} properly, so I cannot say "
                  f"whether one is here.{redirect}"),
            confident=sure, elapsed_ms=elapsed, role=role, simulated=simulated,
            detail=detail,
        )

    def goal_read(self, text: str) -> dict[str, Any] | None:
        """The structured goal read behind a seek answer, for anything that drives.

        A mission does not want a sentence; it wants "is the thing in view, how far
        off the middle of my view, and is this picture still worth acting on". This
        hands over exactly that, from the same cached inference the voice answer
        used, so asking twice does not look twice.

        It is a reading and not a request: there is no velocity and no direction
        command in it, and `actionable` / `can_sweep` are False for a stale,
        simulated or failed look so a caller cannot turn "I did not get a look" into
        "the way is clear" (AGENTS.md: planner -> controller -> safety gate).
        None means there is no way to look at all, which is never a clearance.
        """
        answer = self.answer(text, tier=SEEK)
        if answer is None or not answer.available:
            return None
        goal = answer.detail.get("goal")
        return dict(goal) if isinstance(goal, dict) else None

    def _class_vocabulary(self, detector) -> tuple[str, ...]:
        """The labels this detector can actually emit, from itself.

        Combines detector native classes with the 1000+ deterministic basic objects taxonomy
        when wide vocabulary is enabled.
        """
        raw_names = tuple(str(name) for name in (getattr(detector, "class_names", ()) or ()))
        if not raw_names:
            from app.perception.vision.onnxdetect import COCO_CLASSES

            raw_names = COCO_CLASSES
        if not self._wide_vocabulary:
            return raw_names
        names = list(raw_names)
        for obj in BASIC_OBJECTS_VOCABULARY:
            if obj not in names:
                names.append(obj)
        return tuple(names)

    def _learned_instance(self) -> Any:
        """The enrolled-object registry, built once, or None if it is not enabled.

        A missing folder is not an error and not a capability: the tier simply has
        no names of his own to offer, and every answer stays on the detector.
        """
        if not self._learned_tried:
            self._learned_tried = True
            try:
                from app.perception.vision.learned import load_learned

                self._learned = load_learned(self._config)
            except Exception as exc:  # a broken registry must not break a look
                self._learned = None
                self._learned_error = str(exc)
        return self._learned

    def _learned_match(self, array, started: float):
        """Match the frame against what he enrolled, inside the leftover deadline.

        Returns None when the feature is off, when the budget is gone, or when
        nothing agrees. It never raises into the answer: the detector has already
        spoken by the time this runs, so a failed extra step must cost silence and
        not a wrong sentence.
        """
        registry = self._learned_instance()
        if registry is None or not getattr(registry, "ready", False):
            return None
        left = self._deadline_s - (time.perf_counter() - started)
        if left < 0.25:
            # There is no room for an ORB pass before the tier is late, and a late
            # answer is worse than an unnamed one.
            return None
        try:
            match = registry.best(array, budget_s=min(0.45, left - 0.15))
        except Exception:
            return None
        return match if match is not None and match.confident else None

    def _answer_identify(self, array, role: str, simulated: bool, started: float,
                         question: str, *, direct: bool = False) -> TierAnswer:
        """Answer "is this a X?" / "what is this?" against the model's vocabulary.

        An asked-label question has three outcomes: the label was confirmed above
        the identification bar; it was seen but only below it; or it was not seen at
        all. A fourth answer needs no inference at all - the word is one this
        detector can never produce - and that is knowledge about the model rather
        than about the frame, which is what "is this a box?" deserves, because an
        ONNX model with no `box` class will say no forever however clearly the box
        is in front of the lens.

        A pointed question ("what is this") has four of its own, and they are the
        ones that name things: the single sure detection in the middle third above
        the pointing bar is said as fact ("That is a bottle."); the same detection
        between the two bars is said as a reading ("That looks like a bottle."); two
        rivals in the middle third is reported as the ambiguity it is; and a sure
        detection only at the frame edge is hedged with the instruction that fixes it.
        Nothing here waits for a VLM, and nothing here names a class the detector did
        not report.
        """
        detector = self._detector_instance()
        if detector is None:
            return TierAnswer(tier=IDENTIFY, text="", confident=False, available=False,
                              elapsed_ms=int((time.perf_counter() - started) * 1000),
                              detail={"reason": self._detector_reason()})
        vocabulary = self._class_vocabulary(detector)
        asked = _asked_classes(question, vocabulary)
        unknown = [word for word, cls in asked if cls is None]
        if asked and len(unknown) == len(asked):
            words = [word for word, _cls in asked]
            match = self._learned_match(array, started)
            if match is not None:
                label = match.name.replace("_", " ")
                asked_words = [word for word in words if word and word in label]
                ms = int((time.perf_counter() - started) * 1000)
                detail = {"reason": "learned-name" if asked_words else "learned-other",
                          "label": label, "agreements": match.agreements,
                          "matched_keypoints": match.keypoints,
                          "bar": round(match.threshold, 3),
                          "vocabulary_size": len(vocabulary), "asked": unknown}
                text = (f"That is {_a(label)}. I know it because I was shown it, not "
                        f"because a model named it." if asked_words else
                        f"My detector has no word for {', '.join(repr(w) for w in unknown)}, "
                        f"and I was not shown anything by that name either. What is in "
                        f"front of me agrees with {_a(label)}.")
                return TierAnswer(tier=IDENTIFY, text=text,
                                  confident=bool(asked_words), available=True,
                                  elapsed_ms=ms, role=role, simulated=simulated,
                                  detail=detail)
            quoted = ", ".join(f'"{word}"' for word in unknown)
            verb = "is" if len(unknown) == 1 else "are"
            return TierAnswer(
                tier=IDENTIFY,
                text=(f"My object detector knows {len(vocabulary)} kinds of thing, and "
                      f"{quoted} {verb} not among them, so I cannot tell you whether "
                      f"that is one."),
                confident=True, available=True,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                role=role, simulated=simulated,
                detail={"reason": "label-not-in-vocabulary", "asked": unknown,
                        "vocabulary_size": len(vocabulary)},
            )
        # One look feeds the identification and the position and count tiers: the
        # awareness snapshot is the same inference, so "what is this" followed by
        # "where is the bottle" does not pay ~767 ms twice on one view. When
        # awareness cannot run the detector is still asked directly, because the
        # identification tier has worked without the awareness layer all along.
        #
        # `direct` is how the second-eye retry reads a frame the cache has never
        # seen. Awareness reuses one inference for a whole second no matter which
        # camera it came from, and a retry that quietly got the FIRST eye's snapshot
        # would name the second camera while reading the first one's pixels.
        snapshot = None if direct else self._scene(array, role, simulated)
        failed = self._failed_look(IDENTIFY, snapshot, started, role, simulated)
        if failed is not None:
            return failed
        if snapshot is None:
            raw_dets = list(detector.detect(array))
            try:
                from app.perception.vision.basic_objects import detect_simple_objects

                simple_dets = detect_simple_objects(array, simulated=simulated)
                for sd in simple_dets:
                    existing = next((d for d in raw_dets if d.class_id == sd.class_id), None)
                    if existing is not None:
                        if sd.confidence > existing.confidence:
                            existing.confidence = sd.confidence
                    else:
                        raw_dets.append(sd)
            except Exception:
                pass
            seen = [(str(detection.class_id), float(detection.confidence),
                     tuple(detection.center()))
                    for detection in raw_dets]
        else:
            seen = [(item.name, float(item.confidence), tuple(item.center))
                    for item in snapshot.items]
        elapsed = int((time.perf_counter() - started) * 1000)

        def answered(text: str, *, confident: bool, **extra) -> TierAnswer:
            detail = {"asked": [cls for _w, cls in asked if cls],
                      "candidates": [{"label": name,
                                      "score": round(score, 3)}
                                     for name, score, _centre in seen[:8]]}
            if snapshot is not None:
                detail["scene"] = snapshot.as_dict()
            detail.update(extra)
            return TierAnswer(tier=IDENTIFY, text=text, confident=confident,
                              available=True, elapsed_ms=elapsed, role=role,
                              simulated=simulated, detail=detail)

        def learned_answer(words: list[str]) -> TierAnswer | None:
            """The name HE gave, on any path where the detector has no sure answer.

            Called only where the tier would otherwise hedge or refuse, so a
            detector reading above the pointing bar is never overruled by a
            template. What it says is a different kind of claim from the detector's:
            not "slot 24 fired", but "this region agrees with the photographs he
            called `pen`".
            """
            match = self._learned_match(array, started)
            if match is None:
                return None
            label = match.name.replace("_", " ")
            known = [word for word in words if word and word in label]
            if words and not known:
                # He asked about one thing and the enrolment answers with another.
                # Speaking the other name anyway is the confident wrong label this
                # bench keeps having to relearn, so it stays a hedge.
                return answered(f"I was not shown anything called {_a(words[0])}, but "
                                f"what is there agrees with {_a(label)}, which is what "
                                f"I was shown.",
                                confident=False, reason="learned-other", label=label,
                                agreements=match.agreements,
                                bar=round(match.threshold, 3))
            return answered(f"That is {_a(label)}. I know it because I was shown it, "
                            f"not because a model named it.", confident=True,
                            reason="learned-name", label=label,
                            agreements=match.agreements,
                            matched_keypoints=match.keypoints,
                            agreement_fraction=round(
                                match.agreements / max(1, match.keypoints), 3),
                            bar=round(match.threshold, 3),
                            region=[round(value, 3) for value in match.region])

        best: dict[str, float] = {}
        for name, score, _centre in seen:
            best[name] = max(best.get(name, 0.0), score)
        sure = [entry for entry in seen if entry[1] >= IDENTIFY_CONFIRM_CONFIDENCE]
        for name in [cls for _w, cls in asked if cls]:
            score = best.get(name)
            if score is None:
                for proxy in get_object_proxies(name):
                    if proxy in best:
                        score = best[proxy]
                        break
            if score is None:
                continue
            if score >= IDENTIFY_CONFIRM_CONFIDENCE:
                return answered(f"Yes, that is {_a(name)}.", confident=True,
                                label=name, score=round(score, 3))
            return answered(f"That might be {_a(name)}, but I am not sure.",
                            confident=False, label=name, score=round(score, 3))
        named = sorted({name for name, _score, _centre in sure})
        wanted = [cls for _w, cls in asked if cls]
        if wanted:
            redirect = (f" The clearest thing I can name in that is {named[0]}."
                        if named else "")
            # Absence in one frame is not proof of absence: the detector misses
            # things, so this is a refusal to confirm, not a confident "no".
            return answered(f"I cannot see {_a(wanted[0])} in that, and my detector "
                            f"misses things.{redirect}", confident=False)
        if sure:
            # "What is this" points, it does not name, so the closest thing to the
            # centre of the view is what was meant more often than the biggest or
            # the surest one in a corner is.
            near = min(sure, key=lambda entry: (entry[2][0] - 0.5) ** 2
                       + (entry[2][1] - 0.5) ** 2)
            centred = [entry for entry in sure if _centred(entry[2])]
            if not centred:
                # The only sure thing in view is not where a point is aimed, so this
                # is a hedge with an instruction attached: the same frame read again
                # with the object in the middle is a different answer, and the
                # operator is the only one who can move it.
                return answered(
                    f"It is at the edge of my view, so I cannot be sure it is the "
                    f"thing you mean - it looks like {_a(near[0])}. Hold it in front "
                    f"of me and ask again.",
                    confident=False, label=near[0], score=round(near[1], 3),
                    reason="off-centre")
            leader = max(centred, key=lambda entry: entry[1])
            rivals = sorted({entry[0] for entry in centred
                             if entry[1] >= leader[1] - POINT_RIVAL_MARGIN})
            if len(rivals) > 1:
                # Two names this close in the same third of the view is a fact about
                # the scene, not a failure to answer: the pointing was ambiguous and
                # saying so is the true reply.
                return answered(
                    f"I see {_list_sentence(rivals[:3])} in the middle of my view, "
                    f"and I cannot tell which one you mean.",
                    confident=False, label=leader[0], score=round(leader[1], 3),
                    reason="ambiguous-pointing", rivals=rivals)
            name, score = leader[0], leader[1]
            if score >= self._point_confidence:
                # Confident, and honest about what it rests on: this is the single
                # sure thing in the middle third, read above the bar that every
                # measured false name so far fell under.
                return answered(f"That is {_a(name)}.", confident=True, label=name,
                                score=round(score, 3), reason="named",
                                bar=round(self._point_confidence, 3))
            extra = self._learned_match(array, started)
            if extra is not None:
                # The detector has a guess it is not sure of, and he has shown the
                # robot this thing before. Both are reported; neither is spoken as
                # fact, because the two claims are not the same kind of evidence and
                # deciding between them needs the silence measurement, not a rule I
                # am inventing here.
                return answered(f"That looks like {_a(name)} to my detector, and it "
                                f"also agrees with {_a(extra.name.replace('_', ' '))}, "
                                f"which is what I was shown.",
                                confident=False, label=name, score=round(score, 3),
                                reason="below-point-bar-also-shown",
                                bar=round(self._point_confidence, 3),
                                learned=extra.name,
                                agreements=extra.agreements)
            return answered(f"That looks like {_a(name)}.", confident=False,
                            label=name, score=round(score, 3), reason="below-point-bar",
                            bar=round(self._point_confidence, 3))
        offered = learned_answer([word for word, _cls in asked])
        if offered is not None:
            return offered
        if seen:
            listed = ", ".join(f"{name} at {round(score, 2)}"
                               for name, score, _centre in sorted(
                                   seen, key=lambda entry: -entry[1])[:3])
            best = max(seen, key=lambda entry: entry[1])
            return answered(f"I cannot name that with confidence. The closest I can "
                            f"get is {listed}, and I would not stake an answer on it.",
                            confident=False, reason="low-confidence",
                            label=best[0], score=round(best[1], 3))
        # The reason the eye found nothing worth naming is a different fact from the
        # sentence, and the second-eye retry needs it: `empty` on a real frame says
        # the other camera is worth reading, `simulated` says no camera is answering.
        return answered("I cannot make out anything I recognise in that.",
                        confident=False, label=None,
                        reason=str(getattr(snapshot, "reason", "") or "nothing-seen"))

    def answer_scene(self, question: str = "what do you see?") -> TierAnswer | None:
        """Say what the bounded tiers can see, in one sentence, without a model.

        This is a composition of observations, not scene understanding, and the
        sentence ends by saying so. It exists because the honest alternative on
        this board is a dead end: the vision language model costs 320-406 s and
        about 1.3 GB (measured 2026-10-16), so operators keep it switched off,
        and an open-ended "what do you see?" then gets nothing at all.

        One detector run feeds both the object names and the person count, so the
        whole answer costs a single inference.
        """
        started = time.perf_counter()
        hint = self._hint_for(question, SCENE)
        try:
            array, role, simulated = self._grab(hint)
        except LookupError as exc:
            return TierAnswer(tier=SCENE, text="", confident=False, available=False,
                              elapsed_ms=int((time.perf_counter() - started) * 1000),
                              detail={"reason": str(exc)})
        detector = self._detector_instance()
        if detector is None:
            return TierAnswer(tier=SCENE, text="", confident=False, available=False,
                              elapsed_ms=int((time.perf_counter() - started) * 1000),
                              detail={"reason": self._detector_reason()})
        # The same single look answers names, people and positions. A crashing tool
        # is not a tool that saw nothing: naming the colours it managed to skip
        # would read as a complete look, so the whole composition refuses instead.
        snapshot = self._scene(array, role, simulated)
        failed = self._failed_look(SCENE, snapshot, started, role, simulated)
        if failed is not None:
            return failed
        if snapshot is not None:
            entries = [(item.name, float(item.confidence)) for item in snapshot.items]
            counts = dict(snapshot.counts)
            scene = snapshot.as_dict()
        else:
            try:
                detections = list(detector.detect(array))
            except Exception as exc:  # noqa: BLE001 - a crashing tool is a fact to say
                return TierAnswer(
                    tier=SCENE, text="", confident=False, available=False,
                    elapsed_ms=int((time.perf_counter() - started) * 1000),
                    detail={"reason": f"the object detector failed: {exc}"})
            entries = [(str(detection.class_id), float(detection.confidence))
                       for detection in detections]
            counts = {}
            scene = None
        names: list[str] = []
        for name, score in entries:
            if score < SCENE_SPEAK_CONFIDENCE or name == "person":
                continue
            if name not in names:
                names.append(name)
        # Track-counted when awareness ran, so one person who leans in and out of
        # the frame is not reported as two; the fallback counts boxes honestly and
        # says nothing about identity.
        people = counts.get("person")
        if people is None:
            people = sum(1 for name, score in entries
                         if name == "person" and score >= SCENE_SPEAK_CONFIDENCE)
        from app.perception.vision.colour import dominant_colour

        read = dominant_colour(array, simulated=simulated)
        clauses: list[str] = []
        if names:
            clauses.append("I see " + _list_sentence(names[:3])
                           + (f", and {len(names) - 3} more I can name"
                              if len(names) > 3 else ""))
        if people:
            clauses.append("there is one person" if people == 1
                           else f"there are {people} people")
        if not clauses and read.confident:
            clauses.append(f"the view is mostly {read.name}")
        elif read.confident and read.name != "unknown":
            clauses.append(f"mostly {read.name}")
        elapsed = int((time.perf_counter() - started) * 1000)
        candidates = [{"label": name, "score": round(score, 3)}
                      for name, score in entries if score < SCENE_SPEAK_CONFIDENCE][:8]
        extra = {"scene": scene} if scene is not None else {}
        if not clauses:
            return TierAnswer(
                tier=SCENE,
                text="I cannot make out anything I am sure of in that.",
                confident=True, elapsed_ms=elapsed, role=role, simulated=simulated,
                detail={"objects": [], "people": people, "colour": read.name,
                        "below_threshold": candidates, "recognised_only": True,
                        **extra},
            )
        return TierAnswer(
            tier=SCENE,
            text=", ".join(clauses) + ". That is all I recognised.",
            confident=True, elapsed_ms=elapsed, role=role, simulated=simulated,
            detail={"objects": names[:8], "people": people, "colour": read.name,
                    "counts": counts, "below_threshold": candidates,
                    "recognised_only": True,
                    "scores": [round(score, 3) for _name, score in entries[:8]],
                    **extra},
        )


__all__ = ["COLOUR", "FINGERS", "FastVision", "IDENTIFY", "OBJECTS", "PERSON",
           "SCENE", "TIER_ROLE", "TierAnswer", "resolve_tier", "role_hint"]
