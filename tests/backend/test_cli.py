"""CLI wiring. Connect is replaced so this never opens a TqSdk session."""

from __future__ import annotations

import io
from pathlib import Path

from eagle.__main__ import main, parse_args
from eagle.config import load_config

ROOT = Path(__file__).resolve().parents[2]


def test_help_documents_offline_sim_and_backtest():
    import subprocess
    import sys

    completed = subprocess.run(
        [sys.executable, "-m", "eagle", "--help"],
        check=False,
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    text = completed.stdout + completed.stderr
    assert completed.returncode == 0
    assert "--mode" in text
    assert "sim" in text
    assert "backtest" in text


def test_backtest_flag_writes_rows_without_connecting(tmp_path, monkeypatch):
    path = _write(tmp_path, "sim", False)
    called = {"connect": False}

    def fake_connect(config, backend):
        called["connect"] = True
        raise AssertionError("offline backtest must not connect")

    monkeypatch.setattr("eagle.__main__.connect", fake_connect)
    output = io.StringIO()
    code = main(["--config", str(path), "--mode", "backtest"], stdout=output)
    assert code == 0
    assert called["connect"] is False
    assert "no TqAuth" in output.getvalue()
    db = tmp_path / "eagle.sqlite3"
    assert db.is_file()


def test_missing_config_sim_uses_builtin_defaults(tmp_path, monkeypatch):
    seen = {}

    def fake_offline(config, mode, max_polls=None):
        seen["mode"] = mode
        seen["symbol"] = config.hydroxide_symbol

    monkeypatch.setattr("eagle.__main__.run_offline_session", fake_offline)
    output = io.StringIO()
    code = main(
        ["--mode", "sim", "--config", str(tmp_path / "missing.yaml")],
        stdout=output,
    )
    assert code == 0
    assert seen == {"mode": "sim", "symbol": "KQ.m@GFEX.li"}
    assert "built-in defaults" in output.getvalue()


def test_default_config_path():
    assert parse_args([]).config == "config.yaml"
    assert parse_args(["--config", "other.yaml"]).config == "other.yaml"


def test_missing_config_fails_before_connect(capsys):
    code = main(["--config", "/tmp/eagle-missing-config.yaml"])
    assert code == 1
    assert "config error" in capsys.readouterr().err


def _write(tmp_path, mode, confirmed):
    path = tmp_path / "config.yaml"
    flag = "true" if confirmed else "false"
    path.write_text(
        f"""
tqsdk:
  user: "user"
  password: "secret"
broker:
  broker_id: "H海通期货"
  account_id: "1"
  password: "secret"
mode: {mode}
live_trading_confirmed: {flag}
contracts:
  hydroxide_symbol: "GFEX.li2706"
  carbonate_symbol: "GFEX.lc2609"
storage:
  db_path: "{tmp_path / "eagle.sqlite3"}"
dashboard:
  poll_interval_seconds: 3
""",
        encoding="utf-8",
    )
    return path


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_main_selects_sim_or_live_before_connect(tmp_path, monkeypatch, capsys):
    seen = {}

    def fake_connect(config, backend):
        seen["backend"] = backend
        seen["user"] = config.tqsdk.user
        raise RuntimeError("stop before network")

    monkeypatch.setattr("eagle.__main__.connect", fake_connect)
    path = _write(tmp_path, "sim", False)
    code = main(["--config", str(path)], stdin=io.StringIO(""), stdout=io.StringIO())
    assert code == 1
    assert seen["backend"] == "sim"
    assert "failed to connect" in capsys.readouterr().err

    path = _write(tmp_path, "live", True)
    output = io.StringIO()
    code = main(["--config", str(path)], stdin=_Tty("YES\n"), stdout=output)
    assert code == 1
    assert seen["backend"] == "live"
    assert "Live trading confirmed" in output.getvalue()

    path = _write(tmp_path, "live", True)
    output = io.StringIO()
    code = main(["--config", str(path)], stdin=io.StringIO("YES\n"), stdout=output)
    assert code == 1
    assert seen["backend"] == "sim"
    assert "Using TqSim" in output.getvalue()
    assert load_config(path).mode == "live"
