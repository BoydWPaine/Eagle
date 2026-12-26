"""Slippage prices and the sequential open / close flow.

Pure helpers decide the limit and the next step. `SlippageExecutor` drives a
TqApi-like object (`get_quote`, `insert_order`, `cancel_order`, `wait_update`,
`get_trade`) through `TqExecutor`. Paper fills do not use this module.

`order_wait_s`, `slippage_ticks`, and `order_retry_times` come from config.
`Engine` passes them into `execute_spread`. The constructor defaults match
the config defaults.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from eagle.config import DEFAULT_ORDER_RETRY_TIMES, DEFAULT_ORDER_WAIT_S, DEFAULT_SLIPPAGE_TICKS
from eagle.execution import (
    REJECTED,
    ExecutionError,
    FillReport,
    OrderReport,
    OrderRequest,
    TqExecutor,
)
from eagle.fees import same_trading_day
from eagle.strategy import CLOSE, LEADING, OFFSET_CLOSE, OPEN, TRAILING

logger = logging.getLogger(__name__)

BUY = "BUY"
SELL = "SELL"
OFFSET_CLOSETODAY = "CLOSETODAY"
_SHFE_INE = frozenset({"SHFE", "INE"})

OPEN_FILLED = "slippage open filled"
TRAILING_RETRY = "slippage trailing retry"
LEADING_PARTIAL = "slippage leading partial unwind"
LEADING_ZERO = "slippage leading zero fill"
URGENT_RETRY = "slippage urgent-close retry"
CLOSE_RETRY = "slippage close retry"
CLOSE_FILLED = "slippage close filled"
CLOSE_STOPPED = "slippage close stopped"
TRAILING_STOPPED = "slippage trailing stopped"
UNWIND_STOPPED = "slippage urgent unwind stopped"


@dataclass(frozen=True)
class SpreadLeg:
    role: str
    quote_symbol: str
    order_symbol: str
    direction: str
    offset: str
    volume: int
    tick_size: float
    reference_price: float
    bid: float | None
    ask: float | None


@dataclass(frozen=True)
class SpreadPlan:
    pair: str
    action: str
    side: str
    order_type: str
    leading: SpreadLeg
    trailing: SpreadLeg
    # Set on a close of a stored position. An urgent unwind leaves this empty
    # because those lots were opened in the same call.
    opened_at: str | None = None
    decided_at: str | None = None


@dataclass(frozen=True)
class _Slice:
    leg: SpreadLeg
    offset: str
    volume: int


@dataclass(frozen=True)
class SpreadResult:
    reports: tuple[OrderReport, ...]
    outcome: str
    leading_price: float | None = None
    trailing_price: float | None = None


def aggressive_limit(
    direction: str,
    bid: float | None,
    ask: float | None,
    last: float,
    tick_size: float,
    ticks: int,
) -> tuple[float, bool]:
    """Buy at ask + ticks * tick, sell at bid - ticks * tick.

    A missing, non-finite, or non-positive book side falls back to the last
    price with the same offset. The bool is True when that fallback was used.
    """
    if direction not in (BUY, SELL):
        raise ValueError(f"unknown direction {direction}")
    if isinstance(ticks, bool) or not isinstance(ticks, int) or ticks < 0:
        raise ValueError("ticks must be an integer >= 0")
    step = _usable(tick_size)
    base_last = _usable(last)
    if step is None or base_last is None:
        raise ValueError("tick size and last price must be positive finite numbers")
    if direction == BUY:
        book = _usable(ask)
        sign = 1.0
    else:
        book = _usable(bid)
        sign = -1.0
    used_fallback = book is None
    base = base_last if used_fallback else book
    step_d = Decimal(str(step))
    signed = Decimal(ticks) if sign > 0 else -Decimal(ticks)
    raw = Decimal(str(base)) + signed * step_d
    return _on_tick(raw, step_d), used_fallback


def attempt_ticks(slippage_ticks: int, attempt: int, *, urgent: bool) -> int:
    """N on the first open or close send. 2N on every retry and every urgent close."""
    if urgent or attempt > 0:
        return slippage_ticks * 2
    return slippage_ticks


def opening_action(filled: int, requested: int) -> str:
    """After the leading leg waits: 'trail', 'unwind', or 'abort'."""
    if requested <= 0:
        raise ValueError("requested volume must be positive")
    if filled >= requested:
        return "trail"
    if filled > 0:
        return "unwind"
    return "abort"


def unfilled_volume(requested: int, filled: int) -> int:
    if filled >= requested:
        return 0
    if filled <= 0:
        return requested
    return requested - filled


def close_offsets(
    symbol: str,
    direction: str,
    volume: int,
    position: object | None,
    *,
    same_day: bool,
) -> tuple[tuple[str, int], ...]:
    """Split a close into `(offset, volume)` slices.

    GFEX and every other exchange stay on `CLOSE`. SHFE and INE use
    `CLOSETODAY` for lots the position still marks as today, and `CLOSE` for
    yesterday's lots. A missing position falls back to `CLOSETODAY` when the
    lots were opened on this Beijing date, otherwise `CLOSE`.
    """
    if volume <= 0:
        return ()
    if _exchange(symbol) not in _SHFE_INE:
        return ((OFFSET_CLOSE, volume),)
    buckets = _position_buckets(position, direction)
    if buckets is None:
        offset = OFFSET_CLOSETODAY if same_day else OFFSET_CLOSE
        return ((offset, volume),)
    today, history = buckets
    today_vol = min(volume, today)
    rest = volume - today_vol
    history_vol = min(rest, history)
    leftover = rest - history_vol
    parts: list[tuple[str, int]] = []
    if today_vol > 0:
        parts.append((OFFSET_CLOSETODAY, today_vol))
    close_vol = history_vol + leftover
    if close_vol > 0:
        parts.append((OFFSET_CLOSE, close_vol))
    if not parts:
        offset = OFFSET_CLOSETODAY if same_day else OFFSET_CLOSE
        return ((offset, volume),)
    return tuple(parts)


def volume_weighted_price(fills: list[FillReport] | tuple[FillReport, ...]) -> float:
    total = 0
    weighted = 0.0
    for fill in fills:
        if fill.volume <= 0:
            continue
        total += fill.volume
        weighted += fill.price * fill.volume
    if total <= 0:
        raise ExecutionError("cannot price a leg with no fills")
    return weighted / total


class SlippageExecutor:
    """Open one leg at a time. Close both legs together, then chase remainders."""

    def __init__(
        self,
        api: object,
        order_wait_s: float = DEFAULT_ORDER_WAIT_S,
        slippage_ticks: int = DEFAULT_SLIPPAGE_TICKS,
        order_retry_times: int = DEFAULT_ORDER_RETRY_TIMES,
    ) -> None:
        self.api = api
        self.order_wait_s = float(order_wait_s)
        self.slippage_ticks = slippage_ticks
        self.order_retry_times = _require_retry_times(order_retry_times)
        self._sender = TqExecutor(api, order_wait_s=self.order_wait_s)
        self._sleeper: Callable[[float], None] = time.sleep
        self._order_wait_s = self.order_wait_s
        self._order_retry_times = self.order_retry_times

    def execute_spread(
        self,
        plan: SpreadPlan,
        *,
        order_wait_s: float | None = None,
        slippage_ticks: int | None = None,
        order_retry_times: int | None = None,
        sleeper: Callable[[float], None] | None = None,
    ) -> SpreadResult:
        wait = self.order_wait_s if order_wait_s is None else float(order_wait_s)
        ticks = self.slippage_ticks if slippage_ticks is None else slippage_ticks
        retries = (
            self.order_retry_times
            if order_retry_times is None
            else _require_retry_times(order_retry_times)
        )
        self._sender.order_wait_s = wait
        self._order_wait_s = wait
        self._order_retry_times = retries
        self._sleeper = sleeper if sleeper is not None else time.sleep
        if plan.action == OPEN:
            return self._open(plan, ticks, retries)
        if plan.action == CLOSE:
            return self._close(plan, ticks, retries)
        raise ExecutionError(f"no slippage flow for action {plan.action}")

    def _open(self, plan: SpreadPlan, slippage_ticks: int, order_retry_times: int) -> SpreadResult:
        leading = plan.leading
        ticks = attempt_ticks(slippage_ticks, 0, urgent=False)
        first = self._submit_one(
            plan,
            leading,
            leading.volume,
            leading.direction,
            leading.offset,
            ticks,
            refresh=False,
            retry_label=None,
            attempt=0,
        )
        filled = first.filled_volume
        action = opening_action(filled, leading.volume)
        if action == "abort":
            logger.warning(
                "pair=%s %s symbol=%s side=%s; cancelled, no trade",
                plan.pair,
                LEADING_ZERO,
                leading.quote_symbol,
                leading.direction,
            )
            return SpreadResult((first,), "aborted")
        if action == "unwind":
            urgent_ticks = attempt_ticks(slippage_ticks, 0, urgent=True)
            direction = _opposite(leading.direction)
            logger.warning(
                "pair=%s %s filled=%s of %s; urgent close %s %s lots at %s ticks",
                plan.pair,
                LEADING_PARTIAL,
                filled,
                leading.volume,
                direction,
                filled,
                urgent_ticks,
            )
            urgent = SpreadLeg(
                role=leading.role,
                quote_symbol=leading.quote_symbol,
                order_symbol=leading.order_symbol,
                direction=direction,
                offset=OFFSET_CLOSE,
                volume=filled,
                tick_size=leading.tick_size,
                reference_price=leading.reference_price,
                bid=leading.bid,
                ask=leading.ask,
            )
            # These lots were opened in this call, so a missing broker
            # position is same-day even when the plan has no stored open.
            chased = self._drain(
                plan,
                self._close_slices(plan, urgent, filled, same_day=True),
                slippage_ticks,
                order_retry_times,
                refresh_first=True,
                urgent=True,
                retry_label=URGENT_RETRY,
            )
            if _filled_volume(chased) < filled:
                logger.error(
                    "pair=%s %s after order_retry_times=%s attempts; "
                    "unfilled remainder will wait for the next poll",
                    plan.pair,
                    UNWIND_STOPPED,
                    order_retry_times,
                )
            return SpreadResult((first, *chased), "unwound")
        chased = self._chase(
            plan,
            plan.trailing,
            plan.trailing.volume,
            slippage_ticks,
            order_retry_times,
            refresh_first=True,
            urgent=False,
            retry_label=TRAILING_RETRY,
        )
        if _filled_volume(chased) < plan.trailing.volume:
            logger.error(
                "pair=%s %s after order_retry_times=%s attempts; "
                "unfilled remainder will wait for the next poll",
                plan.pair,
                TRAILING_STOPPED,
                order_retry_times,
            )
            return SpreadResult((first, *chased), "incomplete")
        leading_px = volume_weighted_price(_fills_of((first,)))
        trailing_px = volume_weighted_price(_fills_of(chased))
        logger.info(
            "pair=%s %s leading_price=%s trailing_price=%s",
            plan.pair,
            OPEN_FILLED,
            _px(leading_px),
            _px(trailing_px),
        )
        return SpreadResult((first, *chased), "filled", leading_px, trailing_px)

    def _close(self, plan: SpreadPlan, slippage_ticks: int, order_retry_times: int) -> SpreadResult:
        same_day = _opened_same_day(plan)
        slices: list[_Slice] = []
        slices.extend(
            self._close_slices(plan, plan.leading, plan.leading.volume, same_day=same_day)
        )
        slices.extend(
            self._close_slices(plan, plan.trailing, plan.trailing.volume, same_day=same_day)
        )
        reports = self._drain(
            plan,
            slices,
            slippage_ticks,
            order_retry_times,
            refresh_first=False,
            urgent=False,
            retry_label=CLOSE_RETRY,
        )
        if (
            _filled_for(reports, LEADING) < plan.leading.volume
            or _filled_for(reports, TRAILING) < plan.trailing.volume
        ):
            logger.error(
                "pair=%s %s after order_retry_times=%s attempts; "
                "unfilled remainder will wait for the next poll",
                plan.pair,
                CLOSE_STOPPED,
                order_retry_times,
            )
            return SpreadResult(reports, "incomplete")
        leading_px = volume_weighted_price(_fills_for(reports, LEADING))
        trailing_px = volume_weighted_price(_fills_for(reports, TRAILING))
        logger.info(
            "pair=%s %s leading_price=%s trailing_price=%s",
            plan.pair,
            CLOSE_FILLED,
            _px(leading_px),
            _px(trailing_px),
        )
        return SpreadResult(reports, "filled", leading_px, trailing_px)

    def _close_slices(
        self,
        plan: SpreadPlan,
        leg: SpreadLeg,
        volume: int,
        *,
        same_day: bool,
    ) -> list[_Slice]:
        if leg.offset != OFFSET_CLOSE:
            return [_Slice(leg, leg.offset, volume)]
        position = self._position(leg.order_symbol)
        parts = close_offsets(
            leg.order_symbol,
            leg.direction,
            volume,
            position,
            same_day=same_day,
        )
        return [_Slice(leg, offset, part) for offset, part in parts]

    def _position(self, symbol: str) -> object | None:
        getter = getattr(self.api, "get_position", None)
        if not callable(getter):
            return None
        try:
            return getter(symbol)
        except Exception:
            logger.exception("pair position read failed for %s", symbol)
            return None

    def _chase(
        self,
        plan: SpreadPlan,
        leg: SpreadLeg,
        volume: int,
        slippage_ticks: int,
        order_retry_times: int,
        *,
        refresh_first: bool,
        urgent: bool,
        retry_label: str,
    ) -> tuple[OrderReport, ...]:
        return self._drain(
            plan,
            [_Slice(leg, leg.offset, volume)],
            slippage_ticks,
            order_retry_times,
            refresh_first=refresh_first,
            urgent=urgent,
            retry_label=retry_label,
        )

    def _drain(
        self,
        plan: SpreadPlan,
        slices: list[_Slice],
        slippage_ticks: int,
        order_retry_times: int,
        *,
        refresh_first: bool,
        urgent: bool,
        retry_label: str,
    ) -> tuple[OrderReport, ...]:
        reports: list[OrderReport] = []
        pending = list(slices)
        attempt = 0
        while pending and attempt < order_retry_times:
            ticks = attempt_ticks(slippage_ticks, attempt, urgent=urgent)
            refresh = refresh_first or attempt > 0
            requests: list[OrderRequest] = []
            for sl in pending:
                request = self._request(
                    plan,
                    sl.leg,
                    sl.volume,
                    sl.leg.direction,
                    sl.offset,
                    ticks,
                    refresh=refresh,
                )
                _log_send(plan, sl.leg, request, ticks)
                if attempt > 0:
                    _log_retry(plan, retry_label, attempt, ticks, sl.leg, request)
                requests.append(request)
            batch = self._sender.submit(requests)
            reports.extend(batch)
            nxt: list[_Slice] = []
            last_attempt = attempt + 1 >= order_retry_times
            for sl, report in zip(pending, batch, strict=True):
                left = unfilled_volume(report.request.volume, report.filled_volume)
                if left <= 0:
                    continue
                nxt.append(_Slice(sl.leg, report.request.offset, left))
                self._pause_if_rejected(plan, report, pause=not last_attempt)
            pending = nxt
            attempt += 1
        return tuple(reports)

    def _pause_if_rejected(
        self, plan: SpreadPlan, report: OrderReport, *, pause: bool = True
    ) -> None:
        if report.status != REJECTED:
            return
        logger.error(
            "pair=%s slippage order rejected symbol=%s side=%s offset=%s volume=%s last_msg=%s",
            plan.pair,
            report.request.symbol,
            report.request.direction,
            report.request.offset,
            report.request.volume,
            report.message,
        )
        if pause:
            self._sleeper(self._order_wait_s)

    def _submit_one(
        self,
        plan: SpreadPlan,
        leg: SpreadLeg,
        volume: int,
        direction: str,
        offset: str,
        ticks: int,
        *,
        refresh: bool,
        retry_label: str | None,
        attempt: int,
    ) -> OrderReport:
        request = self._request(plan, leg, volume, direction, offset, ticks, refresh=refresh)
        _log_send(plan, leg, request, ticks)
        if retry_label is not None:
            _log_retry(plan, retry_label, attempt, ticks, leg, request)
        return self._sender.submit([request])[0]

    def _request(
        self,
        plan: SpreadPlan,
        leg: SpreadLeg,
        volume: int,
        direction: str,
        offset: str,
        ticks: int,
        *,
        refresh: bool,
    ) -> OrderRequest:
        bid, ask, last = self._book(plan, leg, refresh=refresh)
        limit: float | None
        if plan.order_type == "market":
            limit = None
        elif plan.order_type == "limit":
            limit, fallback = aggressive_limit(direction, bid, ask, last, leg.tick_size, ticks)
            if fallback:
                book_side = "ask" if direction == BUY else "bid"
                signed = ticks if direction == BUY else -ticks
                logger.warning(
                    "pair=%s symbol=%s side=%s has no usable %s book; using last price %+d ticks",
                    plan.pair,
                    leg.quote_symbol,
                    direction,
                    book_side,
                    signed,
                )
        else:
            raise ExecutionError("order_type must be market or limit")
        return OrderRequest(
            leg=leg.role,
            symbol=leg.order_symbol,
            direction=direction,
            offset=offset,
            volume=volume,
            limit_price=limit,
            reference_price=last,
        )

    def _book(
        self,
        plan: SpreadPlan,
        leg: SpreadLeg,
        *,
        refresh: bool,
    ) -> tuple[float | None, float | None, float]:
        if not refresh:
            return leg.bid, leg.ask, leg.reference_price
        quote = self.api.get_quote(leg.quote_symbol)
        last = _usable(getattr(quote, "last_price", None))
        if last is None:
            logger.warning(
                "pair=%s symbol=%s fresh last price is missing or not positive; "
                "using decision last",
                plan.pair,
                leg.quote_symbol,
            )
            last = leg.reference_price
        return (
            _usable(getattr(quote, "bid_price1", None)),
            _usable(getattr(quote, "ask_price1", None)),
            last,
        )


def _require_retry_times(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ExecutionError("order_retry_times must be an integer >= 1")
    return value


def _fills_of(reports: tuple[OrderReport, ...] | list[OrderReport]) -> list[FillReport]:
    found: list[FillReport] = []
    for report in reports:
        found.extend(report.fills)
    return found


def _fills_for(reports: tuple[OrderReport, ...] | list[OrderReport], role: str) -> list[FillReport]:
    found: list[FillReport] = []
    for report in reports:
        if report.request.leg == role:
            found.extend(report.fills)
    return found


def _filled_volume(reports: tuple[OrderReport, ...] | list[OrderReport]) -> int:
    return sum(report.filled_volume for report in reports)


def _filled_for(reports: tuple[OrderReport, ...] | list[OrderReport], role: str) -> int:
    return sum(report.filled_volume for report in reports if report.request.leg == role)


def _opposite(direction: str) -> str:
    if direction == BUY:
        return SELL
    if direction == SELL:
        return BUY
    raise ExecutionError(f"unknown direction {direction}")


def _log_send(plan: SpreadPlan, leg: SpreadLeg, request: OrderRequest, ticks: int) -> None:
    logger.info(
        "pair=%s slippage send leg=%s symbol=%s side=%s offset=%s volume=%s ticks=%s limit=%s",
        plan.pair,
        leg.role,
        leg.order_symbol,
        request.direction,
        request.offset,
        request.volume,
        ticks,
        _px(request.limit_price) if request.limit_price is not None else "none",
    )


def _log_retry(
    plan: SpreadPlan,
    label: str,
    attempt: int,
    ticks: int,
    leg: SpreadLeg,
    request: OrderRequest,
) -> None:
    limit = "none" if request.limit_price is None else _px(request.limit_price)
    logger.info(
        "pair=%s %s attempt=%s ticks=%s symbol=%s side=%s unfilled=%s limit=%s",
        plan.pair,
        label,
        attempt,
        ticks,
        leg.quote_symbol,
        request.direction,
        request.volume,
        limit,
    )


def _px(price: float) -> str:
    return format(price, ".10g")


def _on_tick(value: Decimal, step: Decimal) -> float:
    units = (value / step).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return float(units * step)


def _exchange(symbol: str) -> str:
    text = symbol.strip()
    if "@" in text:
        text = text.split("@", 1)[1]
    return text.split(".", 1)[0].upper()


def _position_buckets(position: object | None, direction: str) -> tuple[int, int] | None:
    """Today and history lots for the side this close reduces, or None."""
    if position is None:
        return None
    if direction == SELL:
        today_name, history_name = "pos_long_today", "pos_long_his"
    elif direction == BUY:
        today_name, history_name = "pos_short_today", "pos_short_his"
    else:
        return None
    today = _lot_count(getattr(position, today_name, None))
    history = _lot_count(getattr(position, history_name, None))
    if today is None or history is None:
        return None
    if today + history <= 0:
        return None
    return today, history


def _lot_count(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value < 0:
        return None
    return int(value)


def _opened_same_day(plan: SpreadPlan) -> bool:
    if not plan.opened_at or not plan.decided_at:
        return True
    return same_trading_day(
        datetime.fromisoformat(plan.opened_at),
        datetime.fromisoformat(plan.decided_at),
    )


def _usable(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        return None
    return number
