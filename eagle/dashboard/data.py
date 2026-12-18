"""Read-only loading for the Eagle dashboard.

The Dash layout does not live here. Callers pass a path to config.yaml.
Relative ``storage.db_path`` values resolve against the config file's directory.

Config keys this module reads itself:

* ``storage.db_path``
* ``dashboard.poll_interval_seconds``
* ``period_short`` (optional, default 13)
* ``period_long`` (optional, default 34)

Pair names, legs, price-ratio thresholds, and sessions come from
``eagle.config.load_contract_pairs``. This module does not read ``lce``,
``contracts``, top-level ``lots``, or top-level ``fees``.
"""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import yaml

from eagle.config import ContractPair, load_contract_pairs
from eagle.dashboard.time import beijing_date, format_beijing
from eagle.sessions import SessionsConfig, is_open
from eagle.strategy import DEFAULT_PERIOD_LONG, DEFAULT_PERIOD_SHORT

TICK_COLUMNS = (
    "ts",
    "pair",
    "leading_symbol",
    "trailing_symbol",
    "leading_price",
    "trailing_price",
    "ratio",
)

TRADE_COLUMNS = (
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
)

TRADE_SIDES = ("long_leading", "short_leading")
TRADE_EVENTS = ("open", "close")

# Verbatim per-pair statements from the dashboard data contract.
_TICKS_SQL = """
SELECT ts, pair, leading_symbol, trailing_symbol, leading_price, trailing_price, ratio
FROM ticks
WHERE pair = :pair
ORDER BY ts ASC
"""

_TRADES_SQL = """
SELECT id, ts, pair, event, side, leading_lots, trailing_lots,
       leading_price, trailing_price, ratio, pnl, fees
FROM trades
WHERE pair = :pair
ORDER BY ts ASC, id ASC
"""

_POSITION_SQL = """
SELECT id, ts, pair, side, leading_lots, trailing_lots,
       leading_price, trailing_price, ratio, fees
FROM trades
WHERE pair = :pair
  AND event = 'open'
  AND id > IFNULL(
        (SELECT MAX(id) FROM trades WHERE pair = :pair AND event = 'close'),
        0
      )
ORDER BY id DESC
LIMIT 1
"""


@dataclass(frozen=True)
class DashboardConfig:
    """Settings the dashboard needs from a config file."""

    db_path: Path
    poll_interval_ms: int
    pairs: tuple[ContractPair, ...]
    period_short: int = DEFAULT_PERIOD_SHORT
    period_long: int = DEFAULT_PERIOD_LONG


@dataclass(frozen=True)
class OpenPosition:
    """The unmatched open for one pair, or absent when that pair is flat."""

    ts: str
    pair: str
    side: str
    leading_lots: int
    trailing_lots: int
    leading_price: float
    trailing_price: float
    ratio: float
    fees: float


