"""Multi-pair checks for the Eagle verify harness.

The shell driver prints nothing on its own. This script prints one
``PASS`` or ``FAIL`` line per check, tab-separated, and exits 1 when any
check failed. Evidence files stay under the directory the harness passes.
"""

from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
import traceback
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import yaml

from eagle.config import ConfigError, load_config
from eagle.engine import OFFLINE_QUOTES, Engine, OfflineFeed
from eagle.execution import PaperExecutor
from eagle.storage import LEGACY_PAIR_NAME, Storage
from eagle.strategy import LONG_LEADING, OPEN, StrategyParams, decide, price_ratio

LITHIUM = "Lithium(GFEX.li2706/GFEX.lc2705)"
SILICON = "Silicon(GFEX.ps2702/GFEX.si2702)"
GOLD = "Gold(SHFE.au2704/SHFE.au2702)"
SILVER = "Silver(SHFE.ag2704/SHFE.ag2702)"
EXAMPLE_ORDER = (LITHIUM, SILICON, GOLD, SILVER)
# Lithium and silicon use the top-level day schedule. Gold and silver add the night window.
DAY_PAIRS = (LITHIUM, SILICON)
NIGHT_PAIRS = (GOLD, SILVER)
GOLD_LEADING_LOTS = 1
GOLD_TRAILING_LOTS = 1
# Pre-pair rows keep this historical name. It is eagle.storage.LEGACY_PAIR_NAME,
# not the example file's current lithium pair name.
LEGACY_NAME = "lithium hydroxide / lithium carbonate"
NIGHT_WINDOW = ("21:00:00", "02:30:00")
SH = ZoneInfo("Asia/Shanghai")
# Friday night, and the same session after it crosses into Saturday.
BEFORE_MIDNIGHT = datetime(2026, 12, 11, 23, 30, tzinfo=SH)
AFTER_MIDNIGHT = datetime(2026, 12, 12, 1, 0, tzinfo=SH)

# Warmup rows the harness stores before the engine starts. The engine rebuilds
# each pair's ratio series from these ticks. The timestamp prefix is not an
# engine clock value, so later counts can ignore the setup and keep only rows
# the engine wrote. Orders and trades are never seeded.
SETUP_TS_PREFIX = "setup:"
ENGINE_TS_SQL = "ts NOT LIKE 'setup:%'"
# Both levels sit under the tightest example open_low (lithium 0.8802).
# The first offline quote is 0.80. Older points are the lower level when the
# short period is the shorter window, so the short average of the completed
# series is above the long average and both averages stay under open_low.
WARMUP_LOW = 0.5
WARMUP_HIGH = 0.75

CREDENTIAL_KEYS = {
    "user",
    "username",
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "account",
    "account_id",
    "broker_id",
}

# Schema at df17f66, the last revision before pair columns. `fees` is the
# column added for exchange fees; it is still the pre-pair trades table.
OLD_SCHEMA = """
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
CREATE TABLE trades (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    event TEXT NOT NULL CHECK (event IN ('open', 'close')),
    side TEXT NOT NULL CHECK (side IN ('long_hydroxide', 'short_hydroxide')),
    lots INTEGER NOT NULL,
    hydroxide_price REAL NOT NULL,
    carbonate_price REAL NOT NULL,
    lce REAL NOT NULL,
    pnl REAL,
    fees REAL NOT NULL DEFAULT 0
);
"""

FAILED = False


def emit(ok: bool, message: str) -> None:
    global FAILED
    text = " ".join(str(message).split())
    if not ok:
        FAILED = True
    status = "PASS" if ok else "FAIL"
    print(f"{status}\t{text}", flush=True)


def refuse_inside_repo(path: Path, repo: Path) -> None:
    resolved = path.resolve()
    root = repo.resolve()
    if resolved == root or root in resolved.parents:
        raise SystemExit(f"refusing to write inside the repo: {resolved}")


def blank_credentials(node: object) -> None:
    if isinstance(node, dict):
        for key in list(node):
            if str(key).lower() in CREDENTIAL_KEYS:
                node[key] = "blank"
            else:
                blank_credentials(node[key])
    elif isinstance(node, list):
        for item in node:
            blank_credentials(item)


def windows_of(pair: object) -> list[tuple[str, str]]:
    sessions = pair.sessions.sessions
    return [(window.start.isoformat(), window.end.isoformat()) for window in sessions]


def load_example_yaml(path: Path) -> dict[str, object]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ConfigError("config.example.yaml root is not a mapping")
    return loaded


def write_config(data: dict[str, object], dest: Path, repo: Path) -> None:
    refuse_inside_repo(dest, repo)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    text = dest.read_text(encoding="utf-8")
    if "YOUR_TQ" in text or "YOUR_BROKER" in text:
        dest.unlink(missing_ok=True)
        raise ConfigError("refusing to keep a temp config that still has example credential text")


