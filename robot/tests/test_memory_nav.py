"""Tests for robot memory and navigation knowledge."""
from __future__ import annotations

import os
from tempfile import mkdtemp

from app.memory import (
    ErrorRecord,
    InspectionResult,
    KnownObject,
    LocationStatus,
    NamedLocation,
    RobotMemory,
)
from app.navigation.knowledge import NavigationKnowledge


def test_named_location_status():
    loc = NamedLocation("test", 1.0, 2.0, status=LocationStatus.VERIFIED)
    assert loc.status == LocationStatus.VERIFIED
    loc2 = NamedLocation("est", status=LocationStatus.ESTIMATED)
    assert loc2.status == LocationStatus.ESTIMATED
    loc3 = NamedLocation("unk", status=LocationStatus.UNKNOWN)
    assert loc3.status == LocationStatus.UNKNOWN


def test_robot_memory_persistence():
    d = mkdtemp()
    try:
        path = os.path.join(d, "mem.json")
        m = RobotMemory(path)
        m.add_location(NamedLocation("home", 0, 0, status=LocationStatus.VERIFIED))
        m.set_docking_location("home")
        m.add_known_object(KnownObject("box", confidence=0.9))
        m.add_inspection(InspectionResult("i1", "check", "ok", passed=True))
        m.add_error(ErrorRecord("e1", "test error"))
        m.save()

        m2 = RobotMemory(path)
        assert m2.get_docking_location() == "home"
        assert m2.get_location("home") is not None
        assert len(m2.get_known_objects()) == 1
        assert len(m2.get_inspections()) == 1
        assert len(m2.get_errors()) == 1
    finally:
        pass


def test_location_resolution_commands():
    d = mkdtemp()
    try:
        m = RobotMemory(os.path.join(d, "mem.json"))
        m.add_location(NamedLocation("charging_station", 0, 0, status=LocationStatus.VERIFIED))
        m.add_location(NamedLocation("office", 5, 0, status=LocationStatus.ESTIMATED))
        m.add_location(NamedLocation("warehouse", 10, 0, status=LocationStatus.UNKNOWN))
        m.set_docking_location("charging_station")
        nk = NavigationKnowledge(m)
        assert nk.resolve_location("Go to charging station").name == "charging_station"
        assert nk.resolve_location("Go to office").name == "office"
        assert nk.resolve_location("Patrol the warehouse").name == "warehouse"
        assert nk.resolve_location("Return to home").name == "charging_station"
        assert nk.resolve_location("Return to charging station").name == "charging_station"
    finally:
        pass


def test_location_status_distinction():
    nk = NavigationKnowledge()
    nk.update_pose(1, 2, 0, status=LocationStatus.VERIFIED, confidence=0.95)
    assert nk.get_current_status() == LocationStatus.VERIFIED
    nk.update_pose(1, 2, 0, status=LocationStatus.ESTIMATED, confidence=0.5)
    assert nk.get_current_status() == LocationStatus.ESTIMATED
    nk.update_pose(1, 2, 0, status=LocationStatus.UNKNOWN, confidence=0.0)
    assert nk.get_current_status() == LocationStatus.UNKNOWN


def test_no_passwords_stored():
    d = mkdtemp()
    try:
        m = RobotMemory(os.path.join(d, "mem.json"))
        m.update_preferences(voice_enabled=True)
        data = m.get_preferences()
        assert not hasattr(data, "password")
        assert not hasattr(data, "wifi_password")
        assert not hasattr(data, "ssid_password")
    finally:
        pass


def test_navigation_knowledge_future_extensible():
    nk = NavigationKnowledge()
    nk.update_pose(1.0, 2.0, 0.5)
    assert nk.get_current_pose().x_m == 1.0
    assert nk.get_current_pose().y_m == 2.0
    assert nk.get_current_pose().theta_rad == 0.5
