"""Per-instrument fees: formulas, Beijing close rule, net pnl, config."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from eagle.config import (
    ConfigError,
    FeesConfig,
    InstrumentFees,
    load_config,
    offline_config,
    zero_fees,
)
from eagle.engine import Engine
from eagle.execution import PaperExecutor
from eagle.fees import close_fee_kind, gfex_trading_date, leg_fee, net_pnl, spread_fees
from eagle.market import LegQuote
from eagle.storage import Storage
from eagle.strategy import LONG_HYDROXIDE, SHORT_HYDROXIDE, StrategyParams, trade_pnl

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config.example.yaml"
PARAMS = StrategyParams(0.85, 0.95, 0.90, 0.002)

# 15:59 UTC is 23:59 in Beijing. 16:01 UTC is 00:01 the next Beijing date.
BEFORE_BEIJING_MIDNIGHT = datetime(2026, 12, 8, 15, 59, tzinfo=UTC)
AFTER_BEIJING_MIDNIGHT = datetime(2026, 12, 8, 16, 1, tzinfo=UTC)
# Reverse pair: 16:01 UTC on the 7th and 15:59 UTC on the 8th are both Beijing Dec 8.
AFTER_PREVIOUS_MIDNIGHT = datetime(2026, 12, 7, 16, 1, tzinfo=UTC)
SAME_BEIJING_EVENING = datetime(2026, 12, 8, 15, 59, tzinfo=UTC)
SAME_DAY_OPEN = datetime(2026, 12, 8, 2, 0, tzinfo=UTC)
SAME_DAY_CLOSE = datetime(2026, 12, 8, 6, 0, tzinfo=UTC)


def _fixed() -> FeesConfig:
    return FeesConfig(
        hydroxide=InstrumentFees(
            mode="fixed",
            lot_size=1,
            open=3,
            close_today=1,
            close_overnight=4,
        ),
        carbonate=InstrumentFees(
            mode="fixed",
            lot_size=9,
            open=5,
            close_today=2,
            close_overnight=7,
        ),
    )


def _rate() -> FeesConfig:
    return FeesConfig(
        hydroxide=InstrumentFees(
            mode="rate",
            lot_size=1,
            open=0.0004,
            close_today=0.0001,
            close_overnight=0.0004,
        ),
        carbonate=InstrumentFees(
            mode="rate",
            lot_size=2,
            open=0.0004,
            close_today=0.0,
            close_overnight=0.0002,
        ),
    )


def test_fixed_fee_is_lots_times_fee_per_lot():
    assert leg_fee("fixed", 2, price=80000, lot_size=9, fee_value=3) == 6
    assert leg_fee("fixed", 2, price=1, lot_size=1, fee_value=0) == 0


def test_rate_fee_uses_price_and_lot_size():
    assert leg_fee("rate", 2, price=80000, lot_size=1, fee_value=0.0004) == 64
    assert leg_fee("rate", 2, price=100000, lot_size=2, fee_value=0.0004) == 160


def test_leg_fee_rejects_unknown_mode_and_bad_lots():
    with pytest.raises(ValueError, match="unknown fee mode"):
        leg_fee("percent", 1, 1, 1, 1)
    with pytest.raises(ValueError, match="lots"):
        leg_fee("fixed", 0, 1, 1, 1)
    with pytest.raises(ValueError, match="lots"):
        leg_fee("fixed", True, 1, 1, 1)


def test_instruments_can_use_different_modes():
    fees = FeesConfig(
        hydroxide=InstrumentFees(
            mode="fixed", lot_size=1, open=3, close_today=0, close_overnight=0
        ),
        carbonate=InstrumentFees(
            mode="rate", lot_size=2, open=0.0004, close_today=0, close_overnight=0
        ),
    )
    assert spread_fees(fees, "open", 2, 80000, 100000) == 166


def test_beijing_midnight_splits_one_utc_day():
    assert gfex_trading_date(BEFORE_BEIJING_MIDNIGHT) == date(2026, 12, 8)
    assert gfex_trading_date(AFTER_BEIJING_MIDNIGHT) == date(2026, 12, 9)
    assert close_fee_kind(BEFORE_BEIJING_MIDNIGHT, AFTER_BEIJING_MIDNIGHT) == "close_overnight"


def test_reverse_beijing_boundary_is_the_same_trading_day():
    assert gfex_trading_date(AFTER_PREVIOUS_MIDNIGHT) == date(2026, 12, 8)
    assert gfex_trading_date(SAME_BEIJING_EVENING) == date(2026, 12, 8)
    assert close_fee_kind(AFTER_PREVIOUS_MIDNIGHT, SAME_BEIJING_EVENING) == "close_today"


def test_naive_timestamp_is_rejected():
    with pytest.raises(ValueError, match="timezone-aware"):
        gfex_trading_date(datetime(2026, 12, 8, 15, 59))


def test_net_pnl_subtracts_both_fees():
    assert net_pnl(20000, 16, 6) == 19978


def _pair(hydroxide: float, carbonate: float = 100000) -> tuple[LegQuote, LegQuote]:
    return (
        LegQuote("KQ.m@GFEX.li", "GFEX.li2706", hydroxide),
        LegQuote("KQ.m@GFEX.lc", "GFEX.lc2609", carbonate),
    )


def _trade(tmp_path, fees: FeesConfig, moments: list[datetime], prices: list[float]) -> Storage:
    storage = Storage(tmp_path / "eagle.sqlite3")
    pending = iter(moments)
    engine = Engine(
        storage=storage,
        market=object(),
        executor=PaperExecutor(),
        params=PARAMS,
        lots=2,
        order_type="limit",
        clock=lambda: next(pending),
        enforce_sessions=False,
        fees=fees,
    )
    for price in prices:
        engine.step(*_pair(price))
    return storage


def _assert_round_trip(
    storage: Storage,
    fees: FeesConfig,
    open_ts: datetime,
    close_ts: datetime,
    entry: float,
    exit_price: float,
    side: str,
) -> None:
    opened, closed = storage.rows("trades")
    kind = close_fee_kind(open_ts, close_ts)
    open_fees = spread_fees(fees, "open", 2, entry, 100000)
    close_fees = spread_fees(fees, kind, 2, exit_price, 100000)
    gross = trade_pnl(side, 2, entry, 100000, exit_price, 100000)
    assert opened["event"] == "open"
    assert opened["side"] == side
    assert opened["pnl"] is None
    assert opened["fees"] == open_fees
    assert closed["event"] == "close"
    assert closed["fees"] == close_fees
    assert closed["pnl"] == net_pnl(gross, open_fees, close_fees)
    assert closed["pnl"] == gross - opened["fees"] - closed["fees"]


def test_fixed_overnight_close_nets_both_fees(tmp_path):
    fees = _fixed()
    storage = _trade(
        tmp_path,
        fees,
        [BEFORE_BEIJING_MIDNIGHT, AFTER_BEIJING_MIDNIGHT],
        [80000, 90000],
    )
    try:
        _assert_round_trip(
            storage,
            fees,
            BEFORE_BEIJING_MIDNIGHT,
            AFTER_BEIJING_MIDNIGHT,
            80000,
            90000,
            LONG_HYDROXIDE,
        )
    finally:
        storage.close()


def test_rate_same_beijing_day_across_utc_dates(tmp_path):
    fees = _rate()
    storage = _trade(
        tmp_path,
        fees,
        [AFTER_PREVIOUS_MIDNIGHT, SAME_BEIJING_EVENING],
        [80000, 90000],
    )
    try:
        opened, closed = storage.rows("trades")
        today = spread_fees(fees, "close_today", 2, 90000, 100000)
        overnight = spread_fees(fees, "close_overnight", 2, 90000, 100000)
        assert today != overnight
        assert closed["fees"] == today
        _assert_round_trip(
            storage,
            fees,
            AFTER_PREVIOUS_MIDNIGHT,
            SAME_BEIJING_EVENING,
            80000,
            90000,
            LONG_HYDROXIDE,
        )
        assert opened["fees"] == spread_fees(fees, "open", 2, 80000, 100000)
    finally:
        storage.close()


def test_fixed_same_day_short_nets_close_today(tmp_path):
    fees = _fixed()
    storage = _trade(tmp_path, fees, [SAME_DAY_OPEN, SAME_DAY_CLOSE], [96000, 90000])
    try:
        _assert_round_trip(
            storage,
            fees,
            SAME_DAY_OPEN,
            SAME_DAY_CLOSE,
            96000,
            90000,
            SHORT_HYDROXIDE,
        )
    finally:
        storage.close()


def test_close_uses_stored_open_fees(tmp_path):
    path = tmp_path / "eagle.sqlite3"
    storage = _trade(tmp_path, _fixed(), [SAME_DAY_OPEN], [80000])
    storage.close()
    reopened = Storage(path)
    engine = Engine(
        storage=reopened,
        market=object(),
        executor=PaperExecutor(),
        params=PARAMS,
        lots=2,
        order_type="limit",
        clock=lambda: SAME_DAY_CLOSE,
        enforce_sessions=False,
        fees=zero_fees(),
    )
    try:
        assert engine.position is not None
        assert engine.position.fees == 16
        assert engine.step(*_pair(90000)) == "close"
        closed = reopened.rows("trades")[-1]
        assert closed["fees"] == 0
        assert closed["pnl"] == 20000 - 16
    finally:
        reopened.close()


def test_engine_without_fees_argument_uses_sessions(tmp_path):
    loaded = load_config(EXAMPLE)
    storage = Storage(tmp_path / "eagle.sqlite3")
    when = datetime(2026, 12, 8, 2, 0, tzinfo=UTC)
    engine = Engine(
        storage=storage,
        market=object(),
        executor=PaperExecutor(),
        params=loaded.strategy_params(),
        lots=loaded.lots,
        order_type=loaded.order_type,
        clock=lambda: when,
        sessions=loaded.sessions,
        enforce_sessions=False,
    )
    try:
        assert engine.fees == loaded.fees
        assert engine.step(*_pair(80000)) == "open"
        assert engine.step(*_pair(90000)) == "close"
        opened, closed = storage.rows("trades")
        assert opened["fees"] == 144
        assert closed["fees"] == 0
        assert closed["pnl"] == 19856
        assert closed["pnl"] == 20000 - opened["fees"] - closed["fees"]
    finally:
        storage.close()


def test_offline_defaults_match_the_example():
    assert offline_config().fees == load_config(EXAMPLE).fees


def test_live_mode_rebuild_keeps_fees():
    from eagle.__main__ import _with_mode

    loaded = load_config(EXAMPLE)
    switched = _with_mode(loaded, "live")
    assert switched.mode == "live"
    assert switched.fees == loaded.fees
    assert switched.fees.hydroxide.open == 0.0004
    assert switched.fees.carbonate.close_overnight == 0.0004


def _write(path: Path, fees_body: str) -> Path:
    path.write_text(
        f"""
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
  db_path: "eagle.sqlite3"
{fees_body}
dashboard:
  poll_interval_seconds: 2
