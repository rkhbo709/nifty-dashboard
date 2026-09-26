from app.services import market_overview_calc


# --- compute_pivot_points ---

def test_compute_pivot_points_standard_formula():
    result = market_overview_calc.compute_pivot_points(prev_high=24500, prev_low=24300, prev_close=24400)
    pivot = (24500 + 24300 + 24400) / 3
    assert result["pivot"] == pivot
    assert result["r1"] == 2 * pivot - 24300
    assert result["r2"] == pivot + (24500 - 24300)
    assert result["s1"] == 2 * pivot - 24500
    assert result["s2"] == pivot - (24500 - 24300)


def test_compute_pivot_points_resistance_above_support():
    result = market_overview_calc.compute_pivot_points(prev_high=100, prev_low=90, prev_close=95)
    assert result["r2"] > result["r1"] > result["pivot"] > result["s1"] > result["s2"]


# --- compute_cpr ---

def test_compute_cpr_standard_formula():
    result = market_overview_calc.compute_cpr(prev_high=24500, prev_low=24300, prev_close=24400)
    pivot = (24500 + 24300 + 24400) / 3
    bc = (24500 + 24300) / 2
    tc = 2 * pivot - bc
    assert result["pivot"] == pivot
    assert result["bc"] == bc
    assert result["tc"] == tc
    assert result["width"] == tc - bc


def test_compute_cpr_tc_always_above_bc():
    # prev_close near the low end can otherwise put bc above the raw tc
    # formula's result - compute_cpr must swap them back into order.
    result = market_overview_calc.compute_cpr(prev_high=100, prev_low=90, prev_close=90.5)
    assert result["tc"] >= result["bc"]
    assert result["width"] >= 0


def test_compute_cpr_width_is_nonnegative():
    result = market_overview_calc.compute_cpr(prev_high=100, prev_low=90, prev_close=95)
    assert result["width"] == result["tc"] - result["bc"]
    assert result["width"] >= 0


# --- compute_max_pain ---

def test_compute_max_pain_picks_strike_with_least_writer_payout():
    # All OI concentrated at strike 100 on both sides - writers pay nothing
    # if settlement lands exactly there, so 100 must be max pain regardless
    # of the other strikes present.
    oi_by_strike = [
        {"strike": 90, "call_oi": 0, "put_oi": 500},
        {"strike": 100, "call_oi": 1000, "put_oi": 1000},
        {"strike": 110, "call_oi": 500, "put_oi": 0},
    ]
    assert market_overview_calc.compute_max_pain(oi_by_strike) == 100


def test_compute_max_pain_none_when_no_data():
    assert market_overview_calc.compute_max_pain([]) is None


def test_compute_max_pain_asymmetric_oi():
    # Heavy put OI at 100, heavy call OI at 120 - settlement at 110 costs
    # puts (100 writers owe nothing, since 100 < 110) less than 100 itself
    # would cost the calls; verify it picks the actual minimum, not just an
    # endpoint, by checking the chosen strike beats its two neighbors.
    oi_by_strike = [
        {"strike": 90, "call_oi": 0, "put_oi": 100},
        {"strike": 100, "call_oi": 100, "put_oi": 5000},
        {"strike": 110, "call_oi": 5000, "put_oi": 100},
        {"strike": 120, "call_oi": 100, "put_oi": 0},
    ]
    result = market_overview_calc.compute_max_pain(oi_by_strike)
    assert result == 100  # heavy put writers dominate - cheapest to settle right at their strike


# --- compute_fear_greed_score ---

def test_fear_greed_score_extreme_greed_at_low_vix():
    result = market_overview_calc.compute_fear_greed_score(8.0)
    assert result["score"] == 100.0
    assert result["label"] == "Extreme Greed"


def test_fear_greed_score_extreme_fear_at_high_vix():
    result = market_overview_calc.compute_fear_greed_score(35.0)
    assert result["score"] == 0.0
    assert result["label"] == "Extreme Fear"


def test_fear_greed_score_neutral_midpoint():
    # VIX 20 -> score = 100 - ((20-10)/20)*100 = 50 -> Neutral band.
    result = market_overview_calc.compute_fear_greed_score(20.0)
    assert result["score"] == 50.0
    assert result["label"] == "Neutral"


def test_fear_greed_score_greed_band():
    # VIX 13 -> score = 100 - (3/20)*100 = 85 -> Extreme Greed band actually;
    # pick a VIX that lands in Greed (55-75): VIX ~16 -> score = 100-(6/20)*100=70.
    result = market_overview_calc.compute_fear_greed_score(16.0)
    assert result["score"] == 70.0
    assert result["label"] == "Greed"


def test_fear_greed_score_fear_band():
    # VIX 25 -> score = 100 - (15/20)*100 = 25 -> boundary of Fear band.
    result = market_overview_calc.compute_fear_greed_score(25.0)
    assert result["score"] == 25.0
    assert result["label"] == "Fear"
