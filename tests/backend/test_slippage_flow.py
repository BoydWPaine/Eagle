"""Slippage prices and the sequential fill flow. No TqSdk login."""

from __future__ import annotations

import logging
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.backend.support import leg, pair

from eagle.config import ContractPair
from eagle.engine import Engine
from eagle.execution import (
    DEFAULT_ORDER_WAIT_S,
    DEFAULT_SLIPPAGE_TICKS,
    FillReport,
    PaperExecutor,
    TqExecutor,
)
from eagle.fees import net_pnl, pair_fees
from eagle.market import LegQuote
from eagle.slippage import (
    CLOSE_RETRY,
    LEADING_PARTIAL,
    LEADING_ZERO,
    OPEN_FILLED,
    TRAILING_RETRY,
    URGENT_RETRY,
    SlippageExecutor,
    aggressive_limit,
    attempt_ticks,
    opening_action,
    volume_weighted_price,
)
from eagle.storage import Storage
from eagle.strategy import pair_pnl

WHEN = datetime(2026, 12, 8, 2, 0, tzinfo=UTC)
NAME = "lithium hydroxide / lithium carbonate"
LEAD = "GFEX.li2706"
TRAIL = "GFEX.lc2705"
FEE = 0.001
LEAD_TICK = 10.0
TRAIL_TICK = 1.0

POSITION_SQL = """
SELECT id, ts, pair, side, leading_lots, trailing_lots,
       leading_price, trailing_price, ratio, fees
FROM trades
WHERE pair = :pair
  AND event = 'open'
  AND id > IFNULL(
        (SELECT MAX(id) FROM trades WHERE pair = :pair AND event = 'close'),
        0
      )
ORDER BY id DESC
LIMIT 1
"""


def _position_row(storage: Storage):
    return storage.conn.execute(POSITION_SQL, {"pair": NAME}).fetchone()


def make_pair(
    *,
    leading_lots: int = 2,
    trailing_lots: int = 3,
    leading_tick: float = LEAD_TICK,
    trailing_tick: float = TRAIL_TICK,
) -> ContractPair:
    base = pair(leading_lots=leading_lots, trailing_lots=trailing_lots)
    return ContractPair(
        name=base.name,
        leading_leg=leg(
            base.leading_leg.symbol,
            leading_lots,
            mode="rate",
            lot_size=1,
            tick_size=leading_tick,
            open_fee=FEE,
            close_today=FEE,
            close_overnight=FEE,
        ),
        trailing_leg=leg(
            base.trailing_leg.symbol,
            trailing_lots,
            mode="rate",
            lot_size=1,
            tick_size=trailing_tick,
            open_fee=FEE,
            close_today=FEE,
            close_overnight=FEE,
        ),
        price_ratio=base.price_ratio,
        sessions=base.sessions,
    )


class _Print:
    def __init__(self, price: float, volume: int) -> None:
        self.price = price
        self.volume = volume


class FakeQuote:
    def __init__(self, bid: float, ask: float, last: float) -> None:
        self.bid_price1 = bid
        self.ask_price1 = ask
        self.last_price = last


@dataclass
class Script:
    volume: int
    price: float
    symbol: str | None = None
    bid: float | None = None
    ask: float | None = None
    last: float | None = None


class FakeOrder:
    def __init__(self, kwargs: dict, script: Script, order_id: str) -> None:
        self.kwargs = kwargs
        self.volume_left = int(kwargs["volume"])
        self.status = "ALIVE"
        self.order_id = order_id
        self.last_msg = ""
        self.trade_records: dict[str, _Print] = {}
        self._script = script
        self._applied = False

    def apply(self, quotes: dict[str, FakeQuote]) -> None:
        if self._applied:
            return
        self._applied = True
        volume = int(self.kwargs["volume"])
        filled = min(max(self._script.volume, 0), volume)
        self.volume_left = volume - filled
        if filled >= volume:
            self.status = "FINISHED"
        if filled > 0:
            self.trade_records["t"] = _Print(self._script.price, filled)
        if self._script.symbol is None:
            return
        quote = quotes[self._script.symbol]
        if self._script.bid is not None:
            quote.bid_price1 = self._script.bid
        if self._script.ask is not None:
            quote.ask_price1 = self._script.ask
        if self._script.last is not None:
            quote.last_price = self._script.last


