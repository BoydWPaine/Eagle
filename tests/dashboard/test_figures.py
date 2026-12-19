"""Chart markers, price-ratio threshold lines, index axis, and Beijing hover text."""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta

import pandas as pd
import pytest

from eagle.dashboard.figures import (
    MA_LONG_COLOR,
    MA_SHORT_COLOR,
    PRICE_RATIO_LINE_COLOR,
    format_leg_price,
    format_threshold,
    ratio_figure,
)
from eagle.dashboard.time import format_beijing


def _frames() -> tuple[pd.DataFrame, pd.DataFrame]:
    ticks = pd.DataFrame(
        {
            "ts": ["2026-03-02T09:00:00", "2026-03-02T10:00:00", "2026-03-02T11:00:00"],
            "ratio": [0.84, 0.90, 0.96],
        }
    )
    trades = pd.DataFrame(
        {
            "ts": [
                "2026-03-02T09:00:00",
                "2026-03-02T10:00:00",
                "2026-03-02T11:00:00",
                "2026-03-02T11:00:00",
            ],
            "event": ["open", "close", "open", "close"],
            "side": [
                "long_leading",
                "long_leading",
                "short_leading",
                "short_leading",
            ],
            "ratio": [0.84, 0.90, 0.96, 0.96],
        }
    )
    return ticks, trades


def _markers(fig) -> dict[str, object]:
    return {trace.name: trace for trace in fig.data if trace.mode == "markers"}


def test_trade_markers_on_ratio_chart() -> None:
    ticks, trades = _frames()
    fig = ratio_figure(ticks, trades, open_low=0.85, close_target=0.90, open_high=0.95)
    markers = _markers(fig)
    assert set(markers) == {"open long_leading", "open short_leading", "close"}
    assert markers["open long_leading"].marker.symbol == "triangle-up"
    assert markers["open long_leading"].marker.color == "green"
    assert markers["open short_leading"].marker.symbol == "triangle-down"
    assert markers["open short_leading"].marker.color == "red"
    assert markers["close"].marker.symbol == "x"
    assert markers["close"].marker.color == "black"
    assert list(markers["open long_leading"].y) == [trades.iloc[0]["ratio"]]
    assert list(markers["open short_leading"].y) == [trades.iloc[2]["ratio"]]
    assert list(markers["close"].y) == [trades.iloc[1]["ratio"], trades.iloc[3]["ratio"]]


def test_threshold_labels_use_four_decimals() -> None:
    ticks, trades = _frames()
    # 0.9 and 0.95 must keep trailing zeros. 0.85 is a round open_low.
    fig = ratio_figure(ticks, trades, open_low=0.85, close_target=0.9, open_high=0.95)

    expected = {
        "open_low": (0.85, "open_low 0.8500"),
        "close_target": (0.9, "close_target 0.9000"),
        "open_high": (0.95, "open_high 0.9500"),
    }
    assert format_threshold(0.85) == "0.8500"
    assert format_threshold(0.9) == "0.9000"
    assert format_threshold(0.95) == "0.9500"
    labels = {label for _, label in expected.values()}
    annotations = list(fig.layout.annotations)
    assert len(annotations) == 3
    seen: dict[str, str] = {}
    for annotation in annotations:
        name = str(annotation.text).split()[0]
        raw, label = expected[name]
        assert annotation.text == label
        assert annotation.y == raw
        seen[name] = str(annotation.text)
        for hover in _hover_strings(annotation):
            assert hover == label
    assert seen == {name: label for name, (_, label) in expected.items()}

    shapes = list(fig.layout.shapes)
    assert [float(shape.y0) for shape in shapes] == [0.85, 0.9, 0.95]
    assert [float(shape.y1) for shape in shapes] == [0.85, 0.9, 0.95]
    for shape in shapes:
        for hover in _hover_strings(shape):
            assert hover in labels


def test_beijing_hover_label_ignores_local_timezone(monkeypatch: pytest.MonkeyPatch) -> None:
    previous = os.environ.get("TZ")
    monkeypatch.setenv("TZ", "America/Moncton")
    time.tzset()
    try:
        crossed = "2026-12-11 02:30:00 Beijing (UTC+8)"
        assert format_beijing("2026-12-10T18:30:00Z") == crossed
        assert format_beijing("2026-12-10T18:30:00+00:00") == crossed
        # Stored text with no offset is UTC, the same rule as an engine instant.
        assert format_beijing("2026-12-10T18:30:00") == crossed
        assert format_beijing("2026-12-10T06:59:55Z") == "2026-12-10 14:59:55 Beijing (UTC+8)"

        local = datetime.fromisoformat("2026-12-10T18:30:00+00:00").astimezone()
        assert local.utcoffset() != timedelta(hours=8)

        ticks = pd.DataFrame({"ts": ["2026-12-10T18:30:00Z"], "ratio": [0.96]})
        trades = pd.DataFrame(columns=["ts", "event", "side", "ratio"])
        fig = ratio_figure(ticks, trades, open_low=0.85, close_target=0.90, open_high=0.95)
        line = _line(fig)
        assert _hover_rows(line) == [[crossed, "—", "—"]]
        assert list(line.x) == [0]
        assert line.name == "price ratio"
        assert line.hovertemplate == _LINE_HOVER
        assert "%{y}" in line.hovertemplate
        assert "%{x}" not in line.hovertemplate
        assert fig.layout.yaxis.hoverformat == ".6f"
    finally:
        if previous is None:
            monkeypatch.delenv("TZ", raising=False)
        else:
            monkeypatch.setenv("TZ", previous)
        time.tzset()