""",
        encoding="utf-8",
    )
    return path


_VALID_FEES = """
fees:
  hydroxide:
    mode: fixed
    lot_size: 1
    open: 1.5
    close_today: 0
    close_overnight: 2
  carbonate:
    mode: rate
    lot_size: 1
    open: 0.0004
    close_today: 0
    close_overnight: 0.0004
"""


def test_fees_block_loads(tmp_path):
    loaded = load_config(_write(tmp_path / "ok.yaml", _VALID_FEES))
    assert loaded.fees.hydroxide.mode == "fixed"
    assert loaded.fees.hydroxide.open == 1.5
    assert loaded.fees.carbonate.mode == "rate"
    assert loaded.fees.carbonate.lot_size == 1


def test_two_configs_keep_separate_fees(tmp_path):
    first = load_config(_write(tmp_path / "a.yaml", _VALID_FEES))
    second = load_config(
        _write(
            tmp_path / "b.yaml",
            _VALID_FEES.replace("open: 1.5", "open: 4"),
        )
    )
    assert first.fees.hydroxide.open == 1.5
    assert second.fees.hydroxide.open == 4


@pytest.mark.parametrize(
    ("body", "match"),
    [
        ("", "missing fees"),
        ("fees: {}\n", "hydroxide"),
        ("fees: []\n", "fees must be a mapping"),
        ("fees: null\n", "fees must not be null"),
        (
            """
