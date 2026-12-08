"""Engine polls against a scripted market. No TqSdk account."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from eagle.engine import Engine
from eagle.execution import ExecutionError, FillReport, OrderReport, PaperExecutor
from eagle.market import LegQuote
from eagle.storage import Storage
from eagle.strategy import StrategyParams

PARAMS = StrategyParams(0.85, 0.95, 0.90, 0.002)
WHEN = datetime(2026, 12, 8, 2, 0, 0, tzinfo=UTC)


def _quote(symbol: str, tradable: str, price: float) -> LegQuote:
    return LegQuote(symbol=symbol, tradable_symbol=tradable, last_price=price)


def _pair(hydroxide: float, carbonate: float = 100000) -> tuple[LegQuote, LegQuote]:
    return (
        _quote("KQ.m@GFEX.li", "GFEX.li2706", hydroxide),
        _quote("KQ.m@GFEX.lc", "GFEX.lc2609", carbonate),
    )


def _engine(tmp_path, order_type="limit", lots=2):
    storage = Storage(tmp_path / "eagle.sqlite3")
    engine = Engine(
        storage=storage,
        market=object(),
        executor=PaperExecutor(),
        params=PARAMS,
        lots=lots,
        order_type=order_type,
        clock=lambda: WHEN,
    )
    return storage, engine


def test_open_hold_and_close_round_trip(tmp_path):
    storage, engine = _engine(tmp_path)
    try:
        assert engine.step(*_pair(80000)) == "open"
        assert engine.step(*_pair(88000)) == "hold"
        assert engine.step(*_pair(90000)) == "close"
        assert engine.step(*_pair(90000)) == "hold"
        assert engine.position is None

        ticks = storage.rows("ticks")
        assert [row["lce"] for row in ticks] == [0.8, 0.88, 0.9, 0.9]
        assert ticks[0]["hydroxide_symbol"] == "KQ.m@GFEX.li"
        assert ticks[0]["carbonate_symbol"] == "KQ.m@GFEX.lc"
        assert ticks[0]["ts"] == "2026-12-08T02:00:00+00:00"

        trades = storage.rows("trades")
        assert [(row["event"], row["side"], row["pnl"]) for row in trades] == [
            ("open", "long_hydroxide", None),
            ("close", "long_hydroxide", 20000),
        ]
        assert trades[0]["lots"] == trades[1]["lots"] == 2
        orders = storage.rows("orders")
        assert [
            (row["leg"], row["direction"], row["offset"], row["symbol"])
            for row in orders
        ] == [
            ("hydroxide", "BUY", "OPEN", "GFEX.li2706"),
            ("carbonate", "SELL", "OPEN", "GFEX.lc2609"),
            ("hydroxide", "SELL", "CLOSE", "GFEX.li2706"),
            ("carbonate", "BUY", "CLOSE", "GFEX.lc2609"),
        ]
        assert all(row["volume"] == 2 for row in orders)
        assert {row["price"] for row in orders} <= {80000, 90000, 100000}
        assert len(storage.rows("fills")) == 4
    finally:
        storage.close()


def test_short_open_and_no_second_open_while_in_position(tmp_path):
    storage, engine = _engine(tmp_path)
    try:
        assert engine.step(*_pair(96000)) == "open"
        assert engine.step(*_pair(97000)) == "hold"
        assert engine.position is not None
        assert engine.position.side == "short_hydroxide"
        trades = storage.rows("trades")
        assert len(trades) == 1
        assert trades[0]["event"] == "open"
        assert trades[0]["side"] == "short_hydroxide"
        assert trades[0]["pnl"] is None
        directions = [(row["leg"], row["direction"]) for row in storage.rows("orders")]
        assert directions == [("hydroxide", "SELL"), ("carbonate", "BUY")]
    finally:
        storage.close()


def test_flat_band_and_exact_open_boundaries_do_not_trade(tmp_path):
    storage, engine = _engine(tmp_path)
    try:
        assert engine.step(*_pair(90000)) == "hold"
        assert engine.step(*_pair(85000)) == "hold"
        assert engine.step(*_pair(95000)) == "hold"
        assert storage.rows("trades") == []
        assert storage.rows("orders") == []
        assert len(storage.rows("ticks")) == 3
    finally:
        storage.close()


def test_close_includes_tolerance_boundary_and_holds_just_outside(tmp_path):
    storage, engine = _engine(tmp_path)
    try:
        assert engine.step(*_pair(80000)) == "open"
        assert engine.step(*_pair(90220)) == "hold"
        assert engine.step(*_pair(90200)) == "close"
        assert storage.rows("trades")[-1]["event"] == "close"
        assert engine.position is None
    finally:
        storage.close()


def test_restored_open_position_is_not_opened_again(tmp_path):
    path = tmp_path / "eagle.sqlite3"
    first = Storage(path)
    first.insert_trade(
        "2026-12-08T01:00:00+00:00",
        "open",
        "long_hydroxide",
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
        params=PARAMS,
        lots=2,
        order_type="limit",
        clock=lambda: WHEN,
    )
    try:
        assert engine.position is not None
        assert engine.step(*_pair(80000)) == "hold"
        assert len(storage.rows("trades")) == 1
        assert engine.step(*_pair(90000)) == "close"
        closed = storage.rows("trades")[-1]
        assert closed["pnl"] == 20000
        assert engine.position is None
    finally:
        storage.close()


def test_market_orders_store_a_null_price(tmp_path):
    storage, engine = _engine(tmp_path, order_type="market")
    try:
        assert engine.step(*_pair(80000)) == "open"
        prices = [row["price"] for row in storage.rows("orders")]
        assert prices == [None, None]
        assert storage.rows("fills")[0]["price"] == 80000
    finally:
        storage.close()


def test_main_contract_without_underlying_does_not_open(tmp_path):
    storage, engine = _engine(tmp_path)
    try:
        hydroxide = _quote("KQ.m@GFEX.li", "KQ.m@GFEX.li", 80000)
        carbonate = _quote("KQ.m@GFEX.lc", "GFEX.lc2609", 100000)
        assert engine.step(hydroxide, carbonate) == "error"
        assert storage.rows("trades") == []
        assert storage.rows("orders") == []
        assert len(storage.rows("ticks")) == 1
        assert engine.position is None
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
        params=PARAMS,
        lots=2,
        order_type="limit",
        clock=lambda: WHEN,
    )
    try:
        assert engine.step(*_pair(80000)) == "incomplete"
        assert engine.position is None
        assert storage.rows("trades") == []
        assert len(storage.rows("orders")) == 2
        assert len(storage.rows("fills")) == 1
        assert storage.rows("orders")[1]["status"] == "rejected"
    finally:
        storage.close()


def test_invalid_price_skips_the_poll(tmp_path):
    storage, engine = _engine(tmp_path)
    try:
        hydroxide = _quote("KQ.m@GFEX.li", "GFEX.li2706", float("nan"))
        carbonate = _quote("KQ.m@GFEX.lc", "GFEX.lc2609", 100000)
        assert engine.step(hydroxide, carbonate) == "skip"
        assert storage.rows("ticks") == []
    finally:
        storage.close()


def test_naive_clock_is_rejected(tmp_path):
    storage = Storage(tmp_path / "eagle.sqlite3")
    engine = Engine(
        storage=storage,
        market=object(),
        executor=PaperExecutor(),
        params=PARAMS,
        lots=2,
        order_type="limit",
        clock=lambda: datetime(2026, 12, 8, 2, 0, 0),
    )
    try:
        with pytest.raises(ExecutionError, match="timezone-aware"):
            engine.step(*_pair(80000))
    finally:
        storage.close()
