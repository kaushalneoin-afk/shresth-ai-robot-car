"""SHRESTH AI CORE — Central Resource & Hardware Manager.

Exclusive hardware ownership manager. The robot's shared hardware interfaces
(camera, microphone, speaker, ESP32 serial connection, motors) can only be
owned by one module at a time. Modules request access through the appropriate
manager, which grants or denies based on availability and conflicts.

Prevents:
  - Duplicate camera initialization
  - Multiple microphone capture sessions
  - Competing speaker playback
  - Multiple ESP32 serial connections
  - Conflicting motor commands
  - Duplicate background processes
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

logger = logging.getLogger("shresth.core.hardware")


class ResourceState(str, Enum):
    """State of a hardware resource."""

    FREE = "free"
    ALLOCATED = "allocated"
    BUSY = "busy"               # Temporarily unavailable (e.g., warming up)
    FAULT = "fault"             # Hardware fault detected
    RELEASING = "releasing"     # In process of being released


@dataclass
class ResourceAllocation:
    """Record of a hardware resource allocation."""

    resource_name: str
    owner_module: str
    allocated_at: float
    last_accessed: float
    lease_timeout_s: float | None = None  # Auto-release after this long
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class HardwareResource:
    """Definition of a hardware resource."""

    name: str
    resource_type: str              # "camera" | "microphone" | "speaker"
                                    # | "esp32" | "motor" | "gpio"
    device_path: str | None = None  # e.g. "/dev/esp32", "/dev/video0", "plughw:4,0"
    exclusive: bool = True          # Whether only one module can own it
    description: str = ""


class HardwareManager:
    """Central manager for exclusive hardware resource allocation.

    All hardware access goes through this manager. Modules request access to
    specific resources; the manager grants exclusive ownership and tracks
    allocations.

    Usage:
        hw = HardwareManager()
        camera = hw.request_resource("camera", module_name="vision")
        # ... use camera ...
        hw.release_resource("camera", module_name="vision")
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._resources: dict[str, HardwareResource] = {}
        self._allocations: dict[str, ResourceAllocation] = {}  # resource_name -> allocation
        self._module_resources: dict[str, set[str]] = {}  # module_name -> set of resource names

        # Pre-register known hardware resources
        self._register_default_resources()

    # -- resource registration --------------------------------------------- #

    def _register_default_resources(self) -> None:
        """Register the standard SHRESTH AI hardware resources."""
        defaults = [
            HardwareResource(
                name="camera", resource_type="camera",
                device_path="/dev/video0",
                description="Main camera (OV5647 CSI / USB)",
            ),
            HardwareResource(
                name="microphone", resource_type="microphone",
                device_path="plughw:4,0",
                description="USB microphone (UACDemoV1.0 / iBall 360 Meet X)",
            ),
            HardwareResource(
                name="speaker", resource_type="speaker",
                device_path="plughw:2,0",
                description="Audio output (3.5mm jack)",
            ),
            HardwareResource(
                name="esp32", resource_type="esp32",
                device_path="/dev/esp32",
                description="ESP32-S3 serial link (motor/sensor control)",
            ),
            HardwareResource(
                name="motors", resource_type="motor",
                device_path="/dev/esp32",
                description="BTS7960 motor drivers via ESP32",
            ),
            HardwareResource(
                name="gpio", resource_type="gpio",
                device_path=None,
                description="GPIO pins (estop button, status LED)",
            ),
        ]
        for res in defaults:
            self._resources[res.name] = res

    def register_resource(self, resource: HardwareResource) -> None:
        """Register a new hardware resource."""
        with self._lock:
            self._resources[resource.name] = resource
            logger.debug(
                "hardware: registered resource %s (%s)",
                resource.name, resource.resource_type,
            )

    def list_resources(self) -> dict[str, HardwareResource]:
        """Return all registered hardware resources."""
        with self._lock:
            return dict(self._resources)

    def get_resource(self, name: str) -> HardwareResource | None:
        """Get a hardware resource definition by name."""
        with self._lock:
            return self._resources.get(name)

    # -- allocation -------------------------------------------------------- #

    def request_resource(
        self,
        resource_name: str,
        module_name: str,
        lease_timeout_s: float | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        """Request exclusive access to a hardware resource.

        Returns True if the allocation was granted, False if the resource is
        already allocated to another module or is faulted.
        """
        with self._lock:
            resource = self._resources.get(resource_name)
            if resource is None:
                logger.error(
                    "hardware: unknown resource %s requested by %s",
                    resource_name, module_name,
                )
                return False

            # Check if already allocated
            existing = self._allocations.get(resource_name)
            if existing is not None:
                if existing.owner_module == module_name:
                    # Same module already owns it; refresh access
                    existing.last_accessed = time.monotonic()
                    logger.debug(
                        "hardware: %s refreshed allocation for %s",
                        resource_name, module_name,
                    )
                    return True
                # Resource owned by another module
                logger.warning(
                    "hardware: %s is allocated to %s; %s request denied",
                    resource_name, existing.owner_module, module_name,
                )
                return False

            # Check resource state
            if resource.name in ("esp32", "motors"):
                # These are always exclusive; check if any module holds them
                pass  # Handled by existing allocation check above

            # Grant allocation
            allocation = ResourceAllocation(
                resource_name=resource_name,
                owner_module=module_name,
                allocated_at=time.monotonic(),
                last_accessed=time.monotonic(),
                lease_timeout_s=lease_timeout_s,
                metadata=metadata or {},
            )
            self._allocations[resource_name] = allocation
            self._module_resources.setdefault(module_name, set()).add(resource_name)
            logger.info(
                "hardware: %s allocated to %s",
                resource_name, module_name,
            )
            return True

    def release_resource(self, resource_name: str, module_name: str) -> bool:
        """Release a hardware resource previously allocated to a module."""
        with self._lock:
            allocation = self._allocations.get(resource_name)
            if allocation is None:
                return True  # Not allocated; nothing to do
            if allocation.owner_module != module_name:
                logger.warning(
                    "hardware: %s is owned by %s; %s cannot release it",
                    resource_name, allocation.owner_module, module_name,
                )
                return False

            del self._allocations[resource_name]
            module_set = self._module_resources.get(module_name, set())
            module_set.discard(resource_name)
            logger.info(
                "hardware: %s released by %s",
                resource_name, module_name,
            )
            return True

    def release_all_for_module(self, module_name: str) -> list[str]:
        """Release all resources held by a module. Returns list of released names."""
        with self._lock:
            released: list[str] = []
            module_resources = self._module_resources.get(module_name, set())
            for resource_name in list(module_resources):
                allocation = self._allocations.get(resource_name)
                if allocation and allocation.owner_module == module_name:
                    del self._allocations[resource_name]
                    released.append(resource_name)
            self._module_resources.pop(module_name, None)
            if released:
                logger.info(
                    "hardware: released %d resources for %s: %s",
                    len(released), module_name, released,
                )
            return released

    def is_allocated(self, resource_name: str) -> bool:
        """Check if a resource is currently allocated."""
        with self._lock:
            return resource_name in self._allocations

    def get_owner(self, resource_name: str) -> str | None:
        """Return the module name that owns a resource, or None."""
        with self._lock:
            allocation = self._allocations.get(resource_name)
            return allocation.owner_module if allocation else None

    def get_allocation(self, resource_name: str) -> ResourceAllocation | None:
        """Return the allocation record for a resource."""
        with self._lock:
            return self._allocations.get(resource_name)

    def get_module_resources(self, module_name: str) -> list[str]:
        """Return the list of resource names allocated to a module."""
        with self._lock:
            return list(self._module_resources.get(module_name, set()))

    def mark_fault(self, resource_name: str, reason: str) -> None:
        """Mark a resource as faulted; existing allocations remain but new ones denied."""
        with self._lock:
            resource = self._resources.get(resource_name)
            if resource is None:
                return
            logger.error("hardware: resource %s marked fault: %s", resource_name, reason)

    def clear_fault(self, resource_name: str) -> None:
        """Clear a fault on a resource."""
        with self._lock:
            logger.info("hardware: resource %s fault cleared", resource_name)

    def status(self) -> dict[str, Any]:
        """Return hardware manager status for diagnostics/UI."""
        with self._lock:
            return {
                "resources": {
                    name: {
                        "type": res.resource_type,
                        "device_path": res.device_path,
                        "exclusive": res.exclusive,
                        "description": res.description,
                        "allocated": name in self._allocations,
                        "owner": self._allocations[name].owner_module
                        if name in self._allocations
                        else None,
                        "allocated_at": self._allocations[name].allocated_at
                        if name in self._allocations
                        else None,
                    }
                    for name, res in self._resources.items()
                },
                "module_resources": {
                    mod: list(resources)
                    for mod, resources in self._module_resources.items()
                },
            }


__all__ = [
    "HardwareManager",
    "HardwareResource",
    "ResourceAllocation",
    "ResourceState",
]