def cmd_config(args: argparse.Namespace) -> None:
    example = Path(args.example)
    evidence = Path(args.evidence)
    repo = Path(args.repo)
    try:
        loaded = load_config(example)
    except ConfigError as exc:
        emit(False, f"config.example.yaml did not load: {exc}")
        return
    names = [pair.name for pair in loaded.contract_pairs]
    gold = next((pair for pair in loaded.contract_pairs if pair.name == GOLD), None)
    lots_ok = (
        gold is not None
        and gold.leading_leg.lots == GOLD_LEADING_LOTS
        and gold.trailing_leg.lots == GOLD_TRAILING_LOTS
    )
    order_ok = names == list(EXAMPLE_ORDER) and lots_ok
    if order_ok:
        emit(
            True,
            "config.example.yaml contract_pairs in order: "
            + "; ".join(EXAMPLE_ORDER)
            + f"; gold lots {GOLD_LEADING_LOTS} leading and {GOLD_TRAILING_LOTS} trailing",
        )
    else:
        emit(
            False,
            "config.example.yaml contract_pairs loaded as "
            f"{names}; gold lots "
            f"{getattr(getattr(gold, 'leading_leg', None), 'lots', None)}/"
            f"{getattr(getattr(gold, 'trailing_leg', None), 'lots', None)}",
        )
    try:
        base = load_example_yaml(example)
    except (OSError, yaml.YAMLError, ConfigError) as exc:
        emit(False, f"could not read config.example.yaml for rejection configs: {exc}")
        return
    blank_credentials(base)
    out_dir = evidence / "pair-configs"
    cases = (
        ("duplicate-name", _duplicate_name, "duplicate contract pair name"),
        ("open-band", _open_band, "open_high must be greater than open_low"),
        ("lots", _non_positive_lots, "lots must be >= 1"),
        ("missing", _missing_pairs, "missing contract_pairs"),
    )
    for stem, mutate, needle in cases:
        data = deepcopy(base)
        try:
            mutate(data)
            dest = out_dir / f"{stem}.yaml"
            write_config(data, dest, repo)
        except (ConfigError, KeyError, IndexError, TypeError) as exc:
            emit(False, f"{stem} temp config was not written: {exc}")
            continue
        _expect_reject(dest, needle, stem)


def _duplicate_name(data: dict[str, object]) -> None:
    pairs = data["contract_pairs"]
    if not isinstance(pairs, list) or not pairs or not isinstance(pairs[0], dict):
        raise ConfigError("contract_pairs has no first pair to duplicate")
    clone = deepcopy(pairs[0])
    leading = clone.get("leading_leg")
    trailing = clone.get("trailing_leg")
    if isinstance(leading, dict):
        leading["symbol"] = "SHFE.au9999"
    if isinstance(trailing, dict):
        trailing["symbol"] = "SHFE.au9998"
    pairs.append(clone)


def _open_band(data: dict[str, object]) -> None:
    pairs = data["contract_pairs"]
    if not isinstance(pairs, list) or not isinstance(pairs[0], dict):
        raise ConfigError("contract_pairs has no first pair")
    ratio = pairs[0].get("price_ratio")
    if not isinstance(ratio, dict) or "open_low" not in ratio:
        raise ConfigError("first pair has no price_ratio.open_low")
    ratio["open_high"] = ratio["open_low"]


def _non_positive_lots(data: dict[str, object]) -> None:
    pairs = data["contract_pairs"]
    if not isinstance(pairs, list) or not isinstance(pairs[0], dict):
        raise ConfigError("contract_pairs has no first pair")
    leading = pairs[0].get("leading_leg")
    if not isinstance(leading, dict):
        raise ConfigError("first pair has no leading_leg")
    leading["lots"] = 0


def _missing_pairs(data: dict[str, object]) -> None:
    data.pop("contract_pairs", None)


def _expect_reject(path: Path, needle: str, label: str) -> None:
    try:
        load_config(path)
    except ConfigError as exc:
        text = str(exc)
        if needle in text:
            emit(True, f"{label} rejected by load_config: {text}")
        else:
            emit(False, f"{label} rejected with a different error: {text}")
    else:
        emit(False, f"{label} was accepted by load_config")


def _upcoming_ratio() -> tuple[object, float]:
    """Ratio of the first offline quote, as the engine will append it."""
    leading, trailing = OFFLINE_QUOTES[0]
    ratio = price_ratio(leading, trailing)
    return ratio, float(ratio)


def warmup_history(period_short: int, period_long: int) -> list[float]:
    """Stored ratios that let the next offline quote open long_leading.

    The engine keeps max(period_short, period_long) points and appends the
    current poll. This is one point short of that window, oldest first.
    """
    window = max(period_short, period_long)
    seeded = window - 1
    if seeded < 1:
        raise RuntimeError("moving-average window must leave at least one stored tick")
    if period_short <= period_long:
        recent = min(max(period_short - 1, 0), seeded)
        older = seeded - recent
        return [WARMUP_LOW] * older + [WARMUP_HIGH] * recent
    recent = min(max(period_long - 1, 0), seeded)
    older = seeded - recent
    # The short window is the longer one, so the older points are the higher
    # ones. That puts the short average above the long average.
    return [WARMUP_HIGH] * older + [WARMUP_LOW] * recent


def _completed_series(stored: list[float], upcoming: float, window: int) -> list[float]:
    series = [*stored, upcoming]
    extra = len(series) - window
    if extra > 0:
        del series[:extra]
    return series


