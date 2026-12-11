"""Data-layer tests: loads, filters, read-only open, empty database."""

from __future__ import annotations

import ast
import csv
import math
import os
import sqlite3
import time
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path

import pytest

from eagle.config import example_fees
from eagle.dashboard.data import (
    DEFAULT_CLOSE_TARGET,
    DEFAULT_OPEN_HIGH,
    DEFAULT_OPEN_LOW,
    TRADE_COLUMNS,
    connect_readonly,
    load_config,
    load_ticks,
    load_trades,
    trades_to_csv,
    trades_to_records,
)
from eagle.dashboard.seed import DEFAULT_DB, create_schema, seed_database
from eagle.fees import close_fee_kind, net_pnl, spread_fees
from eagle.strategy import trade_pnl

FIXTURE_CONFIG = (
    Path(__file__).resolve().parents[2] / "eagle" / "dashboard" / "fixtures" / "example.config.yaml"
)


def _write(path: Path, ticks: list[tuple], trades: list[tuple]) -> None:
    conn = sqlite3.connect(path)
    try:
        create_schema(conn)
        conn.executemany(
            """
            INSERT INTO ticks (
                ts, hydroxide_symbol, carbonate_symbol,
                hydroxide_price, carbonate_price, lce
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            ticks,
        )
        conn.executemany(
            """
            INSERT INTO trades (
                id, ts, event, side, lots,
                hydroxide_price, carbonate_price, lce, pnl
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            trades,
        )
        conn.commit()
    finally:
        conn.close()


def _sample(path: Path) -> None:
    ticks = [
        ("2026-03-01T23:30:00", "GFEX.lh2605", "GFEX.lc2605", 73000.0, 76000.0, -40.0),
        ("2026-03-02T09:00:00", "GFEX.lh2605", "GFEX.lc2605", 73100.0, 76100.0, -120.0),
        ("2026-03-02T15:00:00", "GFEX.lh2605", "GFEX.lc2605", 73400.0, 76300.0, 10.0),
        ("2026-03-03T09:00:00", "GFEX.lh2605", "GFEX.lc2605", 73600.0, 76400.0, 140.0),
    ]
    trades = [
        (
            1,
            "2026-03-01T23:30:00",
            "open",
            "long_hydroxide",
            1,
            73000.0,
            76000.0,
            -40.0,
            None,
        ),
        (
            2,
            "2026-03-02T09:00:00",
            "open",
            "short_hydroxide",
            2,
            73100.0,
            76100.0,
            -120.0,
            None,
        ),
        (
            3,
            "2026-03-02T15:00:00",
            "close",
            "long_hydroxide",
            1,
            73400.0,
            76300.0,
            10.0,
            50.0,
        ),
        (
            4,
            "2026-03-03T09:00:00",
            "close",
            "short_hydroxide",
            2,
            73600.0,
            76400.0,
            140.0,
            -15.0,
        ),
    ]
    _write(path, ticks, trades)


def test_load_ticks_and_trades_from_seed(tmp_path: Path) -> None:
    db = seed_database(tmp_path / "seed.db")
    ticks = load_ticks(db)
    trades = load_trades(db)

    assert list(ticks.columns) == [
        "ts",
        "hydroxide_symbol",
        "carbonate_symbol",
        "hydroxide_price",
        "carbonate_price",
        "lce",
    ]
    assert list(trades.columns) == list(TRADE_COLUMNS)
    assert len(ticks) == 72
    assert len(trades) == 6
    assert ticks["ts"].is_monotonic_increasing
    assert set(ticks["ts"].str.slice(0, 10)) == {"2026-03-02", "2026-03-03"}
    assert set(trades["ts"].str.slice(0, 10)) == {"2026-03-02", "2026-03-03"}
    assert set(trades["event"]) == {"open", "close"}
    assert set(trades["side"]) == {"long_hydroxide", "short_hydroxide"}

    by_ts = ticks.set_index("ts")
    for trade in trades.itertuples(index=False):
        tick = by_ts.loc[trade.ts]
        assert trade.hydroxide_price == tick.hydroxide_price
        assert trade.carbonate_price == tick.carbonate_price
        assert trade.lce == tick.lce

    opens = trades[trades["event"] == "open"]
    assert set(opens["side"]) == {"long_hydroxide", "short_hydroxide"}
    assert (trades["event"] == "close").any()


def test_filters_date_side_and_event(tmp_path: Path) -> None:
    db = tmp_path / "trades.db"
    _sample(db)

    # 2026-03-01T23:30:00 has no offset, so it is UTC: 2026-03-02 07:30 Beijing.
    march_2 = load_trades(db, start="2026-03-02", end="2026-03-02")
    assert list(march_2["id"]) == [1, 2, 3]

    from_march_2 = load_trades(db, start="2026-03-02", end="2026-03-03")
    assert list(from_march_2["id"]) == [1, 2, 3, 4]

    after_noon = load_trades(db, start="2026-03-02T15:00:00")
    assert list(after_noon["id"]) == [3, 4]

    through_open = load_trades(db, end="2026-03-02T09:00:00")
    assert list(through_open["id"]) == [1, 2]

    longs = load_trades(db, side="long_hydroxide")
    assert set(longs["side"]) == {"long_hydroxide"}
    assert list(longs["id"]) == [1, 3]

    closes = load_trades(db, event="close")
    assert set(closes["event"]) == {"close"}
    assert list(closes["id"]) == [3, 4]

    one = load_trades(db, start="2026-03-02", side="short_hydroxide", event="open")
    assert list(one["id"]) == [2]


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
                (
                    1,
                    "2026-03-02T15:59:59Z",
                    "close",
                    "long_hydroxide",
                    1,
                    1.0,
                    1.0,
                    1.0,
                    None,
                ),
                (
                    2,
                    "2026-03-02T16:00:00Z",
                    "open",
                    "short_hydroxide",
                    1,
                    1.0,
                    1.0,
                    1.0,
                    None,
                ),
                (
                    3,
                    "2026-03-02T18:30:00+00:00",
                    "open",
                    "long_hydroxide",
                    1,
                    1.0,
                    1.0,
                    1.0,
                    None,
                ),
            ],
        )

        on_second = load_trades(db, start="2026-03-02", end="2026-03-02")
        on_third = load_trades(db, start="2026-03-03", end="2026-03-03")
        assert list(on_second["id"]) == [1]
        assert list(on_third["id"]) == [2, 3]
        assert 3 not in set(on_second["id"])

        # 15:59:59Z is 23:59:59 Beijing on 03-02; 16:00:00Z is 00:00:00 on 03-03.
        assert list(load_trades(db, end="2026-03-02")["id"]) == [1]
        assert list(load_trades(db, start="2026-03-03")["id"]) == [2, 3]
        assert list(load_trades(db)["id"]) == [1, 2, 3]

        shown_second = trades_to_records(on_second)
        shown_third = trades_to_records(on_third)
        assert shown_second[0]["ts"] == "2026-03-02 23:59:59 Beijing (UTC+8)"
        assert shown_third[0]["ts"] == "2026-03-03 00:00:00 Beijing (UTC+8)"
        assert shown_third[1]["ts"] == "2026-03-03 02:30:00 Beijing (UTC+8)"

        exported = list(csv.DictReader(StringIO(trades_to_csv(on_third))))
        assert [row["id"] for row in exported] == ["2", "3"]
        assert [row["ts"] for row in exported] == [row["ts"] for row in shown_third]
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
        load_trades(db, side="long")
    with pytest.raises(ValueError, match="event"):
        load_trades(db, event="fill")


