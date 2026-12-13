"""Per-leg exchange fees and the Beijing same-day close rule.

Pure functions. No TqSdk and no database.
"""

from __future__ import annotations

from datetime import date, datetime

from eagle.config import FeesConfig, InstrumentFees, LegFees
from eagle.sessions import SessionsConfig, _in_zone

OPEN = "open"
CLOSE_TODAY = "close_today"
CLOSE_OVERNIGHT = "close_overnight"
FEE_KINDS = (OPEN, CLOSE_TODAY, CLOSE_OVERNIGHT)
FIXED = "fixed"
RATE = "rate"

# Same default zone the session clock uses. `_in_zone` rejects naive datetimes.
_BEIJING = SessionsConfig(timezone="Asia/Shanghai")


def gfex_trading_date(moment: datetime) -> date:
    """Beijing calendar date of a timezone-aware instant.

    Conversion goes through `eagle.sessions._in_zone`: UTC first, then
    `Asia/Shanghai`. A naive datetime is rejected.
    """
    return _in_zone(moment, _BEIJING).date()


def same_trading_day(open_ts: datetime, close_ts: datetime) -> bool:
    """True when the close falls on the open's Beijing date."""
    return gfex_trading_date(open_ts) == gfex_trading_date(close_ts)


def close_fee_kind(open_ts: datetime, close_ts: datetime) -> str:
    """`close_today` on the open's Beijing date, otherwise `close_overnight`."""
    if same_trading_day(open_ts, close_ts):
        return CLOSE_TODAY
    return CLOSE_OVERNIGHT


def leg_fee(mode: str, lots: int, price: float, lot_size: float, fee_value: float) -> float:
    """Fee for one leg.

    fixed: ``lots * fee_per_lot``
    rate: ``lots * price * lot_size * rate``
    """
    if isinstance(lots, bool) or not isinstance(lots, int) or lots < 1:
        raise ValueError("lots must be a positive integer")
    if mode == FIXED:
        return lots * fee_value
    if mode == RATE:
        return lots * price * lot_size * fee_value
    raise ValueError(f"unknown fee mode: {mode}")


def spread_fees(
    fees: FeesConfig,
    kind: str,
    lots: int,
    hydroxide_price: float,
    carbonate_price: float,
) -> float:
    """Sum of both legs at this event's prices."""
    if kind not in FEE_KINDS:
        raise ValueError(f"unknown fee kind: {kind}")
    return _instrument_fee(fees.hydroxide, kind, lots, hydroxide_price) + _instrument_fee(
        fees.carbonate, kind, lots, carbonate_price
    )


def pair_fees(
    leading: LegFees,
    trailing: LegFees,
    kind: str,
    leading_lots: int,
    trailing_lots: int,
    leading_price: float,
    trailing_price: float,
) -> float:
    """Sum of both legs at this event's prices, each at its own lots."""
    if kind not in FEE_KINDS:
        raise ValueError(f"unknown fee kind: {kind}")
    return leg_fee(
        leading.mode, leading_lots, leading_price, leading.lot_size, getattr(leading, kind)
    ) + leg_fee(
        trailing.mode, trailing_lots, trailing_price, trailing.lot_size, getattr(trailing, kind)
    )


def net_pnl(gross: float, open_fees: float, close_fees: float) -> float:
    """Close pnl: gross spread pnl minus the open fees and the close fees."""
    return gross - open_fees - close_fees


def _instrument_fee(spec: InstrumentFees, kind: str, lots: int, price: float) -> float:
    return leg_fee(spec.mode, lots, price, spec.lot_size, getattr(spec, kind))
