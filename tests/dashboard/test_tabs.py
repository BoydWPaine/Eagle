"""One tab per contract pair: order, labels, and pair-scoped chart, status, trades."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import plotly.graph_objects as go
import pytest

from eagle.config import ContractLeg, ContractPair, LegFees, PriceRatio
from eagle.dashboard.app import about_dialog_visible, build_pair_view, create_app, software_version
from eagle.dashboard.data import (
    DashboardConfig,
    load_config,
    load_ticks,
    load_trades,
    trades_to_records,
)
from eagle.dashboard.figures import MA_LONG_COLOR, MA_SHORT_COLOR, format_threshold
from eagle.dashboard.seed import GOLD_PAIR, LITHIUM_PAIR
from eagle.dashboard.time import format_beijing
from eagle.sessions import SessionsConfig

FIXTURE_CONFIG = (
    Path(__file__).resolve().parents[2] / "eagle" / "dashboard" / "fixtures" / "example.config.yaml"
)
# Monday 2026-03-02 09:30 Beijing. Both demo schedules are inside the morning window.
_MONDAY_MORNING = datetime(2026, 3, 2, 1, 30, tzinfo=UTC)
# Monday 22:00 Beijing. Lithium is closed; gold's night window is open.
_MONDAY_NIGHT = datetime(2026, 3, 2, 14, 0, tzinfo=UTC)


def test_tabs_follow_config_order_and_labels() -> None:
    app = create_app(load_config(FIXTURE_CONFIG), now=_MONDAY_MORNING)
    tabs = _tab_list(app)
    assert [tab.label for tab in tabs] == [LITHIUM_PAIR, GOLD_PAIR]
    assert [tab.value for tab in tabs] == [LITHIUM_PAIR, GOLD_PAIR]
    assert _find(app.layout, "pair-tabs").value == LITHIUM_PAIR

    text = " ".join(_strings(app.layout))
    assert "Price ratio" in text
    assert "LCE" not in text
    assert "lce" not in text
    assert "long_hydroxide" not in text
    assert "short_hydroxide" not in text
    for tab, name in zip(tabs, (LITHIUM_PAIR, GOLD_PAIR), strict=True):
        options = _find(tab, {"type": "side-filter", "pair": name}).options
        assert [option["value"] for option in options] == [
            "all",
            "long_leading",
            "short_leading",
        ]


def test_each_tab_is_filtered_to_its_pair() -> None:
    config = load_config(FIXTURE_CONFIG)
    app = create_app(config, now=_MONDAY_MORNING)
    tabs = _tab_list(app)
    for tab, pair in zip(tabs, config.pairs, strict=True):
        ticks = load_ticks(config.db_path, pair.name)
        trades = load_trades(config.db_path, pair.name)
        other = GOLD_PAIR if pair.name == LITHIUM_PAIR else LITHIUM_PAIR
        other_symbols = (
            ("SHFE.au2704", "SHFE.au2702")
            if pair.name == LITHIUM_PAIR
            else (
                "GFEX.li2706",
                "GFEX.lc2705",
            )
        )

        status = " ".join(_strings(_find(tab, {"type": "status", "pair": pair.name})))
        assert f"Leading {ticks.iloc[-1]['leading_symbol']} last" in status
        assert f"Trailing {ticks.iloc[-1]['trailing_symbol']} last" in status
        assert f"{ticks.iloc[-1]['leading_price']:,.2f}" in status
        assert f"{ticks.iloc[-1]['trailing_price']:,.2f}" in status
        assert f"{float(ticks.iloc[-1]['ratio']):.6f}" in status
        assert "Session open" in status
        for symbol in other_symbols:
            assert symbol not in status

        figure = _figure(_find(tab, {"type": "ratio-chart", "pair": pair.name}))
        line = next(trace for trace in figure.data if trace.mode == "lines")
        assert list(line.y) == ticks["ratio"].tolist()
        assert line.name == "price ratio"
        _assert_hidden_x_axis(figure)
        shapes = sorted(float(shape.y0) for shape in figure.layout.shapes)
        assert shapes == sorted(
            [
                pair.price_ratio.open_low,
                pair.price_ratio.close_target,
                pair.price_ratio.open_high,
            ]
        )
        labels = " ".join(str(item.text) for item in figure.layout.annotations)
        assert f"open_low {format_threshold(pair.price_ratio.open_low)}" in labels
        assert f"close_target {format_threshold(pair.price_ratio.close_target)}" in labels
        assert f"open_high {format_threshold(pair.price_ratio.open_high)}" in labels
        other_pair = next(item for item in config.pairs if item.name == other)
        assert format_threshold(other_pair.price_ratio.open_low) not in labels

        markers = {trace.name: trace for trace in figure.data if trace.mode == "markers"}
        closes = trades[trades["event"] == "close"]
        longs = trades[(trades["event"] == "open") & (trades["side"] == "long_leading")]
        shorts = trades[(trades["event"] == "open") & (trades["side"] == "short_leading")]
        assert len(list(markers["close"].x)) == len(closes)
        assert len(list(markers["open long_leading"].x)) == len(longs)
        assert len(list(markers["open short_leading"].x)) == len(shorts)

        table = _find(tab, {"type": "trades-table", "pair": pair.name})
        assert [row["pair"] for row in table.data] == [pair.name] * len(trades)
        assert len(table.data) == len(trades)
        assert other not in {row["pair"] for row in table.data}
        caption = " ".join(_strings(tab))
        assert f"open_low {format_threshold(pair.price_ratio.open_low)}" in caption


def test_each_tab_hover_shows_that_pairs_leg_prices() -> None:
    config = load_config(FIXTURE_CONFIG)
    app = create_app(config, now=_MONDAY_MORNING)
    tabs = _tab_list(app)
    template = "%{customdata[0]}<br>%{y}<br>%{customdata[1]}<br>%{customdata[2]}<extra></extra>"
    for tab, pair in zip(tabs, config.pairs, strict=True):
        ticks = load_ticks(config.db_path, pair.name)
        other = next(item for item in config.pairs if item.name != pair.name)
        figure = _figure(_find(tab, {"type": "ratio-chart", "pair": pair.name}))
        line = next(trace for trace in figure.data if trace.mode == "lines")
        assert line.hovertemplate == template
        assert "%{x}" not in line.hovertemplate
        assert figure.layout.yaxis.hoverformat == ".6f"
        assert list(line.y) == ticks["ratio"].tolist()
        rows = _hover_rows(line)
        assert len(rows) == len(ticks)
        assert rows
        for row, tick in zip(rows, ticks.itertuples(index=False), strict=True):
            assert row[0] == format_beijing(tick.ts)
            assert row[1] == f"{tick.leading_symbol} {float(tick.leading_price):,.2f}"
            assert row[2] == f"{tick.trailing_symbol} {float(tick.trailing_price):,.2f}"
            assert tick.leading_symbol == pair.leading_leg.symbol
            assert tick.trailing_symbol == pair.trailing_leg.symbol
            assert "nan" not in " ".join(row).lower()
        blob = " ".join(" ".join(row) for row in rows)
        assert pair.leading_leg.symbol in blob
        assert pair.trailing_leg.symbol in blob
        assert other.leading_leg.symbol not in blob
        assert other.trailing_leg.symbol not in blob


def test_tab_position_and_session_follow_the_pair() -> None:
    config = load_config(FIXTURE_CONFIG)
    morning = create_app(config, now=_MONDAY_MORNING)
    night = create_app(config, now=_MONDAY_NIGHT)
    morning_tabs = {tab.value: tab for tab in _tab_list(morning)}
    night_tabs = {tab.value: tab for tab in _tab_list(night)}

    lithium = _status(morning_tabs[LITHIUM_PAIR], LITHIUM_PAIR)
    gold = _status(morning_tabs[GOLD_PAIR], GOLD_PAIR)
    assert "Position flat" in lithium
    assert "long_leading" not in lithium
    assert "short_leading" not in lithium
    assert "Position short_leading" in gold
    assert "leading 1 lots" in gold
    assert "trailing 2 lots" in gold
    assert "Position flat" not in gold

    assert "Session open" in _status(morning_tabs[LITHIUM_PAIR], LITHIUM_PAIR)
    assert "Session open" in _status(morning_tabs[GOLD_PAIR], GOLD_PAIR)
    assert "Session closed" in _status(night_tabs[LITHIUM_PAIR], LITHIUM_PAIR)
    assert "Session open" in _status(night_tabs[GOLD_PAIR], GOLD_PAIR)


def test_filters_do_not_cross_pairs_or_hide_chart_markers() -> None:
    config = load_config(FIXTURE_CONFIG)
    lithium = config.pairs[0]
    gold = config.pairs[1]
    view = build_pair_view(
        config,
        lithium,
        start="2026-03-02",
        end="2026-03-02",
        now=_MONDAY_MORNING,
    )
    direct = trades_to_records(
        load_trades(config.db_path, lithium.name, start="2026-03-02", end="2026-03-02")
    )
    assert view["records"] == direct
    assert direct
    assert {row["pair"] for row in direct} == {lithium.name}
    gold_ids = {row["id"] for row in trades_to_records(load_trades(config.db_path, gold.name))}
    assert gold_ids.isdisjoint({row["id"] for row in view["records"]})

    closes = build_pair_view(config, lithium, event="close", now=_MONDAY_MORNING)
    assert closes["records"]
    assert {row["event"] for row in closes["records"]} == {"close"}
    assert {row["pair"] for row in closes["records"]} == {lithium.name}
    marker_names = {trace.name for trace in closes["figure"].data if trace.mode == "markers"}
    assert "open long_leading" in marker_names
    assert "open short_leading" in marker_names
    assert "close" in marker_names

    longs = build_pair_view(config, gold, side="long_leading", now=_MONDAY_MORNING)
    assert longs["records"]
    assert {row["side"] for row in longs["records"]} == {"long_leading"}
    assert {row["pair"] for row in longs["records"]} == {gold.name}


def test_threshold_caption_uses_four_decimals_per_pair(tmp_path: Path) -> None:
    config = DashboardConfig(
        db_path=tmp_path / "missing.db",
        poll_interval_ms=2000,
        pairs=(
            _pair(LITHIUM_PAIR, "GFEX.li2706", "GFEX.lc2705", 0.85, 0.95, 0.9),
            _pair(GOLD_PAIR, "SHFE.au2704", "SHFE.au2702", 0.995, 1.0075, 1.0025),
        ),
    )
    app = create_app(config, now=_MONDAY_MORNING)
    captions = [text for text in _strings(app.layout) if text.startswith("Thresholds ")]
    assert captions == [
        "Thresholds open_low 0.8500 · close_target 0.9000 · open_high 0.9500",
        "Thresholds open_low 0.9950 · close_target 1.0025 · open_high 1.0075",
    ]
    text = " ".join(_strings(app.layout))
    refresh = _find(app.layout, "refresh-ms")
    assert refresh.children == "2000 ms"
    assert "read-only" in text
    assert "Database read failed" in text
    assert "Position flat" in text
    assert [tab.label for tab in _tab_list(app)] == [LITHIUM_PAIR, GOLD_PAIR]


def test_header_drops_the_subtitle_and_emphasizes_refresh_ms() -> None:
    app = create_app(load_config(FIXTURE_CONFIG), now=_MONDAY_MORNING)
    text = " ".join(_strings(app.layout))
    assert "Price ratio by contract pair" not in text
    refresh = _find(app.layout, "refresh-ms")
    assert refresh.children == "2000 ms"
    assert refresh.style["fontWeight"] == "700"
    assert refresh.style["color"] == "#1565c0"
    assert "refresh" in text
    assert "read-only" in text
    assert _find(app.layout, "about-open").children == "About"


def test_about_dialog_summarizes_the_strategy_and_shows_version() -> None:
    app = create_app(load_config(FIXTURE_CONFIG), now=_MONDAY_MORNING)
    dialog = _find(app.layout, "about-dialog")
    assert dialog.style["display"] == "none"
    text = " ".join(_strings(dialog))
    assert "multi-pair futures price-ratio arbitrage" in text
    assert "opens long_leading" in text
    assert "price_ratio, MA(PERIOD_SHORT), and MA(PERIOD_LONG) are all < open_low" in text
    assert "MA(PERIOD_SHORT) > MA(PERIOD_LONG)" in text
    assert "opens short_leading" in text
    assert "are all > open_high" in text
    assert "MA(PERIOD_SHORT) < MA(PERIOD_LONG)" in text
    assert "max(PERIOD_SHORT, PERIOD_LONG)" in text
    assert "closes at close_target" in text
    assert "slippage-aware limit orders" in text
    assert "gated to the session" in text
    assert _find(dialog, "about-close").children == "Close"
    assert _find(dialog, "about-version").children == "1.0.23"
    assert _find(dialog, "about-version").children == software_version()
    assert about_dialog_visible("about-open") is True
    assert about_dialog_visible("about-close") is False
    assert about_dialog_visible(None) is False


def test_software_version_uses_a_higher_pr_or_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import eagle.dashboard.app as dashboard_app

    class Result:
        def __init__(self, code: int, stdout: str) -> None:
            self.returncode = code
            self.stdout = stdout

    def fake_run(_command, **_kwargs):
        return Result(0, "older (#21)\nMerge pull request #22 from somewhere\nlater (#24)\n")

    monkeypatch.setattr(dashboard_app.subprocess, "run", fake_run)
    assert software_version() == "1.0.24"

    monkeypatch.setattr(
        dashboard_app.subprocess,
        "run",
        lambda *_args, **_kwargs: Result(0, "Add moving-average open conditions (#21)\n"),
    )
    assert software_version() == "1.0.23"

    def broken(*_args, **_kwargs):
        raise OSError("no git")

    monkeypatch.setattr(dashboard_app.subprocess, "run", broken)
    assert software_version() == "1.0.23"

    monkeypatch.setattr(
        dashboard_app.subprocess,
        "run",
        lambda *_args, **_kwargs: Result(128, ""),
    )
    assert software_version() == "1.0.23"


def test_pair_status_items_share_one_line() -> None:
    config = load_config(FIXTURE_CONFIG)
    app = create_app(config, now=_MONDAY_MORNING)
    tab = {item.value: item for item in _tab_list(app)}[LITHIUM_PAIR]
    status = _find(tab, {"type": "status", "pair": LITHIUM_PAIR})
    assert len(status.children) == 1
    line = status.children[0]
    assert line.style["whiteSpace"] == "pre"
    parts = line.children.split("\u00a0" * 4)
    assert len(parts) == 5
    assert parts[0].startswith("Leading ")
    assert parts[1].startswith("Trailing ")
    assert parts[2].startswith("Price ratio ")
    assert parts[3].startswith("Position ")
    assert parts[4].startswith("Session ")
    assert "\n" not in line.children


def test_database_error_stays_above_the_single_status_line(tmp_path: Path) -> None:
    config = DashboardConfig(
        db_path=tmp_path / "missing.db",
        poll_interval_ms=2000,
        pairs=(_pair(LITHIUM_PAIR, "GFEX.li2706", "GFEX.lc2705", 0.85, 0.95, 0.9),),
    )
    view = build_pair_view(config, config.pairs[0], now=_MONDAY_MORNING)
    status = view["status"]
    assert len(status) == 2
    assert str(status[0].children).startswith("Database read failed")
    parts = str(status[1].children).split("\u00a0" * 4)
    assert [part.split()[0] for part in parts] == [
        "Leading",
        "Trailing",
        "Price",
        "Position",
        "Session",
    ]


def test_price_ratio_chart_is_640px_with_both_moving_averages() -> None:
    config = load_config(FIXTURE_CONFIG)
    app = create_app(config, now=_MONDAY_MORNING)
    for tab, pair in zip(_tab_list(app), config.pairs, strict=True):
        graph = _find(tab, {"type": "ratio-chart", "pair": pair.name})
        assert graph.style["height"] == "640px"
        figure = _figure(graph)
        assert figure.layout.height == 640
        lines = [trace for trace in figure.data if trace.mode == "lines"]
        assert [trace.name for trace in lines[:3]] == ["price ratio", "MA(13)", "MA(34)"]
        assert lines[1].line.color == MA_SHORT_COLOR
        assert lines[2].line.color == MA_LONG_COLOR
        assert len(_finite_y(lines[1].y)) >= 2
        assert len(_finite_y(lines[2].y)) >= 2
        assert len(_finite_y(lines[0].y)) >= 34


def test_thresholds_line_legend_uses_configured_periods(tmp_path: Path) -> None:
    config = DashboardConfig(
        db_path=tmp_path / "missing.db",
        poll_interval_ms=60000,
        pairs=(_pair(LITHIUM_PAIR, "GFEX.li2706", "GFEX.lc2705", 0.85, 0.95, 0.9),),
        period_short=5,
        period_long=8,
    )
    app = create_app(config, now=_MONDAY_MORNING)
    tab = _tab_list(app)[0]
    paragraph = next(
        item
        for item in _walk(tab)
        if isinstance(getattr(item, "children", None), list)
        and any(
            isinstance(child, str) and str(child).startswith("Thresholds ")
            for child in item.children
        )
    )
    children = list(paragraph.children)
    assert str(children[0]).startswith("Thresholds ")
    assert children[-1] == "MA(8)"
    assert "MA(5)" in children
    swatches = [
        child.style["background"]
        for child in children
        if not isinstance(child, str) and isinstance(getattr(child, "style", None), dict)
    ]
    assert swatches == [MA_SHORT_COLOR, MA_LONG_COLOR]
    assert _find(app.layout, "refresh-ms").children == "60000 ms"


def _finite_y(values) -> list[float]:
    found: list[float] = []
    for value in values:
        if value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if number == number:
            found.append(number)
    return found


def _pair(
    name: str,
    leading: str,
    trailing: str,
    open_low: float,
    open_high: float,
    close_target: float,
) -> ContractPair:
    fees = LegFees("fixed", 1.0, 1.0, 0.0, 0.0, 0.0)
    return ContractPair(
        name=name,
        leading_leg=ContractLeg(leading, 1, fees),
        trailing_leg=ContractLeg(trailing, 1, fees),
        price_ratio=PriceRatio(open_low, open_high, close_target, 0.002),
        sessions=SessionsConfig(),
    )


def _tab_list(app):
    children = _find(app.layout, "pair-tabs").children
    if not isinstance(children, list):
        return [children]
    return list(children)


def _status(tab, pair_name: str) -> str:
    return " ".join(_strings(_find(tab, {"type": "status", "pair": pair_name})))


def _hover_rows(trace) -> list[list[str]]:
    data = trace.customdata
    rows: list[list[str]] = []
    for row in data:
        rows.append([str(item) for item in row])
    return rows


def _figure(graph) -> go.Figure:
    figure = graph.figure
    if isinstance(figure, go.Figure):
        return figure
    return go.Figure(figure)


def _find(root: object, wanted: object) -> object:
    for node in _walk(root):
        if getattr(node, "id", None) == wanted:
            return node
    raise AssertionError(f"missing component {wanted}")


def _walk(node: object):
    if node is None or isinstance(node, (str, int, float, bool)):
        return
    yield node
    children = getattr(node, "children", None)
    if isinstance(children, (list, tuple)):
        for child in children:
            yield from _walk(child)
    elif children is not None:
        yield from _walk(children)


def _strings(node: object) -> list[str]:
    found: list[str] = []
    for item in _walk(node):
        children = getattr(item, "children", None)
        if isinstance(children, str):
            found.append(children)
        elif isinstance(children, (list, tuple)):
            found.extend(child for child in children if isinstance(child, str))
    return found


def _assert_hidden_x_axis(fig: go.Figure) -> None:
    axis = fig.to_plotly_json()["layout"]["xaxis"]
    assert axis["showline"] is False
    assert axis["showticklabels"] is False
    assert axis.get("ticks", "") == ""
