"""Schema contract and round trip."""

from __future__ import annotations

import sqlite3

import pytest

from eagle.storage import Storage, StorageError

COLUMNS = {
    "ticks": [
        ("ts", "TEXT"),
        ("hydroxide_symbol", "TEXT"),
        ("carbonate_symbol", "TEXT"),
        ("hydroxide_price", "REAL"),
        ("carbonate_price", "REAL"),
        ("lce", "REAL"),
    ],
    "orders": [
        ("id", "INTEGER"),
        ("ts", "TEXT"),
        ("leg", "TEXT"),
        ("symbol", "TEXT"),
        ("direction", "TEXT"),
        ("offset", "TEXT"),
        ("volume", "INTEGER"),
        ("price", "REAL"),
        ("status", "TEXT"),
    ],
    "fills": [
        ("id", "INTEGER"),
        ("order_id", "INTEGER"),
        ("ts", "TEXT"),
        ("symbol", "TEXT"),
        ("price", "REAL"),
        ("volume", "INTEGER"),
    ],
    "trades": [
        ("id", "INTEGER"),
        ("ts", "TEXT"),
        ("event", "TEXT"),
        ("side", "TEXT"),
        ("lots", "INTEGER"),
        ("hydroxide_price", "REAL"),
        ("carbonate_price", "REAL"),
        ("lce", "REAL"),
        ("pnl", "REAL"),
        ("fees", "REAL"),
    ],
}


def _columns(storage: Storage, table: str) -> list[tuple[str, str]]:
    rows = storage.conn.execute(f"PRAGMA table_info({table})").fetchall()
    return [(row["name"], row["type"]) for row in rows]


def test_schema_columns_match_the_contract(tmp_path):
    storage = Storage(tmp_path / "eagle.sqlite3")
    try:
        assert list(COLUMNS) == ["ticks", "orders", "fills", "trades"]
        for table, expected in COLUMNS.items():
            assert _columns(storage, table) == expected
        mode = storage.conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert mode == "wal"
        columns = storage.conn.execute("PRAGMA table_info(trades)").fetchall()
        fees = columns[-1]
        assert fees["name"] == "fees"
        assert fees["notnull"] == 1
        assert fees["dflt_value"] == "0"
        pnl = columns[-2]
        assert pnl["name"] == "pnl"
        assert pnl["notnull"] == 0
        price = storage.conn.execute("PRAGMA table_info(orders)").fetchall()[7]
        assert price["name"] == "price"
        assert price["notnull"] == 0
    finally:
        storage.close()


def test_round_trip_and_reopen(tmp_path):
    path = tmp_path / "eagle.sqlite3"
    ts = "2026-12-08T02:00:00+00:00"
    storage = Storage(path)
    storage.insert_tick(ts, "KQ.m@GFEX.li", "KQ.m@GFEX.lc", 80000, 100000, 0.8)
    order_id = storage.insert_order(
        ts, "hydroxide", "GFEX.li2706", "BUY", "OPEN", 2, 80000, "filled"
    )
    fill_id = storage.insert_fill(order_id, ts, "GFEX.li2706", 80000, 2)
    open_id = storage.insert_trade(ts, "open", "long_hydroxide", 2, 80000, 100000, 0.8, None, 16)
    close_id = storage.insert_trade(ts, "close", "long_hydroxide", 2, 90000, 100000, 0.9, 20000, 6)
    storage.commit()
    storage.close()

    reopened = Storage(path)
    try:
        tick = reopened.rows("ticks")[0]
        assert tick["ts"] == ts
        assert tick["hydroxide_symbol"] == "KQ.m@GFEX.li"
        assert tick["carbonate_symbol"] == "KQ.m@GFEX.lc"
        assert tick["hydroxide_price"] == 80000
        assert tick["carbonate_price"] == 100000
        assert tick["lce"] == 0.8
        order = reopened.rows("orders")[0]
        assert order["id"] == order_id
        assert order["leg"] == "hydroxide"
        assert order["direction"] == "BUY"
        assert order["offset"] == "OPEN"
        assert order["volume"] == 2
        assert order["status"] == "filled"
        fill = reopened.rows("fills")[0]
        assert fill["id"] == fill_id
        assert fill["order_id"] == order_id
        assert fill["price"] == 80000
        assert fill["volume"] == 2
        trades = reopened.rows("trades")
        assert trades[0]["id"] == open_id
        assert trades[0]["event"] == "open"
        assert trades[0]["side"] == "long_hydroxide"
        assert trades[0]["pnl"] is None
        assert trades[0]["fees"] == 16
        assert trades[1]["id"] == close_id
        assert trades[1]["event"] == "close"
        assert trades[1]["pnl"] == 20000
        assert trades[1]["fees"] == 6
        assert reopened.open_position() is None
    finally:
        reopened.close()


