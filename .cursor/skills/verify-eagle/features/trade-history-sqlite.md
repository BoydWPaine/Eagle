# Trade history in SQLite

The engine records orders and trades in a local SQLite database. The schema is owned by the backend lane. This note is about finding and reading that file, not about inventing tables.

## Sub-features

- A SQLite file written by the sim the harness starts. The temp config sets `storage.db_path` to `<evidence>/eagle.sqlite3`. The example file's own `storage.db_path` (`eagle.sqlite3` at the repo root) is not the file this check reads. An engine started with no config file still uses `data/eagle.sqlite3`; this check does not.
- `ticks` and `trades` row counts from that evidence database. `PASS` only when both counts are greater than zero.
- The evidence database stays out of git. Cleanup leaves it in the evidence directory.

## How to get to it (user POV)

1. Run the engine in sim or backtest long enough for it to record something (`python -m eagle`).
2. Open the database named by `storage.db_path` in `config.yaml`, or in `config.example.yaml` if you have not copied a local config. Do not point a tool at a different file and call it the engine history.
3. Inspect it without writing:

```bash
sqlite3 path/to/history.db ".tables"
```

4. Open the dashboard and confirm the recent rows match what you can see in SQLite, once both surfaces exist.

## Driving it with verify.sh

```bash
.cursor/skills/verify-eagle/verify.sh
```

What the harness does:

- If `eagle/__main__.py` or `config.example.yaml` is missing, it prints `not present on this ref` and does not search the checkout for a database. A fixture such as `eagle/dashboard/fixtures/seed.db` is not this step.
- If both files exist, Launch has written `<evidence>/sim.config.yaml` and started `python -m eagle --config <evidence>/sim.config.yaml --mode sim --ignore-sessions`. Drive stops that pid, then opens `<evidence>/eagle.sqlite3` with Python's stdlib `sqlite3` and counts `ticks` and `trades`. The flag is what lets this count succeed outside GFEX hours.
- It prints both counts. `PASS` only when both are greater than zero. A missing file, a missing table, or a zero count is a `FAIL`. The failure names `market.poll_interval_seconds` and the offline quote ratios `0.80`, `0.88`, `0.90`, `0.90`. The first quote opens when it is below a pair's `price_ratio.open_low` (the example lithium `0.8802`, silicon `3.5`, gold `0.995`, and silver `0.995` all open on `0.80`) after one poll sleep. Thresholds that contain every quote never write a trade. The harness does not lower the poll interval, change those thresholds, or insert rows.
- A later multi-pair check reads this same database and requires every pair on `ticks`, `trades`, and `orders`. See [multi-pair.md](multi-pair.md).
- It does not print row values. Those can contain account identifiers. The temp config's credential fields are `blank`.

## Gotchas

- Do not commit the database. `*.db`, `data/`, and `logs/` are gitignored. The harness database lives under `/tmp/eagle-verify/`.
- Do not seed a fixture database in the repo, and do not copy `seed.db` into the evidence directory, to turn this step into `PASS`.
- The check counts `ticks` and `trades` only. It does not assert other columns. A missing table is a failure.
- The count uses Python's stdlib `sqlite3`. The `sqlite3` shell is not required.
