"""Questions with an exact answer the board can compute in microseconds.

The Pi 4B answers an open question from `llama3.2:1b` in 3-21 s warm and that is
the hardware floor - it is CPU-only. Measured on the board 2026-10-14: a warm text
turn prefilled 26 tokens in 0.6 s, and the same kind of question asked right after
a vision model swap cost 67.6 s. An operator who asks "2 + 2" and waits 20 s for
it experiences the robot as broken even when the arithmetic is right, and if
Ollama is busy loading a model the answer is not coming at all.

So anything computable is computed here, on the request thread, with no model, no
RAM and no dependency on Ollama being up. Returning None is the common case and
the point: the caller then falls through to the model. Nothing in this module
guesses.
"""
from __future__ import annotations

import re

_ONES = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19,
}
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90,
}
_SCALES = {"hundred": 100, "thousand": 1_000, "million": 1_000_000}
_NUMBER_WORDS = sorted([*_ONES, *_TENS, *_SCALES], key=len, reverse=True)

# A spoken small-vocabulary STT gives "2 + 2" as either digits or words, so both
# operand shapes are matched. Deliberately no "a couple", "half" or negatives: an
# operand this module cannot read exactly makes the whole answer None.
# Alternation binds looser than repetition, so each word list needs its own
# group: without it the "second word" clause attached only to the last word.
_WORD_RUN = f"(?:{'|'.join(_NUMBER_WORDS)})"
_NUMBER = rf"(?:\d+(?:\.\d+)?|{_WORD_RUN}(?:[ -]{_WORD_RUN}){{0,4}})"

# Longest phrase first: "added to" must not be read as "add" then stray "to".
_OPERATORS: tuple[tuple[str, str], ...] = tuple(sorted((
    ("plus", "+"),
    ("added to", "+"),
    ("add", "+"),
    ("+", "+"),
    ("minus", "-"),
    ("less", "-"),
    ("subtracted from", "-"),
    ("subtract", "-"),
    ("take away", "-"),
    ("-", "-"),
    ("multiplied by", "*"),
    ("multiply by", "*"),
    ("times", "*"),
    ("multiply", "*"),
    ("x", "*"),
    ("*", "*"),
    ("divided by", "/"),
    ("divide by", "/"),
    ("divide", "/"),
    ("over", "/"),
    ("/", "/"),
    ("modulo", "%"),
    ("mod", "%"),
    ("%", "%"),
), key=lambda pair: len(pair[0]), reverse=True))

_OP_WORDS = "|".join(
    re.escape(word) for word, _ in _OPERATORS
)
_OP_OF = dict(_OPERATORS)
_LEAD = r"(?:what(?:'?s|\s+is|\s+are)?|tell\s+me|calculate|compute|solve|how\s+much\s+is)?"
_TAIL = r"(?:\s+(?:is|are|equals?|equal\s+to|the\s+answer))?\s*[?=!.]*\s*"

_INFIX = re.compile(
    rf"^\s*{_LEAD}\s*({_NUMBER})\s*({_OP_WORDS})\s*({_NUMBER}){_TAIL}$", re.I)
_PREFIX = re.compile(
    rf"^\s*(add|plus|subtract|minus|multiply|times|divide|mod(?:ulo)?)\s+"
    rf"({_NUMBER})\s+(?:and|to|from|by)\s+({_NUMBER}){_TAIL}$", re.I)
_PREFIX_OP = {
    "add": "+", "plus": "+", "subtract": "-", "minus": "-", "multiply": "*",
    "times": "*", "divide": "/", "mod": "%", "modulo": "%",
}
# Spelled out, because espeak-ng has to say the sentence: a bare "+" is read
# differently by every voice, and "divided by" is never ambiguous.
_PHRASE_OP = {"+": "plus", "-": "minus", "*": "times", "/": "divided by",
              "%": "mod"}


def _value(token: str) -> float | None:
    """One operand as digits or as spoken words; None when it is not a number."""
    token = (token or "").strip().rstrip(".")
    if not token:
        return None
    try:
        return float(token)
    except ValueError:
        pass
    total = current = 0.0
    saw = False
    for word in re.split(r"[\s-]+", token.lower()):
        if not word:
            continue
        if word in _ONES:
            current += _ONES[word]
        elif word in _TENS:
            current += _TENS[word]
        elif word in _SCALES:
            current = (current or 1.0) * _SCALES[word]
            if _SCALES[word] >= 1000:
                total += current
                current = 0.0
        else:
            return None
        saw = True
    return total + current if saw else None


def _spoken(num: float) -> str:
    if abs(num - round(num)) < 1e-9 and abs(num) < 1e15:
        return str(int(round(num)))
    return f"{num:.4f}".rstrip("0").rstrip(".")


def _apply(op: str, a: float, b: float) -> float | None:
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if op in ("/", "%"):
        return None if b == 0 else (a / b if op == "/" else a % b)
    return None


def instant_answer(text: str) -> str | None:
    """One spoken sentence for an exact arithmetic question, else None.

    Division by zero is stated as such: it is a fact about the question, not a
    model failure, and the robot must not paper over it.
    """
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return None

    match = _INFIX.match(cleaned)
    if match:
        a, op_text, b = match.group(1), match.group(2), match.group(3)
        a, b = _value(a), _value(b)
        op = _OP_OF.get(op_text.lower())
        if a is None or b is None or op is None:
            return None
    else:
        match = _PREFIX.match(cleaned)
        if not match:
            return None
        verb = match.group(1).lower()
        a, b = _value(match.group(2)), _value(match.group(3))
        if a is None or b is None:
            return None
        op = _PREFIX_OP[verb]
        # "subtract three from ten" asks for ten minus three.
        if op == "-" and re.search(r"\bfrom\b", cleaned, re.I):
            a, b = b, a

    result = _apply(op, a, b)
    if result is None:
        return "That has no answer, because you cannot divide by zero."
    phrase = _PHRASE_OP.get(op, op)
    return f"{_spoken(a)} {phrase} {_spoken(b)} is {_spoken(result)}."
