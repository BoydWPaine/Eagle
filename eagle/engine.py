"""One poll: decide from the ratio series, store the tick, then open, close, or hold."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from eagle.config import (
    DEFAULT_ORDER_RETRY_TIMES,
    DEFAULT_ORDER_WAIT_S,
    DEFAULT_SLIPPAGE_TICKS,
    ContractPair,
)
from eagle.execution import FILLED, ExecutionError, OrderReport, OrderRequest, PaperExecutor
from eagle.fees import close_fee_kind, net_pnl, pair_fees
from eagle.market import LegQuote
from eagle.sessions import is_open, next_open
from eagle.slippage import SpreadLeg, SpreadPlan
from eagle.storage import Storage, StoredPosition
from eagle.strategy import (
    CLOSE,
    DEFAULT_PERIOD_LONG,
    DEFAULT_PERIOD_SHORT,
    HOLD,
    LEADING,
    OPEN,
    TRAILING,
    Decision,
    StrategyParams,
    decide,
    leg_instructions,
    pair_pnl,
    price_ratio,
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
        pairs: tuple[ContractPair, ...],
        order_type: str,
        clock: Clock | None = None,
        sleeper: Sleeper | None = None,
        ignore_sessions: bool = False,
        order_wait_s: float = DEFAULT_ORDER_WAIT_S,
        slippage_ticks: int = DEFAULT_SLIPPAGE_TICKS,
        order_retry_times: int = DEFAULT_ORDER_RETRY_TIMES,
        period_short: int = DEFAULT_PERIOD_SHORT,
        period_long: int = DEFAULT_PERIOD_LONG,
    ) -> None:
        if order_type not in ("market", "limit"):
            raise ExecutionError("order_type must be market or limit")
        if not pairs:
            raise ExecutionError("at least one contract pair is required")
        self.storage = storage
        self.market = market
        self.executor = executor
        self.pairs = pairs
        self.order_type = order_type
        self.order_wait_s = float(order_wait_s)
        self.slippage_ticks = slippage_ticks
        self.order_retry_times = _require_retry_times(order_retry_times)
        self.period_short = _require_period(period_short, "period_short")
        self.period_long = _require_period(period_long, "period_long")
        self.clock = clock or (lambda: datetime.now(UTC))
        self.sleeper = sleeper or time.sleep
        self.ignore_sessions = ignore_sessions
        self.positions: dict[str, StoredPosition | None] = {
            pair.name: storage.open_position(pair.name) for pair in pairs
        }
        # Startup history only. Each later poll is appended once in _observe.
        # The tick row is inserted after the decision, so it is not in this
        # load and must not be read back into the series on the same poll.
        self._window = max(self.period_short, self.period_long)
        self._ratios: dict[str, list[float]] = {
            pair.name: storage.pair_ratios(pair.name, self._window) for pair in pairs
        }

    def position_for(self, name: str) -> StoredPosition | None:
        return self.positions[name]

    def run(self, max_polls: int | None = None) -> None:
        polls = 0
        while max_polls is None or polls < max_polls:
            if not self.ignore_sessions:
                self._wait_until_any_open()
            quotes = self.market.poll()
            self.step(quotes, respect_sessions=not self.ignore_sessions)
            polls += 1

    def _wait_until_any_open(self) -> None:
        """Sleep only when every enforced pair is closed."""
        announced: dict[str, datetime] = {}
        while True:
            now = self.clock()
            if any(self._runnable(pair, now) for pair in self.pairs):
                return
            soonest: datetime | None = None
            for pair in self.pairs:
                if not pair.sessions.enforce:
                    continue
                opens_at = next_open(now, pair.sessions)
                if soonest is None or opens_at < soonest:
                    soonest = opens_at
                if opens_at != announced.get(pair.name):
                    self._log_idle(pair, opens_at)
                    announced[pair.name] = opens_at
            if soonest is None:
                return
            remaining = (soonest - now.astimezone(UTC)).total_seconds()
            delay = min(remaining, IDLE_CHECK_SECONDS) if remaining > 0 else IDLE_CHECK_SECONDS
            self.sleeper(delay)

    def _runnable(self, pair: ContractPair, now: datetime) -> bool:
        if self.ignore_sessions or not pair.sessions.enforce:
            return True
        return is_open(now, pair.sessions)

    def step(
        self,
        quotes: Mapping[str, LegQuote],
        *,
        respect_sessions: bool = False,
    ) -> dict[str, str]:
        """Evaluate every pair. Session gating applies only when run() asks for it."""
        now = self.clock() if respect_sessions else None
        results: dict[str, str] = {}
        for pair in self.pairs:
            if respect_sessions and not self._runnable(pair, now):
                continue
            results[pair.name] = self._step_pair(pair, quotes)
        return results

    def _step_pair(self, pair: ContractPair, quotes: Mapping[str, LegQuote]) -> str:
        leading = quotes.get(pair.leading_leg.symbol)
        trailing = quotes.get(pair.trailing_leg.symbol)
        if leading is None or trailing is None:
            missing = pair.leading_leg.symbol if leading is None else pair.trailing_leg.symbol
            logger.warning("pair=%s missing quote for %s", pair.name, missing)
            return "skip"
        if not _price_ok(leading.last_price) or not _price_ok(trailing.last_price):
            logger.warning(
                "pair=%s skipping poll because a last price is missing or not positive",
                pair.name,
            )
            return "skip"
        ratio = price_ratio(leading.last_price, trailing.last_price)
        ratio_float = float(ratio)
        # Append before the insert below. Reading ticks again here would
        # count this poll twice if the row had already been written.
        series = tuple(self._observe(pair.name, ratio_float))
        position = self.positions[pair.name]
        side = position.side if position is not None else "flat"
        params = StrategyParams(
            open_low=pair.price_ratio.open_low,
            open_high=pair.price_ratio.open_high,
            close_target=pair.price_ratio.close_target,
            close_tolerance=pair.price_ratio.close_tolerance,
        )
        decision = decide(
            side,
            ratio,
            params,
            series,
            period_short=self.period_short,
            period_long=self.period_long,
        )
        ts = self._timestamp()
        logger.info(
            "pair=%s ratio=%.6f leading=%s %.2f bid=%s ask=%s "
            "trailing=%s %.2f bid=%s ask=%s position=%s action=%s",
            pair.name,
            ratio_float,
            leading.symbol,
            leading.last_price,
            _log_px(leading.bid_price),
            _log_px(leading.ask_price),
            trailing.symbol,
            trailing.last_price,
            _log_px(trailing.bid_price),
            _log_px(trailing.ask_price),
            side,
            decision.action,
        )
        self.storage.insert_tick(
            ts=ts,
            pair=pair.name,
            leading_symbol=leading.symbol,
            trailing_symbol=trailing.symbol,
            leading_price=leading.last_price,
            trailing_price=trailing.last_price,
            ratio=ratio_float,
        )
        self.storage.commit()
        if decision.action == HOLD:
            return HOLD
        runner = getattr(self.executor, "execute_spread", None)
        if callable(runner):
            return self._step_slippage(pair, decision, leading, trailing, ratio_float, ts, runner)
        try:
            requests = self._requests(pair, decision, leading, trailing)
        except ExecutionError as exc:
            logger.error("pair=%s %s", pair.name, exc)
            return "error"
        reports = self.executor.submit(requests)
        _log_reports(pair.name, reports)
        try:
            self._persist_reports(pair, reports, ts)
            if not _fully_filled(reports):
                self.storage.commit()
                logger.error("pair=%s legs were not all filled; position left unchanged", pair.name)
                return "incomplete"
            self.positions[pair.name] = self._stage_trade(
                pair,
                decision,
                leading.last_price,
                trailing.last_price,
                ratio_float,
                ts,
            )
            self.storage.commit()
        except Exception:
            self.storage.rollback()
            raise
        return decision.action

    def _observe(self, name: str, ratio: float) -> list[float]:
        """Append one poll and keep only the last max-period points."""
        series = self._ratios[name]
        series.append(ratio)
        extra = len(series) - self._window
        if extra > 0:
            del series[:extra]
        return series

    def _requests(
        self,
        pair: ContractPair,
        decision: Decision,
        leading: LegQuote,
        trailing: LegQuote,
    ) -> list[OrderRequest]:
        if decision.side is None:
            raise ExecutionError("missing side on a trade decision")
        position = self.positions[pair.name]
        if decision.action == CLOSE and position is not None:
            leading_lots = position.leading_lots
            trailing_lots = position.trailing_lots
        else:
            leading_lots = pair.leading_leg.lots
            trailing_lots = pair.trailing_leg.lots
        quotes = {LEADING: leading, TRAILING: trailing}
        requests: list[OrderRequest] = []
        for leg in leg_instructions(decision.action, decision.side, leading_lots, trailing_lots):
            quote = quotes[leg.leg]
            if quote.tradable_symbol.startswith("KQ."):
                raise ExecutionError(
                    f"{quote.symbol} has no tradable underlying yet; refusing to send the order"
                )
            limit_price = (
                None
                if self.order_type == "market"
                else _limit_price(pair.name, quote, leg.direction)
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

    def _step_slippage(
        self,
        pair: ContractPair,
        decision: Decision,
        leading: LegQuote,
        trailing: LegQuote,
        ratio: float,
        ts: str,
        runner: object,
    ) -> str:
        try:
            plan = self._spread_plan(pair, decision, leading, trailing, ts)
        except ExecutionError as exc:
            logger.error("pair=%s %s", pair.name, exc)
            return "error"
        result = runner(
            plan,
            order_wait_s=self.order_wait_s,
            slippage_ticks=self.slippage_ticks,
            order_retry_times=self.order_retry_times,
            sleeper=self.sleeper,
        )
        _log_reports(pair.name, result.reports)
        try:
            self._persist_reports(pair, list(result.reports), ts)
            if result.outcome == "filled":
                if result.leading_price is None or result.trailing_price is None:
                    raise ExecutionError("filled spread is missing a fill price")
                self.positions[pair.name] = self._stage_trade(
                    pair,
                    decision,
                    result.leading_price,
                    result.trailing_price,
                    ratio,
                    ts,
                )
                self.storage.commit()
                return decision.action
            self.storage.commit()
        except Exception:
            self.storage.rollback()
            raise
        return "incomplete"

    def _spread_plan(
        self,
        pair: ContractPair,
        decision: Decision,
        leading: LegQuote,
        trailing: LegQuote,
        ts: str,
    ) -> SpreadPlan:
        if decision.side is None:
            raise ExecutionError("missing side on a trade decision")
        position = self.positions[pair.name]
        if decision.action == CLOSE and position is not None:
            leading_lots = position.leading_lots
            trailing_lots = position.trailing_lots
        else:
            leading_lots = pair.leading_leg.lots
            trailing_lots = pair.trailing_leg.lots
        quotes = {LEADING: leading, TRAILING: trailing}
        legs: dict[str, SpreadLeg] = {}
        for instr in leg_instructions(decision.action, decision.side, leading_lots, trailing_lots):
            quote = quotes[instr.leg]
            if quote.tradable_symbol.startswith("KQ."):
                raise ExecutionError(
                    f"{quote.symbol} has no tradable underlying yet; refusing to send the order"
                )
            tick = (
                pair.leading_leg.fees.tick_size
                if instr.leg == LEADING
                else pair.trailing_leg.fees.tick_size
            )
            legs[instr.leg] = SpreadLeg(
                role=instr.leg,
                quote_symbol=quote.symbol,
                order_symbol=quote.tradable_symbol,
                direction=instr.direction,
                offset=instr.offset,
                volume=instr.volume,
                tick_size=tick,
                reference_price=quote.last_price,
                bid=quote.bid_price,
                ask=quote.ask_price,
            )
        opened_at = None
        if decision.action == CLOSE and position is not None:
            opened_at = position.ts
        return SpreadPlan(
            pair=pair.name,
            action=decision.action,
            side=decision.side,
            order_type=self.order_type,
            leading=legs[LEADING],
            trailing=legs[TRAILING],
            opened_at=opened_at,
            decided_at=ts,
        )

    def _persist_reports(self, pair: ContractPair, reports: list[OrderReport], ts: str) -> None:
        for report in reports:
            request = report.request
            order_id = self.storage.insert_order(
                ts=ts,
                pair=pair.name,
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
        pair: ContractPair,
        decision: Decision,
        leading_price: float,
        trailing_price: float,
        ratio: float,
        ts: str,
    ) -> StoredPosition | None:
        if decision.side is None:
            raise ExecutionError("missing side on a trade decision")
        position = self.positions[pair.name]
        if decision.action == OPEN:
            fees = pair_fees(
                pair.leading_leg.fees,
                pair.trailing_leg.fees,
                OPEN,
                pair.leading_leg.lots,
                pair.trailing_leg.lots,
                leading_price,
                trailing_price,
            )
            self.storage.insert_trade(
                ts=ts,
                pair=pair.name,
                event=OPEN,
                side=decision.side,
                leading_lots=pair.leading_leg.lots,
                trailing_lots=pair.trailing_leg.lots,
                leading_price=leading_price,
                trailing_price=trailing_price,
                ratio=ratio,
                pnl=None,
                fees=fees,
            )
            return StoredPosition(
                pair=pair.name,
                side=decision.side,
                leading_lots=pair.leading_leg.lots,
                trailing_lots=pair.trailing_leg.lots,
                leading_price=leading_price,
                trailing_price=trailing_price,
                ratio=ratio,
                ts=ts,
                fees=fees,
            )
        if position is None:
            raise ExecutionError("close requested with no open position")
        kind = close_fee_kind(datetime.fromisoformat(position.ts), datetime.fromisoformat(ts))
        close_fees = pair_fees(
            pair.leading_leg.fees,
            pair.trailing_leg.fees,
            kind,
            position.leading_lots,
            position.trailing_lots,
            leading_price,
            trailing_price,
        )
        gross = pair_pnl(
            position.side,
            position.leading_lots,
            position.trailing_lots,
            pair.leading_leg.fees.lot_size,
            pair.trailing_leg.fees.lot_size,
            position.leading_price,
            position.trailing_price,
            leading_price,
            trailing_price,
        )
        self.storage.insert_trade(
            ts=ts,
            pair=pair.name,
            event=CLOSE,
            side=position.side,
            leading_lots=position.leading_lots,
            trailing_lots=position.trailing_lots,
            leading_price=leading_price,
            trailing_price=trailing_price,
            ratio=ratio,
            pnl=net_pnl(gross, position.fees, close_fees),
            fees=close_fees,
        )
        return None

    def _timestamp(self) -> str:
        moment = self.clock()
        if moment.tzinfo is None:
            raise ExecutionError("clock must return a timezone-aware datetime")
        return moment.isoformat()

    def _log_idle(self, pair: ContractPair, opens_at: datetime) -> None:
        zone = ZoneInfo(pair.sessions.timezone)
        beijing = opens_at.astimezone(zone)
        local = opens_at.astimezone()
        logger.info(
            "idle outside GFEX session; pair=%s next open Beijing %s local %s",
            pair.name,
            beijing.isoformat(timespec="seconds"),
            local.isoformat(timespec="seconds"),
        )


def _require_period(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ExecutionError(f"{name} must be an integer >= 1")
    return value


def _require_retry_times(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ExecutionError("order_retry_times must be an integer >= 1")
    return value


def _log_reports(pair_name: str, reports: list[OrderReport] | tuple[OrderReport, ...]) -> None:
    for report in reports:
        price = report.request.limit_price
        logger.info(
            "pair=%s order %s %s %s %s volume=%s price=%s status=%s filled=%s %s",
            pair_name,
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


def _price_ok(price: float) -> bool:
    return math.isfinite(price) and price > 0


def _limit_price(pair_name: str, quote: LegQuote, direction: str) -> float:
    """Cross the spread: buy at the ask, sell at the bid.

    A missing, non-finite, or non-positive side falls back to the last price.
    tick_size is not consulted.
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
            "pair=%s %s %s has no usable %s; using last price",
            pair_name,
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
    """Last prices for sim and backtest when no TqSdk session is opened.

    Every pair sees the same leading and trailing prices on a poll, so each
    pair's ratio matches the built-in sequence 0.80, 0.88, 0.90, 0.90.
    """

    def __init__(
        self,
        pairs: tuple[ContractPair, ...],
        interval_s: float,
        quotes: tuple[tuple[float, float], ...] = OFFLINE_QUOTES,
    ) -> None:
        self.pairs = pairs
        self.interval_s = interval_s
        self.quotes = quotes
        self.index = 0

    def poll(self) -> dict[str, LegQuote]:
        if self.interval_s > 0:
            time.sleep(self.interval_s)
        leading_px, trailing_px = self.quotes[self.index % len(self.quotes)]
        self.index += 1
        found: dict[str, LegQuote] = {}
        for pair in self.pairs:
            found[pair.leading_leg.symbol] = _offline_quote(pair.leading_leg.symbol, leading_px)
            found[pair.trailing_leg.symbol] = _offline_quote(pair.trailing_leg.symbol, trailing_px)
        return found


def run_offline_session(
    config: object,
    mode: str,
    max_polls: int | None = None,
    ignore_sessions: bool = False,
) -> None:
    """Run sim or backtest without TqAuth.

    `sim` polls until interrupted, or until `max_polls` when that is set.
    `backtest` replays one cycle and returns.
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
        names = ", ".join(pair.name for pair in config.contract_pairs)
        engine = Engine(
            storage=storage,
            market=OfflineFeed(config.contract_pairs, interval),
            executor=PaperExecutor(),
            pairs=config.contract_pairs,
            order_type=config.order_type,
            ignore_sessions=ignore_sessions,
            order_retry_times=config.order_retry_times,
            period_short=config.period_short,
            period_long=config.period_long,
        )
        logger.info(
            "offline %s: no TqAuth pairs=%s db=%s",
            mode,
            names,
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


def leg_symbols(pairs: tuple[ContractPair, ...]) -> tuple[str, ...]:
    """Configured quote symbols in pair order, leading then trailing."""
    symbols: list[str] = []
    for pair in pairs:
        symbols.append(pair.leading_leg.symbol)
        symbols.append(pair.trailing_leg.symbol)
    return tuple(symbols)


__all__ = ["Engine", "leg_symbols", "run_offline_session"]
