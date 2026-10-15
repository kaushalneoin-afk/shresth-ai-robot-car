"""SHRESTH AI Touchscreen Startup UI.

Appliance-style startup screen showing boot progress and real component status.
Displays: SHRESTH AI / AI-powered by NKSTECH with progressive status indicators.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from app.branding import DISPLAY_NAME, SUBTITLE

logger = logging.getLogger("shresth.boot_ui")


@dataclass
class ComponentStatus:
    name: str
    ok: bool = False
    in_progress: bool = False
    error: bool = False
    detail: str = ""


class BootUI:
    """Boot UI state tracker for appliance-style startup."""

    def __init__(self):
        self.visible = False
        self.step = "booting"  # booting, initializing, self_check, ready
        self.components: list[ComponentStatus] = [
            ComponentStatus("ESP32", detail="Initializing..."),
            ComponentStatus("Sensors", detail="Initializing..."),
            ComponentStatus("Cameras", detail="Initializing..."),
            ComponentStatus("Audio", detail="Initializing..."),
            ComponentStatus("AI System", detail="Initializing..."),
            ComponentStatus("Safety", detail="Initializing..."),
        ]

    def show(self) -> None:
        """Show boot UI."""
        self.visible = True
        self.step = "booting"
        logger.info("boot_ui.show")

    def set_step(self, step: str) -> None:
        """Set boot step: booting, initializing, self_check, ready."""
        self.step = step
        logger.info("boot_ui.step=%s", step)

    def set_component(self, name: str, ok: bool = False, in_progress: bool = False,
                     error: bool = False, detail: str = "") -> None:
        """Update component status."""
        for comp in self.components:
            if comp.name == name:
                comp.ok = ok
                comp.in_progress = in_progress
                comp.error = error
                comp.detail = detail if detail else comp.detail
                logger.info("boot_ui.component.%s: ok=%s prog=%s err=%s detail=%s",
                            name, ok, in_progress, error, detail)
                return
        # Add if not exists
        self.components.append(ComponentStatus(name, ok, in_progress, error, detail))

    def mark_ready(self) -> None:
        """Mark boot as complete."""
        self.step = "ready"
        logger.info("boot_ui.ready")

    def hide(self) -> None:
        """Hide boot UI."""
        self.visible = False
        logger.info("boot_ui.hide")

    def render_text(self) -> str:
        """Render simple text representation of boot UI (for terminal/logging)."""
        lines = []
        lines.append(f"        [{DISPLAY_NAME}]")
        lines.append(f"      {SUBTITLE}")
        lines.append("")
        lines.append(f"          {self.step.upper()}...")
        lines.append("")
        for comp in self.components:
            status = (
                "✓"
                if comp.ok
                else "..."
                if comp.in_progress
                else "✗"
                if comp.error
                else "-"
            )
            lines.append(f"      {comp.name:<15} {status}")
        lines.append("")
        if self.step == "ready":
            lines.append("             READY")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "visible": self.visible,
            "step": self.step,
            "components": [
                {
                    "name": c.name,
                    "ok": c.ok,
                    "in_progress": c.in_progress,
                    "error": c.error,
                    "detail": c.detail,
                }
                for c in self.components
            ],
        }


__all__ = ["BootUI", "ComponentStatus"]
