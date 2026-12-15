# Dashboard

The page has one tab per `contract_pairs` entry, in file order. The tab label is `ContractPair.name`. Switching tabs swaps the price-ratio chart, the current status, and the trades table. Filters and CSV export apply only to the tab's pair.

Pairs, thresholds, and sessions come from `load_contract_pairs`. The dashboard reads `storage.db_path` and `dashboard.poll_interval_seconds` itself. It does not read `lce`, `contracts`, top-level `lots`, or top-level `fees`.

## Price ratio chart

Each tab draws that pair's `ratio` series. Points are at indexes `0 .. n-1` in `ts` order, so a closed session does not leave empty space. The 10:15–10:30 break, the midday break, a night gap, overnight, and weekends sit out of the series: the last point before a close and the first point after it are neighbors, and the line connects them. The x-axis line, ticks, and tick labels are hidden. The y-axis stays.

Hover text is formatted in Python and stored on the price-ratio trace as `customdata`. Plotly prints four lines and does not format the timestamp in the browser: the Beijing time (`customdata[0]`), the y value (the price ratio with six decimals), the leading leg (`customdata[1]`), and the trailing leg (`customdata[2]`). A leg line is that tick's symbol and its `leading_price` or `trailing_price`, with thousands separators and two decimal places (`GFEX.li2706 72,800.00`), the same format as the status panel's last price. A missing price is an em dash (`GFEX.li2706 —`) and is never `nan`. Each tab uses the symbols stored on that pair's ticks.

The chart draws `open_low`, `close_target`, and `open_high` from that pair's `price_ratio`. Each line is labeled with the name and the value at four decimal places: `0.85` is `0.8500`, `0.9` is `0.9000`, and `0.95` is `0.9500`. The caption under the tab uses the same four decimals. The lines stay at the raw threshold values.

Trade markers sit on the tick with the same instant. A green triangle-up is `open` / `long_leading`, a red triangle-down is `open` / `short_leading`, and a black X is `close`. The chart uses every trade for the pair. Table filters do not hide markers.

## Status

Each tab shows the latest stored quote for that pair: leading symbol and last price, trailing symbol and last price, and the current price ratio to six decimals. Position is `flat`, or `long_leading` / `short_leading` with that open row's leading and trailing lots. There is no positions table; the open row is the contract's current-position query. Session is `open` or `closed` from that pair's own schedule at the current UTC instant (`Asia/Shanghai` windows, including a window that crosses midnight). When the pair's `enforce` flag is off, the label still reports the clock and says enforcement is off.

## Timestamps

The engine stores `ts` as `datetime.isoformat()` of a timezone-aware UTC clock, for example `2026-12-08T02:00:00+00:00`. A trailing `Z` is the same UTC instant. A string with no offset is read as UTC, not as the machine's local zone. Conversion uses `zoneinfo.ZoneInfo("Asia/Shanghai")`, which is UTC+8 all year, and the label is `YYYY-MM-DD HH:MM:SS Beijing (UTC+8)`.

`2026-12-10T18:30:00Z` is shown as `2026-12-11 02:30:00 Beijing (UTC+8)`.

An open or close marker is drawn at the index of the tick with the same instant, including when one side of the pair is `Z` and the other is `+00:00`.

The committed seed uses that UTC form. The lithium pair's ticks are Beijing day-session times on Monday 2026-03-02 and Tuesday 2026-03-03, and that series omits the 10:15 break, lunch, and the overnight close. The gold pair's ticks cross those day-session breaks and the night session, including the midnight window.

## Trades table

The table is limited to the tab's pair. `ts` uses the same `format_beijing` label as chart hover. `ratio` is six decimal places. `fees` and `pnl` are two decimal places. `fees` is the amount stored on that row. `pnl` is the stored net value, and open rows leave it blank. `leading_lots` and `trailing_lots` are the lots stored on the row.

The date-range filter keeps rows whose Beijing (`Asia/Shanghai`) calendar date falls in the inclusive start and end. Either bound may be empty. The comparison runs in the dashboard process and does not use the host or browser timezone. Side (`long_leading` or `short_leading`) and event (`open` or `close`) compare stored values. CSV export is that same filtered view, so it follows the Beijing day and the tab's pair as well.
