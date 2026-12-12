"""Entry point: python -m eagle --config config.yaml"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from eagle.config import Config, ConfigError, load_config, offline_config
from eagle.engine import Engine, run_offline_session
from eagle.execution import TqExecutor, resolve_backend
from eagle.market import MarketError, TqMarket, connect
from eagle.storage import Storage, StorageError

logger = logging.getLogger(__name__)
RUN_MODES = ("sim", "backtest", "live")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="eagle",
        description=(
            "GFEX lithium hydroxide vs lithium carbonate LCE engine. "
            "sim and backtest run offline with no TqAuth; live can send broker orders."
        ),
    )
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="Path to the YAML config file (default: config.yaml).",
    )
    parser.add_argument(
        "--mode",
        choices=RUN_MODES,
        default=None,
        help=(
            "sim polls an offline feed with no TqAuth; "
            "backtest replays one window and exits; "
            "live sends broker orders only after confirmation. "
            "Overrides EAGLE_MODE and the config mode."
        ),
    )
    parser.add_argument(
        "--ignore-sessions",
        action="store_true",
        help=(
            "Sim and backtest only: poll and trade outside GFEX sessions. "
            "Refused when mode is live."
        ),
    )
    return parser.parse_args(argv)


def session_override_refused(mode: str, enforce: bool, ignore_sessions: bool) -> bool:
    """Live mode cannot turn GFEX session enforcement off."""
    return mode == "live" and (ignore_sessions or not enforce)


def requested_mode(cli_mode: str | None) -> str | None:
    if cli_mode in RUN_MODES:
        return cli_mode
    env_mode = os.environ.get("EAGLE_MODE", "").strip().lower()
    if env_mode in RUN_MODES:
        return env_mode
    return None


def main(
    argv: list[str] | None = None,
    stdin: object | None = None,
    stdout: object | None = None,
) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.FileHandler("eagle.log", mode="a", encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout
    args = parse_args(argv)
    mode = requested_mode(args.mode)
    config_path = Path(args.config)
    if mode in {"sim", "backtest"} and not config_path.is_file():
        config = offline_config()
        out_stream.write(
            f"offline {mode}: config file not found, using built-in defaults, no TqAuth\n"
        )
        try:
            run_offline_session(config, mode, ignore_sessions=args.ignore_sessions)
        except KeyboardInterrupt:
            out_stream.write("stopped\n")
        return 0
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    effective = mode if mode in RUN_MODES else config.mode
    if session_override_refused(effective, config.sessions.enforce, args.ignore_sessions):
        print(
            "error: refusing to disable GFEX session enforcement in live mode",
            file=sys.stderr,
        )
        return 1
    if mode in {"sim", "backtest"}:
        out_stream.write(f"offline {mode}: no TqAuth\n")
        try:
            run_offline_session(config, mode, ignore_sessions=args.ignore_sessions)
        except KeyboardInterrupt:
            out_stream.write("stopped\n")
        return 0
    if mode == "live":
        config = _with_mode(config, "live")
    backend = resolve_backend(config, in_stream, out_stream)
    try:
        api = connect(config, backend)
    except MarketError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception:
        logger.exception("failed to connect to TqSdk")
        print("failed to connect to TqSdk", file=sys.stderr)
        return 1
    storage: Storage | None = None
    try:
        storage = Storage(config.db_path)
        market = TqMarket(
            api,
            config.hydroxide_symbol,
            config.carbonate_symbol,
            config.poll_interval_seconds,
        )
        engine = Engine(
            storage=storage,
            market=market,
            executor=TqExecutor(api),
            params=config.strategy_params(),
            lots=config.lots,
            order_type=config.order_type,
            sessions=config.sessions,
            enforce_sessions=config.sessions.enforce and not args.ignore_sessions,
        )
        logger.info(
            "started backend=%s hydroxide=%s carbonate=%s order_type=%s",
            backend,
            config.hydroxide_symbol,
            config.carbonate_symbol,
            config.order_type,
        )
        engine.run()
    except KeyboardInterrupt:
        out_stream.write("stopped\n")
        return 0
    except (StorageError, MarketError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if storage is not None:
            storage.close()
        close = getattr(api, "close", None)
        if callable(close):
            close()
    return 0


def _with_mode(config: Config, mode: str) -> Config:
    return Config(
        tqsdk=config.tqsdk,
        broker=config.broker,
        mode=mode,
        live_trading_confirmed=config.live_trading_confirmed,
        hydroxide_symbol=config.hydroxide_symbol,
        carbonate_symbol=config.carbonate_symbol,
        poll_interval_seconds=config.poll_interval_seconds,
        lots=config.lots,
        open_low=config.open_low,
        open_high=config.open_high,
        close_target=config.close_target,
        close_tolerance=config.close_tolerance,
        order_type=config.order_type,
        db_path=config.db_path,
        sessions=config.sessions,
    )


if __name__ == "__main__":
    raise SystemExit(main())
