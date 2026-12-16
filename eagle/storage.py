"""SQLite storage for ticks, orders, fills, and round-trip trades.

Column names and types are the dashboard data contract. `pair` is the
contract pair name. Current position is derived by replaying `trades` for
that pair. There is no positions table.

On startup an old hydroxide/carbonate database is migrated once. A second
startup sees the new columns and writes nothing. Existing rows stay, tagged
`LEGACY_PAIR_NAME`.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

LEGACY_PAIR_NAME = "lithium hydroxide / lithium carbonate"

SCHEMA = """
CREATE TABLE IF NOT EXISTS ticks (
    ts TEXT NOT NULL,
    pair TEXT NOT NULL,
    leading_symbol TEXT NOT NULL,
    trailing_symbol TEXT NOT NULL,
    leading_price REAL NOT NULL,
    trailing_price REAL NOT NULL,
    ratio REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    pair TEXT NOT NULL,
    leg TEXT NOT NULL CHECK (leg IN ('leading', 'trailing')),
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
    pair TEXT NOT NULL,
    event TEXT NOT NULL CHECK (event IN ('open', 'close')),
    side TEXT NOT NULL CHECK (side IN ('long_leading', 'short_leading')),
    leading_lots INTEGER NOT NULL,
    trailing_lots INTEGER NOT NULL,
    leading_price REAL NOT NULL,
    trailing_price REAL NOT NULL,
    ratio REAL NOT NULL,
    pnl REAL,
    fees REAL NOT NULL DEFAULT 0
);
"""

INDEXES = """
CREATE INDEX IF NOT EXISTS idx_ticks_pair_ts ON ticks (pair, ts);
CREATE INDEX IF NOT EXISTS idx_trades_pair_id ON trades (pair, id);
CREATE INDEX IF NOT EXISTS idx_orders_pair_id ON orders (pair, id);
"""

NEW_TICKS = [
    "ts",
    "pair",
    "leading_symbol",
    "trailing_symbol",
    "leading_price",
    "trailing_price",
    "ratio",
]
OLD_TICKS = [
    "ts",
    "hydroxide_symbol",
    "carbonate_symbol",
    "hydroxide_price",
    "carbonate_price",
    "lce",
]
NEW_ORDERS = [
    "id",
    "ts",
    "pair",
    "leg",
    "symbol",
    "direction",
    "offset",
    "volume",
    "price",
    "status",
]
OLD_ORDERS = [
    "id",
    "ts",
    "leg",
    "symbol",
    "direction",
    "offset",
    "volume",
    "price",
    "status",
]
NEW_TRADES = [
    "id",
    "ts",
    "pair",
    "event",
    "side",
    "leading_lots",
    "trailing_lots",
    "leading_price",
    "trailing_price",
    "ratio",
    "pnl",
    "fees",
]
OLD_TRADES = [
    "id",
    "ts",
    "event",
    "side",
    "lots",
    "hydroxide_price",
    "carbonate_price",
    "lce",
    "pnl",
]
OLD_TRADES_FEES = [*OLD_TRADES, "fees"]
NEW_FILLS = ["id", "order_id", "ts", "symbol", "price", "volume"]

TABLES = ("ticks", "orders", "fills", "trades")
OPEN = "open"
CLOSE = "close"
SIDES = ("long_leading", "short_leading")
_SIDE_MAP = {"long_hydroxide": "long_leading", "short_hydroxide": "short_leading"}
_LEG_MAP = {"hydroxide": "leading", "carbonate": "trailing"}


class StorageError(RuntimeError):
    """The database could not be opened or the trade log is inconsistent."""


@dataclass(frozen=True)
class StoredPosition:
    pair: str
    side: str
    leading_lots: int
    trailing_lots: int
    leading_price: float
    trailing_price: float
    ratio: float
    ts: str
    fees: float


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
        _migrate(self.conn)
        self.conn.executescript(INDEXES)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def insert_tick(
        self,
        ts: str,
        pair: str,
        leading_symbol: str,
        trailing_symbol: str,
        leading_price: float,
        trailing_price: float,
        ratio: float,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO ticks (
                ts, pair, leading_symbol, trailing_symbol,
                leading_price, trailing_price, ratio
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ts,
                pair,
                leading_symbol,
                trailing_symbol,
                leading_price,
                trailing_price,
                ratio,
            ),
        )

    def pair_ratios(self, pair: str, limit: int | None = None) -> list[float]:
        """Ratios for `pair`, oldest to newest by rowid.

        `limit` keeps the newest rows only, still oldest to newest. Order is
        rowid, not `ts`, so an earlier day that was written later stays later.
        Skipped polls are not rows.
        """
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or limit < 1
        ):
            raise StorageError("limit must be an integer >= 1")
        if limit is None:
            query = "SELECT ratio FROM ticks WHERE pair = ? ORDER BY rowid"
            args: tuple[object, ...] = (pair,)
        else:
            query = """
                SELECT ratio FROM (
                    SELECT ratio, rowid AS tick_id
                    FROM ticks
                    WHERE pair = ?
                    ORDER BY rowid DESC
                    LIMIT ?
                )
                ORDER BY tick_id
            """
            args = (pair, limit)
        return [float(row["ratio"]) for row in self.conn.execute(query, args)]

    def insert_order(
        self,
        ts: str,
        pair: str,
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
                ts, pair, leg, symbol, direction, offset, volume, price, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (ts, pair, leg, symbol, direction, offset, volume, price, status),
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
        pair: str,
        event: str,
        side: str,
        leading_lots: int,
        trailing_lots: int,
        leading_price: float,
        trailing_price: float,
        ratio: float,
        pnl: float | None,
        fees: float = 0,
    ) -> int:
        if event not in (OPEN, CLOSE):
            raise StorageError("event must be 'open' or 'close'")
        if side not in SIDES:
            raise StorageError("side must be 'long_leading' or 'short_leading'")
        if event == OPEN and pnl is not None:
            raise StorageError("open trades must store a null pnl")
        if event == CLOSE and pnl is None:
            raise StorageError("close trades require pnl")
        cursor = self.conn.execute(
            """
            INSERT INTO trades (
                ts, pair, event, side, leading_lots, trailing_lots,
                leading_price, trailing_price, ratio, pnl, fees
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ts,
                pair,
                event,
                side,
                leading_lots,
                trailing_lots,
                leading_price,
                trailing_price,
                ratio,
                pnl,
                fees,
            ),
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

    def open_position(self, pair: str) -> StoredPosition | None:
        """Replay one pair. The newest unmatched open is the position."""
        found: StoredPosition | None = None
        query = """
            SELECT event, side, leading_lots, trailing_lots,
                   leading_price, trailing_price, ratio, ts, fees
            FROM trades
            WHERE pair = ?
            ORDER BY id
        """
        for row in self.conn.execute(query, (pair,)):
            if row["event"] == OPEN:
                if found is not None:
                    raise StorageError("trade log opens a second position before closing")
                found = StoredPosition(
                    pair=pair,
                    side=row["side"],
                    leading_lots=int(row["leading_lots"]),
                    trailing_lots=int(row["trailing_lots"]),
                    leading_price=float(row["leading_price"]),
                    trailing_price=float(row["trailing_price"]),
                    ratio=float(row["ratio"]),
                    ts=row["ts"],
                    fees=float(row["fees"]),
                )
                continue
            if found is None:
                raise StorageError("trade log closes a position that is not open")
            if row["side"] != found.side:
                raise StorageError("close side does not match the open position")
            found = None
        return found