fees:
  hydroxide:
    mode: fixed
    lot_size: 1
    open: 0
    close_today: 0
    close_overnight: 0
""",
            "carbonate",
        ),
        (
            """
fees:
  hydroxide:
    mode: no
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
""",
            "mode must be one of: fixed, rate",
        ),
        (
            """
fees:
  hydroxide:
    mode: fixed
    lot_size: 0
    open: 0
    close_today: 0
    close_overnight: 0
  carbonate:
    mode: fixed
    lot_size: 1
    open: 0
    close_today: 0
    close_overnight: 0
""",
            "lot_size must be greater than 0",
        ),
        (
            """
fees:
  hydroxide:
    mode: fixed
    lot_size: -1
    open: 0
    close_today: 0
    close_overnight: 0
  carbonate:
    mode: fixed
    lot_size: 1
    open: 0
    close_today: 0
    close_overnight: 0
""",
            "lot_size must be greater than 0",
        ),
        (
            """
fees:
  hydroxide:
    mode: rate
    lot_size: 1
    open: -0.0001
    close_today: 0
    close_overnight: 0
  carbonate:
    mode: rate
    lot_size: 1
    open: 0
    close_today: 0
    close_overnight: 0
""",
            "open must be >= 0",
        ),
        (
            """
fees:
  hydroxide:
    mode: fixed
    lot_size: 1
    open: 0
    close_today: -1
    close_overnight: 0
  carbonate:
    mode: fixed
    lot_size: 1
    open: 0
    close_today: 0
    close_overnight: 0
""",
            "close_today must be >= 0",
        ),
        (
            """
fees:
  hydroxide:
    mode: fixed
    lot_size: 1
    open: 0
    close_today: 0
  carbonate:
    mode: fixed
    lot_size: 1
    open: 0
    close_today: 0
    close_overnight: 0
""",
            "close_overnight",
        ),
        (
            """
fees:
  hydroxide:
    mode: fixed
    lot_size: 1
    open: 0
    close_today: 0
    close_overnight: 0
    rebate: 1
  carbonate:
    mode: fixed
    lot_size: 1
    open: 0
    close_today: 0
    close_overnight: 0
""",
            "unknown key",
        ),
        (
            """
fees:
  gold:
    mode: fixed
    lot_size: 1
    open: 0
    close_today: 0
    close_overnight: 0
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
""",
            "unknown key",
        ),
    ],
)
def test_fees_config_rejects_bad_values(tmp_path, body, match):
    with pytest.raises(ConfigError, match=match):
        load_config(_write(tmp_path / "bad.yaml", body))
