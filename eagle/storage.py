"""SQLite storage for ticks, orders, fills, and round-trip trades.

Column names and types are a contract. The dashboard reads these tables
directly. Do not add, rename, or reorder columns.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS ticks (
    ts TEXT NOT NULL,
    hydroxide_symbol TEXT NOT NULL,
    carbonate_symbol TEXT NOT NULL,
    hydroxide_price REAL NOT NULL,
    carbonate_price REAL NOT NULL,
    lce REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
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

CREATE TABLE IF NOT EXISTS fills (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    ts TEXT NOT NULL,
    symbol TEXT NOT NULL,
    price REAL NOT NULL,
    volume INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS trades (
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

TABLES = ("ticks", "orders", "fills", "trades")
OPEN = "open"
CLOSE = "close"
SIDES = ("long_hydroxide", "short_hydroxide")


class StorageError(RuntimeError):
    """The database could not be opened or the trade log is inconsistent."""


@dataclass(frozen=True)
class StoredPosition:
    side: str
    lots: int
    hydroxide_price: float
    carbonate_price: float
    lce: float


class Storage:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        if self.path.exists() and self.path.is_dir():
            raise StorageError(f"db_path is a directory: {self.path}")
        parent = self.path.parent
        if str(parent) not in ("", ".") and not parent.exists():
            raise StorageError(f"database directory does not exist: {parent}")
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def insert_tick(
        self,
        ts: str,
        hydroxide_symbol: str,
        carbonate_symbol: str,
        hydroxide_price: float,
        carbonate_price: float,
        lce: float,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO ticks (
                ts, hydroxide_symbol, carbonate_symbol,
                hydroxide_price, carbonate_price, lce
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                ts,
                hydroxide_symbol,
                carbonate_symbol,
                hydroxide_price,
                carbonate_price,
                lce,
            ),
        )

    def insert_order(
        self,
        ts: str,
        leg: str,
        symbol: str,
        direction: str,
        offset: str,
        volume: int,
        price: float | None,
        status: str,
    ) -> int:
        cursor = self.conn.execute(
            """
            INSERT INTO orders (
                ts, leg, symbol, direction, offset, volume, price, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (ts, leg, symbol, direction, offset, volume, price, status),
        )
        return int(cursor.lastrowid)

    def insert_fill(
        self,
        order_id: int,
        ts: str,
        symbol: str,
        price: float,
        volume: int,
    ) -> int:
        cursor = self.conn.execute(
            """
            INSERT INTO fills (order_id, ts, symbol, price, volume)
            VALUES (?, ?, ?, ?, ?)
            """,
            (order_id, ts, symbol, price, volume),
        )
        return int(cursor.lastrowid)

    def insert_trade(
        self,
        ts: str,
        event: str,
        side: str,
        lots: int,
        hydroxide_price: float,
        carbonate_price: float,
        lce: float,
        pnl: float | None,
    ) -> int:
        if event not in (OPEN, CLOSE):
            raise StorageError("event must be 'open' or 'close'")
        if side not in SIDES:
            raise StorageError("side must be 'long_hydroxide' or 'short_hydroxide'")
        if event == OPEN and pnl is not None:
            raise StorageError("open trades must store a null pnl")
        if event == CLOSE and pnl is None:
            raise StorageError("close trades require pnl")
        cursor = self.conn.execute(
            """
            INSERT INTO trades (
                ts, event, side, lots, hydroxide_price, carbonate_price, lce, pnl
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (ts, event, side, lots, hydroxide_price, carbonate_price, lce, pnl),
        )
        return int(cursor.lastrowid)

    def commit(self) -> None:
        self.conn.commit()

    def rollback(self) -> None:
        self.conn.rollback()

    def rows(self, table: str) -> list[sqlite3.Row]:
        if table not in TABLES:
            raise StorageError(f"unknown table: {table}")
        return list(self.conn.execute(f"SELECT * FROM {table} ORDER BY rowid"))

    def open_position(self) -> StoredPosition | None:
        """Replay the trade log. The newest unmatched open is the position."""
        found: StoredPosition | None = None
        query = """
            SELECT event, side, lots, hydroxide_price, carbonate_price, lce
            FROM trades
            ORDER BY id
        """
        for row in self.conn.execute(query):
            if row["event"] == OPEN:
                if found is not None:
                    raise StorageError(
                        "trade log opens a second position before closing"
                    )
                found = StoredPosition(
                    side=row["side"],
                    lots=int(row["lots"]),
                    hydroxide_price=float(row["hydroxide_price"]),
                    carbonate_price=float(row["carbonate_price"]),
                    lce=float(row["lce"]),
                )
                continue
            if found is None:
                raise StorageError("trade log closes a position that is not open")
            if row["side"] != found.side:
                raise StorageError("close side does not match the open position")
            found = None
        return found
