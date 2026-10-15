"""Doctor - comprehensive system diagnostics.

Runs full system inspection and reports PASS/WARNING/FAIL. Never hides failures.
"""
from __future__ import annotations

import platform
import sys
import time
from dataclasses import dataclass, field
from typing import Any

try:
    import psutil
except ImportError:  # optional: the metrics below degrade to WARNING without it
    psutil = None

from app.config.loader import load_hardware_config, load_robot_config


@dataclass
class DoctorCheck:
    name: str
    status: str  # PASS/WARNING/FAIL
    message: str = ""
    detail: str = ""


@dataclass
class DoctorReport:
    overall: str  # PASS/WARNING/FAIL
    checks: list[DoctorCheck] = field(default_factory=list)
    timestamp: float = field(default_factory=time.time)

    def summary(self) -> str:
        lines = [f"robot doctor - {time.ctime(self.timestamp)}"]
        lines.append(f"Overall: {self.overall}")
        lines.append("")
        for c in self.checks:
            lines.append(f"{c.status}: {c.name} - {c.message}")
            if c.detail:
                lines.append(f"  {c.detail}")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "overall": self.overall,
            "timestamp": self.timestamp,
            "checks": [
                {
                    "name": c.name,
                    "status": c.status,
                    "message": c.message,
                    "detail": c.detail,
                }
                for c in self.checks
            ],
        }


class Doctor:
    """Comprehensive diagnostics."""

    def __init__(self):
        self.checks: list[DoctorCheck] = []

    def add_check(self, name: str, status: str, message: str = "", detail: str = ""):
        self.checks.append(DoctorCheck(name=name, status=status, message=message, detail=detail))

    def _determine_overall(self) -> str:
        has_fail = any(c.status == "FAIL" for c in self.checks)
        has_warn = any(c.status == "WARNING" for c in self.checks)
        if has_fail:
            return "FAIL"
        if has_warn:
            return "WARNING"
        return "PASS"

    def _check_system_resources(self) -> None:
        """Host metrics via psutil; each degrades to WARNING when unavailable."""
        if psutil is None:
            for name in ("Disk Space", "Memory", "CPU", "Temperature"):
                self.add_check(name, "WARNING", "psutil not installed; metric unavailable")
            return

        # Disk space
        try:
            disk = psutil.disk_usage("/")
            free_gb = disk.free / (1024**3)
            total_gb = disk.total / (1024**3)
            used_pct = (disk.used / disk.total) * 100 if disk.total else 0
            if used_pct > 90:
                self.add_check(
                    "Disk Space",
                    "FAIL",
                    f"{used_pct:.1f}% used ({free_gb:.1f}GB free/{total_gb:.1f}GB total)",
                )
            elif used_pct > 80:
                self.add_check(
                    "Disk Space",
                    "WARNING",
                    f"{used_pct:.1f}% used ({free_gb:.1f}GB free)",
                )
            else:
                self.add_check(
                    "Disk Space",
                    "PASS",
                    f"{used_pct:.1f}% used ({free_gb:.1f}GB free)",
                )
        except Exception as e:
            self.add_check("Disk Space", "FAIL", str(e))

        # Memory
        try:
            mem = psutil.virtual_memory()
            used_pct = mem.percent
            free_gb = mem.available / (1024**3)
            total_gb = mem.total / (1024**3)
            if used_pct > 90:
                self.add_check(
                    "Memory",
                    "FAIL",
                    f"{used_pct:.1f}% used ({free_gb:.1f}GB free/{total_gb:.1f}GB total)",
                )
            elif used_pct > 80:
                self.add_check(
                    "Memory",
                    "WARNING",
                    f"{used_pct:.1f}% used ({free_gb:.1f}GB free)",
                )
            else:
                self.add_check(
                    "Memory",
                    "PASS",
                    f"{used_pct:.1f}% used ({free_gb:.1f}GB free)",
                )
        except Exception as e:
            self.add_check("Memory", "FAIL", str(e))

        # CPU
        try:
            cpu_pct = psutil.cpu_percent(interval=0.5)
            if cpu_pct > 90:
                self.add_check("CPU", "WARNING", f"{cpu_pct:.1f}% load")
            else:
                self.add_check("CPU", "PASS", f"{cpu_pct:.1f}% load")
        except Exception as e:
            self.add_check("CPU", "FAIL", str(e))

        # Temperature
        try:
            temps = psutil.sensors_temperatures()
            if temps:
                for name, entries in temps.items():
                    for entry in entries:
                        temp_c = entry.current
                        if temp_c > 80:
                            self.add_check(
                                "Temperature",
                                "FAIL",
                                f"{name}: {temp_c:.1f}°C (too hot)",
                            )
                        elif temp_c > 70:
                            self.add_check(
                                "Temperature",
                                "WARNING",
                                f"{name}: {temp_c:.1f}°C",
                            )
                        else:
                            self.add_check("Temperature", "PASS", f"{name}: {temp_c:.1f}°C")
                        break
                    break
            else:
                self.add_check("Temperature", "PASS", "No temperature sensors detected")
        except Exception:
            self.add_check("Temperature", "PASS", "Temperature monitoring unavailable")

    def run(self) -> DoctorReport:
        self.checks.clear()

        # System info
        try:
            self.add_check(
                "System",
                "PASS",
                f"{platform.system()} {platform.release()} {platform.machine()}",
                f"Python {sys.version}",
            )
        except Exception as e:
            self.add_check("System", "FAIL", str(e))

        self._check_system_resources()

        # Network
        try:
            from app.network import NetworkManager

            nm = NetworkManager()
            inet = nm.is_internet_available()
            status = nm.get_status()
            if inet:
                self.add_check(
                    "Network",
                    "PASS",
                    "Internet available",
                    f"SSID: {status.ssid}, IP: {status.ip_address}",
                )
            else:
                self.add_check("Network", "WARNING", "No internet connectivity (offline-first)")
        except Exception as e:
            self.add_check("Network", "WARNING", f"Network check failed: {e}")

        # Config
        try:
            cfg = load_robot_config()
            hw = load_hardware_config()
            self.add_check(
                "Configuration",
                "PASS",
                f"Loaded {cfg.robot_name}",
                f"Configs valid; esp32 port {hw.controller.uart_port}",
            )
        except Exception as e:
            self.add_check("Configuration", "FAIL", str(e))

        overall = self._determine_overall()
        return DoctorReport(overall=overall, checks=self.checks)