def test_csv_export_matches_filter(tmp_path: Path) -> None:
    db = tmp_path / "trades.db"
    _sample(db)
    closes = load_trades(db, event="close")
    csv_text = trades_to_csv(closes)
    header, *rows = csv_text.strip().splitlines()
    assert header == ",".join(TRADE_COLUMNS)
    assert len(rows) == 2
    assert rows[0].split(",")[0] == "3"

    records = trades_to_records(load_trades(db, event="open"))
    assert records[0]["pnl"] is None
    assert records[0]["event"] == "open"


def test_readonly_uri_and_rejected_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = seed_database(tmp_path / "seed db.db")
    seen: dict[str, object] = {}
    real_connect = sqlite3.connect

    def spy(*args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", spy)
    ticks = load_ticks(db)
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
                "INSERT INTO ticks (ts, hydroxide_symbol, carbonate_symbol, "
                "hydroxide_price, carbonate_price, lce) VALUES (?, ?, ?, ?, ?, ?)",
                ("2026-03-04T09:00:00", "H", "C", 1, 1, 1),
            )
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("CREATE TABLE hack (x)")
    finally:
        conn.close()

    assert len(load_ticks(db)) == 72


def test_empty_database(tmp_path: Path) -> None:
    no_tables = tmp_path / "empty.db"
    sqlite3.connect(no_tables).close()
    ticks = load_ticks(no_tables)
    trades = load_trades(no_tables, start="2026-03-02", side="long_hydroxide", event="open")
    assert ticks.empty
    assert trades.empty
    assert list(ticks.columns) == [
        "ts",
        "hydroxide_symbol",
        "carbonate_symbol",
        "hydroxide_price",
        "carbonate_price",
        "lce",
    ]
    assert list(trades.columns) == list(TRADE_COLUMNS)
    assert trades_to_records(trades) == []
    assert trades_to_csv(trades).strip() == ",".join(TRADE_COLUMNS)

    schema_only = tmp_path / "schema.db"
    conn = sqlite3.connect(schema_only)
    try:
        create_schema(conn)
        conn.commit()
    finally:
        conn.close()
    assert load_ticks(schema_only).empty
    assert load_trades(schema_only).empty


