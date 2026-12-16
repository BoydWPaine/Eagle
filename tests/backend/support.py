"""Shared pair fixtures for backend tests."""

from __future__ import annotations

from eagle.config import ContractLeg, ContractPair, LegFees, PriceRatio
from eagle.sessions import SessionsConfig
from eagle.storage import Storage

# period_short 1 makes the short average the current ratio. period_long 4 keeps
# one older point after an open and a close, so a later poll at the same ratio
# still has the short average above the long average. Three stored ratios plus
# the current poll fill that window. Existing tests that open on the first
# poll use these instead of the 13/34 defaults.
FAST_PERIOD_SHORT = 1
FAST_PERIOD_LONG = 4
LONG_HISTORY = (0.5, 0.5, 0.5)
SHORT_HISTORY = (1.5, 1.5, 1.5)


def leg(
    symbol: str,
    lots: int = 2,
    *,
    mode: str = "fixed",
    lot_size: float = 1,
    tick_size: float = 1,
    open_fee: float = 0,
    close_today: float = 0,
    close_overnight: float = 0,
) -> ContractLeg:
    return ContractLeg(
        symbol,
        lots,
        LegFees(mode, lot_size, tick_size, open_fee, close_today, close_overnight),
    )


def pair(
    name: str = "lithium hydroxide / lithium carbonate",
    leading: str = "GFEX.li2706",
    trailing: str = "GFEX.lc2705",
    leading_lots: int = 2,
    trailing_lots: int = 2,
    sessions: SessionsConfig | None = None,
    **ratio: float,
) -> ContractPair:
    values = {
        "open_low": 0.85,
        "open_high": 0.95,
        "close_target": 0.90,
        "close_tolerance": 0.002,
    }
    values.update(ratio)
    return ContractPair(
        name=name,
        leading_leg=leg(leading, leading_lots),
        trailing_leg=leg(trailing, trailing_lots),
        price_ratio=PriceRatio(**values),
        sessions=SessionsConfig() if sessions is None else sessions,
    )


def seed_ratio_history(
    storage: Storage,
    spec: ContractPair,
    ratios: tuple[float, ...] = LONG_HISTORY,
) -> None:
    """Store prior polls so the next poll can satisfy the moving-average open rule."""
    for index, ratio in enumerate(ratios):
        storage.insert_tick(
            ts=f"2020-01-01T00:{index:02d}:00+00:00",
            pair=spec.name,
            leading_symbol=spec.leading_leg.symbol,
            trailing_symbol=spec.trailing_leg.symbol,
            leading_price=100000.0 * float(ratio),
            trailing_price=100000.0,
            ratio=float(ratio),
        )
    storage.commit()


def prime(storage: Storage, spec: ContractPair, side: str = "long") -> dict[str, int]:
    """Seed `side` history and return the short periods that make the next poll able to open."""
    if side == "long":
        ratios = LONG_HISTORY
    elif side == "short":
        ratios = SHORT_HISTORY
    else:
        raise ValueError(f"unknown side {side}")
    seed_ratio_history(storage, spec, ratios)
    return {"period_short": FAST_PERIOD_SHORT, "period_long": FAST_PERIOD_LONG}


def engine_config(
    *,
    user: str = "account-user",
    password: str = "account-password",
    broker_id: str = "H海通期货",
    account_id: str = "800100",
    broker_password: str = "broker-password",
    mode: str = "sim",
    confirmed: str = "false",
    order_type: str = "limit",
    poll: str = "5",
    db_path: str = "eagle.sqlite3",
    pairs: str | None = None,
    extra: str = "",
) -> str:
    body = pairs if pairs is not None else _one_pair_yaml()
    return f"""
tqsdk:
  user: "{user}"
  password: "{password}"
broker:
  broker_id: "{broker_id}"
  account_id: "{account_id}"
  password: "{broker_password}"
mode: {mode}
live_trading_confirmed: {confirmed}
order_type: {order_type}
market:
  poll_interval_seconds: {poll}
storage:
  db_path: "{db_path}"
dashboard:
  poll_interval_seconds: 2
  extra_dashboard_key: true
contract_pairs:
{body}
{extra}
"""


def _one_pair_yaml(
    name: str = "lithium hydroxide / lithium carbonate",
    leading: str = "KQ.m@GFEX.li",
    trailing: str = "KQ.m@GFEX.lc",
    leading_lots: int = 2,
    trailing_lots: int = 2,
    open_low: str = "0.85",
    open_high: str = "0.95",
    close_target: str = "0.90",
    close_tolerance: str = "0.002",
) -> str:
    return f"""
  - name: "{name}"
    leading_leg:
      symbol: "{leading}"
      lots: {leading_lots}
      fees:
        mode: fixed
        lot_size: 1
        tick_size: 1
        open: 0
        close_today: 0
        close_overnight: 0
    trailing_leg:
      symbol: "{trailing}"
      lots: {trailing_lots}
      fees:
        mode: fixed
        lot_size: 1
        tick_size: 1
        open: 0
        close_today: 0
        close_overnight: 0
    price_ratio:
      open_low: {open_low}
      open_high: {open_high}
      close_target: {close_target}
      close_tolerance: {close_tolerance}
"""