def load_config(path: str | Path) -> DashboardConfig:
    """Load dashboard settings from a YAML file.

    Pairs come from ``load_contract_pairs`` in file order. Storage and the
    poll interval are read here. Thresholds are each pair's ``price_ratio``.
    """
    config_path = Path(path)
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise TypeError(f"{config_path} must contain a YAML mapping")

    try:
        storage = raw["storage"]
        dashboard = raw["dashboard"]
        db_value = storage["db_path"]
        poll_raw = dashboard["poll_interval_seconds"]
    except (KeyError, TypeError) as exc:
        raise ValueError(
            "config is missing a dashboard key; expected storage.db_path "
            "and dashboard.poll_interval_seconds"
        ) from exc

    try:
        poll_seconds = float(poll_raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("dashboard.poll_interval_seconds must be a positive number") from exc
    if isinstance(poll_raw, bool) or not math.isfinite(poll_seconds) or poll_seconds <= 0:
        raise ValueError("dashboard.poll_interval_seconds must be a positive number")

    period_short = _positive_period(
        raw.get("period_short", DEFAULT_PERIOD_SHORT),
        "period_short",
    )
    period_long = _positive_period(
        raw.get("period_long", DEFAULT_PERIOD_LONG),
        "period_long",
    )
    pairs = load_contract_pairs(config_path)
    db_path = Path(str(db_value))
    if not db_path.is_absolute():
        db_path = (config_path.resolve().parent / db_path).resolve()

    return DashboardConfig(
        db_path=db_path,
        poll_interval_ms=round(poll_seconds * 1000),
        pairs=pairs,
        period_short=period_short,
        period_long=period_long,
    )


def session_state(sessions: SessionsConfig, now: datetime) -> str:
    """``open`` or ``closed`` for this pair's schedule at ``now``.

    ``now`` is a timezone-aware instant. The host zone is not used.
    When enforcement is off, the clock state is still reported and the
    label says so.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    state = "open" if is_open(now, sessions) else "closed"
    if not sessions.enforce:
        return f"{state}, enforcement off"
    return state


def status_lines(
    pair: ContractPair,
    ticks: pd.DataFrame,
    position: OpenPosition | None,
    now: datetime,
) -> list[str]:
    """Current status for one pair: last quote, position, and session."""
    if ticks.empty:
        leading = f"Leading {pair.leading_leg.symbol} last —"
        trailing = f"Trailing {pair.trailing_leg.symbol} last —"
        ratio = "Price ratio —"
    else:
        last = ticks.iloc[-1]
        leading = f"Leading {last['leading_symbol']} last {_price(last['leading_price'])}"
        trailing = f"Trailing {last['trailing_symbol']} last {_price(last['trailing_price'])}"
        ratio = f"Price ratio {_fixed(last['ratio'], 6)}"
    if position is None:
        held = "Position flat"
    else:
        held = (
            f"Position {position.side} · "
            f"leading {position.leading_lots} lots · "
            f"trailing {position.trailing_lots} lots"
        )
    clock = session_state(pair.sessions, now)
    return [leading, trailing, ratio, held, f"Session {clock}"]


def connect_readonly(db_path: str | Path) -> sqlite3.Connection:
    """Open SQLite in read-only mode (``file:...?mode=ro``)."""
    path = Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(path)
    uri = "file:" + quote(path.resolve().as_posix(), safe="/:") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.create_function("beijing_date", 1, _sql_beijing_date)
    return conn


def load_ticks(db_path: str | Path, pair: str) -> pd.DataFrame:
    """Return one pair's ticks, oldest first. A missing table is empty."""
    return _load(db_path, "ticks", _TICKS_SQL, {"pair": pair}, TICK_COLUMNS)


def load_trades(
    db_path: str | Path,
    pair: str,
    *,
    start: str | None = None,
    end: str | None = None,
    side: str | None = None,
    event: str | None = None,
) -> pd.DataFrame:
    """Return one pair's trades, oldest first.

    ``pair`` is always bound. ``start`` and ``end`` accept a calendar date
    (``YYYY-MM-DD``) or a full ISO-8601 timestamp. A date is an inclusive
    Beijing (Asia/Shanghai) calendar day of ``ts``. Either bound may be
    omitted. A full timestamp compares the stored ``ts`` string. ``side``
    is ``long_leading`` or ``short_leading``. ``event`` is ``open`` or
    ``close``. ``None`` leaves that filter off.
    """
    if side is not None and side not in TRADE_SIDES:
        raise ValueError(f"side must be one of {TRADE_SIDES}")
    if event is not None and event not in TRADE_EVENTS:
        raise ValueError(f"event must be one of {TRADE_EVENTS}")

    clauses: list[str] = []
    params: dict[str, object] = {"pair": pair}
    if start:
        clauses.append("beijing_date(ts) >= :start" if _is_date(start) else "ts >= :start")
        params["start"] = start
    if end:
        clauses.append("beijing_date(ts) <= :end" if _is_date(end) else "ts <= :end")
        params["end"] = end
    if side:
        clauses.append("side = :side")
        params["side"] = side
    if event:
        clauses.append("event = :event")
        params["event"] = event

    sql = _TRADES_SQL
    if clauses:
        sql = sql.replace("\nORDER BY", "\n  AND " + "\n  AND ".join(clauses) + "\nORDER BY", 1)
    return _load(db_path, "trades", sql, params, TRADE_COLUMNS)


def load_position(db_path: str | Path, pair: str) -> OpenPosition | None:
    """Current position for one pair.

    No positions table. The row is the open trade after the latest close.
    No row means flat. A corrupt log does not raise.
    """
    conn = connect_readonly(db_path)
    try:
        if not _table_exists(conn, "trades"):
            return None
        row = conn.execute(_POSITION_SQL, {"pair": pair}).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return OpenPosition(
        ts=str(row[1]),
        pair=str(row[2]),
        side=str(row[3]),
        leading_lots=int(row[4]),
        trailing_lots=int(row[5]),
        leading_price=float(row[6]),
        trailing_price=float(row[7]),
        ratio=float(row[8]),
        fees=float(row[9]),
    )


def trades_to_records(trades: pd.DataFrame) -> list[dict[str, object]]:
    """Table rows for the filtered trades.

    ``ts`` is Beijing time (``YYYY-MM-DD HH:MM:SS Beijing (UTC+8)``).
    ``ratio`` has six decimal places. ``fees`` and ``pnl`` have two.
    ``pnl`` is the stored net value; an open row stays ``None``.
    """
    frame = present_trades(trades)
    return json.loads(frame.to_json(orient="records"))


def trades_to_csv(trades: pd.DataFrame) -> str:
    """CSV of the filtered table, in the same form the table shows.

    Open ``pnl`` is an empty field. Other columns match ``present_trades``.
    """
    frame = present_trades(trades)
    return frame.to_csv(index=False, na_rep="")


def present_trades(trades: pd.DataFrame) -> pd.DataFrame:
    """Display copy of ``trades``.

    Date filtering uses the Beijing calendar day of the stored UTC ``ts``
    and runs before this copy. The table and the CSV export both show this
    copy. ``pnl`` is formatted from the stored number and is not recomputed
    from prices or fees.
    """
    frame = trades.reindex(columns=list(TRADE_COLUMNS)).copy()
    if frame.empty:
        return frame
    frame["ts"] = [format_beijing(value) for value in frame["ts"]]
    frame["ratio"] = [_fixed(value, 6) for value in frame["ratio"]]
    frame["fees"] = [_fixed(value, 2) for value in frame["fees"]]
    frame["pnl"] = [_present_pnl(value) for value in frame["pnl"]]
    return frame


def _positive_period(value: object, name: str) -> int:
    """Match ``eagle.strategy``: an integer greater than or equal to 1."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1")
    return value


def _price(value: object) -> str:
    return f"{float(value):,.2f}"


def _fixed(value: object, places: int) -> str:
    return f"{float(value):.{places}f}"


def _present_pnl(value: object) -> str | None:
    if value is None or pd.isna(value):
        return None
    return _fixed(value, 2)


def _is_date(value: str) -> bool:
    return len(value) == 10 and value[4] == "-" and value[7] == "-"


def _sql_beijing_date(value: object) -> str | None:
    """SQLite ``beijing_date(ts)``: Asia/Shanghai ``YYYY-MM-DD``, or NULL."""
    if value is None:
        return None
    try:
        return beijing_date(value)
    except (TypeError, ValueError):
        return None


def _load(
    db_path: str | Path,
    table: str,
    sql: str,
    params: dict[str, object],
    columns: tuple[str, ...],
) -> pd.DataFrame:
    conn = connect_readonly(db_path)
    try:
        if not _table_exists(conn, table):
            return pd.DataFrame(columns=list(columns))
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()
    if not rows:
        return pd.DataFrame(columns=list(columns))
    return pd.DataFrame.from_records(rows, columns=list(columns))


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone()
    return row is not None
