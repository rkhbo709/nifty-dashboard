import datetime

import pytest

from app.config import (
    NIFTY_INDEX_KEY,
    RISK_FREE_RATE,
    STRATEGY_DELTA_MAX,
    STRATEGY_DELTA_MIN,
    STRATEGY_DELTA_TARGET,
)
from app.services import options_pricing, options_selector

SPOT = 24000.0
SIGMA_TRUE = 0.15  # the "real" volatility used to generate synthetic option prices for these tests


class FakeKite:
    def __init__(self, quotes):
        self.quotes = quotes

    def quote(self, keys):
        return {k: self.quotes[k] for k in keys if k in self.quotes}


def make_option_meta(expiry_str, ce_strikes, pe_strikes):
    strikes_by_key = {}
    ce_keys, pe_keys = [], []
    for strike in ce_strikes:
        key = f"NFO:NIFTY_CE_{strike}"
        strikes_by_key[key] = {
            "strike": strike, "lot_size": 25, "tradingsymbol": f"NIFTY_CE_{strike}", "instrument_token": strike,
        }
        ce_keys.append(key)
    for strike in pe_strikes:
        key = f"NFO:NIFTY_PE_{strike}"
        strikes_by_key[key] = {
            "strike": strike, "lot_size": 25, "tradingsymbol": f"NIFTY_PE_{strike}", "instrument_token": strike,
        }
        pe_keys.append(key)
    return {
        "expiry": expiry_str,
        "expiry_type": "weekly",
        "keys": ce_keys + pe_keys,
        "by_type": {"CE": ce_keys, "PE": pe_keys},
        "strikes_by_key": strikes_by_key,
    }


@pytest.fixture
def expiry_str():
    return (datetime.date.today() + datetime.timedelta(days=7)).isoformat()


@pytest.fixture(autouse=True)
def mock_index_quote(monkeypatch):
    monkeypatch.setattr(
        options_selector.market_data,
        "get_cache",
        lambda: {"equity_quotes": {NIFTY_INDEX_KEY: {"last_price": SPOT}}},
    )


def synthetic_quotes(option_meta, T, option_type):
    return {
        key: {"last_price": options_pricing.bs_price(SPOT, meta["strike"], T, RISK_FREE_RATE, SIGMA_TRUE, option_type)}
        for key, meta in option_meta["strikes_by_key"].items()
    }


def test_selects_call_closest_to_target_delta_among_valid_band(monkeypatch, expiry_str):
    T = 7 / 365.0
    ce_strikes = [24100, 24200, 24300, 24400, 24500]
    option_meta = make_option_meta(expiry_str, ce_strikes, [])
    quotes = synthetic_quotes(option_meta, T, "CE")
    monkeypatch.setattr(options_selector.instruments, "nearest_expiry_nifty_options", lambda k, **kwargs: option_meta)

    result = options_selector.select_strike_by_delta(FakeKite(quotes), "LONG")

    assert result is not None
    assert STRATEGY_DELTA_MIN <= result["delta"] <= STRATEGY_DELTA_MAX

    # Verify it's actually the closest-to-target-delta (0.35) strike among
    # those clearing the delta band, not just any valid one.
    expected_deltas = {
        strike: options_pricing.bs_delta(SPOT, strike, T, RISK_FREE_RATE, SIGMA_TRUE, "CE")
        for strike in ce_strikes
    }
    valid_deltas = {s: d for s, d in expected_deltas.items() if STRATEGY_DELTA_MIN <= d <= STRATEGY_DELTA_MAX}
    assert valid_deltas, "test setup should produce at least one strike in the target band"
    best_strike = min(valid_deltas, key=lambda s: abs(valid_deltas[s] - STRATEGY_DELTA_TARGET))
    assert result["strike"] == best_strike


def test_selects_put_with_negative_delta_in_band(monkeypatch, expiry_str):
    T = 7 / 365.0
    pe_strikes = [23500, 23600, 23700, 23800, 23900]
    option_meta = make_option_meta(expiry_str, [], pe_strikes)
    quotes = synthetic_quotes(option_meta, T, "PE")
    monkeypatch.setattr(options_selector.instruments, "nearest_expiry_nifty_options", lambda k, **kwargs: option_meta)

    result = options_selector.select_strike_by_delta(FakeKite(quotes), "SHORT")

    assert result is not None
    assert result["delta"] < 0
    assert STRATEGY_DELTA_MIN <= abs(result["delta"]) <= STRATEGY_DELTA_MAX


