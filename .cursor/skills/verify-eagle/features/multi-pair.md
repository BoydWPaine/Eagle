# Multi-pair

The engine runs every contract pair in `config.example.yaml` on its own
position, lots, and session. The dashboard shows one tab per pair, in that
same order. These checks read what those processes write. The harness may
store `setup:` warmup ticks before a run. It does not insert orders or
trades, and it does not change thresholds or the moving-average periods.
Counts ignore the `setup:` rows.

## Sub-features

- `config.example.yaml` loads four pairs in file order: Lithium, Silicon, Gold, Silver. The gold pair is 1 leading lot and 1 trailing lot.
- The real loader rejects a duplicate pair name, `open_high` equal to `open_low`, leading `lots: 0`, and a file with no `contract_pairs` key. Each case is its own temp config.
- An offline sim tags `ticks`, `trades`, and `orders` with the pair that owns the row. All four pairs are present. A blank pair, an unknown pair, or a pair that does not own the row's symbols fails.
- Gold orders are 1 lot on the leading leg and 1 lot on the trailing leg.
- Gold and silver include `21:00:00`–`02:30:00` Beijing, which stays open across midnight. Lithium and silicon have only the day windows and hold. Friday 23:30 and Saturday 01:00 are both inside that night window.
- A pre-pair database is migrated on `Storage` open. Existing rows are tagged `lithium hydroxide / lithium carbonate`. A second open does not change row counts or contents.
- The dashboard serves one tab per pair. The selected tab's trades, position, and CSV belong to that pair.

## How to get to it (user POV)

1. Install the project (`pip install -e ".[dev]"`).
2. Copy `config.example.yaml` to an untracked `config.yaml` only if you want a local file. The harness does not commit that copy.
3. `python -m eagle --mode sim --ignore-sessions` polls every pair on the offline feed. The quotes cycle through ratios 0.80, 0.88, 0.90, 0.90. A flat pair does not open on the first poll just because 0.80 is below `open_low`. It opens `long_leading` only when the ratio, MA(short), and MA(long) are all below `open_low` and MA(short) is above MA(long). It opens `short_leading` only when the ratio and both averages are above `open_high` and MA(short) is below MA(long). The series needs `max(period_short, period_long)` points, including the current poll. The defaults are 13 and 34.
4. `python -m eagle.dashboard` with no `config.yaml` uses the bundled demo under `eagle/dashboard/fixtures/`. That demo is a separate file and still has its own pair names. Each tab is that pair only.
5. An old database, from before the `pair` column, is migrated the first time the engine opens it.

## Driving it with verify.sh

```bash
.cursor/skills/verify-eagle/verify.sh
```

What the harness does:

- If `eagle/__main__.py`, `eagle/config.py`, `eagle/storage.py`, `eagle/engine.py`, `eagle/sessions.py`, or `config.example.yaml` is missing, each engine-side check prints `not present on this ref`.
- `load_config` reads `config.example.yaml`. The pass line names the four pairs in order and the gold lot sizes.
- Rejection configs are written under `<evidence>/pair-configs/` with credential fields set to `blank`. `load_config` must raise `ConfigError` and the message must name that problem. A different error is a failure. Accepting the file is a failure.
- Pair tags and gold lots are read from `<evidence>/eagle.sqlite3`, the database the trade-history sim just wrote. The check maps engine tick symbols and order symbols back to the pair in the sim config. `setup:` warmup ticks are excluded. Every pair must still have engine ticks, trades, and orders. The check does not insert orders or trades.
- The night-window runs construct `Engine` with `clock` set to Friday 23:30 Beijing and Saturday 01:00 Beijing, `ignore_sessions` false, and the example's own session blocks. Before the engine is constructed, the same warmup ticks are stored, so startup rebuilds a series that the first offline quote (0.80) can confirm. Gold and silver must write engine ticks, trades, and orders. Lithium and silicon must write none. `setup:` rows are not that proof. The sleeper raises if the engine waits, so a closed instant cannot hang the harness. There is no clock env var.
- The legacy file is created in the evidence directory with the pre-pair tables (`hydroxide` / `carbonate` columns, plus `fees` on `trades`). `Storage` opens it, which runs the migration the engine runs at startup. The check requires the legacy pair name, the old prices and fees, and a second open with the same rows.
- Dashboard tabs, position text, trade ids, and CSV downloads are read from the process the harness already started. The CSV is the browser download. Hidden tabs are not treated as the selected pair.

## Gotchas

- Do not point the pair-tag check at `eagle/dashboard/fixtures/seed.db` or `data/eagle.sqlite3`. Those are not the sim the harness started.
- Do not pass `--ignore-sessions` on the night-window runs. Every pair would trade, and lithium and silicon would no longer hold.
- Do not invent a `EAGLE_NOW` variable. The CLI clock is `datetime.now(UTC)`. The constructor `clock` argument is the hook that pins Friday night and Saturday morning.
- A second engine run that polls will add ticks. The idempotent check opens `Storage` only, which is the migration, and expects the same rows.
- Credential fields in the temp configs are `blank`. Do not commit the evidence directory.
