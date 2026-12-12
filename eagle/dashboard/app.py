"""Dash layout for the Eagle LCE dashboard.

Data access stays in ``eagle.dashboard.data``. This module only builds the
layout and asks that layer for frames.
"""

from __future__ import annotations

import sqlite3

import pandas as pd
from dash import Dash, Input, Output, State, dash_table, dcc, html

from eagle.dashboard.data import (
    TRADE_COLUMNS,
    DashboardConfig,
    load_ticks,
    load_trades,
    trades_to_csv,
    trades_to_records,
)
from eagle.dashboard.figures import (
    carbonate_figure,
    format_threshold,
    hydroxide_figure,
    lce_figure,
)

_GRAPH = {"height": "300px"}
_CSS = """<style>
.price-charts { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
@media (max-width: 900px) {
  .price-charts { grid-template-columns: 1fr; }
}
</style>"""
_GRAPH_CONFIG = {
    "displaylogo": False,
    "modeBarButtonsToRemove": ["lasso2d", "select2d"],
}


def create_app(config: DashboardConfig) -> Dash:
    """Build the dashboard. The caller starts the server."""
    app = Dash(__name__)
    app.title = "Eagle LCE"
    app.index_string = app.index_string.replace("{%css%}", "{%css%}\n" + _CSS)
    initial = build_view(config)
    app.layout = _layout(config, initial)

    @app.callback(
        Output("hydroxide-chart", "figure"),
        Output("carbonate-chart", "figure"),
        Output("lce-chart", "figure"),
        Output("trades-table", "data"),
        Output("status", "children"),
        Input("refresh-interval", "n_intervals"),
        Input("date-range", "start_date"),
        Input("date-range", "end_date"),
        Input("side-filter", "value"),
        Input("event-filter", "value"),
    )
    def refresh(_n_intervals, start, end, side, event):
        view = build_view(
            config,
            start=_blank(start),
            end=_blank(end),
            side=_choice(side),
            event=_choice(event),
        )
        return (
            view["hydroxide"],
            view["carbonate"],
            view["lce"],
            view["records"],
            view["status"],
        )

    @app.callback(
        Output("download-trades", "data"),
        Input("export-csv", "n_clicks"),
        State("date-range", "start_date"),
        State("date-range", "end_date"),
        State("side-filter", "value"),
        State("event-filter", "value"),
        prevent_initial_call=True,
    )
    def export_csv(_n_clicks, start, end, side, event):
        try:
            trades = load_trades(
                config.db_path,
                start=_blank(start),
                end=_blank(end),
                side=_choice(side),
                event=_choice(event),
            )
        except (OSError, sqlite3.Error, ValueError):
            trades = pd.DataFrame(columns=list(TRADE_COLUMNS))
        return dcc.send_string(trades_to_csv(trades), filename="eagle-trades.csv")

    return app


def build_view(
    config: DashboardConfig,
    *,
    start: str | None = None,
    end: str | None = None,
    side: str | None = None,
    event: str | None = None,
) -> dict[str, object]:
    """Charts use every trade. The table and status use the active filters."""
    try:
        ticks = load_ticks(config.db_path)
        trades = load_trades(config.db_path)
        filtered = load_trades(
            config.db_path,
            start=start,
            end=end,
            side=side,
            event=event,
        )
        status = _status(ticks, filtered)
    except (OSError, sqlite3.Error, ValueError) as exc:
        ticks = pd.DataFrame(columns=["ts", "hydroxide_price", "carbonate_price", "lce"])
        trades = pd.DataFrame(
            columns=["ts", "event", "side", "hydroxide_price", "carbonate_price", "lce"]
        )
        filtered = trades
        status = f"Database read failed: {exc}"

    return {
        "hydroxide": hydroxide_figure(ticks, trades),
        "carbonate": carbonate_figure(ticks, trades),
        "lce": lce_figure(
            ticks,
            trades,
            open_low=config.open_low,
            close_target=config.close_target,
            open_high=config.open_high,
        ),
        "records": trades_to_records(filtered),
        "status": status,
    }


def _layout(config: DashboardConfig, view: dict[str, object]):
    return html.Div(
        [
            html.H1("Eagle", style={"margin": "0 0 4px", "fontSize": "28px"}),
            html.P(
                "GFEX lithium hydroxide vs lithium carbonate · LCE",
                style={"margin": "0 0 4px", "color": "#444"},
            ),
            html.P(
                "Thresholds "
                f"open_low {format_threshold(config.open_low)} · "
                f"close_target {format_threshold(config.close_target)} · "
                f"open_high {format_threshold(config.open_high)}"
                f" · refresh {config.poll_interval_ms} ms · read-only",
                style={"margin": "0 0 12px", "color": "#444"},
            ),
            html.Div(id="status", children=view["status"], style={"margin": "0 0 12px"}),
            dcc.Interval(id="refresh-interval", interval=config.poll_interval_ms),
            html.Div(
                [
                    _chart_card("Lithium hydroxide", "hydroxide-chart", view["hydroxide"]),
                    _chart_card("Lithium carbonate", "carbonate-chart", view["carbonate"]),
                ],
                className="price-charts",
            ),
            html.Div(
                [_chart_card("LCE", "lce-chart", view["lce"])],
                style={"marginTop": "12px"},
            ),
            html.Div(
                [
                    html.H2("Trades", style={"fontSize": "18px", "margin": "18px 0 8px"}),
                    _filters(),
                    dash_table.DataTable(
                        id="trades-table",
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
                id="trades-panel",
            ),
            dcc.Download(id="download-trades"),
        ],
        style={
            "fontFamily": "Inter, Segoe UI, sans-serif",
            "background": "#f4f6f8",
            "color": "#1c1e21",
            "minHeight": "100vh",
            "padding": "16px 20px 32px",
        },
    )


def _chart_card(title: str, graph_id: str, figure: object):
    return html.Section(
        [
            html.H2(title, style={"fontSize": "16px", "margin": "0 0 4px"}),
            dcc.Graph(
                id=graph_id,
                figure=figure,
                config=_GRAPH_CONFIG,
                style=_GRAPH,
            ),
        ],
        style={
            "background": "#fff",
            "border": "1px solid #e1e4e8",
            "borderRadius": "8px",
            "padding": "8px 10px 0",
        },
    )


def _filters():
    dropdown = {"width": "220px"}
    return html.Div(
        [
            html.Div(
                [
                    html.Label("Date range", htmlFor="date-range"),
                    dcc.DatePickerRange(id="date-range", display_format="YYYY-MM-DD"),
                ]
            ),
            html.Div(
                [
                    html.Label("Side", htmlFor="side-filter"),
                    dcc.Dropdown(
                        id="side-filter",
                        options=[
                            {"label": "All sides", "value": "all"},
                            {"label": "long_hydroxide", "value": "long_hydroxide"},
                            {"label": "short_hydroxide", "value": "short_hydroxide"},
                        ],
                        value="all",
                        clearable=False,
                        style=dropdown,
                    ),
                ]
            ),
            html.Div(
                [
                    html.Label("Event", htmlFor="event-filter"),
                    dcc.Dropdown(
                        id="event-filter",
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
                id="export-csv",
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


def _status(ticks: pd.DataFrame, filtered: pd.DataFrame) -> str:
    if ticks.empty:
        last = "no ticks"
    else:
        last = str(ticks["ts"].iloc[-1])
    return f"{len(ticks)} ticks · last {last} · {len(filtered)} trades shown"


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
