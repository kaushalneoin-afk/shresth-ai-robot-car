"""Configuration system: loads and validates YAML + environment configs."""

from app.config.environment import EnvironmentConfig, load_dotenv, load_environment
from app.config.loader import (
    get_project_root,
    load_hardware_config,
    load_robot_config,
    resolve_state_dir,
)
from app.config.models import (
    BatteryConfig,
    CalibrationConfig,
    CommandConfig,
    Esp32Config,
    HardwareConfig,
    HealthConfig,
    LoggingConfig,
    MotionLimits,
    RobotConfig,
    UltrasonicConfig,
)

__all__ = [
    "BatteryConfig",
    "CalibrationConfig",
    "CommandConfig",
    "EnvironmentConfig",
    "Esp32Config",
    "HardwareConfig",
    "HealthConfig",
    "LoggingConfig",
    "MotionLimits",
    "RobotConfig",
    "UltrasonicConfig",
    "get_project_root",
    "load_dotenv",
    "load_environment",
    "load_hardware_config",
    "load_robot_config",
    "resolve_state_dir",
]
