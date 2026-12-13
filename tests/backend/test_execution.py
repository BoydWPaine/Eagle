"""Live guard and order-status mapping. No TqSdk connection."""

from __future__ import annotations

import io

import pytest

from eagle.config import load_config
from eagle.execution import (
    LIVE_CONFIRM_TOKEN,
    TqExecutor,
    read_live_confirmation,
    resolve_backend,
    trading_backend,
)
from eagle.execution import _status as order_status
from eagle.market import MarketError, connect


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.mark.parametrize(
    ("mode", "confirmed", "interactive", "backend"),
    [
        ("sim", False, False, "sim"),
        ("sim", False, True, "sim"),
        ("sim", True, False, "sim"),
        ("sim", True, True, "sim"),
        ("live", False, False, "sim"),
        ("live", False, True, "sim"),
        ("live", True, False, "sim"),
        ("live", True, True, "live"),
    ],
)
def test_trading_backend(mode, confirmed, interactive, backend):
    assert trading_backend(mode, confirmed, interactive) == backend


def test_only_exact_yes_confirms():
    output = io.StringIO()
    assert read_live_confirmation(_Tty("YES\n"), output) is True
    assert read_live_confirmation(_Tty(" YES \n"), output) is True
    assert read_live_confirmation(_Tty("yes\n"), output) is False
    assert read_live_confirmation(_Tty("\n"), output) is False
    assert LIVE_CONFIRM_TOKEN == "YES"


def test_non_terminal_refuses_live_even_if_yes_is_buffered():
    output = io.StringIO()
    assert read_live_confirmation(io.StringIO("YES\n"), output) is False
    assert "not a terminal" in output.getvalue()


def _config(tmp_path, mode, confirmed):
    path = tmp_path / "config.yaml"
    flag = "true" if confirmed else "false"
    path.write_text(
        f"""
tqsdk:
  user: "user"
  password: "secret"
broker:
  broker_id: "H海通期货"
  account_id: "1"
  password: "secret"
mode: {mode}
live_trading_confirmed: {flag}
storage:
  db_path: "{tmp_path / "eagle.sqlite3"}"
contract_pairs:
  - name: "lithium hydroxide / lithium carbonate"
    leading_leg:
      symbol: "GFEX.li2706"
      lots: 2
      fees:
        mode: fixed
        lot_size: 1
        tick_size: 1
        open: 0
        close_today: 0
        close_overnight: 0
    trailing_leg:
      symbol: "GFEX.lc2609"
      lots: 2
      fees:
        mode: fixed
        lot_size: 1
        tick_size: 1
        open: 0
        close_today: 0
        close_overnight: 0
    price_ratio:
      open_low: 0.85
      open_high: 0.95
      close_target: 0.90
      close_tolerance: 0.002
dashboard:
  poll_interval_seconds: 3
""",
        encoding="utf-8",
    )
    return load_config(path)


def test_resolve_backend_prompts_only_when_live_is_armed(tmp_path):
    sim_out = io.StringIO()
    sim = resolve_backend(_config(tmp_path, "sim", True), _Tty("YES\n"), sim_out)
    assert sim == "sim"
    assert "Type YES" not in sim_out.getvalue()
    assert "Using TqSim" in sim_out.getvalue()

    live_out = io.StringIO()
    live = resolve_backend(_config(tmp_path, "live", True), _Tty("YES\n"), live_out)
    assert live == "live"
    assert "Live trading confirmed" in live_out.getvalue()

    refused = io.StringIO()
    backend = resolve_backend(_config(tmp_path, "live", True), _Tty("no\n"), refused)
    assert backend == "sim"
    assert "Using TqSim" in refused.getvalue()

    unarmed = io.StringIO()
    backend = resolve_backend(_config(tmp_path, "live", False), _Tty("YES\n"), unarmed)
    assert backend == "sim"
    assert "Type YES" not in unarmed.getvalue()


