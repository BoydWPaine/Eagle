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
close is the opposite. Offsets are `OPEN` and `CLOSE`. GFEX does not use
`CLOSETODAY`.

Open trade PnL is null. Close PnL stored on the row is net of fees.
Gross spread PnL, in CNY and with no slippage, is:

```text
long:  ((exit_h - entry_h) + (entry_c - exit_c)) * lots
short: ((entry_h - exit_h) + (exit_c - entry_c)) * lots
net:   gross - open fees - close fees
```

Entry and exit prices on the trade row are the last prices that produced
the signal. `fills` stores the execution prices separately. On the paper
executor those two prices match. A live fill can differ. Fee amounts use
those same trade-row prices. A limit order's bid or ask does not replace
them. See Trading fees and Orders.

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

`order_type: limit` crosses the spread. Each leg is priced on its own:

| Direction | Limit price |
| --- | --- |
| BUY | current `ask_price1` |
| SELL | current `bid_price1` |

If that side is missing, not a finite number, or not positive, the limit
price is the last price and the log records a warning that names the symbol
and the side (`BUY`/`ask` or `SELL`/`bid`).

`order_type: market` sends no price (`limit_price=None`). In current TqSdk
that is `price_type=ANY`. The library rejects that form for CFFEX, SHFE,
INE, SSE, SZSE, and DCE options. GFEX is not in that reject list, and the
GFEX hydroxide notice says the contract supports 市价指令. The published
TqSdk advanced-order table does not mention GFEX; the code path above is
what Eagle relies on. The default in `config.example.yaml` is `limit`.

Sim and backtest have no live book. Those quotes use a bid 10 below the last
price and an ask 10 above it, and a limit order uses that book. Live quotes
use TqSdk `bid_price1` and `ask_price1`.

The order row's `price` is that limit price, or null for a market order.
When a live fill has volume but no trade price, the stored fill uses this
same limit price, then the last price if the order had no limit. Trade-row
prices and fee math stay on the last prices. The paper executor fills at
those last prices too.

Orders still working after 15 seconds are cancelled. If either leg is not
fully filled, the position does not change and Eagle does not send a
flattening order. A partial spread can be left at the broker. The log line
is `legs were not all filled`.

Restart reads the trade log and will not open a second position when the
last trade is an unmatched open. It does not ask the broker for positions.
A crash after TqSdk accepted an order and before the trade row was committed
can leave a live order that this log does not know about.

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
| `sessions.enforce` | `true` |
| `sessions.timezone` | `Asia/Shanghai` |
| `sessions.weekdays` | `mon`, `tue`, `wed`, `thu`, `fri` |
| `sessions.sessions` | the three GFEX windows above |

`mode` is `sim` or `live`. `order_type` is `market` or `limit`. `lots` is an
integer >= 1. `lce.open_high` must be greater than `lce.open_low`. The two
contract symbols must differ. `broker.broker_id` is the TqSdk futures-company
name, for example `H海通期货`, not a number.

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
| `eagle/execution.py` | Live guard, paper fills, TqSdk orders |
| `eagle/market.py` | Tradable-symbol rule and TqSdk quotes |
| `eagle/engine.py` | One poll wired to storage, idle outside GFEX sessions |
| `eagle/sessions.py` | Beijing session clock (`is_open`, `next_open`) |
| `eagle/storage.py` | The sqlite contract |

Tests in `tests/backend` cover the state machine, LCE, config, the live
guard, GFEX session hours, the schema, and a scripted market. They do not log in to TqSdk.
The paper executor used there fills at the decision last price. It is not
a second market-data source. The process started with `python -m eagle`
always uses TqSdk for quotes and orders.
