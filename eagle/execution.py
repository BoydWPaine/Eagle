"""Order requests, the live-trading guard, and executors.

`trading_backend` is pure and is what the tests lock down. Real broker
orders are used only when every live condition is true. TqSdk itself is
imported only inside `TqExecutor` methods, via the api object passed in.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Mapping
from dataclasses import dataclass

from eagle.config import Config

logger = logging.getLogger(__name__)

LIVE = "live"
SIM = "sim"
LIVE_CONFIRM_TOKEN = "YES"

# Defaults for the slippage flow. Config does not carry these yet.
DEFAULT_ORDER_WAIT_S = 2.0
DEFAULT_SLIPPAGE_TICKS = 2

FILLED = "filled"
PARTIAL = "partial"
REJECTED = "rejected"
WORKING = "working"


class ExecutionError(RuntimeError):
    """An order cannot be built or the account must not trade."""


@dataclass(frozen=True)
class OrderRequest:
    leg: str
    symbol: str
    direction: str
    offset: str
    volume: int
    limit_price: float | None
    reference_price: float


@dataclass(frozen=True)
class FillReport:
    price: float
    volume: int


@dataclass(frozen=True)
class OrderReport:
    request: OrderRequest
    status: str
    fills: tuple[FillReport, ...]
    message: str = ""

    @property
    def filled_volume(self) -> int:
        return sum(fill.volume for fill in self.fills)


def trading_backend(
    mode: str,
    live_trading_confirmed: bool,
    interactive_confirmed: bool,
) -> str:
    """Return 'live' only when mode, config, and the typed confirm all agree.

    Every other combination stays on TqSim.
    """
    if mode == LIVE and live_trading_confirmed and interactive_confirmed:
        return LIVE
    return SIM


def read_live_confirmation(stdin: object, stdout: object) -> bool:
    """True only when a terminal user types YES."""
    if not _isatty(stdin):
        stdout.write("stdin is not a terminal, so live trading is refused.\n")
        return False
    stdout.write("Type YES to send real orders. Anything else keeps the engine on TqSim: ")
    _flush(stdout)
    line = stdin.readline()
    return isinstance(line, str) and line.strip() == LIVE_CONFIRM_TOKEN


def resolve_backend(config: Config, stdin: object, stdout: object) -> str:
    """Decide live vs TqSim and tell the operator which one is in use."""
    interactive = False
    if config.mode == LIVE and config.live_trading_confirmed:
        interactive = read_live_confirmation(stdin, stdout)
    backend = trading_backend(
        config.mode,
        config.live_trading_confirmed,
        interactive,
    )
    if backend == LIVE:
        stdout.write("Live trading confirmed. Orders will go to the broker account.\n")
    else:
        stdout.write("Using TqSim. No real orders will be sent.\n")
    return backend


class PaperExecutor:
    """Fill every request at its reference price. No TqSdk calls."""

    def submit(self, requests: list[OrderRequest]) -> list[OrderReport]:
        reports: list[OrderReport] = []
        for request in requests:
            fill = FillReport(request.reference_price, request.volume)
            reports.append(OrderReport(request, FILLED, (fill,), "paper fill"))
        return reports


class TqExecutor:
    """Send queued TqSdk orders, then wait until they finish or time out.

    `order_wait_s` defaults to 2 seconds. Callers that still pass the old
    15 second wait can do so explicitly.
    """

    def __init__(self, api: object, order_wait_s: float = DEFAULT_ORDER_WAIT_S) -> None:
        self.api = api
        self.order_wait_s = order_wait_s

    def submit(self, requests: list[OrderRequest]) -> list[OrderReport]:
        pending: list[tuple[OrderRequest, object | None, str | None]] = []
        for request in requests:
            try:
                order = self.api.insert_order(
                    symbol=request.symbol,
                    direction=request.direction,
                    offset=request.offset,
                    volume=request.volume,
                    limit_price=request.limit_price,
                )
            except Exception:
                logger.exception("order rejected before send for %s", request.symbol)
                pending.append((request, None, "rejected before send"))
            else:
                pending.append((request, order, None))
        orders = [order for _, order, _ in pending if order is not None]
        if orders:
            self._wait_until_done(orders)
        return [self._report(request, order, error) for request, order, error in pending]

    def _wait_until_done(self, orders: list[object]) -> None:
        deadline = time.time() + self.order_wait_s
        self._wait(orders, deadline)
        for order in orders:
            if getattr(order, "status", "") != "FINISHED":
                try:
                    self.api.cancel_order(order)
                except Exception:
                    logger.exception("failed to cancel %s", getattr(order, "order_id", ""))
        self._wait(orders, time.time() + 5)

    def _wait(self, orders: list[object], deadline: float) -> None:
        while time.time() < deadline:
            if all(getattr(order, "status", "") == "FINISHED" for order in orders):
                return
            remaining = deadline - time.time()
            if remaining <= 0:
                return
            if not self.api.wait_update(deadline=time.time() + remaining):
                return

    def _report(
        self,
        request: OrderRequest,
        order: object | None,
        error: str | None,
    ) -> OrderReport:
        if order is None:
            return OrderReport(request, REJECTED, (), error or "rejected")
        filled = _filled_volume(order, request.volume)
        status = _status(request.volume, filled, str(getattr(order, "status", "")))
        fills = self._collect_fills(order, request, filled)
        message = str(getattr(order, "last_msg", "") or "")
        return OrderReport(request, status, fills, message)

    def _collect_fills(
        self,
        order: object,
        request: OrderRequest,
        filled: int,
    ) -> tuple[FillReport, ...]:
        collected = _fills_from_trades(self._trades_for(order))
        if collected:
            return tuple(collected)
        if filled <= 0:
            return ()
        average = _finite(getattr(order, "trade_price", None))
        if average is not None and average > 0:
            return (FillReport(average, filled),)
        fallback = request.limit_price
        if fallback is None:
            fallback = request.reference_price
        return (FillReport(float(fallback), filled),)

    def _trades_for(self, order: object) -> list[object]:
        try:
            records = getattr(order, "trade_records", None)
        except Exception:
            logger.exception("failed to read trade records for %s", getattr(order, "order_id", ""))
            records = None
        if isinstance(records, Mapping) and records:
            return list(records.values())
        try:
            trades = self.api.get_trade()
        except Exception:
            logger.exception("failed to read trades")
            return []
        order_id = getattr(order, "order_id", None)
        if not isinstance(trades, Mapping) or not order_id:
            return []
        return [trade for trade in trades.values() if getattr(trade, "order_id", None) == order_id]


def _fills_from_trades(trades: list[object]) -> list[FillReport]:
    collected: list[FillReport] = []
    for trade in trades:
        price = _finite(getattr(trade, "price", None))
        volume = getattr(trade, "volume", None)
        if price is None or isinstance(volume, bool) or not isinstance(volume, int):
            continue
        if volume <= 0:
            continue
        collected.append(FillReport(price, volume))
    return collected


def _filled_volume(order: object, requested: int) -> int:
    left = getattr(order, "volume_left", requested)
    if isinstance(left, bool) or not isinstance(left, (int, float)):
        return 0
    return max(0, requested - int(left))


def _status(requested: int, filled: int, order_status: str) -> str:
    if requested > 0 and filled >= requested:
        return FILLED
    if filled > 0:
        return PARTIAL
    if order_status == "FINISHED":
        return REJECTED
    return WORKING


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return number


def _isatty(stream: object) -> bool:
    isatty = getattr(stream, "isatty", None)
    if not callable(isatty):
        return False
    return bool(isatty())


def _flush(stream: object) -> None:
    flush = getattr(stream, "flush", None)
    if callable(flush):
        flush()
