"""Moving-average open rule. Close rules are the ones already in decide."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.backend.support import engine_config, pair

from eagle.config import ConfigError, load_config, offline_config
from eagle.engine import Engine, run_offline_session
from eagle.execution import PaperExecutor
from eagle.market import LegQuote
from eagle.storage import Storage
from eagle.strategy import (
    CLOSE,
    HOLD,
    LONG_LEADING,
    OPEN,
    SHORT_LEADING,
    StrategyParams,
    decide,
)

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config.example.yaml"
NAME = "lithium hydroxide / lithium carbonate"
WHEN = datetime(2026, 12, 15, 2, 0, tzinfo=UTC)
PARAMS = StrategyParams(open_low=0.85, open_high=0.95, close_target=0.90, close_tolerance=0.002)


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def _quote(symbol: str, price: float) -> LegQuote:
    return LegQuote(symbol, symbol, price)


def _quotes(leading: float, trailing: float = 100000.0, spec=None) -> dict[str, LegQuote]:
    spec = pair() if spec is None else spec
    return {
        spec.leading_leg.symbol: _quote(spec.leading_leg.symbol, leading),
        spec.trailing_leg.symbol: _quote(spec.trailing_leg.symbol, trailing),
    }


def _flat(
    ratio: float,
    ratios: list[float],
    *,
    short: int = 2,
    long: int = 4,
    params: StrategyParams = PARAMS,
):
    return decide("flat", ratio, params, ratios, period_short=short, period_long=long)


def _seed(storage: Storage, spec, ratios: list[float], *, day: str = "2026-12-01") -> None:
    for index, ratio in enumerate(ratios):
        storage.insert_tick(
            ts=f"{day}T00:{index:02d}:00+00:00",
            pair=spec.name,
            leading_symbol=spec.leading_leg.symbol,
            trailing_symbol=spec.trailing_leg.symbol,
            leading_price=100000.0,
            trailing_price=100000.0,
            ratio=ratio,
        )
    storage.commit()


def _start(tmp_path, *, short: int, long: int, ratios: list[float] | None = None, spec=None):
    spec = pair() if spec is None else spec
    storage = Storage(tmp_path / "eagle.sqlite3")
    if ratios:
        _seed(storage, spec, ratios)
    engine = Engine(
        storage=storage,
        market=object(),
        executor=PaperExecutor(),
        pairs=(spec,),
        order_type="limit",
        clock=lambda: WHEN,
        period_short=short,
        period_long=long,
    )
    return storage, engine, spec


def test_long_leading_opens_when_ratio_and_both_averages_are_below_open_low(tmp_path):
    storage, engine, spec = _start(tmp_path, short=2, long=4, ratios=[0.5, 0.625, 0.75])
    try:
        assert engine.step(_quotes(65000, 80000, spec))[NAME] == "open"
        assert engine.position_for(NAME).side == LONG_LEADING
        orders = [(row["leg"], row["direction"], row["offset"]) for row in storage.rows("orders")]
        assert orders == [
            ("leading", "BUY", "OPEN"),
            ("trailing", "SELL", "OPEN"),
        ]
        assert engine._ratios[NAME] == [0.5, 0.625, 0.75, 0.8125]
    finally:
        storage.close()


def test_short_leading_opens_when_ratio_and_both_averages_are_above_open_high(tmp_path):
    storage, engine, spec = _start(tmp_path, short=2, long=4, ratios=[1.25, 1.125, 1.0])
    try:
        assert engine.step(_quotes(77500, 80000, spec))[NAME] == "open"
        assert engine.position_for(NAME).side == SHORT_LEADING
        orders = [(row["leg"], row["direction"], row["offset"]) for row in storage.rows("orders")]
        assert orders == [
            ("leading", "SELL", "OPEN"),
            ("trailing", "BUY", "OPEN"),
        ]
    finally:
        storage.close()


def test_long_open_holds_when_price_equals_open_low():
    # Rising into the bound: both averages are below it and the short average
    # is above the long average. Equality of the ratio itself blocks the open.
    series = [0.70, 0.75, 0.80, 0.85]
    assert _flat(0.85, series).action == HOLD
    assert _flat(0.85, series).side is None


def test_long_open_holds_when_short_average_equals_open_low():
    # price 0.80 < 0.85, long average 0.675 < 0.85, short average is exactly 0.85.
    series = [0.50, 0.50, 0.90, 0.80]
    assert _flat(0.80, series).action == HOLD


def test_long_open_holds_when_long_average_equals_open_low():
    # price 0.70 and the short average 0.70 are below 0.85. The long average
    # is exactly 0.85. A short average below the bound cannot also sit strictly
    # above a long average that is on the bound, so the cross fails with it.
    series = [1.0, 1.0, 0.70, 0.70]
    decision = _flat(0.70, series)
    assert decision.action == HOLD
    assert decision.side is None


def test_long_open_holds_when_moving_averages_are_equal():
    series = [0.80, 0.80, 0.80, 0.80]
    assert _flat(0.80, series).action == HOLD


def test_short_open_holds_when_price_equals_open_high():
    series = [1.10, 1.05, 1.00, 0.95]
    assert _flat(0.95, series).action == HOLD


def test_short_open_holds_when_short_average_equals_open_high():
    # price 1.00 > 0.95, long average 1.175 > 0.95, short average is exactly 0.95.
    series = [1.40, 1.40, 0.90, 1.00]
    assert _flat(1.00, series).action == HOLD


def test_short_open_holds_when_long_average_equals_open_high():
    # price 1.20 and the short average 1.20 are above 0.95. The long average
    # is exactly 0.95, so it is not strictly above the bound.
    series = [0.70, 0.70, 1.20, 1.20]
    assert _flat(1.20, series).action == HOLD


def test_short_open_holds_when_moving_averages_are_equal():
    series = [1.10, 1.10, 1.10, 1.10]
    assert _flat(1.10, series).action == HOLD


def test_decide_opens_long_and_short_when_every_condition_holds():
    long_series = [0.50, 0.60, 0.70, 0.80]
    opened = _flat(0.80, long_series)
    assert opened.action == OPEN
    assert opened.side == LONG_LEADING
    short_series = [1.20, 1.10, 1.00, 0.96]
    opened = _flat(0.96, short_series)
    assert opened.action == OPEN
    assert opened.side == SHORT_LEADING


def test_warmup_blocks_opens_until_the_longer_window(tmp_path):
    storage, engine, spec = _start(tmp_path, short=13, long=34)
    try:
        for index in range(33):
            leading = 50 + index
            assert engine.step(_quotes(leading, 100, spec))[NAME] == "hold"
        assert len(engine._ratios[NAME]) == 33
        assert engine.position_for(NAME) is None
        assert engine.step(_quotes(83, 100, spec))[NAME] == "open"
        assert len(engine._ratios[NAME]) == 34
        assert engine.position_for(NAME).side == LONG_LEADING
    finally:
        storage.close()


def test_fewer_than_max_period_never_opens_even_past_the_threshold(tmp_path):
    storage, engine, spec = _start(tmp_path, short=2, long=5, ratios=[0.5, 0.6, 0.7])
    try:
        assert len(engine._ratios[NAME]) == 3
        assert engine.step(_quotes(80000, 100000, spec))[NAME] == "hold"
        assert engine.position_for(NAME) is None
        assert len(storage.rows("trades")) == 0
    finally:
        storage.close()


def test_restart_rebuilds_series_from_stored_ticks_across_runs_and_days(tmp_path):
    spec = pair()
    path = tmp_path / "eagle.sqlite3"
    previous = Storage(path)
    # rowid order is 0.25, 0.75, 0.5. The timestamps run the other way.
    rows = (
        ("2026-12-02T01:00:00+00:00", 0.25),
        ("2026-12-03T01:00:00+00:00", 0.75),
        ("2026-12-01T01:00:00+00:00", 0.5),
    )
    for ts, ratio in rows:
        previous.insert_tick(
            ts,
            spec.name,
            spec.leading_leg.symbol,
            spec.trailing_leg.symbol,
            100000.0,
            100000.0,
            ratio,
        )
    previous.commit()
    previous.close()

    storage = Storage(path)
    engine = Engine(
        storage=storage,
        market=object(),
        executor=PaperExecutor(),
        pairs=(spec,),
        order_type="limit",
        clock=lambda: WHEN,
        period_short=2,
        period_long=4,
    )
    try:
        assert engine._ratios[NAME] == [0.25, 0.75, 0.5]
        assert engine.step(_quotes(65000, 80000, spec))[NAME] == "open"
        assert engine._ratios[NAME] == [0.25, 0.75, 0.5, 0.8125]
    finally:
        storage.close()

    restarted = Storage(path)
    again = Engine(
        storage=restarted,
        market=object(),
        executor=PaperExecutor(),
        pairs=(spec,),
        order_type="limit",
        clock=lambda: datetime(2026, 12, 16, 2, 0, tzinfo=UTC),
        period_short=2,
        period_long=4,
    )
    try:
        # The poll from the previous run is part of this run's history.
        assert again._ratios[NAME] == [0.25, 0.75, 0.5, 0.8125]
        assert again.position_for(NAME) is not None
        assert again.position_for(NAME).side == LONG_LEADING
    finally:
        restarted.close()


def test_current_poll_is_counted_once_when_the_tick_is_stored_before_the_decision(tmp_path):
    spec = pair()
    storage, engine, _spec = _start(tmp_path, short=3, long=4, ratios=[0.25, 0.75, 0.5], spec=spec)
    try:
        # Same ratio as the poll that is about to be decided, written first.
        storage.insert_tick(
            "2026-12-14T00:00:00+00:00",
            spec.name,
            spec.leading_leg.symbol,
            spec.trailing_leg.symbol,
            62500.0,
            100000.0,
            0.625,
        )
        storage.commit()
        assert engine.step(_quotes(62500, 100000, spec))[NAME] == "open"
        assert engine._ratios[NAME] == [0.25, 0.75, 0.5, 0.625]
    finally:
        storage.close()


def test_series_keeps_only_the_last_max_period_points(tmp_path):
    history = [0.25, 0.375, 0.5, 0.625, 0.75, 0.8125]
    storage, engine, spec = _start(tmp_path, short=2, long=4, ratios=history)
    try:
        assert engine.step(_quotes(25000, 100000, spec))[NAME] == "hold"
        assert engine._ratios[NAME] == [0.625, 0.75, 0.8125, 0.25]
        assert len(engine._ratios[NAME]) == 4
    finally:
        storage.close()


def test_skipped_polls_are_not_stored_and_are_not_moving_average_points(tmp_path):
    storage, engine, spec = _start(tmp_path, short=2, long=3, ratios=[0.5, 0.75])
    try:
        quotes = _quotes(65000, 80000, spec)
        quotes[spec.leading_leg.symbol] = LegQuote(
            spec.leading_leg.symbol, spec.leading_leg.symbol, float("nan")
        )
        assert engine.step(quotes)[NAME] == "skip"
        assert engine._ratios[NAME] == [0.5, 0.75]
        assert [row["ratio"] for row in storage.rows("ticks")] == [0.5, 0.75]
        assert engine.step(_quotes(65000, 80000, spec))[NAME] == "open"
        assert engine._ratios[NAME] == [0.5, 0.75, 0.8125]
    finally:
        storage.close()


def test_each_pair_keeps_its_own_ratio_series(tmp_path):
    leading = pair()
    trailing = pair(
        name="gold2704 / gold2702",
        leading="SHFE.au2704",
        trailing="SHFE.au2702",
        leading_lots=1,
        trailing_lots=1,
    )
    storage = Storage(tmp_path / "eagle.sqlite3")
    _seed(storage, leading, [0.5, 0.75])
    _seed(storage, trailing, [1.25, 1.125])
    engine = Engine(
        storage=storage,
        market=object(),
        executor=PaperExecutor(),
        pairs=(leading, trailing),
        order_type="limit",
        clock=lambda: WHEN,
        period_short=2,
        period_long=3,
    )
    try:
        quotes = {
            **_quotes(65000, 80000, leading),
            **_quotes(31, 32, trailing),
        }
        result = engine.step(quotes)
        assert result[leading.name] == "open"
        assert result[trailing.name] == "open"
        assert engine.position_for(leading.name).side == LONG_LEADING
        assert engine.position_for(trailing.name).side == SHORT_LEADING
        assert engine._ratios[leading.name] == [0.5, 0.75, 0.8125]
        assert engine._ratios[trailing.name] == [1.25, 1.125, 0.96875]
    finally:
        storage.close()


def test_pair_ratios_follow_rowid_and_can_limit_the_newest(tmp_path):
    spec = pair()
    other = pair(name="other", leading="SHFE.au2704", trailing="SHFE.au2702")
    storage = Storage(tmp_path / "eagle.sqlite3")
    try:
        _seed(storage, spec, [0.25, 0.5])
        storage.insert_tick(
            "2026-12-09T00:00:00+00:00",
            other.name,
            other.leading_leg.symbol,
            other.trailing_leg.symbol,
            1,
            1,
            0.9,
        )
        storage.insert_tick(
            "2026-12-01T00:00:00+00:00",
            spec.name,
            spec.leading_leg.symbol,
            spec.trailing_leg.symbol,
            1,
            1,
            0.75,
        )
        storage.commit()
        assert storage.pair_ratios(spec.name) == [0.25, 0.5, 0.75]
        assert storage.pair_ratios(other.name) == [0.9]
        assert storage.pair_ratios(spec.name, limit=2) == [0.5, 0.75]
        assert storage.pair_ratios("missing") == []
    finally:
        storage.close()


def test_repeated_ratio_counts_as_separate_polls(tmp_path):
    storage, engine, spec = _start(tmp_path, short=2, long=3)
    try:
        assert engine.step(_quotes(80000, 100000, spec))[NAME] == "hold"
        assert engine.step(_quotes(80000, 100000, spec))[NAME] == "hold"
        assert engine._ratios[NAME] == [0.8, 0.8]
        assert [row["ratio"] for row in storage.rows("ticks")] == [0.8, 0.8]
    finally:
        storage.close()


def test_period_defaults_are_13_and_34(tmp_path):
    loaded = load_config(EXAMPLE)
    offline = offline_config()
    assert loaded.period_short == 13
    assert loaded.period_long == 34
    assert offline.period_short == 13
    assert offline.period_long == 34
    storage = Storage(tmp_path / "eagle.sqlite3")
    try:
        engine = Engine(
            storage=storage,
            market=object(),
            executor=PaperExecutor(),
            pairs=(pair(),),
            order_type="limit",
        )
        assert engine.period_short == 13
        assert engine.period_long == 34
        assert engine._window == 34
    finally:
        storage.close()


def test_missing_period_keys_use_defaults(tmp_path):
    loaded = load_config(_write(tmp_path / "missing.yaml", engine_config()))
    assert loaded.period_short == 13
    assert loaded.period_long == 34
    only_short = engine_config(extra="period_short: 3\n")
    loaded = load_config(_write(tmp_path / "short.yaml", only_short))
    assert loaded.period_short == 3
    assert loaded.period_long == 34
    only_long = engine_config(extra="period_long: 8\n")
    loaded = load_config(_write(tmp_path / "long.yaml", only_long))
    assert loaded.period_short == 13
    assert loaded.period_long == 8


def test_live_mode_rebuild_keeps_custom_periods(tmp_path):
    from eagle.__main__ import _with_mode

    text = engine_config(extra="period_short: 2\nperiod_long: 5\n")
    loaded = load_config(_write(tmp_path / "custom.yaml", text))
    switched = _with_mode(loaded, "live")
    assert switched.mode == "live"
    assert switched.period_short == 2
    assert switched.period_long == 5
    assert switched.contract_pairs == loaded.contract_pairs


@pytest.mark.parametrize(
    ("extra", "match"),
    [
        ("period_short: 0\n", "period_short must be >= 1"),
        ("period_short: -1\n", "period_short must be >= 1"),
        ("period_long: 0\n", "period_long must be >= 1"),
        ("period_long: -3\n", "period_long must be >= 1"),
        ("period_short: 1.5\n", "period_short must be an integer"),
        ("period_long: 2.0\n", "period_long must be an integer"),
        ("period_short: true\n", "period_short must be an integer"),
        ("period_short: false\n", "period_short must be an integer"),
        ("period_long: true\n", "period_long must be an integer"),
        ("period_long: false\n", "period_long must be an integer"),
    ],
)
def test_invalid_periods_are_rejected(tmp_path, extra, match):
    path = _write(tmp_path / "bad.yaml", engine_config(extra=extra))
    with pytest.raises(ConfigError, match=match):
        load_config(path)


def test_close_rules_ignore_the_moving_averages():
    # A series that would open short does not stop a long close, and does not flip.
    short_series = [1.20, 1.10, 1.00, 0.96]
    closed = decide(
        LONG_LEADING,
        0.90,
        PARAMS,
        short_series,
        period_short=2,
        period_long=4,
    )
    assert closed.action == CLOSE
    assert closed.side == LONG_LEADING
    # Below open_low, with a confirming long series, a long position still holds.
    held = decide(
        LONG_LEADING,
        0.80,
        PARAMS,
        [0.50, 0.60, 0.70, 0.80],
        period_short=2,
        period_long=4,
    )
    assert held.action == HOLD
    assert held.side == LONG_LEADING
    # No history at all: the tolerance boundary still closes, and just outside holds.
    assert decide(LONG_LEADING, 0.902, PARAMS).action == CLOSE
    assert decide(LONG_LEADING, 0.903, PARAMS).action == HOLD
    assert decide(SHORT_LEADING, 0.898, PARAMS).action == CLOSE
    assert decide(SHORT_LEADING, 0.897, PARAMS).action == HOLD
    assert decide(SHORT_LEADING, 0.80, PARAMS, [0.50, 0.60, 0.70, 0.80]).action == HOLD


def test_close_does_not_wait_for_moving_average_warmup(tmp_path):
    spec = pair()
    path = tmp_path / "eagle.sqlite3"
    first = Storage(path)
    first.insert_trade(
        "2026-12-08T01:00:00+00:00",
        spec.name,
        "open",
        "long_leading",
        2,
        2,
        80000,
        100000,
        0.8,
        None,
    )
    first.commit()
    first.close()
    storage = Storage(path)
    engine = Engine(
        storage=storage,
        market=object(),
        executor=PaperExecutor(),
        pairs=(spec,),
        order_type="limit",
        clock=lambda: WHEN,
    )
    try:
        assert engine._ratios[NAME] == []
        assert engine.step(_quotes(90220, 100000, spec))[NAME] == "hold"
        assert engine.position_for(NAME) is not None
        assert engine.step(_quotes(90200, 100000, spec))[NAME] == "close"
        assert engine.position_for(NAME) is None
        assert storage.rows("trades")[-1]["event"] == "close"
    finally:
        storage.close()


def test_offline_session_uses_configured_periods(tmp_path):
    db = tmp_path / "eagle.sqlite3"
    config = replace(
        offline_config(),
        db_path=str(db),
        period_short=2,
        period_long=3,
        poll_interval_seconds=0,
    )
    lithium = config.contract_pairs[0]
    seeded = Storage(db)
    _seed(seeded, lithium, [0.5, 0.75])
    seeded.close()
    run_offline_session(config, "backtest", max_polls=1, ignore_sessions=True)
    stored = Storage(db)
    try:
        trades = [row for row in stored.rows("trades") if row["pair"] == lithium.name]
        assert len(trades) == 1
        assert trades[0]["event"] == "open"
        assert trades[0]["side"] == LONG_LEADING
        others = [row for row in stored.rows("trades") if row["pair"] != lithium.name]
        assert others == []
    finally:
        stored.close()
