"""SHRESTH AI Animated Face - Expressive robot face UI.

Provides animated face states (idle, blinking, smiling, listening, thinking,
speaking, warning, error, etc.) with smooth animations suitable for Raspberry Pi.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum
from typing import Any

logger = logging.getLogger("shresth.face")


class FaceState(str, Enum):
    BOOTING = "booting"
    INITIALIZING = "initializing"
    IDLE = "idle"
    BLINKING = "blinking"
    SMILING = "smiling"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"
    TASK_COMPLETE = "task_complete"
    CLARIFICATION_NEEDED = "clarification_needed"
    WARNING = "warning"
    ERROR = "error"
    DEGRADED = "degraded"


@dataclass
class FaceExpression:
    state: FaceState = FaceState.IDLE
    animation_speed: float = 1.0  # multiplier
    eye_position: tuple[float, float] = (0.0, 0.0)  # normalized (-1 to 1)
    blink_count: int = 0
    mouth_open: float = 0.0  # 0.0 closed, 1.0 open
    eyebrow_angle: float = 0.0
    timestamp: float = 0.0


class AnimatedFace:
    """Animated face controller."""

    def __init__(self) -> None:
        self.state = FaceState.BOOTING
        self.expression = FaceExpression(state=self.state)
        self._frame = 0

    def set_state(self, state: FaceState) -> None:
        if state != self.state:
            logger.info("face.state=%s", state.value)
            self.state = state
            self.expression.state = state

    def blink(self) -> None:
        self.set_state(FaceState.BLINKING)
        self.expression.blink_count += 1

    def idle(self) -> None:
        self.set_state(FaceState.IDLE)

    def smile(self) -> None:
        self.set_state(FaceState.SMILING)

    def listening(self) -> None:
        self.set_state(FaceState.LISTENING)

    def thinking(self) -> None:
        self.set_state(FaceState.THINKING)

    def speaking(self) -> None:
        self.set_state(FaceState.SPEAKING)

    def task_complete(self) -> None:
        self.set_state(FaceState.TASK_COMPLETE)

    def warning(self) -> None:
        self.set_state(FaceState.WARNING)

    def error(self) -> None:
        self.set_state(FaceState.ERROR)

    def degraded(self) -> None:
        self.set_state(FaceState.DEGRADED)

    def update(self, dt: float = 0.016) -> FaceExpression:
        self._frame += 1
        self.expression.timestamp += dt
        # Mouth sync during speaking - simplified
        if self.state == FaceState.SPEAKING:
            self.expression.mouth_open = 0.3 + 0.2 * abs(__import__("math").sin(self._frame * 0.3))
        else:
            self.expression.mouth_open = 0.0
        return self.expression

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "mouth_open": self.expression.mouth_open,
            "blink_count": self.expression.blink_count,
            "eye_position": list(self.expression.eye_position),
        }


__all__ = ["AnimatedFace", "FaceState", "FaceExpression"]
