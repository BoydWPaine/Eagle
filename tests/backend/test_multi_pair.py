"""Two pairs in one poll, unequal lots, and separate session gates."""

from __future__ import annotations

import logging
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from tests.backend.support import pair, prime

from eagle.config import ContractLeg, ContractPair, LegFees, PriceRatio, load_config
from eagle.engine import Engine
from eagle.execution import PaperExecutor
from eagle.fees import pair_fees
from eagle.market import LegQuote, TqMarket
from eagle.sessions import SessionsConfig, SessionWindow
from eagle.storage import Storage
from eagle.strategy import LONG_LEADING, pair_pnl

SH = ZoneInfo("Asia/Shanghai")
WHEN = datetime(2026, 12, 8, 2, 0, 0, tzinfo=ZoneInfo("UTC"))


def _gold_sessions() -> SessionsConfig:
    return SessionsConfig(
        sessions=(
            SessionWindow(start="09:00:01", end="10:14:59"),
            SessionWindow(start="10:30:01", end="11:29:59"),
            SessionWindow(start="13:30:01", end="14:59:59"),
            SessionWindow(start="21:00:00", end="02:30:00"),
        )
    )


def _quote(symbol: str, price: float) -> LegQuote:
    return LegQuote(symbol, symbol, price, bid_price=price - 1, ask_price=price + 1)


def test_two_pairs_open_and_close_independently_in_one_poll(tmp_path, caplog):
    lithium = pair(
        open_low=0.8852,
        open_high=0.9158,
        close_target=0.9002,
        close_tolerance=0.0002,
    )
    gold = pair(
        name="gold2704 / gold2702",
        leading="SHFE.au2704",
        trailing="SHFE.au2702",
        leading_lots=1,
        trailing_lots=2,
        open_low=0.995,
        open_high=1.0075,
        close_target=1.0025,
        close_tolerance=0.0002,
    )
    storage = Storage(tmp_path / "eagle.sqlite3")
    periods = prime(storage, lithium, "long")
    prime(storage, gold, "long")
    engine = Engine(
        storage=storage,
        market=object(),
        executor=PaperExecutor(),
        pairs=(lithium, gold),
        order_type="limit",
        clock=lambda: WHEN,
        **periods,
    )
    try:
        first = {
            "GFEX.li2706": _quote("GFEX.li2706", 80000),
            "GFEX.lc2705": _quote("GFEX.lc2705", 100000),
            "SHFE.au2704": _quote("SHFE.au2704", 500),
            "SHFE.au2702": _quote("SHFE.au2702", 500),
        }
        with caplog.at_level(logging.INFO, logger="eagle.engine"):
            opened = engine.step(first)
        assert opened[lithium.name] == "open"
        assert opened[gold.name] == "hold"
        assert "pair=lithium hydroxide / lithium carbonate" in caplog.text
        assert "pair=gold2704 / gold2702" in caplog.text
        assert "leading=GFEX.li2706" in caplog.text
        assert "trailing=SHFE.au2702" in caplog.text
        second = {
            "GFEX.li2706": _quote("GFEX.li2706", 90020),
            "GFEX.lc2705": _quote("GFEX.lc2705", 100000),
            "SHFE.au2704": _quote("SHFE.au2704", 495),
            "SHFE.au2702": _quote("SHFE.au2702", 500),
        }
        closed = engine.step(second)
        assert closed[lithium.name] == "close"
        assert closed[gold.name] == "open"
        lithium_rows = [row for row in storage.rows("trades") if row["pair"] == lithium.name]
        gold_rows = [row for row in storage.rows("trades") if row["pair"] == gold.name]
        assert [row["event"] for row in lithium_rows] == ["open", "close"]
        assert [row["event"] for row in gold_rows] == ["open"]
        assert engine.position_for(lithium.name) is None
        assert engine.position_for(gold.name) is not None
        assert engine.position_for(gold.name).side == "long_leading"
    finally:
        storage.close()


