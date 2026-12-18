"""Write a small Eagle SQLite database so the dashboard can run without the engine.

The file has two pairs, in the demo config's order. Each pair has ticks on
both sides of a session break, plus opens and closes. One close in each pair
is overnight (different Beijing dates). Fees and pnl come from the pair
helpers on ``eagle.fees`` and ``eagle.strategy``.

Usage::

    python -m eagle.dashboard.seed --force
"""

from __future__ import annotations

import argparse
import sqlite3
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from eagle.config import ContractPair, load_contract_pairs
from eagle.fees import close_fee_kind, net_pnl, pair_fees
from eagle.strategy import SHORT_LEADING, leg_instructions, pair_pnl, price_ratio

LITHIUM_PAIR = "lithium hydroxide / lithium carbonate"
GOLD_PAIR = "gold2704 / gold2702"

# Index into that pair's tick series, then event and side.
# Lithium index 33 is Monday and index 44 is Tuesday, so that close is overnight.
_LITHIUM_PLAN = (
    (11, "open", "short_leading"),
    (22, "close", "short_leading"),
    (33, "open", "long_leading"),
    (44, "close", "long_leading"),
    (55, "open", "short_leading"),
    (66, "close", "short_leading"),
)
# Gold events are matched to tick timestamps after the series is built.
# Same-day close, overnight close across the night session, then an
# unmatched short so the pair stays open with unequal leg lots.

_LITHIUM_KEYS = (
    (0, 0.9002),
    (11, 0.9300),
    (22, 0.9002),
    (33, 0.8700),
    (44, 0.9002),
    (55, 0.9300),
    (66, 0.9002),
    (71, 0.9100),
)
_LITHIUM_TRAILING = 80000.0
_GOLD_TRAILING = 500.0

_N_LITHIUM = 72

DEFAULT_DB = Path(__file__).resolve().parent / "fixtures" / "seed.db"
FIXTURE_CONFIG = Path(__file__).resolve().parent / "fixtures" / "example.config.yaml"

SCHEMA = """
CREATE TABLE ticks (
    ts TEXT NOT NULL,
    pair TEXT NOT NULL,
    leading_symbol TEXT NOT NULL,
    trailing_symbol TEXT NOT NULL,
    leading_price REAL NOT NULL,
    trailing_price REAL NOT NULL,
    ratio REAL NOT NULL
);

CREATE TABLE orders (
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

CREATE TABLE fills (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    ts TEXT NOT NULL,
    symbol TEXT NOT NULL,
    price REAL NOT NULL,
    volume INTEGER NOT NULL
);

CREATE TABLE trades (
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

CREATE INDEX IF NOT EXISTS idx_ticks_pair_ts ON ticks (pair, ts);
CREATE INDEX IF NOT EXISTS idx_trades_pair_id ON trades (pair, id);
CREATE INDEX IF NOT EXISTS idx_orders_pair_id ON orders (pair, id);
"""

_BEIJING = ZoneInfo("Asia/Shanghai")
_SESSION_WINDOWS = (
    (time(9, 0, 1), time(10, 14, 59), 4),
    (time(10, 30, 1), time(11, 29, 59), 13),
    (time(13, 30, 1), time(14, 59, 59), 19),
)


