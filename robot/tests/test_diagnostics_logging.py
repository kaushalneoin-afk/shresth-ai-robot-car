"""Tests for the logging setup.

Written because the default line formatter dropped `record.exc_info`, so every
`logger.exception(...)` call in the robot logged its message with no traceback.
On 2026-10-13 the live agent failed on each spoken question
(`agent failure; degrading`, reason `agent error`) and neither the journal nor
`logs/robot.log` said what raised - the failure was real and undiagnosable.
"""

from __future__ import annotations

import json
import logging
import sys

from app.diagnostics.logging_setup import _JsonFormatter, _LineFormatter


def _failing_record() -> logging.LogRecord:
    try:
        raise ValueError("sonar returned None")
    except ValueError:
        return logging.LogRecord(
            name="robot.ai.agent", level=logging.ERROR, pathname=__file__, lineno=1,
            msg="agent failure; degrading", args=(), exc_info=sys.exc_info(),
        )


def _plain_record(msg: str = "watchdog armed",
                  level: int = logging.INFO) -> logging.LogRecord:
    record = logging.LogRecord(
        name="robot.health", level=level, pathname=__file__, lineno=1,
        msg=msg, args=(), exc_info=None,
    )
    record.processName = "MainProcess"
    record.threadName = "MainThread"
    return record


class TestLineFormatter:
    def test_the_message_line_keeps_the_documented_shape(self) -> None:
        line = _LineFormatter().format(_plain_record())
        assert "| INFO" in line
        assert "robot.health" in line
        assert "MainProcess:MainThread" in line
        assert line.endswith("watchdog armed")

    def test_an_exception_is_rendered_with_its_traceback(self) -> None:
        line = _LineFormatter().format(_failing_record())
        assert "agent failure; degrading" in line
        assert "Traceback (most recent call last)" in line
        assert "ValueError: sonar returned None" in line

    def test_a_record_without_exc_info_gains_no_extra_lines(self) -> None:
        assert "\n" not in _LineFormatter().format(_plain_record())


class TestJsonFormatter:
    def test_json_output_also_carries_the_exception(self) -> None:
        entry = json.loads(_JsonFormatter().format(_failing_record()))
        assert entry["message"] == "agent failure; degrading"
        assert "ValueError: sonar returned None" in entry["exc"]
