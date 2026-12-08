"""Tradable-symbol rule and the import boundary."""

from __future__ import annotations

import sys

from eagle.market import quote_snapshot, resolve_tradable_symbol


def test_main_contract_resolves_to_the_underlying_month():
    assert resolve_tradable_symbol("KQ.m@GFEX.li", "GFEX.li2706") == "GFEX.li2706"
    assert resolve_tradable_symbol("KQ.m@GFEX.lc", "GFEX.lc2609") == "GFEX.lc2609"
    assert resolve_tradable_symbol("GFEX.li2706", "GFEX.li") == "GFEX.li2706"
    assert resolve_tradable_symbol("KQ.m@GFEX.li", "") == "KQ.m@GFEX.li"
    assert resolve_tradable_symbol("KQ.m@GFEX.li", None) == "KQ.m@GFEX.li"
    assert resolve_tradable_symbol("KQ.m@GFEX.li", "KQ.m@GFEX.li") == "KQ.m@GFEX.li"


def test_quote_snapshot_drops_nan_quotes():
    quote = quote_snapshot(
        "KQ.m@GFEX.li", float("nan"), float("nan"), 80100, "GFEX.li2706"
    )
    assert quote.tradable_symbol == "GFEX.li2706"
    assert quote.last_price != quote.last_price
    assert quote.bid_price is None
    assert quote.ask_price == 80100


def test_importing_the_package_does_not_import_tqsdk():
    import eagle
    import eagle.config
    import eagle.engine
    import eagle.execution
    import eagle.market
    import eagle.storage
    import eagle.strategy

    assert eagle.__version__ == "0.1.0"
    assert "tqsdk" not in sys.modules
    assert eagle.config and eagle.engine and eagle.execution
    assert eagle.market and eagle.storage and eagle.strategy
