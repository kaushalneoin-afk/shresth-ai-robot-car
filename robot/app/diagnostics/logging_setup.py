"""Logging foundation.

- One root logger `robot` with console (default) and a rotating file handler
  writing to `configs.logging.log_dir` (default `robot/logs/robot.log`).
- Optionally JSON-encodes each record on one line for machine parsing.
- `setup_logging` is idempotent per process.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import sys
from datetime import datetime, timezone
from pathlib import Path

from app.config.models import LoggingConfig

_configured: bool = False


class _LineFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat()
        line = (
            f"{ts} | {record.levelname:<8} | {record.name} | "
            f"{record.processName}:{record.threadName} | {record.getMessage()}"
        )
        # Only the JSON formatter used to render `record.exc_info`, so every
        # `logger.exception(...)` in the default line format lost its traceback:
        # on 2026-10-13 the live agent failed on each spoken question
        # ("agent failure; degrading", reason=agent error) and neither the
        # journal nor `logs/robot.log` said what raised.
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return line


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat()
        entry = {
            "ts": ts,
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False)


def setup_logging(cfg: LoggingConfig) -> logging.Logger:
    """Configure the `robot` root logger once. Returns the logger."""
    global _configured
    root = logging.getLogger("robot")
    root.setLevel(getattr(logging, cfg.level.upper()))

    formatter: logging.Formatter = _JsonFormatter() if cfg.json_lines else _LineFormatter()

    if cfg.console and not any(
        isinstance(h, logging.StreamHandler) for h in root.handlers
    ):
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(formatter)
        console.setLevel(getattr(logging, cfg.level.upper()))
        root.addHandler(console)

    log_dir = Path(cfg.log_dir)
    if not any(isinstance(h, logging.handlers.RotatingFileHandler) for h in root.handlers):
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:  # e.g. read-only OneDrive path
            logging.getLogger("robot").warning(
                "cannot create log dir %s: %s (console logging only)", log_dir, exc
            )
        else:
            file_handler = logging.handlers.RotatingFileHandler(
                log_dir / "robot.log",
                maxBytes=cfg.max_bytes,
                backupCount=cfg.backup_count,
                encoding="utf-8",
            )
            file_handler.setFormatter(formatter)
            file_handler.setLevel(getattr(logging, cfg.level.upper()))
            root.addHandler(file_handler)

    root.addHandler(_NullHandler())  # prevents "no handler" noise if log_dir failed
    _configured = True
    return root


def get_logger(name: str) -> logging.Logger:
    """Namespace logger under `robot.<name>`."""
    return logging.getLogger(f"robot.{name}")


class _NullHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:  # noqa: ARG002
        pass
