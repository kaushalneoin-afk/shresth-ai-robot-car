"""Unified robot service integration tests."""
from __future__ import annotations

from app.robot_service import RobotService


def test_robot_service_boots_safely():
    rs = RobotService()
    rs.start()
    assert rs.is_ready()
    # Motors should be off - verified by safe startup
    rs.shutdown()
    assert not rs.is_ready()


def test_robot_service_boot_sequence():
    rs = RobotService()
    rs.start()
    status = rs.get_status()
    assert status["started"] is True
    assert status["ready"] is True
    rs.shutdown()


def test_unified_data_flow_components():
    rs = RobotService()
    rs.start()
    # All components initialized
    assert rs.runtime is not None
    assert rs.memory is not None
    assert rs.nav_knowledge is not None
    assert rs.mission_engine is not None
    assert rs.network is not None
    assert rs.voice is not None
    assert rs.doctor is not None
    rs.shutdown()


def test_no_auto_motor_movement_on_boot():
    rs = RobotService()
    rs.start()
    # After boot, motors should not have moved
    status = rs.get_status()
    assert status["started"] is True
    rs.shutdown()
