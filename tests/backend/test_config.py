"""Config loading and validation."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from tests.backend.support import engine_config

from eagle.config import ConfigError, load_config, load_contract_pairs

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config.example.yaml"


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_example_config_loads_boyds_pairs():
    loaded = load_config(EXAMPLE)
    assert loaded.mode == "sim"
    assert loaded.live_trading_confirmed is False
    assert loaded.poll_interval_seconds == 4
    assert loaded.order_type == "limit"
    assert loaded.period_short == 13
    assert loaded.period_long == 34
    assert loaded.db_path == "eagle.sqlite3"
    assert loaded.tqsdk.user == "YOUR_TQ_USER"
    assert "YOUR_" in loaded.tqsdk.password
    assert loaded.sessions.enforce is True
    assert loaded.sessions.timezone == "Asia/Shanghai"
    assert tuple(loaded.sessions.weekdays) == ("mon", "tue", "wed", "thu", "fri")
    windows = [
        (window.start.isoformat(), window.end.isoformat()) for window in loaded.sessions.sessions
    ]
    day = [
        ("09:00:00", "10:15:00"),
        ("10:30:00", "11:30:00"),
        ("13:30:00", "15:00:00"),
    ]
    assert windows == day
    lithium_name = "Lithium(GFEX.li2706/GFEX.lc2705)"
    silicon_name = "Silicon(GFEX.ps2702/GFEX.si2702)"
    gold_name = "Gold(SHFE.au2704/SHFE.au2702)"
    silver_name = "Silver(SHFE.ag2704/SHFE.ag2702)"
    assert [pair.name for pair in loaded.contract_pairs] == [
        lithium_name,
        silicon_name,
        gold_name,
        silver_name,
    ]
    lithium, silicon, gold, silver = loaded.contract_pairs
    assert lithium.sessions is loaded.sessions
    assert silicon.sessions is loaded.sessions
    assert lithium.leading_leg.symbol == "GFEX.li2706"
    assert lithium.trailing_leg.symbol == "GFEX.lc2705"
    assert lithium.leading_leg.lots == lithium.trailing_leg.lots == 2
    assert lithium.leading_leg.fees.mode == "rate"
    assert lithium.leading_leg.fees.lot_size == 1
    assert lithium.leading_leg.fees.tick_size == 20
    assert lithium.leading_leg.fees.open == 0.0001
    assert lithium.leading_leg.fees.close_today == 0.0001
    assert lithium.leading_leg.fees.close_overnight == 0.0001
    assert lithium.trailing_leg.fees.open == 0.00008
    assert lithium.trailing_leg.fees.close_today == 0.00008
    assert lithium.trailing_leg.fees.close_overnight == 0.00008
    assert lithium.price_ratio.open_low == 0.8802
    assert lithium.price_ratio.open_high == 0.9202
    assert lithium.price_ratio.close_target == 0.9002
    assert lithium.price_ratio.close_tolerance == 0.0002
    assert silicon.leading_leg.symbol == "GFEX.ps2702"
    assert silicon.trailing_leg.symbol == "GFEX.si2702"
    assert silicon.leading_leg.lots == 5
    assert silicon.trailing_leg.lots == 11
    assert silicon.leading_leg.fees.mode == "rate"
    assert silicon.leading_leg.fees.lot_size == 3
    assert silicon.leading_leg.fees.tick_size == 5
    assert silicon.leading_leg.fees.open == 0.0001
    assert silicon.leading_leg.fees.close_today == 0.00025
    assert silicon.leading_leg.fees.close_overnight == 0.0001
    assert silicon.trailing_leg.fees.mode == "rate"
    assert silicon.trailing_leg.fees.lot_size == 5
    assert silicon.trailing_leg.fees.tick_size == 5
    assert silicon.trailing_leg.fees.open == 0.00015
    assert silicon.trailing_leg.fees.close_today == 0.00015
    assert silicon.trailing_leg.fees.close_overnight == 0.00015
    assert silicon.price_ratio.open_low == 3.5
    assert silicon.price_ratio.open_high == 7.5
    assert silicon.price_ratio.close_target == 5.5
    assert silicon.price_ratio.close_tolerance == 0.001
    assert gold.leading_leg.symbol == "SHFE.au2704"
    assert gold.trailing_leg.symbol == "SHFE.au2702"
    assert gold.leading_leg.lots == 1
    assert gold.trailing_leg.lots == 1
    assert gold.leading_leg.fees.mode == "fixed"
    assert gold.leading_leg.fees.lot_size == 1000
    assert gold.leading_leg.fees.tick_size == 0.02
    assert gold.leading_leg.fees.open == 20
    assert gold.trailing_leg.fees.close_overnight == 20
    assert gold.price_ratio.open_low == 0.995
    assert gold.price_ratio.open_high == 1.0075
    assert gold.price_ratio.close_target == 1.0025
    assert gold.price_ratio.close_tolerance == 0.0001
    assert silver.leading_leg.symbol == "SHFE.ag2704"
    assert silver.trailing_leg.symbol == "SHFE.ag2702"
    assert silver.leading_leg.lots == silver.trailing_leg.lots == 1
    assert silver.leading_leg.fees.mode == "rate"
    assert silver.leading_leg.fees.lot_size == 15
    assert silver.leading_leg.fees.tick_size == 1
    assert silver.leading_leg.fees.open == 0.00005
    assert silver.leading_leg.fees.close_today == 0.00005
    assert silver.leading_leg.fees.close_overnight == 0.00005
    assert silver.trailing_leg.fees == silver.leading_leg.fees
    assert silver.price_ratio.open_low == 0.995
    assert silver.price_ratio.open_high == 1.0075
    assert silver.price_ratio.close_target == 1.0025
    assert silver.price_ratio.close_tolerance == 0.0001
    night = day + [("21:00:00", "02:30:00")]
    assert gold.sessions is not loaded.sessions
    assert silver.sessions is not loaded.sessions
    gold_windows = [
        (window.start.isoformat(), window.end.isoformat()) for window in gold.sessions.sessions
    ]
    silver_windows = [
        (window.start.isoformat(), window.end.isoformat()) for window in silver.sessions.sessions
    ]
    assert gold_windows == night
    assert silver_windows == night
    assert tuple(gold.sessions.weekdays) == ("mon", "tue", "wed", "thu", "fri")
    assert tuple(silver.sessions.weekdays) == ("mon", "tue", "wed", "thu", "fri")
    assert gold.sessions.enforce is True
    assert silver.sessions.enforce is True
    again = load_contract_pairs(EXAMPLE)
    assert [pair.name for pair in again] == [pair.name for pair in loaded.contract_pairs]


def test_kq_main_symbol_is_accepted(tmp_path):
    path = _write(tmp_path / "kq.yaml", engine_config())
    loaded = load_config(path)
    assert loaded.contract_pairs[0].leading_leg.symbol == "KQ.m@GFEX.li"
    assert loaded.contract_pairs[0].trailing_leg.symbol == "KQ.m@GFEX.lc"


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
storage:
  db_path: "ticks.sqlite3"
dashboard:
  poll_interval_seconds: 9
  theme: "dark"
contract_pairs:
  - name: "lithium hydroxide / lithium carbonate"
    leading_leg:
      symbol: "GFEX.li2706"
      lots: 2
      fees:
        mode: rate
        lot_size: 1
        tick_size: 20
        open: 0.0001
        close_today: 0.0001
        close_overnight: 0.0001
    trailing_leg:
      symbol: "GFEX.lc2705"
      lots: 2
      fees:
        mode: rate
        lot_size: 1
        tick_size: 20
        open: 0.00008
        close_today: 0.00008
        close_overnight: 0.00008
    price_ratio:
      open_low: 0.8852
      open_high: 0.9158
      close_target: 0.9002
      close_tolerance: 0.0002
""",
    )
    loaded = load_config(path)
    assert loaded.mode == "sim"
    assert loaded.live_trading_confirmed is False
    assert loaded.order_type == "limit"
    assert loaded.poll_interval_seconds == 5
    assert loaded.period_short == 13
    assert loaded.period_long == 34
    assert loaded.contract_pairs[0].price_ratio.close_target == 0.9002
    assert not hasattr(loaded, "dashboard")
    assert loaded.sessions.enforce is True
    assert len(loaded.sessions.sessions) == 3
    assert loaded.contract_pairs[0].sessions == loaded.sessions


