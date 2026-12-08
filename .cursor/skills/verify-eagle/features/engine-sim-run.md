# Engine sim run

CLI surface. The engine enters at `python -m eagle` and trades the GFEX
lithium hydroxide versus lithium carbonate LCE ratio through TqSdk, without a
broker login when mode is sim or backtest.

## Sub-features

- Local sim account via `TqSim` (opening balance, empty trade log until a session fills it).
- Historical window via `TqBacktest` (start and end as Beijing-time dates).
- Fake feed inside the engine when a hosted TqSdk session is not opened.
- Credential-free process: no `TqAuth`, no `TQ_*` / `TQSDK*` environment, no broker password.

## How to get to it (user POV)

1. Create a Python 3.11 virtualenv and install the project: `python -m pip install -e ".[dev]"`.
2. When `config.example.yaml` is in the repo, copy it to `config.yaml` and set the mode to sim or backtest. Leave `config.yaml` untracked.
3. From the repository root run `python -m eagle`. Use `python -m eagle --help` to see the sim and backtest flags the package actually ships.
4. Leave the process running for a sim session, or let a backtest run finish. Logs and any SQLite history stay under the gitignored `data/` and `logs/` directories.

## Driving it with verify.sh

```bash
.cursor/skills/verify-eagle/verify.sh
```

What the harness does:

- Pytest and the doctor probe construct `TqSim(init_balance=1000000)` and a short `TqBacktest` window in a process with `TQ_*` and `TQSDK*` removed. They do not call `TqApi`.
- If `eagle/__main__.py` is missing, `python -m eagle --help` and the start step print `not present on this ref` and do not pretend the engine ran. `eagle/dashboard/` alone is not that file.
- If `eagle/__main__.py` is present, the harness runs `python -m eagle --help`. Exit 0 is required; a non-zero exit is a failure. It then starts sim or backtest only when help mentions that mode. The child process group is recorded in the evidence `pids` file.
- Ready means the process is still up after about 8 seconds with no traceback, or it exits 0 with no traceback.

## Gotchas

- A skip from `pytest.importorskip("eagle.__main__")` is not a successful engine run. `import eagle` can succeed when only the dashboard package is present. Once `eagle.__main__` imports, `python -m eagle --help` must exit 0 for real.
- Do not start the engine just because the directory exists if `--help` has no sim or backtest wording. The harness fails that case so it cannot open a live session by accident.
- `TqSim(init_balance=0)` is rejected by TqSdk. Backtest start and end must be `date` or `datetime` values, and the end of the window is after the start.
- Opening `TqApi` is not part of this check. The hosted API can require an account and the network even when the account object is `TqSim`.
- An immediate exit 0 is reported as a finished run. Read `engine.log` in the evidence directory and confirm it entered sim or backtest rather than printing usage and quitting.
- Never pass credentials on the command line. The harness strips `TQ_*` and `TQSDK*` for the child only.