def test_returns_none_when_no_strike_in_band(monkeypatch, expiry_str):
    T = 7 / 365.0
    # All deep ITM - delta will be ~1 for all, none in [0.30, 0.40].
    ce_strikes = [20000, 20500, 21000]
    option_meta = make_option_meta(expiry_str, ce_strikes, [])
    quotes = synthetic_quotes(option_meta, T, "CE")
    monkeypatch.setattr(options_selector.instruments, "nearest_expiry_nifty_options", lambda k, **kwargs: option_meta)

    result = options_selector.select_strike_by_delta(FakeKite(quotes), "LONG")
    assert result is None


def test_returns_none_when_no_expiry(monkeypatch):
    monkeypatch.setattr(
        options_selector.instruments,
        "nearest_expiry_nifty_options",
        lambda k, **kwargs: {"expiry": None, "keys": [], "by_type": {"CE": [], "PE": []}, "strikes_by_key": {}},
    )
    assert options_selector.select_strike_by_delta(FakeKite({}), "LONG") is None


def test_returns_none_when_no_index_quote(monkeypatch, expiry_str):
    option_meta = make_option_meta(expiry_str, [24200], [])
    monkeypatch.setattr(options_selector.instruments, "nearest_expiry_nifty_options", lambda k, **kwargs: option_meta)
    monkeypatch.setattr(options_selector.market_data, "get_cache", lambda: {"equity_quotes": {}})

    assert options_selector.select_strike_by_delta(FakeKite({}), "LONG") is None


def test_select_strike_by_delta_passes_default_min_days_to_expiry_through(monkeypatch, expiry_str):
    # VWAP/ORB/SMC all call select_strike_by_delta without overriding this -
    # they must still get the same near-expiry rollover Straddle/Iron Condor
    # already relied on (see config.OPTIONS_MIN_DAYS_TO_EXPIRY).
    option_meta = make_option_meta(expiry_str, [24200], [])
    calls = []

    def fake_nearest(kite, min_days_to_expiry=0):
        calls.append(min_days_to_expiry)
        return option_meta

    monkeypatch.setattr(options_selector.instruments, "nearest_expiry_nifty_options", fake_nearest)
    quotes = synthetic_quotes(option_meta, 7 / 365.0, "CE")

    options_selector.select_strike_by_delta(FakeKite(quotes), "LONG")

    assert calls == [options_selector.OPTIONS_MIN_DAYS_TO_EXPIRY]


def test_select_strike_by_delta_honors_an_explicit_min_days_to_expiry_override(monkeypatch, expiry_str):
    option_meta = make_option_meta(expiry_str, [24200], [])
    calls = []

    def fake_nearest(kite, min_days_to_expiry=0):
        calls.append(min_days_to_expiry)
        return option_meta

    monkeypatch.setattr(options_selector.instruments, "nearest_expiry_nifty_options", fake_nearest)
    quotes = synthetic_quotes(option_meta, 7 / 365.0, "CE")

    options_selector.select_strike_by_delta(FakeKite(quotes), "LONG", min_days_to_expiry=0)

    assert calls == [0]


# --- select_strike_from_prices (pure function, reused by the backtest's
# historical per-day selection path) ---

def test_select_strike_from_prices_picks_closest_target_delta_within_band():
    T = 7 / 365.0
    ce_strikes = [24100, 24200, 24300, 24400, 24500]
    option_meta = make_option_meta("2026-07-10", ce_strikes, [])
    prices = {
        key: options_pricing.bs_price(SPOT, meta["strike"], T, RISK_FREE_RATE, SIGMA_TRUE, "CE")
        for key, meta in option_meta["strikes_by_key"].items()
    }

    result = options_selector.select_strike_from_prices(
        "LONG", prices, option_meta["strikes_by_key"], SPOT, T
    )

    assert result is not None
    assert STRATEGY_DELTA_MIN <= result["delta"] <= STRATEGY_DELTA_MAX

    expected_deltas = {
        strike: options_pricing.bs_delta(SPOT, strike, T, RISK_FREE_RATE, SIGMA_TRUE, "CE")
        for strike in ce_strikes
    }
    valid_deltas = {s: d for s, d in expected_deltas.items() if STRATEGY_DELTA_MIN <= d <= STRATEGY_DELTA_MAX}
    assert valid_deltas, "test setup should produce at least one strike in the target band"
    best_strike = min(valid_deltas, key=lambda s: abs(valid_deltas[s] - STRATEGY_DELTA_TARGET))
    assert result["strike"] == best_strike