def test_load_contract_pairs_ignores_unknown_top_level_keys(tmp_path):
    text = engine_config(extra="contracts:\n  hydroxide_symbol: GFEX.li2706\n")
    path = _write(tmp_path / "extra-pairs.yaml", text)
    pairs = load_contract_pairs(path)
    assert pairs[0].name == "lithium hydroxide / lithium carbonate"
    with pytest.raises(ConfigError, match="unknown keys: contracts"):
        load_config(path)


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
    path = _write(tmp_path / "extra.yaml", engine_config(extra="account: 1\n"))
    with pytest.raises(ConfigError, match="unknown keys"):
        load_config(path)


def _without_pairs() -> str:
    text = engine_config()
    start = text.index("contract_pairs:")
    return text[:start]


@pytest.mark.parametrize(
    ("text", "match"),
    [
        (_without_pairs(), "missing contract_pairs"),
        (engine_config(pairs="  name: plain\n"), "contract_pairs must be a list"),
        (
            _without_pairs() + "contract_pairs: []\n",
            "contract_pairs must not be empty",
        ),
    ],
)
def test_contract_pairs_presence(tmp_path, text, match):
    path = _write(tmp_path / "shape.yaml", text)
    with pytest.raises(ConfigError, match=match):
        load_config(path)


def test_contract_pair_errors_use_the_contract_messages(tmp_path):
    cases = [
        (
            engine_config().replace(
                'name: "lithium hydroxide / lithium carbonate"',
                'name: "   "',
            ),
            "contract_pairs[0].name must be a non-empty string",
        ),
        (
            engine_config()
            + """
  - name: "lithium hydroxide / lithium carbonate"
    leading_leg:
      symbol: "SHFE.au2704"
      lots: 1
      fees:
        mode: fixed
        lot_size: 1
        tick_size: 1
        open: 0
        close_today: 0
        close_overnight: 0
    trailing_leg:
      symbol: "SHFE.au2702"
      lots: 1
      fees:
        mode: fixed
        lot_size: 1
        tick_size: 1
        open: 0
        close_today: 0
        close_overnight: 0
    price_ratio:
      open_low: 0.9
      open_high: 1.1
      close_target: 1
      close_tolerance: 0
""",
            "duplicate contract pair name: lithium hydroxide / lithium carbonate",
        ),
        (
            engine_config().replace("open_high: 0.95", "open_high: 0.85"),
            "contract_pairs[lithium hydroxide / lithium carbonate].price_ratio.open_high "
            "must be greater than open_low",
        ),
        (
            engine_config().replace("lots: 2", "lots: true", 1),
            "contract_pairs[lithium hydroxide / lithium carbonate].leading_leg.lots "
            "must be an integer",
        ),
        (
            engine_config().replace("lots: 2", "lots: 0", 1),
            "contract_pairs[lithium hydroxide / lithium carbonate].leading_leg.lots must be >= 1",
        ),
        (
            engine_config().replace('symbol: "KQ.m@GFEX.lc"', 'symbol: "KQ.m@GFEX.li"'),
            "contract_pairs[lithium hydroxide / lithium carbonate].leading_leg.symbol "
            "and trailing_leg.symbol must be different",
        ),
    ]
    for index, (text, match) in enumerate(cases):
        path = _write(tmp_path / f"bad-{index}.yaml", text)
        with pytest.raises(ConfigError, match=re.escape(match)):
            load_config(path)


