"""Environment (process) configuration.

Central configuration (YAML) describes the robot; this module describes HOW the
process is launched: operating mode, config paths, state dir, optional SSH /
Ollama endpoints. Every value can come from the environment (`$ROBOT_MODE`,
`.`env` file, os.environ) and is validated through pydantic.

Ordering used on startup: `load_environment()` first, then robot config, then
hardware config. Mode precedence is preserved from `app.core.modes` and the
CLI flag still wins over everything.
"""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from app.config.loader import get_project_root, resolve_state_dir
from app.core.modes import AUTO, RobotMode

_MAX_ENV_LINE = 4096


class EnvironmentConfig(BaseModel):
    """Validated snapshot of the process environment."""

    mode: str = "dev"
    robot_config_path: Path | None = None
    hardware_config_path: Path | None = None
    state_dir: Path = Field(default_factory=resolve_state_dir)
    log_level: str | None = None
    ollama_url: str = "http://localhost:11434"
    ollama_timeout_s: float = 5.0
    ssh_host: str | None = None
    ssh_user: str | None = None
    ssh_port: int | None = None

    @field_validator("mode")
    @classmethod
    def _valid_mode(cls, value: str) -> str:
        mode = value.strip().lower()
        # `auto` is allowed through here because $ROBOT_MODE lands in this field
        # before anything resolves it, and a service that sets it must still boot.
        # It is a resolver input, not a mode: app.core.modes.resolve_mode turns it
        # into hardware-test or vision-only, and the factory and registry still
        # reject the word, so no subsystem can act on an unresolved `auto`.
        allowed = {m.value for m in RobotMode} | {AUTO}
        if mode not in allowed:
            raise ValueError(f"ROBOT_MODE must be one of {sorted(allowed)}; got {value!r}")
        return mode

    @field_validator("ollama_timeout_s")
    @classmethod
    def _positive_timeout(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("ollama_timeout_s must be > 0")
        return value

    def effective_mode(self, cli_mode: str | None = None) -> str:
        return cli_mode or self.mode

    def summary(self) -> dict:
        return {
            "mode": self.mode,
            "robot_config": str(self.robot_config_path) if self.robot_config_path else "default",
            "hardware_config": (
                str(self.hardware_config_path) if self.hardware_config_path else "default"
            ),
            "state_dir": str(self.state_dir),
            "log_level": self.log_level or "config",
            "ollama": self.ollama_url,
            "ssh_host": self.ssh_host,
        }


def load_dotenv(path: str | os.PathLike | None = None) -> Path | None:
    """Load `KEY=VALUE` lines from `.env` into the process env (opt-in).

    Intentional limits: no interpolation, first-wins (existing os.environ
    entries are NOT overridden), truncated lines are dropped. Missing file is
    not an error. Returns the path when a file was loaded.
    """
    env_file = Path(path) if path else get_project_root() / ".env"
    if not env_file.is_file():
        return None
    loaded: list[str] = []
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if len(line) > _MAX_ENV_LINE:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if not key:
            continue
        if key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return env_file


def load_environment() -> EnvironmentConfig:
    """Build the environment config from (in order) `.env`, then os.environ."""
    load_dotenv()

    def _path_or_none(name: str) -> Path | None:
        raw = os.environ.get(name)
        return Path(raw) if raw else None

    return EnvironmentConfig(
        mode=os.environ.get("ROBOT_MODE", "dev"),
        robot_config_path=_path_or_none("ROBOT_CONFIG"),
        hardware_config_path=_path_or_none("ROBOT_HARDWARE_CONFIG"),
        state_dir=Path(os.environ.get("ROBOT_STATE_DIR", str(resolve_state_dir()))),
        log_level=os.environ.get("ROBOT_LOG_LEVEL"),
        ollama_url=os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434"),
        ollama_timeout_s=float(os.environ.get("OLLAMA_TIMEOUT_S", "5")),
        ssh_host=os.environ.get("PI_SSH_HOST"),
        ssh_user=os.environ.get("PI_SSH_USER"),
        ssh_port=int(os.environ["PI_SSH_PORT"]) if os.environ.get("PI_SSH_PORT") else None,
    )


__all__ = ["EnvironmentConfig", "load_dotenv", "load_environment"]