def test_select_strike_from_prices_prefer_highest_gamma_picks_the_highest_gamma_in_band():
    T = 7 / 365.0
    ce_strikes = [24100, 24200, 24300, 24400, 24500]
    option_meta = make_option_meta("2026-07-10", ce_strikes, [])
    prices = {
        key: options_pricing.bs_price(SPOT, meta["strike"], T, RISK_FREE_RATE, SIGMA_TRUE, "CE")
        for key, meta in option_meta["strikes_by_key"].items()
    }

    result = options_selector.select_strike_from_prices(
        "LONG", prices, option_meta["strikes_by_key"], SPOT, T, prefer_highest_gamma=True,
    )
    assert result is not None

    expected_deltas = {
        strike: options_pricing.bs_delta(SPOT, strike, T, RISK_FREE_RATE, SIGMA_TRUE, "CE")
        for strike in ce_strikes
    }
    in_band = [s for s, d in expected_deltas.items() if STRATEGY_DELTA_MIN <= d <= STRATEGY_DELTA_MAX]
    assert in_band, "test setup should produce at least one strike in the target band"
    expected_gammas = {
        strike: options_pricing.bs_gamma(SPOT, strike, T, RISK_FREE_RATE, SIGMA_TRUE)
        for strike in in_band
    }
    highest_gamma_strike = max(expected_gammas, key=lambda s: expected_gammas[s])

    assert result["strike"] == highest_gamma_strike
    # A real, different pick from the default (closest-to-target-delta) mode
    # on this same fixture - otherwise this test wouldn't be exercising
    # anything the other mode doesn't already cover.
    default_result = options_selector.select_strike_from_prices(
        "LONG", prices, option_meta["strikes_by_key"], SPOT, T,
    )
    assert default_result["strike"] != result["strike"] or len(in_band) == 1


def test_select_strike_from_prices_returns_none_when_nothing_in_band():
    T = 7 / 365.0
    ce_strikes = [20000, 20500, 21000]  # all deep ITM - delta ~1
    option_meta = make_option_meta("2026-07-10", ce_strikes, [])
    prices = {
        key: options_pricing.bs_price(SPOT, meta["strike"], T, RISK_FREE_RATE, SIGMA_TRUE, "CE")
        for key, meta in option_meta["strikes_by_key"].items()
    }

    result = options_selector.select_strike_from_prices(
        "LONG", prices, option_meta["strikes_by_key"], SPOT, T
    )
    assert result is None


def test_select_strike_from_prices_skips_zero_or_missing_prices():
    option_meta = make_option_meta("2026-07-10", [24200, 24300], [])
    T = 7 / 365.0
    good_price = options_pricing.bs_price(SPOT, 24200, T, RISK_FREE_RATE, SIGMA_TRUE, "CE")  # delta ~0.37, in-band
    prices = {"NFO:NIFTY_CE_24300": 0, "NFO:NIFTY_CE_24200": good_price}

    result = options_selector.select_strike_from_prices(
        "LONG", prices, option_meta["strikes_by_key"], SPOT, T
    )
    assert result is not None
    assert result["strike"] == 24200


def test_select_strike_from_prices_premium_band_narrows_the_candidates():
    T = 7 / 365.0
    ce_strikes = [24100, 24200, 24300, 24400, 24500]
    option_meta = make_option_meta("2026-07-10", ce_strikes, [])
    prices = {
        key: options_pricing.bs_price(SPOT, meta["strike"], T, RISK_FREE_RATE, SIGMA_TRUE, "CE")
        for key, meta in option_meta["strikes_by_key"].items()
    }
    # Real BS prices/deltas for this SPOT/T/SIGMA_TRUE: 24100 -> ~166.1
    # (delta 0.448), 24200 -> ~126.1 (delta 0.371), 24300 -> ~93.4
    # (delta 0.299), 24400 -> ~67.5 (delta 0.234), 24500 -> ~47.6 (delta
    # 0.178). A widened delta band [0.15, 0.50] lets all five through on
    # delta alone, so this isolates the premium band's own effect: only
    # 24200 and 24300 fall in [90, 130], and of those two 24200's delta
    # (0.371) sits closer to the default STRATEGY_DELTA_TARGET (0.35) than
    # 24300's (0.299) does.
    result = options_selector.select_strike_from_prices(
        "LONG", prices, option_meta["strikes_by_key"], SPOT, T,
        delta_min=0.15, delta_max=0.50,
        premium_min=90, premium_max=130,
    )
    assert result is not None
    assert result["strike"] == 24200