def test_duplicate_symbol_across_pairs(tmp_path):
    text = engine_config(
        pairs="""
  - name: "one"
    leading_leg:
      symbol: "GFEX.li2706"
      lots: 1
      fees: {mode: fixed, lot_size: 1, tick_size: 1, open: 0, close_today: 0, close_overnight: 0}
    trailing_leg:
      symbol: "GFEX.lc2705"
      lots: 1
      fees: {mode: fixed, lot_size: 1, tick_size: 1, open: 0, close_today: 0, close_overnight: 0}
    price_ratio: {open_low: 0.8, open_high: 0.9, close_target: 0.85, close_tolerance: 0}
  - name: "two"
    leading_leg:
      symbol: "GFEX.li2706"
      lots: 1
      fees: {mode: fixed, lot_size: 1, tick_size: 1, open: 0, close_today: 0, close_overnight: 0}
    trailing_leg:
      symbol: "SHFE.au2702"
      lots: 1
      fees: {mode: fixed, lot_size: 1, tick_size: 1, open: 0, close_today: 0, close_overnight: 0}
    price_ratio: {open_low: 0.8, open_high: 0.9, close_target: 0.85, close_tolerance: 0}
"""
    )
    path = _write(tmp_path / "dup.yaml", text)
    with pytest.raises(ConfigError, match="duplicate symbol: GFEX.li2706"):
        load_config(path)


def test_dropped_keys_are_unknown(tmp_path):
    text = engine_config(extra="lots: 2\nlce:\n  open_low: 0.8\nfees:\n  hydroxide: {}\n")
    path = _write(tmp_path / "old.yaml", text)
    with pytest.raises(ConfigError, match="unknown keys: fees, lce, lots"):
        load_config(path)


