"""LCE ratio and the one-position state machine.

This module is pure: it does not import TqSdk and it does not place orders.
Threshold checks use decimal values so a configured tolerance of 0.002
includes a ratio of 0.902.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

FLAT = "flat"
LONG_LEADING = "long_leading"
SHORT_LEADING = "short_leading"
SIDES = (FLAT, LONG_LEADING, SHORT_LEADING)

# Kept for trade_pnl. The dashboard seed still prices the old hydroxide book.
LONG_HYDROXIDE = "long_hydroxide"
SHORT_HYDROXIDE = "short_hydroxide"

HOLD = "hold"
OPEN = "open"
CLOSE = "close"

# Simple moving-average windows for the open rule. Config keys use these
# when the YAML omits them. The longer window is the warmup.
DEFAULT_PERIOD_SHORT = 13
DEFAULT_PERIOD_LONG = 34

LEADING = "leading"
TRAILING = "trailing"
HYDROXIDE = "hydroxide"
CARBONATE = "carbonate"
BUY = "BUY"
SELL = "SELL"
OFFSET_OPEN = "OPEN"
OFFSET_CLOSE = "CLOSE"


@dataclass(frozen=True)
class StrategyParams:
    open_low: float
    open_high: float
    close_target: float
    close_tolerance: float


@dataclass(frozen=True)
class Decision:
    action: str
    side: str | None


@dataclass(frozen=True)
class LegInstruction:
    leg: str
    direction: str
    offset: str
    volume: int


def _decimal(value: float | Decimal) -> Decimal:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("expected a finite number")
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"expected a number, got {value!r}")
    if not math.isfinite(value):
        raise ValueError("expected a finite number")
    return Decimal(str(value))


def price_ratio(leading_price: float, trailing_price: float) -> Decimal:
    """Return leading last / trailing last as a Decimal ratio."""
    leading = _decimal(leading_price)
    trailing = _decimal(trailing_price)
    if leading <= 0 or trailing <= 0:
        raise ValueError("leading and trailing prices must be positive")
    return leading / trailing


def lce_ratio(hydroxide_price: float, carbonate_price: float) -> Decimal:
    """Return hydroxide / carbonate as a Decimal ratio."""
    return price_ratio(hydroxide_price, carbonate_price)


def compute_lce(hydroxide_price: float, carbonate_price: float) -> float:
    """Return hydroxide last price / carbonate last price."""
    return float(lce_ratio(hydroxide_price, carbonate_price))


def _period(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1")
    return value


def _moving_average(ratios: Sequence[float | Decimal], period: int) -> Decimal:
    """Simple average of the last `period` points. The last point is the current poll."""
    window = ratios[-period:]
    total = sum((_decimal(item) for item in window), Decimal(0))
    return total / Decimal(period)


def decide(
    side: str,
    ratio: float | Decimal,
    params: StrategyParams,
    ratios: Sequence[float | Decimal] | None = None,
    period_short: int = DEFAULT_PERIOD_SHORT,
    period_long: int = DEFAULT_PERIOD_LONG,
) -> Decision:
    """Choose hold, open, or close. At most one position is ever open per pair.

    Flat opens long_leading only when all of these are strict:
    the ratio and both moving averages are below open_low, and the short
    average is above the long average. Flat opens short_leading only when
    the ratio and both averages are above open_high, and the short average
    is below the long average. `ratios` is that pair's polls, oldest to
    newest, and already includes the current poll once. Fewer than
    max(period_short, period_long) points holds.

    In a position, |ratio - close_target| <= close_tolerance closes both legs.
    Every other case holds, including another open signal while a position
    is already open. Equality at the open bounds does not open. The close
    check does not read the averages.
    """
    if side not in SIDES:
        raise ValueError(f"unknown position side: {side}")
    value = _decimal(ratio)
    if side != FLAT:
        distance = abs(value - _decimal(params.close_target))
        if distance <= _decimal(params.close_tolerance):
            return Decision(CLOSE, side)
        return Decision(HOLD, side)
    short = _period(period_short, "period_short")
    long = _period(period_long, "period_long")
    series = () if ratios is None else ratios
    if len(series) < max(short, long):
        return Decision(HOLD, None)
    short_ma = _moving_average(series, short)
    long_ma = _moving_average(series, long)
    open_low = _decimal(params.open_low)
    open_high = _decimal(params.open_high)
    if value < open_low and short_ma < open_low and long_ma < open_low and short_ma > long_ma:
        return Decision(OPEN, LONG_LEADING)
    if value > open_high and short_ma > open_high and long_ma > open_high and short_ma < long_ma:
        return Decision(OPEN, SHORT_LEADING)
    return Decision(HOLD, None)


def _lots(value: int, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be a positive integer")
    return value


def leg_instructions(
    action: str,
    side: str,
    leading_lots: int,
    trailing_lots: int,
) -> tuple[LegInstruction, LegInstruction]:
    """Build the two leg orders for an open or a close."""
    _lots(leading_lots, "leading_lots")
    _lots(trailing_lots, "trailing_lots")
    if action not in (OPEN, CLOSE):
        raise ValueError(f"no orders for action {action}")
    if side not in (LONG_LEADING, SHORT_LEADING):
        raise ValueError(f"no orders for side {side}")
    if action == OPEN and side == LONG_LEADING:
        leading = (BUY, OFFSET_OPEN)
        trailing = (SELL, OFFSET_OPEN)
    elif action == OPEN and side == SHORT_LEADING:
        leading = (SELL, OFFSET_OPEN)
        trailing = (BUY, OFFSET_OPEN)
    elif action == CLOSE and side == LONG_LEADING:
        leading = (SELL, OFFSET_CLOSE)
        trailing = (BUY, OFFSET_CLOSE)
    else:
        leading = (BUY, OFFSET_CLOSE)
        trailing = (SELL, OFFSET_CLOSE)
    return (
        LegInstruction(LEADING, leading[0], leading[1], leading_lots),
        LegInstruction(TRAILING, trailing[0], trailing[1], trailing_lots),
    )


def pair_pnl(
    side: str,
    leading_lots: int,
    trailing_lots: int,
    leading_lot_size: float,
    trailing_lot_size: float,
    entry_leading: float,
    entry_trailing: float,
    exit_leading: float,
    exit_trailing: float,
) -> float:
    """Gross spread PnL in CNY, before fees.

    Each leg uses its own lots and lot_size. Slippage is not included.
    The close row stores this gross minus the open fees and the close fees.
    """
    _lots(leading_lots, "leading_lots")
    _lots(trailing_lots, "trailing_lots")
    leading_size = _decimal(leading_lot_size)
    trailing_size = _decimal(trailing_lot_size)
    if leading_size <= 0 or trailing_size <= 0:
        raise ValueError("lot_size must be greater than 0")
    if side == LONG_LEADING:
        sign_leading = 1
    elif side == SHORT_LEADING:
        sign_leading = -1
    else:
        raise ValueError(f"cannot price side {side}")
    sign_trailing = -sign_leading
    leading = sign_leading * (exit_leading - entry_leading) * leading_lots * float(leading_size)
    trailing = (
        sign_trailing * (exit_trailing - entry_trailing) * trailing_lots * float(trailing_size)
    )
    return leading + trailing


def trade_pnl(
    side: str,
    lots: int,
    entry_hydroxide: float,
    entry_carbonate: float,
    exit_hydroxide: float,
    exit_carbonate: float,
) -> float:
    """Gross spread PnL in CNY, before fees.

    Both GFEX contracts are 1 ton per lot, so lots are the tonnage on each
    leg. Slippage is not included. The close row stores this gross minus
    the open fees and the close fees.
    """
    if isinstance(lots, bool) or not isinstance(lots, int) or lots < 1:
        raise ValueError("lots must be a positive integer")
    if side == LONG_HYDROXIDE:
        per_lot = (exit_hydroxide - entry_hydroxide) + (entry_carbonate - exit_carbonate)
    elif side == SHORT_HYDROXIDE:
        per_lot = (entry_hydroxide - exit_hydroxide) + (exit_carbonate - entry_carbonate)
    else:
        raise ValueError(f"cannot price side {side}")
    return per_lot * lots
