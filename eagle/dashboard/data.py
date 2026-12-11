"""Read-only loading for the Eagle dashboard.

The Dash layout does not live here. Callers pass a path to config.yaml.
Relative ``storage.db_path`` values resolve against the config file's directory.

Config keys this module reads:

* ``storage.db_path``
* ``lce.open_low`` (default 0.85)
* ``lce.close_target`` (default 0.90)
* ``lce.open_high`` (default 0.95)
* ``dashboard.poll_interval_seconds``
"""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import yaml

from eagle.dashboard.time import beijing_date, format_beijing

TICK_COLUMNS = (
    "ts",
    "hydroxide_symbol",
    "carbonate_symbol",
    "hydroxide_price",
    "carbonate_price",
    "lce",
)

TRADE_COLUMNS = (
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
)

TRADE_SIDES = ("long_hydroxide", "short_hydroxide")
TRADE_EVENTS = ("open", "close")

# Used when config.yaml omits the lce threshold keys.
DEFAULT_OPEN_LOW = 0.85
DEFAULT_CLOSE_TARGET = 0.90
DEFAULT_OPEN_HIGH = 0.95

_TABLES = {"ticks": TICK_COLUMNS, "trades": TRADE_COLUMNS}


@dataclass(frozen=True)
class DashboardConfig:
    """Settings the dashboard needs from config.yaml."""

    db_path: Path
    open_low: float
    close_target: float
    open_high: float
    poll_interval_ms: int


def load_config(path: str | Path) -> DashboardConfig:
    """Load dashboard settings from a YAML file."""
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

    lce = raw.get("lce") or {}
    if not isinstance(lce, dict):
        raise TypeError("lce must be a mapping")

    try:
        open_low = _threshold(lce, "open_low", DEFAULT_OPEN_LOW)
        close_target = _threshold(lce, "close_target", DEFAULT_CLOSE_TARGET)
        open_high = _threshold(lce, "open_high", DEFAULT_OPEN_HIGH)
        poll_seconds = float(poll_raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("lce thresholds and poll interval must be numbers") from exc

    if not (math.isfinite(open_low) and math.isfinite(close_target) and math.isfinite(open_high)):
        raise ValueError("lce thresholds must be finite numbers")
    if not open_low < close_target < open_high:
        raise ValueError("lce thresholds must satisfy open_low < close_target < open_high")
    if not math.isfinite(poll_seconds) or poll_seconds <= 0:
        raise ValueError("dashboard.poll_interval_seconds must be a positive number")

    db_path = Path(str(db_value))
    if not db_path.is_absolute():
        db_path = (config_path.resolve().parent / db_path).resolve()

    return DashboardConfig(
        db_path=db_path,
        open_low=open_low,
        close_target=close_target,
        open_high=open_high,
        poll_interval_ms=round(poll_seconds * 1000),
    )


def _threshold(lce: dict[str, object], key: str, default: float) -> float:
    if key not in lce:
        return default
    return float(lce[key])


def connect_readonly(db_path: str | Path) -> sqlite3.Connection:
    """Open SQLite in read-only mode (``file:...?mode=ro``)."""
    path = Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(path)
    uri = "file:" + quote(path.resolve().as_posix(), safe="/:") + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.create_function("beijing_date", 1, _sql_beijing_date)
    return conn


def load_ticks(db_path: str | Path) -> pd.DataFrame:
    """Return ticks ordered by timestamp. Missing table yields an empty frame."""
    return _load(db_path, "ticks", "ORDER BY ts")


def load_trades(
    db_path: str | Path,
    *,
    start: str | None = None,
    end: str | None = None,
    side: str | None = None,
    event: str | None = None,
) -> pd.DataFrame:
    """Return trades, optionally filtered.

    ``start`` and ``end`` accept a calendar date (``YYYY-MM-DD``) or a full
    ISO-8601 timestamp. A date is an inclusive Beijing (Asia/Shanghai)
    calendar day of ``ts``, the same day ``format_beijing`` shows. Either
    bound may be omitted. A full timestamp compares the stored ``ts``
    string. ``side`` is ``long_hydroxide`` or ``short_hydroxide``.
    ``event`` is ``open`` or ``close``. ``None`` leaves that filter off.
    """
    if side is not None and side not in TRADE_SIDES:
        raise ValueError(f"side must be one of {TRADE_SIDES}")
    if event is not None and event not in TRADE_EVENTS:
        raise ValueError(f"event must be one of {TRADE_EVENTS}")

    clauses: list[str] = []
    params: list[object] = []
    # Calendar dates are inclusive Beijing days. Full timestamps compare stored text.
    if start:
        clauses.append("beijing_date(ts) >= ?" if _is_date(start) else "ts >= ?")
        params.append(start)
    if end:
        clauses.append("beijing_date(ts) <= ?" if _is_date(end) else "ts <= ?")
        params.append(end)
    if side:
        clauses.append("side = ?")
        params.append(side)
    if event:
        clauses.append("event = ?")
        params.append(event)

    suffix = "ORDER BY ts, id"
    if clauses:
        suffix = "WHERE " + " AND ".join(clauses) + " " + suffix
    return _load(db_path, "trades", suffix, params)


def trades_to_records(trades: pd.DataFrame) -> list[dict[str, object]]:
    """Table rows for the filtered trades.

    ``ts`` is Beijing time (``YYYY-MM-DD HH:MM:SS Beijing (UTC+8)``).
    ``lce`` has six decimal places. ``fees`` and ``pnl`` have two.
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
    frame["lce"] = [_fixed(value, 6) for value in frame["lce"]]
    frame["fees"] = [_fixed(value, 2) for value in frame["fees"]]
    frame["pnl"] = [_present_pnl(value) for value in frame["pnl"]]
    return frame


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
    suffix: str,
    params: list[object] | None = None,
) -> pd.DataFrame:
    columns = _TABLES[table]
    conn = connect_readonly(db_path)
    try:
        if not _table_exists(conn, table):
            return pd.DataFrame(columns=list(columns))
        sql = f"SELECT {', '.join(columns)} FROM {table} {suffix}"
        query_params = params or []
        if query_params:
            frame = pd.read_sql_query(sql, conn, params=query_params)
        else:
            frame = pd.read_sql_query(sql, conn)
    finally:
        conn.close()
    if frame.empty:
        return pd.DataFrame(columns=list(columns))
    return frame


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone()
    return row is not None
