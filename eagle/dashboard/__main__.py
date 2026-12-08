"""Entry point: ``python -m eagle.dashboard`` or ``--config config.yaml``."""

from __future__ import annotations

import argparse
from pathlib import Path

from eagle.dashboard.app import create_app
from eagle.dashboard.data import load_config

FIXTURE_CONFIG = Path(__file__).resolve().parent / "fixtures" / "example.config.yaml"


def resolve_config(explicit: str | None) -> Path:
    """Pick the YAML file for this process.

    ``--config`` must name a real file. With no flag, ``./config.yaml`` wins
    when it exists; otherwise the bundled demo config is used so the page can
    render before the engine template is present.
    """
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise SystemExit(f"config file not found: {path}")
        return path.resolve()
    default = Path("config.yaml")
    if default.is_file():
        return default.resolve()
    if FIXTURE_CONFIG.is_file():
        print(f"config.yaml not found; using bundled demo config {FIXTURE_CONFIG}", flush=True)
        return FIXTURE_CONFIG
    raise SystemExit("config.yaml not found and no bundled demo config is available")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Eagle LCE real-time dashboard")
    parser.add_argument(
        "--config",
        default=None,
        help="Path to config.yaml (default: ./config.yaml, else the bundled demo)",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8050)
    args = parser.parse_args(argv)
    config = load_config(resolve_config(args.config))
    app = create_app(config)
    print(
        f"Eagle dashboard  db={config.db_path}  "
        f"poll={config.poll_interval_ms}ms  "
        f"http://{args.host}:{args.port}/",
        flush=True,
    )
    app.run(host=args.host, port=args.port, debug=False)


if __name__ == "__main__":
    main()
