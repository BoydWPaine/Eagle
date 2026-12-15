# Eagle backend

Eagle is a Python 3.11 process that polls GFEX lithium hydroxide and lithium
carbonate on TqSdk, stores the price ratio, and keeps at most one spread.

```bash
python -m pip install -e ".[dev]"
cp config.example.yaml config.yaml
# edit config.yaml locally; do not commit it
python -m eagle --config config.yaml
```

`--config` defaults to `config.yaml`.

`--mode sim` and `--mode backtest` run an offline feed with no `TqAuth` and
no broker login. `sim` keeps polling. `backtest` replays one open/hold/close
cycle and exits. `EAGLE_MODE` sets the same mode when `--mode` is omitted.
`python -m eagle --config config.yaml` with `mode: sim` in the file still
opens TqSim through TqSdk. `--mode live` uses the live guard below.

`--ignore-sessions` lets sim and backtest poll outside GFEX hours. Live mode
refuses that flag, and refuses `sessions.enforce: false`, then exits nonzero
before it connects.

Dependencies (`PyYAML`, `tqsdk`, `pytest`, `ruff`) come from `pyproject.toml`.

## Logging

INFO and above go to the console and to `eagle.log` in the working directory.
The file is opened in append mode with UTF-8, so a restart keeps earlier
lines. DEBUG is dropped. `eagle.log` is gitignored.

Each poll logs the last price, bid, and ask of both legs. A limit order log
line includes the price that was sent.

## Contracts

GFEX lists both legs. Symbols below follow TqSdk's `EXCHANGE.product` rule
(product id lowercase, as in the documented `GFEX.si2607` example) and the
main-contract form `KQ.m@EXCHANGE.product`. This environment has no TqSdk
account, so these symbols were not confirmed with `api.query_quotes`.

| Leg | Exchange code | TqSdk main contract | Month example |
| --- | --- | --- | --- |
| Lithium carbonate | `LC` | `KQ.m@GFEX.lc` | `GFEX.lc2609` |
| Lithium hydroxide | `LI` | `KQ.m@GFEX.li` | `GFEX.li2706` |

Lithium hydroxide is listed. Guangzhou Futures Exchange announcement
〔2026〕71号 (13 Nov 2026) says the contract starts trading on 26 Nov 2026,
the first months are `LI2706` through `LI2711`, and those contracts accept
limit orders and market orders:

<http://www.gfex.com.cn/gfex/tzts/202611/95c7d06853534fb1b136fc1111621d1d.shtml>

Eastmoney lists the hydroxide trading code as `li` on GFEX:
<https://futures.eastmoney.com/qihuo/LI.html>. Carbonate's code is `LC`;
`KQ.m@GFEX.lc` is the TqSdk main contract for that product. TqSdk's symbol
rules are in
<https://doc.shinnytech.com/tqsdk/latest/usage/mddatas.html>.

`KQ.m@...` is a quote symbol. The engine reads `underlying_symbol` and sends
orders to that month contract. A configured month such as `GFEX.li2706` is
sent as itself. If a main contract has no underlying yet, that poll is stored
and no order is sent.

Both contracts are 1 ton per lot. Both legs use the same `lots` value, so
the spread is equal tons. There is no chemical conversion on top of the
price ratio.

## LCE

Each poll with two positive last prices stores:

```text
LCE = hydroxide last price / carbonate last price
```

That is the price ratio, not a lab assay. The default band (open below 0.85,
close at 0.90, open above 0.95) sits around the usual hydroxide-to-carbonate
price relationship. A poll with a missing, non-positive, or non-finite last
price is skipped and is not stored.

Threshold checks use the decimal values of the prices and the config, so
`lce.close_tolerance: 0.002` includes a ratio of 0.902.

## State machine

At most one position.

| Position | Condition | Action |
| --- | --- | --- |
| flat | LCE < `lce.open_low` | Buy hydroxide, sell carbonate (`long_hydroxide`) |
| flat | LCE > `lce.open_high` | Sell hydroxide, buy carbonate (`short_hydroxide`) |
| flat | otherwise | Hold |
| long or short | abs(LCE - `lce.close_target`) <= `lce.close_tolerance` | Close both legs |
| long or short | otherwise | Hold |

Equality at `lce.open_low` or `lce.open_high` does not open. Equality at the
close tolerance does close. An open signal while a position is already open does
not add a second position and does not flip the side. One poll does one
thing. The close uses the lots that were opened, even if `lots` in the
config has since changed.

`long_hydroxide` close is sell hydroxide and buy carbonate. `short_hydroxide`
close is the opposite. The paper path sends `OPEN` and `CLOSE`. GFEX stays
on `CLOSE`. SHFE and INE on the Tq path use `CLOSETODAY` for today's lots.
See Slippage order flow.

Open trade PnL is null. Close PnL stored on the row is net of fees.
Gross spread PnL, in CNY and with no slippage, is:

```text
long:  ((exit_h - entry_h) + (entry_c - exit_c)) * lots
short: ((entry_h - exit_h) + (exit_c - entry_c)) * lots
net:   gross - open fees - close fees
```

On the paper executor, entry and exit prices are the last prices that
produced the signal, because a paper fill is that last price. On the Tq
path those prices are the volume-weighted fill prices. `fills` stores each
execution print. Fee amounts use the trade-row prices. See Trading fees,
Orders, and Slippage order flow.

## Trading fees

`fees` is required. It is keyed by instrument, `hydroxide` and `carbonate`.
Each instrument has one `mode` for the open and both closes:

| Key | Meaning |
| --- | --- |
| `mode` | `fixed` or `rate` |
| `lot_size` | Contract multiplier. Must be greater than 0. Used by `rate`. |
| `open` | Charged when the spread opens |
| `close_today` | Charged when the close falls on the same Beijing date as the open |
| `close_overnight` | Charged on any other close |

`fixed` values are CNY per lot. `rate` values are rates. An unknown mode, a
negative value, a missing key, and a `lot_size` that is not greater than 0
are rejected before the engine connects. `config.example.yaml` uses `rate`
with `open` 0.0004, `close_today` 0.0, `close_overnight` 0.0004, and
`lot_size` 1 on both legs. The carbonate block is a placeholder until the
GFEX LC schedule is confirmed.

