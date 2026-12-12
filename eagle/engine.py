"""One poll: store the ratio, then open, close, or hold."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from eagle.config import FeesConfig, read_fees
from eagle.execution import FILLED, ExecutionError, OrderReport, OrderRequest, PaperExecutor
from eagle.fees import close_fee_kind, net_pnl, spread_fees
from eagle.market import LegQuote
from eagle.sessions import SessionsConfig, is_open, next_open
from eagle.storage import Storage, StoredPosition
from eagle.strategy import (
    CLOSE,
    HOLD,
    OPEN,
    Decision,
    StrategyParams,
    decide,
    lce_ratio,
    leg_instructions,
    trade_pnl,
)

logger = logging.getLogger(__name__)

Clock = Callable[[], datetime]
Sleeper = Callable[[float], None]

# Recheck at least this often so a sleep cannot run past the next open.
IDLE_CHECK_SECONDS = 60.0


class Engine:
    def __init__(
        self,
        storage: Storage,
        market: object,
        executor: object,
        params: StrategyParams,
        lots: int,
        order_type: str,
        clock: Clock | None = None,
        sleeper: Sleeper | None = None,
        sessions: SessionsConfig | None = None,
        enforce_sessions: bool = True,
        fees: FeesConfig | None = None,
    ) -> None:
        if order_type not in ("market", "limit"):
            raise ExecutionError("order_type must be market or limit")
        self.storage = storage
        self.market = market
        self.executor = executor
        self.params = params
        self.lots = lots
        self.order_type = order_type
        self.clock = clock or (lambda: datetime.now(UTC))
        self.sleeper = sleeper or time.sleep
        self.sessions = sessions if sessions is not None else SessionsConfig()
        self.enforce_sessions = enforce_sessions
        self.fees = fees if fees is not None else read_fees(self.sessions)
        self.position = storage.open_position()

    def run(self, max_polls: int | None = None) -> None:
        polls = 0
        while max_polls is None or polls < max_polls:
            if self.enforce_sessions:
                self._wait_until_open()
            hydroxide, carbonate = self.market.poll()
            self.step(hydroxide, carbonate)
            polls += 1

    def _wait_until_open(self) -> None:
        """Sleep outside a GFEX session. Do not poll, decide, or send orders."""
        announced: datetime | None = None
        zone = ZoneInfo(self.sessions.timezone)
        while True:
            now = self.clock()
            if is_open(now, self.sessions):
                return
            opens_at = next_open(now, self.sessions)
            if opens_at != announced:
                beijing = opens_at.astimezone(zone)
                local = opens_at.astimezone()
                logger.info(
                    "idle outside GFEX session; next open Beijing %s local %s",
                    beijing.isoformat(timespec="seconds"),
                    local.isoformat(timespec="seconds"),
                )
                announced = opens_at
            remaining = (opens_at - now.astimezone(UTC)).total_seconds()
            delay = min(remaining, IDLE_CHECK_SECONDS) if remaining > 0 else IDLE_CHECK_SECONDS
            self.sleeper(delay)

    def step(self, hydroxide: LegQuote, carbonate: LegQuote) -> str:
        if not _price_ok(hydroxide.last_price) or not _price_ok(carbonate.last_price):
            logger.warning("skipping poll because a last price is missing or not positive")
            return "skip"
        ratio = lce_ratio(hydroxide.last_price, carbonate.last_price)
        lce = float(ratio)
        side = self.position.side if self.position is not None else "flat"
        decision = decide(side, ratio, self.params)
        ts = self._timestamp()
        logger.info(
            "lce=%.6f hydroxide=%s %.2f bid=%s ask=%s "
            "carbonate=%s %.2f bid=%s ask=%s position=%s action=%s",
            lce,
            hydroxide.symbol,
            hydroxide.last_price,
            _log_px(hydroxide.bid_price),
            _log_px(hydroxide.ask_price),
            carbonate.symbol,
            carbonate.last_price,
            _log_px(carbonate.bid_price),
            _log_px(carbonate.ask_price),
            side,
            decision.action,
        )
        self.storage.insert_tick(
            ts=ts,
            hydroxide_symbol=hydroxide.symbol,
            carbonate_symbol=carbonate.symbol,
            hydroxide_price=hydroxide.last_price,
            carbonate_price=carbonate.last_price,
            lce=lce,
        )
        self.storage.commit()
        if decision.action == HOLD:
            return HOLD
        try:
            requests = self._requests(decision, hydroxide, carbonate)
        except ExecutionError as exc:
            logger.error("%s", exc)
            return "error"
        reports = self.executor.submit(requests)
        for report in reports:
            price = report.request.limit_price
            logger.info(
                "order %s %s %s %s volume=%s price=%s status=%s filled=%s %s",
                report.request.leg,
                report.request.symbol,
                report.request.direction,
                report.request.offset,
                report.request.volume,
                "none" if price is None else f"{price:.2f}",
                report.status,
                report.filled_volume,
                report.message,
            )
        try:
            self._persist_reports(reports, ts)
            if not _fully_filled(reports):
                self.storage.commit()
                logger.error("legs were not all filled; position left unchanged")
                return "incomplete"
            new_position = self._stage_trade(decision, hydroxide, carbonate, lce, ts)
            self.storage.commit()
        except Exception:
            self.storage.rollback()
            raise
        self.position = new_position
        return decision.action

    def _requests(
        self,
        decision: Decision,
        hydroxide: LegQuote,
        carbonate: LegQuote,
    ) -> list[OrderRequest]:
        if decision.side is None:
            raise ExecutionError("missing side on a trade decision")
        lots = self.position.lots if decision.action == CLOSE and self.position else self.lots
        quotes = {"hydroxide": hydroxide, "carbonate": carbonate}
        requests: list[OrderRequest] = []
        for leg in leg_instructions(decision.action, decision.side, lots):
            quote = quotes[leg.leg]
            if quote.tradable_symbol.startswith("KQ."):
                raise ExecutionError(
                    f"{quote.symbol} has no tradable underlying yet; refusing to send the order"
                )
            limit_price = (
                None if self.order_type == "market" else _limit_price(quote, leg.direction)
            )
            requests.append(
                OrderRequest(
                    leg=leg.leg,
                    symbol=quote.tradable_symbol,
                    direction=leg.direction,
                    offset=leg.offset,
                    volume=leg.volume,
                    limit_price=limit_price,
                    reference_price=quote.last_price,
                )
            )
        return requests

    def _persist_reports(self, reports: list[OrderReport], ts: str) -> None:
        for report in reports:
            request = report.request
            order_id = self.storage.insert_order(
                ts=ts,
                leg=request.leg,
                symbol=request.symbol,
                direction=request.direction,
                offset=request.offset,
                volume=request.volume,
                price=request.limit_price,
                status=report.status,
            )
            for fill in report.fills:
                self.storage.insert_fill(
                    order_id=order_id,
                    ts=ts,
                    symbol=request.symbol,
                    price=fill.price,
                    volume=fill.volume,
                )

    def _stage_trade(
        self,
        decision: Decision,
        hydroxide: LegQuote,
        carbonate: LegQuote,
        lce: float,
        ts: str,
    ) -> StoredPosition | None:
        if decision.side is None:
            raise ExecutionError("missing side on a trade decision")
        if decision.action == OPEN:
            fees = spread_fees(
                self.fees,
                OPEN,
                self.lots,
                hydroxide.last_price,
                carbonate.last_price,
            )
            self.storage.insert_trade(
                ts=ts,
                event=OPEN,
                side=decision.side,
                lots=self.lots,
                hydroxide_price=hydroxide.last_price,
                carbonate_price=carbonate.last_price,
                lce=lce,
                pnl=None,
                fees=fees,
            )
            return StoredPosition(
                side=decision.side,
                lots=self.lots,
                hydroxide_price=hydroxide.last_price,
                carbonate_price=carbonate.last_price,
                lce=lce,
                ts=ts,
                fees=fees,
            )
        if self.position is None:
            raise ExecutionError("close requested with no open position")
        kind = close_fee_kind(datetime.fromisoformat(self.position.ts), datetime.fromisoformat(ts))
        close_fees = spread_fees(
            self.fees,
            kind,
            self.position.lots,
            hydroxide.last_price,
            carbonate.last_price,
        )
        gross = trade_pnl(
            self.position.side,
            self.position.lots,
            self.position.hydroxide_price,
            self.position.carbonate_price,
            hydroxide.last_price,
            carbonate.last_price,
        )
        self.storage.insert_trade(
            ts=ts,
            event=CLOSE,
            side=self.position.side,
            lots=self.position.lots,
            hydroxide_price=hydroxide.last_price,
            carbonate_price=carbonate.last_price,
            lce=lce,
            pnl=net_pnl(gross, self.position.fees, close_fees),
            fees=close_fees,
        )
        return None

    def _timestamp(self) -> str:
        moment = self.clock()
        if moment.tzinfo is None:
            raise ExecutionError("clock must return a timezone-aware datetime")
        return moment.isoformat()


def _price_ok(price: float) -> bool:
    return math.isfinite(price) and price > 0


def _limit_price(quote: LegQuote, direction: str) -> float:
    """Cross the spread: buy at the ask, sell at the bid.

    A missing, non-finite, or non-positive side falls back to the last price.
    """
    if direction == "BUY":
        side, raw = "ask", quote.ask_price
    elif direction == "SELL":
        side, raw = "bid", quote.bid_price
    else:
        raise ExecutionError(f"unknown direction {direction}")
    chosen = _positive_price(raw)
    if chosen is None:
        logger.warning(
            "%s %s has no usable %s; using last price",
            quote.symbol,
            direction,
            side,
        )
        return quote.last_price
    return chosen


def _positive_price(price: float | None) -> float | None:
    if isinstance(price, bool) or not isinstance(price, (int, float)):
        return None
    number = float(price)
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _log_px(price: float | None) -> str:
    if isinstance(price, bool) or not isinstance(price, (int, float)):
        return "na"
    number = float(price)
    if not math.isfinite(number):
        return "na"
    return f"{number:.2f}"


def _fully_filled(reports: list[OrderReport]) -> bool:
    if not reports:
        return False
    return all(
        report.status == FILLED and report.filled_volume == report.request.volume
        for report in reports
    )


OFFLINE_QUOTES = (
    (80000.0, 100000.0),
    (88000.0, 100000.0),
    (90000.0, 100000.0),
    (90000.0, 100000.0),
)
# Sim and backtest have no live book. Quote a two-sided market around last.
OFFLINE_HALF_SPREAD = 10.0


class OfflineFeed:
    """Last prices for sim and backtest when no TqSdk session is opened."""

    def __init__(
        self,
        hydroxide_symbol: str,
        carbonate_symbol: str,
        interval_s: float,
        quotes: tuple[tuple[float, float], ...] = OFFLINE_QUOTES,
    ) -> None:
        self.hydroxide_symbol = hydroxide_symbol
        self.carbonate_symbol = carbonate_symbol
        self.interval_s = interval_s
        self.quotes = quotes
        self.index = 0

    def poll(self) -> tuple[LegQuote, LegQuote]:
        if self.interval_s > 0:
            time.sleep(self.interval_s)
        hydroxide, carbonate = self.quotes[self.index % len(self.quotes)]
        self.index += 1
        return (
            _offline_quote(self.hydroxide_symbol, hydroxide),
            _offline_quote(self.carbonate_symbol, carbonate),
        )


def run_offline_session(
    config: object,
    mode: str,
    max_polls: int | None = None,
    ignore_sessions: bool = False,
) -> None:
    """Run sim or backtest without TqAuth.

    `sim` polls until interrupted. `backtest` replays one cycle and returns.
    """
    if mode not in {"sim", "backtest"}:
        raise ExecutionError("offline session is only for sim or backtest")
    polls = max_polls
    if mode == "backtest" and polls is None:
        polls = len(OFFLINE_QUOTES)
    interval = float(config.poll_interval_seconds) if mode == "sim" and max_polls is None else 0.0
    db_path = Path(config.db_path)
    if str(db_path.parent) not in {"", "."}:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    storage = Storage(db_path)
    try:
        enforce = bool(config.sessions.enforce) and not ignore_sessions
        engine = Engine(
            storage=storage,
            market=OfflineFeed(
                config.hydroxide_symbol,
                config.carbonate_symbol,
                interval,
            ),
            executor=PaperExecutor(),
            params=config.strategy_params(),
            lots=config.lots,
            order_type=config.order_type,
            sessions=config.sessions,
            enforce_sessions=enforce,
            fees=config.fees,
        )
        logger.info(
            "offline %s: no TqAuth hydroxide=%s carbonate=%s db=%s",
            mode,
            config.hydroxide_symbol,
            config.carbonate_symbol,
            db_path,
        )
        engine.run(max_polls=polls)
    finally:
        storage.close()


def _offline_quote(symbol: str, last: float) -> LegQuote:
    return LegQuote(
        symbol,
        _offline_tradable(symbol),
        last,
        bid_price=last - OFFLINE_HALF_SPREAD,
        ask_price=last + OFFLINE_HALF_SPREAD,
    )


def _offline_tradable(symbol: str) -> str:
    if symbol.startswith("KQ."):
        if "GFEX.li" in symbol:
            return "GFEX.li2706"
        if "GFEX.lc" in symbol:
            return "GFEX.lc2609"
    return symbol


__all__ = ["Engine", "run_offline_session"]
