"""TqSdk quotes.

Symbol resolution is pure and unit-tested. The network connection imports
TqSdk only when `connect` is called.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

from eagle.config import Config

LIVE = "live"
SIM = "sim"


class MarketError(RuntimeError):
    """TqSdk is missing or the session could not be created."""


@dataclass(frozen=True)
class LegQuote:
    symbol: str
    tradable_symbol: str
    last_price: float
    bid_price: float | None = None
    ask_price: float | None = None


def resolve_tradable_symbol(configured: str, underlying: object) -> str:
    """Use the delivery month behind a KQ main contract.

    KQ.m@GFEX.li and KQ.m@GFEX.lc are quote symbols. TqSdk will not accept
    them in insert_order. `underlying_symbol` on that quote is the month
    contract, for example GFEX.li2706.
    """
    if not configured.startswith("KQ."):
        return configured
    if not isinstance(underlying, str):
        return configured
    text = underlying.strip()
    if text and not text.startswith("KQ."):
        return text
    return configured


def quote_snapshot(
    configured: str,
    last_price: object,
    bid_price: object,
    ask_price: object,
    underlying: object,
) -> LegQuote:
    last = _float_or_nan(last_price)
    return LegQuote(
        symbol=configured,
        tradable_symbol=resolve_tradable_symbol(configured, underlying),
        last_price=last,
        bid_price=_optional_price(bid_price),
        ask_price=_optional_price(ask_price),
    )


def connect(config: Config, backend: str) -> object:
    """Open a TqSdk session. `backend` is 'live' or 'sim'."""
    if backend not in (LIVE, SIM):
        raise MarketError(f"unknown trading backend: {backend}")
    try:
        from tqsdk import TqAccount, TqApi, TqAuth, TqSim
    except ImportError as exc:
        raise MarketError(
            "tqsdk is not installed. Install tqsdk before starting the engine."
        ) from exc
    auth = TqAuth(config.tqsdk.user, config.tqsdk.password)
    if backend == LIVE:
        account = TqAccount(
            config.broker.broker_id,
            config.broker.account_id,
            config.broker.password,
        )
    else:
        account = TqSim()
    return TqApi(account, auth=auth)


class TqMarket:
    """Poll both legs together on `poll_interval_seconds`."""

    def __init__(
        self,
        api: object,
        hydroxide_symbol: str,
        carbonate_symbol: str,
        poll_interval_seconds: float,
    ) -> None:
        self.api = api
        self.hydroxide_symbol = hydroxide_symbol
        self.carbonate_symbol = carbonate_symbol
        self.poll_interval_seconds = poll_interval_seconds
        self._hydroxide = api.get_quote(hydroxide_symbol)
        self._carbonate = api.get_quote(carbonate_symbol)

    def poll(self) -> tuple[LegQuote, LegQuote]:
        deadline = time.time() + self.poll_interval_seconds
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            updated = self.api.wait_update(deadline=time.time() + remaining)
            if not updated:
                break
        return (
            _from_tq(self._hydroxide, self.hydroxide_symbol),
            _from_tq(self._carbonate, self.carbonate_symbol),
        )


def _from_tq(quote: object, configured: str) -> LegQuote:
    return quote_snapshot(
        configured,
        getattr(quote, "last_price", None),
        getattr(quote, "bid_price1", None),
        getattr(quote, "ask_price1", None),
        getattr(quote, "underlying_symbol", None),
    )


def _float_or_nan(value: object) -> float:
    number = _optional_price(value)
    if number is None:
        return float("nan")
    return number


def _optional_price(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return number