def _names(conn: sqlite3.Connection, table: str) -> list[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return [row["name"] for row in rows]


def _mismatch(table: str, names: list[str]) -> StorageError:
    found = ", ".join(names) if names else "<missing>"
    return StorageError(
        f"{table} schema is {found}; expected the new columns or the pre-migration columns"
    )


def _migrate(conn: sqlite3.Connection) -> None:
    """Rebuild pre-migration tables in one transaction. A new database is a no-op."""
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("BEGIN")
        for leftover in ("ticks_new", "orders_new", "trades_new"):
            conn.execute(f"DROP TABLE IF EXISTS {leftover}")
        fills = _names(conn, "fills")
        if fills != NEW_FILLS:
            raise _mismatch("fills", fills)
        _migrate_ticks(conn)
        _migrate_orders(conn)
        _migrate_trades(conn)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def _migrate_ticks(conn: sqlite3.Connection) -> None:
    names = _names(conn, "ticks")
    if names == NEW_TICKS:
        return
    if names != OLD_TICKS:
        raise _mismatch("ticks", names)
    conn.execute(
        """
        CREATE TABLE ticks_new (
            ts TEXT NOT NULL,
            pair TEXT NOT NULL,
            leading_symbol TEXT NOT NULL,
            trailing_symbol TEXT NOT NULL,
            leading_price REAL NOT NULL,
            trailing_price REAL NOT NULL,
            ratio REAL NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO ticks_new (
            ts, pair, leading_symbol, trailing_symbol, leading_price, trailing_price, ratio
        )
        SELECT ts, ?, hydroxide_symbol, carbonate_symbol, hydroxide_price, carbonate_price, lce
        FROM ticks
        """,
        (LEGACY_PAIR_NAME,),
    )
    conn.execute("DROP TABLE ticks")
    conn.execute("ALTER TABLE ticks_new RENAME TO ticks")


def _migrate_orders(conn: sqlite3.Connection) -> None:
    names = _names(conn, "orders")
    if names == NEW_ORDERS:
        return
    if names != OLD_ORDERS:
        raise _mismatch("orders", names)
    for row in conn.execute("SELECT id, leg FROM orders"):
        if row["leg"] not in _LEG_MAP:
            raise StorageError(f"orders row {row['id']} has unknown leg {row['leg']}")
    conn.execute(
        """
        CREATE TABLE orders_new (
            id INTEGER PRIMARY KEY,
            ts TEXT NOT NULL,
            pair TEXT NOT NULL,
            leg TEXT NOT NULL CHECK (leg IN ('leading', 'trailing')),
            symbol TEXT NOT NULL,
            direction TEXT NOT NULL,
            offset TEXT NOT NULL,
            volume INTEGER NOT NULL,
            price REAL,
            status TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO orders_new (
            id, ts, pair, leg, symbol, direction, offset, volume, price, status
        )
        SELECT
            id, ts, ?,
            CASE leg WHEN 'hydroxide' THEN 'leading' WHEN 'carbonate' THEN 'trailing' END,
            symbol, direction, offset, volume, price, status
        FROM orders
        """,
        (LEGACY_PAIR_NAME,),
    )
    conn.execute("DROP TABLE orders")
    conn.execute("ALTER TABLE orders_new RENAME TO orders")


def _migrate_trades(conn: sqlite3.Connection) -> None:
    names = _names(conn, "trades")
    if names == NEW_TRADES:
        return
    if names not in (OLD_TRADES, OLD_TRADES_FEES):
        raise _mismatch("trades", names)
    for row in conn.execute("SELECT id, side FROM trades"):
        if row["side"] not in _SIDE_MAP:
            raise StorageError(f"trades row {row['id']} has unknown side {row['side']}")
    fee_sql = "fees" if "fees" in names else "0"
    conn.execute(
        """
        CREATE TABLE trades_new (
            id INTEGER PRIMARY KEY,
            ts TEXT NOT NULL,
            pair TEXT NOT NULL,
            event TEXT NOT NULL CHECK (event IN ('open', 'close')),
            side TEXT NOT NULL CHECK (side IN ('long_leading', 'short_leading')),
            leading_lots INTEGER NOT NULL,
            trailing_lots INTEGER NOT NULL,
            leading_price REAL NOT NULL,
            trailing_price REAL NOT NULL,
            ratio REAL NOT NULL,
            pnl REAL,
            fees REAL NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        f"""
        INSERT INTO trades_new (
            id, ts, pair, event, side, leading_lots, trailing_lots,
            leading_price, trailing_price, ratio, pnl, fees
        )
        SELECT
            id, ts, ?, event,
            CASE side
                WHEN 'long_hydroxide' THEN 'long_leading'
                WHEN 'short_hydroxide' THEN 'short_leading'
            END,
            lots, lots, hydroxide_price, carbonate_price, lce, pnl, {fee_sql}
        FROM trades
        """,
        (LEGACY_PAIR_NAME,),
    )
    conn.execute("DROP TABLE trades")
    conn.execute("ALTER TABLE trades_new RENAME TO trades")