Per leg, at that event's prices:

```text
fixed: lots * fee_per_lot
rate:  lots * price * lot_size * rate
```

`lot_size` is not used in `fixed` mode. The trade fee is the sum of the two
legs. Prices are the hydroxide and carbonate prices stored on that trade
row. The two instruments may use different modes.

Same-day means the close's Beijing calendar date equals the open's.
Timestamps are timezone-aware UTC instants. The date is `Asia/Shanghai`,
through the same conversion `eagle/sessions.py` uses for the session clock.
A naive timestamp is rejected. 15:59 UTC and 16:01 UTC on the same UTC day
are different Beijing dates (23:59, then 00:01 the next morning), so that
close pays `close_overnight`. The reverse pair, 16:01 UTC then 15:59 UTC
the next UTC day, is one Beijing date and pays `close_today`.

The open row stores its open fees and a null pnl. The close row stores its
close fees. Its pnl is `gross - open fees - close fees`. Open fees are the
amount stored on the open row, not a recompute from a later config.

### Migration

`trades.fees` is `REAL NOT NULL DEFAULT 0` and it is the last column. New
databases create it with the table. An existing database is migrated on
startup when the column is missing:

```sql
ALTER TABLE trades ADD COLUMN fees REAL NOT NULL DEFAULT 0;
```

Running that check twice does nothing the second time. Existing rows keep
their values. Their `fees` is 0, and a close pnl already stored is left as
it was.

## Orders

`order_type: limit` on the paper executor crosses the spread with no tick
offset. Each leg is priced on its own:

| Direction | Limit price |
| --- | --- |
| BUY | current `ask_price1` |
| SELL | current `bid_price1` |

If that side is missing, not a finite number, or not positive, the paper
limit is the last price and the log records a warning that names the pair,
the symbol, and the side (`BUY`/`ask` or `SELL`/`bid`).

The Tq path (`TqSim` and live) does not use that raw cross. It uses
Slippage order flow: the same book side plus `slippage_ticks`, then retries.
`order_wait_s` (default 2 seconds, must be greater than 0) and
`slippage_ticks` (default 2, an integer >= 0) are top-level config keys.
`load_config` stores them on `Config`. The process passes those values into
`Engine` and `SlippageExecutor`. Omitting either key keeps the default.

`order_type: market` sends no price (`limit_price=None`). In current TqSdk
that is `price_type=ANY`. The library rejects that form for CFFEX, SHFE,
INE, SSE, SZSE, and DCE options. GFEX is not in that reject list, and the
GFEX hydroxide notice says the contract supports 市价指令. The published
TqSdk advanced-order table does not mention GFEX; the code path above is
what Eagle relies on. The default in `config.example.yaml` is `limit`.

Sim and backtest (`--mode sim` and `--mode backtest`) have no live book.
Those quotes use a bid 10 below the last price and an ask 10 above it, and
the paper limit order uses that book with no tick offset. Live quotes use
TqSdk `bid_price1` and `ask_price1`.

The order row's `price` is that limit price, or null for a market order.
When a live fill has volume but no trade price, the stored fill uses this
same limit price, then the last price if the order had no limit.

A paper `submit()` executor that leaves a leg unfilled does not change the
position and does not flatten. The log line is `legs were not all filled`.
The Tq slippage flow does not leave that partial spread open. See below.

Restart reads the trade log and will not open a second position when the
last trade is an unmatched open. It does not ask the broker for positions.
A crash after TqSdk accepted an order and before the trade row was committed
can leave a live order that this log does not know about.

## Slippage order flow

This is the order path for a connected TqApi (`TqSim` when the file says
`mode: sim` and `--mode` is omitted, and live after the guard). `--mode sim`
and `--mode backtest` stay on the paper executor: every order fills in full
at the decision last price, and a limit is still the raw ask or bid.

`order_wait_s` and `slippage_ticks` are top-level keys. Defaults are 2
seconds and 2 ticks, also used by `offline_config` and by `Engine` and
`SlippageExecutor` when a caller does not pass them. `order_wait_s` must be
a number greater than 0. `slippage_ticks` must be an integer >= 0; a boolean
is rejected. The engine passes its values into `execute_spread`. `TqExecutor`
uses the same 2 second default when it is constructed alone. Tick size is
that leg's `fees.tick_size`, already stored on `LegFees`.

### Limit price

k is N on the first send of an open or a close. k is 2N on every retry.
An urgent close uses 2N on every send, including the first.

| Direction | Usable book | Limit |
| --- | --- | --- |
| BUY | ask | ask + k * tick, snapped to the tick |
| SELL | bid | bid - k * tick, snapped to the tick |

The sum is rounded to the nearest multiple of that leg's `tick_size` before
the order is sent, so a 0.02 tick does not keep binary float noise. A
usable price is finite and greater than 0. If the needed side is missing,
not finite, or not positive, the limit is the last price plus the same
offset (last + k * tick on a buy, last - k * tick on a sell), then snapped
the same way. The log records a WARNING that names the pair, the symbol,
and the side (`BUY` or `SELL`, and `ask` or `bid`).

The first leading send, and the first close of both legs, use the poll's
quote. Later sends call `get_quote` so the retry is priced from a fresh book.
A market order still sends no price. The chase below still runs.

### Opening

Opening is one leg at a time, so a missed trailing leg does not leave the
leading leg on.

1. Send the leading leg at N ticks and wait up to `order_wait_s`.
2. Fully filled: send the trailing leg at N ticks from a fresh book. If that
   order is not fully filled when the wait ends, cancel it and send the
   unfilled remainder at 2N from a fresh book. Repeat until the trailing leg
   is filled. Each retry is logged (`slippage trailing retry`).
3. Partly filled: cancel the remainder, log `slippage leading partial unwind`,
   and urgently close the filled leading lots at 2N. Any remainder of that
   close is cancelled and re-sent at 2N from a fresh book until those lots
   are flat. Each later try is logged (`slippage urgent-close retry`).

