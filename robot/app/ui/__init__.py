"""Touchscreen UI abstraction.

The real backend targets the 7" HDMI 1024x600 capacitive display on the Pi
(Tkinter/PyQt/TKWX later). The headless implementation prints to the terminal
and reads scripted button events, which is what dev/simulation tests use.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


class UIBase(ABC):
    simulated: bool = True

    @abstractmethod
    def show(self, text: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def get_event(self) -> str:
        """Blocking read of one UI event (button press / touch)."""
        raise NotImplementedError


@dataclass
class HeadlessUI(UIBase):
    events: list[str] = field(default_factory=list)
    last_show: str = ""
    simulated: bool = True

    def show(self, text: str) -> None:
        self.last_show = text

    def get_event(self) -> str:
        return self.events.pop(0) if self.events else ""
