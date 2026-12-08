---
name: verify-eagle
description: >-
  Verify Eagle, the GFEX lithium hydroxide vs lithium carbonate LCE-ratio
  arbitrage app. Surfaces are the CLI engine and the web dashboard. Use when
  launching Eagle, checking that sim/backtest or the dashboard actually runs,
  diagnosing a broken checkout, or collecting proof before a PR.
---

# Verify Eagle

Eagle is the GFEX lithium hydroxide vs lithium carbonate LCE-ratio system.
This skill checks two surfaces: the CLI engine (`python -m eagle`) and the web
dashboard (`python -m eagle.dashboard`). Sim and backtest must run with no
TqSdk account and no broker credentials, using `TqSim` / `TqBacktest` or a
fake feed. Live mode is out of scope for this harness.

The harness is the executable script:

```bash
.cursor/skills/verify-eagle/verify.sh
```

Run it from the repository root. Other entry points:

```bash
.cursor/skills/verify-eagle/verify.sh doctor
.cursor/skills/verify-eagle/verify.sh launch
.cursor/skills/verify-eagle/verify.sh drive
.cursor/skills/verify-eagle/verify.sh cleanup
```

Status vocabulary the script prints:

- `PASS` — the check ran and succeeded.
- `FAIL` — the check ran and failed. The script exits non-zero.
- `not present on this ref` — the package, module, or file this step needs is
  not in the checkout. This is not a pass. Do not rewrite it as a skip that
  you then call success, and do not stub the missing tree.

On this scaffold, `eagle/` and `eagle/dashboard/` are expected to be absent.
Say that plainly in the report. Do not create those trees to make the harness
look green.

## Launch

From a clean checkout:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
python -m ruff check .
python -m ruff format --check .
python -m pytest
```

`.cursor/skills/verify-eagle/verify.sh` does that install, lint, and pytest
itself, then starts whatever surfaces exist.

Engine, only when `eagle/__main__.py` is in the tree. An `eagle/` directory
that only contains `eagle/dashboard/` is not the engine.

1. Run `python -m eagle --help` and require exit 0. Save the text under the
   evidence directory.
2. Start sim or backtest with no credentials. Prefer a flag the help text
   actually documents (`--mode sim`, `--mode backtest`, `--sim`, `--backtest`).
   If help mentions sim or backtest but no flag, start `python -m eagle` with
   `EAGLE_MODE=sim` or `EAGLE_MODE=backtest`.
3. Strip `TQ_*` and `TQSDK*` environment variables for that process. Do not
   read `config.yaml` secrets into the command line. Do not construct a live
   `TqApi`, and do not pass `TqAuth`.
4. If help does not mention sim or backtest, do not start the process. That
   is a `FAIL`: refusing to guess prevents a live order. It is not `PASS`.

Ready signal for the engine: the process is still running after about 8
seconds with no `Traceback` in its log, or it exits 0 with no traceback (a
finished backtest). Record the pid.

Dashboard, only when `eagle/dashboard/` or `eagle/dashboard.py` is in the tree:

```bash
python -m eagle.dashboard
```

Ready signal: the process stays up and its log prints an `http://127.0.0.1`
or `http://localhost` URL that returns HTTP 200. Do not treat some other
program already bound to port 8050 as this dashboard.

If `eagle/__main__.py` is missing, print `not present on this ref` for
`python -m eagle --help` and for the engine start. Do not run the help
command in that case. If that file is present and `--help` exits non-zero,
that is a `FAIL`.
If the dashboard path is missing, print `not present on this ref` for the
dashboard start. Do not exit the whole harness solely for that absence when
the checks that do exist have passed.

Teardown belongs to Cleanup and runs after Drive. Launch may leave the
processes up so Drive can hit them.

## Doctor

Read-only. `verify.sh doctor` must not install packages, must not start
processes, and must not write inside the repo.

Check:

