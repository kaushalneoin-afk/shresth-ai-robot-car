"""Runtime health / diagnostics snapshot builder.

`safety` uses these to decide fault handling; dashboards and CLI use them to
report. Every entry must say whether it is `simulated` or real — never guess.
"""

from __future__ import annotations

import platform
import sys
from dataclasses import dataclass, field
from typing import Any

from app.version import __version__


@dataclass
class HealthSnapshot:
    """POSIX-compliant diagnostic snapshot."""

    host: str
    os_name: str
    os_release: str
    python: str
    mode: str
    platform: str
    simulated_backends: list[str] = field(default_factory=list)
    real_backends: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "service": "piebot",
            "version": __version__,
            "host": self.host,
            "os": f"{self.os_name} {self.os_release}",
            "python": self.python,
            "mode": self.mode,
            "platform": self.platform,
            "backends": {
                "simulated": self.simulated_backends,
                "real": self.real_backends,
            },
            "warnings": self.warnings,
        }


def collect_health(mode: str, simulated: list[str], real: list[str]) -> HealthSnapshot:
    warnings: list[str] = []
    if sys.platform.startswith("win"):
        warnings.append(
            "running on Windows; hardware backends unavailable "
            "(use hardware-test on the Pi)"
        )
    return HealthSnapshot(
        host=platform.node(),
        os_name=platform.system(),
        os_release=platform.release(),
        python=platform.python_version(),
        mode=mode,
        platform=platform.machine(),
        simulated_backends=sorted(simulated),
        real_backends=sorted(real),
        warnings=warnings,
    )


def is_linux() -> bool:
    return sys.platform.startswith("linux")
