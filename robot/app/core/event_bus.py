"""SHRESTH AI CORE — Enhanced Event Bus.

Reliable internal event-based communication architecture for inter-module
communication. All modules communicate through structured messages with
timestamps, command identifiers, and error reporting.

Standard event topics:
  VOICE_COMMAND_RECEIVED    - Voice engine received a command
  VISION_OBJECT_DETECTED    - Vision detected an object
  DRIVE_REQUESTED           - Autonomous drive requested
  OBSTACLE_DETECTED         - Obstacle detected by sensors
  MOTOR_COMMAND_REJECTED    - Motor command was rejected by safety gate
  SENSOR_FAULT              - Sensor fault detected
  MODULE_FAILED             - A module failed
  MODULE_RECOVERED          - A module recovered
  EMERGENCY_STOP            - Emergency stop activated
  MODULE_STATE_CHANGED      - Module lifecycle state change
  BOOT_STATUS               - Boot progress update
  HARDWARE_ALLOCATED        - Hardware resource allocated
  HARDWARE_RELEASED         - Hardware resource released
  SYSTEM_HEALTH             - Overall system health update
"""

from __future__ import annotations

import inspect
import logging
import threading
import time
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("shresth.core.event_bus")

# Standard event topics
VOICE_COMMAND_RECEIVED = "voice.command.received"
VISION_OBJECT_DETECTED = "vision.object.detected"
DRIVE_REQUESTED = "drive.requested"
OBSTACLE_DETECTED = "obstacle.detected"
MOTOR_COMMAND_REJECTED = "motor.command.rejected"
SENSOR_FAULT = "sensor.fault"
MODULE_FAILED = "module.failed"
MODULE_RECOVERED = "module.recovered"
EMERGENCY_STOP = "emergency.stop"
MODULE_STATE_CHANGED = "module.state.changed"
BOOT_STATUS = "boot.status"
HARDWARE_ALLOCATED = "hardware.allocated"
HARDWARE_RELEASED = "hardware.released"
SYSTEM_HEALTH = "system.health"
NACK_RECEIVED = "nack.received"
NACK_RECOVERY_ACTIVE = "nack.recovery.active"


@dataclass
class Event:
    """A structured event published on the event bus."""

    topic: str
    source: str                    # Module name that published the event
    command_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    timestamp: float = field(default_factory=time.monotonic)
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    priority: int = 0              # Higher = more urgent

    def to_dict(self) -> dict[str, Any]:
        return {
            "topic": self.topic,
            "source": self.source,
            "command_id": self.command_id,
            "timestamp": self.timestamp,
            "data": self.data,
            "error": self.error,
            "priority": self.priority,
        }


Handler = Callable[..., None]
Unsubscribe = Callable[[], None]


def _wants_topic_and_payload(handler: Handler) -> bool:
    """Whether a handler uses the original `(topic, payload)` signature.

    The bus grew an `Event` object, but callers that subscribed before it
    still declare two positional parameters. Reading the signature once at
    subscribe time keeps both shapes working without every handler having to
    guess which form it was given.
    """
    try:
        parameters = inspect.signature(handler).parameters.values()
    except (TypeError, ValueError):
        return False
    positional = 0
    for parameter in parameters:
        if parameter.kind is parameter.VAR_POSITIONAL:
            return False  # *args accepts the Event; prefer the richer form
        if parameter.kind in (parameter.POSITIONAL_ONLY,
                              parameter.POSITIONAL_OR_KEYWORD):
            positional += 1
    return positional >= 2


@dataclass
class _HandlerEntry:
    """A registered event handler with priority."""
    handler: Handler
    priority: int = 0
    order: int = 0  # Insertion order for stable sorting
    legacy: bool = False  # handler(topic, payload) vs handler(Event)


