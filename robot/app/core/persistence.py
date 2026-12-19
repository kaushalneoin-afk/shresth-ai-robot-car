"""Persistent robot state (survives reboots).

Distinct from `app.missions.memory.MissionMemory`: this store keeps the
robot's *machine* truth — boot count, last shutdown cleanliness, last e-stop,
last fatal error — for post-incident diagnostics. Same guarantees as mission
memory: human-readable JSON, atomic writes (temp + rename), tolerant load.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class EstopRecord:
    source: str
    reason: str
    at: float = field(default_factory=time.time)


@dataclass
class RobotPersistentState:
    version: int = 1
    boot_count: int = 0
    last_boot_at: float | None = None
    last_boot_mode: str | None = None
    last_shutdown_at: float | None = None
    last_shutdown_clean: bool = True
    shutdown_duration_s: float | None = None
    last_estop: EstopRecord | None = None
    last_error: str | None = None
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["last_estop"] = asdict(self.last_estop) if self.last_estop else None
        return data

    @classmethod
    def from_dict(cls, data: dict) -> RobotPersistentState:
        estop = data.get("last_estop")
        data.pop("last_estop", None)
        state = cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        if estop:
            state.last_estop = EstopRecord(**{k: estop[k] for k in
                                              ("source", "reason", "at") if k in estop})
        return state


class RobotStateStore:
    """Atomic JSON store at `path`. Idempotent load; corrupt files raise."""

    def __init__(self, path: str | os.PathLike) -> None:
        self.path = Path(path)
        self._state = self._load()

    # -- persistence ------------------------------------------------------ #

    def _load(self) -> RobotPersistentState:
        if not self.path.is_file():
            return RobotPersistentState()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return RobotPersistentState.from_dict(data)
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ValueError(f"corrupt robot state {self.path}: {exc}") from exc

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._state.updated_at = time.time()
        payload = self._state.to_dict()
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".json.tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    # -- state ------------------------------------------------------------ #

    @property
    def value(self) -> RobotPersistentState:
        return self._state

    def record_boot(self, mode: str) -> None:
        self._state.boot_count += 1
        self._state.last_boot_at = time.time()
        self._state.last_boot_mode = mode
        self.save()

    def record_shutdown(self, clean: bool = True, reason: str | None = None,
                        shutdown_duration_s: float | None = None) -> None:
        self._state.last_shutdown_at = time.time()
        self._state.last_shutdown_clean = clean
        self._state.shutdown_duration_s = shutdown_duration_s
        if reason:
            self._state.last_error = reason if not clean else self._state.last_error
        self.save()

    def record_estop(self, source: str, reason: str) -> None:
        self._state.last_estop = EstopRecord(source=source, reason=reason)
        self.save()

    def record_error(self, message: str) -> None:
        self._state.last_error = message
        self.save()

    def reset(self) -> None:
        self._state = RobotPersistentState()
        self.save()


__all__ = ["EstopRecord", "RobotPersistentState", "RobotStateStore"]