def _assert_long_open(
    pairs: tuple[object, ...],
    stored: list[float],
    period_short: int,
    period_long: int,
    upcoming: object,
    upcoming_float: float,
) -> None:
    window = max(period_short, period_long)
    series = _completed_series(stored, upcoming_float, window)
    for pair in pairs:
        band = pair.price_ratio
        decision = decide(
            "flat",
            upcoming,
            StrategyParams(band.open_low, band.open_high, band.close_target, band.close_tolerance),
            series,
            period_short=period_short,
            period_long=period_long,
        )
        if decision.action != OPEN or decision.side != LONG_LEADING:
            raise RuntimeError(
                f"warmup history would not open {pair.name} ({decision.action}, {decision.side})"
            )


def _warmup_summary(
    pairs: tuple[object, ...],
    ratios: list[float],
    period_short: int,
    period_long: int,
    upcoming_float: float,
) -> str:
    low_count = sum(1 for item in ratios if item == WARMUP_LOW)
    high_count = sum(1 for item in ratios if item == WARMUP_HIGH)
    if ratios and ratios[0] == WARMUP_LOW:
        shape = f"{low_count} older at {WARMUP_LOW} then {high_count} recent at {WARMUP_HIGH}"
    else:
        shape = f"{high_count} older at {WARMUP_HIGH} then {low_count} recent at {WARMUP_LOW}"
    return (
        f"{len(ratios)} setup ticks per pair for {len(pairs)} pairs; "
        f"ts prefix {SETUP_TS_PREFIX}; periods {period_short}/{period_long}; "
        f"{shape}; first offline ratio {upcoming_float} completes the window"
    )


def seed_warmup(storage: Storage, loaded: object) -> str:
    """Insert setup ticks only. The engine decides the open from this history.

    Rows use the ``setup:`` timestamp prefix. No orders and no trades are written.
    """
    pairs = tuple(loaded.contract_pairs)
    period_short = int(loaded.period_short)
    period_long = int(loaded.period_long)
    ratios = warmup_history(period_short, period_long)
    upcoming, upcoming_float = _upcoming_ratio()
    _assert_long_open(pairs, ratios, period_short, period_long, upcoming, upcoming_float)
    for pair in pairs:
        for index, ratio in enumerate(ratios):
            storage.insert_tick(
                ts=f"{SETUP_TS_PREFIX}{index:04d}",
                pair=pair.name,
                leading_symbol=pair.leading_leg.symbol,
                trailing_symbol=pair.trailing_leg.symbol,
                leading_price=float(ratio) * 100000.0,
                trailing_price=100000.0,
                ratio=float(ratio),
            )
    storage.commit()
    window = max(period_short, period_long)
    for pair in pairs:
        stored = storage.pair_ratios(pair.name, window)
        _assert_long_open(
            (pair,),
            stored,
            period_short,
            period_long,
            upcoming,
            upcoming_float,
        )
    return _warmup_summary(pairs, ratios, period_short, period_long, upcoming_float)


def cmd_seed_warmup(args: argparse.Namespace) -> None:
    config_path = Path(args.config)
    db_path = Path(args.db)
    repo = Path(args.repo)
    refuse_inside_repo(db_path, repo)
    try:
        loaded = load_config(config_path)
    except ConfigError as exc:
        raise SystemExit(f"warmup seed config did not load: {exc}") from exc
    if db_path.exists():
        db_path.unlink()
    for suffix in ("-wal", "-shm"):
        extra = Path(str(db_path) + suffix)
        if extra.exists():
            extra.unlink()
    storage = Storage(db_path)
    try:
        summary = seed_warmup(storage, loaded)
        storage.conn.execute("PRAGMA wal_checkpoint(FULL)")
        storage.commit()
    finally:
        storage.close()
    print(summary)


def cmd_pair_rows(args: argparse.Namespace) -> None:
    config_path = Path(args.config)
    db_path = Path(args.db)
    try:
        loaded = load_config(config_path)
    except ConfigError as exc:
        emit(False, f"pair tags: sim config did not load: {exc}")
        emit(False, f"gold order lots: sim config did not load: {exc}")
        return
    names = [pair.name for pair in loaded.contract_pairs]
    if names != list(EXAMPLE_ORDER):
        emit(False, f"pair tags: sim config pairs are {names}")
        emit(False, f"gold order lots: sim config pairs are {names}")
        return
    by_name = {pair.name: pair for pair in loaded.contract_pairs}
    if not db_path.is_file():
        emit(False, f"pair tags: database missing at {db_path}")
        emit(False, f"gold order lots: database missing at {db_path}")
        return
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        problems = _pair_tag_problems(conn, by_name)
        if problems:
            emit(False, "pair tags: " + "; ".join(problems))
        else:
            counts = _pair_counts(conn)
            emit(
                True,
                "pair tags on engine ticks, trades, and orders (setup warmup ticks excluded): "
                + ", ".join(f"{table} {counts[table]}" for table in ("ticks", "trades", "orders")),
            )
        lot_problems = _gold_lot_problems(conn, by_name[GOLD])
        if lot_problems:
            emit(False, "gold order lots: " + "; ".join(lot_problems))
        else:
            emit(
                True,
                f"gold orders are {GOLD_LEADING_LOTS} leading lot and "
                f"{GOLD_TRAILING_LOTS} trailing lots on {GOLD}",
            )
    finally:
        conn.close()