def test_select_strike_from_prices_premium_band_returns_none_when_nothing_qualifies():
    T = 7 / 365.0
    ce_strikes = [24100, 24200, 24300, 24400, 24500]
    option_meta = make_option_meta("2026-07-10", ce_strikes, [])
    prices = {
        key: options_pricing.bs_price(SPOT, meta["strike"], T, RISK_FREE_RATE, SIGMA_TRUE, "CE")
        for key, meta in option_meta["strikes_by_key"].items()
    }
    # Within the DEFAULT delta band, only 24200 (~126.1) qualifies at all
    # (see test_select_strike_from_prices_picks_closest_target_delta_within_band)
    # - a premium cap of 100 excludes it too, so nothing survives either filter.
    result = options_selector.select_strike_from_prices(
        "LONG", prices, option_meta["strikes_by_key"], SPOT, T,
        premium_min=0, premium_max=100,
    )
    assert result is None


def test_select_strike_from_prices_no_premium_filter_by_default():
    # premium_min/premium_max default to None - omitting them entirely must
    # behave exactly like the pre-existing delta-only selection (no VWAP-only
    # premium band silently applied to ORB/SMC callers that don't pass one).
    T = 7 / 365.0
    ce_strikes = [24100, 24200, 24300, 24400, 24500]
    option_meta = make_option_meta("2026-07-10", ce_strikes, [])
    prices = {
        key: options_pricing.bs_price(SPOT, meta["strike"], T, RISK_FREE_RATE, SIGMA_TRUE, "CE")
        for key, meta in option_meta["strikes_by_key"].items()
    }
    result = options_selector.select_strike_from_prices(
        "LONG", prices, option_meta["strikes_by_key"], SPOT, T,
    )
    assert result is not None
    assert result["strike"] == 24200


# --- select_atm_strike_pair ---

def test_select_atm_strike_pair_picks_closest_common_strike():
    option_meta = make_option_meta("2026-07-10", [23900, 24000, 24100], [23900, 24000, 24100])
    ce_meta, pe_meta = options_selector.select_atm_strike_pair(option_meta, spot=24030)
    assert ce_meta["strike"] == 24000
    assert pe_meta["strike"] == 24000
    assert ce_meta["tradingsymbol"] == "NIFTY_CE_24000"
    assert pe_meta["tradingsymbol"] == "NIFTY_PE_24000"


def test_select_atm_strike_pair_requires_both_sides_at_the_strike():
    # 24000 only has a CE, not a PE - shouldn't be picked even though it's
    # closest to spot; 24100 has both, so it wins instead.
    option_meta = make_option_meta("2026-07-10", [24000, 24100], [24100])
    ce_meta, pe_meta = options_selector.select_atm_strike_pair(option_meta, spot=24010)
    assert ce_meta["strike"] == 24100
    assert pe_meta["strike"] == 24100


def test_select_atm_strike_pair_returns_none_without_common_strikes():
    option_meta = make_option_meta("2026-07-10", [24000], [24100])
    assert options_selector.select_atm_strike_pair(option_meta, spot=24000) is None


# --- select_iron_condor_strikes ---