A report whose status is `rejected` (the send never left, or the exchange
finished it with no fill: margin, price limit, closed market, bad offset)
does not spin. The chase logs an ERROR that includes the order's `last_msg`,
then waits `order_wait_s` before the next try. The wait uses the engine's
sleeper, so a test can record it without sleeping. The chase still repeats
until the remainder is filled. A partial fill already waited inside the
order timeout, so it is not paused again.
4. Nothing filled: cancel, log `slippage leading zero fill`, and do not
   record a trade.

### Closing and urgent closes

A position close sends both legs together at N ticks. Any leg that is not
fully filled is cancelled, and its remainder is re-sent at 2N from a fresh
book, together with any other remainder, until both legs are flat. Each
retry is logged (`slippage close retry`).

An urgent close is the same remainder chase, except every send including
the first is 2N ticks. It is used to flatten a leading leg that filled
while the trailing leg was never sent. That unwind is always same-day.

### Close offset

GFEX, and every exchange other than SHFE and INE, sends `CLOSE`. The paper
executor does too.

SHFE and INE cannot close today's lots with `CLOSE`. For those symbols each
close, including an urgent close and every retry of a remainder, is split
from `api.get_position(symbol)`:

| Close side | Today | Yesterday |
| --- | --- | --- |
| SELL (closing a long) | `pos_long_today` as `CLOSETODAY` | `pos_long_his` as `CLOSE` |
| BUY (closing a short) | `pos_short_today` as `CLOSETODAY` | `pos_short_his` as `CLOSE` |

Only the volume being closed is split. Today's lots are sent first. A
missing position, a failed read, or a position with no lots on that side
falls back to one offset: `CLOSETODAY` when the lots were opened on this
Beijing date, otherwise `CLOSE`. An urgent unwind has no stored open yet, so
that fallback is `CLOSETODAY`. A retry keeps the offset of the order it is
replacing. It does not read the position again.

### What is stored

A completed open or close writes one trade row. `leading_price` and
`trailing_price` are the volume-weighted average of that leg's fills,
across the first send and any retries. Fees use those prices. Close pnl
uses those exit prices against the prices stored on the open row. `ratio`
stays the decision ratio from the poll's last prices, not a ratio of the
fill prices.

A leading-leg unwind writes no trade row. The open attempt and the urgent
close are orders and fills only. There is no open row for that attempt, so
the dashboard query for the latest open after the last close returns no
row, and `Storage.open_position` stays flat. That is the whole record. The
schema does not change. Writing an open row without a matching close would
leave a phantom position; writing a synthetic open plus close is
unnecessary because the spread never existed.

A leading zero fill stores the cancelled order and no trade.

Paper mode is unchanged. Its fill price is the last price, so its trade-row
prices are those last prices.

### Live guard

Unchanged. Real orders still require `mode: live`, `live_trading_confirmed:
true`, and an interactive `YES`.

## Live guard

Real orders are sent only when all three are true:

1. `mode: live`
2. `live_trading_confirmed: true`
3. A terminal at startup receives exactly `YES`

Anything else, including `mode: sim`, a non-terminal stdin, or any other
typed text, uses `TqSim`. `TqSim` still needs TqSdk auth. The broker block
is ignored in sim and required in the file anyway. Live mode with
`live_trading_confirmed: true` rejects credentials that still contain
`YOUR_`, `CHANGEME`, or `PLACEHOLDER`.

The process prints either `Live trading confirmed` or `Using TqSim` before
it connects. Passwords are not logged.

## Trading sessions

Quote polls, LCE decisions, and orders run only while GFEX is in session.
The engine clock is timezone-aware UTC (`datetime.now(timezone.utc)`), then
`zoneinfo` converts that instant to `Asia/Shanghai` for every check. The
machine's local zone is America/Halifax. It is not used to decide whether
the session is open. Naive datetimes are rejected.

Sessions are Monday–Friday by the Beijing date. Bounds are inclusive:

| Start | End |
| --- | --- |
| 09:00:01 | 10:14:59 |
| 10:30:01 | 11:29:59 |
| 13:30:01 | 14:59:59 |

Outside those windows the engine does not poll, does not decide, and does
not send orders. An open position stays open until a later session. The
process sleeps until the next open, waking at least every 60 seconds so the
sleep cannot run past that open, and logs the next open in Beijing time and
in local time.

`sessions.enforce` defaults to true. `--ignore-sessions` turns enforcement
off for `sim` and `backtest` so a check can run outside trading hours. Live
mode refuses either switch and exits nonzero before connecting.

`tzdata` is listed in `requirements.txt` so `zoneinfo` still has the IANA
database when the operating system copy is missing.

## Config

`config.example.yaml` is the template shared with the dashboard. Unknown
engine keys, missing required keys, and bad types fail before any connection.
The engine does not read `dashboard`. That section may contain
`dashboard.poll_interval_seconds` and any other dashboard keys.

Required keys are `tqsdk.user`, `tqsdk.password`, `broker.broker_id`,
`broker.account_id`, `broker.password`, `contracts.hydroxide_symbol`,
`contracts.carbonate_symbol`, `storage.db_path`, and `fees` (both
instruments, each with `mode`, `lot_size`, `open`, `close_today`, and
`close_overnight`). See Trading fees.

| Key | Default |
| --- | --- |
| `mode` | `sim` |
| `live_trading_confirmed` | `false` |
| `market.poll_interval_seconds` | `5` |
| `lots` | `2` |
| `lce.open_low` | `0.85` |
| `lce.open_high` | `0.95` |
| `lce.close_target` | `0.90` |
| `lce.close_tolerance` | `0.002` |
| `order_type` | `limit` |
| `order_wait_s` | `2` |
| `slippage_ticks` | `2` |
| `sessions.enforce` | `true` |
| `sessions.timezone` | `Asia/Shanghai` |
| `sessions.weekdays` | `mon`, `tue`, `wed`, `thu`, `fri` |
| `sessions.sessions` | the three GFEX windows above |

