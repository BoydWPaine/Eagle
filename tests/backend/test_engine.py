"""Engine polls against a scripted market. No TqSdk account."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from tests.backend.support import LONG_HISTORY, pair, prime

from eagle.engine import Engine
from eagle.execution import ExecutionError, FillReport, OrderReport, PaperExecutor
from eagle.market import LegQuote
from eagle.storage import Storage

WHEN = datetime(2026, 12, 8, 2, 0, 0, tzinfo=UTC)
NAME = "lithium hydroxide / lithium carbonate"
SPEC = pair()


def _quote(symbol: str, tradable: str, price: float) -> LegQuote:
    return LegQuote(symbol=symbol, tradable_symbol=tradable, last_price=price)


def _quotes(leading: float, trailing: float = 100000, spec=SPEC) -> dict[str, LegQuote]:
    return {
        spec.leading_leg.symbol: _quote(spec.leading_leg.symbol, spec.leading_leg.symbol, leading),
        spec.trailing_leg.symbol: _quote(
            spec.trailing_leg.symbol, spec.trailing_leg.symbol, trailing
        ),
    }


def _engine(tmp_path, order_type="limit", spec=SPEC, ready: str | None = None):
    storage = Storage(tmp_path / "eagle.sqlite3")
    periods = {} if ready is None else prime(storage, spec, ready)
    engine = Engine(
        storage=storage,
        market=object(),
        executor=PaperExecutor(),
        pairs=(spec,),
        order_type=order_type,
        clock=lambda: WHEN,
        **periods,
    )
    return storage, engine


def _action(engine: Engine, quotes: dict[str, LegQuote], name: str = NAME) -> str:
    return engine.step(quotes)[name]


def test_open_hold_and_close_round_trip(tmp_path):
    storage, engine = _engine(tmp_path, ready="long")
    try:
        assert _action(engine, _quotes(80000)) == "open"
        assert _action(engine, _quotes(88000)) == "hold"
        assert _action(engine, _quotes(90000)) == "close"
        assert _action(engine, _quotes(90000)) == "hold"
        assert engine.position_for(NAME) is None

        ticks = storage.rows("ticks")
        polls = ticks[len(LONG_HISTORY) :]
        assert [row["ratio"] for row in polls] == [0.8, 0.88, 0.9, 0.9]
        assert polls[0]["pair"] == NAME
        assert polls[0]["leading_symbol"] == "GFEX.li2706"
        assert polls[0]["trailing_symbol"] == "GFEX.lc2705"
        assert polls[0]["ts"] == "2026-12-08T02:00:00+00:00"

        trades = storage.rows("trades")
        assert [(row["event"], row["side"], row["pnl"]) for row in trades] == [
            ("open", "long_leading", None),
            ("close", "long_leading", 20000),
        ]
        assert trades[0]["leading_lots"] == trades[0]["trailing_lots"] == 2
        orders = storage.rows("orders")
        assert [(row["leg"], row["direction"], row["offset"], row["symbol"]) for row in orders] == [
            ("leading", "BUY", "OPEN", "GFEX.li2706"),
            ("trailing", "SELL", "OPEN", "GFEX.lc2705"),
            ("leading", "SELL", "CLOSE", "GFEX.li2706"),
            ("trailing", "BUY", "CLOSE", "GFEX.lc2705"),
        ]
        assert all(row["volume"] == 2 for row in orders)
        assert all(row["pair"] == NAME for row in orders)
        assert {row["price"] for row in orders} <= {80000, 90000, 100000}
        assert len(storage.rows("fills")) == 4
    finally:
        storage.close()


def test_short_open_and_no_second_open_while_in_position(tmp_path):
    storage, engine = _engine(tmp_path, ready="short")
    try:
        assert _action(engine, _quotes(96000)) == "open"
        assert _action(engine, _quotes(97000)) == "hold"
        assert engine.position_for(NAME) is not None
        assert engine.position_for(NAME).side == "short_leading"
        trades = storage.rows("trades")
        assert len(trades) == 1
        assert trades[0]["event"] == "open"
        assert trades[0]["side"] == "short_leading"
        assert trades[0]["pnl"] is None
        directions = [(row["leg"], row["direction"]) for row in storage.rows("orders")]
        assert directions == [("leading", "SELL"), ("trailing", "BUY")]
    finally:
        storage.close()


def test_flat_band_and_exact_open_boundaries_do_not_trade(tmp_path):
    storage, engine = _engine(tmp_path)
    try:
        assert _action(engine, _quotes(90000)) == "hold"
        assert _action(engine, _quotes(85000)) == "hold"
        assert _action(engine, _quotes(95000)) == "hold"
        assert storage.rows("trades") == []
        assert storage.rows("orders") == []
        assert len(storage.rows("ticks")) == 3
    finally:
        storage.close()


def test_close_includes_tolerance_boundary_and_holds_just_outside(tmp_path):
    storage, engine = _engine(tmp_path, ready="long")
    try:
        assert _action(engine, _quotes(80000)) == "open"
        assert _action(engine, _quotes(90220)) == "hold"
        assert _action(engine, _quotes(90200)) == "close"
        assert storage.rows("trades")[-1]["event"] == "close"
        assert engine.position_for(NAME) is None
    finally:
        storage.close()


def test_restored_open_position_is_not_opened_again(tmp_path):
    path = tmp_path / "eagle.sqlite3"
    first = Storage(path)
    first.insert_trade(
        "2026-12-08T01:00:00+00:00",
        NAME,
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
        pairs=(SPEC,),
        order_type="limit",
        clock=lambda: WHEN,
    )
    try:
        assert engine.position_for(NAME) is not None
        assert _action(engine, _quotes(80000)) == "hold"
        assert len(storage.rows("trades")) == 1
        assert _action(engine, _quotes(90000)) == "close"
        closed = storage.rows("trades")[-1]
        assert closed["pnl"] == 20000
        assert engine.position_for(NAME) is None
    finally:
        storage.close()


def test_market_orders_store_a_null_price(tmp_path):
    storage, engine = _engine(tmp_path, order_type="market", ready="long")
    try:
        assert _action(engine, _quotes(80000)) == "open"
        prices = [row["price"] for row in storage.rows("orders")]
        assert prices == [None, None]
        assert storage.rows("fills")[0]["price"] == 80000
    finally:
        storage.close()


def test_main_contract_without_underlying_does_not_open(tmp_path):
    spec = pair(leading="KQ.m@GFEX.li", trailing="KQ.m@GFEX.lc")
    storage, engine = _engine(tmp_path, spec=spec, ready="long")
    try:
        quotes = {
            "KQ.m@GFEX.li": _quote("KQ.m@GFEX.li", "KQ.m@GFEX.li", 80000),
            "KQ.m@GFEX.lc": _quote("KQ.m@GFEX.lc", "GFEX.lc2609", 100000),
        }
        assert _action(engine, quotes, spec.name) == "error"
        assert storage.rows("trades") == []
        assert storage.rows("orders") == []
        assert len(storage.rows("ticks")) == len(LONG_HISTORY) + 1
        assert engine.position_for(spec.name) is None
    finally:
        storage.close()


def test_partial_fill_does_not_change_position(tmp_path):
    class _OneLeg:
        def submit(self, requests):
            reports = []
            for index, request in enumerate(requests):
                if index == 0:
                    fill = FillReport(request.reference_price, request.volume)
                    reports.append(OrderReport(request, "filled", (fill,), "ok"))
                else:
                    reports.append(OrderReport(request, "rejected", (), "rejected"))
            return reports

    storage = Storage(tmp_path / "eagle.sqlite3")
    engine = Engine(
        storage=storage,
        market=object(),
        executor=_OneLeg(),
        pairs=(SPEC,),
        order_type="limit",
        clock=lambda: WHEN,
        **prime(storage, SPEC, "long"),
    )
    try:
        assert _action(engine, _quotes(80000)) == "incomplete"
        assert engine.position_for(NAME) is None
        assert storage.rows("trades") == []
        assert len(storage.rows("orders")) == 2
        assert len(storage.rows("fills")) == 1
        assert storage.rows("orders")[1]["status"] == "rejected"
    finally:
        storage.close()


def test_invalid_price_skips_the_poll(tmp_path):
    storage, engine = _engine(tmp_path)
    try:
        quotes = _quotes(80000)
        quotes["GFEX.li2706"] = _quote("GFEX.li2706", "GFEX.li2706", float("nan"))
        assert _action(engine, quotes) == "skip"
        assert storage.rows("ticks") == []
    finally:
        storage.close()


def test_naive_clock_is_rejected(tmp_path):
    storage = Storage(tmp_path / "eagle.sqlite3")
    engine = Engine(
        storage=storage,
        market=object(),
        executor=PaperExecutor(),
        pairs=(SPEC,),
        order_type="limit",
        clock=lambda: datetime(2026, 12, 8, 2, 0, 0),
    )
    try:
        with pytest.raises(ExecutionError, match="timezone-aware"):
            engine.step(_quotes(80000))
    finally:
        storage.close()
