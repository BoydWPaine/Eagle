"""Aggressive limit prices: buy the ask, sell the bid. No TqSdk account."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import pytest
from tests.backend.support import leg, pair, prime

from eagle.config import example_fees
from eagle.engine import OFFLINE_HALF_SPREAD, Engine, OfflineFeed
from eagle.execution import PaperExecutor
from eagle.fees import spread_fees
from eagle.market import LegQuote
from eagle.storage import Storage

WHEN = datetime(2026, 12, 8, 2, 0, 0, tzinfo=UTC)
FEES = example_fees()
NAME = "lithium hydroxide / lithium carbonate"
SPEC = pair(
    leading="KQ.m@GFEX.li",
    trailing="KQ.m@GFEX.lc",
)
# Match example_fees so spread_fees and the stored fee agree at equal lots.
SPEC = pair(
    leading="KQ.m@GFEX.li",
    trailing="KQ.m@GFEX.lc",
)
SPEC = SPEC.__class__(
    name=SPEC.name,
    leading_leg=leg(
        "KQ.m@GFEX.li",
        2,
        mode="rate",
        lot_size=1,
        tick_size=1,
        open_fee=0.0004,
        close_today=0.0,
        close_overnight=0.0004,
    ),
    trailing_leg=leg(
        "KQ.m@GFEX.lc",
        2,
        mode="rate",
        lot_size=1,
        tick_size=1,
        open_fee=0.0004,
        close_today=0.0,
        close_overnight=0.0004,
    ),
    price_ratio=SPEC.price_ratio,
    sessions=SPEC.sessions,
)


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


def _leading(last: float, bid: float | None, ask: float | None) -> LegQuote:
    return _quote("KQ.m@GFEX.li", "GFEX.li2706", last, bid, ask)


def _trailing(last: float, bid: float | None, ask: float | None) -> LegQuote:
    return _quote("KQ.m@GFEX.lc", "GFEX.lc2609", last, bid, ask)


def _book(leading: LegQuote, trailing: LegQuote) -> dict[str, LegQuote]:
    return {leading.symbol: leading, trailing.symbol: trailing}


def _priced(tmp_path, order_type="limit", side="long"):
    storage = Storage(tmp_path / "eagle.sqlite3")
    engine = Engine(
        storage=storage,
        market=object(),
        executor=PaperExecutor(),
        pairs=(SPEC,),
        order_type=order_type,
        clock=lambda: WHEN,
        **prime(storage, SPEC, side),
    )
    return storage, engine


def test_long_leading_buys_ask_and_sells_bid_on_open_and_close(tmp_path):
    storage, engine = _priced(tmp_path)
    try:
        assert (
            engine.step(
                _book(
                    _leading(80000, bid=79000, ask=81100),
                    _trailing(100000, bid=97000, ask=103000),
                )
            )[NAME]
            == "open"
        )
        assert (
            engine.step(
                _book(
                    _leading(90000, bid=89000, ask=91000),
                    _trailing(100000, bid=99600, ask=100400),
                )
            )[NAME]
            == "close"
        )
        orders = storage.rows("orders")
        assert [(row["leg"], row["direction"], row["offset"], row["price"]) for row in orders] == [
            ("leading", "BUY", "OPEN", 81100),
            ("trailing", "SELL", "OPEN", 97000),
            ("leading", "SELL", "CLOSE", 89000),
            ("trailing", "BUY", "CLOSE", 100400),
        ]
        opened, closed = storage.rows("trades")
        assert opened["leading_price"] == 80000
        assert opened["trailing_price"] == 100000
        assert closed["leading_price"] == 90000
        assert closed["trailing_price"] == 100000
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


def test_short_leading_buys_ask_and_sells_bid_on_open_and_close(tmp_path):
    storage, engine = _priced(tmp_path, side="short")
    try:
        assert (
            engine.step(
                _book(
                    _leading(96000, bid=95000, ask=97000),
                    _trailing(100000, bid=98000, ask=102000),
                )
            )[NAME]
            == "open"
        )
        assert (
            engine.step(
                _book(
                    _leading(90000, bid=89200, ask=90800),
                    _trailing(100000, bid=98900, ask=101200),
                )
            )[NAME]
            == "close"
        )
        assert engine.position_for(NAME) is None
        trades = storage.rows("trades")
        assert [row["side"] for row in trades] == ["short_leading", "short_leading"]
        orders = storage.rows("orders")
        assert [(row["leg"], row["direction"], row["offset"], row["price"]) for row in orders] == [
            ("leading", "SELL", "OPEN", 95000),
            ("trailing", "BUY", "OPEN", 102000),
            ("leading", "BUY", "CLOSE", 90800),
            ("trailing", "SELL", "CLOSE", 98900),
        ]
        assert trades[0]["leading_price"] == 96000
        assert trades[0]["trailing_price"] == 100000
        assert trades[1]["leading_price"] == 90000
        assert trades[1]["trailing_price"] == 100000
        assert trades[0]["fees"] == spread_fees(FEES, "open", 2, 96000, 100000)
        assert trades[0]["fees"] != spread_fees(FEES, "open", 2, 95000, 102000)
    finally:
        storage.close()


@pytest.mark.parametrize("bad", [None, float("nan"), 0.0, -1.0])
def test_missing_side_falls_back_to_last_price(tmp_path, caplog, bad):
    storage, engine = _priced(tmp_path)
    try:
        leading = _leading(80000, bid=79000, ask=bad)
        trailing = _trailing(100000, bid=bad, ask=101000)
        with caplog.at_level(logging.WARNING, logger="eagle.engine"):
            assert engine.step(_book(leading, trailing))[NAME] == "open"
        orders = storage.rows("orders")
        assert [(row["leg"], row["direction"], row["price"]) for row in orders] == [
            ("leading", "BUY", 80000),
            ("trailing", "SELL", 100000),
        ]
        warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
        assert len(warnings) == 2
        buy = warnings[0].getMessage()
        sell = warnings[1].getMessage()
        assert warnings[0].name == warnings[1].name == "eagle.engine"
        assert "pair=" in buy and "pair=" in sell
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
        with caplog.at_level(logging.WARNING, logger="eagle.engine"):
            assert (
                engine.step(
                    _book(
                        _leading(80000, bid=79000, ask=None),
                        _trailing(100000, bid=None, ask=101000),
                    )
                )[NAME]
                == "open"
            )
        assert [row["price"] for row in storage.rows("orders")] == [None, None]
        assert [row["price"] for row in storage.rows("fills")] == [80000, 100000]
        assert caplog.records == []
    finally:
        storage.close()


def test_offline_feed_quotes_ten_around_the_last_price():
    feed = OfflineFeed((SPEC,), 0)
    quotes = feed.poll()
    leading = quotes["KQ.m@GFEX.li"]
    trailing = quotes["KQ.m@GFEX.lc"]
    assert leading.last_price == 80000
    assert leading.bid_price == 80000 - OFFLINE_HALF_SPREAD
    assert leading.ask_price == 80000 + OFFLINE_HALF_SPREAD
    assert trailing.bid_price == 100000 - OFFLINE_HALF_SPREAD
    assert trailing.ask_price == 100000 + OFFLINE_HALF_SPREAD
    assert OFFLINE_HALF_SPREAD == 10
