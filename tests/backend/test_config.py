"""Config loading and validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from eagle.config import ConfigError, load_config

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config.example.yaml"


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def _base(**overrides: object) -> str:
    values = {
        "user": "account-user",
        "password": "account-password",
        "broker_id": "H海通期货",
        "account_id": "800100",
        "broker_password": "broker-password",
        "mode": "sim",
        "confirmed": "false",
        "hydroxide": "KQ.m@GFEX.li",
        "carbonate": "KQ.m@GFEX.lc",
        "poll": "5",
        "lots": "2",
        "open_low": "0.85",
        "open_high": "0.95",
        "close_target": "0.90",
        "close_tolerance": "0.002",
        "order_type": "limit",
        "db_path": "eagle.sqlite3",
    }
    values.update(overrides)
    return """
tqsdk:
  user: "{user}"
  password: "{password}"
broker:
  broker_id: "{broker_id}"
  account_id: "{account_id}"
  password: "{broker_password}"
mode: {mode}
live_trading_confirmed: {confirmed}
contracts:
  hydroxide_symbol: "{hydroxide}"
  carbonate_symbol: "{carbonate}"
lots: {lots}
order_type: {order_type}
market:
  poll_interval_seconds: {poll}
lce:
  open_low: {open_low}
  close_target: {close_target}
  open_high: {open_high}
  close_tolerance: {close_tolerance}
storage:
  db_path: "{db_path}"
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
  poll_interval_seconds: 2
  extra_dashboard_key: true
""".format(**values)


def test_example_config_loads_with_placeholders():
    loaded = load_config(EXAMPLE)
    assert loaded.mode == "sim"
    assert loaded.live_trading_confirmed is False
    assert loaded.hydroxide_symbol == "KQ.m@GFEX.li"
    assert loaded.carbonate_symbol == "KQ.m@GFEX.lc"
    assert loaded.poll_interval_seconds == 5
    assert loaded.lots == 2
    assert loaded.open_low == 0.85
    assert loaded.open_high == 0.95
    assert loaded.close_target == 0.9
    assert loaded.close_tolerance == 0.002
    assert loaded.order_type == "limit"
    assert loaded.db_path == "eagle.sqlite3"
    assert loaded.tqsdk.user == "YOUR_TQSDK_USER"
    assert "YOUR_" in loaded.tqsdk.password
    assert loaded.sessions.enforce is True
    assert loaded.sessions.timezone == "Asia/Shanghai"
    assert tuple(loaded.sessions.weekdays) == ("mon", "tue", "wed", "thu", "fri")
    windows = [
        (window.start.isoformat(), window.end.isoformat()) for window in loaded.sessions.sessions
    ]
    assert windows == [
        ("09:00:01", "10:14:59"),
        ("10:30:01", "11:29:59"),
        ("13:30:01", "14:59:59"),
    ]
    assert loaded.fees.hydroxide.mode == "rate"
    assert loaded.fees.hydroxide.lot_size == 1
    assert loaded.fees.hydroxide.open == 0.0004
    assert loaded.fees.hydroxide.close_today == 0.0
    assert loaded.fees.hydroxide.close_overnight == 0.0004
    assert loaded.fees.carbonate.mode == "rate"
    assert loaded.fees.carbonate.lot_size == 1
    assert loaded.fees.carbonate.open == 0.0004
    assert loaded.fees.carbonate.close_today == 0.0
    assert loaded.fees.carbonate.close_overnight == 0.0004


def test_defaults_fill_optional_keys(tmp_path):
    path = _write(
        tmp_path / "minimal.yaml",
        """
tqsdk:
  user: "user"
  password: "secret"
broker:
  broker_id: "H海通期货"
  account_id: "1"
  password: "secret"
contracts:
  hydroxide_symbol: "GFEX.li2706"
  carbonate_symbol: "GFEX.lc2609"
storage:
  db_path: "ticks.sqlite3"
fees:
  hydroxide:
    mode: rate
    lot_size: 1
    open: 0.0004
    close_today: 0
    close_overnight: 0.0004
  carbonate:
    mode: rate
    lot_size: 1
    open: 0.0004
    close_today: 0
    close_overnight: 0.0004
dashboard:
  poll_interval_seconds: 9
  theme: "dark"
