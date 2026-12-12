# Dashboard charts

The hydroxide, carbonate, and LCE charts use the same x layout.

Points are drawn at indexes `0 .. n-1` in `ts` order. That axis is the point sequence, so a GFEX close does not leave empty space. The 10:15–10:30 break, the midday break, overnight, and weekends sit out of the series: the last point before a close and the first point after it are neighbors, and the line connects them. The x-axis line, ticks, and tick labels are hidden. The y-axis stays.

Hover text is formatted in Python and stored on the trace as `customdata`. Plotly prints that string and the y value (prices with a thousands separator and two decimals, LCE with six decimals). It does not format the timestamp in the browser.

The LCE chart labels `open_low`, `close_target`, and `open_high` with the threshold at four decimal places: `0.85` is `0.8500`, `0.9` is `0.9000`, and `0.95` is `0.9500`. The caption under the title uses the same four decimals. The lines stay at the raw threshold values.

## Timestamps

The engine stores `ts` as `datetime.isoformat()` of a timezone-aware UTC clock, for example `2026-12-08T02:00:00+00:00` (`eagle.engine.Engine._timestamp`). A trailing `Z` is the same UTC instant. A string with no offset is read as UTC, not as the machine's local zone. Conversion uses `zoneinfo.ZoneInfo("Asia/Shanghai")`, which is UTC+8 all year, and the label is `YYYY-MM-DD HH:MM:SS Beijing (UTC+8)`.

`2026-12-10T18:30:00Z` is shown as `2026-12-11 02:30:00 Beijing (UTC+8)`.

An open or close marker is drawn at the index of the tick with the same instant, including when one side of the pair is `Z` and the other is `+00:00`.

The committed seed uses that UTC form. Its ticks are Beijing session times on Monday 2026-03-02 and Tuesday 2026-03-03, and it omits the 10:15 break, lunch, and the overnight close.

## Trades table

The table uses the same `format_beijing` label as chart hover. `lce` is six decimal places. `fees` and `pnl` are two decimal places. `fees` is the amount stored on that row. `pnl` is the stored net value, and open rows leave it blank. The date-range filter keeps rows whose Beijing (`Asia/Shanghai`) calendar date falls in the inclusive start and end. Either bound may be empty. The comparison runs in the dashboard process and does not use the host or browser timezone. CSV export is that same filtered view, so it follows the Beijing day as well. Side and event filters compare stored values and do not use a date. Column details are in `docs/dashboard.md`.
