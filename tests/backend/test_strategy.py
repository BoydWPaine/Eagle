"""State machine, LCE, leg orders, and spread PnL."""

from __future__ import annotations

import math

import pytest

from eagle.strategy import (
    BUY,
    CLOSE,
    HOLD,
    LONG_HYDROXIDE,
    OFFSET_CLOSE,
    OFFSET_OPEN,
    OPEN,
    SELL,
    SHORT_HYDROXIDE,
    StrategyParams,
    compute_lce,
    decide,
    lce_ratio,
    leg_instructions,
    trade_pnl,
)

PARAMS = StrategyParams(
    open_low=0.85,
    open_high=0.95,
    close_target=0.90,
    close_tolerance=0.002,
)


@pytest.mark.parametrize(
    ("side", "lce", "action", "result_side"),
    [
        ("flat", 0.84, OPEN, LONG_HYDROXIDE),
        ("flat", 0.96, OPEN, SHORT_HYDROXIDE),
        (LONG_HYDROXIDE, 0.90, CLOSE, LONG_HYDROXIDE),
        (SHORT_HYDROXIDE, 0.901, CLOSE, SHORT_HYDROXIDE),
        (LONG_HYDROXIDE, 0.902, CLOSE, LONG_HYDROXIDE),
        (SHORT_HYDROXIDE, 0.898, CLOSE, SHORT_HYDROXIDE),
        (LONG_HYDROXIDE, 0.88, HOLD, LONG_HYDROXIDE),
        (SHORT_HYDROXIDE, 0.93, HOLD, SHORT_HYDROXIDE),
        ("flat", 0.90, HOLD, None),
        ("flat", 0.86, HOLD, None),
        ("flat", 0.94, HOLD, None),
        ("flat", 0.85, HOLD, None),
        ("flat", 0.95, HOLD, None),
        ("flat", math.nextafter(0.85, 0.0), OPEN, LONG_HYDROXIDE),
        ("flat", math.nextafter(0.95, 2.0), OPEN, SHORT_HYDROXIDE),
        (LONG_HYDROXIDE, 0.80, HOLD, LONG_HYDROXIDE),
        (SHORT_HYDROXIDE, 1.10, HOLD, SHORT_HYDROXIDE),
        (LONG_HYDROXIDE, 0.99, HOLD, LONG_HYDROXIDE),
        (SHORT_HYDROXIDE, 0.80, HOLD, SHORT_HYDROXIDE),
        (LONG_HYDROXIDE, 0.903, HOLD, LONG_HYDROXIDE),
        (SHORT_HYDROXIDE, 0.897, HOLD, SHORT_HYDROXIDE),
    ],
)
def test_state_machine(side, lce, action, result_side):
    decision = decide(side, lce, PARAMS)
    assert decision.action == action
    assert decision.side == result_side


def test_price_ratio_boundaries_use_decimal_tolerance():
    assert decide("flat", lce_ratio(85000, 100000), PARAMS).action == HOLD
    assert decide("flat", lce_ratio(84980, 100000), PARAMS).action == OPEN
    assert decide("flat", lce_ratio(84980, 100000), PARAMS).side == LONG_HYDROXIDE
    assert decide("flat", lce_ratio(95000, 100000), PARAMS).action == HOLD
    opened = decide("flat", lce_ratio(95020, 100000), PARAMS)
    assert opened.action == OPEN
    assert opened.side == SHORT_HYDROXIDE
    assert decide(LONG_HYDROXIDE, lce_ratio(90200, 100000), PARAMS).action == CLOSE
    assert decide(LONG_HYDROXIDE, lce_ratio(90220, 100000), PARAMS).action == HOLD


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
        (OPEN, LONG_HYDROXIDE, (BUY, OFFSET_OPEN), (SELL, OFFSET_OPEN)),
        (OPEN, SHORT_HYDROXIDE, (SELL, OFFSET_OPEN), (BUY, OFFSET_OPEN)),
        (CLOSE, LONG_HYDROXIDE, (SELL, OFFSET_CLOSE), (BUY, OFFSET_CLOSE)),
        (CLOSE, SHORT_HYDROXIDE, (BUY, OFFSET_CLOSE), (SELL, OFFSET_CLOSE)),
    ],
)
def test_legs_match_and_use_the_same_lots(action, side, hydroxide, carbonate):
    hydroxide_leg, carbonate_leg = leg_instructions(action, side, 2)
    assert (hydroxide_leg.direction, hydroxide_leg.offset) == hydroxide
    assert (carbonate_leg.direction, carbonate_leg.offset) == carbonate
    assert hydroxide_leg.volume == carbonate_leg.volume == 2
    assert hydroxide_leg.leg == "hydroxide"
    assert carbonate_leg.leg == "carbonate"


def test_leg_instructions_reject_hold_and_bad_lots():
    with pytest.raises(ValueError):
        leg_instructions(HOLD, LONG_HYDROXIDE, 2)
    with pytest.raises(ValueError):
        leg_instructions(OPEN, LONG_HYDROXIDE, 0)
    with pytest.raises(ValueError):
        leg_instructions(OPEN, LONG_HYDROXIDE, True)


def test_trade_pnl_for_both_sides():
    assert trade_pnl(LONG_HYDROXIDE, 2, 80000, 100000, 90000, 100000) == 20000
    assert trade_pnl(SHORT_HYDROXIDE, 2, 100000, 100000, 90000, 100000) == 20000
    assert trade_pnl(LONG_HYDROXIDE, 2, 80000, 100000, 80000, 90000) == 20000
    assert trade_pnl(SHORT_HYDROXIDE, 1, 90000, 90000, 90000, 100000) == 10000


def test_trade_pnl_rejects_a_flat_side():
    with pytest.raises(ValueError):
        trade_pnl("flat", 1, 1, 1, 1, 1)
