"""Chart markers, LCE threshold lines, index axis, and Beijing hover text."""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from eagle.dashboard.app import create_app
from eagle.dashboard.data import DashboardConfig
from eagle.dashboard.figures import carbonate_figure, format_beijing, hydroxide_figure, lce_figure


def _frames() -> tuple[pd.DataFrame, pd.DataFrame]:
    ticks = pd.DataFrame(
        {
            "ts": ["2026-03-02T09:00:00", "2026-03-02T10:00:00", "2026-03-02T11:00:00"],
            "hydroxide_price": [73000.0, 73100.0, 73200.0],
            "carbonate_price": [76000.0, 76100.0, 75900.0],
            "lce": [0.84, 0.90, 0.96],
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
                "long_hydroxide",
                "long_hydroxide",
                "short_hydroxide",
                "short_hydroxide",
            ],
            "hydroxide_price": [73000.0, 73100.0, 73200.0, 73200.0],
            "carbonate_price": [76000.0, 76100.0, 75900.0, 75900.0],
            "lce": [0.84, 0.90, 0.96, 0.96],
        }
    )
    return ticks, trades


def _markers(fig) -> dict[str, object]:
    return {trace.name: trace for trace in fig.data if trace.mode == "markers"}


def test_trade_markers_on_each_chart() -> None:
    ticks, trades = _frames()
    expected = {
        "hydroxide_price": hydroxide_figure(ticks, trades),
        "carbonate_price": carbonate_figure(ticks, trades),
        "lce": lce_figure(ticks, trades, open_low=0.85, close_target=0.90, open_high=0.95),
    }
    for column, fig in expected.items():
        markers = _markers(fig)
        assert set(markers) == {"open long_hydroxide", "open short_hydroxide", "close"}
        assert markers["open long_hydroxide"].marker.symbol == "triangle-up"
        assert markers["open long_hydroxide"].marker.color == "green"
        assert markers["open short_hydroxide"].marker.symbol == "triangle-down"
        assert markers["open short_hydroxide"].marker.color == "red"
        assert markers["close"].marker.symbol == "x"
        assert markers["close"].marker.color == "black"
        assert list(markers["open long_hydroxide"].y) == [trades.iloc[0][column]]
        assert list(markers["open short_hydroxide"].y) == [trades.iloc[2][column]]
        assert list(markers["close"].y) == [
            trades.iloc[1][column],
            trades.iloc[3][column],
        ]


def test_lce_threshold_labels_use_four_decimals() -> None:
    ticks, trades = _frames()
    # 0.9 and 0.95 must keep trailing zeros. 0.85 is the default open_low.
    fig = lce_figure(ticks, trades, open_low=0.85, close_target=0.9, open_high=0.95)

    expected = {
        "open_low": (0.85, "open_low 0.8500"),
        "close_target": (0.9, "close_target 0.9000"),
        "open_high": (0.95, "open_high 0.9500"),
    }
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


def test_lce_threshold_caption_uses_four_decimals(tmp_path: Path) -> None:
    config = DashboardConfig(
        db_path=tmp_path / "missing.db",
        open_low=0.85,
        close_target=0.9,
        open_high=0.95,
        poll_interval_ms=2000,
    )
    app = create_app(config)
    captions = [text for text in _component_strings(app.layout) if text.startswith("Thresholds ")]
    assert captions == [
        "Thresholds open_low 0.8500 · close_target 0.9000 · "
        "open_high 0.9500 · refresh 2000 ms · read-only"
    ]


