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
    assert "--ignore-sessions" in text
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
    # Enforcement would wait outside Beijing hours. This test only checks
    # that backtest stays offline and writes the database.
    code = main(
        ["--config", str(path), "--mode", "backtest", "--ignore-sessions"],
        stdout=output,
    )
    assert code == 0
    assert called["connect"] is False
    assert "no TqAuth" in output.getvalue()
    db = tmp_path / "eagle.sqlite3"
    assert db.is_file()


def test_missing_config_sim_uses_builtin_defaults(tmp_path, monkeypatch):
    seen = {}

    def fake_offline(config, mode, max_polls=None, ignore_sessions=False):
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


def _write(tmp_path, mode, confirmed, extra=""):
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
fees:
  hydroxide:
    mode: fixed
    lot_size: 1
    open: 0
    close_today: 0
    close_overnight: 0
  carbonate:
    mode: fixed
    lot_size: 1
    open: 0
    close_today: 0
    close_overnight: 0
dashboard:
  poll_interval_seconds: 3
{extra}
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


def test_sim_ignore_sessions_is_allowed(tmp_path, monkeypatch):
    seen = {}

    def fake_offline(config, mode, max_polls=None, ignore_sessions=False):
        seen["mode"] = mode
        seen["ignore"] = ignore_sessions
        seen["enforce"] = config.sessions.enforce

    monkeypatch.setattr("eagle.__main__.run_offline_session", fake_offline)
    path = _write(tmp_path, "sim", False)
    code = main(
        ["--config", str(path), "--mode", "sim", "--ignore-sessions"],
        stdout=io.StringIO(),
    )
    assert code == 0
    assert seen == {"mode": "sim", "ignore": True, "enforce": True}


def test_sim_enforce_false_is_allowed(tmp_path, monkeypatch):
    seen = {}

    def fake_offline(config, mode, max_polls=None, ignore_sessions=False):
        seen["ignore"] = ignore_sessions
        seen["enforce"] = config.sessions.enforce

    monkeypatch.setattr("eagle.__main__.run_offline_session", fake_offline)
    path = _write(tmp_path, "sim", False, extra="sessions:\n  enforce: false\n")
    code = main(["--config", str(path), "--mode", "sim"], stdout=io.StringIO())
    assert code == 0
    assert seen == {"ignore": False, "enforce": False}


def test_live_ignore_sessions_is_refused(tmp_path, monkeypatch, capsys):
    def fake_connect(config, backend):
        raise AssertionError("live override must not connect")

    monkeypatch.setattr("eagle.__main__.connect", fake_connect)
    path = _write(tmp_path, "live", True)
    code = main(["--config", str(path), "--mode", "live", "--ignore-sessions"])
    assert code == 1
    assert "refusing to disable GFEX session enforcement in live mode" in capsys.readouterr().err


def test_live_enforce_false_is_refused(tmp_path, monkeypatch, capsys):
    def fake_connect(config, backend):
        raise AssertionError("live override must not connect")

    monkeypatch.setattr("eagle.__main__.connect", fake_connect)
    path = _write(tmp_path, "live", True, extra="sessions:\n  enforce: false\n")
    code = main(["--config", str(path)])
    assert code == 1
    err = capsys.readouterr().err
    assert "refusing to disable GFEX session enforcement in live mode" in err


def test_env_live_with_ignore_sessions_is_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("EAGLE_MODE", "live")

    def fake_connect(config, backend):
        raise AssertionError("live override must not connect")

    monkeypatch.setattr("eagle.__main__.connect", fake_connect)
    path = _write(tmp_path, "sim", False)
    code = main(["--config", str(path), "--ignore-sessions"])
    assert code == 1
    assert "refusing to disable GFEX session enforcement in live mode" in capsys.readouterr().err