class FakeApi:
    """TqApi stand-in: scripted fills, and a book that updates after each wait."""

    def __init__(self, quotes: dict[str, FakeQuote], steps: list[Script]) -> None:
        self.quotes = quotes
        self.steps = steps
        self.sent: list[dict] = []
        self.sent_batch: list[int] = []
        self.cancelled: list[FakeOrder] = []
        self._orders: list[FakeOrder] = []
        self._batch = 0
        self._ids = 0

    def get_quote(self, symbol: str) -> FakeQuote:
        return self.quotes[symbol]

    def insert_order(self, **kwargs: object) -> FakeOrder:
        if not self.steps:
            raise RuntimeError("fake api script has no fill left")
        script = self.steps.pop(0)
        self._ids += 1
        order = FakeOrder(kwargs, script, f"oid-{self._ids}")
        self.sent.append(kwargs)
        self.sent_batch.append(self._batch)
        self._orders.append(order)
        return order

    def wait_update(self, deadline: float | None = None) -> bool:
        for order in self._orders:
            order.apply(self.quotes)
        self._batch += 1
        return False

    def cancel_order(self, order: FakeOrder) -> None:
        self.cancelled.append(order)
        order.status = "FINISHED"

    def get_trade(self) -> dict:
        return {}


def _quotes(
    spec: ContractPair,
    lead_last: float,
    trail_last: float,
    *,
    lead_bid: float | None,
    lead_ask: float | None,
    trail_bid: float | None,
    trail_ask: float | None,
) -> dict[str, LegQuote]:
    return {
        spec.leading_leg.symbol: LegQuote(
            spec.leading_leg.symbol,
            spec.leading_leg.symbol,
            lead_last,
            bid_price=lead_bid,
            ask_price=lead_ask,
        ),
        spec.trailing_leg.symbol: LegQuote(
            spec.trailing_leg.symbol,
            spec.trailing_leg.symbol,
            trail_last,
            bid_price=trail_bid,
            ask_price=trail_ask,
        ),
    }


def _open_quotes(spec: ContractPair) -> dict[str, LegQuote]:
    return _quotes(
        spec,
        80000,
        100000,
        lead_bid=79000,
        lead_ask=1000,
        trail_bid=111,
        trail_ask=120,
    )


def _close_quotes(spec: ContractPair) -> dict[str, LegQuote]:
    return _quotes(
        spec,
        90000,
        100000,
        lead_bid=800,
        lead_ask=820,
        trail_bid=590,
        trail_ask=600,
    )


def _api(steps: list[Script]) -> FakeApi:
    return FakeApi(
        {
            LEAD: FakeQuote(bid=100, ask=1, last=1),
            TRAIL: FakeQuote(bid=500, ask=50, last=500),
        },
        steps,
    )


def _start(
    tmp_path: Path,
    steps: list[Script],
    spec: ContractPair | None = None,
    *,
    order_type: str = "limit",
    order_wait_s: float = DEFAULT_ORDER_WAIT_S,
    slippage_ticks: int = DEFAULT_SLIPPAGE_TICKS,
) -> SimpleNamespace:
    spec = make_pair() if spec is None else spec
    tmp_path.mkdir(parents=True, exist_ok=True)
    storage = Storage(tmp_path / "eagle.sqlite3")
    api = _api(steps)
    # Deliberately different from the engine so a test can see the engine's
    # numbers win when it calls execute_spread.
    executor = SlippageExecutor(api, order_wait_s=9.0, slippage_ticks=0)
    try:
        engine = Engine(
            storage=storage,
            market=object(),
            executor=executor,
            pairs=(spec,),
            order_type=order_type,
            clock=lambda: WHEN,
            order_wait_s=order_wait_s,
            slippage_ticks=slippage_ticks,
        )
    except Exception:
        storage.close()
        raise
    return SimpleNamespace(storage=storage, api=api, spec=spec, engine=engine, executor=executor)


