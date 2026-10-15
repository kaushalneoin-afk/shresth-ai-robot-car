"""The deterministic fast path must be exact, fast, and silent about everything
else.

Three properties, in order of how much they cost to get wrong:
  * a wrong answer here is worse than no answer, because it is spoken as fact and
    no model was involved to question;
  * returning None is correct behaviour - it hands the question to the LLM;
  * it must not need Ollama, a model, or RAM, which is the whole reason it exists.
"""

from __future__ import annotations

import time

import pytest

from app.ai.instant import instant_answer

EXACT = [
    ("2+2", "2 plus 2 is 4."),
    ("what is 2 plus 2", "2 plus 2 is 4."),
    ("what's 12 times 12", "12 times 12 is 144."),
    ("how much is 7 times 8", "7 times 8 is 56."),
    ("10 - 3", "10 minus 3 is 7."),
    ("17 + 28 =", "17 plus 28 is 45."),
    ("6 x 7", "6 times 7 is 42."),
    ("10 modulo 3", "10 mod 3 is 1."),
    ("divide 10 by 4", "10 divided by 4 is 2.5."),
    ("1.5 + 2.5", "1.5 plus 2.5 is 4."),
    ("add two and two", "2 plus 2 is 4."),
    ("multiply five by six", "5 times 6 is 30."),
    ("subtract three from ten", "10 minus 3 is 7."),
    ("twenty one divided by three", "21 divided by 3 is 7."),
    ("twenty-one times two", "21 times 2 is 42."),
    ("two hundred fifty six plus one", "256 plus 1 is 257."),
    ("one thousand two hundred plus four", "1200 plus 4 is 1204."),
    ("nineteen hundred minus fifty", "1900 minus 50 is 1850."),
]

NOT_ARITHMETIC = [
    "what is the capital of France",
    "what is my battery level",
    "tell me about your sensors",
    "how many fingers am i holding",
    "is 2 plus 2 equal to four",   # a yes/no question, not a request to add
    "2 plus",                      # an unfinished question
    "turn forward",
    "what time is it",
    "",
    "   ",
]


@pytest.mark.parametrize("asked,expected", EXACT)
def test_an_exact_question_gets_the_exact_answer(asked: str, expected: str) -> None:
    assert instant_answer(asked) == expected


@pytest.mark.parametrize("asked", NOT_ARITHMETIC)
def test_anything_unresolvable_is_handed_to_the_model(asked: str) -> None:
    assert instant_answer(asked) is None


def test_division_by_zero_is_a_fact_not_a_failure() -> None:
    answer = instant_answer("5 / 0")
    assert answer is not None
    assert "no answer" in answer and "zero" in answer
    # It must not pretend to be a hardware or model problem (AGENTS.md: never
    # present a model failure as hardware status, and the reverse).
    assert "sensor" not in answer.lower() and "motor" not in answer.lower()


def test_the_answer_is_a_spoken_sentence() -> None:
    # espeak-ng reads symbols differently on every voice, so the operator hears
    # words, and the kiosk transcript stays readable.
    answer = instant_answer("2 + 2")
    assert answer is not None
    assert "+" not in answer and answer.endswith(".")


def test_it_answers_without_a_model_and_in_under_a_frame() -> None:
    """The point of this path: no Ollama, no RAM, no waiting.

    The bound is deliberately generous (one 30 fps frame) and the measured cost
    on a laptop is well under it; on the Pi it is still microseconds next to the
    3-21 s a warm llama3.2 turn costs.
    """
    started = time.perf_counter()
    for asked, _expected in EXACT:
        assert instant_answer(asked) is not None
    assert time.perf_counter() - started < 0.033
