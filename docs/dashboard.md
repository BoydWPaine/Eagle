# Eagle dashboard

Real-time view of GFEX lithium hydroxide, lithium carbonate, and the LCE spread. The process only reads the engine SQLite database.

## Run

From the repository root, with the project installed (`pip install -e ".[dev]"`, which includes Dash, Plotly, pandas, and PyYAML):

```bash
python -m eagle.dashboard
python -m eagle.dashboard --config config.yaml
```

With no `--config`, the process reads `./config.yaml`. If that file is not there yet, it uses `eagle/dashboard/fixtures/example.config.yaml` and the committed seed database, so the page still renders without the engine. An explicit `--config` must point at a file that exists. The same demo config can be passed directly:

```bash
python -m eagle.dashboard --config eagle/dashboard/fixtures/example.config.yaml
```

That serves `http://127.0.0.1:8050/`. `--host` and `--port` override the bind address. The page reloads ticks and trades on `dcc.Interval` at the configured poll interval. The first paint already includes the current database contents.

## Config keys

The dashboard reads these keys and no others. `storage.db_path` is the engine's database path. The other keys are the names this slice uses until the engine's config is the source of truth; relative `storage.db_path` is resolved against the directory that contains the config file.

| Key | Meaning |
| --- | --- |
| `storage.db_path` | SQLite file. Opened with a `file:...?mode=ro` URI. |
| `lce.open_low` | LCE chart line. Must sit below `close_target`. Default `0.85` when omitted. |
| `lce.close_target` | LCE chart line. Default `0.90` when omitted. |
| `lce.open_high` | LCE chart line. Must sit above `close_target`. Default `0.95` when omitted. |
| `dashboard.poll_interval_seconds` | Positive refresh interval. The page converts it to milliseconds. |

Example:

```yaml
storage:
  db_path: data/eagle.db
lce:
  open_low: 0.85
  close_target: 0.90
  open_high: 0.95
dashboard:
  poll_interval_seconds: 2
```

## Seed

`eagle/dashboard/fixtures/seed.db` is a committed demo database with 72 ticks, plus orders, fills, and trades. Ticks are GFEX Beijing session times on Monday 2026-03-02 and Tuesday 2026-03-03 (36 each day), stored as UTC timestamps (`+00:00`). Each day includes both ends of three windows: 4 ticks from 09:00:01 to 10:14:59, 13 from 10:30:01 to 11:29:59, and 19 from 13:30:01 to 14:59:59. There are no ticks during the 10:15-10:30 break, lunch, or overnight. The first stored timestamp is `2026-03-02T01:00:01+00:00` (Monday 09:00:01 Beijing) and the last is `2026-03-03T06:59:59+00:00` (Tuesday 14:59:59 Beijing). Regenerate it with:

```bash
python -m eagle.dashboard.seed --force
```

`--db` writes somewhere else. Without `--force`, the command refuses to replace an existing file. `seed_database()` in `eagle.dashboard.seed` is the same writer for tests.

The seed is deterministic. Each tick stores `lce` as `hydroxide_price / carbonate_price`, and the ratio runs from about 0.83 to 0.97. Trade prices are copied from the tick at that timestamp, so chart markers sit on the series. Short hydroxide opens are at or above `open_high` (0.95), the long hydroxide open is at or below `open_low` (0.85), and closes are within 0.002 of `close_target` (0.90). Markers are a green triangle-up for open long hydroxide, a red triangle-down for open short hydroxide, and a black X for close.

Trade `fees` use the example rate schedule from `eagle.config.example_fees` (both legs: `rate`, `lot_size` 1, `open` 0.0004, `close_today` 0, `close_overnight` 0.0004), computed with `eagle.fees.spread_fees`. The long hydroxide spread opens on Monday and closes on Tuesday, so that close pays the overnight rate. Same-day closes pay `close_today`, which is 0 on this schedule. Close `pnl` is net of the open fee and the close fee (`eagle.strategy.trade_pnl` and `eagle.fees.net_pnl`). Open `pnl` is null. The dashboard fixture config does not need a `fees` block: the page does not read one, and the seed calls `example_fees()` directly.

How the charts draw this series (index x-axis, hidden axis, Beijing hover) is in `docs/frontend.md`.

## What the page shows

* Lithium hydroxide and lithium carbonate prices, plus LCE.
* The LCE chart has dashed lines at `open_low`, `close_target`, and `open_high`. Each line is labeled with that name and the value to four decimal places (`0.8500`, `0.9000`, and `0.9500` for the defaults). The caption above the charts prints the same three values the same way.
* Every chart marks each trade: green triangle-up for `open` / `long_hydroxide`, red triangle-down for `open` / `short_hydroxide`, black X for `close`.
* Charts always show the full trade set. The table filters do not hide markers.
* The trade table filters by date range, side (`long_hydroxide` or `short_hydroxide`), and event (`open` or `close`). Start and end are inclusive Beijing (`Asia/Shanghai`) calendar dates of `ts`, the same day shown in the table. Either bound may be empty. The day is computed in the dashboard process with `ZoneInfo("Asia/Shanghai")`, not the host or browser timezone. The Beijing day starts at 16:00:00 UTC, so `2026-03-02T15:59:59Z` belongs to `2026-03-02` and `2026-03-02T16:00:00Z` belongs to `2026-03-03`. `2026-03-02T18:30:00+00:00` matches `2026-03-03` through `2026-03-03` and does not match `2026-03-02` through `2026-03-02`.
* `ts` is shown as `YYYY-MM-DD HH:MM:SS Beijing (UTC+8)` via `format_beijing`. `2026-03-02T18:30:00+00:00` is `2026-03-03 02:30:00 Beijing (UTC+8)`.
* `lce` is shown to six decimal places. `fees` is shown to two decimal places on every row. `pnl` is the stored net value, shown to two decimal places; open rows leave it blank. The table does not recompute pnl.
* **Export CSV** downloads the filtered table in that same displayed form: Beijing timestamps, six-decimal `lce`, two-decimal `fees` and `pnl`, and a blank `pnl` on open rows. It uses the same Beijing date range, side, and event filters as the table. It is not a raw dump of the SQLite values.

The reader expects this contract. A database with no `ticks` or `trades` table behaves as empty and the page still renders.

| Table | Columns |
| --- | --- |
| `ticks` | `ts`, `hydroxide_symbol`, `carbonate_symbol`, `hydroxide_price`, `carbonate_price`, `lce` |
| `orders` | `id`, `ts`, `leg`, `symbol`, `direction`, `offset`, `volume`, `price`, `status` |
| `fills` | `id`, `order_id`, `ts`, `symbol`, `price`, `volume` |
| `trades` | `id`, `ts`, `event` (`open` \| `close`), `side` (`long_hydroxide` \| `short_hydroxide`), `lots`, `hydroxide_price`, `carbonate_price`, `lce`, `pnl`, `fees` |

`ts` is ISO-8601 text. The dashboard does not write orders or fills; the seed includes them so the file matches the contract.

## Tests

```bash
pytest tests/dashboard
```

The tests cover tick and trade loading, Beijing date / side / event filters, read-only open (`mode=ro`, writes fail), an empty database, and the chart markers and threshold lines.
