"""Plotly figures for the Eagle dashboard.

Charts take frames from the data layer. They do not open the database.
Points are placed at sequential indexes so a closed session does not leave
an empty stretch on the axis. Hover times and leg prices are formatted here,
in Python, and passed through as text.
"""

from __future__ import annotations

import math
from datetime import datetime

import pandas as pd
import plotly.graph_objects as go

from eagle.dashboard.time import format_beijing, parse_utc
from eagle.strategy import DEFAULT_PERIOD_LONG, DEFAULT_PERIOD_SHORT

# Open long_leading, open short_leading, and close are distinct.
_MARKERS = (
    ("open", "long_leading", "open long_leading", "triangle-up", "green"),
    ("open", "short_leading", "open short_leading", "triangle-down", "red"),
    ("close", None, "close", "x", "black"),
)

PRICE_RATIO_LINE_COLOR = "#9467bd"
# Distinct from the purple price-ratio line and the green/red thresholds.
MA_SHORT_COLOR = "#1f77b4"
MA_LONG_COLOR = "#ff7f0e"

# Time, ratio (y, six decimals), leading leg, trailing leg.
_LINE_HOVER = "%{customdata[0]}<br>%{y}<br>%{customdata[1]}<br>%{customdata[2]}<extra></extra>"
_MARKER_HOVER = "%{customdata}<br>%{y}<extra></extra>"
_MISSING_PRICE = "—"


def format_threshold(value: float) -> str:
    """Print a price-ratio threshold with exactly four digits after the decimal.

    ``0.85`` is ``0.8500``, ``0.9`` is ``0.9000``, and ``0.95`` is ``0.9500``.
    The chart still draws the line at the raw value.
    """
    return f"{value:.4f}"


def format_leg_price(symbol: object, price: object) -> str:
    """One hover line: the leg symbol and its price.

    The price uses thousands separators and two decimal places, the same
    shape as the status panel (``72,800.00``). A missing price is an em
    dash, never ``nan``.
    """
    name = _symbol_text(symbol)
    amount = _price_text(price)
    if name:
        return f"{name} {amount}"
    return amount


def ratio_figure(
    ticks: pd.DataFrame,
    trades: pd.DataFrame,
    *,
    open_low: float,
    close_target: float,
    open_high: float,
    period_short: int = DEFAULT_PERIOD_SHORT,
    period_long: int = DEFAULT_PERIOD_LONG,
) -> go.Figure:
    """Price-ratio line for one pair, with moving averages and thresholds."""
    fig = go.Figure()
    xs, ys, labels = _point_columns(ticks)
    fig.add_trace(
        go.Scatter(
            x=xs,
            y=ys,
            mode="lines",
            name="price ratio",
            line={"color": PRICE_RATIO_LINE_COLOR, "width": 2},
            connectgaps=True,
            customdata=labels,
            hovertemplate=_LINE_HOVER,
        )
    )
    _add_moving_averages(
        fig,
        ticks,
        xs,
        period_short=period_short,
        period_long=period_long,
    )
    _add_trade_markers(fig, ticks, trades)
    thresholds = (
        ("open_low", open_low, "green", "bottom right"),
        ("close_target", close_target, "black", "top left"),
        ("open_high", open_high, "red", "top right"),
    )
    for label, value, line_color, position in thresholds:
        fig.add_hline(
            y=value,
            line_dash="dash",
            line_color=line_color,
            line_width=1.5,
            annotation_text=f"{label} {format_threshold(value)}",
            annotation_position=position,
            annotation_font_size=18,
            annotation_font_color=line_color,
        )
    fig.update_layout(
        height=640,
        margin={"l": 56, "r": 16, "t": 28, "b": 56},
        legend={
            "orientation": "h",
            "yanchor": "top",
            "y": -0.18,
            "x": 0,
            "font": {"size": 18},
        },
        template="plotly_white",
        hovermode="closest",
        uirevision="eagle",
        font={"family": "Inter, Segoe UI, sans-serif", "size": 18},
    )
    fig.update_xaxes(
        type="linear",
        showgrid=False,
        showline=False,
        showticklabels=False,
        ticks="",
        ticklen=0,
        mirror=False,
        zeroline=False,
        showspikes=False,
        title_text=None,
    )
    fig.update_yaxes(showgrid=True, title_text=None, hoverformat=".6f")
    return fig