def test_open_position_replay(tmp_path):
    storage = Storage(tmp_path / "eagle.sqlite3")
    try:
        storage.insert_trade(
            "2026-12-08T02:00:00+00:00",
            "open",
            "short_hydroxide",
            2,
            96000,
            100000,
            0.96,
            None,
        )
        storage.commit()
        position = storage.open_position()
        assert position is not None
        assert position.side == "short_hydroxide"
        assert position.lots == 2
        assert position.hydroxide_price == 96000
        assert position.ts == "2026-12-08T02:00:00+00:00"
        assert position.fees == 0
        with pytest.raises(StorageError, match="null pnl"):
            storage.insert_trade(
                "2026-12-08T02:01:00+00:00",
                "open",
                "long_hydroxide",
                2,
                1,
                1,
                1,
                0,
            )
        with pytest.raises(StorageError, match="require pnl"):
            storage.insert_trade(
                "2026-12-08T02:01:00+00:00",
                "close",
                "short_hydroxide",
                2,
                1,
                1,
                1,
                None,
            )
    finally:
        storage.close()


def test_trade_log_must_stay_a_single_position(tmp_path):
    storage = Storage(tmp_path / "eagle.sqlite3")
    try:
        storage.insert_trade("t1", "open", "long_hydroxide", 2, 1, 1, 0.5, None)
        storage.insert_trade("t2", "open", "long_hydroxide", 2, 1, 1, 0.5, None)
        storage.commit()
        with pytest.raises(StorageError, match="second position"):
            storage.open_position()
    finally:
        storage.close()


def test_check_constraint_rejects_unknown_event(tmp_path):
    storage = Storage(tmp_path / "eagle.sqlite3")
    try:
        with pytest.raises(sqlite3.IntegrityError):
            storage.conn.execute(
                """
                INSERT INTO trades (
                    ts, event, side, lots, hydroxide_price, carbonate_price, lce, pnl
                ) VALUES ('t', 'flip', 'long_hydroxide', 2, 1, 1, 0.5, NULL)
                """
            )
    finally:
        storage.close()


def test_missing_directory(tmp_path):
    with pytest.raises(StorageError, match="directory"):
        Storage(tmp_path / "missing" / "eagle.sqlite3")


OLD_TRADES = """
CREATE TABLE trades (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    event TEXT NOT NULL CHECK (event IN ('open', 'close')),
    side TEXT NOT NULL CHECK (side IN ('long_hydroxide', 'short_hydroxide')),
    lots INTEGER NOT NULL,
    hydroxide_price REAL NOT NULL,
    carbonate_price REAL NOT NULL,
    lce REAL NOT NULL,
    pnl REAL
);
"""

TRADE_COLUMNS = [
    "id",
    "ts",
    "event",
    "side",
    "lots",
    "hydroxide_price",
    "carbonate_price",
    "lce",
    "pnl",
    "fees",
]


def _old_db(path, rows: list[tuple]) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(OLD_TRADES)
    conn.executemany(
        """
        INSERT INTO trades (
            ts, event, side, lots, hydroxide_price, carbonate_price, lce, pnl
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    conn.close()


def test_migrates_pre_fees_trades_schema(tmp_path):
    path = tmp_path / "old.sqlite3"
    _old_db(
        path,
        [
            ("2026-12-07T16:01:00+00:00", "open", "long_hydroxide", 2, 80000, 100000, 0.8, None),
            ("2026-12-08T15:59:00+00:00", "close", "long_hydroxide", 2, 90000, 100000, 0.9, 20000),
        ],
    )

    def _check(storage: Storage) -> None:
        info = storage.conn.execute("PRAGMA table_info(trades)").fetchall()
        names = [row["name"] for row in info]
        assert names == TRADE_COLUMNS
        assert names[-1] == "fees"
        assert names.count("fees") == 1
        assert info[-1]["notnull"] == 1
        rows = storage.rows("trades")
        assert len(rows) == 2
        assert rows[0]["event"] == "open"
        assert rows[0]["side"] == "long_hydroxide"
        assert rows[0]["lots"] == 2
        assert rows[0]["hydroxide_price"] == 80000
        assert rows[0]["carbonate_price"] == 100000
        assert rows[0]["lce"] == 0.8
        assert rows[0]["pnl"] is None
        assert rows[0]["fees"] == 0
        assert rows[1]["event"] == "close"
        assert rows[1]["pnl"] == 20000
        assert rows[1]["hydroxide_price"] == 90000
        assert rows[1]["fees"] == 0
        assert storage.open_position() is None

    first = Storage(path)
    try:
        _check(first)
    finally:
        first.close()
    second = Storage(path)
    try:
        _check(second)
    finally:
        second.close()


def test_migrated_open_replays_with_zero_fees(tmp_path):
    path = tmp_path / "open.sqlite3"
    _old_db(
        path,
        [("2026-12-08T02:00:00+00:00", "open", "short_hydroxide", 2, 96000, 100000, 0.96, None)],
    )
    storage = Storage(path)
    try:
        position = storage.open_position()
        assert position is not None
        assert position.side == "short_hydroxide"
        assert position.lots == 2
        assert position.hydroxide_price == 96000
        assert position.ts == "2026-12-08T02:00:00+00:00"
        assert position.fees == 0
        names = [row["name"] for row in storage.conn.execute("PRAGMA table_info(trades)")]
        assert names[-1] == "fees"
    finally:
        storage.close()