def test_select_iron_condor_strikes_picks_short_and_wing_on_both_sides():
    T = 7 / 365.0
    strikes = list(range(23000, 25100, 100))
    option_meta = make_option_meta("2026-07-10", strikes, strikes)
    ce_prices = synthetic_quotes(option_meta, T, "CE")
    pe_prices = synthetic_quotes(option_meta, T, "PE")
    candidate_prices = {
        **{k: v["last_price"] for k, v in ce_prices.items() if k.startswith("NFO:NIFTY_CE_")},
        **{k: v["last_price"] for k, v in pe_prices.items() if k.startswith("NFO:NIFTY_PE_")},
    }
    ce_keys = [f"NFO:NIFTY_CE_{s}" for s in strikes]
    pe_keys = [f"NFO:NIFTY_PE_{s}" for s in strikes]

    result = options_selector.select_iron_condor_strikes(
        candidate_prices, option_meta["strikes_by_key"], ce_keys, pe_keys, SPOT, T
    )

    assert result is not None
    # Verified numerically against bs_delta at SPOT=24000, T=7/365, sigma=0.15:
    # CE 24300 delta=0.299 is the only strike within
    # IRON_CONDOR_SHORT_DELTA_[MIN,MAX]=[0.25,0.35] (24200=0.371 too high,
    # 24400=0.234 too low). PE (abs delta) 23800=0.318 is likewise the only
    # one in band (23700=0.2495 too low, 23900=0.393 too high).
    assert result["short_ce"]["strike"] == 24300
    assert result["short_pe"]["strike"] == 23800
    # Wings are 2 strikes further OTM (100-point spacing here).
    assert result["long_ce"]["strike"] == 24500
    assert result["long_pe"]["strike"] == 23600


def test_select_iron_condor_strikes_returns_none_without_a_valid_short():
    T = 7 / 365.0
    # All deep ITM/ATM strikes - no delta in [0.10, 0.20] on the call side.
    strikes = [23900, 24000, 24100]
    option_meta = make_option_meta("2026-07-10", strikes, strikes)
    quotes = synthetic_quotes(option_meta, T, "CE")
    candidate_prices = {k: v["last_price"] for k, v in quotes.items()}
    ce_keys = [f"NFO:NIFTY_CE_{s}" for s in strikes]
    pe_keys = [f"NFO:NIFTY_PE_{s}" for s in strikes]

    result = options_selector.select_iron_condor_strikes(
        candidate_prices, option_meta["strikes_by_key"], ce_keys, pe_keys, SPOT, T
    )
    assert result is None


def test_select_iron_condor_strikes_returns_none_without_room_for_a_wing():
    T = 7 / 365.0
    # Short CE resolves to the highest strike in the chain - no room for a
    # wing further OTM.
    strikes = list(range(24500, 24700, 100))  # 24500, 24600
    option_meta = make_option_meta("2026-07-10", strikes, strikes)
    quotes = synthetic_quotes(option_meta, T, "CE")
    candidate_prices = {k: v["last_price"] for k, v in quotes.items()}
    ce_keys = [f"NFO:NIFTY_CE_{s}" for s in strikes]
    pe_keys = [f"NFO:NIFTY_PE_{s}" for s in strikes]

    result = options_selector.select_iron_condor_strikes(
        candidate_prices, option_meta["strikes_by_key"], ce_keys, pe_keys, SPOT, T
    )
    assert result is None


def test_select_credit_spread_strikes_long_sells_put_with_wing_further_otm():
    T = 7 / 365.0
    strikes = list(range(23000, 25100, 100))
    option_meta = make_option_meta("2026-07-10", strikes, strikes)
    ce_prices = synthetic_quotes(option_meta, T, "CE")
    pe_prices = synthetic_quotes(option_meta, T, "PE")
    candidate_prices = {
        **{k: v["last_price"] for k, v in ce_prices.items() if k.startswith("NFO:NIFTY_CE_")},
        **{k: v["last_price"] for k, v in pe_prices.items() if k.startswith("NFO:NIFTY_PE_")},
    }
    ce_keys = [f"NFO:NIFTY_CE_{s}" for s in strikes]
    pe_keys = [f"NFO:NIFTY_PE_{s}" for s in strikes]

    result = options_selector.select_credit_spread_strikes(
        "LONG", candidate_prices, option_meta["strikes_by_key"], ce_keys, pe_keys, SPOT, T
    )

    assert result is not None
    # PE delta at SPOT=24000, T=7/365, sigma=0.15: 23700=-0.2495 is the only
    # strike within CREDIT_SHORT_DELTA_[MIN,MAX]=[0.20,0.30] (23600=-0.177
    # too low, 23800=-0.318 too high) - only one candidate, so the
    # lowest-gamma tie-break (prefer_lowest_gamma) has nothing to break here.
    assert result["short"]["strike"] == 23700
    # The protective wing sits further OTM than the short PUT, i.e. lower.
    assert result["long"]["strike"] == 23500


