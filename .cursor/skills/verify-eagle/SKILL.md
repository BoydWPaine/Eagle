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
fake feed. The harness does not open a live TqSdk connection. It does start
`python -m eagle --mode live --ignore-sessions` with a temp config and
requires that process to exit nonzero with the refusal text before connect.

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
- `SKIP` — the session-idle check could not be made deterministic. This is
  only for a clock that is inside a GFEX session, or within 90 seconds of
  the next open, when `SessionsConfig` has no `weekdays` or `sessions` field
  to force a closed instant. A skip is not a pass and does not fail the
  script. The line says why. The summary counts it on the `skipped:` line.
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
2. When `config.example.yaml` exists, write a sim config in the evidence
   directory (not in the repo, and not as `config.yaml`). Load the example
   with PyYAML and write the edited file in one step, so credential values
   are never copied. Set `mode` to `sim` and `live_trading_confirmed` to
   false. Set every credential field (`user`, `username`, `password`,
   `passwd`, `secret`, `token`, `api_key`, `apikey`, `account`,
   `account_id`, `broker_id`) to the non-secret token `blank`. This engine's
   loader rejects an empty credential string, so the keys stay and the
   example's values do not. Point `storage.db_path` at
   `<evidence>/eagle.sqlite3`.
3. Start that file with the flags `eagle/__main__.py` reads. `--config` is
   the YAML path (default `config.yaml`). `--mode` overrides `EAGLE_MODE`
   and the file. `--mode sim` is the offline feed; a config whose `mode` is
   `sim`, without `--mode`, connects through `TqSim` instead.
   `--ignore-sessions` lets sim and backtest poll outside GFEX sessions.
   The command is
   `python -m eagle --config <evidence>/sim.config.yaml --mode sim --ignore-sessions`.
   Require `--config` and `--ignore-sessions` in the help text before
   passing them. Strip `TQ_*` and `TQSDK*`
   for that process. Do not put secrets on the command line, and do not pass
   `TqAuth`.
4. If the example is absent, start sim or backtest with no config file. Prefer
   a flag the help text documents (`--mode sim`, `--mode backtest`, `--sim`,
   `--backtest`). If help mentions sim or backtest but no flag, start
   `python -m eagle` with `EAGLE_MODE=sim` or `EAGLE_MODE=backtest`.
5. If help does not mention sim or backtest, do not start the process. That
   is a `FAIL`: refusing to guess prevents a live order. It is not `PASS`.

Ready signal for the engine: the process is still running with no `Traceback`
in its log, or it exits 0 with no traceback (a finished backtest). With no
temp config, that wait is about 8 seconds. With a temp config, keep the
process until engine `ticks` and `trades` both have rows (`setup:` warmup
ticks do not count), or until
`min(90, max(12, ceil(poll_interval_seconds) * 2 + 20))` seconds. The offline
feed sleeps `market.poll_interval_seconds` before the first quote. This start
passes `--ignore-sessions`, so the wait still reaches ticks and trades when
the wall clock is outside a GFEX session. Record the
pid. Drive stops that pid before it counts rows.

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
- Trade history runs only when both `eagle/__main__.py` and
  `config.example.yaml` are in the tree. The harness uses the sim it just
  started (`--mode sim --ignore-sessions`) and `<evidence>/eagle.sqlite3`
  from the temp config. It stops that
  engine pid, then opens the file with Python's `sqlite3` (the stdlib, not
  the `sqlite3` binary) and counts rows in `ticks` and `trades`. Rows whose
  `ts` starts with `setup:` are warmup history and are not counted. The line
  reports both engine counts. `PASS` only when both are greater than zero. A
  missing file, a missing table, or a zero engine count is a `FAIL`, including
  the poll interval and the moving-average open rule. Before that sim starts,
  the harness stores one tick short of `max(period_short, period_long)` per
  pair in the evidence database. Those rows use the `setup:` timestamp prefix,
  the pair's own symbols, and ratios the engine will reload. The first offline
  quote is 0.80. It completes the window. A flat pair opens `long_leading`
  only when the ratio, MA(short), and MA(long) are all below `open_low` and
  MA(short) is above MA(long). It opens `short_leading` only when the ratio
  and both averages are above `open_high` and MA(short) is below MA(long).
  The offline quotes stay at or below 0.90, so these opens are the long side.
  The seeded shape is older 0.5 then recent 0.75,
  which confirms that open for every example pair. The harness does not insert
  orders or trades, does not change thresholds or the periods, and does not
  read `config.example.yaml`'s original `storage.db_path` or any other
  database in the checkout (including `data/eagle.sqlite3` and dashboard
  fixtures). If either required file is absent, the step prints
  `not present on this ref`.