def _finish(run: SimpleNamespace) -> None:
    run.storage.close()


@pytest.mark.parametrize(
    ("direction", "bid", "ask", "last", "tick", "ticks", "price", "fallback"),
    [
        ("BUY", 90, 100, 80, 20, 2, 140, False),
        ("SELL", 100, 110, 80, 0.02, 2, 99.96, False),
        ("BUY", 90, float("nan"), 80, 1, 2, 82, True),
        ("SELL", None, 110, 80, 5, 2, 70, True),
        ("SELL", 0, 110, 50, 1, 0, 50, True),
        ("BUY", 90, -1, 10, 1, 3, 13, True),
        ("BUY", 90, None, 10, 1, 3, 13, True),
    ],
)
def test_aggressive_limit_uses_each_legs_tick_and_falls_back(
    direction, bid, ask, last, tick, ticks, price, fallback
):
    got, used_fallback = aggressive_limit(direction, bid, ask, last, tick, ticks)
    assert got == pytest.approx(price)
    assert used_fallback is fallback


def test_retry_decisions():
    assert attempt_ticks(2, 0, urgent=False) == 2
    assert attempt_ticks(2, 1, urgent=False) == 4
    assert attempt_ticks(2, 0, urgent=True) == 4
    assert attempt_ticks(0, 3, urgent=True) == 0
    assert opening_action(2, 2) == "trail"
    assert opening_action(1, 2) == "unwind"
    assert opening_action(0, 2) == "abort"
    assert volume_weighted_price((FillReport(10, 1), FillReport(40, 2))) == pytest.approx(30)


def test_parameter_defaults(tmp_path):
    executor = SlippageExecutor(object())
    assert executor.order_wait_s == 2.0
    assert executor.slippage_ticks == 2
    assert TqExecutor(object()).order_wait_s == 2.0
    storage = Storage(tmp_path / "eagle.sqlite3")
    try:
        engine = Engine(
            storage=storage,
            market=object(),
            executor=PaperExecutor(),
            pairs=(pair(),),
            order_type="limit",
        )
        assert engine.order_wait_s == 2.0
        assert engine.slippage_ticks == 2
    finally:
        storage.close()


def scenario_full_fill(tmp_path: Path) -> SimpleNamespace:
    spec = make_pair()
    run = _start(
        tmp_path,
        [Script(2, 1010), Script(3, 490)],
        spec,
    )
    try:
        assert run.engine.step(_open_quotes(spec))[NAME] == "open"
    except Exception:
        _finish(run)
        raise
    return run


def test_full_fill_open_records_vwap_fills(tmp_path):
    run = scenario_full_fill(tmp_path)
    try:
        api = run.api
        assert api.steps == []
        assert api.cancelled == []
        assert [row["limit_price"] for row in api.sent] == [1020, 498]
        assert [row["volume"] for row in api.sent] == [2, 3]
        assert api.sent_batch[0] != api.sent_batch[1]
        assert run.executor._sender.order_wait_s == 2.0
        trade = run.storage.rows("trades")[0]
        assert trade["leading_price"] == pytest.approx(1010)
        assert trade["trailing_price"] == pytest.approx(490)
        assert trade["ratio"] == pytest.approx(0.8)
        assert trade["leading_price"] != 80000
        fees = pair_fees(
            run.spec.leading_leg.fees,
            run.spec.trailing_leg.fees,
            "open",
            2,
            3,
            1010,
            490,
        )
        last_fees = pair_fees(
            run.spec.leading_leg.fees,
            run.spec.trailing_leg.fees,
            "open",
            2,
            3,
            80000,
            100000,
        )
        assert trade["fees"] == pytest.approx(fees)
        assert fees != pytest.approx(last_fees)
        assert [row["price"] for row in run.storage.rows("orders")] == [1020, 498]
        assert [row["price"] for row in run.storage.rows("fills")] == [1010, 490]
        position = run.storage.open_position(NAME)
        assert position is not None
        assert position.leading_price == pytest.approx(1010)
        row = _position_row(run.storage)
        assert row["leading_price"] == pytest.approx(1010)
        assert row["id"] == trade["id"]
    finally:
        _finish(run)


