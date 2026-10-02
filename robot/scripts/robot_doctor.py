"""Robot doctor CLI command."""
from __future__ import annotations

from app.diagnostics.doctor import Doctor


def doctor_command() -> str:
    """Run robot doctor diagnostics."""
    d = Doctor()
    report = d.run()
    return report.summary()


if __name__ == "__main__":
    print(doctor_command())
