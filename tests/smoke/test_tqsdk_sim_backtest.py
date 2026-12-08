"""TqSim and TqBacktest construct with no TqSdk account and no broker secrets."""

from __future__ import annotations

import os
import subprocess
import sys

# Names that would carry a TqSdk login or a broker secret. The subprocess below
# drops them so import and construction cannot silently depend on this machine.
_CREDENTIAL_KEYS = (
    "TQ_USER",
    "TQ_PASSWORD",
    "TQ_AUTH",
    "TQSDK_USER",
    "TQSDK_PASSWORD",
    "TQSDK_TOKEN",
)

_PROBE = """
import os
from datetime import date

for key in list(os.environ):
    upper = key.upper()
    if upper.startswith("TQ_") or upper.startswith("TQSDK"):
        raise SystemExit(f"credential env leaked into probe: {key}")

from tqsdk import TqBacktest, TqSim

assert TqSim.__module__.startswith("tqsdk")
assert TqBacktest.__module__.startswith("tqsdk")

funded = TqSim(init_balance=1_000_000)
default = TqSim()
assert funded.trade_log == {}
assert funded.tqsdk_stat == {}
assert default.trade_log == {}
# Stored opening balance. TqSim has no public reader until a TqApi exists.
assert funded._init_balance == 1_000_000
assert default._init_balance == 10_000_000

try:
    TqSim(init_balance=0)
except Exception as exc:
    if "init_balance" not in str(exc):
        raise
else:
    raise SystemExit("TqSim accepted a zero opening balance")

early = TqBacktest(start_dt=date(2024, 1, 2), end_dt=date(2024, 1, 3))
late = TqBacktest(start_dt=date(2024, 6, 3), end_dt=date(2024, 6, 4))
assert early._start_dt < early._end_dt
assert early._start_dt < late._start_dt

try:
    TqBacktest(start_dt="2024-01-02", end_dt=date(2024, 1, 3))
except Exception as exc:
    if "start_dt" not in str(exc):
        raise
else:
    raise SystemExit("TqBacktest accepted a non-date start")

print("tqsdk-sim-backtest-ok")
"""


def _env_without_credentials() -> dict[str, str]:
    env = dict(os.environ)
    for key in list(env):
        upper = key.upper()
        if key in _CREDENTIAL_KEYS or upper.startswith("TQ_") or upper.startswith("TQSDK"):
            del env[key]
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def test_tqsdk_sim_and_backtest_construct_without_credentials():
    completed = subprocess.run(
        [sys.executable, "-c", _PROBE],
        check=False,
        capture_output=True,
        text=True,
        env=_env_without_credentials(),
        timeout=90,
    )
    assert completed.returncode == 0, f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
    assert "tqsdk-sim-backtest-ok" in completed.stdout
