"""State machine, LCE, leg orders, and spread PnL."""

from __future__ import annotations

import math
from decimal import Decimal

import pytest

from eagle.strategy import (
    BUY,
    CLOSE,
    HOLD,
    LONG_HYDROXIDE,
    LONG_LEADING,
    OFFSET_CLOSE,
    OFFSET_OPEN,
    OPEN,
    SELL,
    SHORT_HYDROXIDE,
    SHORT_LEADING,
    StrategyParams,
    compute_lce,
    decide,
    lce_ratio,
    leg_instructions,
    pair_pnl,
    price_ratio,
    trade_pnl,
)

PARAMS = StrategyParams(
    open_low=0.85,
    open_high=0.95,
    close_target=0.90,
    close_tolerance=0.002,
)


def _biased(current: float | Decimal, *, falling: bool, count: int = 34) -> list[Decimal]:
    """Strictly monotone series ending at `current`, long enough for the default windows."""
    current_d = current if isinstance(current, Decimal) else Decimal(str(current))
    step = Decimal("0.001")
    if falling:
        return [current_d + step * (count - 1 - index) for index in range(count)]
    return [current_d - step * (count - 1 - index) for index in range(count)]


@pytest.mark.parametrize(
    ("side", "lce", "action", "result_side"),
    [
        ("flat", 0.84, OPEN, LONG_LEADING),
        ("flat", 0.96, OPEN, SHORT_LEADING),
        (LONG_LEADING, 0.90, CLOSE, LONG_LEADING),
        (SHORT_LEADING, 0.901, CLOSE, SHORT_LEADING),
        (LONG_LEADING, 0.902, CLOSE, LONG_LEADING),
        (SHORT_LEADING, 0.898, CLOSE, SHORT_LEADING),
        (LONG_LEADING, 0.88, HOLD, LONG_LEADING),
        (SHORT_LEADING, 0.93, HOLD, SHORT_LEADING),
        ("flat", 0.90, HOLD, None),
        ("flat", 0.86, HOLD, None),
        ("flat", 0.94, HOLD, None),
        ("flat", 0.85, HOLD, None),
        ("flat", 0.95, HOLD, None),
        ("flat", math.nextafter(0.85, 0.0), OPEN, LONG_LEADING),
        ("flat", math.nextafter(0.95, 2.0), OPEN, SHORT_LEADING),
        (LONG_LEADING, 0.80, HOLD, LONG_LEADING),
        (SHORT_LEADING, 1.10, HOLD, SHORT_LEADING),
        (LONG_LEADING, 0.99, HOLD, LONG_LEADING),
        (SHORT_LEADING, 0.80, HOLD, SHORT_LEADING),
        (LONG_LEADING, 0.903, HOLD, LONG_LEADING),
        (SHORT_LEADING, 0.897, HOLD, SHORT_LEADING),
    ],
)
def test_state_machine(side, lce, action, result_side):
    ratios = None
    if side == "flat":
        # A confirming series, so a flat hold is the threshold and not the warmup.
        ratios = _biased(lce, falling=lce > PARAMS.close_target or lce >= PARAMS.open_high)
    decision = decide(side, lce, PARAMS, ratios)
    assert decision.action == action
    assert decision.side == result_side


def test_price_ratio_boundaries_use_decimal_tolerance():
    exact_low = lce_ratio(85000, 100000)
    below_low = lce_ratio(84980, 100000)
    exact_high = lce_ratio(95000, 100000)
    above_high = lce_ratio(95020, 100000)
    assert decide("flat", exact_low, PARAMS, _biased(exact_low, falling=False)).action == HOLD
    opened_long = decide("flat", below_low, PARAMS, _biased(below_low, falling=False))
    assert opened_long.action == OPEN
    assert opened_long.side == LONG_LEADING
    assert decide("flat", exact_high, PARAMS, _biased(exact_high, falling=True)).action == HOLD
    opened = decide("flat", above_high, PARAMS, _biased(above_high, falling=True))
    assert opened.action == OPEN
    assert opened.side == SHORT_LEADING
    assert decide(LONG_LEADING, lce_ratio(90200, 100000), PARAMS).action == CLOSE
    assert decide(LONG_LEADING, lce_ratio(90220, 100000), PARAMS).action == HOLD
    assert float(price_ratio(80000, 100000)) == 0.8


