"""Deterministic user-intent parser (rule based, no AI in the motor path).

Contract: free-text -> `UserIntent` (structured, backend-independent).
An LLM may produce *text* that goes through this same parser; it can never
produce motor values directly. See app/ai/ollama_client.py for the LLM client.

Mission commands are separated from mission *questions* deliberately:
`mission` is the only action that reaches `MissionPlanner`, while
`mission_stop` and `mission_status` name a mission without ordering it. Neither
of those two can produce a plan, a route or a velocity - they are labels the
runtime answers through the mission lifecycle (memory / engine) and the read-only
status path, so a spoken question can never be the thing that starts a patrol.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class UserIntent:
    action: str
    target: str | None = None
    params: dict = field(default_factory=dict)
    text: str = ""

    @property
    def known(self) -> bool:
        return self.action not in {"", "unknown"}


# Mission words and the two ways an utterance can relate to them: ordering one,
# or asking about the one that exists. `patrol` alone means "start a patrol" (the
# rule that has always done that), so a sentence that *names* a patrol has to be
# classified before that rule - otherwise "what is your patrol status" parsed as
# a patrol order, and a question put a mission in the planner.
#
# An order is excluded by `_NOT_AN_ORDER`: a sentence containing a start verb is
# an instruction, whatever else it asks for, and it must keep falling through to
# the mission rule below so the planner still gets it.
_MISSION_NOUNS = r"(?:patrol|sweep|mission)"
_NOT_AN_ORDER = r"^(?!.*\b(?:start|begin|resume|initiate|go)\b)"
_STATUS_ASK = (
    r"(?:\b(?:what|whats|what's|how|is|are|does|did|tell|report|status|state|progress)\b"
    rf"[^?.;!]{{0,32}}\b{_MISSION_NOUNS}\b"
    rf"|\b{_MISSION_NOUNS}\b[^?.;!]{{0,32}}\b"
    r"(?:status|state|progress|running|going|doing|happening|complete|completed)\b)"
)
# Words that end a mission. `stop` and `cancel` are here, while `abort`/`halt`
# stay owned by the e-stop rule above: e-stop precedence is never renegotiated.
_MISSION_STOP_VERBS = r"(?:stop|cancel|end|finish|terminate|discontinue|abandon|call off)"
_MISSION_STOP_ASK = (
    rf"(?:\b{_MISSION_STOP_VERBS}\b[^?.;!]{{0,32}}\b{_MISSION_NOUNS}\b"
    rf"|\b{_MISSION_NOUNS}\b[^?.;!]{{0,32}}\b(?:{_MISSION_STOP_VERBS}|is over|is done)\b)"
)

# A turn order is a motion verb plus a direction, with the ordinary English
# prepositions allowed between them so "turn to the left" is understood and not
# only "turn left". The lookahead keeps a *described* thing out of the motor
# path: "move the left wheel" names a wheel, not a heading.
_TURN_FILLER = r"(?:\s+(?:to|the|toward|towards|your)\b){0,2}"
_NOT_A_HEADING = (
    r"(?!\s+(?:wheel|wheels|side|pair|motor|motors|camera|sensor|eye|shelf|door|hand|arm)\b)"
)

_RULES = (
    ("estop", re.compile(r"\b(e[- ]?stop|emergency stop|abort|halt|panic)\b", re.I), "immediate"),
    ("stop", re.compile(r"\b(soft stop|ease off|brake)\b", re.I), "immediate"),
    # A mission-scoped stop, ahead of the bare `stop` rule, so "stop patrol" is
    # not silently demoted to "stop the wheels and leave the patrol queued".
    # It is still only a *label*: the runtime cancels the mission through the
    # mission memory / engine lifecycle path, never through a motor call, and it
    # halts the wheels unconditionally first (see `RobotRuntime.submit`).
    ("mission_stop", re.compile(_MISSION_STOP_ASK, re.I), "patrol"),
    # A mission question, ahead of the `patrol` order rule below: asking about a
    # patrol must never plan one.
    ("mission_status", re.compile(_NOT_AN_ORDER + _STATUS_ASK, re.I), "patrol"),
    ("stop", re.compile(r"\b(stop|freeze|hold still)\b", re.I), "general"),
    ("move", re.compile(r"\b(forward|ahead|advance|go straight)\b", re.I), "forward"),
    ("move", re.compile(r"\b(backward|reverse|back up)\b", re.I), "backward"),
    ("move", re.compile(rf"\b(?:turn|rotate|go|move|steer){_TURN_FILLER}\s+left\b"
                        rf"{_NOT_A_HEADING}", re.I), "left"),
    ("move", re.compile(rf"\b(?:turn|rotate|go|move|steer){_TURN_FILLER}\s+right\b"
                        rf"{_NOT_A_HEADING}", re.I), "right"),
    ("mission", re.compile(
        r"\b(patrol|petrol|petro|pet|patrolling|petrolling|patroll|petroll|"
        r"bedroom|badroom|leg room|role|but rule|pet roll|sweep)\b",
        re.I,
    ), "patrol"),
    ("mission", re.compile(r"\b(security|guard)\b", re.I), "security"),
    ("mission", re.compile(r"\b(follow me|follow)\b", re.I), "follow"),
    ("mission", re.compile(r"\b(inventory|scan rows|row scan)\b", re.I), "row-inventory"),
    ("mission", re.compile(r"\b(search for|look for|find)\b", re.I), "search"),
    ("query", re.compile(r"\b(status|battery|health|report)\b", re.I), "status"),
)

# The `search` mission is the one rule that names a *thing*, so only its goal
# noun phrase is captured here. It is kept exactly as spoken and lower-cased:
# this parser must stay free of model knowledge, so "bottle" is never mapped to
# a detector class (that synonym/vocabulary table lives in
# app/perception/vision/tiers.py). If no noun survives the filler stripping the
# params stay empty and the intent behaves just like a goal-less search always
# has, so this addition cannot change any other utterance's parse.
_SEARCH_GOAL = re.compile(r"\b(?:search for|look for|find)\b(?P<rest>.*)$", re.I)
_LEADING_FILLER = ("the", "a", "an", "my", "that", "this", "some")


def _goal_word(text: str) -> dict:
    """Extract the spoken goal noun phrase from a search utterance.

    "find that bottle for me" -> {"goal_word": "bottle"}; a leading determiner
    and a trailing "please"/"for me" are dropped, "search for the water bottle"
    keeps the full phrase. Returns {} when nothing is left, never a guess.
    """
    match = _SEARCH_GOAL.search(text)
    if not match:
        return {}
    words = match.group("rest").lower().split()
    while words and words[0] in _LEADING_FILLER:
        words = words[1:]
    while words and words[-1] == "please":
        words = words[:-1]
    if len(words) >= 2 and words[-2:] == ["for", "me"]:
        words = words[:-2]
    goal = " ".join(words).strip()
    return {"goal_word": goal} if goal else {}


# A direction said on its own. The rules above require a verb with a turn
# ("turn left"), which is correct inside a sentence - "find the bottle on the
# left" is a description, not an order - but it made the one-word orders an
# operator actually shouts fall through to the mission planner and come back
# `mission refused`.
#
# This table is consulted only after every rule has failed to match, so it can
# rescue an utterance that would otherwise be `unknown` and cannot reclassify
# anything that parses today. A search, a question or a mission ask still wins
# over it for exactly that reason.
_BARE_MOVES = {
    "forward": "forward",
    "forwards": "forward",
    "ahead": "forward",
    "straight": "forward",
    "dart": "forward",
    "backward": "backward",
    "backwards": "backward",
    "back": "backward",
    "reverse": "backward",
    "left": "left",
    "right": "right",
}
# Words that decorate a one-word order without adding content ("just left
# please", "go left now"). Anything left over after these are dropped means the
# sentence is more than a direction, so it is not treated as a bare order.
_ORDER_FILLER = frozenset((
    "please", "now", "go", "move", "just", "the", "a", "an", "to", "you",
    "your", "my", "team", "robot", "piebot", "shresth",
))


def _bare_order(text: str) -> str | None:
    """Resolve a direction-only utterance, or return None. Never guesses."""
    words = [w for w in re.sub(r"[^a-z ]", " ", text.lower()).split()
             if w not in _ORDER_FILLER]
    if len(words) != 1:
        return None
    return _BARE_MOVES.get(words[0])


class IntentProcessor:
    """Rule-based text -> UserIntent. `estop` always wins by precedence."""

    def __init__(self, rules: tuple | None = None) -> None:
        self.rules = rules if rules is not None else _RULES

    def parse(self, text: str) -> UserIntent:
        cleaned = " ".join(text.split())
        for action, pattern, target in self.rules:
            if pattern.search(cleaned):
                # Only the search mission carries a goal; every other rule (and
                # the estop/mission-stop/status rules that win by precedence
                # ahead of search) is returned with empty params, exactly before.
                params = _goal_word(cleaned) if target == "search" else {}
                return UserIntent(action=action, target=target, params=params, text=cleaned)
        bare = _bare_order(cleaned)
        if bare is not None:
            # Nothing matched, and the whole utterance was one direction word.
            # It is still only a *label*: the runtime resolves the speed, the
            # safety gate clamps it and the ESP32 approves the frame.
            return UserIntent(action="move", target=bare, text=cleaned)
        return UserIntent(action="unknown", text=cleaned)

    def understand(self, text: str) -> bool:
        return self.parse(text).known


DEFAULT_INTENT_PROCESSOR = IntentProcessor()