def scenario_trailing_retry(tmp_path: Path) -> SimpleNamespace:
    spec = make_pair()
    run = _start(
        tmp_path,
        [
            Script(2, 1010, symbol=TRAIL, bid=480),
            Script(1, 10, symbol=TRAIL, bid=450),
            Script(2, 40),
        ],
        spec,
    )
    try:
        assert run.engine.step(_open_quotes(spec))[NAME] == "open"
    except Exception:
        _finish(run)
        raise
    return run


def test_trailing_retries_remainder_at_2n_from_a_fresh_book(tmp_path):
    run = scenario_trailing_retry(tmp_path)
    try:
        api = run.api
        assert api.steps == []
        assert [row["limit_price"] for row in api.sent] == [1020, 478, 446]
        assert [row["volume"] for row in api.sent] == [2, 3, 2]
        assert [row["leg"] for row in run.storage.rows("orders")] == [
            "leading",
            "trailing",
            "trailing",
        ]
        assert len(api.cancelled) == 1
        trade = run.storage.rows("trades")[0]
        assert trade["trailing_price"] == pytest.approx(30)
        assert run.storage.open_position(NAME) is not None
    finally:
        _finish(run)


def scenario_partial(tmp_path: Path) -> SimpleNamespace:
    spec = make_pair()
    run = _start(
        tmp_path,
        [Script(1, 1010, symbol=LEAD, bid=900), Script(1, 860)],
        spec,
    )
    try:
        assert run.engine.step(_open_quotes(spec))[NAME] == "incomplete"
    except Exception:
        _finish(run)
        raise
    return run


def test_leading_partial_cancels_and_urgently_closes_at_2n(tmp_path):
    run = scenario_partial(tmp_path)
    try:
        api = run.api
        assert api.steps == []
        assert len(api.sent) == 2
        assert api.sent[0]["limit_price"] == 1020
        assert api.sent[0]["offset"] == "OPEN"
        assert api.sent[0]["direction"] == "BUY"
        assert api.sent[1]["direction"] == "SELL"
        assert api.sent[1]["offset"] == "CLOSE"
        assert api.sent[1]["volume"] == 1
        assert api.sent[1]["limit_price"] == 860
        assert len(api.cancelled) == 1
        assert run.storage.rows("trades") == []
        assert run.storage.open_position(NAME) is None
        assert _position_row(run.storage) is None
        orders = run.storage.rows("orders")
        assert [row["status"] for row in orders] == ["partial", "filled"]
        assert orders[1]["volume"] == 1
    finally:
        _finish(run)


def scenario_zero(tmp_path: Path) -> SimpleNamespace:
    spec = make_pair()
    run = _start(tmp_path, [Script(0, 0)], spec)
    try:
        assert run.engine.step(_open_quotes(spec))[NAME] == "incomplete"
    except Exception:
        _finish(run)
        raise
    return run


