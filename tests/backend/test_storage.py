"""Schema contract and round trip."""

from __future__ import annotations

import sqlite3

import pytest

from eagle.storage import LEGACY_PAIR_NAME, Storage, StorageError

COLUMNS = {
    "ticks": [
        ("ts", "TEXT"),
        ("pair", "TEXT"),
        ("leading_symbol", "TEXT"),
        ("trailing_symbol", "TEXT"),
        ("leading_price", "REAL"),
        ("trailing_price", "REAL"),
        ("ratio", "REAL"),
    ],
    "orders": [
        ("id", "INTEGER"),
        ("ts", "TEXT"),
        ("pair", "TEXT"),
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
        ("pair", "TEXT"),
        ("event", "TEXT"),
        ("side", "TEXT"),
        ("leading_lots", "INTEGER"),
        ("trailing_lots", "INTEGER"),
        ("leading_price", "REAL"),
        ("trailing_price", "REAL"),
        ("ratio", "REAL"),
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
        price = storage.conn.execute("PRAGMA table_info(orders)").fetchall()[8]
        assert price["name"] == "price"
        assert price["notnull"] == 0
    finally:
        storage.close()


NAME = "lithium hydroxide / lithium carbonate"


def test_round_trip_and_reopen(tmp_path):
    path = tmp_path / "eagle.sqlite3"
    ts = "2026-12-08T02:00:00+00:00"
    storage = Storage(path)
    storage.insert_tick(ts, NAME, "KQ.m@GFEX.li", "KQ.m@GFEX.lc", 80000, 100000, 0.8)
    order_id = storage.insert_order(
        ts, NAME, "leading", "GFEX.li2706", "BUY", "OPEN", 2, 80000, "filled"
    )
    fill_id = storage.insert_fill(order_id, ts, "GFEX.li2706", 80000, 2)
    open_id = storage.insert_trade(
        ts, NAME, "open", "long_leading", 2, 2, 80000, 100000, 0.8, None, 16
    )
    close_id = storage.insert_trade(
        ts, NAME, "close", "long_leading", 2, 2, 90000, 100000, 0.9, 20000, 6
    )
    storage.commit()
    storage.close()

    reopened = Storage(path)
    try:
        tick = reopened.rows("ticks")[0]
        assert tick["ts"] == ts
        assert tick["pair"] == NAME
        assert tick["leading_symbol"] == "KQ.m@GFEX.li"
        assert tick["trailing_symbol"] == "KQ.m@GFEX.lc"
        assert tick["leading_price"] == 80000
        assert tick["trailing_price"] == 100000
        assert tick["ratio"] == 0.8
        order = reopened.rows("orders")[0]
        assert order["id"] == order_id
        assert order["leg"] == "leading"
        assert order["pair"] == NAME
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
        assert trades[0]["side"] == "long_leading"
        assert trades[0]["pnl"] is None
        assert trades[0]["fees"] == 16
        assert trades[1]["id"] == close_id
        assert trades[1]["event"] == "close"
        assert trades[1]["pnl"] == 20000
        assert trades[1]["fees"] == 6
        assert reopened.open_position(NAME) is None
    finally:
        reopened.close()


def test_open_position_replay(tmp_path):
    storage = Storage(tmp_path / "eagle.sqlite3")
    try:
        storage.insert_trade(
            "2026-12-08T02:00:00+00:00",
            NAME,
            "open",
            "short_leading",
            1,
            2,
            96000,
            100000,
            0.96,
            None,
        )
        storage.commit()
        position = storage.open_position(NAME)
        assert position is not None
        assert position.pair == NAME
        assert position.side == "short_leading"
        assert position.leading_lots == 1
        assert position.trailing_lots == 2
        assert position.leading_price == 96000
        assert position.ts == "2026-12-08T02:00:00+00:00"
        assert position.fees == 0
        with pytest.raises(StorageError, match="null pnl"):
            storage.insert_trade(
                "2026-12-08T02:01:00+00:00", NAME, "open", "long_leading", 2, 2, 1, 1, 1, 0
            )
        with pytest.raises(StorageError, match="require pnl"):
            storage.insert_trade(
                "2026-12-08T02:01:00+00:00", NAME, "close", "short_leading", 1, 2, 1, 1, 1, None
            )
    finally:
        storage.close()


def test_trade_log_must_stay_a_single_position(tmp_path):
    storage = Storage(tmp_path / "eagle.sqlite3")
    try:
        storage.insert_trade("t1", NAME, "open", "long_leading", 2, 2, 1, 1, 0.5, None)
        storage.insert_trade("t2", NAME, "open", "long_leading", 2, 2, 1, 1, 0.5, None)
        storage.commit()
        with pytest.raises(StorageError, match="second position"):
            storage.open_position(NAME)
    finally:
        storage.close()


def test_check_constraint_rejects_unknown_event(tmp_path):
    storage = Storage(tmp_path / "eagle.sqlite3")
    try:
        with pytest.raises(sqlite3.IntegrityError):
            storage.conn.execute(
                """
                INSERT INTO trades (
                    ts, pair, event, side, leading_lots, trailing_lots,
                    leading_price, trailing_price, ratio, pnl, fees
                ) VALUES ('t', ?, 'flip', 'long_leading', 2, 2, 1, 1, 0.5, NULL, 0)
                """,
                (NAME,),
            )
    finally:
        storage.close()


def test_missing_directory(tmp_path):
    with pytest.raises(StorageError, match="directory"):
        Storage(tmp_path / "missing" / "eagle.sqlite3")


def _old_connection(path, *, with_fees: bool):
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE ticks (
            ts TEXT NOT NULL,
            hydroxide_symbol TEXT NOT NULL,
            carbonate_symbol TEXT NOT NULL,
            hydroxide_price REAL NOT NULL,
            carbonate_price REAL NOT NULL,
            lce REAL NOT NULL
        );
        CREATE TABLE orders (
            id INTEGER PRIMARY KEY,
            ts TEXT NOT NULL,
            leg TEXT NOT NULL,
            symbol TEXT NOT NULL,
            direction TEXT NOT NULL,
            offset TEXT NOT NULL,
            volume INTEGER NOT NULL,
            price REAL,
            status TEXT NOT NULL
        );
        CREATE TABLE fills (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL REFERENCES orders(id),
            ts TEXT NOT NULL,
            symbol TEXT NOT NULL,
            price REAL NOT NULL,
            volume INTEGER NOT NULL
        );
        """
    )
    fees_sql = ", fees REAL NOT NULL DEFAULT 0" if with_fees else ""
    conn.execute(
        f"""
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
            {fees_sql}
        )
        """
    )
    return conn


def _seed_old(path, *, with_fees: bool) -> None:
    conn = _old_connection(path, with_fees=with_fees)
    conn.execute(
        """
        INSERT INTO ticks (
            ts, hydroxide_symbol, carbonate_symbol, hydroxide_price, carbonate_price, lce
        ) VALUES ('2026-12-08T02:00:00+00:00', 'KQ.m@GFEX.li', 'KQ.m@GFEX.lc', 80000, 100000, 0.8)
        """
    )
    conn.execute(
        "INSERT INTO orders (id, ts, leg, symbol, direction, offset, volume, price, status) "
        "VALUES (7, '2026-12-08T02:00:00+00:00', 'hydroxide', 'GFEX.li2706', "
        "'BUY', 'OPEN', 2, 80000, 'filled')"
    )
    conn.execute(
        "INSERT INTO orders (id, ts, leg, symbol, direction, offset, volume, price, status) "
        "VALUES (8, '2026-12-08T02:00:00+00:00', 'carbonate', 'GFEX.lc2609', "
        "'SELL', 'OPEN', 2, 100000, 'filled')"
    )
    conn.execute(
        """
        INSERT INTO fills (id, order_id, ts, symbol, price, volume)
        VALUES (3, 7, '2026-12-08T02:00:00+00:00', 'GFEX.li2706', 80000, 2)
        """
    )
    if with_fees:
        conn.execute(
            "INSERT INTO trades (id, ts, event, side, lots, hydroxide_price, "
            "carbonate_price, lce, pnl, fees) VALUES "
            "(4, '2026-12-08T02:00:00+00:00', 'open', 'long_hydroxide', 2, "
            "80000, 100000, 0.8, NULL, 12.5)"
        )
        conn.execute(
            "INSERT INTO trades (id, ts, event, side, lots, hydroxide_price, "
            "carbonate_price, lce, pnl, fees) VALUES "
            "(5, '2026-12-08T06:00:00+00:00', 'close', 'short_hydroxide', 2, "
            "90000, 100000, 0.9, 19900, 4)"
        )
    else:
        conn.execute(
            "INSERT INTO trades (id, ts, event, side, lots, hydroxide_price, "
            "carbonate_price, lce, pnl) VALUES "
            "(4, '2026-12-08T02:00:00+00:00', 'open', 'long_hydroxide', 2, "
            "80000, 100000, 0.8, NULL)"
        )
        conn.execute(
            "INSERT INTO trades (id, ts, event, side, lots, hydroxide_price, "
            "carbonate_price, lce, pnl) VALUES "
            "(5, '2026-12-08T06:00:00+00:00', 'close', 'long_hydroxide', 2, "
            "90000, 100000, 0.9, 20000)"
        )
    conn.commit()
    conn.close()


def _assert_migrated(storage: Storage, *, fees: tuple[float, float]) -> None:
    ticks = storage.rows("ticks")
    assert len(ticks) == 1
    assert ticks[0]["pair"] == LEGACY_PAIR_NAME
    assert ticks[0]["leading_symbol"] == "KQ.m@GFEX.li"
    assert ticks[0]["trailing_symbol"] == "KQ.m@GFEX.lc"
    assert ticks[0]["leading_price"] == 80000
    assert ticks[0]["trailing_price"] == 100000
    assert ticks[0]["ratio"] == 0.8
    orders = storage.rows("orders")
    assert [row["id"] for row in orders] == [7, 8]
    assert [row["leg"] for row in orders] == ["leading", "trailing"]
    assert {row["pair"] for row in orders} == {LEGACY_PAIR_NAME}
    fills = storage.rows("fills")
    assert fills[0]["id"] == 3
    assert fills[0]["order_id"] == 7
    assert fills[0]["price"] == 80000
    trades = storage.rows("trades")
    assert [row["id"] for row in trades] == [4, 5]
    assert trades[0]["pair"] == LEGACY_PAIR_NAME
    assert trades[0]["side"] == "long_leading"
    assert trades[0]["leading_lots"] == trades[0]["trailing_lots"] == 2
    assert trades[0]["leading_price"] == 80000
    assert trades[0]["ratio"] == 0.8
    assert trades[0]["pnl"] is None
    assert trades[0]["fees"] == fees[0]
    assert trades[1]["fees"] == fees[1]
    assert trades[1]["pnl"] is not None
    names = [row["name"] for row in storage.conn.execute("PRAGMA table_info(trades)")]
    assert names[-1] == "fees"


@pytest.mark.parametrize(
    ("with_fees", "fees"),
    [
        (False, (0, 0)),
        (True, (12.5, 4)),
    ],
)
def test_migrates_old_schema_and_is_idempotent(tmp_path, with_fees, fees):
    path = tmp_path / "old.sqlite3"
    _seed_old(path, with_fees=with_fees)
    first = Storage(path)
    try:
        _assert_migrated(first, fees=fees)
        if not with_fees:
            assert first.rows("trades")[1]["pnl"] == 20000
            assert first.rows("trades")[1]["side"] == "long_leading"
        else:
            assert first.rows("trades")[1]["side"] == "short_leading"
            assert first.rows("trades")[1]["pnl"] == 19900
        count = (
            len(first.rows("ticks")),
            len(first.rows("orders")),
            len(first.rows("fills")),
            len(first.rows("trades")),
        )
    finally:
        first.close()
    second = Storage(path)
    try:
        _assert_migrated(second, fees=fees)
        assert (
            len(second.rows("ticks")),
            len(second.rows("orders")),
            len(second.rows("fills")),
            len(second.rows("trades")),
        ) == count
    finally:
        second.close()


def test_migration_rejects_an_unknown_side(tmp_path):
    path = tmp_path / "bad.sqlite3"
    conn = _old_connection(path, with_fees=False)
    conn.execute("DROP TABLE trades")
    conn.execute(
        """
        CREATE TABLE trades (
            id INTEGER PRIMARY KEY,
            ts TEXT NOT NULL,
            event TEXT NOT NULL,
            side TEXT NOT NULL,
            lots INTEGER NOT NULL,
            hydroxide_price REAL NOT NULL,
            carbonate_price REAL NOT NULL,
            lce REAL NOT NULL,
            pnl REAL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO trades (
            id, ts, event, side, lots, hydroxide_price, carbonate_price, lce, pnl
        ) VALUES (1, 't', 'open', 'long_carbonate', 2, 1, 1, 0.5, NULL)
        """
    )
    conn.commit()
    conn.close()
    with pytest.raises(StorageError, match="unknown side long_carbonate"):
        Storage(path)
