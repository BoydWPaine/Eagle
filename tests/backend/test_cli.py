"""CLI wiring. Connect is replaced so this never opens a TqSdk session."""

from __future__ import annotations

import io

from eagle.__main__ import main, parse_args
from eagle.config import load_config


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
