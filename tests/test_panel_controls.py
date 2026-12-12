"""Run behavioral GJS controls harnesses without accessing the desktop."""

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("harness", ["panel-controls.js", "panel-menu.js"])
def test_panel_controls_gjs(harness):
    assert shutil.which("gjs"), "GJS is required for extension control tests"
    repo = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["gjs", "-m", str(repo / "tests/gjs" / harness)],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("driver", ["m5-panel.py", "panel-bridge.py"])
def test_panel_status_private_bus(driver):
    import os
    import sys

    assert shutil.which("dbus-run-session"), "Private bus runner required"
    repo = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONPATH=str(repo / "src"))
    for key in ("DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "WAYLAND_DISPLAY"):
        env.pop(key, None)
    result = subprocess.run(
        ["dbus-run-session", "--", sys.executable, str(repo / "tests/dbus" / driver)],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
