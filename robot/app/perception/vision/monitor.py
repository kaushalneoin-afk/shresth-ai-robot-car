"""FPS + CPU/RAM monitoring for the vision subsystem.

Uses `psutil` when present, otherwise falls back to pure-stdlib reads of
`/proc/stat` and `/proc/meminfo` on Linux. `simulated=True` labels are kept on
values produced without a real camera so the truthfulness rule holds.
"""

from __future__ import annotations

import time
from dataclasses import dataclass


@dataclass
class ResourceSample:
    fps: float
    cpu_percent: float | None
    ram_percent: float | None
    simulated: bool = True


class Monitor:
    """Rolling-window FPS counter plus best-effort CPU/RAM sampling."""

    def __init__(self, window_s: float = 5.0) -> None:
        self.window_s = window_s
        self._frames: list[float] = []
        self._has_psutil = self._probe_psutil()
        self._last_cpu: float | None = None
        self._last_ram: float | None = None
        self._last_refresh = 0.0

    @staticmethod
    def _probe_psutil() -> bool:
        try:
            import psutil  # noqa: F401

            return True
        except Exception:  # noqa: BLE001
            return False

    def tick(self) -> None:
        """Record one frame timestamp (for FPS windowing)."""
        now = time.monotonic()
        self._frames.append(now)
        cutoff = now - self.window_s
        self._frames = [t for t in self._frames if t >= cutoff]

    def fps(self) -> float:
        if len(self._frames) < 2:
            return 0.0
        span = self._frames[-1] - self._frames[0]
        if span <= 0:
            return 0.0
        return (len(self._frames) - 1) / span

    def cpu_percent(self) -> float | None:
        if self._has_psutil:
            import psutil

            return psutil.cpu_percent(interval=None)
        # Linux /proc/stat fallback (best-effort, first call returns None).
        try:
            with open("/proc/stat", encoding="utf-8") as handle:
                line = handle.readline()
            if not line.startswith("cpu"):
                return None
            vals = [int(v) for v in line.split()[1:]]
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
            total = sum(vals)
            now = time.monotonic()
            if self._last_cpu is not None:
                _, prev_idle, prev_total = self._last_cpu
                d_total = total - prev_total
                if d_total > 0:
                    self._last_cpu = (now, idle, total)
                    return round(100.0 * (1 - (idle - prev_idle) / d_total), 1)
            self._last_cpu = (now, idle, total)
        except Exception:  # noqa: BLE001 - monitoring is best-effort
            pass
        return None

    def ram_percent(self) -> float | None:
        if self._has_psutil:
            import psutil

            return round(psutil.virtual_memory().percent, 1)
        try:
            with open("/proc/meminfo", encoding="utf-8") as handle:
                rows = dict(
                    line.split()[:2] for line in handle if ":" in line[:16]
                )
            total = float(rows.get("MemTotal:", 0)) or 1.0
            available = float(rows.get("MemAvailable:", rows.get("MemFree:", 0)))
            return round(100.0 * (1 - available / total), 1)
        except Exception:  # noqa: BLE001
            return None

    def sample(self) -> ResourceSample:
        now = time.monotonic()
        if now - self._last_refresh >= 1.0:
            self._last_cpu = self.cpu_percent()
            self._last_ram = self.ram_percent()
            self._last_refresh = now
        return ResourceSample(
            fps=round(self.fps(), 2),
            cpu_percent=self._last_cpu,
            ram_percent=self._last_ram,
            simulated=True,  # resource use of the host process, labelled for clarity
        )


__all__ = ["Monitor", "ResourceSample"]