def test_compute_lce_is_hydroxide_over_carbonate():
    assert compute_lce(85000, 100000) == 0.85
    assert compute_lce(90000, 100000) == 0.9
    assert float(lce_ratio(80000, 100000)) == compute_lce(80000, 100000)


@pytest.mark.parametrize(
    ("hydroxide", "carbonate"),
    [
        (0, 100),
        (-1, 100),
        (100, 0),
        (100, -5),
        (float("nan"), 100),
        (100, float("inf")),
    ],
)
def test_lce_rejects_non_positive_or_non_finite_prices(hydroxide, carbonate):
    with pytest.raises(ValueError):
        compute_lce(hydroxide, carbonate)


def test_unknown_side_is_rejected():
    with pytest.raises(ValueError):
        decide("long_carbonate", 0.8, PARAMS)


@pytest.mark.parametrize(
    ("action", "side", "hydroxide", "carbonate"),
    [
        (OPEN, LONG_LEADING, (BUY, OFFSET_OPEN), (SELL, OFFSET_OPEN)),
        (OPEN, SHORT_LEADING, (SELL, OFFSET_OPEN), (BUY, OFFSET_OPEN)),
        (CLOSE, LONG_LEADING, (SELL, OFFSET_CLOSE), (BUY, OFFSET_CLOSE)),
        (CLOSE, SHORT_LEADING, (BUY, OFFSET_CLOSE), (SELL, OFFSET_CLOSE)),
    ],
)
def test_legs_match_and_use_each_legs_lots(action, side, hydroxide, carbonate):
    leading_leg, trailing_leg = leg_instructions(action, side, 1, 2)
    assert (leading_leg.direction, leading_leg.offset) == hydroxide
    assert (trailing_leg.direction, trailing_leg.offset) == carbonate
    assert leading_leg.volume == 1
    assert trailing_leg.volume == 2
    assert leading_leg.leg == "leading"
    assert trailing_leg.leg == "trailing"


def test_leg_instructions_reject_hold_and_bad_lots():
    with pytest.raises(ValueError):
        leg_instructions(HOLD, LONG_LEADING, 2, 2)
    with pytest.raises(ValueError):
        leg_instructions(OPEN, LONG_LEADING, 0, 2)
    with pytest.raises(ValueError):
        leg_instructions(OPEN, LONG_LEADING, True, 2)


def test_trade_pnl_for_both_sides():
    assert trade_pnl(LONG_HYDROXIDE, 2, 80000, 100000, 90000, 100000) == 20000
    assert trade_pnl(SHORT_HYDROXIDE, 2, 100000, 100000, 90000, 100000) == 20000
    assert trade_pnl(LONG_HYDROXIDE, 2, 80000, 100000, 80000, 90000) == 20000
    assert trade_pnl(SHORT_HYDROXIDE, 1, 90000, 90000, 90000, 100000) == 10000


def test_trade_pnl_rejects_a_flat_side():
    with pytest.raises(ValueError):
        trade_pnl("flat", 1, 1, 1, 1, 1)


def test_pair_pnl_uses_each_legs_lots_and_lot_size():
    # long leading: leading gains 10 * 1 lot * 1000; trailing gains 5 * 2 lots * 1000.
    assert pair_pnl(LONG_LEADING, 1, 2, 1000, 1000, 400, 500, 410, 495) == 20000
    # short leading: leading sold at 410 bought back at 400; trailing bought at 500 sold at 495.
    assert pair_pnl(SHORT_LEADING, 1, 2, 1000, 1000, 410, 500, 400, 495) == 0
    with pytest.raises(ValueError):
        pair_pnl(LONG_HYDROXIDE, 1, 2, 1, 1, 1, 1, 1, 1)