class EventBus:
    """Central event bus for inter-module communication.

    Topics are string identifiers. Handlers receive Event objects.
    Handlers that raise are logged and isolated so one bad subscriber
    cannot break the bus.

    Supports both synchronous (in-process) publishing and provides
    the foundation for IPC if modules ever run in separate processes.
    """

    def __init__(self) -> None:
        self._subscriptions: dict[str, list[_HandlerEntry]] = defaultdict(list)
        self._prefix_subscriptions: dict[str, list[_HandlerEntry]] = defaultdict(list)
        self._subscribe_order = 0
        self._lock = threading.RLock()
        self._event_history: list[Event] = []
        self._max_history = 1000
        self._stats: dict[str, int] = defaultdict(int)

    # -- publishing -------------------------------------------------------- #

    def publish(
        self,
        topic: str,
        payload: dict[str, Any] | None = None,
        *,
        source: str = "system",
        data: dict[str, Any] | None = None,
        error: str | None = None,
        priority: int = 0,
    ) -> str:
        """Publish an event. Returns the command_id for tracking.

        Both call shapes are accepted: the original `publish(topic, payload)`
        and the structured `publish(topic, source=..., data=...)`. A positional
        mapping is the payload; anything else must name `source`/`data`.
        """
        if data is None and isinstance(payload, dict):
            data = payload
        event = Event(
            topic=topic,
            source=source,
            data=data or {},
            error=error,
            priority=priority,
        )
        self._record_event(event)
        self._dispatch(event)
        return event.command_id

    def publish_event(self, event: Event) -> str:
        """Publish a pre-constructed Event."""
        self._record_event(event)
        self._dispatch(event)
        return event.command_id

    def _record_event(self, event: Event) -> None:
        with self._lock:
            self._event_history.append(event)
            if len(self._event_history) > self._max_history:
                self._event_history.pop(0)
            self._stats[event.topic] += 1

    def _dispatch(self, event: Event) -> None:
        with self._lock:
            handlers = list(self._subscriptions.get(event.topic, []))
            for prefix, entries in self._prefix_subscriptions.items():
                if event.topic.startswith(prefix):
                    handlers.extend(entries)
        # Sort by priority (higher first), then by insertion order
        handlers.sort(key=lambda h: (-h.priority, h.order))
        for handler_entry in handlers:
            try:
                if handler_entry.legacy:
                    handler_entry.handler(event.topic, event.data)
                else:
                    handler_entry.handler(event)
            except Exception:  # noqa: BLE001
                logger.exception(
                    "event handler failed on topic %s (source=%s)",
                    event.topic, event.source,
                )

    # -- subscriptions ----------------------------------------------------- #

    def subscribe(
        self,
        topic: str,
        handler: Handler,
        priority: int = 0,
    ) -> Unsubscribe:
        """Subscribe to a topic. Returns an unsubscribe callable.

        Args:
            topic: Event topic to subscribe to.
            handler: Callback function called when an event is published.
            priority: Handler priority (higher = called first). Default 0.
        """
        with self._lock:
            entry = _HandlerEntry(
                handler=handler,
                priority=priority,
                legacy=_wants_topic_and_payload(handler),
            )
            entry.order = self._subscribe_order
            self._subscribe_order += 1
            self._subscriptions[topic].append(entry)

        def _unsubscribe() -> None:
            with self._lock:
                if entry in self._subscriptions.get(topic, []):
                    self._subscriptions[topic].remove(entry)

        return _unsubscribe

    def subscribe_prefix(self, prefix: str, handler: Handler) -> Unsubscribe:
        """Subscribe to all topics starting with the given prefix."""
        with self._lock:
            entry = _HandlerEntry(
                handler=handler,
                legacy=_wants_topic_and_payload(handler),
            )
            entry.order = self._subscribe_order
            self._subscribe_order += 1
            self._prefix_subscriptions[prefix].append(entry)

        def _unsubscribe() -> None:
            with self._lock:
                if entry in self._prefix_subscriptions.get(prefix, []):
                    self._prefix_subscriptions[prefix].remove(entry)

        return _unsubscribe

    # -- queries ----------------------------------------------------------- #

    def event_history(self, topic: str | None = None, limit: int = 100) -> list[Event]:
        """Return recent events, optionally filtered by topic."""
        with self._lock:
            events = self._event_history
            if topic is not None:
                events = [e for e in events if e.topic == topic]
            return events[-limit:]

    def stats(self) -> dict[str, int]:
        """Return per-topic event counts."""
        with self._lock:
            return dict(self._stats)

    def topic_handlers(self, topic: str) -> int:
        """Return the number of handlers subscribed to a topic."""
        with self._lock:
            return len(self._subscriptions.get(topic, []))

    def clear(self) -> None:
        """Clear all subscriptions and event history."""
        with self._lock:
            self._subscriptions.clear()
            self._prefix_subscriptions.clear()
            self._event_history.clear()
            self._stats.clear()


__all__ = [
    "EventBus",
    "Event",
    "VOICE_COMMAND_RECEIVED",
    "VISION_OBJECT_DETECTED",
    "DRIVE_REQUESTED",
    "OBSTACLE_DETECTED",
    "MOTOR_COMMAND_REJECTED",
    "SENSOR_FAULT",
    "MODULE_FAILED",
    "MODULE_RECOVERED",
    "EMERGENCY_STOP",
    "MODULE_STATE_CHANGED",
    "BOOT_STATUS",
    "HARDWARE_ALLOCATED",
    "HARDWARE_RELEASED",
    "SYSTEM_HEALTH",
    "NACK_RECEIVED",
    "NACK_RECOVERY_ACTIVE",
]