def _table_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {str(row[0]) for row in rows}


def _pair_counts(conn: sqlite3.Connection) -> dict[str, str]:
    found: dict[str, str] = {}
    for table in ("ticks", "trades", "orders"):
        parts = []
        for name in EXAMPLE_ORDER:
            count = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE pair = ? AND {ENGINE_TS_SQL}",
                (name,),
            ).fetchone()
            parts.append(f"{name}={int(count[0])}")
        found[table] = " ".join(parts)
    return found


def _pair_tag_problems(conn: sqlite3.Connection, by_name: dict[str, object]) -> list[str]:
    tables = _table_names(conn)
    problems: list[str] = []
    for table in ("ticks", "trades", "orders"):
        if table not in tables:
            problems.append(f"{table} table is missing")
    if problems:
        return problems
    symbol_pair = {
        (pair.leading_leg.symbol, pair.trailing_leg.symbol): pair.name for pair in by_name.values()
    }
    order_pair = {}
    for pair in by_name.values():
        order_pair[(pair.leading_leg.symbol, "leading")] = pair.name
        order_pair[(pair.trailing_leg.symbol, "trailing")] = pair.name
    for row in conn.execute(
        f"SELECT pair, leading_symbol, trailing_symbol FROM ticks WHERE {ENGINE_TS_SQL}"
    ):
        pair = row["pair"]
        key = (row["leading_symbol"], row["trailing_symbol"])
        expected = symbol_pair.get(key)
        if pair is None or str(pair).strip() == "":
            problems.append(f"tick {key} has no pair")
        elif expected is None:
            problems.append(f"tick symbols {key} are not a configured pair (pair={pair})")
        elif pair != expected:
            problems.append(f"tick symbols {key} tagged {pair}, expected {expected}")
    for row in conn.execute(f"SELECT pair, leg, symbol FROM orders WHERE {ENGINE_TS_SQL}"):
        pair = row["pair"]
        key = (row["symbol"], row["leg"])
        expected = order_pair.get(key)
        if pair is None or str(pair).strip() == "":
            problems.append(f"order {key} has no pair")
        elif expected is None:
            problems.append(f"order {key} is not a configured leg (pair={pair})")
        elif pair != expected:
            problems.append(f"order {key} tagged {pair}, expected {expected}")
    seen: set[str] = set()
    for row in conn.execute(
        f"SELECT pair, leading_lots, trailing_lots FROM trades WHERE {ENGINE_TS_SQL}"
    ):
        pair = row["pair"]
        if pair is None or str(pair).strip() == "":
            problems.append("a trade has no pair")
            continue
        owner = by_name.get(str(pair))
        if owner is None:
            problems.append(f"trade pair {pair} is not a configured pair")
            continue
        seen.add(str(pair))
        leading_lots = int(row["leading_lots"])
        trailing_lots = int(row["trailing_lots"])
        if leading_lots != owner.leading_leg.lots or trailing_lots != owner.trailing_leg.lots:
            problems.append(
                f"trade tagged {pair} has lots {leading_lots}/{trailing_lots}, "
                f"expected {owner.leading_leg.lots}/{owner.trailing_leg.lots}"
            )
    for table in ("ticks", "orders"):
        present = {
            str(row["pair"])
            for row in conn.execute(f"SELECT DISTINCT pair FROM {table} WHERE {ENGINE_TS_SQL}")
        }
        missing = [name for name in EXAMPLE_ORDER if name not in present]
        if missing:
            problems.append(f"{table} missing pair {missing}")
    missing_trades = [name for name in EXAMPLE_ORDER if name not in seen]
    if missing_trades:
        problems.append(f"trades missing pair {missing_trades}")
    return problems


def _gold_lot_problems(conn: sqlite3.Connection, gold: object) -> list[str]:
    if "orders" not in _table_names(conn):
        return ["orders table is missing"]
    rows = conn.execute(
        f"SELECT leg, volume, symbol FROM orders WHERE pair = ? AND {ENGINE_TS_SQL}",
        (gold.name,),
    ).fetchall()
    if not rows:
        return [f"no orders tagged {gold.name}"]
    expected = {
        "leading": (gold.leading_leg.symbol, GOLD_LEADING_LOTS),
        "trailing": (gold.trailing_leg.symbol, GOLD_TRAILING_LOTS),
    }
    seen: set[str] = set()
    problems: list[str] = []
    for row in rows:
        leg = str(row["leg"])
        if leg not in expected:
            problems.append(f"unexpected gold leg {leg}")
            continue
        symbol, volume = expected[leg]
        seen.add(leg)
        if row["symbol"] != symbol or int(row["volume"]) != volume:
            problems.append(
                f"{leg} order is {row['symbol']} volume {row['volume']}, "
                f"expected {symbol} volume {volume}"
            )
    for leg in ("leading", "trailing"):
        if leg not in seen:
            problems.append(f"no {leg} order for {gold.name}")
    return problems


