"""Smoke checks for the engine CLI and the dashboard package.

Each test skips only when its own module is missing. A skip is not a pass
of that surface. When both modules import, both checks run.
"""

import subprocess
import sys

import pytest


def test_eagle_help_exits_zero():
    pytest.importorskip(
        "eagle.__main__",
        reason="eagle.__main__ is not present on this ref",
    )
    completed = subprocess.run(
        [sys.executable, "-m", "eagle", "--help"],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode == 0, f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"


def test_eagle_dashboard_importable():
    dashboard = pytest.importorskip(
        "eagle.dashboard",
        reason="eagle.dashboard is not present on this ref",
    )
    assert dashboard.__name__ == "eagle.dashboard"
