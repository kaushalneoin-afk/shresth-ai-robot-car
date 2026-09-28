"""Tests for the deterministic intent parser."""

from __future__ import annotations

from app.ai.intent import DEFAULT_INTENT_PROCESSOR, IntentProcessor


class TestIntentProcessor:
    def test_parses_forward(self) -> None:
        intent = DEFAULT_INTENT_PROCESSOR.parse("go forward slowly")
        assert intent.action == "move"
        assert intent.target == "forward"
        assert intent.known

    def test_parses_estop_with_highest_precedence(self) -> None:
        intent = DEFAULT_INTENT_PROCESSOR.parse("stop and estop now")
        assert intent.action == "estop"
        assert intent.target == "immediate"

    def test_unknown_returns_unknown(self) -> None:
        intent = DEFAULT_INTENT_PROCESSOR.parse("sing a song")
        assert intent.action == "unknown"
        assert not intent.known

    def test_mission_intent(self) -> None:
        intent = DEFAULT_INTENT_PROCESSOR.parse("start a patrol sweep")
        assert intent.action == "mission"

    def test_query_intent(self) -> None:
        intent = DEFAULT_INTENT_PROCESSOR.parse("give me a battery report")
        assert intent.action == "query"

    def test_custom_rules_injected(self) -> None:
        import re

        processor = IntentProcessor(rules=(("test", re.compile(r"\bbanana\b"), "fruit"),))
        assert processor.parse("give me a banana").action == "test"

    def test_understand_flag(self) -> None:
        assert DEFAULT_INTENT_PROCESSOR.understand("turn right")
        assert not DEFAULT_INTENT_PROCESSOR.understand("xyzzy")

    def test_empty_text_is_unknown(self) -> None:
        assert DEFAULT_INTENT_PROCESSOR.parse("").action == "unknown"