def cmd_sessions(args: argparse.Namespace) -> None:
    evidence = Path(args.evidence)
    repo = Path(args.repo)
    try:
        loaded = load_config(args.example)
    except ConfigError as exc:
        emit(False, f"night session before midnight: config did not load: {exc}")
        emit(False, f"night session after midnight: config did not load: {exc}")
        return
    names = [pair.name for pair in loaded.contract_pairs]
    if names != list(EXAMPLE_ORDER):
        emit(False, f"night session: config pairs are {names}")
        emit(False, f"night session: config pairs are {names}")
        return
    by_name = {pair.name: pair for pair in loaded.contract_pairs}
    if any(not by_name[name].sessions.enforce for name in EXAMPLE_ORDER):
        emit(False, "night session: a pair has enforcement off")
        emit(False, "night session: a pair has enforcement off")
        return
    night = f"{NIGHT_WINDOW[0]}-{NIGHT_WINDOW[1]}"
    for name in NIGHT_PAIRS:
        if NIGHT_WINDOW not in windows_of(by_name[name]):
            found = windows_of(by_name[name])
            emit(False, f"{name} sessions are {found}, missing {night}")
            emit(False, f"{name} sessions are {found}, missing {night}")
            return
    for name in DAY_PAIRS:
        if NIGHT_WINDOW in windows_of(by_name[name]):
            emit(False, f"{name} schedule includes the night window, so it would not hold")
            emit(False, f"{name} schedule includes the night window, so it would not hold")
            return
    _run_night(loaded, BEFORE_MIDNIGHT, evidence / "night-before.sqlite3", repo, "before midnight")
    _run_night(loaded, AFTER_MIDNIGHT, evidence / "night-after.sqlite3", repo, "after midnight")


def _run_night(loaded: object, moment: datetime, db_path: Path, repo: Path, label: str) -> None:
    refuse_inside_repo(db_path, repo)
    if db_path.exists():
        db_path.unlink()
    for suffix in ("-wal", "-shm"):
        extra = Path(str(db_path) + suffix)
        if extra.exists():
            extra.unlink()

    def refuse_sleep(seconds: float, pinned: datetime = moment) -> None:
        raise RuntimeError(
            f"engine slept {seconds}s; no pair was open at {pinned.isoformat(timespec='minutes')}"
        )

    storage = Storage(db_path)
    try:
        seed_warmup(storage, loaded)
        engine = Engine(
            storage=storage,
            market=OfflineFeed(loaded.contract_pairs, 0.0),
            executor=PaperExecutor(),
            pairs=loaded.contract_pairs,
            order_type=loaded.order_type,
            clock=lambda pinned=moment: pinned,
            sleeper=refuse_sleep,
            ignore_sessions=False,
        )
        engine.run(max_polls=1)
        storage.conn.execute("PRAGMA wal_checkpoint(FULL)")
    except Exception as exc:
        emit(False, f"night session {label} ({moment.isoformat(timespec='minutes')}): {exc}")
        return
    finally:
        storage.close()
    problems = _night_rows(db_path)
    stamp = moment.strftime("%Y-%m-%d %H:%M Beijing")
    if problems:
        emit(False, f"night session {label} {stamp}: " + "; ".join(problems))
    else:
        emit(
            True,
            f"night session {label} {stamp}: {GOLD} and {SILVER} traded inside "
            f"{NIGHT_WINDOW[0]}-{NIGHT_WINDOW[1]}; {LITHIUM} and {SILICON} held with no "
            "engine rows (setup warmup ticks excluded)",
        )


def _night_rows(db_path: Path) -> list[str]:
    conn = sqlite3.connect(db_path)
    try:
        problems: list[str] = []
        for table in ("ticks", "trades", "orders"):
            rows = conn.execute(f"SELECT pair FROM {table} WHERE {ENGINE_TS_SQL}").fetchall()
            pairs = [row[0] for row in rows]
            for name in NIGHT_PAIRS:
                if name not in pairs:
                    problems.append(f"{table} has no {name} row")
            wrong = sorted({str(pair) for pair in pairs if pair not in NIGHT_PAIRS})
            if wrong:
                problems.append(f"{table} also has {wrong}")
        return problems
    finally:
        conn.close()


def cmd_migration(args: argparse.Namespace) -> None:
    evidence = Path(args.evidence)
    repo = Path(args.repo)
    db_path = evidence / "legacy.sqlite3"
    refuse_inside_repo(db_path, repo)
    if LEGACY_PAIR_NAME != LEGACY_NAME:
        emit(False, f"legacy pair constant is {LEGACY_PAIR_NAME}, expected {LEGACY_NAME}")
        emit(False, "legacy migration idempotent check did not run")
        return
    try:
        _seed_legacy(db_path)
        first = Storage(db_path)
        try:
            first.conn.execute("PRAGMA wal_checkpoint(FULL)")
            tagged = _legacy_problems(first.conn)
            snapshot = _dump(first.conn)
        finally:
            first.close()
    except Exception as exc:
        emit(False, f"legacy migration failed: {exc}")
        emit(False, "legacy migration idempotent check did not run")
        return
    if tagged:
        emit(False, "legacy migration: " + "; ".join(tagged))
    else:
        emit(
            True,
            f"legacy migration tagged ticks, orders, and trades {LEGACY_NAME} "
            "and kept the pre-pair prices, lots, and fees",
        )
    try:
        second = Storage(db_path)
        try:
            second.conn.execute("PRAGMA wal_checkpoint(FULL)")
            again = _dump(second.conn)
        finally:
            second.close()
    except Exception as exc:
        emit(False, f"legacy migration second open failed: {exc}")
        return
    if again != snapshot:
        emit(False, "legacy migration second open changed row counts or contents")
    else:
        counts = ", ".join(f"{name}={len(rows)}" for name, _cols, rows in snapshot)
        emit(True, f"legacy migration second open left the same rows ({counts})")