def test_select_credit_spread_strikes_short_sells_call_with_wing_further_otm():
    T = 7 / 365.0
    strikes = list(range(23000, 25100, 100))
    option_meta = make_option_meta("2026-07-10", strikes, strikes)
    ce_prices = synthetic_quotes(option_meta, T, "CE")
    pe_prices = synthetic_quotes(option_meta, T, "PE")
    candidate_prices = {
        **{k: v["last_price"] for k, v in ce_prices.items() if k.startswith("NFO:NIFTY_CE_")},
        **{k: v["last_price"] for k, v in pe_prices.items() if k.startswith("NFO:NIFTY_PE_")},
    }
    ce_keys = [f"NFO:NIFTY_CE_{s}" for s in strikes]
    pe_keys = [f"NFO:NIFTY_PE_{s}" for s in strikes]

    result = options_selector.select_credit_spread_strikes(
        "SHORT", candidate_prices, option_meta["strikes_by_key"], ce_keys, pe_keys, SPOT, T
    )

    assert result is not None
    # CE delta at SPOT=24000, T=7/365, sigma=0.15, within CREDIT_SHORT_
    # DELTA_[MIN,MAX]=[0.20,0.30]: both 24300 (delta=0.2989, gamma=0.000696)
    # and 24400 (delta=0.2341, gamma=0.000615) qualify - the lowest-gamma
    # tie-break (prefer_lowest_gamma) picks 24400 (also happens to be closer
    # to the 0.25 target here, so this isn't purely a tie-break artifact).
    assert result["short"]["strike"] == 24400
    # The protective wing sits further OTM than the short CALL, i.e. higher.
    assert result["long"]["strike"] == 24600


def test_select_by_delta_prefer_lowest_gamma_picks_lower_gamma_over_closer_to_target():
    # SPOT=24000, T=7/365, sigma=0.15 (same constants used throughout this
    # file): four CE strikes 50 points apart all clear [0.20,0.30] delta -
    # 24350 (delta=0.2655) sits closest to the 0.25 target, but 24450
    # (delta=0.2050, the lowest-gamma of the four) is what prefer_lowest_
    # gamma should pick instead - a genuine disagreement between the two
    # tie-break rules, not a coincidental match.
    T = 7 / 365.0
    strikes = [24300, 24350, 24400, 24450]
    option_meta = make_option_meta("2026-07-10", strikes, [])
    candidate_prices = {
        key: options_pricing.bs_price(SPOT, meta["strike"], T, RISK_FREE_RATE, SIGMA_TRUE, "CE")
        for key, meta in option_meta["strikes_by_key"].items()
    }
    ce_keys = [f"NFO:NIFTY_CE_{s}" for s in strikes]

    by_gamma = options_selector._select_by_delta(
        candidate_prices, option_meta["strikes_by_key"], ce_keys, SPOT, T, "CE",
        delta_min=0.20, delta_max=0.30, delta_target=0.25, prefer_lowest_gamma=True,
    )
    by_target = options_selector._select_by_delta(
        candidate_prices, option_meta["strikes_by_key"], ce_keys, SPOT, T, "CE",
        delta_min=0.20, delta_max=0.30, delta_target=0.25, prefer_lowest_gamma=False,
    )

    gammas = {s: options_pricing.bs_gamma(SPOT, s, T, RISK_FREE_RATE, SIGMA_TRUE) for s in strikes}
    assert min(gammas, key=gammas.get) == 24450  # confirms the scenario actually disagrees

    assert by_gamma["strike"] == 24450
    assert by_target["strike"] == 24350


def test_select_by_delta_prefer_lowest_gamma_default_false_matches_iron_condor_behavior():
    # Iron Condor's own call sites never pass prefer_lowest_gamma - confirm
    # the default (False) still selects by closest-to-target, unaffected by
    # this new parameter's existence.
    T = 7 / 365.0
    strikes = [24100, 24200, 24300, 24400, 24500]
    option_meta = make_option_meta("2026-07-10", strikes, [])
    candidate_prices = {
        key: options_pricing.bs_price(SPOT, meta["strike"], T, RISK_FREE_RATE, SIGMA_TRUE, "CE")
        for key, meta in option_meta["strikes_by_key"].items()
    }
    ce_keys = [f"NFO:NIFTY_CE_{s}" for s in strikes]

    result = options_selector._select_by_delta(
        candidate_prices, option_meta["strikes_by_key"], ce_keys, SPOT, T, "CE",
        delta_min=STRATEGY_DELTA_MIN, delta_max=STRATEGY_DELTA_MAX, delta_target=STRATEGY_DELTA_TARGET,
    )
    assert result is not None
    expected_deltas = {
        strike: options_pricing.bs_delta(SPOT, strike, T, RISK_FREE_RATE, SIGMA_TRUE, "CE")
        for strike in strikes
    }
    in_band = {s: d for s, d in expected_deltas.items() if STRATEGY_DELTA_MIN <= d <= STRATEGY_DELTA_MAX}
    closest_strike = min(in_band, key=lambda s: abs(in_band[s] - STRATEGY_DELTA_TARGET))
    assert result["strike"] == closest_strike


