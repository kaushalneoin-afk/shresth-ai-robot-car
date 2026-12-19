"""Controlled Internet connectivity with offline-first operation.

Handles Wi-Fi scanning, secure password collection, connection via OS,
verification, and ensures passwords never go to logs, files, or Ollama.
"""
from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from typing import Any


def local_ip(timeout_s: float = 2.0) -> str:
    """The first address `hostname -I` reports, or "" when it reports none.

    Shared with the status feed: the screen has to show the address the robot is
    reachable on, and there is only one honest source for it - the same command
    the connection path already uses. A failed or empty probe returns "", which
    the UI renders as unknown; inventing a placeholder address would put a host
    on the screen that nobody has ever connected to.
    """
    try:
        result = subprocess.run(
            ["hostname", "-I"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if result.returncode != 0 or not result.stdout:
        return ""
    parts = result.stdout.split()
    return parts[0] if parts else ""


@dataclass
class NetworkInfo:
    ssid: str
    signal: int = 0
    secure: bool = False
    frequency: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ssid": self.ssid,
            "signal": self.signal,
            "secure": self.secure,
            "frequency": self.frequency,
        }


@dataclass
class ConnectionStatus:
    connected: bool = False
    ssid: str | None = None
    ip_address: str | None = None
    internet_available: bool = False
    last_check: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "connected": self.connected,
            "ssid": self.ssid,
            "ip_address": self.ip_address,
            "internet_available": self.internet_available,
            "last_check": self.last_check,
        }


class NetworkManager:
    """Network management with offline-first, secure password handling."""

    def __init__(self) -> None:
        self._last_status = ConnectionStatus()
        self._passwords_in_memory: dict[str, str] = {}  # Never logged/persisted
        self._scan_cache: list[NetworkInfo] = []
        self._last_scan = 0.0

    def is_internet_available(self) -> bool:
        """Check if internet is reachable."""
        try:
            # Try to reach a reliable host
            result = subprocess.run(
                ["ping", "-c", "1", "-W", "2", "8.8.8.8"],
                capture_output=True,
                timeout=5,
            )
            available = result.returncode == 0
        except Exception:
            try:
                # Fallback on Windows
                result = subprocess.run(
                    ["ping", "-n", "1", "-w", "2000", "8.8.8.8"],
                    capture_output=True,
                    timeout=5,
                )
                available = result.returncode == 0
            except Exception:
                available = False

        self._last_status.internet_available = available
        self._last_status.last_check = time.time()
        return available

    def scan_networks(self) -> list[NetworkInfo]:
        """Scan for available Wi-Fi networks."""
        now = time.time()
        if now - self._last_scan < 5 and self._scan_cache:
            return list(self._scan_cache)

        networks: list[NetworkInfo] = []
        try:
            # Try nmcli on Linux
            result = subprocess.run(
                ["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY,FREQ", "dev", "wifi"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if result.returncode == 0 and result.stdout:
                for line in result.stdout.splitlines():
                    if not line:
                        continue
                    parts = line.split(":")
                    if len(parts) >= 3:
                        ssid = parts[0] if parts[0] else "<hidden>"
                        try:
                            signal = int(parts[1]) if parts[1] else 0
                        except ValueError:
                            signal = 0
                        security = parts[2] if len(parts) > 2 else ""
                        freq = parts[3] if len(parts) > 3 else "0"
                        try:
                            freq_f = float(freq)
                        except ValueError:
                            freq_f = 0.0
                        networks.append(
                            NetworkInfo(
                                ssid=ssid,
                                signal=signal,
                                secure="none" not in security.lower() and security != "",
                                frequency=freq_f,
                            )
                        )
        except Exception:
            pass

        # Filter out duplicates, sort by signal
        seen = set()
        unique = []
        for n in networks:
            if n.ssid and n.ssid not in seen:
                seen.add(n.ssid)
                unique.append(n)
        unique.sort(key=lambda x: x.signal, reverse=True)

        self._scan_cache = unique
        self._last_scan = now
        return unique

    def request_hotspot_activation(self) -> str:
        """Request user to activate phone hotspot. Returns instruction message."""
        return (
            "Internet is required for this task. Please activate your phone hotspot. "
            "Once activated, I can scan for available Wi-Fi networks."
        )

    def request_password(self, ssid: str) -> str:
        """Request password for selected network via secure channel."""
        # Password stored only in memory, never logged
        return (
            f"Please enter the password for Wi-Fi network '{ssid}'. "
            "This will be handled securely."
        )

    def connect(self, ssid: str, password: str) -> bool:
        """Connect to Wi-Fi network. Password never persisted to disk."""
        if password:
            self._passwords_in_memory[ssid] = password  # In-memory only

        try:
            # Try nmcli on Linux
            result = subprocess.run(
                ["nmcli", "dev", "wifi", "connect", ssid, "password", password]
                if password
                else ["nmcli", "dev", "wifi", "connect", ssid],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if result.returncode == 0:
                self._last_status.connected = True
                self._last_status.ssid = ssid
                self._last_status.ip_address = self._get_ip()
                # Clear from memory after attempt if needed (optional)
                return True
        except Exception:
            pass
        return False

    def disconnect(self) -> bool:
        """Disconnect from current network, return to offline-first."""
        try:
            result = subprocess.run(
                ["nmcli", "dev", "disconnect"],
                capture_output=True,
                timeout=10,
            )
            if result.returncode == 0:
                self._last_status.connected = False
                self._last_status.ssid = None
                self._last_status.ip_address = None
                self._last_status.internet_available = False
                return True
        except Exception:
            pass
        return False

    def get_status(self) -> ConnectionStatus:
        return ConnectionStatus(
            connected=self._last_status.connected,
            ssid=self._last_status.ssid,
            ip_address=self._last_status.ip_address,
            internet_available=self.is_internet_available(),
            last_check=time.time(),
        )

    def _get_ip(self) -> str | None:
        # None, not "", is this class's existing "no address" contract; the
        # shared helper reports "" and the conversion stays here.
        return local_ip() or None

    def clear_passwords(self) -> None:
        """Clear any passwords from memory."""
        self._passwords_in_memory.clear()

    def handle_online_task_request(self, task_name: str) -> dict[str, Any]:
        """Handle online-only task request following the specified flow."""
        if self.is_internet_available():
            return {
                "needs_internet": True,
                "internet_available": True,
                "can_proceed": True,
                "message": "Internet is available. Proceeding with online task.",
            }

        # Step 1-2: Internet unavailable
        return {
            "needs_internet": True,
            "internet_available": False,
            "can_proceed": False,
            "message": "Internet is required for this task but is currently unavailable.",
            "steps": [
                "1. Internet unavailable - inform user",
                "2. Request phone hotspot activation",
                "3. Scan available Wi-Fi networks",
                "4. Let user select hotspot",
                "5. Request password securely (never logged)",
                "6. Connect via OS network manager",
                "7. Verify connectivity",
                "8. Perform task",
                "9. Return to offline-first",
            ],
        }


def create_network_manager() -> NetworkManager:
    return NetworkManager()
