"""Import order must never matter.

`import app.hardware` as the FIRST app import used to raise
`ImportError: cannot import name 'HardwareBundle' from partially initialized
module 'app.hardware.factory'`: the package init loaded the factory, the factory
loaded `app.diagnostics.logging_setup`, that pulled in the diagnostics package
init, and the init imported `startup`, which imported the factory back again
before it finished. Nothing in the shipped entry points hit it (they import
`app.config` first), so it survived until a bench script imported the hardware
layer directly and died before it could measure anything.

A fresh interpreter per module is the point: an in-process test would pass
because whichever module the test file happened to import first is already in
`sys.modules`.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROBOT_ROOT = Path(__file__).resolve().parents[1]

ENTRY_MODULES = [
    "app",
    "app.ai.agent",
    "app.ai.bridge",
    "app.config.loader",
    "app.config.models",
    "app.controllers.registry",
    "app.core.modes",
    "app.diagnostics.logging_setup",
    "app.diagnostics.startup",
    "app.hardware",
    "app.hardware.factory",
    "app.main",
    "app.navigation.engine",
    "app.safety.gate",
    "app.ui.status",
]


def _import_fresh(module: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", f"import {module}"],
        cwd=ROBOT_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.mark.parametrize("module", ENTRY_MODULES)
def test_a_module_can_be_the_first_app_import(module: str) -> None:
    result = _import_fresh(module)
    assert result.returncode == 0, (
        f"`import {module}` as the first app import failed:\n{result.stderr}"
    )


def test_the_hardware_package_still_exports_the_factory_types() -> None:
    import app.hardware

    assert app.hardware.HardwareBundle is not None
    assert app.hardware.build_hardware is not None
