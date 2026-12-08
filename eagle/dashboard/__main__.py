"""Entry point: ``python -m eagle.dashboard --config config.yaml``."""

from __future__ import annotations

import argparse

from eagle.dashboard.app import create_app
from eagle.dashboard.data import load_config


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Eagle LCE real-time dashboard")
    parser.add_argument("--config", required=True, help="Path to config.yaml")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8050)
    args = parser.parse_args(argv)
    config = load_config(args.config)
    app = create_app(config)
    print(
        f"Eagle dashboard  db={config.db_path}  "
        f"poll={config.poll_interval_ms}ms  "
        f"http://{args.host}:{args.port}/"
    )
    app.run(host=args.host, port=args.port, debug=False)


if __name__ == "__main__":
    main()
