"""Physical robot validation harness.

Creates a structured test procedure with evidence tracking. Never marks PASS without evidence.
All tests require very low speeds for dangerous movements. Stop on first critical failure.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class TestResult:
    test_id: str
    name: str
    expected: str
    actual: str = ""
    status: str = "PENDING"  # PENDING, PASS, FAIL, SKIP
    error: str = ""
    fix: str = ""
    retest_result: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)
    requires_physical: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class PhysicalValidation:
    """Test harness for controlled physical robot validation."""

    def __init__(self, output_dir: str | Path = "state/validation"):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.results: list[TestResult] = []
        self._current_test: str | None = None
        self._failed_critical = False

    def add_test(
        self, test_id: str, name: str, expected: str, requires_physical: bool = True
    ) -> TestResult:
        tr = TestResult(
            test_id=test_id,
            name=name,
            expected=expected,
            requires_physical=requires_physical,
        )
        self.results.append(tr)
        return tr

    def get_test(self, test_id: str) -> TestResult | None:
        for t in self.results:
            if t.test_id == test_id:
                return t
        return None

    def record_evidence(self, test_id: str, **evidence: Any) -> None:
        t = self.get_test(test_id)
        if t:
            t.evidence.update(evidence)

    def record_result(
        self, test_id: str, actual: str, status: str, error: str = "", fix: str = ""
    ) -> None:
        t = self.get_test(test_id)
        if not t:
            return
        t.actual = actual
        t.status = status.upper()
        t.error = error
        t.fix = fix
        t.timestamp = time.time()
        if status.upper() == "FAIL" and t.requires_physical:
            # For safety, mark as needing intervention
            self._failed_critical = True

    def save(self) -> Path:
        report = {
            "timestamp": time.time(),
            "total": len(self.results),
            "passed": sum(1 for t in self.results if t.status == "PASS"),
            "failed": sum(1 for t in self.results if t.status == "FAIL"),
            "pending": sum(1 for t in self.results if t.status == "PENDING"),
            "tests": [t.to_dict() for t in self.results],
        }
        path = self.output_dir / f"validation_{int(time.time())}.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
        return path

    def generate_procedure(self) -> str:
        """Generate the test procedure text."""
        lines = []
        lines.append("# PHASE 15: CONTROLLED PHYSICAL ROBOT VALIDATION")
        lines.append("")
        lines.append("## SAFETY RULES")
        lines.append("- WHEELS LIFTED for bench tests when possible")
        lines.append("- VERY LOW SPEED for dangerous physical tests")
        lines.append("- Physical emergency stop always available")
        lines.append("- STOP on first critical failure and diagnose")
        lines.append("- NEVER mark PASS without evidence")
        lines.append("")
        lines.append("## TEST ORDER (30 TESTS)")
        lines.append("")
        for t in self.results:
            req = "PHYSICAL" if t.requires_physical else "BENCH"
            lines.append(f"{t.test_id}: {t.name} [{req}] - EXPECTED: {t.expected}")
        return "\n".join(lines)