def test_leading_zero_fill_cancels_and_records_no_trade(tmp_path):
    run = scenario_zero(tmp_path)
    try:
        api = run.api
        assert api.steps == []
        assert len(api.sent) == 1
        assert api.sent[0]["limit_price"] == 1020
        assert len(api.cancelled) == 1
        assert run.storage.rows("trades") == []
        assert run.storage.rows("fills") == []
        assert run.storage.rows("orders")[0]["status"] == "rejected"
        assert run.storage.open_position(NAME) is None
        assert _position_row(run.storage) is None
    finally:
        _finish(run)


def scenario_urgent(tmp_path: Path) -> SimpleNamespace:
    spec = make_pair(leading_lots=4, trailing_lots=2)
    run = _start(
        tmp_path,
        [
            Script(3, 1010, symbol=LEAD, bid=900),
            Script(1, 850, symbol=LEAD, bid=880),
            Script(2, 830),
        ],
        spec,
    )
    try:
        assert run.engine.step(_open_quotes(spec))[NAME] == "incomplete"
    except Exception:
        _finish(run)
        raise
    return run


def test_urgent_close_retries_remainder_at_2n(tmp_path):
    run = scenario_urgent(tmp_path)
    try:
        api = run.api
        assert api.steps == []
        assert [row["limit_price"] for row in api.sent] == [1020, 860, 840]
        assert [row["volume"] for row in api.sent] == [4, 3, 2]
        assert [row["offset"] for row in api.sent] == ["OPEN", "CLOSE", "CLOSE"]
        assert [row["direction"] for row in api.sent] == ["BUY", "SELL", "SELL"]
        assert len(api.cancelled) == 2
        assert run.storage.rows("trades") == []
        assert run.storage.open_position(NAME) is None
    finally:
        _finish(run)


def scenario_close(tmp_path: Path) -> SimpleNamespace:
    spec = make_pair()
    run = _start(
        tmp_path,
        [
            Script(2, 1010),
            Script(3, 490),
            Script(2, 770, symbol=TRAIL, ask=700),
            Script(0, 0),
            Script(3, 710),
        ],
        spec,
    )
    try:
        assert run.engine.step(_open_quotes(spec))[NAME] == "open"
        assert run.engine.step(_close_quotes(spec))[NAME] == "close"
    except Exception:
        _finish(run)
        raise
    return run


def test_close_sends_both_legs_then_retries_the_remainder_at_2n(tmp_path):
    run = scenario_close(tmp_path)
    try:
        api = run.api
        assert api.steps == []
        closes = [
            (kwargs, batch)
            for kwargs, batch in zip(api.sent, api.sent_batch, strict=True)
            if kwargs["offset"] == "CLOSE"
        ]
        assert [kwargs["limit_price"] for kwargs, _batch in closes] == [780, 602, 704]
        assert [kwargs["volume"] for kwargs, _batch in closes] == [2, 3, 3]
        close_orders = [row for row in run.storage.rows("orders") if row["offset"] == "CLOSE"]
        assert [row["leg"] for row in close_orders] == ["leading", "trailing", "trailing"]
        assert closes[0][1] == closes[1][1]
        assert closes[2][1] != closes[0][1]
        opened, closed = run.storage.rows("trades")
        assert opened["leading_price"] == pytest.approx(1010)
        assert opened["trailing_price"] == pytest.approx(490)
        assert closed["leading_price"] == pytest.approx(770)
        assert closed["trailing_price"] == pytest.approx(710)
        gross = pair_pnl(
            "long_leading",
            2,
            3,
            1,
            1,
            1010,
            490,
            770,
            710,
        )
        last_gross = pair_pnl(
            "long_leading",
            2,
            3,
            1,
            1,
            80000,
            100000,
            90000,
            100000,
        )
        close_fees = pair_fees(
            run.spec.leading_leg.fees,
            run.spec.trailing_leg.fees,
            "close_today",
            2,
            3,
            770,
            710,
        )
        assert closed["pnl"] == pytest.approx(net_pnl(gross, opened["fees"], close_fees))
        assert gross != pytest.approx(last_gross)
        assert run.engine.position_for(NAME) is None
        assert run.storage.open_position(NAME) is None
        assert _position_row(run.storage) is None
    finally:
        _finish(run)


