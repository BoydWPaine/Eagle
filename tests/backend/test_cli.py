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
        seen["symbol"] = config.contract_pairs[0].leading_leg.symbol

    monkeypatch.setattr("eagle.__main__.run_offline_session", fake_offline)
    output = io.StringIO()
    code = main(
        ["--mode", "sim", "--config", str(tmp_path / "missing.yaml")],
        stdout=output,
    )
    assert code == 0
    assert seen == {"mode": "sim", "symbol": "GFEX.li2706"}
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
storage:
  db_path: "{tmp_path / "eagle.sqlite3"}"
contract_pairs:
  - name: "lithium hydroxide / lithium carbonate"
    leading_leg:
      symbol: "GFEX.li2706"
      lots: 2
      fees:
        mode: fixed
        lot_size: 1
        tick_size: 1
        open: 0
        close_today: 0
        close_overnight: 0
    trailing_leg:
      symbol: "GFEX.lc2609"
      lots: 2
      fees:
        mode: fixed
        lot_size: 1
        tick_size: 1
        open: 0
        close_today: 0
        close_overnight: 0
    price_ratio:
      open_low: 0.85
      open_high: 0.95
      close_target: 0.90
      close_tolerance: 0.002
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


def test_max_polls_is_passed_to_offline_sim(tmp_path, monkeypatch):
    seen = {}

    def fake_offline(config, mode, max_polls=None, ignore_sessions=False):
        seen["max_polls"] = max_polls
        seen["mode"] = mode

    monkeypatch.setattr("eagle.__main__.run_offline_session", fake_offline)
    path = _write(tmp_path, "sim", False)
    code = main(
        ["--config", str(path), "--mode", "sim", "--max-polls", "3"],
        stdout=io.StringIO(),
    )
    assert code == 0
    assert seen == {"max_polls": 3, "mode": "sim"}


def test_max_polls_is_refused_in_live(tmp_path, monkeypatch, capsys):
    def fake_connect(config, backend):
        raise AssertionError("live max-polls must not connect")

    monkeypatch.setattr("eagle.__main__.connect", fake_connect)
    path = _write(tmp_path, "live", True)
    code = main(["--config", str(path), "--mode", "live", "--max-polls", "2"])
    assert code == 1
    assert "--max-polls is only available in sim and backtest" in capsys.readouterr().err


def test_config_sim_without_mode_flag_logs_every_leg(tmp_path, monkeypatch, caplog):
    """mode: sim in the file, no --mode, is the TqSim path. One api, every leg."""
    subscribed: list[str] = []

    class _Api:
        def get_quote(self, symbol: str):
            subscribed.append(symbol)
            return type(
                "Quote",
                (),
                {
                    "last_price": 100.0,
                    "bid_price1": 99.0,
                    "ask_price1": 101.0,
                    "underlying_symbol": symbol,
                },
            )()

        def wait_update(self, deadline=None):
            return False

        def close(self):
            pass

    def fake_connect(config, backend):
        assert backend == "sim"
        return _Api()

    monkeypatch.setattr("eagle.__main__.connect", fake_connect)
    text = (ROOT / "config.example.yaml").read_text(encoding="utf-8")
    text = text.replace('db_path: "eagle.sqlite3"', f'db_path: "{tmp_path / "eagle.sqlite3"}"')
    text = text.replace("poll_interval_seconds: 4", "poll_interval_seconds: 0.01")
    text = text.replace('user: "YOUR_TQ_USER"', 'user: "sim-user"')
    text = text.replace('password: "YOUR_TQ_PASSWORD"', 'password: "sim-password"')
    text = text.replace('broker_id: "YOUR_BROKER_ID"', 'broker_id: "H海通期货"')
    text = text.replace('account_id: "YOUR_BROKER_ACCOUNT"', 'account_id: "1"')
    text = text.replace('password: "YOUR_BROKER_PASSWORD"', 'password: "broker-password"')
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    with caplog.at_level("INFO"):
        code = main(
            ["--config", str(path), "--ignore-sessions", "--max-polls", "1"],
            stdin=io.StringIO(""),
            stdout=io.StringIO(),
        )
    assert code == 0
    assert subscribed == [
        "GFEX.li2706",
        "GFEX.lc2705",
        "GFEX.ps2702",
        "GFEX.si2702",
        "SHFE.au2704",
        "SHFE.au2702",
        "SHFE.ag2704",
        "SHFE.ag2702",
    ]
    assert "pair=Lithium(GFEX.li2706/GFEX.lc2705)" in caplog.text
    assert "pair=Silicon(GFEX.ps2702/GFEX.si2702)" in caplog.text
    assert "pair=Gold(SHFE.au2704/SHFE.au2702)" in caplog.text
    assert "pair=Silver(SHFE.ag2704/SHFE.ag2702)" in caplog.text
    assert "leading=GFEX.li2706" in caplog.text
    assert "leading=GFEX.ps2702" in caplog.text
    assert "trailing=SHFE.au2702" in caplog.text
    assert "trailing=SHFE.ag2702" in caplog.text
    assert "bid=" in caplog.text and "ask=" in caplog.text


def test_help_documents_max_polls():
    import subprocess
    import sys

    completed = subprocess.run(
        [sys.executable, "-m", "eagle", "--help"],
        check=False,
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert completed.returncode == 0
    assert "--max-polls" in completed.stdout


def test_env_live_with_ignore_sessions_is_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("EAGLE_MODE", "live")

    def fake_connect(config, backend):
        raise AssertionError("live override must not connect")

    monkeypatch.setattr("eagle.__main__.connect", fake_connect)
    path = _write(tmp_path, "sim", False)
    code = main(["--config", str(path), "--ignore-sessions"])
    assert code == 1
    assert "refusing to disable GFEX session enforcement in live mode" in capsys.readouterr().err