def _seed_legacy(path: Path) -> None:
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    try:
        conn.executescript(OLD_SCHEMA)
        conn.execute(
            """
            INSERT INTO ticks (
                ts, hydroxide_symbol, carbonate_symbol, hydroxide_price, carbonate_price, lce
            ) VALUES (
                '2026-12-08T02:00:00+00:00', 'KQ.m@GFEX.li', 'KQ.m@GFEX.lc', 80000, 100000, 0.8
            )
            """
        )
        conn.execute(
            """
            INSERT INTO orders (
                id, ts, leg, symbol, direction, offset, volume, price, status
            ) VALUES (7, '2026-12-08T02:00:00+00:00', 'hydroxide', 'GFEX.li2706',
                      'BUY', 'OPEN', 2, 80000, 'filled')
            """
        )
        conn.execute(
            """
            INSERT INTO orders (
                id, ts, leg, symbol, direction, offset, volume, price, status
            ) VALUES (8, '2026-12-08T02:00:00+00:00', 'carbonate', 'GFEX.lc2609',
                      'SELL', 'OPEN', 2, 100000, 'filled')
            """
        )
        conn.execute(
            """
            INSERT INTO fills (id, order_id, ts, symbol, price, volume)
            VALUES (3, 7, '2026-12-08T02:00:00+00:00', 'GFEX.li2706', 80000, 2)
            """
        )
        conn.execute(
            """
            INSERT INTO trades (
                id, ts, event, side, lots, hydroxide_price, carbonate_price, lce, pnl, fees
            ) VALUES (4, '2026-12-08T02:00:00+00:00', 'open', 'long_hydroxide', 2,
                      80000, 100000, 0.8, NULL, 12.5)
            """
        )
        conn.execute(
            """
            INSERT INTO trades (
                id, ts, event, side, lots, hydroxide_price, carbonate_price, lce, pnl, fees
            ) VALUES (5, '2026-12-08T06:00:00+00:00', 'close', 'short_hydroxide', 2,
                      90000, 100000, 0.9, 19900, 4)
            """
        )
        conn.commit()
    finally:
        conn.close()


def _legacy_problems(conn: sqlite3.Connection) -> list[str]:
    problems: list[str] = []
    ticks = conn.execute("SELECT * FROM ticks").fetchall()
    if len(ticks) != 1 or ticks[0]["pair"] != LEGACY_NAME:
        problems.append(f"ticks pair tags are {[row['pair'] for row in ticks]}")
    elif ticks[0]["leading_symbol"] != "KQ.m@GFEX.li" or ticks[0]["ratio"] != 0.8:
        problems.append("tick prices were not kept")
    orders = conn.execute("SELECT id, pair, leg, symbol, volume FROM orders ORDER BY id").fetchall()
    if [row["pair"] for row in orders] != [LEGACY_NAME, LEGACY_NAME]:
        problems.append(f"order pair tags are {[row['pair'] for row in orders]}")
    if [row["leg"] for row in orders] != ["leading", "trailing"]:
        problems.append(f"order legs are {[row['leg'] for row in orders]}")
    if [row["volume"] for row in orders] != [2, 2]:
        problems.append("order volumes were not kept")
    trades = conn.execute(
        "SELECT id, pair, side, leading_lots, trailing_lots, fees, pnl FROM trades ORDER BY id"
    ).fetchall()
    if [row["pair"] for row in trades] != [LEGACY_NAME, LEGACY_NAME]:
        problems.append(f"trade pair tags are {[row['pair'] for row in trades]}")
    if [row["side"] for row in trades] != ["long_leading", "short_leading"]:
        problems.append(f"trade sides are {[row['side'] for row in trades]}")
    if any(row["leading_lots"] != 2 or row["trailing_lots"] != 2 for row in trades):
        problems.append("trade lots were not copied from the pre-pair lots column")
    if [row["fees"] for row in trades] != [12.5, 4]:
        problems.append(f"trade fees are {[row['fees'] for row in trades]}")
    fills = conn.execute("SELECT id, order_id, price, volume FROM fills").fetchall()
    if len(fills) != 1 or fills[0]["order_id"] != 7 or fills[0]["price"] != 80000:
        problems.append("fills row was not kept")
    return problems


Dump = tuple[tuple[str, tuple[str, ...], tuple[tuple[object, ...], ...]], ...]


def _dump(conn: sqlite3.Connection) -> Dump:
    found = []
    for table in ("ticks", "orders", "fills", "trades"):
        columns = tuple(row[1] for row in conn.execute(f"PRAGMA table_info({table})"))
        rows = tuple(
            tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
        )
        found.append((table, columns, rows))
    return tuple(found)


