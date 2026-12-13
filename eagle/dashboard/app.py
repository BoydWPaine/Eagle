"""Dash layout for the Eagle price-ratio dashboard.

One tab per contract pair, in config order. Data access stays in
``eagle.dashboard.data``. This module only builds the layout and asks that
layer for frames.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pandas as pd
from dash import MATCH, Dash, Input, Output, State, dash_table, dcc, html

from eagle.config import ContractPair
from eagle.dashboard.data import (
    TRADE_COLUMNS,
    DashboardConfig,
    load_position,
    load_ticks,
    load_trades,
    status_lines,
    trades_to_csv,
    trades_to_records,
)
from eagle.dashboard.figures import format_threshold, ratio_figure

_GRAPH = {"height": "320px"}
_CSS = """<style>
.pair-panel { margin-top: 12px; }
</style>"""
_GRAPH_CONFIG = {
    "displaylogo": False,
    "modeBarButtonsToRemove": ["lasso2d", "select2d"],
}
_CARD = {
    "background": "#fff",
    "border": "1px solid #e1e4e8",
    "borderRadius": "8px",
    "padding": "10px 12px",
}


def create_app(config: DashboardConfig, *, now: datetime | None = None) -> Dash:
    """Build the dashboard. The caller starts the server.

    ``now`` fixes the session clock for tests. The running server uses the
    current UTC time on each refresh.
    """
    app = Dash(__name__)
    app.title = "Eagle"

    def clock() -> datetime:
        if now is None:
            return datetime.now(UTC)
        return now

    app.index_string = app.index_string.replace("{%css%}", "{%css%}\n" + _CSS)
    initial = {pair.name: build_pair_view(config, pair, now=clock()) for pair in config.pairs}
    app.layout = _layout(config, initial)

    @app.callback(
        Output({"type": "ratio-chart", "pair": MATCH}, "figure"),
        Output({"type": "trades-table", "pair": MATCH}, "data"),
        Output({"type": "status", "pair": MATCH}, "children"),
        Input("refresh-interval", "n_intervals"),
        Input({"type": "date-range", "pair": MATCH}, "start_date"),
        Input({"type": "date-range", "pair": MATCH}, "end_date"),
        Input({"type": "side-filter", "pair": MATCH}, "value"),
        Input({"type": "event-filter", "pair": MATCH}, "value"),
        State({"type": "ratio-chart", "pair": MATCH}, "id"),
    )
    def refresh(_n_intervals, start, end, side, event, chart_id):
        pair = _pair_by_name(config, chart_id["pair"])
        view = build_pair_view(
            config,
            pair,
            start=_blank(start),
            end=_blank(end),
            side=_choice(side),
            event=_choice(event),
            now=clock(),
        )
        return view["figure"], view["records"], view["status"]

    @app.callback(
        Output({"type": "download-trades", "pair": MATCH}, "data"),
        Input({"type": "export-csv", "pair": MATCH}, "n_clicks"),
        State({"type": "date-range", "pair": MATCH}, "start_date"),
        State({"type": "date-range", "pair": MATCH}, "end_date"),
        State({"type": "side-filter", "pair": MATCH}, "value"),
        State({"type": "event-filter", "pair": MATCH}, "value"),
        State({"type": "export-csv", "pair": MATCH}, "id"),
        prevent_initial_call=True,
    )
    def export_csv(_n_clicks, start, end, side, event, button_id):
        pair_name = button_id["pair"]
        try:
            trades = load_trades(
                config.db_path,
                pair_name,
                start=_blank(start),
                end=_blank(end),
                side=_choice(side),
                event=_choice(event),
            )
        except (OSError, sqlite3.Error, ValueError):
            trades = pd.DataFrame(columns=list(TRADE_COLUMNS))
        return dcc.send_string(trades_to_csv(trades), filename="eagle-trades.csv")

    return app


def build_pair_view(
    config: DashboardConfig,
    pair: ContractPair,
    *,
    start: str | None = None,
    end: str | None = None,
    side: str | None = None,
    event: str | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    """Chart uses every trade for this pair. The table uses the filters."""
    moment = now if now is not None else datetime.now(UTC)
    thresholds = pair.price_ratio
    try:
        ticks = load_ticks(config.db_path, pair.name)
        trades = load_trades(config.db_path, pair.name)
        filtered = load_trades(
            config.db_path,
            pair.name,
            start=start,
            end=end,
            side=side,
            event=event,
        )
        position = load_position(config.db_path, pair.name)
        lines = status_lines(pair, ticks, position, moment)
        records = trades_to_records(filtered)
    except (OSError, sqlite3.Error, ValueError) as exc:
        ticks = pd.DataFrame(columns=["ts", "ratio"])
        trades = pd.DataFrame(columns=["ts", "event", "side", "ratio"])
        lines = [f"Database read failed: {exc}", *status_lines(pair, ticks, None, moment)]
        records = []

    figure = ratio_figure(
        ticks,
        trades,
        open_low=thresholds.open_low,
        close_target=thresholds.close_target,
        open_high=thresholds.open_high,
    )
    return {
        "figure": figure,
        "records": records,
        "status": [html.Div(line) for line in lines],
    }


def _layout(config: DashboardConfig, views: dict[str, dict[str, object]]):
    tabs = [_pair_tab(pair, views[pair.name]) for pair in config.pairs]
    first = config.pairs[0].name if config.pairs else None
    return html.Div(
        [
            html.H1("Eagle", style={"margin": "0 0 4px", "fontSize": "28px"}),
            html.P(
                "Price ratio by contract pair",
                style={"margin": "0 0 4px", "color": "#444"},
            ),
            html.P(
                f"refresh {config.poll_interval_ms} ms · read-only",
                style={"margin": "0 0 12px", "color": "#444"},
            ),
            dcc.Interval(id="refresh-interval", interval=config.poll_interval_ms),
            dcc.Tabs(
                id="pair-tabs",
                value=first,
                children=tabs,
                style={"marginTop": "4px"},
            ),
        ],
        style={
            "fontFamily": "Inter, Segoe UI, sans-serif",
            "background": "#f4f6f8",
            "color": "#1c1e21",
            "minHeight": "100vh",
            "padding": "16px 20px 32px",
        },
    )


def _pair_tab(pair: ContractPair, view: dict[str, object]):
    ratio = pair.price_ratio
    caption = (
        "Thresholds "
        f"open_low {format_threshold(ratio.open_low)} · "
        f"close_target {format_threshold(ratio.close_target)} · "
        f"open_high {format_threshold(ratio.open_high)}"
    )
    return dcc.Tab(
        label=pair.name,
        value=pair.name,
        children=html.Div(
            [
                html.Div(
                    view["status"],
                    id={"type": "status", "pair": pair.name},
                    style={**_CARD, "margin": "0 0 12px", "lineHeight": "1.5"},
                ),
                html.P(caption, style={"margin": "0 0 8px", "color": "#444"}),
                html.Section(
                    [
                        html.H2(
                            "Price ratio",
                            style={"fontSize": "16px", "margin": "0 0 4px"},
                        ),
                        dcc.Graph(
                            id={"type": "ratio-chart", "pair": pair.name},
                            figure=view["figure"],
                            config=_GRAPH_CONFIG,
                            style=_GRAPH,
                        ),
                    ],
                    style={**_CARD, "padding": "8px 10px 0"},
                ),
                html.Div(
                    [
                        html.H2(
                            "Trades",
                            style={"fontSize": "18px", "margin": "18px 0 8px"},
                        ),
                        _filters(pair.name),
                        dash_table.DataTable(
                            id={"type": "trades-table", "pair": pair.name},
                            columns=[{"name": name, "id": name} for name in TRADE_COLUMNS],
                            data=view["records"],
                            page_size=10,
                            sort_action="native",
                            style_table={"overflowX": "auto"},
                            style_header={
                                "backgroundColor": "#eef1f4",
                                "fontWeight": "600",
                                "textAlign": "left",
                            },
                            style_cell={
                                "padding": "6px 8px",
                                "fontFamily": "inherit",
                                "fontSize": "13px",
                                "textAlign": "left",
                                "whiteSpace": "nowrap",
                                "overflow": "visible",
                                "textOverflow": "clip",
                                "minWidth": "0px",
                                "width": "auto",
                                "maxWidth": "none",
                            },
                        ),
                    ],
                    id={"type": "trades-panel", "pair": pair.name},
                ),
                dcc.Download(id={"type": "download-trades", "pair": pair.name}),
            ],
            className="pair-panel",
        ),
    )


def _filters(pair_name: str):
    dropdown = {"width": "220px"}
    return html.Div(
        [
            html.Div(
                [
                    html.Label("Date range", htmlFor={"type": "date-range", "pair": pair_name}),
                    dcc.DatePickerRange(
                        id={"type": "date-range", "pair": pair_name},
                        display_format="YYYY-MM-DD",
                    ),
                ]
            ),
            html.Div(
                [
                    html.Label("Side", htmlFor={"type": "side-filter", "pair": pair_name}),
                    dcc.Dropdown(
                        id={"type": "side-filter", "pair": pair_name},
                        options=[
                            {"label": "All sides", "value": "all"},
                            {"label": "long_leading", "value": "long_leading"},
                            {"label": "short_leading", "value": "short_leading"},
                        ],
                        value="all",
                        clearable=False,
                        style=dropdown,
                    ),
                ]
            ),
            html.Div(
                [
                    html.Label("Event", htmlFor={"type": "event-filter", "pair": pair_name}),
                    dcc.Dropdown(
                        id={"type": "event-filter", "pair": pair_name},
                        options=[
                            {"label": "All events", "value": "all"},
                            {"label": "open", "value": "open"},
                            {"label": "close", "value": "close"},
                        ],
                        value="all",
                        clearable=False,
                        style=dropdown,
                    ),
                ]
            ),
            html.Button(
                "Export CSV",
                id={"type": "export-csv", "pair": pair_name},
                n_clicks=0,
                style={"height": "36px", "padding": "0 14px", "cursor": "pointer"},
            ),
        ],
        style={
            "display": "flex",
            "flexWrap": "wrap",
            "gap": "16px",
            "alignItems": "end",
            "marginBottom": "10px",
        },
    )


def _pair_by_name(config: DashboardConfig, name: str) -> ContractPair:
    for pair in config.pairs:
        if pair.name == name:
            return pair
    raise KeyError(name)


def _blank(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _choice(value: str | None) -> str | None:
    text = _blank(value)
    if text is None or text == "all":
        return None
    return text
