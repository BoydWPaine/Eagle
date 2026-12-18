"""Data-layer tests: loads, filters, read-only open, empty database, position."""

from __future__ import annotations

import ast
import csv
import math
import os
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path

import pytest

from eagle.config import ConfigError, load_contract_pairs
from eagle.dashboard.data import (
    TRADE_COLUMNS,
    connect_readonly,
    load_config,
    load_position,
    load_ticks,
    load_trades,
    session_state,
    trades_to_csv,
    trades_to_records,
)
from eagle.dashboard.seed import (
    DEFAULT_DB,
    GOLD_PAIR,
    LITHIUM_PAIR,
    create_schema,
    seed_database,
)
from eagle.fees import close_fee_kind, net_pnl, pair_fees
from eagle.sessions import SessionsConfig
from eagle.strategy import pair_pnl, price_ratio

FIXTURE_CONFIG = (
    Path(__file__).resolve().parents[2] / "eagle" / "dashboard" / "fixtures" / "example.config.yaml"
)


def _trade(
    trade_id: int,
    ts: str,
    pair: str,
    event: str,
    side: str,
    *,
    leading_lots: int = 1,
    trailing_lots: int = 1,
    leading: float = 1.0,
    trailing: float = 1.0,
    ratio: float = 1.0,
    pnl: float | None = None,
    fees: float = 0.0,
) -> tuple[object, ...]:
    return (
        trade_id,
        ts,
        pair,
        event,
        side,
        leading_lots,
        trailing_lots,
        leading,
        trailing,
        ratio,
        pnl,
        fees,
    )


def _tick(
    ts: str,
    pair: str,
    leading: float,
    trailing: float,
    ratio: float,
    *,
    leading_symbol: str = "GFEX.li2706",
    trailing_symbol: str = "GFEX.lc2705",
) -> tuple[object, ...]:
    return (ts, pair, leading_symbol, trailing_symbol, leading, trailing, ratio)


