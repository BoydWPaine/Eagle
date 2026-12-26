"""Cap slippage order retries with order_retry_times."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from tests.backend.support import engine_config, pair
from tests.backend.test_slippage_flow import (
    NAME,
    Script,
    _close_quotes,
    _finish,
    _open_quotes,
    _start,
    make_pair,
)

from eagle.config import (
    DEFAULT_ORDER_RETRY_TIMES,
    ConfigError,
    load_config,
    offline_config,
)
from eagle.engine import Engine
from eagle.execution import ExecutionError, PaperExecutor
from eagle.slippage import CLOSE_STOPPED, TRAILING_STOPPED, UNWIND_STOPPED, SlippageExecutor
from eagle.storage import Storage
from eagle.strategy import OPEN, Decision

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config.example.yaml"
REJECT = "平仓手数不足"


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def _reject(volume: int = 0) -> Script:
    return Script(volume, 0, reject=True, last_msg=REJECT)


def test_order_retry_times_defaults_to_two():
    loaded = load_config(EXAMPLE)
    offline = offline_config()
    assert DEFAULT_ORDER_RETRY_TIMES == 2
    assert loaded.order_retry_times == 2
    assert offline.order_retry_times == 2
    executor = SlippageExecutor(object())
    assert executor.order_retry_times == 2


def test_missing_order_retry_times_uses_default(tmp_path):
    loaded = load_config(_write(tmp_path / "minimal.yaml", engine_config()))
    assert loaded.order_retry_times == 2


def test_custom_order_retry_times_is_parsed(tmp_path):
    text = engine_config(extra="order_retry_times: 5\n")
    loaded = load_config(_write(tmp_path / "custom.yaml", text))
    assert loaded.order_retry_times == 5


def test_with_mode_preserves_order_retry_times(tmp_path):
    from eagle.__main__ import _with_mode

    text = engine_config(extra="order_retry_times: 4\n")
    loaded = load_config(_write(tmp_path / "mode.yaml", text))
    switched = _with_mode(loaded, "live")
    assert switched.mode == "live"
    assert switched.order_retry_times == 4
    assert switched.order_retry_times == loaded.order_retry_times


@pytest.mark.parametrize(
    ("extra", "match"),
    [
        ("order_retry_times: 0\n", "order_retry_times must be >= 1"),
        ("order_retry_times: -1\n", "order_retry_times must be >= 1"),
        ("order_retry_times: 1.5\n", "order_retry_times must be an integer"),
        ("order_retry_times: true\n", "order_retry_times must be an integer"),
        ("order_retry_times: false\n", "order_retry_times must be an integer"),
        ("order_retry_times: null\n", "order_retry_times must not be null"),
    ],
)
def test_invalid_order_retry_times_are_rejected(tmp_path, extra, match):
    path = _write(tmp_path / "bad.yaml", engine_config(extra=extra))
    with pytest.raises(ConfigError, match=match):
        load_config(path)


@pytest.mark.parametrize("value", [0, -1, 1.5, True, False, "2", None])
def test_engine_and_executor_reject_invalid_order_retry_times(tmp_path, value):
    with pytest.raises(ExecutionError, match="order_retry_times must be an integer >= 1"):
        SlippageExecutor(object(), order_retry_times=value)
    storage = Storage(tmp_path / "eagle.sqlite3")
    try:
        with pytest.raises(ExecutionError, match="order_retry_times must be an integer >= 1"):
            Engine(
                storage=storage,
                market=object(),
                executor=PaperExecutor(),
                pairs=(pair(),),
                order_type="limit",
                order_retry_times=value,
            )
    finally:
        storage.close()


def test_rejected_close_stops_after_order_retry_times(tmp_path, caplog):
    spec = make_pair()
    run = _start(
        tmp_path,
        [
            Script(2, 1010),
            Script(3, 490),
            Script(2, 770),
            _reject(),
            _reject(),
            Script(2, 770),
            Script(3, 710),
        ],
        spec,
    )
    try:
        assert run.engine.step(_open_quotes(spec))[NAME] == "open"
        opened = run.storage.open_position(NAME)
        assert opened is not None
        with caplog.at_level(logging.ERROR, logger="eagle.slippage"):
            assert run.engine.step(_close_quotes(spec))[NAME] == "incomplete"
        close_orders = [row for row in run.storage.rows("orders") if row["offset"] == "CLOSE"]
        assert [row["status"] for row in close_orders] == ["filled", "rejected", "rejected"]
        assert run.sleeps == [2.0]
        assert run.storage.open_position(NAME) is not None
        assert run.engine.position_for(NAME) is not None
        assert run.engine.position_for(NAME).side == opened.side
        assert [row["event"] for row in run.storage.rows("trades")] == ["open"]
        assert CLOSE_STOPPED in caplog.text
        assert "order_retry_times=2" in caplog.text
        assert "wait for the next poll" in caplog.text
        assert run.engine.step(_close_quotes(spec))[NAME] == "close"
        assert run.storage.open_position(NAME) is None
        assert run.engine.position_for(NAME) is None
        assert run.api.steps == []
    finally:
        _finish(run)


def test_rejected_close_skips_sleep_on_the_final_attempt(tmp_path):
    spec = make_pair()
    run = _start(
        tmp_path,
        [
            Script(2, 1010),
            Script(3, 490),
            Script(2, 770),
            _reject(),
            _reject(),
        ],
        spec,
        order_retry_times=2,
    )
    try:
        assert run.engine.step(_open_quotes(spec))[NAME] == "open"
        assert run.engine.step(_close_quotes(spec))[NAME] == "incomplete"
        assert run.sleeps == [2.0]
        assert len([row for row in run.storage.rows("orders") if row["offset"] == "CLOSE"]) == 3
        assert run.storage.open_position(NAME) is not None
    finally:
        _finish(run)


def test_rejected_trailing_leg_stops_after_order_retry_times(tmp_path, caplog):
    spec = make_pair()
    run = _start(
        tmp_path,
        [
            Script(2, 1010),
            _reject(),
            _reject(),
        ],
        spec,
    )
    try:
        with caplog.at_level(logging.ERROR, logger="eagle.slippage"):
            assert run.engine.step(_open_quotes(spec))[NAME] == "incomplete"
        orders = run.storage.rows("orders")
        assert [row["leg"] for row in orders] == ["leading", "trailing", "trailing"]
        assert [row["status"] for row in orders] == ["filled", "rejected", "rejected"]
        assert run.sleeps == [2.0]
        assert run.storage.rows("trades") == []
        assert run.storage.open_position(NAME) is None
        assert run.engine.position_for(NAME) is None
        assert TRAILING_STOPPED in caplog.text
        assert "order_retry_times=2" in caplog.text
        assert run.api.steps == []
    finally:
        _finish(run)


def test_rejected_urgent_unwind_stops_after_order_retry_times(tmp_path, caplog):
    spec = make_pair()
    run = _start(
        tmp_path,
        [
            Script(1, 1010, symbol="GFEX.li2706", bid=900),
            _reject(),
            _reject(),
        ],
        spec,
    )
    try:
        with caplog.at_level(logging.ERROR, logger="eagle.slippage"):
            assert run.engine.step(_open_quotes(spec))[NAME] == "incomplete"
        orders = run.storage.rows("orders")
        assert [(row["offset"], row["status"], row["volume"]) for row in orders] == [
            ("OPEN", "partial", 2),
            ("CLOSE", "rejected", 1),
            ("CLOSE", "rejected", 1),
        ]
        assert run.sleeps == [2.0]
        assert run.storage.rows("trades") == []
        assert run.storage.open_position(NAME) is None
        assert UNWIND_STOPPED in caplog.text
        assert "order_retry_times=2" in caplog.text
        assert run.api.steps == []
    finally:
        _finish(run)


def test_order_retry_times_one_is_a_single_try(tmp_path):
    spec = make_pair()
    run = _start(
        tmp_path,
        [
            Script(2, 1010),
            Script(3, 490),
            Script(2, 770),
            _reject(),
        ],
        spec,
        order_retry_times=1,
    )
    try:
        assert run.engine.step(_open_quotes(spec))[NAME] == "open"
        assert run.engine.step(_close_quotes(spec))[NAME] == "incomplete"
        close_orders = [row for row in run.storage.rows("orders") if row["offset"] == "CLOSE"]
        assert [row["status"] for row in close_orders] == ["filled", "rejected"]
        assert run.sleeps == []
        assert run.storage.open_position(NAME) is not None
        assert run.api.steps == []
    finally:
        _finish(run)


def test_order_retry_times_three_rejects_twice_then_fills(tmp_path):
    spec = make_pair()
    run = _start(
        tmp_path,
        [
            Script(2, 1010),
            Script(3, 490),
            Script(2, 770),
            _reject(),
            _reject(),
            Script(3, 710),
        ],
        spec,
        order_retry_times=3,
    )
    try:
        assert run.engine.step(_open_quotes(spec))[NAME] == "open"
        assert run.engine.step(_close_quotes(spec))[NAME] == "close"
        assert run.sleeps == [2.0, 2.0]
        assert run.storage.open_position(NAME) is None
        assert run.engine.position_for(NAME) is None
        close_orders = [row for row in run.storage.rows("orders") if row["offset"] == "CLOSE"]
        assert [row["status"] for row in close_orders] == [
            "filled",
            "rejected",
            "rejected",
            "filled",
        ]
        assert run.api.steps == []
    finally:
        _finish(run)


def test_execute_spread_rejects_invalid_order_retry_times(tmp_path):
    spec = make_pair()
    run = _start(tmp_path, [Script(2, 1010), Script(3, 490)], spec)
    try:
        quotes = _open_quotes(spec)
        plan = run.engine._spread_plan(
            spec,
            Decision(OPEN, "long_leading"),
            quotes[spec.leading_leg.symbol],
            quotes[spec.trailing_leg.symbol],
            "2026-12-08T02:00:00+00:00",
        )
        with pytest.raises(ExecutionError, match="order_retry_times must be an integer >= 1"):
            run.executor.execute_spread(plan, order_retry_times=0)
        with pytest.raises(ExecutionError, match="order_retry_times must be an integer >= 1"):
            run.executor.execute_spread(plan, order_retry_times=True)
    finally:
        _finish(run)