- Session gating runs when `eagle/__main__.py`, `eagle/sessions.py`, and
  `config.example.yaml` are in the tree. It writes a second temp config,
  `<evidence>/session-idle.config.yaml`, with credential fields set to
  `blank`, `mode: sim`, `live_trading_confirmed: false`, `sessions.enforce:
  true`, and `storage.db_path` at `<evidence>/session-idle.sqlite3`. The
  top-level schedule comes from the example and matches `SessionsConfig()`
  defaults: Beijing (`Asia/Shanghai`) weekdays `mon`–`fri`, windows
  `09:00:00`–`10:15:00`, `10:30:00`–`11:30:00`, and `13:30:00`–`15:00:00`.
  The report's `defaults_match` is `yes`. A pair may carry its own block.
  Gold and silver add `21:00:00`–`02:30:00`. The idle config watches every pair.
  The engine clock is `datetime.now(UTC)` with no env override. `is_open` and
  `next_open` decide the instant.
  - Idle: `python -m eagle --config <evidence>/session-idle.config.yaml --mode sim`
    with enforcement on and without `--ignore-sessions`. The process must log
    `idle outside GFEX session` and leave `ticks` and `trades` at 0. The
    harness waits at most 15 seconds, then signals that pid. When the instant
    is already outside and the next open is at least 90 seconds away, the
    config keeps the real windows. When any pair is inside a session, or a
    next open is closer than 90 seconds, the harness sets `sessions.weekdays`
    on the top-level block and on each pair block (`sessions.sessions` is the
    fallback if `weekdays` is not a field) so every pair is closed, and the
    report names that hook. If neither field exists, the idle check prints
    `SKIP` and does not start the engine. That is not a pass.
  - Live refusal: `python -m eagle --config <evidence>/session-idle.config.yaml --mode live --ignore-sessions`
    must exit 1 with `error: refusing to disable GFEX session enforcement in live mode`
    on stderr. The log must not contain `Using TqSim`, `Live trading confirmed`,
    or `failed to connect`. A 15-second timeout bounds the process. `TQ_*` and
    `TQSDK*` are stripped for both children.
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

Multi-pair checks run when `eagle/__main__.py`, `eagle/config.py`,
`eagle/storage.py`, `eagle/engine.py`, `eagle/sessions.py`, and
`config.example.yaml` are all present. Each one is its own line. A missing
file prints `not present on this ref` for each of those lines.

- `load_config` on `config.example.yaml` returns the four `contract_pairs`
  in file order: Lithium, Silicon, Gold, Silver. Gold is 1 leading lot and
  1 trailing lot.
- Four temp configs under the evidence directory are rejected by that same
  loader: a duplicate pair name, `open_high` equal to `open_low`, leading
  `lots: 0`, and a file with no `contract_pairs` key. Credential fields in
  those files are `blank`.
- The sim database from the trade-history run has engine-written `ticks`,
  `trades`, and `orders` rows for every pair. A row's `pair` matches the pair
  that owns its symbols (and, for a trade, that pair's lot sizes). No engine
  row has a blank pair or some other name. `setup:` warmup ticks are not
  counted as those rows.
- Gold orders are 1 lot on the leading leg and 1 lot on the trailing leg.
- Per-pair sessions use the example windows. Gold and silver include
  `21:00:00`–`02:30:00`. Lithium and silicon use the day windows only. The
  engine's `clock` argument pins the instant, so the result does not depend
  on the wall clock. Friday 23:30 Beijing and Saturday 01:00 Beijing are
  both inside that night window. The harness seeds the same warmup ticks,
  then runs one poll. Gold and silver write engine ticks, trades, and
  orders. Lithium and silicon write none. `setup:` rows are excluded from
  that count. There is no clock env var. `--ignore-sessions` is not passed.
- A pre-pair SQLite file (the schema from before `pair` columns, including
  the `fees` column) is opened with `Storage`, which is what the engine
  opens on startup and where the migration runs. Rows are tagged
  `lithium hydroxide / lithium carbonate`. Opening that file again leaves
  the same row counts and the same contents.
- When the dashboard URL is up, headless Chromium reads one tab per pair in
  config order, checks that the visible tab's trades and position belong to
  that pair, and downloads that tab's CSV. The CSV contains only that pair.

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
and `dashboard.png`. When the sim config step runs, the directory also keeps
`sim.config.yaml` (credential fields set to `blank`, example secrets not
copied), `sim.poll`, `warmup-seed.txt`, `engine.pid`, `engine.log`, and
`eagle.sqlite3` plus any sqlite wal or shm files the engine left. The
database may contain `setup:` warmup ticks the harness stored before start.
Those are not engine output. When the session-gating steps run,
the directory also keeps `session-idle.config.yaml`, `session-idle.meta`,
`session-idle.log`, `session-idle.pid`, `session-idle.sqlite3` (plus wal or
shm if the engine created them), and `session-live.log`. When the multi-pair
steps run, the directory also keeps `pair-configs/` (the four rejected temp
configs), `night-before.sqlite3`, `night-after.sqlite3`, `legacy.sqlite3`,
the dashboard CSV downloads, and `multi-*.out` / `multi-*.err`. Cleanup does
not delete them.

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
