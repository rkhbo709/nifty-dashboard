"""Black-Scholes option pricing/Greeks - pure math, no Kite/IO. Kite Connect
doesn't provide option Greeks directly, so this (combined with per-strike
implied volatility inverted from each strike's own live market price) is how
app.services.options_selector computes delta to pick a strike.
"""
import math

MIN_SIGMA = 0.01
MAX_SIGMA = 3.0
IV_BISECTION_ITERATIONS = 60
IV_TOLERANCE = 1e-6
MIN_TIME_TO_EXPIRY_YEARS = 1e-6  # floor to avoid division by zero right at/after expiry


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-x ** 2 / 2) / math.sqrt(2 * math.pi)


def _d1_d2(S: float, K: float, T: float, r: float, sigma: float) -> tuple[float, float]:
    T = max(T, MIN_TIME_TO_EXPIRY_YEARS)
    d1 = (math.log(S / K) + (r + sigma ** 2 / 2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    return d1, d2


def bs_price(S: float, K: float, T: float, r: float, sigma: float, option_type: str) -> float:
    """option_type is "CE" or "PE"."""
    T = max(T, MIN_TIME_TO_EXPIRY_YEARS)
    d1, d2 = _d1_d2(S, K, T, r, sigma)
    if option_type == "CE":
        return S * _norm_cdf(d1) - K * math.exp(-r * T) * _norm_cdf(d2)
    return K * math.exp(-r * T) * _norm_cdf(-d2) - S * _norm_cdf(-d1)


def bs_delta(S: float, K: float, T: float, r: float, sigma: float, option_type: str) -> float:
    """Call delta is N(d1) in (0, 1). Put delta is N(d1) - 1, in (-1, 0)."""
    d1, _ = _d1_d2(S, K, T, r, sigma)
    return _norm_cdf(d1) if option_type == "CE" else _norm_cdf(d1) - 1.0


def bs_gamma(S: float, K: float, T: float, r: float, sigma: float) -> float:
    """Same for a call and a put at the same strike/expiry - the rate of
    change of delta per point the underlying moves."""
    T = max(T, MIN_TIME_TO_EXPIRY_YEARS)
    d1, _ = _d1_d2(S, K, T, r, sigma)
    return _norm_pdf(d1) / (S * sigma * math.sqrt(T))


def bs_vega(S: float, K: float, T: float, r: float, sigma: float) -> float:
    """Same for a call and a put. Expressed per 1 point of IV (e.g. 0.20 ->
    0.21), not per 1% - divide by 100 at the display layer if IV is quoted
    in percent, matching the usual retail-platform convention."""
    T = max(T, MIN_TIME_TO_EXPIRY_YEARS)
    d1, _ = _d1_d2(S, K, T, r, sigma)
    return S * _norm_pdf(d1) * math.sqrt(T)


def bs_theta(S: float, K: float, T: float, r: float, sigma: float, option_type: str) -> float:
    """Per YEAR (the natural Black-Scholes unit) - divide by 365 at the
    display layer for the conventional "per day" decay figure."""
    T = max(T, MIN_TIME_TO_EXPIRY_YEARS)
    d1, d2 = _d1_d2(S, K, T, r, sigma)
    common = -(S * _norm_pdf(d1) * sigma) / (2 * math.sqrt(T))
    if option_type == "CE":
        return common - r * K * math.exp(-r * T) * _norm_cdf(d2)
    return common + r * K * math.exp(-r * T) * _norm_cdf(-d2)


def compute_greeks(market_price: float, S: float, K: float, T: float, r: float, option_type: str) -> dict | None:
    """Inverts this option's own implied volatility from its live market
    price, then returns {"iv", "delta", "gamma", "theta", "vega"} at that
    IV - the same inversion options_selector.py already does for delta-based
    strike selection, extended to the rest of the Greeks for display
    purposes. Returns None if the IV can't be resolved (see
    implied_volatility) - the caller should show that option's Greeks as
    unavailable rather than trust a bogus inverted volatility."""
    sigma = implied_volatility(market_price, S, K, T, r, option_type)
    if sigma is None:
        return None
    return {
        "iv": sigma,
        "delta": bs_delta(S, K, T, r, sigma, option_type),
        "gamma": bs_gamma(S, K, T, r, sigma),
        "theta": bs_theta(S, K, T, r, sigma, option_type) / 365,
        "vega": bs_vega(S, K, T, r, sigma) / 100,
    }


def implied_spot_for_delta(target_delta: float, K: float, T: float, r: float, sigma: float, option_type: str) -> float:
    """Inverse of bs_delta: solves for the underlying price S at which this
    strike's delta would equal target_delta (signed - negative for a PUT),
    holding T/sigma fixed at their current values (a single-moment snapshot,
    the same simplifying assumption bs_delta/bs_price already make - not a
    full vol-surface simulation). Bisects on d1 itself (N is monotonic, so
    this is well-behaved) rather than deriving a closed-form inverse-normal-
    CDF, matching implied_volatility's own bisection style below.

    Used to estimate what a spread would cost to close AT a future delta-
    based stop's trigger point, rather than only at its current price - see
    vwap_credit_strategy.estimate_risk_at_stop, which sizes credit-spread
    positions off this REALISTIC stop-triggered loss instead of the
    structure's full theoretical max loss (which the delta stop never lets
    it reach)."""
    T = max(T, MIN_TIME_TO_EXPIRY_YEARS)
    target_prob = target_delta if option_type == "CE" else target_delta + 1.0
    target_prob = min(max(target_prob, 1e-6), 1 - 1e-6)
    lo, hi = -10.0, 10.0
    for _ in range(IV_BISECTION_ITERATIONS):
        mid = (lo + hi) / 2
        if _norm_cdf(mid) < target_prob:
            lo = mid
        else:
            hi = mid
    d1 = (lo + hi) / 2
    return K * math.exp(d1 * sigma * math.sqrt(T) - (r + sigma ** 2 / 2) * T)


def implied_volatility(
    market_price: float, S: float, K: float, T: float, r: float, option_type: str
) -> float | None:
    """Bisection over sigma - simple and robust (no derivative/vega formula
    needed), and this runs rarely (only when selecting a strike, not on a
    hot path). Returns None if market_price falls outside what bs_price can
    produce over [MIN_SIGMA, MAX_SIGMA] (e.g. below intrinsic value or an
    otherwise stale/bad quote) - the caller should skip that strike rather
    than trust a bogus inverted volatility."""
    lo, hi = MIN_SIGMA, MAX_SIGMA
    price_lo = bs_price(S, K, T, r, lo, option_type)
    price_hi = bs_price(S, K, T, r, hi, option_type)
    if not (price_lo <= market_price <= price_hi):
        return None

    for _ in range(IV_BISECTION_ITERATIONS):
        mid = (lo + hi) / 2
        price_mid = bs_price(S, K, T, r, mid, option_type)
        if abs(price_mid - market_price) < IV_TOLERANCE:
            return mid
        if price_mid < market_price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2