def create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def seed_database(db_path: str | Path) -> Path:
    """Replace ``db_path`` with a deterministic two-pair demo database."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()

    pairs = _demo_pairs()
    ticks: list[dict[str, object]] = []
    trades: list[dict[str, object]] = []
    for pair in pairs:
        series = _ticks_for(pair)
        ticks.extend(series)
        trades.extend(_trades_for(pair, series, _next_id(trades)))
    orders, fills = _orders_and_fills(pairs, trades)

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
            [
                (
                    row["ts"],
                    row["pair"],
                    row["leading_symbol"],
                    row["trailing_symbol"],
                    row["leading_price"],
                    row["trailing_price"],
                    row["ratio"],
                )
                for row in ticks
            ],
        )
        conn.executemany(
            """
            INSERT INTO trades (
                id, ts, pair, event, side, leading_lots, trailing_lots,
                leading_price, trailing_price, ratio, pnl, fees
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    row["id"],
                    row["ts"],
                    row["pair"],
                    row["event"],
                    row["side"],
                    row["leading_lots"],
                    row["trailing_lots"],
                    row["leading_price"],
                    row["trailing_price"],
                    row["ratio"],
                    row["pnl"],
                    row["fees"],
                )
                for row in trades
            ],
        )
        conn.executemany(
            """
            INSERT INTO orders (
                id, ts, pair, leg, symbol, direction, offset, volume, price, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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


def _demo_pairs() -> tuple[ContractPair, ...]:
    pairs = load_contract_pairs(FIXTURE_CONFIG)
    names = tuple(pair.name for pair in pairs)
    if names != (LITHIUM_PAIR, GOLD_PAIR):
        raise RuntimeError(f"demo config pairs are {names}")
    return pairs


def _next_id(trades: list[dict[str, object]]) -> int:
    if not trades:
        return 1
    return int(trades[-1]["id"]) + 1


def _ticks_for(pair: ContractPair) -> list[dict[str, object]]:
    if pair.name == LITHIUM_PAIR:
        instants = _lithium_instants()
        ratios = _interpolate(len(instants), _LITHIUM_KEYS)
        trailing = _LITHIUM_TRAILING
    elif pair.name == GOLD_PAIR:
        points = _gold_points()
        rows = [_tick(pair, moment, ratio, _GOLD_TRAILING) for moment, ratio in points]
        stamps = [str(row["ts"]) for row in rows]
        if stamps != sorted(stamps) or len(set(stamps)) != len(stamps):
            raise RuntimeError(f"{pair.name} ticks are not strictly increasing")
        return rows
    else:
        raise RuntimeError(f"no demo series for {pair.name}")
    if len(instants) != len(ratios):
        raise RuntimeError(f"{pair.name} tick and ratio lengths differ")
    rows = [_tick(pair, instants[index], ratios[index], trailing) for index in range(len(instants))]
    stamps = [str(row["ts"]) for row in rows]
    if stamps != sorted(stamps) or len(set(stamps)) != len(stamps):
        raise RuntimeError(f"{pair.name} ticks are not strictly increasing")
    return rows


def _tick(
    pair: ContractPair,
    moment: datetime,
    ratio: float,
    trailing: float,
) -> dict[str, object]:
    leading_px, trailing_px, stored = _prices(trailing, ratio)
    return {
        "ts": moment.astimezone(UTC).isoformat(timespec="seconds"),
        "pair": pair.name,
        "leading_symbol": pair.leading_leg.symbol,
        "trailing_symbol": pair.trailing_leg.symbol,
        "leading_price": leading_px,
        "trailing_price": trailing_px,
        "ratio": stored,
    }


def _prices(trailing: float, ratio: float) -> tuple[float, float, float]:
    trailing_px = round(float(trailing), 2)
    leading_px = round(float(ratio) * trailing_px, 2)
    stored = float(price_ratio(leading_px, trailing_px))
    return leading_px, trailing_px, stored


def _trades_for(
    pair: ContractPair,
    ticks: list[dict[str, object]],
    first_id: int,
) -> list[dict[str, object]]:
    plan = _LITHIUM_PLAN if pair.name == LITHIUM_PAIR else _gold_plan(ticks)
    rows: list[dict[str, object]] = []
    opened: dict[str, object] | None = None
    overnight = 0
    same_day = 0
    for offset, (index, event, side) in enumerate(plan):
        tick = ticks[index]
        leading = float(tick["leading_price"])
        trailing = float(tick["trailing_price"])
        stored = float(tick["ratio"])
        _require_band(pair, event, side, stored)
        lots_leading = pair.leading_leg.lots
        lots_trailing = pair.trailing_leg.lots
        if event == "open":
            fees = _event_fees(pair, "open", leading, trailing)
            pnl = None
            opened = {
                "ts": tick["ts"],
                "side": side,
                "leading_price": leading,
                "trailing_price": trailing,
                "fees": fees,
            }
        else:
            if opened is None:
                raise RuntimeError(f"{pair.name} close has no open")
            if opened["side"] != side:
                raise RuntimeError(f"{pair.name} close side does not match the open")
            kind = close_fee_kind(
                datetime.fromisoformat(str(opened["ts"])),
                datetime.fromisoformat(str(tick["ts"])),
            )
            fees = _event_fees(pair, kind, leading, trailing)
            gross = pair_pnl(
                str(opened["side"]),
                lots_leading,
                lots_trailing,
                pair.leading_leg.fees.lot_size,
                pair.trailing_leg.fees.lot_size,
                float(opened["leading_price"]),
                float(opened["trailing_price"]),
                leading,
                trailing,
            )
            pnl = net_pnl(gross, float(opened["fees"]), fees)
            if kind == "close_overnight":
                overnight += 1
            else:
                same_day += 1
            opened = None
        if str(tick["ts"]) != str(ticks[index]["ts"]):
            raise RuntimeError("trade is not on its tick")
        rows.append(
            {
                "id": first_id + offset,
                "ts": tick["ts"],
                "pair": pair.name,
                "event": event,
                "side": side,
                "leading_lots": lots_leading,
                "trailing_lots": lots_trailing,
                "leading_price": leading,
                "trailing_price": trailing,
                "ratio": stored,
                "pnl": pnl,
                "fees": fees,
            }
        )
    if overnight < 1 or same_day < 1:
        raise RuntimeError(f"{pair.name} needs a same-day close and an overnight close")
    if pair.name == LITHIUM_PAIR and opened is not None:
        raise RuntimeError("lithium demo should end flat")
    if pair.name == GOLD_PAIR and (opened is None or opened["side"] != SHORT_LEADING):
        raise RuntimeError("gold demo should end short_leading")
    return rows


def _require_band(pair: ContractPair, event: str, side: str, ratio: float) -> None:
    band = pair.price_ratio
    if event == "close":
        if abs(ratio - band.close_target) > band.close_tolerance:
            raise RuntimeError(f"{pair.name} close ratio {ratio} is outside tolerance")
        return
    if side == "long_leading" and not ratio < band.open_low:
        raise RuntimeError(f"{pair.name} long open ratio {ratio} is not below open_low")
    if side == "short_leading" and not ratio > band.open_high:
        raise RuntimeError(f"{pair.name} short open ratio {ratio} is not above open_high")


def _event_fees(pair: ContractPair, kind: str, leading: float, trailing: float) -> float:
    return pair_fees(
        pair.leading_leg.fees,
        pair.trailing_leg.fees,
        kind,
        pair.leading_leg.lots,
        pair.trailing_leg.lots,
        leading,
        trailing,
    )


def _orders_and_fills(
    pairs: tuple[ContractPair, ...],
    trades: list[dict[str, object]],
) -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
    by_name = {pair.name: pair for pair in pairs}
    orders: list[tuple[object, ...]] = []
    fills: list[tuple[object, ...]] = []
    next_id = 1
    for trade in trades:
        pair = by_name[str(trade["pair"])]
        legs = leg_instructions(
            str(trade["event"]),
            str(trade["side"]),
            int(trade["leading_lots"]),
            int(trade["trailing_lots"]),
        )
        for leg in legs:
            if leg.leg == "leading":
                symbol = pair.leading_leg.symbol
                price = trade["leading_price"]
            else:
                symbol = pair.trailing_leg.symbol
                price = trade["trailing_price"]
            orders.append(
                (
                    next_id,
                    trade["ts"],
                    pair.name,
                    leg.leg,
                    symbol,
                    leg.direction,
                    leg.offset,
                    leg.volume,
                    price,
                    "filled",
                )
            )
            fills.append((next_id, next_id, trade["ts"], symbol, price, leg.volume))
            next_id += 1
    return orders, fills


def _lithium_instants() -> tuple[datetime, ...]:
    """Beijing day-session clocks for Monday 2026-03-02 and Tuesday 2026-03-03.

    The 10:15 break, lunch, and the overnight close are omitted, so neighboring
    stored points sit on opposite sides of those gaps.
    """
    per_day = sum(count for _, _, count in _SESSION_WINDOWS)
    if per_day * 2 != _N_LITHIUM:
        raise RuntimeError("session point counts must fill the lithium seed")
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


def _gold_points() -> tuple[tuple[datetime, float], ...]:
    """Original gold anchors, plus extra prints inside open sessions.

    Closed gaps stay empty: the morning break, lunch, the day-to-night gap,
    and the stretch from the night close to the next morning. Tuesday lunch
    is skipped the same way. The extra points give both moving averages a window.
    """
    legs = (
        ((2026, 3, 2, 9, 0, 1), (2026, 3, 2, 10, 14, 59), 1.0000, 1.0200, 8),
        ((2026, 3, 2, 10, 30, 1), (2026, 3, 2, 11, 29, 59), 1.0100, 1.0025, 6),
        ((2026, 3, 2, 13, 30, 1), (2026, 3, 2, 14, 59, 59), 1.0000, 0.9980, 8),
        ((2026, 3, 2, 21, 0, 0), (2026, 3, 2, 22, 30, 0), 0.9800, 0.9900, 4),
        ((2026, 3, 2, 22, 30, 0), (2026, 3, 3, 2, 30, 0), 0.9900, 1.0025, 6),
        ((2026, 3, 3, 9, 0, 1), (2026, 3, 3, 10, 14, 59), 1.0000, 1.0040, 6),
        ((2026, 3, 3, 10, 30, 1), (2026, 3, 3, 11, 29, 59), 1.0150, 1.0100, 4),
        ((2026, 3, 3, 13, 30, 1), (2026, 3, 3, 14, 59, 59), 1.0060, 1.0080, 8),
    )
    points: list[tuple[datetime, float]] = []
    for start, end, left, right, interior in legs:
        begin = datetime(*start, tzinfo=_BEIJING)
        finish = datetime(*end, tzinfo=_BEIJING)
        chunk = [
            (begin, left),
            *_fill_between(begin, finish, left, right, interior),
            (finish, right),
        ]
        if points and points[-1][0] == chunk[0][0]:
            chunk = chunk[1:]
        points.extend(chunk)
    return tuple(points)


def _fill_between(
    start: datetime,
    end: datetime,
    left: float,
    right: float,
    interior: int,
) -> list[tuple[datetime, float]]:
    span = (end - start).total_seconds()
    filled: list[tuple[datetime, float]] = []
    for step in range(1, interior + 1):
        frac = step / (interior + 1)
        moment = start + timedelta(seconds=round(span * frac))
        base = left + (right - left) * frac
        wiggle = 0.003 if step % 2 else -0.003
        filled.append((moment, base + wiggle))
    return filled


_GOLD_EVENTS = (
    (datetime(2026, 3, 2, 10, 14, 59, tzinfo=_BEIJING), "open", "short_leading"),
    (datetime(2026, 3, 2, 11, 29, 59, tzinfo=_BEIJING), "close", "short_leading"),
    (datetime(2026, 3, 2, 21, 0, 0, tzinfo=_BEIJING), "open", "long_leading"),
    (datetime(2026, 3, 3, 2, 30, 0, tzinfo=_BEIJING), "close", "long_leading"),
    (datetime(2026, 3, 3, 10, 30, 1, tzinfo=_BEIJING), "open", "short_leading"),
)


def _gold_plan(ticks: list[dict[str, object]]) -> tuple[tuple[int, str, str], ...]:
    by_ts = {str(row["ts"]): index for index, row in enumerate(ticks)}
    plan: list[tuple[int, str, str]] = []
    for moment, event, side in _GOLD_EVENTS:
        stamp = moment.astimezone(UTC).isoformat(timespec="seconds")
        index = by_ts.get(stamp)
        if index is None:
            raise RuntimeError(f"gold {event} {side} is not on a tick")
        plan.append((index, event, side))
    return tuple(plan)


def _interpolate(count: int, keyframes: tuple[tuple[int, float], ...]) -> list[float]:
    if keyframes[0][0] != 0 or keyframes[-1][0] != count - 1:
        raise RuntimeError("ratio keyframes must cover the series")
    ratios = [0.0] * count
    pairs = zip(keyframes, keyframes[1:], strict=False)
    for (start, left), (end, right) in pairs:
        span = end - start
        if span <= 0:
            raise RuntimeError("ratio keyframes must advance")
        for step in range(span + 1):
            ratios[start + step] = left + (right - left) * step / span
    return ratios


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
