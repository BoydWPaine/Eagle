"""Checks that run once the eagle package is importable.

Until the backend lands, pytest.importorskip skips these. A skip is not a
pass of engine or dashboard behavior. When `import eagle` works, both checks
run for real.
"""

import importlib
import subprocess
import sys

import pytest


def test_eagle_help_exits_zero():
    pytest.importorskip(
        "eagle",
        reason="eagle package is not present on this ref",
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
    pytest.importorskip(
        "eagle",
        reason="eagle package is not present on this ref",
    )
    dashboard = importlib.import_module("eagle.dashboard")
    assert dashboard.__name__ == "eagle.dashboard"
