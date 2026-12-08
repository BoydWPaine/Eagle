"""Entry point: python -m eagle --config config.yaml"""

from __future__ import annotations

import argparse
import logging
import sys

from eagle.config import ConfigError, load_config
from eagle.engine import Engine
from eagle.execution import TqExecutor, resolve_backend
from eagle.market import MarketError, TqMarket, connect
from eagle.storage import Storage, StorageError

logger = logging.getLogger(__name__)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="eagle",
        description="GFEX lithium hydroxide vs lithium carbonate LCE engine.",
    )
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="Path to the YAML config file (default: config.yaml).",
    )
    return parser.parse_args(argv)


def main(
    argv: list[str] | None = None,
    stdin: object | None = None,
    stdout: object | None = None,
) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout
    args = parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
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


if __name__ == "__main__":
    raise SystemExit(main())