def test_points_across_session_breaks_share_consecutive_positions() -> None:
    # Friday 10:14:59, after the 10:15 break, after lunch, Friday close,
    # then Monday's open (overnight plus the weekend).
    timestamps = [
        "2026-03-06T02:14:59Z",
        "2026-03-06T02:30:01Z",
        "2026-03-06T03:29:59Z",
        "2026-03-06T05:30:01Z",
        "2026-03-06T06:59:59Z",
        "2026-03-09T01:00:01Z",
    ]
    moments = [datetime.fromisoformat(ts) for ts in timestamps]
    assert (moments[1] - moments[0]).total_seconds() == 15 * 60 + 2
    assert (moments[3] - moments[2]).total_seconds() == 2 * 3600 + 2
    assert (moments[5] - moments[4]).total_seconds() > 2 * 24 * 3600

    n = len(timestamps)
    ratios = [0.84, 0.86, 0.90, 0.96, 0.93, 0.88]
    ticks = pd.DataFrame({"ts": timestamps, "ratio": ratios})
    trades = pd.DataFrame(
        {
            "ts": [timestamps[0], timestamps[1], timestamps[3], timestamps[5]],
            "event": ["open", "close", "open", "close"],
            "side": ["long_leading", "long_leading", "short_leading", "short_leading"],
            "ratio": [0.84, 0.86, 0.96, 0.88],
        }
    )
    fig = ratio_figure(ticks, trades, open_low=0.85, close_target=0.90, open_high=0.95)
    labels = [format_beijing(ts) for ts in timestamps]
    line = _line(fig)
    assert list(line.x) == list(range(n))
    assert [row[0] for row in _hover_rows(line)] == labels
    assert [row[1:] for row in _hover_rows(line)] == [["—", "—"]] * n
    assert line.hovertemplate == _LINE_HOVER
    assert line.connectgaps is True
    _assert_hidden_x_axis(fig)

    markers = _markers(fig)
    assert list(markers["open long_leading"].x) == [0]
    assert list(markers["open short_leading"].x) == [3]
    assert list(markers["close"].x) == [1, 5]
    assert list(markers["open long_leading"].y) == [ticks.iloc[0]["ratio"]]
    assert list(markers["open short_leading"].y) == [ticks.iloc[3]["ratio"]]
    assert list(markers["close"].y) == [ticks.iloc[1]["ratio"], ticks.iloc[5]["ratio"]]
    assert list(markers["close"].customdata) == [labels[1], labels[5]]


def test_leg_price_hover_uses_symbols_and_two_decimals() -> None:
    ticks = pd.DataFrame(
        {
            "ts": ["2026-03-02T01:00:01Z", "2026-03-02T01:05:00Z"],
            "leading_symbol": ["GFEX.li2706", "SHFE.au2704"],
            "trailing_symbol": ["GFEX.lc2705", "SHFE.au2702"],
            "leading_price": [72800, 612.5],
            "trailing_price": [80500.5, 610],
            "ratio": [0.904348, 1.004098],
        }
    )
    trades = pd.DataFrame(columns=["ts", "event", "side", "ratio"])
    fig = ratio_figure(ticks, trades, open_low=0.85, close_target=0.90, open_high=0.95)
    line = _line(fig)
    assert line.hovertemplate == _LINE_HOVER
    assert _hover_rows(line) == [
        [
            format_beijing("2026-03-02T01:00:01Z"),
            "GFEX.li2706 72,800.00",
            "GFEX.lc2705 80,500.50",
        ],
        [
            format_beijing("2026-03-02T01:05:00Z"),
            "SHFE.au2704 612.50",
            "SHFE.au2702 610.00",
        ],
    ]
    assert format_leg_price("GFEX.li2706", 72800) == "GFEX.li2706 72,800.00"
    assert list(line.y) == ticks["ratio"].tolist()


