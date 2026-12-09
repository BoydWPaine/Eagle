"""Smoke checks for third-party libraries declared by this repo."""


def test_pandas_dataframe_selects_a_column():
    import pandas as pd

    frame = pd.DataFrame({"product": ["hydroxide", "carbonate"], "lce_ratio": [1.25, 0.8]})
    hydroxide = frame.loc[frame["product"] == "hydroxide", "lce_ratio"]
    assert hydroxide.item() == 1.25


def test_pyyaml_safe_load():
    import yaml

    loaded = yaml.safe_load("mode: sim\nratio: 1.25\n")
    assert loaded == {"mode": "sim", "ratio": 1.25}


def test_pydantic_v2_round_trip():
    import pydantic

    class Quote(pydantic.BaseModel):
        symbol: str
        ratio: float

    parsed = Quote.model_validate({"symbol": "LCE", "ratio": 1.25})
    assert parsed.model_dump() == {"symbol": "LCE", "ratio": 1.25}
    assert int(pydantic.VERSION.split(".", 1)[0]) >= 2


def test_plotly_figure_keeps_series():
    import plotly.graph_objects as go

    figure = go.Figure(data=[go.Scatter(x=[1, 2], y=[4.0, 1.0])])
    assert list(figure.data[0].x) == [1, 2]
    assert list(figure.data[0].y) == [4.0, 1.0]


def test_tzdata_supplies_shanghai_zone():
    from zoneinfo import ZoneInfo

    import tzdata

    assert tzdata.__name__ == "tzdata"
    shanghai = ZoneInfo("Asia/Shanghai")
    assert shanghai.key == "Asia/Shanghai"


def test_dash_app_accepts_a_layout():
    import dash
    from dash import html

    app = dash.Dash(__name__)
    app.layout = html.Div(id="root", children="eagle")
    assert app.layout.id == "root"
    assert app.layout.children == "eagle"
