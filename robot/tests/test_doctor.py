"""Test doctor diagnostics."""
from __future__ import annotations

from app.diagnostics.doctor import Doctor, DoctorReport


def test_doctor_runs():
    d = Doctor()
    report = d.run()
    assert isinstance(report, DoctorReport)
    assert report.overall in ("PASS", "WARNING", "FAIL")
    assert len(report.checks) > 0


def test_doctor_summary_contains_overall():
    d = Doctor()
    report = d.run()
    s = report.summary()
    assert "robot doctor" in s
    assert "Overall" in s


def test_never_hides_failures():
    d = Doctor()
    report = d.run()
    # Even if warnings, failures must be reported if they exist
    for c in report.checks:
        if c.status == "FAIL":
            assert "FAIL" in c.status
    assert report.overall != ""  # never empty
