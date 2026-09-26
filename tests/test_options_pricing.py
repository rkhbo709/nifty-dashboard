import pytest

from app.services import options_pricing


# Classic textbook Black-Scholes example: S=100, K=100, T=1yr, r=5%, sigma=20%.
# Widely cited reference values (e.g. Hull's "Options, Futures, and Other
# Derivatives"): call ~10.45, put ~5.57, call delta ~0.637.
S, K, T, R, SIGMA = 100.0, 100.0, 1.0, 0.05, 0.20


def test_call_price_matches_known_reference_value():
    price = options_pricing.bs_price(S, K, T, R, SIGMA, "CE")
    assert price == pytest.approx(10.45, abs=0.05)


def test_put_price_matches_known_reference_value():
    price = options_pricing.bs_price(S, K, T, R, SIGMA, "PE")
    assert price == pytest.approx(5.57, abs=0.05)


def test_call_delta_matches_known_reference_value():
    delta = options_pricing.bs_delta(S, K, T, R, SIGMA, "CE")
    assert delta == pytest.approx(0.637, abs=0.01)


def test_put_delta_is_call_delta_minus_one():
    call_delta = options_pricing.bs_delta(S, K, T, R, SIGMA, "CE")
    put_delta = options_pricing.bs_delta(S, K, T, R, SIGMA, "PE")
    assert put_delta == pytest.approx(call_delta - 1.0, abs=1e-9)


def test_put_call_parity_holds():
    call_price = options_pricing.bs_price(S, K, T, R, SIGMA, "CE")
    put_price = options_pricing.bs_price(S, K, T, R, SIGMA, "PE")
    # C - P = S - K*e^(-rT)
    import math
    assert (call_price - put_price) == pytest.approx(S - K * math.exp(-R * T), abs=1e-6)


def test_deep_itm_call_delta_approaches_one():
    delta = options_pricing.bs_delta(S=100, K=50, T=0.1, r=R, sigma=SIGMA, option_type="CE")
    assert delta > 0.95


def test_deep_otm_call_delta_approaches_zero():
    delta = options_pricing.bs_delta(S=100, K=200, T=0.1, r=R, sigma=SIGMA, option_type="CE")
    assert delta < 0.05


def test_implied_volatility_round_trips():
    known_sigma = 0.22
    price = options_pricing.bs_price(S, K, T, R, known_sigma, "CE")
    recovered = options_pricing.implied_volatility(price, S, K, T, R, "CE")
    assert recovered == pytest.approx(known_sigma, abs=1e-4)


def test_implied_volatility_round_trips_for_puts():
    known_sigma = 0.35
    price = options_pricing.bs_price(S, K, T, R, known_sigma, "PE")
    recovered = options_pricing.implied_volatility(price, S, K, T, R, "PE")
    assert recovered == pytest.approx(known_sigma, abs=1e-4)


def test_implied_spot_for_delta_round_trips_for_calls():
    known_delta = options_pricing.bs_delta(S, K, T, R, SIGMA, "CE")
    recovered_spot = options_pricing.implied_spot_for_delta(known_delta, K, T, R, SIGMA, "CE")
    assert recovered_spot == pytest.approx(S, abs=1e-3)


def test_implied_spot_for_delta_round_trips_for_puts():
    known_delta = options_pricing.bs_delta(S, K, T, R, SIGMA, "PE")
    recovered_spot = options_pricing.implied_spot_for_delta(known_delta, K, T, R, SIGMA, "PE")
    assert recovered_spot == pytest.approx(S, abs=1e-3)


def test_implied_spot_for_delta_returns_a_higher_spot_for_a_higher_call_delta():
    # A call's delta increases as the underlying moves further ITM - so a
    # bigger target delta should imply a higher spot at the same strike.
    low_delta_spot = options_pricing.implied_spot_for_delta(0.20, K, T, R, SIGMA, "CE")
    high_delta_spot = options_pricing.implied_spot_for_delta(0.50, K, T, R, SIGMA, "CE")
    assert high_delta_spot > low_delta_spot


def test_implied_volatility_returns_none_for_impossible_price():
    # A price below intrinsic value / far outside any plausible vol range.
    result = options_pricing.implied_volatility(-5.0, S, K, T, R, "CE")
    assert result is None


def test_zero_time_to_expiry_does_not_crash():
    # Right at/after expiry - must not raise (division by zero guard).
    price = options_pricing.bs_price(S, K, 0.0, R, SIGMA, "CE")
    delta = options_pricing.bs_delta(S, K, 0.0, R, SIGMA, "CE")
    assert price >= 0
    assert 0 <= delta <= 1


def test_gamma_matches_known_reference_value():
    gamma = options_pricing.bs_gamma(S, K, T, R, SIGMA)
    assert gamma == pytest.approx(0.0188, abs=0.001)


def test_vega_matches_known_reference_value():
    # Raw formula (per 1.00/100% change in sigma) - the commonly-quoted
    # textbook vega (~0.375) is "per 1% change", i.e. this raw value / 100.
    vega = options_pricing.bs_vega(S, K, T, R, SIGMA)
    assert vega == pytest.approx(37.52, abs=0.1)


def test_call_theta_matches_known_reference_value():
    theta = options_pricing.bs_theta(S, K, T, R, SIGMA, "CE")
    assert theta == pytest.approx(-6.414, abs=0.05)


def test_put_theta_matches_known_reference_value():
    theta = options_pricing.bs_theta(S, K, T, R, SIGMA, "PE")
    assert theta == pytest.approx(-1.658, abs=0.05)


def test_compute_greeks_returns_iv_and_all_greeks():
    known_sigma = 0.22
    price = options_pricing.bs_price(S, K, T, R, known_sigma, "CE")
    greeks = options_pricing.compute_greeks(price, S, K, T, R, "CE")
    assert greeks["iv"] == pytest.approx(known_sigma, abs=1e-3)
    assert greeks["delta"] == pytest.approx(options_pricing.bs_delta(S, K, T, R, known_sigma, "CE"), abs=1e-6)
    assert greeks["gamma"] > 0
    assert greeks["vega"] > 0
    assert greeks["theta"] < 0  # calls decay away from expiry, away from a dividend-driven edge case


def test_compute_greeks_returns_none_when_iv_unresolvable():
    result = options_pricing.compute_greeks(-5.0, S, K, T, R, "CE")
    assert result is None