@pytest.mark.parametrize(
    ("requested", "filled", "raw", "expected"),
    [
        (2, 2, "FINISHED", "filled"),
        (2, 1, "FINISHED", "partial"),
        (2, 0, "FINISHED", "rejected"),
        (2, 0, "ALIVE", "working"),
    ],
)
def test_order_status(requested, filled, raw, expected):
    assert order_status(requested, filled, raw) == expected


class _Order:
    def __init__(self, status, volume_left, order_id="oid-1"):
        self.status = status
        self.volume_left = volume_left
        self.order_id = order_id
        self.last_msg = "ok"


class _Api:
    def __init__(self, order, trades=None):
        self.order = order
        self.sent = []
        self.cancelled = []
        self.trades = {} if trades is None else trades

    def insert_order(self, **kwargs):
        self.sent.append(kwargs)
        return self.order

    def wait_update(self, deadline=None):
        return False

    def cancel_order(self, order):
        self.cancelled.append(order)
        order.status = "FINISHED"

    def get_trade(self):
        return self.trades


def test_tq_executor_sends_market_and_limit_without_importing_sdk():
    finished = _Order("FINISHED", 0)
    api = _Api(finished)
    market = TqExecutor(api).submit(
        [
            _request(limit_price=None),
        ]
    )
    assert api.sent[0]["limit_price"] is None
    assert api.sent[0]["offset"] == "OPEN"
    assert market[0].status == "filled"
    assert market[0].fills[0].price == 80000
    assert api.cancelled == []

    working = _Order("ALIVE", 2, order_id="oid-2")
    api = _Api(working)
    report = TqExecutor(api, order_wait_s=0).submit([_request(limit_price=81000)])
    assert api.sent[0]["limit_price"] == 81000
    assert report[0].status == "rejected"
    assert api.cancelled == [working]


def test_tq_executor_reads_trade_records_before_the_account_list():
    class _Recorded:
        price = 80100
        volume = 2

    class _Ignored:
        order_id = "oid-1"
        price = 1
        volume = 2

    order = _Order("FINISHED", 0)
    order.trade_records = {"t1": _Recorded()}
    api = _Api(order, {"t1": _Ignored()})
    report = TqExecutor(api).submit([_request(limit_price=81000)])
    assert report[0].fills[0].price == 80100
    assert report[0].filled_volume == 2


def test_fill_price_falls_back_to_the_limit_price():
    finished = _Order("FINISHED", 0)
    api = _Api(finished)
    report = TqExecutor(api).submit([_request(limit_price=81000)])
    assert report[0].status == "filled"
    assert report[0].fills[0].price == 81000

    market = _Order("FINISHED", 0, order_id="oid-m")
    api = _Api(market)
    report = TqExecutor(api).submit([_request(limit_price=None)])
    assert report[0].fills[0].price == 80000


def test_tq_executor_reads_account_trades_and_average_price():
    class _Trade:
        order_id = "oid-1"
        price = 80200
        volume = 2

    order = _Order("FINISHED", 0)
    api = _Api(order, {"t1": _Trade()})
    report = TqExecutor(api).submit([_request(limit_price=81000)])
    assert report[0].fills[0].price == 80200

    averaged = _Order("FINISHED", 0, order_id="oid-2")
    averaged.trade_price = 79980.0
    api = _Api(averaged, {})
    report = TqExecutor(api).submit([_request(limit_price=81000)])
    assert report[0].fills[0].price == 79980


def test_connect_reports_missing_tqsdk(monkeypatch, tmp_path):
    import builtins

    real_import = builtins.__import__

    def blocked(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "tqsdk" or name.startswith("tqsdk."):
            raise ImportError("blocked")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", blocked)
    config = _config(tmp_path, "sim", False)
    with pytest.raises(MarketError, match="tqsdk is not installed"):
        connect(config, "sim")


def _request(limit_price):
    from eagle.execution import OrderRequest

    return OrderRequest(
        leg="hydroxide",
        symbol="GFEX.li2706",
        direction="BUY",
        offset="OPEN",
        volume=2,
        limit_price=limit_price,
        reference_price=80000,
    )
