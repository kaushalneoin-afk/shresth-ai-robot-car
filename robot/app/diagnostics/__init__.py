"""Diagnostics: logging, health snapshots, battery models, health monitor,
and startup self-test."""

from app.diagnostics.battery import BatteryHealth, BatterySample
from app.diagnostics.health import HealthSnapshot, collect_health, is_linux
from app.diagnostics.health_monitor import HealthMonitor, HealthReport
from app.diagnostics.logging_setup import get_logger, setup_logging
from app.diagnostics.startup import (
    Esp32Probe,
    StartupCheck,
    StartupDiagnostics,
    StartupReport,
)

__all__ = [
    "BatteryHealth",
    "BatterySample",
    "Esp32Probe",
    "HealthMonitor",
    "HealthReport",
    "HealthSnapshot",
    "StartupCheck",
    "StartupDiagnostics",
    "StartupReport",
    "collect_health",
    "get_logger",
    "is_linux",
    "setup_logging",
]