def _write(path: Path, ticks: list[tuple], trades: list[tuple]) -> None:
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    try:
        create_schema(conn)
        conn.executemany(
            """
            INSERT INTO ticks (
                ts, pair, leading_symbol, trailing_symbol,
                leading_price, trailing_price, ratio
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            ticks,
        )
        conn.executemany(
            """
            INSERT INTO trades (
                id, ts, pair, event, side, leading_lots, trailing_lots,
                leading_price, trailing_price, ratio, pnl, fees
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            trades,
        )
        conn.commit()
    finally:
        conn.close()


def _sample(path: Path) -> None:
    ticks = [
        _tick("2026-03-01T23:30:00", LITHIUM_PAIR, 73000.0, 80000.0, 0.91),
        _tick("2026-03-02T09:00:00", LITHIUM_PAIR, 73100.0, 80000.0, 0.92),
        _tick("2026-03-02T15:00:00", LITHIUM_PAIR, 73400.0, 80000.0, 0.90),
        _tick("2026-03-03T09:00:00", LITHIUM_PAIR, 73600.0, 80000.0, 0.89),
        _tick(
            "2026-03-02T09:00:00",
            GOLD_PAIR,
            510.0,
            500.0,
            1.02,
            leading_symbol="SHFE.au2704",
            trailing_symbol="SHFE.au2702",
        ),
    ]
    trades = [
        _trade(1, "2026-03-01T23:30:00", LITHIUM_PAIR, "open", "long_leading", ratio=0.91),
        _trade(
            2,
            "2026-03-02T09:00:00",
            LITHIUM_PAIR,
            "open",
            "short_leading",
            leading_lots=2,
            trailing_lots=2,
            ratio=0.92,
        ),
        _trade(
            3,
            "2026-03-02T15:00:00",
            LITHIUM_PAIR,
            "close",
            "long_leading",
            ratio=0.90,
            pnl=50.0,
        ),
        _trade(
            4,
            "2026-03-03T09:00:00",
            LITHIUM_PAIR,
            "close",
            "short_leading",
            leading_lots=2,
            trailing_lots=2,
            ratio=0.89,
            pnl=-15.0,
        ),
        _trade(
            9,
            "2026-03-02T09:00:00",
            GOLD_PAIR,
            "open",
            "short_leading",
            leading_lots=1,
            trailing_lots=2,
            leading=510.0,
            trailing=500.0,
            ratio=1.02,
        ),
    ]
    _write(path, ticks, trades)


def test_load_ticks_and_trades_from_seed(tmp_path: Path) -> None:
    db = seed_database(tmp_path / "seed.db")
    lithium_ticks = load_ticks(db, LITHIUM_PAIR)
    gold_ticks = load_ticks(db, GOLD_PAIR)
    lithium = load_trades(db, LITHIUM_PAIR)
    gold = load_trades(db, GOLD_PAIR)

    assert list(lithium_ticks.columns) == [
        "ts",
        "pair",
        "leading_symbol",
        "trailing_symbol",
        "leading_price",
        "trailing_price",
        "ratio",
    ]
    assert list(lithium.columns) == list(TRADE_COLUMNS)
    assert len(lithium_ticks) == 72
    assert len(gold_ticks) == 65
    assert len(lithium_ticks) >= 34
    assert len(gold_ticks) >= 34
    assert len(lithium) == 6
    assert len(gold) == 5
    assert set(lithium_ticks["pair"]) == {LITHIUM_PAIR}
    assert set(gold_ticks["pair"]) == {GOLD_PAIR}
    assert set(lithium["pair"]) == {LITHIUM_PAIR}
    assert set(gold["pair"]) == {GOLD_PAIR}
    assert lithium_ticks["ts"].is_monotonic_increasing
    assert gold_ticks["ts"].is_monotonic_increasing
    assert set(lithium["event"]) == {"open", "close"}
    assert set(gold["event"]) == {"open", "close"}
    assert set(lithium["side"]) <= {"long_leading", "short_leading"}
    assert set(gold["side"]) <= {"long_leading", "short_leading"}

    for trades, ticks in ((lithium, lithium_ticks), (gold, gold_ticks)):
        by_ts = ticks.set_index("ts")
        for trade in trades.itertuples(index=False):
            tick = by_ts.loc[trade.ts]
            assert trade.leading_price == tick.leading_price
            assert trade.trailing_price == tick.trailing_price
            assert trade.ratio == tick.ratio
            assert trade.pair == tick.pair


def test_filters_stay_inside_the_pair(tmp_path: Path) -> None:
    db = tmp_path / "trades.db"
    _sample(db)

    # 2026-03-01T23:30:00 has no offset, so it is UTC: 2026-03-02 07:30 Beijing.
    march_2 = load_trades(db, LITHIUM_PAIR, start="2026-03-02", end="2026-03-02")
    assert list(march_2["id"]) == [1, 2, 3]
    assert set(march_2["pair"]) == {LITHIUM_PAIR}

    from_march_2 = load_trades(db, LITHIUM_PAIR, start="2026-03-02", end="2026-03-03")
    assert list(from_march_2["id"]) == [1, 2, 3, 4]

    after_noon = load_trades(db, LITHIUM_PAIR, start="2026-03-02T15:00:00")
    assert list(after_noon["id"]) == [3, 4]

    through_open = load_trades(db, LITHIUM_PAIR, end="2026-03-02T09:00:00")
    assert list(through_open["id"]) == [1, 2]

    longs = load_trades(db, LITHIUM_PAIR, side="long_leading")
    assert set(longs["side"]) == {"long_leading"}
    assert list(longs["id"]) == [1, 3]

    closes = load_trades(db, LITHIUM_PAIR, event="close")
    assert set(closes["event"]) == {"close"}
    assert list(closes["id"]) == [3, 4]

    one = load_trades(db, LITHIUM_PAIR, start="2026-03-02", side="short_leading", event="open")
    assert list(one["id"]) == [2]

    # The gold row shares the March 2 Beijing day and must not leak into lithium.
    gold = load_trades(db, GOLD_PAIR, start="2026-03-02", end="2026-03-02")
    assert list(gold["id"]) == [9]
    assert 9 not in set(march_2["id"])


def test_date_filter_uses_beijing_calendar_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inclusive Beijing days, including the 16:00 UTC midnight boundary.

    Host zone is Atlantic (America/Moncton). The filter must still follow
    Asia/Shanghai, matching the Beijing timestamp the table shows.
    """
    previous = os.environ.get("TZ")
    monkeypatch.setenv("TZ", "America/Moncton")
    time.tzset()
    try:
        local = datetime.fromisoformat("2026-03-02T16:00:00+00:00").astimezone()
        assert local.utcoffset() != timedelta(hours=8)

        db = tmp_path / "boundary.db"
        _write(
            db,
            [],
            [
                _trade(1, "2026-03-02T15:59:59Z", LITHIUM_PAIR, "close", "long_leading"),
                _trade(2, "2026-03-02T16:00:00Z", LITHIUM_PAIR, "open", "short_leading"),
                _trade(3, "2026-03-02T18:30:00+00:00", LITHIUM_PAIR, "open", "long_leading"),
                _trade(4, "2026-03-02T18:30:00+00:00", GOLD_PAIR, "open", "long_leading"),
            ],
        )

        on_second = load_trades(db, LITHIUM_PAIR, start="2026-03-02", end="2026-03-02")
        on_third = load_trades(db, LITHIUM_PAIR, start="2026-03-03", end="2026-03-03")
        assert list(on_second["id"]) == [1]
        assert list(on_third["id"]) == [2, 3]
        assert 3 not in set(on_second["id"])
        assert 4 not in set(on_third["id"])

        # 15:59:59Z is 23:59:59 Beijing on 03-02; 16:00:00Z is 00:00:00 on 03-03.
        assert list(load_trades(db, LITHIUM_PAIR, end="2026-03-02")["id"]) == [1]
        assert list(load_trades(db, LITHIUM_PAIR, start="2026-03-03")["id"]) == [2, 3]
        assert list(load_trades(db, LITHIUM_PAIR)["id"]) == [1, 2, 3]

        shown_second = trades_to_records(on_second)
        shown_third = trades_to_records(on_third)
        assert shown_second[0]["ts"] == "2026-03-02 23:59:59 Beijing (UTC+8)"
        assert shown_third[0]["ts"] == "2026-03-03 00:00:00 Beijing (UTC+8)"
        assert shown_third[1]["ts"] == "2026-03-03 02:30:00 Beijing (UTC+8)"

        exported = list(csv.DictReader(StringIO(trades_to_csv(on_third))))
        assert [row["id"] for row in exported] == ["2", "3"]
        assert [row["ts"] for row in exported] == [row["ts"] for row in shown_third]
        assert all(row["pair"] == LITHIUM_PAIR for row in exported)
    finally:
        if previous is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = previous
        time.tzset()


def test_filter_rejects_unknown_side_and_event(tmp_path: Path) -> None:
    db = tmp_path / "trades.db"
    _sample(db)
    with pytest.raises(ValueError, match="side"):
        load_trades(db, LITHIUM_PAIR, side="long")
    with pytest.raises(ValueError, match="side"):
        load_trades(db, LITHIUM_PAIR, side="long_hydroxide")
    with pytest.raises(ValueError, match="event"):
        load_trades(db, LITHIUM_PAIR, event="fill")


def test_csv_export_matches_filter(tmp_path: Path) -> None:
    db = tmp_path / "trades.db"
    _sample(db)
    closes = load_trades(db, LITHIUM_PAIR, event="close")
    csv_text = trades_to_csv(closes)
    header, *rows = csv_text.strip().splitlines()
    assert header == ",".join(TRADE_COLUMNS)
    assert len(rows) == 2
    assert rows[0].split(",")[0] == "3"

    records = trades_to_records(load_trades(db, LITHIUM_PAIR, event="open"))
    assert records[0]["pnl"] is None
    assert records[0]["event"] == "open"
    assert all(row["pair"] == LITHIUM_PAIR for row in records)


def test_position_flat_versus_open_lots(tmp_path: Path) -> None:
    db = tmp_path / "positions.db"
    _write(db, [], [])
    assert load_position(db, LITHIUM_PAIR) is None
    assert load_position(db, GOLD_PAIR) is None

    _write(
        db,
        [],
        [
            _trade(
                1,
                "2026-03-02T01:00:00+00:00",
                LITHIUM_PAIR,
                "open",
                "long_leading",
                leading_lots=2,
                trailing_lots=3,
            )
        ],
    )
    held = load_position(db, LITHIUM_PAIR)
    assert held is not None
    assert held.side == "long_leading"
    assert held.leading_lots == 2
    assert held.trailing_lots == 3
    assert held.pair == LITHIUM_PAIR
    assert load_position(db, GOLD_PAIR) is None

    _write(
        db,
        [],
        [
            _trade(
                1,
                "2026-03-02T01:00:00+00:00",
                LITHIUM_PAIR,
                "open",
                "long_leading",
                leading_lots=2,
                trailing_lots=3,
            ),
            _trade(
                2,
                "2026-03-02T06:00:00+00:00",
                LITHIUM_PAIR,
                "close",
                "long_leading",
                leading_lots=2,
                trailing_lots=3,
                pnl=1.0,
            ),
            _trade(
                3,
                "2026-03-02T02:00:00+00:00",
                GOLD_PAIR,
                "open",
                "short_leading",
                leading_lots=1,
                trailing_lots=2,
            ),
        ],
    )
    assert load_position(db, LITHIUM_PAIR) is None
    gold = load_position(db, GOLD_PAIR)
    assert gold is not None
    assert gold.side == "short_leading"
    assert gold.leading_lots == 1
    assert gold.trailing_lots == 2

    _write(
        db,
        [],
        [
            _trade(
                1,
                "2026-03-02T01:00:00+00:00",
                LITHIUM_PAIR,
                "open",
                "long_leading",
                leading_lots=2,
                trailing_lots=2,
            ),
            _trade(2, "2026-03-02T02:00:00+00:00", LITHIUM_PAIR, "close", "long_leading", pnl=1.0),
            _trade(
                3,
                "2026-03-02T03:00:00+00:00",
                LITHIUM_PAIR,
                "open",
                "short_leading",
                leading_lots=4,
                trailing_lots=5,
            ),
        ],
    )
    again = load_position(db, LITHIUM_PAIR)
    assert again is not None
    assert again.side == "short_leading"
    assert again.leading_lots == 4
    assert again.trailing_lots == 5

    # Two opens and no close: the later open, and the reader does not raise.
    _write(
        db,
        [],
        [
            _trade(
                1,
                "2026-03-02T01:00:00+00:00",
                LITHIUM_PAIR,
                "open",
                "long_leading",
                leading_lots=2,
                trailing_lots=2,
            ),
            _trade(
                2,
                "2026-03-02T02:00:00+00:00",
                LITHIUM_PAIR,
                "open",
                "short_leading",
                leading_lots=7,
                trailing_lots=8,
            ),
        ],
    )
    latest = load_position(db, LITHIUM_PAIR)
    assert latest is not None
    assert latest.side == "short_leading"
    assert latest.leading_lots == 7
    assert latest.trailing_lots == 8

    # A close with no matching open does not raise.
    _write(
        db,
        [],
        [_trade(1, "2026-03-02T01:00:00+00:00", LITHIUM_PAIR, "close", "long_leading", pnl=1.0)],
    )
    assert load_position(db, LITHIUM_PAIR) is None


def test_seed_positions(tmp_path: Path) -> None:
    db = seed_database(tmp_path / "seed.db")
    assert load_position(db, LITHIUM_PAIR) is None
    gold = load_position(db, GOLD_PAIR)
    assert gold is not None
    assert gold.side == "short_leading"
    assert gold.leading_lots == 1
    assert gold.trailing_lots == 2
    assert gold.pair == GOLD_PAIR


def test_readonly_uri_and_rejected_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = seed_database(tmp_path / "seed db.db")
    seen: dict[str, object] = {}
    real_connect = sqlite3.connect

    def spy(*args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", spy)
    ticks = load_ticks(db, LITHIUM_PAIR)
    assert len(ticks) == 72
    uri = str(seen["args"][0])
    assert uri.startswith("file:")
    assert "mode=ro" in uri
    assert "seed%20db.db" in uri
    assert seen["kwargs"]["uri"] is True

    conn = connect_readonly(db)
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute(
                """
                INSERT INTO ticks (
                    ts, pair, leading_symbol, trailing_symbol,
                    leading_price, trailing_price, ratio
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                ("2026-03-04T09:00:00+00:00", LITHIUM_PAIR, "L", "T", 1, 1, 1),
            )
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("CREATE TABLE hack (x)")
    finally:
        conn.close()

    assert len(load_ticks(db, LITHIUM_PAIR)) == 72


def test_empty_database(tmp_path: Path) -> None:
    no_tables = tmp_path / "empty.db"
    sqlite3.connect(no_tables).close()
    ticks = load_ticks(no_tables, LITHIUM_PAIR)
    trades = load_trades(
        no_tables,
        LITHIUM_PAIR,
        start="2026-03-02",
        side="long_leading",
        event="open",
    )
    assert ticks.empty
    assert trades.empty
    assert list(ticks.columns) == [
        "ts",
        "pair",
        "leading_symbol",
        "trailing_symbol",
        "leading_price",
        "trailing_price",
        "ratio",
    ]
    assert list(trades.columns) == list(TRADE_COLUMNS)
    assert trades_to_records(trades) == []
    assert trades_to_csv(trades).strip() == ",".join(TRADE_COLUMNS)
    assert load_position(no_tables, LITHIUM_PAIR) is None

    schema_only = tmp_path / "schema.db"
    conn = sqlite3.connect(schema_only)
    try:
        create_schema(conn)
        conn.commit()
    finally:
        conn.close()
    assert load_ticks(schema_only, LITHIUM_PAIR).empty
    assert load_trades(schema_only, GOLD_PAIR).empty
    assert load_position(schema_only, GOLD_PAIR) is None


def test_missing_database_raises(tmp_path: Path) -> None:
    missing = tmp_path / "missing.db"
    with pytest.raises(FileNotFoundError):
        load_ticks(missing, LITHIUM_PAIR)


def _pair_yaml(
    name: str,
    leading: str,
    trailing: str,
    low: float,
    high: float,
    target: float,
) -> str:
    leg = """
      symbol: "{symbol}"
      lots: 1
      fees:
        mode: fixed
        lot_size: 1
        tick_size: 1
        open: 1
        close_today: 0
        close_overnight: 1
"""
    return f"""
  - name: "{name}"
    leading_leg:{leg.format(symbol=leading)}
    trailing_leg:{leg.format(symbol=trailing)}
    price_ratio:
      open_low: {low}
      open_high: {high}
      close_target: {target}
      close_tolerance: 0.002
"""


def test_load_config_keys_relative_db_and_pair_order(tmp_path: Path) -> None:
    db = tmp_path / "data" / "eagle.db"
    db.parent.mkdir()
    db.write_bytes(b"")
    body = f"""\
storage:
  db_path: data/eagle.db
lce:
  open_low: 0.10
  close_target: 0.20
  open_high: 0.30
dashboard:
  poll_interval_seconds: 1.5
contract_pairs:
{_pair_yaml(LITHIUM_PAIR, "GFEX.li2706", "GFEX.lc2705", 0.8852, 0.9158, 0.9002)}
{_pair_yaml(GOLD_PAIR, "SHFE.au2704", "SHFE.au2702", 0.995, 1.0075, 1.0025)}
"""
    config = tmp_path / "config.yaml"
    config.write_text(body, encoding="utf-8")
    loaded = load_config(config)
    assert loaded.db_path == db.resolve()
    assert loaded.poll_interval_ms == 1500
    assert tuple(pair.name for pair in loaded.pairs) == (LITHIUM_PAIR, GOLD_PAIR)
    # The stray lce block is not the chart source.
    assert loaded.pairs[0].price_ratio.open_low == 0.8852
    assert loaded.pairs[0].price_ratio.close_target == 0.9002
    assert loaded.pairs[0].price_ratio.open_high == 0.9158
    assert loaded.pairs[1].price_ratio.open_high == 1.0075
    assert loaded.period_short == 13
    assert loaded.period_long == 34

    absolute = tmp_path / "abs.yaml"
    absolute.write_text(
        body.replace("data/eagle.db", db.resolve().as_posix()),
        encoding="utf-8",
    )
    assert load_config(absolute).db_path == db.resolve()

    swapped = tmp_path / "swapped.yaml"
    swapped.write_text(
        f"""\
storage:
  db_path: data/eagle.db
dashboard:
  poll_interval_seconds: 2
contract_pairs:
{_pair_yaml(GOLD_PAIR, "SHFE.au2704", "SHFE.au2702", 0.995, 1.0075, 1.0025)}
{_pair_yaml(LITHIUM_PAIR, "GFEX.li2706", "GFEX.lc2705", 0.8852, 0.9158, 0.9002)}
""",
        encoding="utf-8",
    )
    assert tuple(pair.name for pair in load_config(swapped).pairs) == (GOLD_PAIR, LITHIUM_PAIR)


def test_load_config_reads_optional_moving_average_periods(tmp_path: Path) -> None:
    db = tmp_path / "eagle.db"
    db.write_bytes(b"")
    config = tmp_path / "config.yaml"
    config.write_text(
        f"""\
storage:
  db_path: {db.name}
dashboard:
  poll_interval_seconds: 2
period_short: 5
period_long: 8
contract_pairs:
{_pair_yaml(LITHIUM_PAIR, "GFEX.li2706", "GFEX.lc2705", 0.8852, 0.9158, 0.9002)}
""",
        encoding="utf-8",
    )
    loaded = load_config(config)
    assert loaded.period_short == 5
    assert loaded.period_long == 8

    only_short = tmp_path / "short.yaml"
    only_short.write_text(
        config.read_text(encoding="utf-8").replace("period_long: 8\n", ""),
        encoding="utf-8",
    )
    assert load_config(only_short).period_short == 5
    assert load_config(only_short).period_long == 34

    only_long = tmp_path / "long.yaml"
    only_long.write_text(
        config.read_text(encoding="utf-8").replace("period_short: 5\n", ""),
        encoding="utf-8",
    )
    assert load_config(only_long).period_short == 13
    assert load_config(only_long).period_long == 8


def test_load_config_rejects_bad_moving_average_periods(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    base = """\
storage:
  db_path: eagle.db
dashboard:
  poll_interval_seconds: 2
"""
    for extra, name in (
        ("period_short: 0\n", "period_short"),
        ("period_short: -1\n", "period_short"),
        ("period_long: 0\n", "period_long"),
        ("period_long: -3\n", "period_long"),
        ("period_short: 1.5\n", "period_short"),
        ("period_long: 2.0\n", "period_long"),
        ("period_short: true\n", "period_short"),
        ("period_long: false\n", "period_long"),
        ("period_short: null\n", "period_short"),
    ):
        config.write_text(base + extra, encoding="utf-8")
        with pytest.raises(ValueError, match=name):
            load_config(config)


def test_load_config_rejects_bad_values(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("storage: {}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="storage.db_path"):
        load_config(config)

    config.write_text(
        """\
storage:
  db_path: eagle.db
dashboard:
  poll_interval_seconds: 0
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="poll_interval"):
        load_config(config)

    config.write_text(
        """\
storage:
  db_path: eagle.db
dashboard:
  poll_interval_seconds: 2
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="missing contract_pairs"):
        load_config(config)


def test_session_state_follows_each_pairs_schedule() -> None:
    pairs = {pair.name: pair for pair in load_contract_pairs(FIXTURE_CONFIG)}
    monday_morning = datetime(2026, 3, 2, 1, 30, tzinfo=UTC)  # 09:30 Beijing
    monday_break = datetime(2026, 3, 2, 2, 20, tzinfo=UTC)  # 10:20 Beijing
    monday_night = datetime(2026, 3, 2, 14, 0, tzinfo=UTC)  # 22:00 Beijing
    saturday_early = datetime(2026, 3, 6, 17, 0, tzinfo=UTC)  # Saturday 01:00 Beijing

    assert session_state(pairs[LITHIUM_PAIR].sessions, monday_morning) == "open"
    assert session_state(pairs[GOLD_PAIR].sessions, monday_morning) == "open"
    assert session_state(pairs[LITHIUM_PAIR].sessions, monday_break) == "closed"
    assert session_state(pairs[GOLD_PAIR].sessions, monday_break) == "closed"
    assert session_state(pairs[LITHIUM_PAIR].sessions, monday_night) == "closed"
    assert session_state(pairs[GOLD_PAIR].sessions, monday_night) == "open"
    assert session_state(pairs[LITHIUM_PAIR].sessions, saturday_early) == "closed"
    assert session_state(pairs[GOLD_PAIR].sessions, saturday_early) == "open"

    quiet = SessionsConfig(enforce=False)
    assert session_state(quiet, monday_break) == "closed, enforcement off"


def test_seed_skips_closed_stretches(tmp_path: Path) -> None:
    db = seed_database(tmp_path / "seed.db")
    lithium = [datetime.fromisoformat(ts) for ts in load_ticks(db, LITHIUM_PAIR)["ts"]]
    gold = [datetime.fromisoformat(ts) for ts in load_ticks(db, GOLD_PAIR)["ts"]]
    lithium_gaps = _gaps(lithium)
    gold_gaps = _gaps(gold)
    # 10:14:59 to 10:30:01 Beijing, once each lithium session day.
    assert sum(900 <= gap <= 910 for gap in lithium_gaps) == 2
    # 11:29:59 to 13:30:01 Beijing.
    assert sum(7200 <= gap <= 7210 for gap in lithium_gaps) == 2
    # Monday 14:59:59 to Tuesday 09:00:01 Beijing.
    assert sum(gap >= 18 * 3600 for gap in lithium_gaps) == 1
    # Gold keeps both morning breaks, Monday and Tuesday lunch, and the
    # day-to-night gap. Extra prints sit inside open sessions.
    assert sum(900 <= gap <= 910 for gap in gold_gaps) == 2
    assert sum(7200 <= gap <= 7210 for gap in gold_gaps) == 2
    assert sum(20_000 <= gap <= 22_000 for gap in gold_gaps) == 1
    assert sum(23_000 <= gap <= 24_000 for gap in gold_gaps) == 1
    for moment in lithium + gold:
        assert moment.utcoffset() is not None
        assert moment.utcoffset().total_seconds() == 0


def test_seed_ratio_matches_prices_and_bands() -> None:
    loaded = load_config(FIXTURE_CONFIG)
    for pair in loaded.pairs:
        ticks = load_ticks(loaded.db_path, pair.name)
        trades = load_trades(loaded.db_path, pair.name)
        for row in ticks.itertuples(index=False):
            assert row.ratio == pytest.approx(
                float(price_ratio(row.leading_price, row.trailing_price))
            )
        closes = trades[trades["event"] == "close"]
        assert not closes.empty
        distance = (closes["ratio"] - pair.price_ratio.close_target).abs().max()
        assert distance <= pair.price_ratio.close_tolerance
        longs = trades[(trades["event"] == "open") & (trades["side"] == "long_leading")]
        shorts = trades[(trades["event"] == "open") & (trades["side"] == "short_leading")]
        assert not longs.empty
        assert not shorts.empty
        assert longs["ratio"].max() < pair.price_ratio.open_low
        assert shorts["ratio"].min() > pair.price_ratio.open_high
        assert ticks["ratio"].min() < pair.price_ratio.open_low
        assert ticks["ratio"].max() > pair.price_ratio.open_high


def test_committed_fixture_matches_seed(tmp_path: Path) -> None:
    loaded = load_config(FIXTURE_CONFIG)
    assert loaded.db_path == DEFAULT_DB.resolve()
    assert loaded.poll_interval_ms == 2000
    assert tuple(pair.name for pair in loaded.pairs) == (LITHIUM_PAIR, GOLD_PAIR)
    fresh = seed_database(tmp_path / "fresh.db")
    for pair_name in (LITHIUM_PAIR, GOLD_PAIR):
        assert trades_to_records(load_trades(fresh, pair_name)) == trades_to_records(
            load_trades(loaded.db_path, pair_name)
        )
        assert load_ticks(fresh, pair_name).to_dict("records") == load_ticks(
            loaded.db_path, pair_name
        ).to_dict("records")

    conn = connect_readonly(loaded.db_path)
    try:
        names = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        indexes = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
        }
        order_count = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        fill_count = conn.execute("SELECT COUNT(*) FROM fills").fetchone()[0]
    finally:
        conn.close()
    assert {"ticks", "orders", "fills", "trades"} <= names
    assert {"idx_ticks_pair_ts", "idx_trades_pair_id", "idx_orders_pair_id"} <= indexes
    assert order_count == 22
    assert fill_count == 22


def _gaps(moments: list[datetime]) -> list[float]:
    return [
        (moments[index + 1] - moments[index]).total_seconds() for index in range(len(moments) - 1)
    ]


def _is_null(value: object) -> bool:
    if value is None:
        return True
    try:
        return math.isnan(float(value))
    except (TypeError, ValueError):
        return False


def _write_display(path: Path) -> None:
    """One open just before Beijing midnight, and its close the next UTC hour."""
    _write(
        path,
        [],
        [
            _trade(
                1,
                "2026-03-02T18:30:00+00:00",
                LITHIUM_PAIR,
                "open",
                "long_leading",
                leading_lots=2,
                trailing_lots=5,
                leading=85000.0,
                trailing=100000.0,
                ratio=0.85,
                fees=1.2,
            ),
            _trade(
                2,
                "2026-03-03T01:00:00+00:00",
                LITHIUM_PAIR,
                "close",
                "long_leading",
                leading_lots=2,
                trailing_lots=5,
                leading=90000.0,
                trailing=100000.0,
                ratio=0.851234567,
                pnl=100.126,
                fees=10.256,
            ),
        ],
    )


def _display_rows(db: Path) -> tuple[list[dict[str, object]], list[dict[str, str]]]:
    trades = load_trades(db, LITHIUM_PAIR)
    records = trades_to_records(trades)
    exported = list(csv.DictReader(StringIO(trades_to_csv(trades))))
    return records, exported


def test_trade_ts_is_beijing_when_utc_date_differs(tmp_path: Path) -> None:
    db = tmp_path / "display.db"
    _write_display(db)
    records, exported = _display_rows(db)
    beijing = "2026-03-03 02:30:00 Beijing (UTC+8)"
    assert records[0]["ts"] == beijing
    assert exported[0]["ts"] == beijing
    assert "2026-03-02T18:30:00" not in exported[0]["ts"]
    assert records[1]["ts"] == "2026-03-03 09:00:00 Beijing (UTC+8)"


def test_trade_ratio_has_six_decimals(tmp_path: Path) -> None:
    db = tmp_path / "display.db"
    _write_display(db)
    records, exported = _display_rows(db)
    assert records[0]["ratio"] == "0.850000"
    assert records[1]["ratio"] == f"{0.851234567:.6f}" == "0.851235"
    assert exported[0]["ratio"] == "0.850000"
    assert exported[1]["ratio"] == "0.851235"
    assert all(len(str(row["ratio"]).split(".")[1]) == 6 for row in records)


def test_trade_fees_have_two_decimals_on_open_and_close(tmp_path: Path) -> None:
    db = tmp_path / "display.db"
    _write_display(db)
    records, exported = _display_rows(db)
    assert records[0]["event"] == "open"
    assert records[0]["fees"] == "1.20"
    assert records[1]["event"] == "close"
    assert records[1]["fees"] == "10.26"
    assert exported[0]["fees"] == "1.20"
    assert exported[1]["fees"] == "10.26"


def test_trade_pnl_is_stored_net_two_decimals_and_blank_on_open(tmp_path: Path) -> None:
    db = tmp_path / "display.db"
    _write_display(db)
    records, exported = _display_rows(db)
    assert records[0]["pnl"] is None
    assert exported[0]["pnl"] == ""
    # Stored 100.126, not 100.126 minus the close fee.
    assert records[1]["pnl"] == "100.13"
    assert records[1]["pnl"] != f"{100.126 - 10.256:.2f}"
    assert exported[1]["pnl"] == "100.13"
    assert records[0]["leading_lots"] == 2
    assert records[0]["trailing_lots"] == 5


def _assert_seed_fees(db: Path) -> None:
    for pair in load_contract_pairs(FIXTURE_CONFIG):
        trades = load_trades(db, pair.name)
        opened = None
        overnight = 0
        same_day = 0
        for row in trades.itertuples(index=False):
            assert int(row.leading_lots) == pair.leading_leg.lots
            assert int(row.trailing_lots) == pair.trailing_leg.lots
            if row.event == "open":
                expected = pair_fees(
                    pair.leading_leg.fees,
                    pair.trailing_leg.fees,
                    "open",
                    pair.leading_leg.lots,
                    pair.trailing_leg.lots,
                    float(row.leading_price),
                    float(row.trailing_price),
                )
                assert row.fees == pytest.approx(expected)
                assert row.fees > 0
                assert _is_null(row.pnl)
                opened = row
                continue
            assert opened is not None
            kind = close_fee_kind(
                datetime.fromisoformat(opened.ts),
                datetime.fromisoformat(row.ts),
            )
            expected = pair_fees(
                pair.leading_leg.fees,
                pair.trailing_leg.fees,
                kind,
                pair.leading_leg.lots,
                pair.trailing_leg.lots,
                float(row.leading_price),
                float(row.trailing_price),
            )
            assert row.fees == pytest.approx(expected)
            assert row.fees > 0
            gross = pair_pnl(
                opened.side,
                int(opened.leading_lots),
                int(opened.trailing_lots),
                pair.leading_leg.fees.lot_size,
                pair.trailing_leg.fees.lot_size,
                float(opened.leading_price),
                float(opened.trailing_price),
                float(row.leading_price),
                float(row.trailing_price),
            )
            assert row.pnl == pytest.approx(net_pnl(gross, float(opened.fees), float(row.fees)))
            if kind == "close_overnight":
                overnight += 1
            else:
                assert kind == "close_today"
                same_day += 1
            opened = None
        assert overnight >= 1
        assert same_day >= 1
        if pair.name == LITHIUM_PAIR:
            assert opened is None
        else:
            assert opened is not None
            assert opened.side == "short_leading"


def test_seed_fees_use_pair_helpers_and_overnight_close_exists(tmp_path: Path) -> None:
    _assert_seed_fees(seed_database(tmp_path / "seed.db"))
    _assert_seed_fees(DEFAULT_DB)


def test_data_layer_does_not_import_dash() -> None:
    source_path = Path(__file__).resolve().parents[2] / "eagle" / "dashboard" / "data.py"
    source = source_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".", 1)[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".", 1)[0])
    assert "dash" not in imported
    assert "plotly" not in imported
