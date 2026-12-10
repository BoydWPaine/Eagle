"""Plotly figures for the Eagle dashboard.

Charts take frames from the data layer. They do not open the database.
Points are placed at sequential indexes so a closed GFEX session does not
leave an empty stretch on the axis. Hover times are formatted here, in
Python, and passed through as text.
"""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.graph_objects as go

# Open long_hydroxide, open short_hydroxide, and close are distinct on every chart.
_MARKERS = (
    ("open", "long_hydroxide", "open long_hydroxide", "triangle-up", "green"),
    ("open", "short_hydroxide", "open short_hydroxide", "triangle-down", "red"),
    ("close", None, "close", "x", "black"),
)

# China Standard Time, no daylight-saving transition. The label always says UTC+8.
_BEIJING = ZoneInfo("Asia/Shanghai")
_HOVER_TEMPLATE = "%{customdata}<br>%{y}<extra></extra>"


def format_beijing(ts: object) -> str:
    """Format one stored ``ts`` as Beijing wall time.

    The engine writes ``datetime.isoformat()`` of a timezone-aware UTC clock,
    for example ``2026-12-08T02:00:00+00:00``. A trailing ``Z`` is that same
    UTC instant. A string with no offset is read as UTC, not as the host's
    local zone.
    """
    local = _parse_utc(ts).astimezone(_BEIJING)
    return local.strftime("%Y-%m-%d %H:%M:%S") + " Beijing (UTC+8)"


def hydroxide_figure(ticks: pd.DataFrame, trades: pd.DataFrame) -> go.Figure:
    return _price_figure(
        ticks,
        trades,
        y="hydroxide_price",
        color="#1f77b4",
    )


def carbonate_figure(ticks: pd.DataFrame, trades: pd.DataFrame) -> go.Figure:
    return _price_figure(
        ticks,
        trades,
        y="carbonate_price",
        color="#ff7f0e",
    )


def lce_figure(
    ticks: pd.DataFrame,
    trades: pd.DataFrame,
    *,
    open_low: float,
    close_target: float,
    open_high: float,
) -> go.Figure:
    return _price_figure(
        ticks,
        trades,
        y="lce",
        color="#9467bd",
        thresholds=(
            ("open_low", open_low, "green", "bottom left"),
            ("close_target", close_target, "#444444", "top left"),
            ("open_high", open_high, "red", "top right"),
        ),
    )


def _price_figure(
    ticks: pd.DataFrame,
    trades: pd.DataFrame,
    *,
    y: str,
    color: str,
    thresholds: tuple[tuple[str, float, str, str], ...] = (),
) -> go.Figure:
    fig = go.Figure()
    xs, ys, labels = _point_columns(ticks, y)
    fig.add_trace(
        go.Scatter(
            x=xs,
            y=ys,
            mode="lines",
            name=y,
            line={"color": color, "width": 2},
            connectgaps=True,
            customdata=labels,
            hovertemplate=_HOVER_TEMPLATE,
        )
    )
    _add_trade_markers(fig, ticks, trades, y)
    for label, value, line_color, position in thresholds:
        fig.add_hline(
            y=value,
            line_dash="dash",
            line_color=line_color,
            line_width=1.5,
            annotation_text=f"{label} {value:.2f}",
            annotation_position=position,
            annotation_font_size=11,
            annotation_font_color=line_color,
        )
    fig.update_layout(
        margin={"l": 56, "r": 16, "t": 28, "b": 56},
        legend={
            "orientation": "h",
            "yanchor": "top",
            "y": -0.18,
            "x": 0,
            "font": {"size": 11},
        },
        template="plotly_white",
        hovermode="closest",
        uirevision="eagle",
        font={"family": "Inter, Segoe UI, sans-serif", "size": 12},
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
    # Prices are yuan; LCE is a ratio. Hover prints the number, not an SI prefix.
    y_hover = ".6f" if y == "lce" else ",.2f"
    fig.update_yaxes(showgrid=True, title_text=None, hoverformat=y_hover)
    return fig


def _point_columns(ticks: pd.DataFrame, y: str) -> tuple[list[int], list[object], list[str]]:
    if ticks.empty:
        return [], [], []
    xs = list(range(len(ticks)))
    ys = ticks[y].tolist()
    labels = [format_beijing(ts) for ts in ticks["ts"].tolist()]
    return xs, ys, labels


def _parse_utc(ts: object) -> datetime:
    text = str(ts).strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _index_by_instant(ticks: pd.DataFrame) -> dict[datetime, int]:
    found: dict[datetime, int] = {}
    if ticks.empty:
        return found
    for position, ts in enumerate(ticks["ts"].tolist()):
        found.setdefault(_parse_utc(ts), position)
    return found


def _add_trade_markers(
    fig: go.Figure,
    ticks: pd.DataFrame,
    trades: pd.DataFrame,
    y: str,
) -> None:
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
            position = positions.get(_parse_utc(row.ts))
            if position is None:
                continue
            xs.append(position)
            ys.append(getattr(row, y))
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
                hovertemplate=_HOVER_TEMPLATE,
            )
        )