def test_missing_ask_falls_back_to_last_plus_ticks_and_warns(tmp_path, caplog):
    spec = make_pair()
    quotes = _open_quotes(spec)
    quotes[LEAD] = LegQuote(LEAD, LEAD, 80000, bid_price=79000, ask_price=None)
    run = _start(tmp_path, [Script(2, 80020), Script(3, 490)], spec)
    try:
        with caplog.at_level(logging.WARNING, logger="eagle.slippage"):
            assert run.engine.step(quotes)[NAME] == "open"
        assert run.api.sent[0]["limit_price"] == 80020
        assert run.api.sent[1]["limit_price"] == 498
        warnings = [
            record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING
        ]
        assert len(warnings) == 1
        message = warnings[0]
        assert "pair=" in message
        assert NAME in message
        assert LEAD in message
        assert "side=BUY" in message
        assert "ask" in message
    finally:
        _finish(run)


def test_market_orders_keep_a_null_limit(tmp_path, caplog):
    spec = make_pair()
    run = _start(tmp_path, [Script(2, 1010), Script(3, 490)], spec, order_type="market")
    try:
        with caplog.at_level(logging.WARNING, logger="eagle.slippage"):
            assert run.engine.step(_open_quotes(spec))[NAME] == "open"
        assert [row["limit_price"] for row in run.api.sent] == [None, None]
        assert caplog.records == []
        assert run.storage.rows("trades")[0]["leading_price"] == pytest.approx(1010)
    finally:
        _finish(run)


def test_unwind_leaves_no_phantom_position(tmp_path):
    spec = make_pair()
    run = _start(
        tmp_path,
        [
            Script(2, 1010),
            Script(3, 490),
            Script(2, 770),
            Script(3, 710),
            Script(1, 1010, symbol=LEAD, bid=900),
            Script(1, 860),
        ],
        spec,
    )
    try:
        assert run.engine.step(_open_quotes(spec))[NAME] == "open"
        opened = _position_row(run.storage)
        assert opened is not None
        assert run.storage.open_position(NAME) is not None
        assert run.engine.step(_close_quotes(spec))[NAME] == "close"
        assert run.engine.step(_open_quotes(spec))[NAME] == "incomplete"
        assert len(run.storage.rows("trades")) == 2
        assert run.storage.open_position(NAME) is None
        assert _position_row(run.storage) is None
        assert run.engine.position_for(NAME) is None
        orders = run.storage.rows("orders")
        assert orders[-2]["offset"] == "OPEN"
        assert orders[-2]["status"] == "partial"
        assert orders[-1]["offset"] == "CLOSE"
        assert orders[-1]["status"] == "filled"
        assert run.storage.rows("fills")[-1]["volume"] == 1
    finally:
        _finish(run)


def demo_events() -> None:
    """Run every logged event against the fake api. Used for the proof excerpt."""
    events = (
        ("full fill open", scenario_full_fill),
        ("trailing retry", scenario_trailing_retry),
        ("leading partial unwind", scenario_partial),
        ("leading zero fill", scenario_zero),
        ("urgent-close retry", scenario_urgent),
        ("close retry", scenario_close),
    )
    demo = logging.getLogger("eagle.slippage.demo")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for label, scenario in events:
            demo.info("=== %s ===", label)
            run = scenario(root / label)
            _finish(run)


def test_event_log_covers_each_slippage_event(caplog):
    with caplog.at_level(logging.INFO):
        demo_events()
    text = caplog.text
    for phrase in (
        OPEN_FILLED,
        TRAILING_RETRY,
        LEADING_PARTIAL,
        LEADING_ZERO,
        URGENT_RETRY,
        CLOSE_RETRY,
    ):
        assert phrase in text
