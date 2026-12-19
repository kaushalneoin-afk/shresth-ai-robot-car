"""SHRESTH AI CORE — System Control Center UI.

A pygame-based control panel integrated into the kiosk that shows every
managed module with:
  - Enable/disable control
  - Current lifecycle state
  - Initialization status
  - Health status
  - Error information
  - CPU and memory usage (via psutil)
  - Last restart information
  - Dependency information

Switching a module OFF stops its processes and releases its resources.
Switching it ON initializes it, validates dependencies, and reports real status.
Never displays RUNNING when a module has not successfully initialized.

Configuration (enable/disable states) persists across reboots.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from app.core.event_bus import EventBus
from app.core.managed_module import ModuleState
from app.core.supervisor import Supervisor

logger = logging.getLogger("shresth.ui.control_center")

# UI colors (premium dark theme)
COLOR_BG = (12, 18, 30)
COLOR_PANEL = (24, 34, 54)
COLOR_PANEL_BORDER = (90, 120, 170)
COLOR_TEXT = (232, 238, 252)
COLOR_TEXT_DIM = (150, 164, 190)
COLOR_OK = (46, 204, 113)
COLOR_WARN = (235, 140, 52)
COLOR_FAIL = (231, 76, 60)
COLOR_DISABLED = (150, 160, 180)
COLOR_RUNNING = (46, 204, 113)
COLOR_BUTTON_BG = (40, 55, 80)
COLOR_BUTTON_HOVER = (60, 80, 120)
COLOR_BUTTON_ACTIVE = (0, 120, 200)

# Lifecycle state colors
STATE_COLORS = {
    ModuleState.DISABLED: COLOR_DISABLED,
    ModuleState.STOPPED: COLOR_TEXT_DIM,
    ModuleState.INITIALIZING: COLOR_WARN,
    ModuleState.RUNNING: COLOR_RUNNING,
    ModuleState.DEGRADED: COLOR_WARN,
    ModuleState.FAILED: COLOR_FAIL,
    ModuleState.STOPPING: COLOR_WARN,
}


@dataclass
class ModuleUIRow:
    """UI representation of one managed module."""

    name: str
    display_name: str
    category: str
    state: ModuleState = ModuleState.STOPPED
    healthy: bool = False
    message: str = ""
    cpu_percent: float | None = None
    memory_mb: float | None = None
    uptime_s: float | None = None
    restart_count: int = 0
    error_message: str | None = None
    dependencies: list[str] = field(default_factory=list)
    hardware_resources: list[str] = field(default_factory=list)
    enabled: bool = True
    auto_start: bool = True
    readiness_state: str = ""
    readiness_reason: str = ""


class SystemControlCenter:
    """System Control Center: manages all modules through the supervisor.

    Provides a pygame-renderable control panel with per-module enable/disable,
    status, health, and resource information.

    The control center does not own hardware; it communicates exclusively
    through the Supervisor, which owns the module lifecycle.
    """

    def __init__(
        self,
        supervisor: Supervisor,
        bus: EventBus | None = None,
    ) -> None:
        self.supervisor = supervisor
        self.bus = bus or EventBus()
        self._lock = threading.RLock()
        self._rows: dict[str, ModuleUIRow] = {}
        self._selected_module: str | None = None
        self._last_refresh: float = 0.0
        self._refresh_interval_s: float = 1.0
        self._show_controls: bool = True
        self._persist_path: str | None = None

        # Subscribe to module state changes to keep UI in sync
        self.bus.subscribe("module.state.changed", self._on_module_state_changed)
        self.bus.subscribe("module.error", self._on_module_error)

        # Build initial rows from supervisor
        self._refresh_rows()

    # -- persistence ------------------------------------------------------- #

    def set_persistence_path(self, path: str) -> None:
        """Set the path for persisting module enable/disable states."""
        self._persist_path = path
        self._load_persistence()

    def _load_persistence(self) -> None:
        """Load persisted module enable/disable states."""
        if self._persist_path is None:
            return
        try:
            import json
            from pathlib import Path

            p = Path(self._persist_path)
            if not p.is_file():
                return
            data = json.loads(p.read_text(encoding="utf-8"))
            enabled_modules = data.get("enabled_modules", {})
            for name, enabled in enabled_modules.items():
                if name in self._rows:
                    self._rows[name].enabled = enabled
                    reg = self.supervisor._modules.get(name)
                    if reg is not None:
                        reg.auto_start = enabled
        except Exception as exc:  # noqa: BLE001
            logger.warning("control center: failed to load persistence: %s", exc)

    def _save_persistence(self) -> None:
        """Persist module enable/disable states."""
        if self._persist_path is None:
            return
        try:
            import json
            from pathlib import Path

            data = {
                "enabled_modules": {
                    name: row.enabled for name, row in self._rows.items()
                },
            }
            p = Path(self._persist_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            logger.warning("control center: failed to save persistence: %s", exc)

    # -- event handlers ---------------------------------------------------- #

    def _on_module_state_changed(self, event: Any) -> None:
        """Handle module state change events from the event bus."""
        data = getattr(event, "data", {}) or {}
        module_name = data.get("module") or event.source if hasattr(event, "source") else None
        if module_name:
            self._refresh_rows()

    def _on_module_error(self, event: Any) -> None:
        """Handle module error events."""
        self._refresh_rows()

    # -- row management ---------------------------------------------------- #

    def _refresh_rows(self) -> None:
        """Refresh UI rows from supervisor state."""
        with self._lock:
            status_dict = self.supervisor.module_status_dict()
            for name, status in status_dict.items():
                row = ModuleUIRow(
                    name=name,
                    display_name=status.get("display_name", name),
                    category=status.get("category", "system"),
                    state=ModuleState(status.get("state", "stopped")),
                    healthy=status.get("healthy", False),
                    message=status.get("message", ""),
                    cpu_percent=status.get("cpu_percent"),
                    memory_mb=status.get("memory_mb"),
                    uptime_s=status.get("uptime_s"),
                    restart_count=status.get("restart_count", 0),
                    error_message=status.get("error_message"),
                    dependencies=status.get("dependencies", []),
                    hardware_resources=status.get("hardware_resources", []),
                    enabled=self._rows.get(name, ModuleUIRow(name=name, display_name=name)).enabled,
                    auto_start=status.get("restart_count", 0) >= 0,  # placeholder
                    readiness_state=status.get("readiness", {}).get("state", ""),
                    readiness_reason=status.get("readiness", {}).get("reason", ""),
                )
                self._rows[name] = row

    def get_rows(self) -> dict[str, ModuleUIRow]:
        """Return all module UI rows."""
        with self._lock:
            return dict(self._rows)

    def get_row(self, name: str) -> ModuleUIRow | None:
        """Return one module UI row."""
        with self._lock:
            return self._rows.get(name)

    # -- module control ---------------------------------------------------- #

    def enable_module(self, name: str) -> bool:
        """Enable a module (STOPPED -> ready to start)."""
        with self._lock:
            row = self._rows.get(name)
            if row is None:
                return False
            row.enabled = True
            success = self.supervisor.enable_module(name)
            if success:
                self._save_persistence()
            return success

    def disable_module(self, name: str) -> bool:
        """Disable a module (stops it, releases hardware)."""
        with self._lock:
            row = self._rows.get(name)
            if row is None:
                return False
            row.enabled = False
            success = self.supervisor.disable_module(name)
            if success:
                self._save_persistence()
            return success

    def start_module(self, name: str) -> bool:
        """Start a module."""
        with self._lock:
            success = self.supervisor.start_module(name)
            if success:
                self._refresh_rows()
            return success

    def stop_module(self, name: str) -> bool:
        """Stop a module."""
        with self._lock:
            success = self.supervisor.stop_module(name)
            if success:
                self._refresh_rows()
            return success

    def restart_module(self, name: str) -> bool:
        """Restart a module."""
        with self._lock:
            success = self.supervisor.restart_module(name)
            if success:
                self._refresh_rows()
            return success

    # -- refresh ----------------------------------------------------------- #

    def refresh(self, now: float | None = None) -> None:
        """Refresh the control center. Call periodically from the main loop."""
        now = now if now is not None else time.monotonic()
        with self._lock:
            if now - self._last_refresh < self._refresh_interval_s:
                return
            self._last_refresh = now
        self._refresh_rows()

    def status(self) -> dict[str, Any]:
        """Return control center status for diagnostics."""
        with self._lock:
            return {
                "module_count": len(self._rows),
                "modules": {
                    name: {
                        "state": row.state.value,
                        "healthy": row.healthy,
                        "enabled": row.enabled,
                        "error": row.error_message,
                    }
                    for name, row in self._rows.items()
                },
            }


__all__ = ["SystemControlCenter", "ModuleUIRow"]