def test_unequal_lots_drive_fees_and_pnl(tmp_path):
    fees = LegFees("fixed", 1000, 0.02, 20, 20, 20)
    gold = ContractPair(
        name="gold2704 / gold2702",
        leading_leg=ContractLeg("SHFE.au2704", 1, fees),
        trailing_leg=ContractLeg("SHFE.au2702", 2, fees),
        price_ratio=PriceRatio(0.995, 1.0075, 1.0025, 0.0002),
        sessions=SessionsConfig(),
    )
    storage = Storage(tmp_path / "eagle.sqlite3")
    engine = Engine(
        storage=storage,
        market=object(),
        executor=PaperExecutor(),
        pairs=(gold,),
        order_type="limit",
        clock=lambda: WHEN,
        **prime(storage, gold, "long"),
    )
    try:
        engine.step(
            {
                "SHFE.au2704": _quote("SHFE.au2704", 400),
                "SHFE.au2702": _quote("SHFE.au2702", 500),
            }
        )
        engine.step(
            {
                "SHFE.au2704": _quote("SHFE.au2704", 501.25),
                "SHFE.au2702": _quote("SHFE.au2702", 500),
            }
        )
        opened, closed = storage.rows("trades")
        assert opened["leading_lots"] == 1
        assert opened["trailing_lots"] == 2
        assert closed["leading_lots"] == 1
        assert closed["trailing_lots"] == 2
        volumes = [(row["leg"], row["volume"]) for row in storage.rows("orders")]
        assert volumes == [
            ("leading", 1),
            ("trailing", 2),
            ("leading", 1),
            ("trailing", 2),
        ]
        open_fees = pair_fees(fees, fees, "open", 1, 2, 400, 500)
        close_fees = pair_fees(fees, fees, "close_today", 1, 2, 501.25, 500)
        gross = pair_pnl(LONG_LEADING, 1, 2, 1000, 1000, 400, 500, 501.25, 500)
        assert open_fees == 60
        assert close_fees == 60
        assert gross == 101250
        assert opened["fees"] == open_fees
        assert closed["fees"] == close_fees
        assert closed["pnl"] == gross - open_fees - close_fees
    finally:
        storage.close()


def test_gold_night_runs_while_lithium_stays_closed(tmp_path):
    lithium = pair()
    gold = pair(
        name="gold2704 / gold2702",
        leading="SHFE.au2704",
        trailing="SHFE.au2702",
        leading_lots=1,
        trailing_lots=2,
        sessions=_gold_sessions(),
        open_low=0.995,
        open_high=1.0075,
        close_target=1.0025,
        close_tolerance=0.0002,
    )
    polls: list[int] = []

    class _Market:
        def poll(self):
            polls.append(1)
            return {
                "GFEX.li2706": _quote("GFEX.li2706", 80000),
                "GFEX.lc2705": _quote("GFEX.lc2705", 100000),
                "SHFE.au2704": _quote("SHFE.au2704", 400),
                "SHFE.au2702": _quote("SHFE.au2702", 500),
            }

    storage = Storage(tmp_path / "eagle.sqlite3")
    moment = datetime(2026, 12, 12, 1, 0, 0, tzinfo=SH)
    # Lithium is outside its session, so only gold is primed. Seeding lithium
    # would leave rows the closed pair never polled.
    engine = Engine(
        storage=storage,
        market=_Market(),
        executor=PaperExecutor(),
        pairs=(lithium, gold),
        order_type="limit",
        clock=lambda: moment,
        **prime(storage, gold, "long"),
    )
    try:
        engine.run(max_polls=1)
        assert polls == [1]
        assert {row["pair"] for row in storage.rows("ticks")} == {gold.name}
        assert storage.rows("ticks")[-1]["ratio"] == 0.8
        assert [row["pair"] for row in storage.rows("trades")] == [gold.name]
        assert engine.position_for(lithium.name) is None
        assert engine.position_for(gold.name) is not None
    finally:
        storage.close()


def test_one_api_subscribes_to_every_leg(tmp_path):
    loaded = load_config(_config(tmp_path))
    subscribed: list[str] = []

    class _Api:
        def get_quote(self, symbol: str):
            subscribed.append(symbol)
            return SimpleNamespace(
                last_price=100.0,
                bid_price1=99.0,
                ask_price1=101.0,
                underlying_symbol=symbol,
            )

        def wait_update(self, deadline=None):
            return False

    api = _Api()
    market = TqMarket(
        api,
        tuple(
            symbol
            for pair in loaded.contract_pairs
            for symbol in (pair.leading_leg.symbol, pair.trailing_leg.symbol)
        ),
        loaded.poll_interval_seconds,
    )
    quotes = market.poll()
    assert subscribed == [
        "GFEX.li2706",
        "GFEX.lc2705",
        "GFEX.ps2702",
        "GFEX.si2702",
        "SHFE.au2704",
        "SHFE.au2702",
        "SHFE.ag2704",
        "SHFE.ag2702",
    ]
    assert set(quotes) == set(subscribed)
    assert market.api is api


def _config(tmp_path, extra: str = ""):
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    text = (root / "config.example.yaml").read_text(encoding="utf-8")
    text = text.replace('db_path: "eagle.sqlite3"', f'db_path: "{tmp_path / "eagle.sqlite3"}"')
    text = text.replace("poll_interval_seconds: 4", "poll_interval_seconds: 0.01")
    path = tmp_path / "config.yaml"
    path.write_text(text + extra, encoding="utf-8")
    return path