def cmd_dashboard(args: argparse.Namespace) -> None:
    from playwright.sync_api import sync_playwright

    evidence = Path(args.evidence)
    repo = Path(args.repo)
    log_path = Path(args.log)
    if not log_path.is_file():
        emit(False, f"dashboard tabs: log missing at {log_path}")
        emit(False, "dashboard trades and position: log missing")
        emit(False, "dashboard CSV: log missing")
        return
    try:
        config_path, db_path = _dashboard_paths(log_path.read_text(encoding="utf-8"), repo)
        from eagle.dashboard.data import load_config as load_dashboard_config

        dashboard = load_dashboard_config(config_path)
    except (OSError, ValueError, ConfigError, TypeError) as exc:
        emit(False, f"dashboard tabs: {exc}")
        emit(False, f"dashboard trades and position: {exc}")
        emit(False, f"dashboard CSV: {exc}")
        return
    if dashboard.db_path != db_path:
        emit(
            False,
            f"dashboard log db {db_path} does not match the config db {dashboard.db_path}",
        )
        emit(False, "dashboard trades and position did not run")
        emit(False, "dashboard CSV did not run")
        return
    names = [pair.name for pair in dashboard.pairs]
    tabs_done = False
    filter_done = False
    csv_done = False
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(accept_downloads=True)
            page = context.new_page()
            page.goto(args.url, wait_until="domcontentloaded", timeout=30000)
            page.locator(".tab").first.wait_for(timeout=15000)
            tabs = page.locator(".tab")
            labels = [tabs.nth(index).inner_text().strip() for index in range(tabs.count())]
            if labels == names and names:
                emit(True, "dashboard tabs in config order: " + "; ".join(names))
            else:
                emit(False, f"dashboard tabs are {labels}, config order is {names}")
            tabs_done = True
            filter_problems: list[str] = []
            csv_problems: list[str] = []
            quoted = quote(db_path.resolve().as_posix(), safe="/:")
            conn = sqlite3.connect(f"file:{quoted}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            try:
                for pair in dashboard.pairs:
                    _click_tab(page, pair.name)
                    panel = page.locator(".tab-content:visible")
                    panel.get_by_text(pair.leading_leg.symbol).first.wait_for(timeout=10000)
                    text = panel.first.inner_text()
                    filter_problems.extend(
                        _panel_problems(panel.first, text, pair, dashboard.pairs, conn)
                    )
                    csv_problems.extend(
                        _csv_problems(
                            page, panel.first, pair, dashboard.pairs, conn, evidence, repo
                        )
                    )
            finally:
                conn.close()
            if filter_problems:
                html_path = evidence / "dashboard-pairs.html"
                refuse_inside_repo(html_path, repo)
                html_path.write_text(page.content(), encoding="utf-8")
                emit(False, "dashboard trades and position: " + "; ".join(filter_problems))
            else:
                emit(True, "dashboard trades and position are filtered to the selected pair")
            filter_done = True
            if csv_problems:
                emit(False, "dashboard CSV: " + "; ".join(csv_problems))
            else:
                emit(True, "dashboard CSV export is scoped to the selected pair")
            csv_done = True
            browser.close()
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        if not tabs_done:
            emit(False, f"dashboard tabs: {detail}")
        if not filter_done:
            emit(False, f"dashboard trades and position: {detail}")
        if not csv_done:
            emit(False, f"dashboard CSV: {detail}")


def _dashboard_paths(log_text: str, repo: Path) -> tuple[Path, Path]:
    config_path: Path | None = None
    db_path: Path | None = None
    marker = "using bundled demo config "
    for line in log_text.splitlines():
        if marker in line:
            config_path = Path(line.split(marker, 1)[1].strip())
        if " db=" in line:
            tail = line.split(" db=", 1)[1]
            db_path = Path(tail.split()[0].strip())
    if config_path is None:
        default = repo / "config.yaml"
        if default.is_file():
            config_path = default
    if config_path is None or not config_path.is_file():
        raise ValueError("dashboard log did not name a config file")
    if db_path is None or not db_path.is_file():
        raise ValueError(f"dashboard log db is missing ({db_path})")
    return config_path, db_path


def _panel_problems(
    panel: object,
    text: str,
    pair: object,
    pairs: tuple[object, ...],
    conn: sqlite3.Connection,
) -> list[str]:
    problems: list[str] = []
    others = [item for item in pairs if item.name != pair.name]
    for other in others:
        if other.name in text:
            problems.append(f"{pair.name} panel contains {other.name}")
        if other.leading_leg.symbol in text:
            problems.append(f"{pair.name} panel contains {other.leading_leg.symbol}")
    if pair.leading_leg.symbol not in text:
        problems.append(f"{pair.name} panel does not show {pair.leading_leg.symbol}")
    phrase = _position_phrase(conn, pair.name)
    if phrase not in text:
        problems.append(f"{pair.name} position text missing {phrase}")
    for other in others:
        other_phrase = _position_phrase(conn, other.name)
        if other_phrase != phrase and other_phrase in text:
            problems.append(f"{pair.name} panel shows {other_phrase}")
    rows = _table_records(panel)
    db_ids = _trade_ids(conn, pair.name)
    if not db_ids:
        problems.append(f"{pair.name} has no trades in the dashboard database")
    table_pairs = {row.get("pair", "") for row in rows}
    table_ids = [row.get("id", "") for row in rows if row.get("id", "") != ""]
    if table_pairs != {pair.name}:
        problems.append(f"{pair.name} table pairs are {sorted(table_pairs)}")
    if table_ids != db_ids:
        problems.append(f"{pair.name} table ids {table_ids} != database ids {db_ids}")
    return problems


def _position_phrase(conn: sqlite3.Connection, pair: str) -> str:
    row = conn.execute(
        """
        SELECT side, leading_lots, trailing_lots
        FROM trades
        WHERE pair = ?
          AND event = 'open'
          AND id > IFNULL(
                (SELECT MAX(id) FROM trades WHERE pair = ? AND event = 'close'),
                0
              )
        ORDER BY id DESC
        LIMIT 1
        """,
        (pair, pair),
    ).fetchone()
    if row is None:
        return "Position flat"
    return (
        f"Position {row['side']} · leading {int(row['leading_lots'])} lots · "
        f"trailing {int(row['trailing_lots'])} lots"
    )


def _trade_ids(conn: sqlite3.Connection, pair: str) -> list[str]:
    rows = conn.execute(
        "SELECT id FROM trades WHERE pair = ? ORDER BY ts ASC, id ASC",
        (pair,),
    ).fetchall()
    return [str(row["id"]) for row in rows]


def _click_tab(page: object, name: str) -> None:
    tabs = page.locator(".tab")
    for index in range(tabs.count()):
        tab = tabs.nth(index)
        if tab.inner_text().strip() == name:
            tab.click()
            return
    raise RuntimeError(f"no dashboard tab named {name}")


def _table_records(panel: object) -> list[dict[str, str]]:
    ids = [cell.inner_text().strip() for cell in panel.locator("td[data-dash-column='id']").all()]
    pairs = [
        cell.inner_text().strip() for cell in panel.locator("td[data-dash-column='pair']").all()
    ]
    if len(ids) != len(pairs):
        return [{"id": "", "pair": f"id/pair cell count {len(ids)}/{len(pairs)}"}]
    return [{"id": trade_id, "pair": pair} for trade_id, pair in zip(ids, pairs, strict=True)]


def _csv_problems(
    page: object,
    panel: object,
    pair: object,
    pairs: tuple[object, ...],
    conn: sqlite3.Connection,
    evidence: Path,
    repo: Path,
) -> list[str]:
    dest = evidence / f"dashboard-{_slug(pair.name)}.csv"
    refuse_inside_repo(dest, repo)
    try:
        with page.expect_download(timeout=15000) as download_info:
            panel.get_by_role("button", name="Export CSV").click()
        download_info.value.save_as(str(dest))
    except Exception as exc:
        return [f"{pair.name} export failed: {exc}"]
    try:
        text = dest.read_text(encoding="utf-8")
    except OSError as exc:
        return [f"{pair.name} export was not saved: {exc}"]
    problems: list[str] = []
    for other in pairs:
        if other.name != pair.name and other.name in text:
            problems.append(f"{pair.name} CSV contains {other.name}")
    reader = csv.DictReader(text.splitlines())
    fields = reader.fieldnames
    if fields is None or "pair" not in fields or "id" not in fields:
        return problems + [f"{pair.name} CSV columns are {reader.fieldnames}"]
    ids: list[str] = []
    for row in reader:
        if row.get("pair") != pair.name:
            problems.append(f"{pair.name} CSV row pair is {row.get('pair')}")
        ids.append(str(row.get("id")))
    db_ids = _trade_ids(conn, pair.name)
    if ids != db_ids:
        problems.append(f"{pair.name} CSV ids {ids} != database ids {db_ids}")
    return problems


def _slug(name: str) -> str:
    return "".join(char if char.isalnum() else "-" for char in name).strip("-")


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--evidence", required=True)
    common.add_argument("--repo", required=True)
    parser = argparse.ArgumentParser(description="Eagle multi-pair verify checks")
    sub = parser.add_subparsers(dest="cmd", required=True)

    config = sub.add_parser("config", parents=[common])
    config.add_argument("--example", required=True)
    config.set_defaults(func=cmd_config)

    rows = sub.add_parser("pair-rows", parents=[common])
    rows.add_argument("--config", required=True)
    rows.add_argument("--db", required=True)
    rows.set_defaults(func=cmd_pair_rows)

    sessions = sub.add_parser("sessions", parents=[common])
    sessions.add_argument("--example", required=True)
    sessions.set_defaults(func=cmd_sessions)

    migration = sub.add_parser("migration", parents=[common])
    migration.set_defaults(func=cmd_migration)

    seed = sub.add_parser("seed-warmup")
    seed.add_argument("--config", required=True)
    seed.add_argument("--db", required=True)
    seed.add_argument("--repo", required=True)
    seed.set_defaults(func=cmd_seed_warmup)

    dashboard = sub.add_parser("dashboard", parents=[common])
    dashboard.add_argument("--url", required=True)
    dashboard.add_argument("--log", required=True)
    dashboard.set_defaults(func=cmd_dashboard)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        args.func(args)
    except SystemExit:
        raise
    except Exception as exc:
        traceback.print_exc()
        emit(False, f"{args.cmd} crashed: {type(exc).__name__}: {exc}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
