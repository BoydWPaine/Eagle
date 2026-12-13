# Multi-pair

The engine runs every contract pair in `config.example.yaml` on its own
position, lots, and session. The dashboard shows one tab per pair, in that
same order. These checks read what those processes write. They do not insert
rows and they do not change thresholds.

## Sub-features

- `config.example.yaml` loads both pairs in file order. The gold pair is 1 leading lot and 2 trailing lots.
- The real loader rejects a duplicate pair name, `open_high` equal to `open_low`, leading `lots: 0`, and a file with no `contract_pairs` key. Each case is its own temp config.
- An offline sim tags `ticks`, `trades`, and `orders` with the pair that owns the row. Both pairs are present. A blank pair, an unknown pair, or a pair that does not own the row's symbols fails.
- Gold orders are 1 lot on the leading leg and 2 lots on the trailing leg.
- Gold's `21:00:00`–`02:30:00` Beijing window stays open across midnight. Lithium, which has only the day windows, holds. Friday 23:30 and Saturday 01:00 are both inside the night window.
- A pre-pair database is migrated on `Storage` open. Existing rows are tagged `lithium hydroxide / lithium carbonate`. A second open does not change row counts or contents.
- The dashboard serves one tab per pair. The selected tab's trades, position, and CSV belong to that pair.

## How to get to it (user POV)

1. Install the project (`pip install -e ".[dev]"`).
2. Copy `config.example.yaml` to an untracked `config.yaml` only if you want a local file. The harness does not commit that copy.
3. `python -m eagle --mode sim --ignore-sessions` polls both pairs on the offline feed. The first quote ratio is 0.80, which is below both pairs' `open_low`, so both open.
4. `python -m eagle.dashboard` with no `config.yaml` uses the bundled demo, which has the same two pair names. Each tab is that pair only.
5. An old database, from before the `pair` column, is migrated the first time the engine opens it.

## Driving it with verify.sh

```bash
.cursor/skills/verify-eagle/verify.sh
```

What the harness does:

- If `eagle/__main__.py`, `eagle/config.py`, `eagle/storage.py`, `eagle/engine.py`, `eagle/sessions.py`, or `config.example.yaml` is missing, each engine-side check prints `not present on this ref`.
- `load_config` reads `config.example.yaml`. The pass line names both pairs in order and the gold lot sizes.
- Rejection configs are written under `<evidence>/pair-configs/` with credential fields set to `blank`. `load_config` must raise `ConfigError` and the message must name that problem. A different error is a failure. Accepting the file is a failure.
- Pair tags and gold lots are read from `<evidence>/eagle.sqlite3`, the database the trade-history sim just wrote. The check maps tick symbols and order symbols back to the pair in the sim config. It does not insert rows.
- The night-window runs construct `Engine` with `clock` set to Friday 23:30 Beijing and Saturday 01:00 Beijing, `ignore_sessions` false, and the example's own session blocks. Gold must write ticks, trades, and orders. Lithium must write none. The sleeper raises if the engine waits, so a closed instant cannot hang the harness. There is no clock env var.
- The legacy file is created in the evidence directory with the pre-pair tables (`hydroxide` / `carbonate` columns, plus `fees` on `trades`). `Storage` opens it, which runs the migration the engine runs at startup. The check requires the legacy pair name, the old prices and fees, and a second open with the same rows.
- Dashboard tabs, position text, trade ids, and CSV downloads are read from the process the harness already started. The CSV is the browser download. Hidden tabs are not treated as the selected pair.

## Gotchas

- Do not point the pair-tag check at `eagle/dashboard/fixtures/seed.db` or `data/eagle.sqlite3`. Those are not the sim the harness started.
- Do not pass `--ignore-sessions` on the night-window runs. Both pairs would trade, and lithium would no longer hold.
- Do not invent a `EAGLE_NOW` variable. The CLI clock is `datetime.now(UTC)`. The constructor `clock` argument is the hook that pins Friday night and Saturday morning.
- A second engine run that polls will add ticks. The idempotent check opens `Storage` only, which is the migration, and expects the same rows.
- Credential fields in the temp configs are `blank`. Do not commit the evidence directory.
