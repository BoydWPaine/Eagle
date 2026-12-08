"""One poll: store the ratio, then open, close, or hold."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from datetime import UTC, datetime

from eagle.execution import FILLED, ExecutionError, OrderReport, OrderRequest
from eagle.market import LegQuote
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
        self.position = storage.open_position()

    def run(self, max_polls: int | None = None) -> None:
        polls = 0
        while max_polls is None or polls < max_polls:
            hydroxide, carbonate = self.market.poll()
            self.step(hydroxide, carbonate)
            polls += 1

    def step(self, hydroxide: LegQuote, carbonate: LegQuote) -> str:
        if not _price_ok(hydroxide.last_price) or not _price_ok(carbonate.last_price):
            logger.warning(
                "skipping poll because a last price is missing or not positive"
            )
            return "skip"
        ratio = lce_ratio(hydroxide.last_price, carbonate.last_price)
        lce = float(ratio)
        side = self.position.side if self.position is not None else "flat"
        decision = decide(side, ratio, self.params)
        ts = self._timestamp()
        logger.info(
            "lce=%.6f hydroxide=%s %.2f carbonate=%s %.2f position=%s action=%s",
            lce,
            hydroxide.symbol,
            hydroxide.last_price,
            carbonate.symbol,
            carbonate.last_price,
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
            logger.info(
                "order %s %s %s %s volume=%s status=%s filled=%s %s",
                report.request.leg,
                report.request.symbol,
                report.request.direction,
                report.request.offset,
                report.request.volume,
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
        lots = (
            self.position.lots
            if decision.action == CLOSE and self.position
            else self.lots
        )
        quotes = {"hydroxide": hydroxide, "carbonate": carbonate}
        requests: list[OrderRequest] = []
        for leg in leg_instructions(decision.action, decision.side, lots):
            quote = quotes[leg.leg]
            if quote.tradable_symbol.startswith("KQ."):
                raise ExecutionError(
                    f"{quote.symbol} has no tradable underlying yet; "
                    "refusing to send the order"
                )
            limit_price = None if self.order_type == "market" else quote.last_price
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
            self.storage.insert_trade(
                ts=ts,
                event=OPEN,
                side=decision.side,
                lots=self.lots,
                hydroxide_price=hydroxide.last_price,
                carbonate_price=carbonate.last_price,
                lce=lce,
                pnl=None,
            )
            return StoredPosition(
                side=decision.side,
                lots=self.lots,
                hydroxide_price=hydroxide.last_price,
                carbonate_price=carbonate.last_price,
                lce=lce,
            )
        if self.position is None:
            raise ExecutionError("close requested with no open position")
        pnl = trade_pnl(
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
            pnl=pnl,
        )
        return None

    def _timestamp(self) -> str:
        moment = self.clock()
        if moment.tzinfo is None:
            raise ExecutionError("clock must return a timezone-aware datetime")
        return moment.isoformat()


def _price_ok(price: float) -> bool:
    return math.isfinite(price) and price > 0


def _fully_filled(reports: list[OrderReport]) -> bool:
    if not reports:
        return False
    return all(
        report.status == FILLED and report.filled_volume == report.request.volume
        for report in reports
    )


__all__ = ["Engine"]