`mode` is `sim` or `live`. `order_type` is `market` or `limit`. `lots` is an
integer >= 1. `lce.open_high` must be greater than `lce.open_low`. The two
contract symbols must differ. `broker.broker_id` is the TqSdk futures-company
name, for example `H海通期货`, not a number. `order_wait_s` must be greater
than 0. `slippage_ticks` must be an integer >= 0.

`sessions.timezone` must be an IANA name. `sessions.weekdays` uses `mon`,
`tue`, `wed`, `thu`, `fri`, `sat`, and `sun`. Each window is `HH:MM:SS`,
`start` must be before `end`, and the windows must not overlap. Omit
`sessions` to keep the defaults. `sessions.enforce` is true or false.

`market.poll_interval_seconds` is how long each poll waits for a quote update
before it computes LCE from the latest values. The session also wakes earlier
when a quote changes, then keeps waiting until the interval ends so the
decision uses the prices at the end of the window. That wait runs only during
a GFEX trading session. Outside those hours the engine does not poll.

Do not commit `config.yaml` or the sqlite file. This repo's ignore list does
not currently name `config.yaml` or `eagle.sqlite3`; keep them out of commits.

## Database

Multi-pair column names, the pair list, and the per-pair queries are in
[Dashboard data contract](#dashboard-data-contract). Implement that section.
The DDL below is the pre-migration shape. The engine creates the schema in
Dashboard data contract.

`storage.db_path` is a sqlite file. The connection enables foreign keys and WAL so
a reader can run while the engine writes. One poll commits the tick first,
then commits orders, fills, and the trade together. Column names, order, and
types are fixed:

```sql
CREATE TABLE ticks (
    ts TEXT NOT NULL,
    hydroxide_symbol TEXT NOT NULL,
    carbonate_symbol TEXT NOT NULL,
    hydroxide_price REAL NOT NULL,
    carbonate_price REAL NOT NULL,
    lce REAL NOT NULL
);

CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    leg TEXT NOT NULL,
    symbol TEXT NOT NULL,
    direction TEXT NOT NULL,
    offset TEXT NOT NULL,
    volume INTEGER NOT NULL,
    price REAL,
    status TEXT NOT NULL
);

CREATE TABLE fills (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    ts TEXT NOT NULL,
    symbol TEXT NOT NULL,
    price REAL NOT NULL,
    volume INTEGER NOT NULL
);

CREATE TABLE trades (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    event TEXT NOT NULL CHECK (event IN ('open', 'close')),
    side TEXT NOT NULL CHECK (side IN ('long_hydroxide', 'short_hydroxide')),
    lots INTEGER NOT NULL,
    hydroxide_price REAL NOT NULL,
    carbonate_price REAL NOT NULL,
    lce REAL NOT NULL,
    pnl REAL,
    fees REAL NOT NULL DEFAULT 0
);
```

`ts` is timezone-aware ISO8601 from the engine clock, in UTC.
`ticks.hydroxide_symbol` and `ticks.carbonate_symbol` are the configured
symbols. `orders.symbol` is the tradable month when the config uses a
`KQ.m@` main contract.

`leg` is `hydroxide` or `carbonate`. `direction` is `BUY` or `SELL`.
`offset` is `OPEN` or `CLOSE`. `status` is `filled`, `partial`, `rejected`,
or `working`. `orders.price` is null for a market order. `trades.pnl` is
null for `open` and required for `close`. `trades.event` is `open` or
`close`. `trades.side` is `long_hydroxide` or `short_hydroxide`.
`trades.fees` is the fee for that row's event. It is the last column.
Older files gain it on startup; see Trading fees.

There is no extra id column on `ticks`. The dashboard selects trade columns
by name through `pnl`, so the extra `fees` column does not change that
read. Do not reorder the columns in front of `fees`.

## Layout

| Module | Role |
| --- | --- |
| `eagle/__main__.py` | CLI |
| `eagle/config.py` | YAML load and validation |
| `eagle/strategy.py` | LCE, state machine, leg orders, gross PnL. No TqSdk |
| `eagle/fees.py` | Per-leg fees, Beijing same-day close, net PnL. No TqSdk |
| `eagle/execution.py` | Live guard, paper fills, TqSdk order send/wait |
| `eagle/slippage.py` | Slippage prices and the sequential open/close flow |
| `eagle/market.py` | Tradable-symbol rule and TqSdk quotes |
| `eagle/engine.py` | One poll wired to storage, idle outside GFEX sessions |
| `eagle/sessions.py` | Beijing session clock (`is_open`, `next_open`) |
| `eagle/storage.py` | The sqlite contract |

Tests in `tests/backend` cover the state machine, LCE, config, the live
guard, GFEX session hours, the schema, the slippage order flow, and a
scripted market. They do not log in to TqSdk.
The paper executor used there fills at the decision last price. It is not
a second market-data source. The process started with `python -m eagle`
always uses TqSdk for quotes and orders.

## Dashboard data contract

This is the multi-pair contract. Implement it under this text. Names,
signatures, column lists, and SQL in this section stay as written.
`eagle/dashboard/**`, dashboard tests, and dashboard fixtures stay
unchanged: the dashboard slice reads this contract later. The engine
database uses the schema below. `eagle/dashboard/fixtures/seed.db` is not
part of that database and is not rewritten here.

One sqlite file, `storage.db_path`, holds every pair. One `TqApi` session
subscribes to every leg. Each pair has its own ratio, position, and
session clock. Live guards stay process-wide.

### Pair list

The dashboard and the engine read the same YAML file (`--config`, default
`config.yaml`). The pair list is the top-level key `contract_pairs`, a
non-empty list, in file order. That order is the order both sides show.

`load_config` in `eagle/config.py` requires `contract_pairs` and rejects a
file that still has `contracts`, `lce`, top-level `lots`, or top-level
`fees`. Those keys are unknown. `KQ.m@...` remains a valid leg symbol.
`load_config` still pops `dashboard` and ignores it. `order_type` stays
top-level (`market` or `limit`, default `limit`) and applies to every pair.
`order_wait_s` (default 2, must be > 0) and `slippage_ticks` (default 2,
integer >= 0) are top-level too and apply to every pair.

The dashboard loads pairs with this function in `eagle/config.py`. It does
not go through `load_config`, so it does not need `tqsdk` or `broker`.

```python
def load_contract_pairs(path: str | Path) -> tuple[ContractPair, ...]:
```

A missing file, invalid YAML, or an invalid pair raises `ConfigError`.
Unknown top-level keys are ignored here. Top-level `sessions`, when the
key is present, is validated even if every pair has its own block.
`storage.db_path` and `dashboard.poll_interval_seconds` stay the
dashboard's own read. Relative `storage.db_path` still resolves against
the directory that contains the config file. The dashboard does not read
`lce`, `contracts`, top-level `lots`, or top-level `fees`. Chart
thresholds come from `price_ratio` on each pair.

`ContractPair`, `ContractLeg`, `LegFees`, and `PriceRatio` are frozen
dataclasses in `eagle/config.py`. `sessions` is the existing
`SessionsConfig` from `eagle/sessions.py`. `load_config` puts the same
tuple on `Config.contract_pairs` and drops `hydroxide_symbol`,
`carbonate_symbol`, `lots`, `open_low`, `open_high`, `close_target`, and
`close_tolerance` from `Config`.

| Field | Config path | Rule |
| --- | --- | --- |
| `name` | `contract_pairs[].name` | Non-empty string after `strip`. Internal spaces stay. The stripped value is the pair key. |
| `leading_leg.symbol` | `contract_pairs[].leading_leg.symbol` | Non-empty string after `strip`. `KQ.m@...` allowed. |
| `leading_leg.lots` | `contract_pairs[].leading_leg.lots` | Integer `>= 1`. A boolean is rejected. |
| `leading_leg.fees.mode` | `contract_pairs[].leading_leg.fees.mode` | `fixed` or `rate`. |
| `leading_leg.fees.lot_size` | `contract_pairs[].leading_leg.fees.lot_size` | Finite number `> 0`. |
| `leading_leg.fees.tick_size` | `contract_pairs[].leading_leg.fees.tick_size` | Finite number `> 0`. Held on `LegFees` only. |
| `leading_leg.fees.open` | `contract_pairs[].leading_leg.fees.open` | Finite number `>= 0`. |
| `leading_leg.fees.close_today` | `contract_pairs[].leading_leg.fees.close_today` | Finite number `>= 0`. |
| `leading_leg.fees.close_overnight` | `contract_pairs[].leading_leg.fees.close_overnight` | Finite number `>= 0`. |
| `trailing_leg.*` | `contract_pairs[].trailing_leg.*` | Same fields and rules as `leading_leg`. |
| `price_ratio.open_low` | `contract_pairs[].price_ratio.open_low` | Finite number `> 0`. |
| `price_ratio.open_high` | `contract_pairs[].price_ratio.open_high` | Finite number, and `> open_low`. |
| `price_ratio.close_target` | `contract_pairs[].price_ratio.close_target` | Finite number `> 0`. It does not have to sit between the opens. |
| `price_ratio.close_tolerance` | `contract_pairs[].price_ratio.close_tolerance` | Finite number `>= 0`. |
| `sessions` | `contract_pairs[].sessions` | Optional. Same shape as top-level `sessions`. |

`tick_size` is parsed onto the leg and kept in memory. No table stores it.
Limit prices ignore it.

Within one pair the two symbols differ. Across the whole list a symbol
string appears once. Comparison is the stripped string. `KQ.m@GFEX.li` and
`GFEX.li2706` are different strings and both are allowed. Startup does not
resolve `underlying_symbol`.

Omitting a pair's `sessions` key uses the top-level `sessions` object when
that key exists, otherwise `SessionsConfig()` (enforce true,
`Asia/Shanghai`, Monday–Friday, the three GFEX day windows). A pair
`sessions` mapping is its own schedule. Omitted fields inside that mapping
take those `SessionsConfig` defaults, not the top-level values. A night
window that should stand alone is listed by itself. `sessions: null` on
either level is an error.

These `ConfigError` messages are fixed:

| Condition | Message |
| --- | --- |
| `contract_pairs` absent | `missing contract_pairs` |
| not a list | `contract_pairs must be a list` |
| empty list | `contract_pairs must not be empty` |
| blank name at index `i` | `contract_pairs[i].name must be a non-empty string` |
| duplicate stripped name | `duplicate contract pair name: {name}` |
| `open_low >= open_high` | `contract_pairs[{name}].price_ratio.open_high must be greater than open_low` |
| lots not an integer | `contract_pairs[{name}].leading_leg.lots must be an integer` (or `trailing_leg`) |
| lots `< 1` | `contract_pairs[{name}].leading_leg.lots must be >= 1` (or `trailing_leg`) |
| same symbol on both legs | `contract_pairs[{name}].leading_leg.symbol and trailing_leg.symbol must be different` |
| symbol reused | `duplicate symbol: {symbol}` |
| dropped or other unknown engine keys | `config has unknown keys: {sorted names joined by ', '}` |

Other pair errors name the full dotted path and the reason. `load_config`
is what reports unknown top-level keys. `load_contract_pairs` does not.

Shape, with the lithium history key and a second pair that shows unequal
lots and a window that crosses midnight:

```yaml
contract_pairs:
  - name: "lithium hydroxide / lithium carbonate"
    leading_leg:
      symbol: "KQ.m@GFEX.li"
      lots: 2
      fees:
        mode: rate
        lot_size: 1
        tick_size: 1
        open: 0.0004
        close_today: 0.0
        close_overnight: 0.0004
    trailing_leg:
      symbol: "KQ.m@GFEX.lc"
      lots: 2
      fees:
        mode: rate
        lot_size: 1
        tick_size: 1
        open: 0.0004
        close_today: 0.0
        close_overnight: 0.0004
    price_ratio:
      open_low: 0.85
      open_high: 0.95
      close_target: 0.90
      close_tolerance: 0.002
  - name: "example overnight pair"
    leading_leg:
      symbol: "KQ.m@EXCHANGE.lead"
      lots: 1
      fees:
        mode: fixed
        lot_size: 1000
        tick_size: 0.02
        open: 10
        close_today: 0
        close_overnight: 10
    trailing_leg:
      symbol: "KQ.m@EXCHANGE.trail"
      lots: 2
      fees:
        mode: fixed
        lot_size: 15
        tick_size: 1
        open: 5
        close_today: 0
        close_overnight: 5
    price_ratio:
      open_low: 0.85
      open_high: 0.95
      close_target: 0.90
      close_tolerance: 0.002
    sessions:
      enforce: true
      timezone: "Asia/Shanghai"
      weekdays: [mon, tue, wed, thu, fri]
      sessions:
        - start: "21:00:00"
          end: "02:30:00"
```

`tick_size: 1` on the lithium pair is a placeholder in this shape. The
loader stores the configured number and pricing does not read it. The
second pair's symbols are placeholders for unequal lots and a midnight
window. A real symbol such as `KQ.m@SHFE.au` is a normal leg symbol.

#### Sessions that cross midnight

`SessionWindow` allows `start > end`. That window belongs to the weekday
on which it starts. `start == end` is rejected (`start must not equal
end`). Bounds stay inclusive. A window listed for `fri` as
`21:00:00`–`02:30:00` is open from Friday 21:00:00 through Saturday
02:30:00. Saturday does not have to be in `weekdays`. Saturday 21:00 is
closed unless `sat` is listed. Monday 00:30 is closed: the previous
calendar day is Sunday, and the Monday window has not started.

`is_open` converts a timezone-aware UTC instant into `sessions.timezone`
and rejects a naive datetime. For each window:

- `start <= end`: open when today's weekday is listed and `start <= clock <= end`.
- `start > end`: open when today's weekday is listed and `clock >= start`, or when yesterday's weekday is listed and `clock <= end`.

`next_open` is the next `start` on a listed weekday, strictly after the
instant, as timezone-aware UTC. The morning half is not a start. An
instant already inside a window, including Saturday 01:00 of a Friday
night window, returns the following start. The search horizon stays 8
days.

Overlap uses inclusive ranges on the clock. An overnight window is
`[start, 23:59:59]` plus `[00:00:00, end]`. Two ranges overlap when they
share a second, including a shared endpoint. The day windows
`09:00:01`–`10:14:59`, `10:30:01`–`11:29:59`, and `13:30:01`–`14:59:59`
do not overlap `21:00:00`–`02:30:00`. A window that starts at `02:30:00`
does overlap that night window.

Each pair is gated on its resolved schedule. While a pair is closed the
engine writes no tick, no order, and no trade for it. Other pairs
continue. The process sleeps only when every enforced pair is closed. It
wakes at the soonest `next_open`, and at least every 60 seconds, and the
idle line still contains `idle outside GFEX session` plus the pair name.
`--ignore-sessions` turns enforcement off for every pair in sim and
backtest. Live mode refuses that flag, refuses a resolved `enforce: false`
on any pair, and exits nonzero before connect.

### Pair key

The key is `ContractPair.name` after `strip`. It is stored in the `pair`
column and bound as `:pair`. Match is exact and case-sensitive.
`Gold` and `gold` are different keys. The dashboard and the engine use
that string only. They do not join on symbols.

Migrated rows are tagged with this exact value, spaces included:

```text
lithium hydroxide / lithium carbonate
```

A config pair with that name is the continuation of the pre-migration
lithium book. Any other name does not see those rows.

### Schema

Fresh databases are created with the DDL below. `Storage` then runs the
migration. There is no `positions` table. Current position is derived
from `trades`. `fills` has no `pair` column. Its pair is `orders.pair`
through `order_id`. `orders.pair` is required because `leg` is only
`leading` or `trailing`.

`ts` is timezone-aware ISO8601 UTC from the engine clock, the same
`datetime.isoformat()` value as today. Readers select columns by name.
`trades.fees` stays `REAL NOT NULL DEFAULT 0` and stays the last column.
`trades.pnl` stays the column immediately before `fees`, nullable.

```sql
CREATE TABLE ticks (
    ts TEXT NOT NULL,
    pair TEXT NOT NULL,
    leading_symbol TEXT NOT NULL,
    trailing_symbol TEXT NOT NULL,
    leading_price REAL NOT NULL,
    trailing_price REAL NOT NULL,
    ratio REAL NOT NULL
);

CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    pair TEXT NOT NULL,
    leg TEXT NOT NULL CHECK (leg IN ('leading', 'trailing')),
    symbol TEXT NOT NULL,
    direction TEXT NOT NULL,
    offset TEXT NOT NULL,
    volume INTEGER NOT NULL,
    price REAL,
    status TEXT NOT NULL
);

CREATE TABLE fills (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    ts TEXT NOT NULL,
    symbol TEXT NOT NULL,
    price REAL NOT NULL,
    volume INTEGER NOT NULL
);

CREATE TABLE trades (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    pair TEXT NOT NULL,
    event TEXT NOT NULL CHECK (event IN ('open', 'close')),
    side TEXT NOT NULL CHECK (side IN ('long_leading', 'short_leading')),
    leading_lots INTEGER NOT NULL,
    trailing_lots INTEGER NOT NULL,
    leading_price REAL NOT NULL,
    trailing_price REAL NOT NULL,
    ratio REAL NOT NULL,
    pnl REAL,
    fees REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_ticks_pair_ts ON ticks (pair, ts);
CREATE INDEX IF NOT EXISTS idx_trades_pair_id ON trades (pair, id);
CREATE INDEX IF NOT EXISTS idx_orders_pair_id ON orders (pair, id);
```

`ticks.leading_symbol` and `ticks.trailing_symbol` are the configured
quote symbols, including a `KQ.m@` symbol. `orders.symbol` is the
tradable month when the config uses `KQ.m@`, and the configured symbol
otherwise. `orders.volume` is that leg's lots. `direction` is `BUY` or
`SELL`. `offset` is `OPEN` or `CLOSE`. `status` is `filled`, `partial`,
`rejected`, or `working`. `orders.price` is null for a market order.
`trades.pnl` is null on `open` and required on `close`. `trades.fees` is
the fee for that row's event.

Column order is the DDL order. `PRAGMA table_info` after startup matches
it. These index names are created on every open.

#### Migration

Migration is idempotent and keeps rows. It runs inside `Storage` after
`CREATE TABLE IF NOT EXISTS`, in one transaction, with
`PRAGMA foreign_keys=OFF` before `BEGIN` and `ON` after `COMMIT`. A
leftover `ticks_new`, `orders_new`, or `trades_new` from a crashed attempt
is dropped at the start of that transaction.

Recognize a table by its column-name list, in order:

| Table | Already migrated | Pre-migration |
| --- | --- | --- |
| `ticks` | `ts`, `pair`, `leading_symbol`, `trailing_symbol`, `leading_price`, `trailing_price`, `ratio` | `ts`, `hydroxide_symbol`, `carbonate_symbol`, `hydroxide_price`, `carbonate_price`, `lce` |
| `orders` | `id`, `ts`, `pair`, `leg`, `symbol`, `direction`, `offset`, `volume`, `price`, `status` | `id`, `ts`, `leg`, `symbol`, `direction`, `offset`, `volume`, `price`, `status` |
| `trades` | `id`, `ts`, `pair`, `event`, `side`, `leading_lots`, `trailing_lots`, `leading_price`, `trailing_price`, `ratio`, `pnl`, `fees` | `id`, `ts`, `event`, `side`, `lots`, `hydroxide_price`, `carbonate_price`, `lce`, `pnl`, and the same list with `fees` last |
| `fills` | `id`, `order_id`, `ts`, `symbol`, `price`, `volume` | same list; do not rebuild |

A migrated table is left alone. A pre-migration table is rebuilt into
`*_new`, then the old table is dropped and the new one renamed. Any other
column list raises `StorageError` with the table name and the names
found. `fills` that do not match raise the same way. The second startup
sees the new lists and writes nothing.

Copy rules:

- Every row is copied. `orders.id` and `trades.id` stay the same so
  `fills.order_id` still matches. Tick timestamps and prices are copied
  unchanged. `lce` is copied into `ratio` and is not recomputed.
- `pair` on every copied row is `lithium hydroxide / lithium carbonate`.
  The constant is `LEGACY_PAIR_NAME` in `eagle/storage.py`.
- `hydroxide_symbol` → `leading_symbol`, `carbonate_symbol` →
  `trailing_symbol`, `hydroxide_price` → `leading_price`,
  `carbonate_price` → `trailing_price`.
- `lots` is copied into both `leading_lots` and `trailing_lots`.
- `long_hydroxide` → `long_leading`, `short_hydroxide` → `short_leading`.
  Any other `side` raises `StorageError` (`trades row {id} has unknown side {side}`) before commit.
- `hydroxide` → `leading`, `carbonate` → `trailing`. Any other `leg`
  raises `StorageError` (`orders row {id} has unknown leg {leg}`) before commit.
- A pre-fees `trades` table copies `fees` as `0`. Stored `pnl` is copied
  and not recomputed.

Indexes are created with `IF NOT EXISTS` after the rebuild, on a fresh
database as well.

`Storage.open_position(pair: str) -> StoredPosition | None` replays one
pair. `StoredPosition` fields are `pair`, `side`, `leading_lots`,
`trailing_lots`, `leading_price`, `trailing_price`, `ratio`, `ts`,
`fees`. There is no zero-argument `open_position`. The walk is `ORDER BY id`
for that pair. A second `open` before a `close`, a `close` while flat, or
a `close` whose `side` differs from the open raises `StorageError`. The
returned object is the unmatched open. `None` means flat.

### Queries

Bind `:pair` to `ContractPair.name`. One dict entry covers every `:pair`
in the statement. Do not interpolate the name into the SQL text.

(a) Recent ticks. Full append-only history for that pair, oldest first.
The last row is the latest stored poll. Do not add a default `LIMIT`.

```sql
SELECT ts, pair, leading_symbol, trailing_symbol, leading_price, trailing_price, ratio
FROM ticks
WHERE pair = :pair
ORDER BY ts ASC;
```

(b) Trades for that pair, oldest first.

```sql
SELECT id, ts, pair, event, side, leading_lots, trailing_lots,
       leading_price, trailing_price, ratio, pnl, fees
FROM trades
WHERE pair = :pair
ORDER BY ts ASC, id ASC;
```

The `pair` predicate stays. Optional filters are extra `AND` clauses:

| Filter | Clause |
| --- | --- |
| inclusive Beijing start date `YYYY-MM-DD` | `beijing_date(ts) >= :start` |
| inclusive Beijing end date `YYYY-MM-DD` | `beijing_date(ts) <= :end` |
| full timestamp start | `ts >= :start` |
| full timestamp end | `ts <= :end` |
| side | `side = :side` with `long_leading` or `short_leading` |
| event | `event = :event` with `open` or `close` |

`beijing_date` is the function the dashboard registers on its read-only
connection. The engine does not create it. A date is `YYYY-MM-DD`.
Anything else is a timestamp compare on the stored `ts` text.

(c) Current position for that pair. No positions table. The row is the
open trade after the latest close, or no row when the pair is flat.
Entry prices, lots, side, ratio, timestamp, and open fees are the columns
on that open row.

```sql
SELECT id, ts, pair, side, leading_lots, trailing_lots,
       leading_price, trailing_price, ratio, fees
FROM trades
WHERE pair = :pair
  AND event = 'open'
  AND id > IFNULL(
        (SELECT MAX(id) FROM trades WHERE pair = :pair AND event = 'close'),
        0
      )
ORDER BY id DESC
LIMIT 1;
```

No row means flat. The dashboard uses this statement and does not raise
when the log is corrupt. `Storage.open_position(pair)` is the writer-side
replay and does raise. On a well-formed log both return the same open, or
both report flat.

Orders for a pair, when a reader needs them:

```sql
SELECT id, ts, pair, leg, symbol, direction, offset, volume, price, status
FROM orders
WHERE pair = :pair
ORDER BY id ASC;
```

### Values the engine writes

`ratio` is leading last / trailing last. A missing, non-positive, or
non-finite last on either leg skips that pair for that poll. No tick is
written. Other pairs still run. The stored `ratio` is the float of that
decimal ratio, the same conversion today's `lce` column uses. Threshold
checks stay on the decimal values, so a tolerance of `0.002` includes a
ratio of `0.902`.

| Position | Condition | Action |
| --- | --- | --- |
| flat | `ratio < open_low` | Buy leading, sell trailing (`long_leading`) |
| flat | `ratio > open_high` | Sell leading, buy trailing (`short_leading`) |
| flat | otherwise | Hold |
| long or short | `abs(ratio - close_target) <= close_tolerance` | Close both legs |
| long or short | otherwise | Hold |

Equality at `open_low` or `open_high` does not open. Equality at the
tolerance does close. An open signal while that pair is already open does
not add and does not flip. One poll does one thing per pair. Pairs do not
share a position. The close uses `leading_lots` and `trailing_lots` from
the open row when the config lots have since changed.

`long_leading` close is sell leading and buy trailing. `short_leading`
close is the opposite. The paper path sends `OPEN` and `CLOSE`. On the Tq
path GFEX stays on `CLOSE`. SHFE and INE split `CLOSETODAY` and `CLOSE` as
described in Slippage order flow.

Per leg, at the price stored on that trade row:

```text
fixed: lots * fee_per_lot
rate:  lots * price * lot_size * rate
```

`trades.fees` is the sum of the two legs for that event. The open row
stores its open fees and a null `pnl`. The close row stores its close
fees. Same-day is still the Beijing calendar date of the two timestamps,
through `Asia/Shanghai`. A Friday 21:00 open and a Saturday 02:00 close
are different Beijing dates and pay `close_overnight`. The session's
start weekday does not choose the fee.

Gross PnL uses each leg's lots from the open row and each leg's
`lot_size` from the pair config loaded in that process at close time.
Open fees subtracted on the close are the amount stored on the open row.

```text
long_leading:
  (exit_leading - entry_leading) * leading_lots * leading_lot_size
  + (entry_trailing - exit_trailing) * trailing_lots * trailing_lot_size
short_leading:
  (entry_leading - exit_leading) * leading_lots * leading_lot_size
  + (exit_trailing - entry_trailing) * trailing_lots * trailing_lot_size
net: gross - open fees - close fees
```

Paper trade-row prices are the last prices that produced the signal,
because a paper fill is that last price. On the Tq slippage path the
trade-row prices are the volume-weighted fill prices, and fees and close
pnl use those prices. `ratio` stays the decision ratio from last prices.
`fills` stores each execution print. A limit price is the order row's
price; it does not replace the trade-row price unless the fill actually
traded there.

Paper limit pricing is per leg. `BUY` uses `ask_price1`. `SELL` uses
`bid_price1`. If that side is missing, non-finite, or not positive, the
paper limit is the last price and the log warns with the pair name, the
symbol, and the side (`BUY`/`ask` or `SELL`/`bid`). The Tq path adds
`slippage_ticks` and follows Slippage order flow. `order_type: market`
sends no price.

Restart reads each pair's trade log and will not open a second position
when that pair's last trade is an unmatched open. It does not ask the
broker.

Decision, skip, order, and idle log lines include the pair name as
`pair={name}` with the exact key. The idle line still contains
`idle outside GFEX session`.

Live orders still require `mode: live`, `live_trading_confirmed: true`,
and a terminal startup line that is exactly `YES`. Anything else uses
`TqSim`. Placeholder credentials are still rejected when live is armed.
Passwords are not logged.

Sim and backtest write this same schema. One shared poll interval
(`market.poll_interval_seconds`) waits once, then each open pair is
evaluated from the quotes already subscribed.

### Dashboard imports that stay

`eagle/dashboard/seed.py` and `tests/dashboard` import the names below.
This slice does not change that package, so these signatures stay and
keep the hydroxide/carbonate behavior. New per-leg math is separate
functions. The engine path uses the new ones.

```python
def example_fees() -> FeesConfig: ...


def spread_fees(
    fees: FeesConfig,
    kind: str,
    lots: int,
    hydroxide_price: float,
    carbonate_price: float,
) -> float: ...


def trade_pnl(
    side: str,
    lots: int,
    entry_hydroxide: float,
    entry_carbonate: float,
    exit_hydroxide: float,
    exit_carbonate: float,
) -> float: ...
```

`example_fees` still returns `FeesConfig` with `hydroxide` and
`carbonate`, each `mode='rate'`, `lot_size=1`, `open=0.0004`,
`close_today=0.0`, `close_overnight=0.0004`. `spread_fees` still sums
those two legs at one shared `lots`. `trade_pnl` still accepts
`long_hydroxide` and `short_hydroxide` and still multiplies the price
difference by that shared `lots` with an implicit lot size of 1.
`close_fee_kind` and `net_pnl` stay as they are.

The new engine helpers, also fixed:

```python
LONG_LEADING = "long_leading"
SHORT_LEADING = "short_leading"


def price_ratio(leading_price: float, trailing_price: float) -> Decimal: ...


def pair_pnl(
    side: str,
    leading_lots: int,
    trailing_lots: int,
    leading_lot_size: float,
    trailing_lot_size: float,
    entry_leading: float,
    entry_trailing: float,
    exit_leading: float,
    exit_trailing: float,
) -> float: ...


def pair_fees(
    leading: LegFees,
    trailing: LegFees,
    kind: str,
    leading_lots: int,
    trailing_lots: int,
    leading_price: float,
    trailing_price: float,
) -> float: ...
```

`price_ratio` is leading / trailing and rejects a non-positive or
non-finite price. `pair_pnl` implements the gross formula above for
`long_leading` and `short_leading`. `pair_fees` sums `leg_fee` for each
leg at that leg's lots, price, and `LegFees`. `kind` remains `open`,
`close_today`, or `close_overnight`.
