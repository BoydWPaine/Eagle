"""Aggressive limit prices: buy the ask, sell the bid. No TqSdk account."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import pytest

from eagle.config import example_fees
from eagle.engine import OFFLINE_HALF_SPREAD, Engine, OfflineFeed
from eagle.execution import PaperExecutor
from eagle.fees import spread_fees
from eagle.market import LegQuote
from eagle.storage import Storage
from eagle.strategy import StrategyParams

PARAMS = StrategyParams(0.85, 0.95, 0.90, 0.002)
WHEN = datetime(2026, 12, 8, 2, 0, 0, tzinfo=UTC)
FEES = example_fees()


def _quote(
    symbol: str,
    tradable: str,
    last: float,
    bid: float | None,
    ask: float | None,
) -> LegQuote:
    return LegQuote(
        symbol=symbol,
        tradable_symbol=tradable,
        last_price=last,
        bid_price=bid,
        ask_price=ask,
    )


def _hydroxide(last: float, bid: float | None, ask: float | None) -> LegQuote:
    return _quote("KQ.m@GFEX.li", "GFEX.li2706", last, bid, ask)


def _carbonate(last: float, bid: float | None, ask: float | None) -> LegQuote:
    return _quote("KQ.m@GFEX.lc", "GFEX.lc2609", last, bid, ask)


def _priced(tmp_path, order_type="limit"):
    storage = Storage(tmp_path / "eagle.sqlite3")
    engine = Engine(
        storage=storage,
        market=object(),
        executor=PaperExecutor(),
        params=PARAMS,
        lots=2,
        order_type=order_type,
        clock=lambda: WHEN,
        enforce_sessions=False,
        fees=FEES,
    )
    return storage, engine


def test_long_hydroxide_buys_ask_and_sells_bid_on_open_and_close(tmp_path):
    storage, engine = _priced(tmp_path)
    try:
        assert (
            engine.step(
                _hydroxide(80000, bid=79000, ask=81100),
                _carbonate(100000, bid=97000, ask=103000),
            )
            == "open"
        )
        assert (
            engine.step(
                _hydroxide(90000, bid=89000, ask=91000),
                _carbonate(100000, bid=99600, ask=100400),
            )
            == "close"
        )
        orders = storage.rows("orders")
        assert [(row["leg"], row["direction"], row["offset"], row["price"]) for row in orders] == [
            ("hydroxide", "BUY", "OPEN", 81100),
            ("carbonate", "SELL", "OPEN", 97000),
            ("hydroxide", "SELL", "CLOSE", 89000),
            ("carbonate", "BUY", "CLOSE", 100400),
        ]
        opened, closed = storage.rows("trades")
        assert opened["hydroxide_price"] == 80000
        assert opened["carbonate_price"] == 100000
        assert closed["hydroxide_price"] == 90000
        assert closed["carbonate_price"] == 100000
        assert opened["fees"] == spread_fees(FEES, "open", 2, 80000, 100000)
        assert opened["fees"] != spread_fees(FEES, "open", 2, 81100, 97000)
        assert [row["price"] for row in storage.rows("fills")] == [
            80000,
            100000,
            90000,
            100000,
        ]
    finally:
        storage.close()


def test_long_carbonate_direction_buys_ask_and_sells_bid_on_open_and_close(tmp_path):
    """short_hydroxide is the long-carbonate spread: sell hydroxide, buy carbonate."""
    storage, engine = _priced(tmp_path)
    try:
        assert (
            engine.step(
                _hydroxide(96000, bid=95000, ask=97000),
                _carbonate(100000, bid=98000, ask=102000),
            )
            == "open"
        )
        assert (
            engine.step(
                _hydroxide(90000, bid=89200, ask=90800),
                _carbonate(100000, bid=98900, ask=101200),
            )
            == "close"
        )
        assert engine.position is None
        trades = storage.rows("trades")
        assert [row["side"] for row in trades] == ["short_hydroxide", "short_hydroxide"]
        orders = storage.rows("orders")
        assert [(row["leg"], row["direction"], row["offset"], row["price"]) for row in orders] == [
            ("hydroxide", "SELL", "OPEN", 95000),
            ("carbonate", "BUY", "OPEN", 102000),
            ("hydroxide", "BUY", "CLOSE", 90800),
            ("carbonate", "SELL", "CLOSE", 98900),
        ]
        assert trades[0]["hydroxide_price"] == 96000
        assert trades[0]["carbonate_price"] == 100000
        assert trades[1]["hydroxide_price"] == 90000
        assert trades[1]["carbonate_price"] == 100000
        assert trades[0]["fees"] == spread_fees(FEES, "open", 2, 96000, 100000)
        assert trades[0]["fees"] != spread_fees(FEES, "open", 2, 95000, 102000)
    finally:
        storage.close()


@pytest.mark.parametrize("bad", [None, float("nan"), 0.0, -1.0])
def test_missing_side_falls_back_to_last_price(tmp_path, caplog, bad):
    storage, engine = _priced(tmp_path)
    try:
        hydroxide = _hydroxide(80000, bid=79000, ask=bad)
        carbonate = _carbonate(100000, bid=bad, ask=101000)
        with caplog.at_level(logging.WARNING, logger="eagle.engine"):
            assert engine.step(hydroxide, carbonate) == "open"
        orders = storage.rows("orders")
        assert [(row["leg"], row["direction"], row["price"]) for row in orders] == [
            ("hydroxide", "BUY", 80000),
            ("carbonate", "SELL", 100000),
        ]
        warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
        assert len(warnings) == 2
        buy = warnings[0].getMessage()
        sell = warnings[1].getMessage()
        assert warnings[0].name == warnings[1].name == "eagle.engine"
        assert "KQ.m@GFEX.li" in buy
        assert "BUY" in buy
        assert "ask" in buy
        assert "KQ.m@GFEX.lc" in sell
        assert "SELL" in sell
        assert "bid" in sell
        assert "79000" not in buy
        assert "101000" not in sell
    finally:
        storage.close()


def test_market_orders_keep_a_null_price(tmp_path, caplog):
    storage, engine = _priced(tmp_path, order_type="market")
    try:
        hydroxide = _hydroxide(80000, bid=79000, ask=None)
        carbonate = _carbonate(100000, bid=None, ask=101000)
        with caplog.at_level(logging.WARNING, logger="eagle.engine"):
            assert engine.step(hydroxide, carbonate) == "open"
        assert [row["price"] for row in storage.rows("orders")] == [None, None]
        assert [row["price"] for row in storage.rows("fills")] == [80000, 100000]
        assert caplog.records == []
    finally:
        storage.close()


def test_offline_feed_quotes_ten_around_the_last_price():
    feed = OfflineFeed("KQ.m@GFEX.li", "KQ.m@GFEX.lc", 0)
    hydroxide, carbonate = feed.poll()
    assert hydroxide.last_price == 80000
    assert hydroxide.bid_price == 80000 - OFFLINE_HALF_SPREAD
    assert hydroxide.ask_price == 80000 + OFFLINE_HALF_SPREAD
    assert carbonate.bid_price == 100000 - OFFLINE_HALF_SPREAD
    assert carbonate.ask_price == 100000 + OFFLINE_HALF_SPREAD
    assert OFFLINE_HALF_SPREAD == 10
