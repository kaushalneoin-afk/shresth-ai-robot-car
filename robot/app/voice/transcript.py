"""Decide whether a transcript is an utterance at all.

An offline recogniser handed seconds of room tone does not stay silent: it prints
a word. Measured on this board 2026-11-01, a capture device whose noise floor sat
above the energy gate ran the full 6.0 s window every turn and Vosk returned the
single word "the" each time - which the robot then answered out loud, every eight
seconds, 102 turns in a row.

This is the last filter between "the decoder printed something" and "the robot
speaks". It is a pure function on purpose: the noise it rejects can be tested on
a dev host with no microphone, and the same verdict applies whatever backend
produced the text.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

# Closed-class English: what a decoder emits when it heard rhythm rather than
# speech. Interrogatives are deliberately absent - "what" on its own is the start
# of a real question, and this gate must not eat one.
_STOP_WORDS = frozenset("""a an and are as at be but by for from had has have he her him his
i if in into is it its me my of on or our so than that the their them then there
these they this to too us very was we were with you your
just really quite rather maybe well
hmm ah oh eh um er mmm""".split())

# Whole transcripts this Vosk model was measured printing for non-speech, plus the
# forms a decoder falls back to when nothing matches ("thank you", "bye"). Fill
# from the `voice noise rejected:` journal lines on the bench - they name the text
# and the reason - never from a guess about how noise might come out. The 2026-11-01
# audit of 90 minutes of the live service counted 36 turns and 33 of these: "this"
# 22, "the" 10, "this this" 1, "ah" 1 (the rest were "hi" and "hello", which the
# length and stop-word rules below also catch). Bare "yes" and "no" are reached only
# through `allow`, which is how `VoiceOrchestrator.confirm_dangerous` keeps its
# one-word answers alive.
_HALLUCINATIONS = frozenset({
    "the", "a", "an", "i", "you", "it", "is", "so", "and", "but", "of", "to",
    "this", "that", "this this", "that that",
    "the the", "a a", "to to", "and and", "so so",
    "thank you", "thanks", "thanks for watching", "thanks for watching the video",
    "please", "good", "nice", "great", "bye", "hey", "hello everyone",
    "youtube", "subscribe",
})

_WORD = re.compile(r"[a-z0-9']+")

# A greeting is a real attempt to talk to the robot, not room noise. The operator
# reported 2026-11-23 that "hello" got no answer: Vosk prints the short forms
# ("hi", "hey") for a greeting, and the length and fallback rules above threw
# exactly those away. The echo guard now drops the robot's own voice before this
# gate, so a greeting that arrives here is a person.
_GREETING_WORDS = frozenset({
    "hi", "hii", "hey", "hello", "hai", "yo",
    "namaste", "namaskar", "namaskaar",
})
_GREETINGS = _GREETING_WORDS | frozenset({
    "hello there", "hi there", "hey there",
    "hello everyone", "hi everyone", "hey everyone",
    "good morning", "good afternoon", "good evening", "good night",
})

# Short interrogatives that are full questions
_SHORT_QUESTIONS = frozenset({"how", "why", "who"})

# Voice commands and keywords that must never be dropped by transcript gates
_COMMAND_WORDS = frozenset({
    # Motion & autodrive / roaming commands - DART and variations
    "dart", "dark", "dot", "art", "chart", "tard", "part", "cart",
    "start", "tar", "tart", "heart", "hard", "yard", "drive", "autodrive",
    # Go / drive / goal commands and phonetic variations
    "go", "goal", "goals", "goalie", "chalo", "chal", "badho", "aage",
    # Patrol & petrol commands and phonetic variations heard by Vosk
    "petrol", "patrol", "petro", "pet", "pedro", "patrolling", "petrolling",
    "petroling", "patrolls", "petrolls", "patroll", "petroll",
    "bedroom", "badroom", "bed", "rooms", "room", "leg", "head", "red",
    "rule", "trule", "boot", "pitbull", "brule", "clothes", "role", "roles", "toll",
    # Stop commands and phonetic variations heard in motor noise
    "stop", "stops", "top", "tom", "pop", "hop", "cop", "tap", "step",
    "stock", "stub", "stuff", "shop", "halt", "pause", "dock", "sock", "talk",
    "drop", "stuck", "cut", "quiet", "shut", "stand", "still",
    "ruk", "roko", "rok", "ruko", "band", "bas", "tham",
    # Motion directions
    "run", "move", "back", "left", "right", "reverse", "forward", "straight", "ahead",
    # Object finding command words
    "find", "search", "locate",
    # Wake & greetings
    "hello", "whatsapp", "shresth", "piebot", "hi", "hey",
})



def _tokens(text: str) -> list[str]:
    return _WORD.findall((text or "").lower())


def _normalize(text: str) -> str:
    """A transcript and an allowed answer compared the same way the gate reads them."""
    return " ".join(_tokens(text))


def noise_reason(text: str, *, allow: Sequence[str] = ()) -> str:
    """Return "" when this transcript may become a turn, else why it may not.

    `allow` is the caller saying "these words are an answer I asked for". A
    one-word reply to a yes/no prompt is exactly what the shortest-word rule
    exists to throw away, so the confirmation flow hands its own vocabulary in
    rather than the gate guessing that a bare "no" is meaningful.
    """
    tokens = _tokens(text)
    if not tokens:
        return "no words"
    joined = " ".join(tokens)
    if joined in {_normalize(word) for word in allow}:
        return ""
    if any(token in _COMMAND_WORDS for token in tokens):
        return ""
    if joined in _GREETINGS:
        return ""
    if joined in _HALLUCINATIONS:
        return "recogniser fallback"
    if len(tokens) == 1 and tokens[0] in _STOP_WORDS:
        return "single stop word"
    if all(token in _STOP_WORDS for token in tokens):
        return "stop words only"
    if len(tokens) > 1 and len(set(tokens)) == 1:
        # "the the the" - one sound repeated for the whole window. Two tokens,
        # because a single spoken word ("forward", "stop") is a complete command
        # and the most common thing an operator actually says to a robot.
        # A repeated greeting is the exception: measured 2026-11-23, Vosk prints
        # "hello hello hello" for "hello, hello there", and a person saying hello
        # twice is still a person saying hello.
        if tokens[0] not in _GREETING_WORDS:
            return "repeated token"
    letters = sum(len(token) for token in tokens)
    if len(tokens) == 1 and tokens[0] in _SHORT_QUESTIONS:
        return ""
    if letters < 4:
        return "too short to be a word"
    return ""


__all__ = ["noise_reason"]
