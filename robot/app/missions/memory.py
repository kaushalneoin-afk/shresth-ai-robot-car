"""Mission memory: persistent JSON state so missions survive reboots.

Design goals: human-readable JSON, atomic writes (write temp + rename),
append-only record log, and retry bookkeeping for mission self-verification.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class MissionRecord:
    mission_id: str
    mission: str
    started_at: float = field(default_factory=time.time)
    status: str = "pending"  # pending | running | ok | failed | retried
    retries: int = 0
    detail: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict) -> MissionRecord:
        return cls(**data)


class MissionMemory:
    """Loads/saves the record log at `path`. Atomic, idempotent."""

    def __init__(self, path: str | os.PathLike) -> None:
        self.path = Path(path)
        self._records: dict[str, MissionRecord] = {}
        self._load()

    # -- persistence ------------------------------------------------------ #

    def _load(self) -> None:
        if not self.path.is_file():
            self._records = {}
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self._records = {
                rec["mission_id"]: MissionRecord.from_dict(rec) for rec in data.get("missions", [])
            }
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ValueError(f"corrupt mission memory {self.path}: {exc}") from exc

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "updated_at": time.time(),
            "missions": [asdict(r) for r in self._records.values()],
        }
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".json.tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    # -- records ---------------------------------------------------------- #

    def record(self, mission_id: str, mission: str, detail: dict | None = None) -> MissionRecord:
        rec = MissionRecord(mission_id=mission_id, mission=mission, detail=detail or {})
        self._records[mission_id] = rec
        self.save()
        return rec

    def mark(self, mission_id: str, **changes) -> MissionRecord | None:
        rec = self._records.get(mission_id)
        if rec is None:
            return None
        for key, value in changes.items():
            if hasattr(rec, key):
                setattr(rec, key, value)
        self.save()
        return rec

    def record_retry(self, mission_id: str) -> int | None:
        rec = self._records.get(mission_id)
        if rec is None:
            return None
        rec.retries += 1
        rec.status = "retried"
        self.save()
        return rec.retries

    def get(self, mission_id: str) -> MissionRecord | None:
        return self._records.get(mission_id)

    def all(self) -> list[MissionRecord]:
        return list(self._records.values())
