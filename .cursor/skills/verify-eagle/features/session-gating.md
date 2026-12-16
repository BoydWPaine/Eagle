# Session gating

The engine polls, evaluates LCE, and sends orders only inside the GFEX day
session. Outside that window it logs `idle outside GFEX session` and writes
no ticks. Live mode refuses to turn that enforcement off.

`eagle/sessions.py` is the clock. `is_open` and `next_open` take a
timezone-aware UTC instant and convert it with `zoneinfo` to
`sessions.timezone` (`Asia/Shanghai` by default). The process clock is
`datetime.now(UTC)`. There is no env var and no config field that replaces
that clock. The machine's local zone is not used to decide whether the
session is open.

Default windows are Beijing time, bounds inclusive, weekdays `mon`–`fri`:

| Start | End |
| --- | --- |
| 09:00:00 | 10:15:00 |
| 10:30:00 | 11:30:00 |
| 13:30:00 | 15:00:00 |

The top-level schedule has no night window. These are also the day windows
in `config.example.yaml`, so the harness report's `defaults_match` is `yes`.
Bounds are inclusive, so `10:15:00` and `10:30:00` are open and the morning
break is `10:15:01`–`10:29:59`. Lunch is `11:30:01`–`13:29:59`. A pair may
add its own block. The gold and silver pairs in `config.example.yaml` add
`21:00:00`–`02:30:00`, owned by the weekday it starts on, so Friday night
stays open through Saturday `02:30:00`. `sessions.enforce` defaults to true.
`--ignore-sessions` turns enforcement off for sim and backtest.
`sessions.enforce: false` is the same switch in the file. Live mode refuses
both and exits before `connect`.

## Sub-features

- Idle outside a session with enforcement on: the log contains `idle outside GFEX session` and `ticks` stays 0.
- Live refusal: `python -m eagle --mode live --ignore-sessions` exits 1 with `error: refusing to disable GFEX session enforcement in live mode` and does not reach `Using TqSim` or `connect`.

## How to get to it (user POV)

1. Install the project (`pip install -e ".[dev]"`). `tzdata` is a runtime dependency so `zoneinfo` can load `Asia/Shanghai` when the OS zone database is missing.
2. Copy `config.example.yaml` to an untracked `config.yaml`. Leave `sessions.enforce` true.
3. Outside the windows above, `python -m eagle --mode sim` waits and logs the next Beijing open. `python -m eagle --mode sim --ignore-sessions` polls anyway.
4. `python -m eagle --mode live --ignore-sessions` exits nonzero before any TqSdk connection.

## Driving it with verify.sh

```bash
.cursor/skills/verify-eagle/verify.sh
```

What the harness does:

- The trade-history sim is a different process. It passes `--ignore-sessions` so its ticks do not depend on the clock, and its database is the one that receives `setup:` warmup ticks. This check does not, and its database is not seeded.
- If `eagle/__main__.py`, `eagle/sessions.py`, or `config.example.yaml` is missing, both steps print `not present on this ref`.
- Otherwise it writes `<evidence>/session-idle.config.yaml` the same way as the sim config: credential fields are `blank`, `mode` is `sim`, `live_trading_confirmed` is false, and the database is `<evidence>/session-idle.sqlite3`. `sessions.enforce` is true. The windows and weekdays come from the example, including a pair that carries its own block. The report compares the top-level windows to `SessionsConfig()` defaults. Those windows match, so `defaults_match` is `yes`. That comparison is reported; it is not a pass/fail by itself.
- It asks `eagle.sessions.is_open` and `next_open` with `datetime.now(UTC)` for every pair schedule.
  - Already outside, and the next open is at least 90 seconds away: keep the real windows. The report names Beijing time and says no hook was applied.
  - Any pair is inside a session, or a next open is closer than 90 seconds: set `sessions.weekdays` on the top-level block and on each pair block so this instant is closed for every pair. If that field is missing, replace `sessions.sessions` on those same blocks with a one-second window about three hours ahead. The report names which field moved. The 90 second margin is longer than the 15 second run, so the process cannot wake into the open before it is killed.
  - Neither field exists on `SessionsConfig`: print `SKIP` with Beijing time and do not start the engine. A skip is not a pass and does not fail the script.
- The idle command is `python -m eagle --config <evidence>/session-idle.config.yaml --mode sim`. It does not pass `--ignore-sessions`. `TQ_*` and `TQSDK*` are stripped. After the idle line appears, or after 15 seconds, the harness signals that pid. `PASS` requires the idle line, no traceback, and `ticks=0` (and `trades=0`).
- The live command is `python -m eagle --config <evidence>/session-idle.config.yaml --mode live --ignore-sessions`, bounded by `timeout 15`. `PASS` requires exit 1, the refusal line above, and none of `Using TqSim`, `Live trading confirmed`, `failed to connect`, or a traceback.

## Gotchas

- `--ignore-sessions` on the trade-history sim is required. Leaving it off makes that check idle outside the session and report zero ticks.
- Passing `--ignore-sessions` on the idle process makes it poll and write ticks. That is a failed idle check.
- Do not invent a clock env var. The CLI reads `datetime.now(UTC)`. The weekday and window fields are the hook for this idle run. The separate night-window check pins `Engine(clock=...)` instead. See [multi-pair.md](multi-pair.md).
- A `SKIP` line is not success. Do not rewrite it as `PASS`.
- The live refusal returns before `resolve_backend`. `Using TqSim` is the line printed immediately before `connect`. Seeing it means the refusal did not hold.
- The temp config stays under `/tmp/eagle-verify/`. Credential fields are `blank`. Do not commit it.
