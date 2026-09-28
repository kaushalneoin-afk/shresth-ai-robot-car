"""Headless UI: text terminal presentation for dev/simulation."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.ui import UIBase


@dataclass
class HeadlessUI(UIBase):
    lines: list[str] = field(default_factory=list)

    def show(self, text: str) -> None:
        self.lines.append(text)

    def clear(self) -> None:
        self.lines.clear()