def test_select_credit_spread_strikes_returns_none_without_a_valid_short():
    T = 7 / 365.0
    strikes = [23900, 24000, 24100]  # all deep ITM/ATM - no delta in band
    option_meta = make_option_meta("2026-07-10", strikes, strikes)
    quotes = synthetic_quotes(option_meta, T, "PE")
    candidate_prices = {k: v["last_price"] for k, v in quotes.items()}
    ce_keys = [f"NFO:NIFTY_CE_{s}" for s in strikes]
    pe_keys = [f"NFO:NIFTY_PE_{s}" for s in strikes]

    result = options_selector.select_credit_spread_strikes(
        "LONG", candidate_prices, option_meta["strikes_by_key"], ce_keys, pe_keys, SPOT, T
    )
    assert result is None


def test_select_credit_spread_strikes_returns_none_without_room_for_a_wing():
    T = 7 / 365.0
    strikes = list(range(23600, 23800, 100))  # short PE resolves to the lowest strike - no room for a wing below
    option_meta = make_option_meta("2026-07-10", strikes, strikes)
    quotes = synthetic_quotes(option_meta, T, "PE")
    candidate_prices = {k: v["last_price"] for k, v in quotes.items()}
    ce_keys = [f"NFO:NIFTY_CE_{s}" for s in strikes]
    pe_keys = [f"NFO:NIFTY_PE_{s}" for s in strikes]

    result = options_selector.select_credit_spread_strikes(
        "LONG", candidate_prices, option_meta["strikes_by_key"], ce_keys, pe_keys, SPOT, T
    )
    assert result is None


# --- select_debit_vertical_strikes ---

def test_select_debit_vertical_strikes_call_near_plus_wing_further_otm():
    T = 7 / 365.0
    strikes = list(range(23000, 25100, 100))
    option_meta = make_option_meta("2026-07-10", strikes, [])
    quotes = synthetic_quotes(option_meta, T, "CE")
    candidate_prices = {k: v["last_price"] for k, v in quotes.items()}
    ce_keys = [f"NFO:NIFTY_CE_{s}" for s in strikes]

    result = options_selector.select_debit_vertical_strikes("CE", candidate_prices, option_meta["strikes_by_key"], ce_keys, SPOT, T)

    assert result is not None
    # Same real numbers as the Iron Condor test above (identical default
    # delta band, since select_debit_vertical_strikes doesn't override it):
    # CE 24300 (delta 0.299) is the only strike in IRON_CONDOR_SHORT_DELTA_
    # [MIN,MAX]=[0.25,0.35], wing lands 2 strikes further OTM at 24500.
    assert result["near"]["strike"] == 24300
    assert result["far"]["strike"] == 24500


def test_select_debit_vertical_strikes_put_near_plus_wing_further_otm():
    T = 7 / 365.0
    strikes = list(range(23000, 25100, 100))
    option_meta = make_option_meta("2026-07-10", [], strikes)
    quotes = synthetic_quotes(option_meta, T, "PE")
    candidate_prices = {k: v["last_price"] for k, v in quotes.items()}
    pe_keys = [f"NFO:NIFTY_PE_{s}" for s in strikes]

    result = options_selector.select_debit_vertical_strikes("PE", candidate_prices, option_meta["strikes_by_key"], pe_keys, SPOT, T)

    assert result is not None
    assert result["near"]["strike"] < SPOT
    assert result["far"]["strike"] < result["near"]["strike"]  # wing further OTM = lower for a put