def test_missing_database_raises(tmp_path: Path) -> None:
    missing = tmp_path / "missing.db"
    with pytest.raises(FileNotFoundError):
        load_ticks(missing)


def test_load_config_keys_and_relative_db(tmp_path: Path) -> None:
    db = tmp_path / "data" / "eagle.db"
    db.parent.mkdir()
    db.write_bytes(b"")
    config = tmp_path / "config.yaml"
    config.write_text(
        """\
storage:
  db_path: data/eagle.db
lce:
  open_low: 0.84
  close_target: 0.91
  open_high: 0.96
dashboard:
  poll_interval_seconds: 1.5
""",
        encoding="utf-8",
    )
    loaded = load_config(config)
    assert loaded.db_path == db.resolve()
    assert loaded.open_low == 0.84
    assert loaded.close_target == 0.91
    assert loaded.open_high == 0.96
    assert loaded.poll_interval_ms == 1500

    absolute = tmp_path / "abs.yaml"
    absolute.write_text(
        config.read_text(encoding="utf-8").replace("data/eagle.db", db.resolve().as_posix()),
        encoding="utf-8",
    )
    assert load_config(absolute).db_path == db.resolve()


def test_load_config_rejects_bad_values(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("storage: {}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="storage.db_path"):
        load_config(config)

    config.write_text(
        """\
storage:
  db_path: eagle.db
lce:
  open_low: 0.95
  close_target: 0.90
  open_high: 0.96
dashboard:
  poll_interval_seconds: 2
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="open_low"):
        load_config(config)

    config.write_text(
        """\
storage:
  db_path: eagle.db
lce:
  open_low: 0.85
  close_target: 0.90
  open_high: 0.95
dashboard:
  poll_interval_seconds: 0
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="poll_interval"):
        load_config(config)


def test_missing_lce_thresholds_use_defaults(tmp_path: Path) -> None:
    db = tmp_path / "eagle.db"
    db.write_bytes(b"")
    config = tmp_path / "config.yaml"
    config.write_text(
        """\
storage:
  db_path: eagle.db
dashboard:
  poll_interval_seconds: 2
""",
        encoding="utf-8",
    )
    loaded = load_config(config)
    assert loaded.open_low == DEFAULT_OPEN_LOW == 0.85
    assert loaded.close_target == DEFAULT_CLOSE_TARGET == 0.90
    assert loaded.open_high == DEFAULT_OPEN_HIGH == 0.95

    config.write_text(
        """\
storage:
  db_path: eagle.db
lce:
  close_target: 0.91
dashboard:
  poll_interval_seconds: 2
""",
        encoding="utf-8",
    )
    partial = load_config(config)
    assert partial.open_low == DEFAULT_OPEN_LOW
    assert partial.close_target == 0.91
    assert partial.open_high == DEFAULT_OPEN_HIGH


def test_seed_skips_the_10_15_break_lunch_and_overnight(tmp_path: Path) -> None:
    ticks = load_ticks(seed_database(tmp_path / "seed.db"))
    moments = [datetime.fromisoformat(ts) for ts in ticks["ts"]]
    deltas = [
        (moments[index + 1] - moments[index]).total_seconds() for index in range(len(moments) - 1)
    ]
    # 10:14:59 to 10:30:01 Beijing, once each session day.
    assert sum(900 <= gap <= 910 for gap in deltas) == 2
    # 11:29:59 to 13:30:01 Beijing.
    assert sum(7200 <= gap <= 7210 for gap in deltas) == 2
    # Monday 14:59:59 to Tuesday 09:00:01 Beijing.
    assert sum(gap >= 18 * 3600 for gap in deltas) == 1
    assert all(
        moment.utcoffset() is not None and moment.utcoffset().total_seconds() == 0
        for moment in moments
    )


def test_seed_lce_is_price_ratio_and_closes_near_target() -> None:
    loaded = load_config(FIXTURE_CONFIG)
    ticks = load_ticks(loaded.db_path)
    trades = load_trades(loaded.db_path)
    for row in ticks.itertuples(index=False):
        assert row.lce == row.hydroxide_price / row.carbonate_price
    for row in trades.itertuples(index=False):
        assert row.lce == row.hydroxide_price / row.carbonate_price
    closes = trades[trades["event"] == "close"]
    assert not closes.empty
    assert (closes["lce"] - loaded.close_target).abs().max() <= 0.002
    longs = trades[(trades["event"] == "open") & (trades["side"] == "long_hydroxide")]
    shorts = trades[(trades["event"] == "open") & (trades["side"] == "short_hydroxide")]
    assert not longs.empty
    assert not shorts.empty
    assert longs["lce"].max() <= loaded.open_low
    assert shorts["lce"].min() >= loaded.open_high


def test_committed_fixture_matches_seed(tmp_path: Path) -> None:
    loaded = load_config(FIXTURE_CONFIG)
    assert loaded.db_path == DEFAULT_DB.resolve()
    assert loaded.poll_interval_ms == 2000
    fresh = seed_database(tmp_path / "fresh.db")
    assert trades_to_records(load_trades(fresh)) == trades_to_records(load_trades(loaded.db_path))
    assert load_ticks(fresh).to_dict("records") == load_ticks(loaded.db_path).to_dict("records")

    conn = connect_readonly(loaded.db_path)
    try:
        names = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        order_count = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        fill_count = conn.execute("SELECT COUNT(*) FROM fills").fetchone()[0]
    finally:
        conn.close()
    assert {"ticks", "orders", "fills", "trades"} <= names
    assert order_count == 12
    assert fill_count == 12

    lce = load_ticks(loaded.db_path)["lce"]
    assert lce.min() < loaded.open_low < loaded.close_target < loaded.open_high < lce.max()


def _is_null(value: object) -> bool:
    if value is None:
        return True
    try:
        return math.isnan(float(value))
    except (TypeError, ValueError):
        return False


def _write_display(path: Path) -> None:
    """One open just before Beijing midnight, and its close the next UTC hour."""
    conn = sqlite3.connect(path)
    try:
        create_schema(conn)
        conn.executemany(
            """
            INSERT INTO trades (
                id, ts, event, side, lots,
                hydroxide_price, carbonate_price, lce, pnl, fees
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    1,
                    "2026-03-02T18:30:00+00:00",
                    "open",
                    "long_hydroxide",
                    1,
                    85000.0,
                    100000.0,
                    0.85,
                    None,
                    1.2,
                ),
                (
                    2,
                    "2026-03-03T01:00:00+00:00",
                    "close",
                    "long_hydroxide",
                    1,
                    90000.0,
                    100000.0,
                    0.851234567,
                    100.126,
                    10.256,
                ),
            ],
        )
        conn.commit()
    finally:
        conn.close()


def _display_rows(db: Path) -> tuple[list[dict[str, object]], list[dict[str, str]]]:
    trades = load_trades(db)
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


def test_trade_lce_has_six_decimals(tmp_path: Path) -> None:
    db = tmp_path / "display.db"
    _write_display(db)
    records, exported = _display_rows(db)
    assert records[0]["lce"] == "0.850000"
    assert records[1]["lce"] == f"{0.851234567:.6f}" == "0.851235"
    assert exported[0]["lce"] == "0.850000"
    assert exported[1]["lce"] == "0.851235"
    assert all(len(str(row["lce"]).split(".")[1]) == 6 for row in records)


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


def _assert_seed_fees(db: Path) -> None:
    trades = load_trades(db)
    schedule = example_fees()
    opened = None
    overnight = 0
    same_day = 0
    for row in trades.itertuples(index=False):
        lots = int(row.lots)
        hydroxide = float(row.hydroxide_price)
        carbonate = float(row.carbonate_price)
        if row.event == "open":
            expected = spread_fees(schedule, "open", lots, hydroxide, carbonate)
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
        expected = spread_fees(schedule, kind, lots, hydroxide, carbonate)
        assert row.fees == pytest.approx(expected)
        gross = trade_pnl(
            opened.side,
            int(opened.lots),
            float(opened.hydroxide_price),
            float(opened.carbonate_price),
            hydroxide,
            carbonate,
        )
        assert row.pnl == pytest.approx(net_pnl(gross, float(opened.fees), float(row.fees)))
        if kind == "close_overnight":
            overnight += 1
            assert row.fees > 0
        else:
            same_day += 1
            assert kind == "close_today"
            assert row.fees == 0
        opened = None
    assert opened is None
    assert overnight >= 1
    assert same_day >= 1


def test_seed_fees_are_nonzero_where_expected_and_overnight_close_exists(tmp_path: Path) -> None:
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