def _add_moving_averages(
    fig: go.Figure,
    ticks: pd.DataFrame,
    xs: list[int],
    *,
    period_short: int,
    period_long: int,
) -> None:
    """Overlay SMA(period_short) and SMA(period_long) of the price ratio.

    Each average starts once ``period`` points exist (``min_periods=period``).
    Hover stays on the price-ratio line and the trade markers.
    """
    if not xs:
        return
    ratios = ticks["ratio"] if "ratio" in ticks.columns else pd.Series(dtype=float)
    for period, color in (
        (period_short, MA_SHORT_COLOR),
        (period_long, MA_LONG_COLOR),
    ):
        fig.add_trace(
            go.Scatter(
                x=xs,
                y=_sma(ratios, period),
                mode="lines",
                name=f"MA({period})",
                line={"color": color, "width": 2},
                hoverinfo="skip",
            )
        )


def _sma(ratios: pd.Series, period: int) -> list[float | None]:
    averaged = (
        pd.to_numeric(ratios, errors="coerce").rolling(window=period, min_periods=period).mean()
    )
    values: list[float | None] = []
    for value in averaged.tolist():
        if value is None:
            values.append(None)
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            values.append(None)
            continue
        values.append(number if math.isfinite(number) else None)
    return values


def _point_columns(ticks: pd.DataFrame) -> tuple[list[int], list[object], list[list[str]]]:
    if ticks.empty:
        return [], [], []
    count = len(ticks)
    xs = list(range(count))
    ys = ticks["ratio"].tolist()
    times = [format_beijing(ts) for ts in ticks["ts"].tolist()]
    leading = _values(ticks, "leading_symbol")
    leading_px = _values(ticks, "leading_price")
    trailing = _values(ticks, "trailing_symbol")
    trailing_px = _values(ticks, "trailing_price")
    labels = [
        [
            times[index],
            format_leg_price(leading[index], leading_px[index]),
            format_leg_price(trailing[index], trailing_px[index]),
        ]
        for index in range(count)
    ]
    return xs, ys, labels


def _values(frame: pd.DataFrame, column: str) -> list[object]:
    if column not in frame.columns:
        return [None] * len(frame)
    return frame[column].tolist()


def _symbol_text(value: object) -> str:
    if _missing(value):
        return ""
    text = str(value).strip()
    if not text or text.lower() == "nan":
        return ""
    return text


def _price_text(value: object) -> str:
    if _missing(value):
        return _MISSING_PRICE
    try:
        number = float(value)
    except (TypeError, ValueError):
        return _MISSING_PRICE
    if not math.isfinite(number):
        return _MISSING_PRICE
    return f"{number:,.2f}"


def _missing(value: object) -> bool:
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _index_by_instant(ticks: pd.DataFrame) -> dict[datetime, int]:
    found: dict[datetime, int] = {}
    if ticks.empty:
        return found
    for position, ts in enumerate(ticks["ts"].tolist()):
        found.setdefault(parse_utc(ts), position)
    return found


def _add_trade_markers(fig: go.Figure, ticks: pd.DataFrame, trades: pd.DataFrame) -> None:
    if trades.empty or ticks.empty:
        return
    positions = _index_by_instant(ticks)
    for event, side, name, symbol, color in _MARKERS:
        mask = trades["event"] == event
        if side is not None:
            mask = mask & (trades["side"] == side)
        subset = trades.loc[mask]
        if subset.empty:
            continue
        xs: list[int] = []
        ys: list[object] = []
        labels: list[str] = []
        for row in subset.itertuples(index=False):
            position = positions.get(parse_utc(row.ts))
            if position is None:
                continue
            xs.append(position)
            ys.append(row.ratio)
            labels.append(format_beijing(row.ts))
        if not xs:
            continue
        fig.add_trace(
            go.Scatter(
                x=xs,
                y=ys,
                mode="markers",
                name=name,
                marker={
                    "symbol": symbol,
                    "color": color,
                    "size": 14,
                    "line": {"width": 1, "color": color},
                },
                customdata=labels,
                hovertemplate=_MARKER_HOVER,
            )
        )
