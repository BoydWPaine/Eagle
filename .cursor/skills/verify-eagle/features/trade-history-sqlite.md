# Trade history in SQLite

The engine records orders and trades in a local SQLite database. The schema is owned by the backend lane. This note is about finding and reading that file, not about inventing tables.

## Sub-features

- A SQLite file written by the sim the harness starts. The temp config sets `storage.db_path` to `<evidence>/eagle.sqlite3`. The example file's own `storage.db_path` (`eagle.sqlite3` at the repo root) is not the file this check reads. An engine started with no config file still uses `data/eagle.sqlite3`; this check does not.
- `ticks` and `trades` row counts from that evidence database, excluding warmup rows whose `ts` starts with `setup:`. `PASS` only when both engine counts are greater than zero.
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
- Before the process starts, the harness stores warmup ticks in that database: one point short of `max(period_short, period_long)` for each pair. The timestamp prefix is `setup:`. The ratios are older `0.5` then recent `0.75`. The engine rebuilds each pair's series from those ticks on startup. The first offline quote is `0.80` and completes the window. A flat pair opens `long_leading` only when the ratio, MA(short), and MA(long) are all below that pair's `open_low` and MA(short) is above MA(long). It opens `short_leading` only when the ratio and both averages are above `open_high` and MA(short) is below MA(long). The offline quotes stay at or below 0.90, so the opens this step sees are the long side. Example `open_low` values are lithium `0.8802`, silicon `3.5`, gold `0.995`, and silver `0.995`, so `0.80` is below each of them, and the seeded shape puts both averages below them with the short average above the long average. Close rules are unchanged. The harness does not lower the poll interval, change those thresholds, or change the periods. It does not insert orders or trades.
- It prints both engine counts. `PASS` only when both are greater than zero. A missing file, a missing table, or a zero engine count is a `FAIL`. The failure names `market.poll_interval_seconds`, the periods, and the offline quote ratios `0.80`, `0.88`, `0.90`, `0.90`. `setup:` rows are not counted.
- A later multi-pair check reads this same database and requires every pair on `ticks`, `trades`, and `orders`. See [multi-pair.md](multi-pair.md).
- It does not print row values. Those can contain account identifiers. The temp config's credential fields are `blank`.

## Gotchas

- Do not commit the database. `*.db`, `data/`, and `logs/` are gitignored. The harness database lives under `/tmp/eagle-verify/`.
- Do not seed a fixture database in the repo, and do not copy `seed.db` into the evidence directory, to turn this step into `PASS`. The warmup rows live only in the evidence database, use the `setup:` prefix, and are excluded from the counts.
- The check counts engine `ticks` and `trades` only. It does not assert other columns. A missing table is a failure. Counting the `setup:` rows as engine output would make the step pass without an engine write.
- The count uses Python's stdlib `sqlite3`. The `sqlite3` shell is not required.