def test_select_debit_vertical_strikes_none_without_a_valid_near_leg():
    T = 7 / 365.0
    strikes = [23900, 24000, 24100]  # all ATM-ish, no strike in the 0.25-0.35 band
    option_meta = make_option_meta("2026-07-10", strikes, [])
    quotes = synthetic_quotes(option_meta, T, "CE")
    candidate_prices = {k: v["last_price"] for k, v in quotes.items()}
    ce_keys = [f"NFO:NIFTY_CE_{s}" for s in strikes]

    result = options_selector.select_debit_vertical_strikes("CE", candidate_prices, option_meta["strikes_by_key"], ce_keys, SPOT, T)
    assert result is None


# --- select_strangle_strikes ---

def test_select_strangle_strikes_both_sides_in_band():
    T = 7 / 365.0
    strikes = list(range(23000, 25100, 100))
    option_meta = make_option_meta("2026-07-10", strikes, strikes)
    ce_prices = synthetic_quotes(option_meta, T, "CE")
    pe_prices = synthetic_quotes(option_meta, T, "PE")
    candidate_prices = {
        **{k: v["last_price"] for k, v in ce_prices.items() if k.startswith("NFO:NIFTY_CE_")},
        **{k: v["last_price"] for k, v in pe_prices.items() if k.startswith("NFO:NIFTY_PE_")},
    }
    ce_keys = [f"NFO:NIFTY_CE_{s}" for s in strikes]
    pe_keys = [f"NFO:NIFTY_PE_{s}" for s in strikes]

    result = options_selector.select_strangle_strikes(
        candidate_prices, option_meta["strikes_by_key"], ce_keys, pe_keys, SPOT, T,
        delta_min=0.15, delta_max=0.25, delta_target=0.20,
    )

    assert result is not None
    assert 0.15 <= result["ce"]["delta"] <= 0.25
    assert 0.15 <= abs(result["pe"]["delta"]) <= 0.25
    # Both legs further OTM than the ATM strike, on their own respective sides.
    assert result["ce"]["strike"] > SPOT
    assert result["pe"]["strike"] < SPOT


def test_select_strangle_strikes_none_when_one_side_unresolvable():
    T = 7 / 365.0
    ce_strikes = list(range(23000, 25100, 100))
    option_meta = make_option_meta("2026-07-10", ce_strikes, [])  # no PE strikes at all
    quotes = synthetic_quotes(option_meta, T, "CE")
    candidate_prices = {k: v["last_price"] for k, v in quotes.items()}
    ce_keys = [f"NFO:NIFTY_CE_{s}" for s in ce_strikes]

    result = options_selector.select_strangle_strikes(
        candidate_prices, option_meta["strikes_by_key"], ce_keys, [], SPOT, T,
        delta_min=0.15, delta_max=0.25, delta_target=0.20,
    )
    assert result is None


# --- select_butterfly_strikes ---

def test_select_butterfly_strikes_symmetric_wings_around_atm():
    strikes = list(range(23000, 25100, 100))
    option_meta = make_option_meta("2026-07-10", strikes, [])
    T = 7 / 365.0
    quotes = synthetic_quotes(option_meta, T, "CE")
    candidate_prices = {k: v["last_price"] for k, v in quotes.items()}
    ce_keys = [f"NFO:NIFTY_CE_{s}" for s in strikes]

    result = options_selector.select_butterfly_strikes("CE", candidate_prices, option_meta["strikes_by_key"], ce_keys, SPOT)

    assert result is not None
    assert result["mid"]["strike"] == 24000  # closest strike to SPOT=24000
    assert result["low"]["strike"] == 23800  # 2 strikes below (100pt spacing, IRON_CONDOR_WING_STRIKES_AWAY=2)
    assert result["high"]["strike"] == 24200  # 2 strikes above


def test_select_butterfly_strikes_none_without_room_for_both_wings():
    strikes = [24000, 24100]  # mid resolves to an edge strike - no room for a wing on one side
    option_meta = make_option_meta("2026-07-10", strikes, [])
    T = 7 / 365.0
    quotes = synthetic_quotes(option_meta, T, "CE")
    candidate_prices = {k: v["last_price"] for k, v in quotes.items()}
    ce_keys = [f"NFO:NIFTY_CE_{s}" for s in strikes]

    result = options_selector.select_butterfly_strikes("CE", candidate_prices, option_meta["strikes_by_key"], ce_keys, SPOT)
    assert result is None