def test_lce_threshold_lines_only_on_lce_chart() -> None:
    ticks, trades = _frames()
    hydroxide = hydroxide_figure(ticks, trades)
    carbonate = carbonate_figure(ticks, trades)
    lce = lce_figure(ticks, trades, open_low=0.85, close_target=0.90, open_high=0.95)

    assert list(hydroxide.layout.shapes or []) == []
    assert list(carbonate.layout.shapes or []) == []

    ys = sorted(float(shape.y0) for shape in lce.layout.shapes)
    assert ys == [0.85, 0.90, 0.95]
    text = " ".join(annotation.text or "" for annotation in lce.layout.annotations)
    assert "open_low" in text
    assert "close_target" in text
    assert "open_high" in text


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

        ticks = pd.DataFrame(
            {
                "ts": ["2026-12-10T18:30:00Z"],
                "hydroxide_price": [73000.0],
                "carbonate_price": [76000.0],
                "lce": [0.96],
            }
        )
        trades = pd.DataFrame(
            columns=["ts", "event", "side", "hydroxide_price", "carbonate_price", "lce"]
        )
        fig = hydroxide_figure(ticks, trades)
        line = _line(fig)
        assert list(line.customdata) == [crossed]
        assert list(line.x) == [0]
        assert "%{customdata}" in line.hovertemplate
        assert "%{y}" in line.hovertemplate
        assert "%{x}" not in line.hovertemplate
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
    ticks = pd.DataFrame(
        {
            "ts": timestamps,
            "hydroxide_price": [73000.0 + 10 * i for i in range(n)],
            "carbonate_price": [76000.0 + 10 * i for i in range(n)],
            "lce": [0.84, 0.86, 0.90, 0.96, 0.93, 0.88],
        }
    )
    trades = pd.DataFrame(
        {
            "ts": [timestamps[0], timestamps[1], timestamps[3], timestamps[5]],
            "event": ["open", "close", "open", "close"],
            "side": [
                "long_hydroxide",
                "long_hydroxide",
                "short_hydroxide",
                "short_hydroxide",
            ],
            "hydroxide_price": [73000.0, 73010.0, 73030.0, 73050.0],
            "carbonate_price": [76000.0, 76010.0, 76030.0, 76050.0],
            "lce": [0.84, 0.86, 0.96, 0.88],
        }
    )
    charts = {
        "hydroxide_price": hydroxide_figure(ticks, trades),
        "carbonate_price": carbonate_figure(ticks, trades),
        "lce": lce_figure(ticks, trades, open_low=0.85, close_target=0.90, open_high=0.95),
    }
    labels = [format_beijing(ts) for ts in timestamps]
    for column, fig in charts.items():
        line = _line(fig)
        assert list(line.x) == list(range(n))
        assert list(line.customdata) == labels
        assert line.connectgaps is True
        _assert_hidden_x_axis(fig)

        markers = _markers(fig)
        assert list(markers["open long_hydroxide"].x) == [0]
        assert list(markers["open short_hydroxide"].x) == [3]
        assert list(markers["close"].x) == [1, 5]
        assert list(markers["open long_hydroxide"].y) == [ticks.iloc[0][column]]
        assert list(markers["open short_hydroxide"].y) == [ticks.iloc[3][column]]
        assert list(markers["close"].y) == [ticks.iloc[1][column], ticks.iloc[5][column]]
        assert list(markers["close"].customdata) == [labels[1], labels[5]]


def test_empty_frames_still_draw_thresholds() -> None:
    ticks = pd.DataFrame(columns=["ts", "hydroxide_price", "carbonate_price", "lce"])
    trades = pd.DataFrame(
        columns=["ts", "event", "side", "hydroxide_price", "carbonate_price", "lce"]
    )
    fig = lce_figure(ticks, trades, open_low=0.85, close_target=0.90, open_high=0.95)
    assert _markers(fig) == {}
    assert sorted(float(shape.y0) for shape in fig.layout.shapes) == [0.85, 0.90, 0.95]
    _assert_hidden_x_axis(fig)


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


def _component_strings(node: object) -> list[str]:
    found: list[str] = []
    children = getattr(node, "children", None)
    if isinstance(children, str):
        found.append(children)
    elif isinstance(children, (list, tuple)):
        for child in children:
            if isinstance(child, str):
                found.append(child)
            else:
                found.extend(_component_strings(child))
    return found


def _line(fig):
    return next(trace for trace in fig.data if trace.mode == "lines")


def _assert_hidden_x_axis(fig) -> None:
    axis = fig.to_plotly_json()["layout"]["xaxis"]
    assert axis["showline"] is False
    assert axis["showticklabels"] is False
    assert axis.get("ticks", "") == ""
