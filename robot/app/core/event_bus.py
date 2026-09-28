"""Small synchronous pub/sub event bus used across the app.

Topics are plain strings (e.g. "telemetry", "estop", "mission.state"). Handlers
that raise are logged and isolated so one bad subscriber cannot break the bus.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable
from typing import Any

logger = logging.getLogger("robot.event_bus")

Handler = Callable[[str, dict[str, Any]], None]
Unsubscribe = Callable[[], None]


class EventBus:
    def __init__(self) -> None:
        self._subscriptions: dict[str, list[Handler]] = defaultdict(list)

    def subscribe(self, topic: str, handler: Handler) -> Unsubscribe:
        self._subscriptions[topic].append(handler)

        def _unsubscribe() -> None:
            if handler in self._subscriptions[topic]:
                self._subscriptions[topic].remove(handler)

        return _unsubscribe

    def publish(self, topic: str, payload: dict[str, Any] | None = None) -> None:
        payload = payload or {}
        for handler in list(self._subscriptions.get(topic, [])):
            try:
                handler(topic, payload)
            except Exception:  # noqa: BLE001 - isolate subscriber failures
                logger.exception("event handler failed on topic %r", topic)

    def clear(self) -> None:
        self._subscriptions.clear()