""",
    )
    loaded = load_config(path)
    assert loaded.mode == "sim"
    assert loaded.live_trading_confirmed is False
    assert loaded.lots == 2
    assert loaded.order_type == "limit"
    assert loaded.poll_interval_seconds == 5
    assert loaded.strategy_params().close_target == 0.9
    assert not hasattr(loaded, "dashboard")
    assert loaded.sessions.enforce is True
    assert loaded.sessions.timezone == "Asia/Shanghai"
    assert len(loaded.sessions.sessions) == 3
    assert loaded.fees.hydroxide.mode == "rate"
    assert loaded.fees.carbonate.close_overnight == 0.0004


def test_missing_file():
    with pytest.raises(ConfigError, match="not found"):
        load_config("/tmp/eagle-does-not-exist.yaml")


def test_invalid_yaml(tmp_path):
    path = _write(tmp_path / "bad.yaml", "tqsdk: [\n")
    with pytest.raises(ConfigError, match="invalid YAML"):
        load_config(path)


def test_root_must_be_a_mapping(tmp_path):
    path = _write(tmp_path / "list.yaml", "- just-a-list\n")
    with pytest.raises(ConfigError, match="mapping"):
        load_config(path)


def test_unknown_key(tmp_path):
    path = _write(tmp_path / "extra.yaml", _base() + "account: 1\n")
    with pytest.raises(ConfigError, match="unknown keys"):
        load_config(path)


@pytest.mark.parametrize(
    ("override", "match"),
    [
        ({"mode": "paper"}, "mode"),
        ({"order_type": "stop"}, "order_type"),
        ({"lots": "0"}, "lots"),
        ({"lots": "1.5"}, "lots"),
        ({"poll": "0"}, "market.poll_interval_seconds"),
        ({"poll": "-1"}, "market.poll_interval_seconds"),
        ({"open_low": "0.95"}, "lce.open_high"),
        ({"open_high": "0.85"}, "lce.open_high"),
        ({"close_tolerance": "-0.1"}, "lce.close_tolerance"),
        ({"open_low": "0"}, "lce.open_low"),
        ({"hydroxide": "KQ.m@GFEX.lc", "carbonate": "KQ.m@GFEX.lc"}, "different"),
        ({"hydroxide": ""}, "contracts.hydroxide_symbol"),
        ({"db_path": ""}, "storage.db_path"),
    ],
)
def test_invalid_values(tmp_path, override, match):
    path = _write(tmp_path / "invalid.yaml", _base(**override))
    with pytest.raises(ConfigError, match=match):
        load_config(path)


def test_confirmed_must_be_a_bool(tmp_path):
    path = _write(tmp_path / "bool.yaml", _base(confirmed='"false"'))
    with pytest.raises(ConfigError, match="live_trading_confirmed"):
        load_config(path)


def test_missing_broker_password(tmp_path):
    text = _base().replace('  password: "broker-password"\n', "")
    path = _write(tmp_path / "missing.yaml", text)
    with pytest.raises(ConfigError, match="broker.password"):
        load_config(path)


def test_live_confirmed_rejects_placeholders():
    text = EXAMPLE.read_text(encoding="utf-8")
    text = text.replace("mode: sim", "mode: live").replace(
        "live_trading_confirmed: false",
        "live_trading_confirmed: true",
    )
    path_dir = Path("/tmp")
    path = path_dir / "eagle-live-placeholder.yaml"
    path.write_text(text, encoding="utf-8")
    try:
        with pytest.raises(ConfigError, match="placeholder"):
            load_config(path)
    finally:
        path.unlink(missing_ok=True)


def test_sessions_block_can_turn_enforcement_off(tmp_path):
    path = _write(
        tmp_path / "enforce.yaml",
        _base()
        + """
sessions:
  enforce: false
""",
    )
    loaded = load_config(path)
    assert loaded.sessions.enforce is False
    assert len(loaded.sessions.sessions) == 3


@pytest.mark.parametrize("start,end", [("10:00:00", "10:00:00"), ("11:00:00", "10:00:00")])
def test_sessions_reject_start_not_before_end(tmp_path, start, end):
    path = _write(
        tmp_path / "bounds.yaml",
        _base()
        + f"""
sessions:
  sessions:
    - start: "{start}"
      end: "{end}"
""",
    )
    with pytest.raises(ConfigError, match="start must be before end"):
        load_config(path)


def test_sessions_reject_overlaps(tmp_path):
    path = _write(
        tmp_path / "overlap.yaml",
        _base()
        + """
sessions:
  sessions:
    - start: "09:00:01"
      end: "10:30:00"
    - start: "10:30:00"
      end: "11:29:59"
""",
    )
    with pytest.raises(ConfigError, match="overlap"):
        load_config(path)


def test_sessions_accept_a_one_second_gap(tmp_path):
    path = _write(
        tmp_path / "gap.yaml",
        _base()
        + """
sessions:
  sessions:
    - start: "09:00:01"
      end: "10:14:59"
    - start: "10:15:00"
      end: "10:20:00"
""",
    )
    loaded = load_config(path)
    assert loaded.sessions.sessions[1].start.isoformat() == "10:15:00"


@pytest.mark.parametrize("day", ["monday", "Mon", "fri."])
def test_sessions_reject_bad_weekdays(tmp_path, day):
    path = _write(
        tmp_path / "day.yaml",
        _base()
        + f"""
sessions:
  weekdays: [{day}]
""",
    )
    with pytest.raises(ConfigError, match="weekday"):
        load_config(path)


def test_sessions_reject_bad_timezone(tmp_path):
    path = _write(
        tmp_path / "zone.yaml",
        _base()
        + """
sessions:
  timezone: "Not/AZone"
""",
    )
    with pytest.raises(ConfigError, match="timezone"):
        load_config(path)


def test_live_confirmed_accepts_real_looking_values(tmp_path):
    path = _write(
        tmp_path / "live.yaml",
        _base(mode="live", confirmed="true"),
    )
    loaded = load_config(path)
    assert loaded.mode == "live"
    assert loaded.live_trading_confirmed is True
