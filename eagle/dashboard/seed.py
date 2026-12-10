"""Write a small Eagle SQLite database so the dashboard can run without the engine.

Usage::

    python -m eagle.dashboard.seed --force
"""

from __future__ import annotations

import argparse
import math
import sqlite3
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from eagle.dashboard.data import DEFAULT_CLOSE_TARGET

HYDROXIDE_SYMBOL = "GFEX.lh2605"
CARBONATE_SYMBOL = "GFEX.lc2605"

# Index into the generated tick series, then event, side, lots, pnl.
# Shorts are the peaks (LCE above open_high), the long is the trough
# (LCE below open_low), and closes are the ticks on close_target.
TRADE_PLAN = (
    (11, "open", "short_hydroxide", 2, None),
    (22, "close", "short_hydroxide", 2, 960.0),
    (33, "open", "long_hydroxide", 2, None),
    (44, "close", "long_hydroxide", 2, 1240.0),
    (55, "open", "short_hydroxide", 2, None),
    (66, "close", "short_hydroxide", 2, 480.0),
)

_N_TICKS = 72

DEFAULT_DB = Path(__file__).resolve().parent / "fixtures" / "seed.db"

SCHEMA = """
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
    price REAL NOT NULL,
    status TEXT NOT NULL
);

CREATE TABLE fills (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL,
    ts TEXT NOT NULL,
    symbol TEXT NOT NULL,
    price REAL NOT NULL,
    volume INTEGER NOT NULL
);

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


def create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def seed_database(db_path: str | Path) -> Path:
    """Replace ``db_path`` with a deterministic demo database."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()

    ticks = [_tick(i) for i in range(_N_TICKS)]
    trades = _trades(ticks)
    orders, fills = _orders_and_fills(trades)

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
            [
                (
                    row["ts"],
                    row["hydroxide_symbol"],
                    row["carbonate_symbol"],
                    row["hydroxide_price"],
                    row["carbonate_price"],
                    row["lce"],
                )
                for row in ticks
            ],
        )
        conn.executemany(
            """
            INSERT INTO trades (
                id, ts, event, side, lots,
                hydroxide_price, carbonate_price, lce, pnl
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    row["id"],
                    row["ts"],
                    row["event"],
                    row["side"],
                    row["lots"],
                    row["hydroxide_price"],
                    row["carbonate_price"],
                    row["lce"],
                    row["pnl"],
                )
                for row in trades
            ],
        )
        conn.executemany(
            """
            INSERT INTO orders (
                id, ts, leg, symbol, direction, offset, volume, price, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            orders,
        )
        conn.executemany(
            """
            INSERT INTO fills (id, order_id, ts, symbol, price, volume)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            fills,
        )
        conn.commit()
    finally:
        conn.close()
    return path


# GFEX day session, Beijing time, bounds inclusive. Counts sum to half of
# ``_N_TICKS`` so Monday 2026-03-02 and Tuesday 2026-03-03 each contribute
# one session day. The 10:15 break, lunch, and overnight close are omitted.
_SESSION_WINDOWS = (
    (time(9, 0, 1), time(10, 14, 59), 4),
    (time(10, 30, 1), time(11, 29, 59), 13),
    (time(13, 30, 1), time(14, 59, 59), 19),
)
_BEIJING = ZoneInfo("Asia/Shanghai")


def _session_instants() -> tuple[datetime, ...]:
    """Tick clocks inside Beijing sessions, skipping the closed stretches."""
    per_day = sum(count for _, _, count in _SESSION_WINDOWS)
    if per_day * 2 != _N_TICKS:
        raise RuntimeError("session point counts must fill the seed")
    start = datetime(2026, 3, 2, tzinfo=_BEIJING)
    instants: list[datetime] = []
    for day_index in range(2):
        day = start + timedelta(days=day_index)
        for open_at, close_at, count in _SESSION_WINDOWS:
            begin = datetime.combine(day.date(), open_at, tzinfo=_BEIJING)
            end = datetime.combine(day.date(), close_at, tzinfo=_BEIJING)
            span = (end - begin).total_seconds()
            for step in range(count):
                offset = 0 if count == 1 else round(span * step / (count - 1))
                instants.append(begin + timedelta(seconds=offset))
    return tuple(instants)


_INSTANTS = _session_instants()


def _timestamp(index: int) -> str:
    # Engine rows are timezone-aware UTC via ``datetime.isoformat()``.
    return _INSTANTS[index].astimezone(UTC).isoformat(timespec="seconds")


def _tick(index: int) -> dict[str, object]:
    # Shape the two prices so their ratio swings about 0.83 to 0.97.
    # Stored LCE is that ratio, not a separate series.
    carbonate = round(77000 + 400 * math.sin(index / 9) + 3 * index, 2)
    target = DEFAULT_CLOSE_TARGET + 0.07 * math.sin(index / 7)
    hydroxide = round(target * carbonate, 2)
    lce = hydroxide / carbonate
    return {
        "ts": _timestamp(index),
        "hydroxide_symbol": HYDROXIDE_SYMBOL,
        "carbonate_symbol": CARBONATE_SYMBOL,
        "hydroxide_price": hydroxide,
        "carbonate_price": carbonate,
        "lce": lce,
    }


def _trades(ticks: list[dict[str, object]]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for trade_id, (index, event, side, lots, pnl) in enumerate(TRADE_PLAN, start=1):
        tick = ticks[index]
        rows.append(
            {
                "id": trade_id,
                "ts": tick["ts"],
                "event": event,
                "side": side,
                "lots": lots,
                "hydroxide_price": tick["hydroxide_price"],
                "carbonate_price": tick["carbonate_price"],
                "lce": tick["lce"],
                "pnl": pnl,
            }
        )
    return rows


def _orders_and_fills(
    trades: list[dict[str, object]],
) -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
    orders: list[tuple[object, ...]] = []
    fills: list[tuple[object, ...]] = []
    next_id = 1
    for trade in trades:
        buy_hydroxide = (trade["side"] == "long_hydroxide") == (trade["event"] == "open")
        offset = "OPEN" if trade["event"] == "open" else "CLOSE"
        legs = (
            (
                "hydroxide",
                HYDROXIDE_SYMBOL,
                trade["hydroxide_price"],
                "BUY" if buy_hydroxide else "SELL",
            ),
            (
                "carbonate",
                CARBONATE_SYMBOL,
                trade["carbonate_price"],
                "SELL" if buy_hydroxide else "BUY",
            ),
        )
        for leg, symbol, price, direction in legs:
            orders.append(
                (
                    next_id,
                    trade["ts"],
                    leg,
                    symbol,
                    direction,
                    offset,
                    trade["lots"],
                    price,
                    "FINISHED",
                )
            )
            fills.append((next_id, next_id, trade["ts"], symbol, price, trade["lots"]))
            next_id += 1
    return orders, fills


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Write a demo Eagle SQLite database")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="Database file to write")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace the database if it already exists",
    )
    args = parser.parse_args(argv)
    path = Path(args.db)
    if path.exists() and not args.force:
        raise SystemExit(f"{path} already exists; pass --force to replace it")
    seed_database(path)
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
