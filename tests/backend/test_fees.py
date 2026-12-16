"""Per-instrument fees: formulas, Beijing close rule, net pnl, config."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from tests.backend.support import prime

from eagle.config import (
    ConfigError,
    ContractLeg,
    ContractPair,
    FeesConfig,
    InstrumentFees,
    LegFees,
    PriceRatio,
    load_config,
    offline_config,
)
from eagle.engine import Engine
from eagle.execution import PaperExecutor
from eagle.fees import close_fee_kind, gfex_trading_date, leg_fee, net_pnl, pair_fees, spread_fees
from eagle.market import LegQuote
from eagle.sessions import SessionsConfig
from eagle.storage import Storage
from eagle.strategy import LONG_LEADING, SHORT_LEADING, pair_pnl

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config.example.yaml"
PAIR_NAME = "lithium hydroxide / lithium carbonate"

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


def _as_leg(spec: InstrumentFees) -> LegFees:
    return LegFees(spec.mode, spec.lot_size, 1, spec.open, spec.close_today, spec.close_overnight)


def _contract(fees: FeesConfig) -> ContractPair:
    return ContractPair(
        name=PAIR_NAME,
        leading_leg=ContractLeg("KQ.m@GFEX.li", 2, _as_leg(fees.hydroxide)),
        trailing_leg=ContractLeg("KQ.m@GFEX.lc", 2, _as_leg(fees.carbonate)),
        price_ratio=PriceRatio(0.85, 0.95, 0.90, 0.002),
        sessions=SessionsConfig(),
    )


def _quotes(leading: float, trailing: float = 100000) -> dict[str, LegQuote]:
    return {
        "KQ.m@GFEX.li": LegQuote("KQ.m@GFEX.li", "GFEX.li2706", leading),
        "KQ.m@GFEX.lc": LegQuote("KQ.m@GFEX.lc", "GFEX.lc2609", trailing),
    }


def _trade(tmp_path, fees: FeesConfig, moments: list[datetime], prices: list[float]) -> Storage:
    storage = Storage(tmp_path / "eagle.sqlite3")
    pending = iter(moments)
    spec = _contract(fees)
    side = "long" if prices[0] / 100000 < spec.price_ratio.open_low else "short"
    engine = Engine(
        storage=storage,
        market=object(),
        executor=PaperExecutor(),
        pairs=(spec,),
        order_type="limit",
        clock=lambda: next(pending),
        **prime(storage, spec, side),
    )
    for price in prices:
        engine.step(_quotes(price))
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
    spec = _contract(fees)
    open_fees = pair_fees(
        spec.leading_leg.fees,
        spec.trailing_leg.fees,
        "open",
        2,
        2,
        entry,
        100000,
    )
    close_fees = pair_fees(
        spec.leading_leg.fees,
        spec.trailing_leg.fees,
        kind,
        2,
        2,
        exit_price,
        100000,
    )
    gross = pair_pnl(
        side,
        2,
        2,
        spec.leading_leg.fees.lot_size,
        spec.trailing_leg.fees.lot_size,
        entry,
        100000,
        exit_price,
        100000,
    )
    assert opened["event"] == "open"
    assert opened["side"] == side
    assert opened["pnl"] is None
    assert opened["fees"] == open_fees
    assert closed["event"] == "close"
    assert closed["fees"] == close_fees
    assert closed["pnl"] == net_pnl(gross, open_fees, close_fees)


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
            LONG_LEADING,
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
        spec = _contract(fees)
        today = pair_fees(
            spec.leading_leg.fees, spec.trailing_leg.fees, "close_today", 2, 2, 90000, 100000
        )
        overnight = pair_fees(
            spec.leading_leg.fees, spec.trailing_leg.fees, "close_overnight", 2, 2, 90000, 100000
        )
        assert today != overnight
        assert closed["fees"] == today
        _assert_round_trip(
            storage,
            fees,
            AFTER_PREVIOUS_MIDNIGHT,
            SAME_BEIJING_EVENING,
            80000,
            90000,
            LONG_LEADING,
        )
        assert opened["fees"] == pair_fees(
            spec.leading_leg.fees, spec.trailing_leg.fees, "open", 2, 2, 80000, 100000
        )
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
            SHORT_LEADING,
        )
    finally:
        storage.close()


def test_close_uses_stored_open_fees(tmp_path):
    path = tmp_path / "eagle.sqlite3"
    storage = _trade(tmp_path, _fixed(), [SAME_DAY_OPEN], [80000])
    storage.close()
    reopened = Storage(path)
    flat = InstrumentFees(mode="fixed", lot_size=1, open=0, close_today=0, close_overnight=0)
    zero = FeesConfig(hydroxide=flat, carbonate=flat)
    engine = Engine(
        storage=reopened,
        market=object(),
        executor=PaperExecutor(),
        pairs=(_contract(zero),),
        order_type="limit",
        clock=lambda: SAME_DAY_CLOSE,
    )
    try:
        assert engine.position_for(PAIR_NAME) is not None
        assert engine.position_for(PAIR_NAME).fees == 16
        assert engine.step(_quotes(90000))[PAIR_NAME] == "close"
        closed = reopened.rows("trades")[-1]
        assert closed["fees"] == 0
        assert closed["pnl"] == 20000 - 16
    finally:
        reopened.close()


def test_example_pair_fees_are_used_on_open_and_close(tmp_path):
    loaded = load_config(EXAMPLE)
    lithium = loaded.contract_pairs[0]
    storage = Storage(tmp_path / "eagle.sqlite3")
    when = datetime(2026, 12, 8, 2, 0, tzinfo=UTC)
    engine = Engine(
        storage=storage,
        market=object(),
        executor=PaperExecutor(),
        pairs=(lithium,),
        order_type=loaded.order_type,
        clock=lambda: when,
        **prime(storage, lithium, "long"),
    )

    def _at(symbol: str, price: float) -> LegQuote:
        return LegQuote(symbol, symbol, price)

    quotes = {
        lithium.leading_leg.symbol: _at(lithium.leading_leg.symbol, 80000),
        lithium.trailing_leg.symbol: _at(lithium.trailing_leg.symbol, 100000),
    }
    close_quotes = {
        lithium.leading_leg.symbol: _at(lithium.leading_leg.symbol, 90000),
        lithium.trailing_leg.symbol: _at(lithium.trailing_leg.symbol, 100000),
    }
    try:
        assert engine.step(quotes)[lithium.name] == "open"
        assert engine.step(close_quotes)[lithium.name] == "close"
        opened, closed = storage.rows("trades")
        open_fees = pair_fees(
            lithium.leading_leg.fees,
            lithium.trailing_leg.fees,
            "open",
            2,
            2,
            80000,
            100000,
        )
        close_fees = pair_fees(
            lithium.leading_leg.fees,
            lithium.trailing_leg.fees,
            "close_today",
            2,
            2,
            90000,
            100000,
        )
        gross = pair_pnl(LONG_LEADING, 2, 2, 1, 1, 80000, 100000, 90000, 100000)
        assert opened["fees"] == open_fees
        assert closed["fees"] == close_fees
        assert closed["pnl"] == gross - open_fees - close_fees
    finally:
        storage.close()


def test_offline_defaults_match_the_example():
    builtin = offline_config().contract_pairs
    loaded = load_config(EXAMPLE).contract_pairs
    assert [pair.name for pair in builtin] == [pair.name for pair in loaded]
    for left, right in zip(builtin, loaded, strict=True):
        assert left.leading_leg.symbol == right.leading_leg.symbol
        assert left.trailing_leg.symbol == right.trailing_leg.symbol
        assert left.leading_leg.lots == right.leading_leg.lots
        assert left.trailing_leg.lots == right.trailing_leg.lots
        assert left.leading_leg.fees == right.leading_leg.fees
        assert left.trailing_leg.fees == right.trailing_leg.fees
        assert left.price_ratio == right.price_ratio


def test_live_mode_rebuild_keeps_pairs():
    from eagle.__main__ import _with_mode

    loaded = load_config(EXAMPLE)
    switched = _with_mode(loaded, "live")
    assert switched.mode == "live"
    assert switched.contract_pairs == loaded.contract_pairs
    assert switched.period_short == loaded.period_short
    assert switched.period_long == loaded.period_long
    by_name = {pair.name: pair for pair in switched.contract_pairs}
    lithium = by_name["Lithium(GFEX.li2706/GFEX.lc2705)"]
    silicon = by_name["Silicon(GFEX.ps2702/GFEX.si2702)"]
    gold = by_name["Gold(SHFE.au2704/SHFE.au2702)"]
    assert lithium.leading_leg.fees.open == 0.0001
    assert silicon.trailing_leg.fees.close_overnight == 0.00015
    assert gold.trailing_leg.fees.close_overnight == 20


def _write(path: Path, leading_fees: str) -> Path:
    path.write_text(
        f"""