def test_missing_leg_price_hover_is_not_nan() -> None:
    ticks = pd.DataFrame(
        {
            "ts": [
                "2026-03-02T01:00:01Z",
                "2026-03-02T01:05:00Z",
                "2026-03-02T01:10:00Z",
                "2026-03-02T01:15:00Z",
            ],
            "leading_symbol": ["GFEX.li2706", "GFEX.li2706", "GFEX.li2706", float("nan")],
            "trailing_symbol": ["GFEX.lc2705", "GFEX.lc2705", None, "nan"],
            "leading_price": pd.Series([72800.0, float("nan"), None, float("inf")], dtype=object),
            "trailing_price": pd.Series([None, 80000.0, float("nan"), "nan"], dtype=object),
            "ratio": [0.91, 0.90, 0.89, 0.88],
        }
    )
    trades = pd.DataFrame(columns=["ts", "event", "side", "ratio"])
    fig = ratio_figure(ticks, trades, open_low=0.85, close_target=0.90, open_high=0.95)
    rows = _hover_rows(_line(fig))
    assert rows[0] == [
        format_beijing(ticks.iloc[0]["ts"]),
        "GFEX.li2706 72,800.00",
        "GFEX.lc2705 —",
    ]
    assert rows[1] == [
        format_beijing(ticks.iloc[1]["ts"]),
        "GFEX.li2706 —",
        "GFEX.lc2705 80,000.00",
    ]
    assert rows[2][1] == "GFEX.li2706 —"
    assert rows[2][2] == "—"
    assert rows[3] == [format_beijing(ticks.iloc[3]["ts"]), "—", "—"]
    assert "nan" not in " ".join(" ".join(row) for row in rows).lower()
    assert format_leg_price("GFEX.li2706", float("nan")) == "GFEX.li2706 —"
    assert format_leg_price(None, None) == "—"


def test_moving_average_lines_use_configured_periods() -> None:
    ratios = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    ticks = pd.DataFrame(
        {
            "ts": [f"2026-03-02T0{index}:00:00Z" for index in range(len(ratios))],
            "ratio": ratios,
        }
    )
    trades = pd.DataFrame(columns=["ts", "event", "side", "ratio"])
    fig = ratio_figure(
        ticks,
        trades,
        open_low=0.85,
        close_target=0.90,
        open_high=0.95,
        period_short=2,
        period_long=4,
    )
    lines = [trace for trace in fig.data if trace.mode == "lines"]
    assert [trace.name for trace in lines] == ["price ratio", "MA(2)", "MA(4)"]
    assert lines[0].line.color == PRICE_RATIO_LINE_COLOR
    assert lines[1].line.color == MA_SHORT_COLOR
    assert lines[2].line.color == MA_LONG_COLOR
    assert MA_SHORT_COLOR not in {PRICE_RATIO_LINE_COLOR, "green", "red", "black"}
    assert MA_LONG_COLOR not in {PRICE_RATIO_LINE_COLOR, "green", "red", "black"}
    assert MA_SHORT_COLOR != MA_LONG_COLOR
    assert _finite(lines[0].y) == ratios
    # min_periods equals the period, so the first period-1 points are empty.
    assert _finite(lines[1].y) == [1.5, 2.5, 3.5, 4.5, 5.5]
    assert _finite(lines[2].y) == [2.5, 3.5, 4.5]
    assert lines[1].hoverinfo == "skip"
    assert lines[2].hoverinfo == "skip"
    assert lines[0].hovertemplate == _LINE_HOVER
    assert fig.layout.height == 640

    short_only = ratio_figure(
        ticks.iloc[:3],
        trades,
        open_low=0.85,
        close_target=0.90,
        open_high=0.95,
        period_short=13,
        period_long=34,
    )
    averages = [trace for trace in short_only.data if trace.name.startswith("MA(")]
    assert [trace.name for trace in averages] == ["MA(13)", "MA(34)"]
    assert _finite(averages[0].y) == []
    assert _finite(averages[1].y) == []


def test_empty_frames_still_draw_thresholds() -> None:
    ticks = pd.DataFrame(columns=["ts", "ratio"])
    trades = pd.DataFrame(columns=["ts", "event", "side", "ratio"])
    fig = ratio_figure(ticks, trades, open_low=0.85, close_target=0.90, open_high=0.95)
    assert _markers(fig) == {}
    assert sorted(float(shape.y0) for shape in fig.layout.shapes) == [0.85, 0.90, 0.95]
    _assert_hidden_x_axis(fig)


_LINE_HOVER = "%{customdata[0]}<br>%{y}<br>%{customdata[1]}<br>%{customdata[2]}<extra></extra>"


def _hover_rows(trace) -> list[list[str]]:
    data = trace.customdata
    if data is None or len(data) == 0:
        return []
    rows: list[list[str]] = []
    for row in data:
        if isinstance(row, str):
            rows.append([row])
        else:
            rows.append([str(item) for item in row])
    return rows


def _hover_strings(node: object) -> list[str]:
    """Hover copy on a threshold annotation or shape, when Plotly set any."""
    found: list[str] = []
    for key in ("hovertext", "hovertemplate"):
        value = getattr(node, key, None)
        if value:
            found.append(str(value))
    label = getattr(node, "label", None)
    text = getattr(label, "text", None) if label is not None else None
    if text:
        found.append(str(text))
    return found


def _line(fig):
    return next(trace for trace in fig.data if trace.mode == "lines")


def _finite(values) -> list[float]:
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


def _assert_hidden_x_axis(fig) -> None:
    axis = fig.to_plotly_json()["layout"]["xaxis"]
    assert axis["showline"] is False
    assert axis["showticklabels"] is False
    assert axis.get("ticks", "") == ""
