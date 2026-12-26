"""Defaults and validation for order_wait_s and slippage_ticks."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.backend.support import engine_config
from tests.backend.test_slippage_flow import Script, _open_quotes, _start, make_pair

from eagle.config import ConfigError, load_config, offline_config

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config.example.yaml"


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_example_and_offline_defaults_match():
    loaded = load_config(EXAMPLE)
    offline = offline_config()
    assert loaded.order_wait_s == 2.0
    assert loaded.slippage_ticks == 2
    assert loaded.order_retry_times == 2
    assert offline.order_wait_s == loaded.order_wait_s
    assert offline.slippage_ticks == loaded.slippage_ticks
    assert offline.order_retry_times == loaded.order_retry_times
    assert loaded.period_short == 13
    assert loaded.period_long == 34
    assert offline.period_short == loaded.period_short
    assert offline.period_long == loaded.period_long


def test_omitted_keys_default_to_two_seconds_and_two_ticks(tmp_path):
    loaded = load_config(_write(tmp_path / "minimal.yaml", engine_config()))
    assert loaded.order_wait_s == 2.0
    assert loaded.slippage_ticks == 2
    assert loaded.order_retry_times == 2


def test_explicit_wait_and_ticks_are_parsed(tmp_path):
    text = engine_config(extra="order_wait_s: 1.5\nslippage_ticks: 0\n")
    loaded = load_config(_write(tmp_path / "set.yaml", text))
    assert loaded.order_wait_s == 1.5
    assert loaded.slippage_ticks == 0


@pytest.mark.parametrize(
    ("extra", "match"),
    [
        ("order_wait_s: 0\n", "order_wait_s must be greater than 0"),
        ("order_wait_s: -1\n", "order_wait_s must be greater than 0"),
        ("order_wait_s: true\n", "order_wait_s must be a number"),
        ("slippage_ticks: -1\n", "slippage_ticks must be >= 0"),
        ("slippage_ticks: 1.5\n", "slippage_ticks must be an integer"),
        ("slippage_ticks: true\n", "slippage_ticks must be an integer"),
    ],
)
def test_wait_and_ticks_are_rejected_when_invalid(tmp_path, extra, match):
    path = _write(tmp_path / "bad.yaml", engine_config(extra=extra))
    with pytest.raises(ConfigError, match=match):
        load_config(path)


def test_parsed_slippage_ticks_set_the_limit(tmp_path):
    text = engine_config(extra="order_wait_s: 1.5\nslippage_ticks: 4\n")
    loaded = load_config(_write(tmp_path / "flow.yaml", text))
    spec = make_pair()
    run = _start(
        tmp_path / "run",
        [Script(2, 1040), Script(3, 490)],
        spec,
        order_wait_s=loaded.order_wait_s,
        slippage_ticks=loaded.slippage_ticks,
    )
    try:
        assert run.engine.step(_open_quotes(spec))[spec.name] == "open"
        assert run.api.sent[0]["limit_price"] == 1040
        assert run.executor._sender.order_wait_s == 1.5
    finally:
        run.storage.close()
