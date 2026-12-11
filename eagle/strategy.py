"""LCE ratio and the one-position state machine.

This module is pure: it does not import TqSdk and it does not place orders.
Threshold checks use decimal values so a configured tolerance of 0.002
includes a ratio of 0.902.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal

FLAT = "flat"
LONG_HYDROXIDE = "long_hydroxide"
SHORT_HYDROXIDE = "short_hydroxide"
SIDES = (FLAT, LONG_HYDROXIDE, SHORT_HYDROXIDE)

HOLD = "hold"
OPEN = "open"
CLOSE = "close"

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


def lce_ratio(hydroxide_price: float, carbonate_price: float) -> Decimal:
    """Return hydroxide / carbonate as a Decimal ratio."""
    hydroxide = _decimal(hydroxide_price)
    carbonate = _decimal(carbonate_price)
    if hydroxide <= 0 or carbonate <= 0:
        raise ValueError("hydroxide and carbonate prices must be positive")
    return hydroxide / carbonate


def compute_lce(hydroxide_price: float, carbonate_price: float) -> float:
    """Return hydroxide last price / carbonate last price."""
    return float(lce_ratio(hydroxide_price, carbonate_price))


def decide(
    side: str,
    lce: float | Decimal,
    params: StrategyParams,
) -> Decision:
    """Choose hold, open, or close. At most one position is ever open.

    Flat and LCE < open_low opens long_hydroxide (buy hydroxide, sell carbonate).
    Flat and LCE > open_high opens short_hydroxide.
    In a position, |LCE - close_target| <= close_tolerance closes both legs.
    Every other case holds, including another open signal while a position
    is already open.
    """
    if side not in SIDES:
        raise ValueError(f"unknown position side: {side}")
    ratio = _decimal(lce)
    if side != FLAT:
        distance = abs(ratio - _decimal(params.close_target))
        if distance <= _decimal(params.close_tolerance):
            return Decision(CLOSE, side)
        return Decision(HOLD, side)
    if ratio < _decimal(params.open_low):
        return Decision(OPEN, LONG_HYDROXIDE)
    if ratio > _decimal(params.open_high):
        return Decision(OPEN, SHORT_HYDROXIDE)
    return Decision(HOLD, None)


def leg_instructions(action: str, side: str, lots: int) -> tuple[LegInstruction, LegInstruction]:
    """Build the two equal-size leg orders for an open or a close."""
    if isinstance(lots, bool) or not isinstance(lots, int) or lots < 1:
        raise ValueError("lots must be a positive integer")
    if action not in (OPEN, CLOSE):
        raise ValueError(f"no orders for action {action}")
    if side not in (LONG_HYDROXIDE, SHORT_HYDROXIDE):
        raise ValueError(f"no orders for side {side}")
    if action == OPEN and side == LONG_HYDROXIDE:
        hydroxide = (BUY, OFFSET_OPEN)
        carbonate = (SELL, OFFSET_OPEN)
    elif action == OPEN and side == SHORT_HYDROXIDE:
        hydroxide = (SELL, OFFSET_OPEN)
        carbonate = (BUY, OFFSET_OPEN)
    elif action == CLOSE and side == LONG_HYDROXIDE:
        hydroxide = (SELL, OFFSET_CLOSE)
        carbonate = (BUY, OFFSET_CLOSE)
    else:
        hydroxide = (BUY, OFFSET_CLOSE)
        carbonate = (SELL, OFFSET_CLOSE)
    return (
        LegInstruction(HYDROXIDE, hydroxide[0], hydroxide[1], lots),
        LegInstruction(CARBONATE, carbonate[0], carbonate[1], lots),
    )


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