- Python is 3.11 or newer.
- `config.yaml` and `.env` are not tracked by git.
- `config.example.yaml` is not gitignored. This checks the ignore rule, so
  it still runs when the file is absent. A tracked ignore of that path is a
  `FAIL` whether or not the file is in the tree.
- When `config.example.yaml` is absent, every step that opens it prints
  `not present on this ref`. When the file is present, parse it with PyYAML
  and report top-level keys only. Never print values. A parse error, or a
  missing interpreter when the file is present, is a `FAIL`.
- Import `tqsdk`, `yaml`, `pydantic` (v2), `dash`, and `plotly`.
- Construct `TqSim(init_balance=1000000)` and a short `TqBacktest` window
  with credential env vars removed. Do not call `TqApi`.
- `import eagle` when `eagle/` exists; otherwise `not present on this ref`.
- `import eagle.dashboard` when the dashboard path exists; otherwise
  `not present on this ref`.

A doctor run before `pip install -e ".[dev]"` fails the import checks. That
failure is real. The full `verify.sh` installs first, then runs doctor.

## Drive

Drive with real commands, not a description of them.

- Engine: the launch process above, plus `python -m pytest` and
  `python -m ruff`.
- Config: `cp config.example.yaml config.yaml` only when the example exists,
  then leave the copy untracked. Do not commit it. If the example is absent,
  say `not present on this ref`.
- Trade history: if `config.yaml` exists, or else if `config.example.yaml`
  exists, read `storage.db_path` with PyYAML and run `sqlite3` on that path
  only. A relative path is resolved from the repository root. If that file
  is not in the checkout, say `not present on this ref` and do not search
  for a different database. If the config file is present but
  `storage.db_path` cannot be read, or the path exists and is not a file,
  or `sqlite3` fails on a file that is there, that is a `FAIL`. If neither
  config file exists, search the checkout for `*.db` and `*.sqlite3`,
  including `data/eagle.sqlite3`, and skip `.git`, `.venv`, and
  `*.egg-info`. No hit is `not present on this ref`. Do not insert rows and
  do not create a database so the step looks done.
- Dashboard: when the ready URL exists, open it with headless Chromium via
  Playwright and save a full-page screenshot:

```bash
python -m playwright install chromium
python - <<'PY'
from playwright.sync_api import sync_playwright
url, dest = "http://127.0.0.1:8050", "/tmp/eagle-verify/latest/dashboard.png"
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.goto(url, wait_until="networkidle")
    page.screenshot(path=dest, full_page=True)
    browser.close()
PY
```

The script uses the URL the dashboard printed, not a hard-coded port, and
installs Playwright only after that URL is ready. If the dashboard is not on
this ref, the screenshot step is `not present on this ref`. Do not write a
placeholder image.

Feature notes for each surface are under `features/`.

## Evidence

Write proof outside the repository. The script uses:

```text
/tmp/eagle-verify/<UTC timestamp>/
/tmp/eagle-verify/latest  -> that directory
```

Override the directory with `EAGLE_VERIFY_DIR`. The script refuses a path
inside the repo. Do not commit this directory, and do not add a gitignore
entry whose only purpose is to hide committed proof. Leave the files in
`/tmp`.

A full run stores `verify.log`, pip logs, `pids`, and, when those steps
actually run, engine and dashboard logs, `eagle-help.txt`, `dashboard.url`,
and `dashboard.png`.

The report you hand back must quote the script output and must list which
steps were `not present on this ref`.

## Cleanup

Stop only pids this harness started (the `pids` file in the evidence
directory). `verify.sh cleanup` reads `/tmp/eagle-verify/latest/pids` and
signals those pids, including the process group created with `setsid`. Never
kill by port, and never kill a pid you did not record.

Keep the evidence directory. Cleanup does not delete `/tmp/eagle-verify`.

```bash
.cursor/skills/verify-eagle/verify.sh cleanup
```
