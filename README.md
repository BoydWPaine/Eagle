# Eagle

Eagle is a Python 3.11 trading system for the Guangzhou Futures Exchange (GFEX) lithium hydroxide versus lithium carbonate spread, quoted on a lithium-carbonate-equivalent (LCE) basis. It uses [TqSdk](https://doc.shinnytech.com/tqsdk/latest/) for market data and orders, a small web dashboard for the live view, and a SQLite file for trade history.

Sim and backtest runs do not need a TqSdk account. Live trading does.

## Setup

Use Python 3.11 and a virtual environment:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

`pip install -e ".[dev]"` installs the runtime libraries (`dash`, `plotly`, `pandas`, `pyyaml`, `tqsdk`, `pydantic` v2) and the dev tools (`ruff`, `pytest`). The same lists are in `requirements.txt` and `requirements-dev.txt`.

## Configuration

The engine reads `config.yaml` in the repository root. Create it from the tracked example (the backend lane adds that file; do not invent a second template or commit secrets in its place):

```bash
cp config.example.yaml config.yaml
```

Never commit `config.yaml`, `.env`, database files, or broker credentials. `config.example.yaml` stays in git. `config.yaml`, `*.db`, `data/`, `logs/`, and `.env` are gitignored.

## Sim and live mode

| Mode | Credentials |
| --- | --- |
| Sim and backtest | None. The engine uses `TqSim` and `TqBacktest`, or a local fake feed. Importing and constructing those TqSdk classes does not need an account. |
| Live | A TqSdk account and broker credentials, in `config.yaml` or `.env`. |

Do not put live passwords in the example file. The scaffold checks construct `TqSim` and `TqBacktest` only. They do not open a `TqApi` session.

## Running

Start the engine from the repository root:

```bash
python -m eagle
python -m eagle --help
```

With no credentials configured, the engine stays in sim or backtest. Live mode is selected from `config.yaml` and needs the credentials above.

Start the dashboard once `eagle.dashboard` is in the tree:

```bash
python -m eagle.dashboard
```

Open the URL the process prints (Dash's usual default is `http://127.0.0.1:8050`). The dashboard and the engine share `config.yaml` and the SQLite trade history.

`eagle/` and `eagle/dashboard/` are not part of this scaffold. Until those land, `python -m eagle` cannot start. The verification harness reports that as **not present on this ref** instead of treating it as a pass.

## Lint and tests

These are the same commands CI runs:

```bash
python -m ruff check .
python -m ruff format --check .
python -m pytest
```

`python -m ruff format .` rewrites formatting. Pytest runs the smoke tests under `tests/smoke/`: declared libraries import, `TqSim` / `TqBacktest` construct without credentials, and (only after `import eagle` works) `python -m eagle --help` exits 0 and `eagle.dashboard` imports. Those last two tests skip with the reason `eagle package is not present on this ref` until the package exists. A skip is not a pass of engine or dashboard behavior.

## Verification

The repo skill `.cursor/skills/verify-eagle/SKILL.md` is the checklist for the CLI engine and the web dashboard. Run the harness from the repository root:

```bash
.cursor/skills/verify-eagle/verify.sh
```

Evidence is written under `/tmp/eagle-verify/` and is not committed.

## Documentation

- [Backend](docs/backend.md) — engine, config, sim versus live, SQLite history
- [Dashboard](docs/dashboard.md) — web UI

Those pages are written with the backend and dashboard trees.