tqsdk:
  user: "user"
  password: "secret"
broker:
  broker_id: "H海通期货"
  account_id: "1"
  password: "secret"
storage:
  db_path: "eagle.sqlite3"
contract_pairs:
  - name: "lithium hydroxide / lithium carbonate"
    leading_leg:
      symbol: "GFEX.li2706"
      lots: 2
      fees:
{leading_fees}
    trailing_leg:
      symbol: "GFEX.lc2705"
      lots: 2
      fees:
        mode: rate
        lot_size: 1
        tick_size: 1
        open: 0.0004
        close_today: 0
        close_overnight: 0.0004
    price_ratio:
      open_low: 0.85
      open_high: 0.95
      close_target: 0.90
      close_tolerance: 0.002
""",
        encoding="utf-8",
    )
    return path


_VALID_LEADING = """
        mode: fixed
        lot_size: 1
        tick_size: 1
        open: 1.5
        close_today: 0
        close_overnight: 2
"""


def test_leg_fees_block_loads(tmp_path):
    loaded = load_config(_write(tmp_path / "ok.yaml", _VALID_LEADING))
    fees = loaded.contract_pairs[0].leading_leg.fees
    assert fees.mode == "fixed"
    assert fees.open == 1.5
    assert fees.tick_size == 1
    assert loaded.contract_pairs[0].trailing_leg.fees.mode == "rate"


def test_two_configs_keep_separate_fees(tmp_path):
    first = load_config(_write(tmp_path / "a.yaml", _VALID_LEADING))
    edited = _VALID_LEADING.replace("open: 1.5", "open: 4")
    second = load_config(_write(tmp_path / "b.yaml", edited))
    assert first.contract_pairs[0].leading_leg.fees.open == 1.5
    assert second.contract_pairs[0].leading_leg.fees.open == 4


@pytest.mark.parametrize(
    ("body", "match"),
    [
        ("", "must not be null"),
        (
            """
        mode: no
        lot_size: 1
        tick_size: 1
        open: 0
        close_today: 0
        close_overnight: 0
""",
            "must be one of: fixed, rate",
        ),
        (
            """
        mode: fixed
        lot_size: 0
        tick_size: 1
        open: 0
        close_today: 0
        close_overnight: 0
""",
            "lot_size must be greater than 0",
        ),
        (
            """
        mode: fixed
        lot_size: 1
        tick_size: 0
        open: 0
        close_today: 0
        close_overnight: 0
""",
            "tick_size must be greater than 0",
        ),
        (
            """
        mode: rate
        lot_size: 1
        tick_size: 1
        open: -0.0001
        close_today: 0
        close_overnight: 0
""",
            "open must be >= 0",
        ),
        (
            """
        mode: fixed
        lot_size: 1
        tick_size: 1
        open: 0
        close_today: 0
""",
            "close_overnight",
        ),
        (
            """
        mode: fixed
        lot_size: 1
        tick_size: 1
        open: 0
        close_today: 0
        close_overnight: 0
        rebate: 1
""",
            "unknown key",
        ),
    ],
)
def test_leg_fees_reject_bad_values(tmp_path, body, match):
    with pytest.raises(ConfigError, match=match):
        load_config(_write(tmp_path / "bad.yaml", body))
