import json
from pathlib import Path

from app.services import breadth_calc

FIXTURES = Path(__file__).parent / "fixtures"


def price_pairs_from_quotes(quotes: dict) -> dict:
    """Mirrors how routers/breadth.py builds price_pairs from a kite.quote()
    response for the "1d" (previous close) timeframe."""
    return {
        symbol.split(":")[1]: (q["last_price"], q["ohlc"]["close"])
        for symbol, q in quotes.items()
    }


def load_equity_quotes():
    return json.loads((FIXTURES / "equity_quotes.json").read_text())


def test_compute_counts_advances_declines_unchanged():
    result = breadth_calc.compute(price_pairs_from_quotes(load_equity_quotes()))
    assert result["advances"] == 1
    assert result["declines"] == 1
    assert result["unchanged"] == 1
    assert result["total"] == 3


def test_ratio_is_none_when_no_declines():
    pairs = {"A": (110, 100), "B": (120, 100)}
    result = breadth_calc.compute(pairs)
    assert result["declines"] == 0
    assert result["advance_decline_ratio"] is None


def test_ratio_is_none_when_no_advances_or_declines():
    pairs = {"A": (100, 100)}
    result = breadth_calc.compute(pairs)
    assert result["advance_decline_ratio"] is None


def test_ratio_computed_normally():
    pairs = {"A": (110, 100), "B": (120, 100), "C": (90, 100)}
    result = breadth_calc.compute(pairs)
    assert result["advances"] == 2
    assert result["declines"] == 1
    assert result["advance_decline_ratio"] == 2.0


def test_no_contributions_without_weights_or_index_level():
    pairs = {"A": (110, 100)}
    result = breadth_calc.compute(pairs)
    assert result["contributions"] == []


def test_contribution_points_and_sort_order():
    # A: +10% move, 10% weight -> 0.10 * 1000 * 0.10 = 10 pts
    # B: -10% move, 5% weight -> 0.05 * 1000 * -0.10 = -5 pts
    pairs = {"A": (110, 100), "B": (90, 100)}
    weights = {"A": 10.0, "B": 5.0}
    result = breadth_calc.compute(pairs, weights=weights, index_level=1000)

    assert len(result["contributions"]) == 2
    top, bottom = result["contributions"]
    assert top["symbol"] == "A"
    assert top["contribution_points"] == 10.0
    assert top["pct_change"] == 10.0
    assert bottom["symbol"] == "B"
    assert bottom["contribution_points"] == -5.0


def test_contributions_skip_symbols_missing_from_weights():
    pairs = {"A": (110, 100), "UNWEIGHTED": (110, 100)}
    result = breadth_calc.compute(pairs, weights={"A": 10.0}, index_level=1000)
    symbols = [c["symbol"] for c in result["contributions"]]
    assert symbols == ["A"]