def test_confirmed_must_be_a_bool(tmp_path):
    path = _write(tmp_path / "bool.yaml", engine_config(confirmed='"false"'))
    with pytest.raises(ConfigError, match="live_trading_confirmed"):
        load_config(path)


def test_missing_broker_password(tmp_path):
    text = engine_config().replace('  password: "broker-password"\n', "", 1)
    path = _write(tmp_path / "missing.yaml", text)
    with pytest.raises(ConfigError, match="broker.password"):
        load_config(path)


def test_live_confirmed_rejects_placeholders():
    text = EXAMPLE.read_text(encoding="utf-8")
    text = text.replace("mode: sim", "mode: live", 1).replace(
        "live_trading_confirmed: false",
        "live_trading_confirmed: true",
        1,
    )
    path = Path("/tmp") / "eagle-live-placeholder.yaml"
    path.write_text(text, encoding="utf-8")
    try:
        with pytest.raises(ConfigError, match="placeholder"):
            load_config(path)
    finally:
        path.unlink(missing_ok=True)


def test_sessions_block_can_turn_enforcement_off(tmp_path):
    path = _write(tmp_path / "enforce.yaml", engine_config(extra="sessions:\n  enforce: false\n"))
    loaded = load_config(path)
    assert loaded.sessions.enforce is False
    assert loaded.contract_pairs[0].sessions.enforce is False
    assert len(loaded.sessions.sessions) == 3


def test_sessions_reject_equal_bounds(tmp_path):
    path = _write(
        tmp_path / "bounds.yaml",
        engine_config(
            extra="""
sessions:
  sessions:
    - start: "10:00:00"
      end: "10:00:00"
"""
        ),
    )
    with pytest.raises(ConfigError, match="start must not equal end"):
        load_config(path)


def test_overnight_window_is_accepted(tmp_path):
    path = _write(
        tmp_path / "night.yaml",
        engine_config(
            extra="""
sessions:
  sessions:
    - start: "21:00:00"
      end: "02:30:00"
"""
        ),
    )
    loaded = load_config(path)
    window = loaded.sessions.sessions[0]
    assert window.start.isoformat() == "21:00:00"
    assert window.end.isoformat() == "02:30:00"


def test_sessions_reject_overlaps(tmp_path):
    path = _write(
        tmp_path / "overlap.yaml",
        engine_config(
            extra="""
sessions:
  sessions:
    - start: "09:00:01"
      end: "10:30:00"
    - start: "10:30:00"
      end: "11:29:59"
"""
        ),
    )
    with pytest.raises(ConfigError, match="overlap"):
        load_config(path)


def test_overnight_window_overlaps_a_morning_start(tmp_path):
    path = _write(
        tmp_path / "night-overlap.yaml",
        engine_config(
            extra="""
sessions:
  sessions:
    - start: "21:00:00"
      end: "02:30:00"
    - start: "02:30:00"
      end: "09:00:00"
"""
        ),
    )
    with pytest.raises(ConfigError, match="overlap"):
        load_config(path)


def test_sessions_accept_a_one_second_gap(tmp_path):
    path = _write(
        tmp_path / "gap.yaml",
        engine_config(
            extra="""
sessions:
  sessions:
    - start: "09:00:01"
      end: "10:14:59"
    - start: "10:15:00"
      end: "10:20:00"
"""
        ),
    )
    loaded = load_config(path)
    assert loaded.sessions.sessions[1].start.isoformat() == "10:15:00"


@pytest.mark.parametrize("day", ["monday", "Mon", "fri."])
def test_sessions_reject_bad_weekdays(tmp_path, day):
    path = _write(
        tmp_path / "day.yaml",
        engine_config(extra=f"sessions:\n  weekdays: [{day}]\n"),
    )
    with pytest.raises(ConfigError, match="weekday"):
        load_config(path)


def test_sessions_reject_bad_timezone(tmp_path):
    path = _write(
        tmp_path / "zone.yaml",
        engine_config(extra='sessions:\n  timezone: "Not/AZone"\n'),
    )
    with pytest.raises(ConfigError, match="timezone"):
        load_config(path)


def test_live_confirmed_accepts_real_looking_values(tmp_path):
    path = _write(tmp_path / "live.yaml", engine_config(mode="live", confirmed="true"))
    loaded = load_config(path)
    assert loaded.mode == "live"
    assert loaded.live_trading_confirmed is True
