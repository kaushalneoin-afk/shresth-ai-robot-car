"""Config loading: YAML -> pydantic, with env-var overrides.

Resolution precedence (highest first):
  1. explicit `path` argument
  2. $ROBOT_CONFIG env var
  3. `<project_root>/configs/<name>` where project root = robot/ (repo layout)
  4. built-in defaults (safe, dev-mode)

Mode (`dev` / `simulation` / `hardware-test`) can additionally be overridden
with $ROBOT_MODE, which is the mechanism used by scripts and CI.
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import ValidationError

from app.config.models import HardwareConfig, RobotConfig

_PROJECT_ROOT = Path(__file__).resolve().parents[2]  # robot/app/config -> robot/


def get_project_root() -> Path:
    return _PROJECT_ROOT


def resolve_state_dir() -> Path:
    """Persistent mission/state directory, gitignored, created on demand."""
    path = Path(os.environ.get("ROBOT_STATE_DIR", str(_PROJECT_ROOT / "state")))
    path.mkdir(parents=True, exist_ok=True)
    return path


def _locate(name: str, explicit: str | os.PathLike | None) -> Path:
    if explicit is not None:
        chosen = Path(explicit)
        if not chosen.is_file():
            raise FileNotFoundError(f"config not found: {chosen}")
        return chosen
    from_env = os.environ.get("ROBOT_CONFIG_DIR")
    candidates: list[Path] = []
    if from_env:
        candidates.append(Path(from_env) / name)
    candidates.append(_PROJECT_ROOT / "configs" / name)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        f"config {name!r} not found under configs/ (searched: {candidates})"
    )


def _parse_yaml(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise ValueError(f"config {path} must be a YAML mapping")
    return data


def _enforce_mode(data: dict, default_mode: str) -> dict:
    mode = os.environ.get("ROBOT_MODE", data.get("mode", default_mode))
    data["mode"] = mode
    return data


def load_robot_config(path: str | os.PathLike | None = None) -> RobotConfig:
    config_path = _locate("robot.default.yaml", path)
    data = _parse_yaml(config_path)
    _enforce_mode(data, default_mode="dev")
    _apply_llm_env_overrides(data)
    try:
        return RobotConfig.model_validate(data)
    except ValidationError as exc:
        raise ValueError(f"invalid robot config {config_path}: {exc}") from exc


def _apply_llm_env_overrides(data: dict) -> dict:
    """Env overrides for the LLM section (Phase 6).

    Needed because the Ollama endpoint differs per host: the dev machine may
    have Ollama on Windows, the Pi serves it on 11434, and a bench may want a
    different model or a much shorter timeout. Env keeps configs single-source
    (same pattern as PIEBOT_UART_PORT).
    """
    if os.environ.get("PIEBOT_LLM_ENABLED"):
        enabled = os.environ["PIEBOT_LLM_ENABLED"].strip().lower()
        if enabled in {"0", "false", "no", "off"}:
            data.setdefault("llm", {})["enabled"] = False
        elif enabled in {"1", "true", "yes", "on"}:
            data.setdefault("llm", {})["enabled"] = True

    for env_key, field_name in (
        ("PIEBOT_LLM_BASE_URL", "base_url"),
        ("PIEBOT_LLM_MODEL", "model"),
        ("PIEBOT_LLM_VISION_MODEL", "vision_model"),
        # Which model is allowed to sit on the RAM, and for how long, is exactly
        # what a residency bench changes between runs.
        ("PIEBOT_LLM_KEEP_ALIVE", "keep_alive"),
        ("PIEBOT_LLM_VISION_KEEP_ALIVE", "vision_keep_alive"),
    ):
        value = os.environ.get(env_key)
        if value:
            data.setdefault("llm", {})[field_name] = value

    for env_key, field_name in (
        ("PIEBOT_LLM_TIMEOUT_S", "request_timeout_s"),
        ("PIEBOT_LLM_TOTAL_TIMEOUT_S", "total_timeout_s"),
        # A look is the slowest thing the robot can do, and which model is being
        # bench-tested changes per run. Without this override the measurement is
        # cut off by the deployed budget and the real cost stays unknown.
        ("PIEBOT_LLM_VISION_TIMEOUT_S", "vision_timeout_s"),
    ):
        raw = os.environ.get(env_key)
        if raw:
            try:
                data.setdefault("llm", {})[field_name] = float(raw)
            except ValueError as exc:
                raise ValueError(f"{env_key} must be a number, got {raw!r}") from exc
    return data


def load_hardware_config(path: str | os.PathLike | None = None) -> HardwareConfig:
    config_path = _locate("hardware.yaml", path)
    data = _parse_yaml(config_path)
    # Bench override: the ESP32 is on USB-CDC (/dev/ttyACM0) while the console
    # still owns /dev/ttyS0. PIEBOT_UART_PORT keeps the config single-source
    # without editing hardware.yaml per session.
    port = os.environ.get("PIEBOT_UART_PORT")
    if port:
        data.setdefault("controller", {})["uart_port"] = port
    try:
        return HardwareConfig.model_validate(data)
    except ValidationError as exc:
        raise ValueError(f"invalid hardware config {config_path}: {exc}") from exc
