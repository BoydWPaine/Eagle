"""Chart markers and LCE threshold lines."""

from __future__ import annotations

import pandas as pd

from eagle.dashboard.figures import carbonate_figure, hydroxide_figure, lce_figure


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
        "lce": lce_figure(
            ticks, trades, open_low=0.85, close_target=0.90, open_high=0.95
        ),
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


def test_empty_frames_still_draw_thresholds() -> None:
    ticks = pd.DataFrame(columns=["ts", "hydroxide_price", "carbonate_price", "lce"])
    trades = pd.DataFrame(
        columns=["ts", "event", "side", "hydroxide_price", "carbonate_price", "lce"]
    )
    fig = lce_figure(ticks, trades, open_low=0.85, close_target=0.90, open_high=0.95)
    assert _markers(fig) == {}
    assert sorted(float(shape.y0) for shape in fig.layout.shapes) == [0.85, 0.90, 0.95]
