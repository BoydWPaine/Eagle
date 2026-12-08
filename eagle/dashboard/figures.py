"""Plotly figures for the Eagle dashboard.

Charts take frames from the data layer. They do not open the database.
"""

from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go

# Open long_hydroxide, open short_hydroxide, and close are distinct on every chart.
_MARKERS = (
    ("open", "long_hydroxide", "open long_hydroxide", "triangle-up", "green"),
    ("open", "short_hydroxide", "open short_hydroxide", "triangle-down", "red"),
    ("close", None, "close", "x", "black"),
)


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
    if ticks.empty:
        x_values: list[object] = []
        y_values: list[object] = []
    else:
        x_values = ticks["ts"].tolist()
        y_values = ticks[y].tolist()
    fig.add_trace(
        go.Scatter(
            x=x_values,
            y=y_values,
            mode="lines",
            name=y,
            line={"color": color, "width": 2},
        )
    )
    _add_trade_markers(fig, trades, y)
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
        hovermode="x unified",
        uirevision="eagle",
        font={"family": "Inter, Segoe UI, sans-serif", "size": 12},
    )
    fig.update_xaxes(showgrid=True, title_text=None)
    fig.update_yaxes(showgrid=True, title_text=None)
    return fig


def _add_trade_markers(fig: go.Figure, trades: pd.DataFrame, y: str) -> None:
    if trades.empty:
        return
    for event, side, name, symbol, color in _MARKERS:
        mask = trades["event"] == event
        if side is not None:
            mask = mask & (trades["side"] == side)
        subset = trades.loc[mask]
        if subset.empty:
            continue
        fig.add_trace(
            go.Scatter(
                x=subset["ts"].tolist(),
                y=subset[y].tolist(),
                mode="markers",
                name=name,
                marker={
                    "symbol": symbol,
                    "color": color,
                    "size": 14,
                    "line": {"width": 1, "color": color},
                },
            )
        )
