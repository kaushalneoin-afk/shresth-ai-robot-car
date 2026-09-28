"""Tests for environment configuration (.env loader + env-var validation)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config.environment import EnvironmentConfig, load_dotenv, load_environment


class TestLoadDotenv:
    def test_missing_file_is_not_an_error(self, tmp_path: Path) -> None:
        assert load_dotenv(tmp_path / "nope.env") is None

    def test_json_rules_loaded(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        env_file = tmp_path / ".env"
        env_file.write_text(
            "# comment\nOLLAMA_BASE_URL=http://pi:11434\nPI_SSH_HOST=10.61.7.245\n\n"
            "IGNORED=overridden\n",
            encoding="utf-8",
        )
        monkeypatch.setenv("IGNORED", "keep-me")
        loaded = load_dotenv(env_file)
        assert loaded is not None
        assert os.environ["OLLAMA_BASE_URL"] == "http://pi:11434"
        assert os.environ["PI_SSH_HOST"] == "10.61.7.245"
        assert os.environ["IGNORED"] == "keep-me"  # first-wins: env not overridden

    def test_quoted_values_stripped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
        env_file = tmp_path / ".env"
        env_file.write_text("OLLAMA_BASE_URL='http://localhost:11434'\n", encoding="utf-8")
        load_dotenv(env_file)
        assert os.environ["OLLAMA_BASE_URL"] == "http://localhost:11434"


class TestEnvironmentConfig:
    def test_defaults(self) -> None:
        env = EnvironmentConfig()
        assert env.mode == "dev"
        assert env.ollama_url == "http://localhost:11434"
        assert env.state_dir.is_dir()

    def test_invalid_mode_rejected(self) -> None:
        with pytest.raises(ValidationError):
            EnvironmentConfig(mode="flying")

    def test_nonpositive_timeout_rejected(self) -> None:
        with pytest.raises(ValidationError):
            EnvironmentConfig(ollama_timeout_s=0)

    def test_effective_mode_prefers_cli(self) -> None:
        env = EnvironmentConfig(mode="dev")
        assert env.effective_mode() == "dev"
        assert env.effective_mode("hardware-test") == "hardware-test"


class TestLoadEnvironment:
    def test_env_vars_applied(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("ROBOT_MODE", "simulation")
        monkeypatch.setenv("ROBOT_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setenv("OLLAMA_BASE_URL", "http://localhost:11435")
        monkeypatch.setenv("PI_SSH_HOST", "10.61.7.245")
        env = load_environment()
        assert env.mode == "simulation"
        assert env.state_dir == tmp_path / "state"
        assert env.ollama_url == "http://localhost:11435"
        assert env.ssh_host == "10.61.7.245"

    def test_bogus_mode_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ROBOT_MODE", "hover")
        with pytest.raises(ValidationError):
            load_environment()
