"""Selects a current-week NIFTY option strike matching the VWAP strategy's
target delta band (app.config.STRATEGY_DELTA_MIN/MAX), so the strategy can
trade a delta-matched option instead of the future directly. Kite doesn't
provide Greeks, so delta is computed per-strike via Black-Scholes
(app.services.options_pricing), using an implied volatility inverted from
that strike's own market price - not a single flat assumed volatility.

select_strike_from_prices() is the pure selection logic (delta-band filter,
optionally ALSO a premium ceiling/floor - see STRATEGY_PREMIUM_MAX, VWAP-
specific (no floor) - then closest-to-STRATEGY_DELTA_TARGET tie-break among
whatever survives both filters) shared by both the live path here
(select_strike_by_delta, using a live kite.quote() snapshot) and the
backtest's historical path (app.services.backtest, using a past candle's
close instead of a live price) - so both pick the same way, just fed prices
from a different point in time.
"""
import datetime

from app.config import (
    CREDIT_SHORT_DELTA_MAX,
    CREDIT_SHORT_DELTA_MIN,
    CREDIT_SHORT_DELTA_TARGET,
    IRON_CONDOR_SHORT_DELTA_MAX,
    IRON_CONDOR_SHORT_DELTA_MIN,
    IRON_CONDOR_SHORT_DELTA_TARGET,
    IRON_CONDOR_WING_STRIKES_AWAY,
    NIFTY_INDEX_KEY,
    OPTIONS_MIN_DAYS_TO_EXPIRY,
    RISK_FREE_RATE,
    STRATEGY_DELTA_MAX,
    STRATEGY_DELTA_MIN,
    STRATEGY_DELTA_TARGET,
)
from app.services import instruments, market_data, options_pricing


def _years_to_expiry(expiry_str: str, as_of: datetime.date | None = None) -> float:
    expiry = datetime.date.fromisoformat(expiry_str)
    days = (expiry - (as_of or datetime.date.today())).days
    return max(days, 0) / 365.0


def select_strike_from_prices(
    direction: str, candidate_prices: dict, strikes_by_key: dict, spot: float, T: float,
    delta_min: float = STRATEGY_DELTA_MIN, delta_max: float = STRATEGY_DELTA_MAX,
    delta_target: float = STRATEGY_DELTA_TARGET,
    premium_min: float | None = None, premium_max: float | None = None,
    prefer_highest_gamma: bool = False,
) -> dict | None:
    """direction is "LONG" (CALL) or "SHORT" (PUT). candidate_prices is
    {key: price} - a price per contract at whatever single point in time the
    caller cares about (a live LTP, or a historical candle's close).
    strikes_by_key is the {key: {"strike", "lot_size", "tradingsymbol",
    "instrument_token"}} map from instruments.nearest_expiry_nifty_options().
    spot/T are the underlying price and years-to-expiry at that same point in
    time. Returns {"tradingsymbol", "strike", "lot_size", "instrument_token",
    "delta", "gamma", "ltp"} for the strike within [delta_min, delta_max]
    (and, if premium_min/premium_max are given, ALSO within that price
    range), or None if nothing clears every filter. delta_min/max/target
    default to VWAP's own STRATEGY_DELTA_* - other single-leg-long-option
    strategies (ORB, SMC) reuse the same default band, but can pass their
    own if they ever need a different one; premium_min/max default to None
    (no filter at all) for the same reason - only VWAP's own callers pass a
    premium_max (see config.STRATEGY_PREMIUM_MAX - no floor, a cheap option
    is fine). Doesn't touch Kite or the clock itself - callers resolve "what
    price, what spot, what T" for their own point in time.

    Among whatever survives the delta/premium filters, the actual pick is
    either the strike whose OWN delta sits closest to delta_target (the
    default), or - if prefer_highest_gamma is set - the strike with the
    highest gamma instead. Gamma measures how fast delta itself changes as
    the underlying moves, highest near the money - a highest-gamma pick
    trades delta-representativeness for a contract whose direction exposure
    accelerates fastest on a real move, at the cost of also being choppier
    on one that doesn't follow through. Not deployed live by default; a
    backtest-only option for a real A/B comparison first."""
    option_type = "CE" if direction == "LONG" else "PE"

    candidates = []
    for key, price in candidate_prices.items():
        meta = strikes_by_key.get(key)
        if not meta or not price:
            continue

        if premium_min is not None and price < premium_min:
            continue
        if premium_max is not None and price > premium_max:
            continue

        strike = meta["strike"]
        sigma = options_pricing.implied_volatility(price, spot, strike, T, RISK_FREE_RATE, option_type)
        if sigma is None:
            continue

        delta = options_pricing.bs_delta(spot, strike, T, RISK_FREE_RATE, sigma, option_type)
        if not (delta_min <= abs(delta) <= delta_max):
            continue

        candidates.append({
            "tradingsymbol": meta["tradingsymbol"],
            "strike": strike,
            "lot_size": meta["lot_size"],
            "instrument_token": meta["instrument_token"],
            "delta": delta,
            "gamma": options_pricing.bs_gamma(spot, strike, T, RISK_FREE_RATE, sigma),
            "ltp": price,
        })

    if not candidates:
        return None

    if prefer_highest_gamma:
        return max(candidates, key=lambda c: c["gamma"])
    return min(candidates, key=lambda c: abs(abs(c["delta"]) - delta_target))


def select_atm_strike_pair(option_meta: dict, spot: float) -> tuple[dict, dict] | None:
    """Returns (ce_meta, pe_meta) for the strike whose price is closest to
    spot - true "at the money" by strike distance, not delta-filtered (the
    short-straddle strategy sells both sides of the same strike, so there's
    no direction to pick a delta band for). Each meta is the
    {"strike","lot_size","tradingsymbol","instrument_token"} shape from
    strikes_by_key. Returns None if the chain has no strike with both a CE
    and a PE contract available - a straddle needs both legs at once."""
    strikes_by_key = option_meta.get("strikes_by_key", {})
    ce_keys = set(option_meta.get("by_type", {}).get("CE", []))
    pe_keys = set(option_meta.get("by_type", {}).get("PE", []))

    ce_by_strike = {strikes_by_key[k]["strike"]: strikes_by_key[k] for k in ce_keys if k in strikes_by_key}
    pe_by_strike = {strikes_by_key[k]["strike"]: strikes_by_key[k] for k in pe_keys if k in strikes_by_key}
    common_strikes = set(ce_by_strike) & set(pe_by_strike)
    if not common_strikes:
        return None

    atm_strike = min(common_strikes, key=lambda s: abs(s - spot))
    return ce_by_strike[atm_strike], pe_by_strike[atm_strike]


def _select_by_delta(
    candidate_prices: dict, strikes_by_key: dict, keys: list, spot: float, T: float, option_type: str,
    delta_min: float = IRON_CONDOR_SHORT_DELTA_MIN, delta_max: float = IRON_CONDOR_SHORT_DELTA_MAX,
    delta_target: float = IRON_CONDOR_SHORT_DELTA_TARGET,
    prefer_lowest_gamma: bool = False,
):
    """Returns {**meta, "ltp", "delta"} for the best match, or None - the
    live price and delta AT SELECTION TIME are included (not just the bare
    strikes_by_key meta) since callers need both to compute entry credit and,
    for a directional credit spread, the entry delta a later delta-based
    stop compares against (see vwap_credit_strategy.decide_exit_reason).

    Among candidates clearing the delta band, the default tie-break picks
    whichever sits closest to delta_target. prefer_lowest_gamma instead picks
    the LOWEST-gamma candidate - the mirror image of select_strike_from_
    prices' own prefer_highest_gamma (that one wants delta to move FAST for a
    bought option's directional bet; a written credit spread held overnight
    wants the opposite - a strike whose delta, and therefore P&L, moves as
    LITTLE as possible per point the underlying travels through a gap the
    strategy can't react to)."""
    best = None
    best_diff = None
    for key in keys:
        price = candidate_prices.get(key)
        meta = strikes_by_key.get(key)
        if not meta or not price:
            continue
        sigma = options_pricing.implied_volatility(price, spot, meta["strike"], T, RISK_FREE_RATE, option_type)
        if sigma is None:
            continue
        delta = options_pricing.bs_delta(spot, meta["strike"], T, RISK_FREE_RATE, sigma, option_type)
        if not (delta_min <= abs(delta) <= delta_max):
            continue
        if prefer_lowest_gamma:
            diff = options_pricing.bs_gamma(spot, meta["strike"], T, RISK_FREE_RATE, sigma)
        else:
            diff = abs(abs(delta) - delta_target)
        if best is None or diff < best_diff:
            best, best_diff = {**meta, "ltp": price, "delta": delta}, diff
    return best


def _select_wing(
    candidate_prices: dict, strikes_by_key: dict, keys: list, short_strike: float, direction: int,
    wing_strikes_away: int = IRON_CONDOR_WING_STRIKES_AWAY,
):
    # direction +1: wing further above (CE); -1: wing further below (PE).
    priced_keys = [k for k in keys if k in candidate_prices and k in strikes_by_key]
    strikes = sorted({strikes_by_key[k]["strike"] for k in priced_keys})
    if short_strike not in strikes:
        return None
    wing_index = strikes.index(short_strike) + direction * wing_strikes_away
    if wing_index < 0 or wing_index >= len(strikes):
        return None
    wing_strike = strikes[wing_index]
    wing_key = next((k for k in priced_keys if strikes_by_key[k]["strike"] == wing_strike), None)
    if not wing_key:
        return None
    return {**strikes_by_key[wing_key], "ltp": candidate_prices[wing_key]}


def select_iron_condor_strikes(
    candidate_prices: dict, strikes_by_key: dict, ce_keys: list, pe_keys: list, spot: float, T: float
) -> dict | None:
    """Picks a short CE and short PE (each the strike closest to
    IRON_CONDOR_SHORT_DELTA_TARGET in magnitude, within the configured
    band), then a long protective wing IRON_CONDOR_WING_STRIKES_AWAY strikes
    further OTM than each short - the wings are what actually bounds this
    structure's max loss, unlike a naked straddle. candidate_prices is
    {key: price} covering (at least) every CE/PE key in this expiry at
    whatever single point in time the caller cares about (a live snapshot,
    or a historical close). Returns {"short_ce","short_pe","long_ce",
    "long_pe"} (each the strikes_by_key meta shape), or None if a valid
    short-plus-wing combination can't be resolved on both sides."""
    short_ce = _select_by_delta(candidate_prices, strikes_by_key, ce_keys, spot, T, "CE")
    short_pe = _select_by_delta(candidate_prices, strikes_by_key, pe_keys, spot, T, "PE")
    if not short_ce or not short_pe:
        return None

    long_ce = _select_wing(candidate_prices, strikes_by_key, ce_keys, short_ce["strike"], +1)
    long_pe = _select_wing(candidate_prices, strikes_by_key, pe_keys, short_pe["strike"], -1)
    if not long_ce or not long_pe:
        return None

    return {"short_ce": short_ce, "short_pe": short_pe, "long_ce": long_ce, "long_pe": long_pe}


def select_strangle_strikes(
    candidate_prices: dict, strikes_by_key: dict, ce_keys: list, pe_keys: list, spot: float, T: float,
    delta_min: float, delta_max: float, delta_target: float,
) -> dict | None:
    """A BOUGHT strangle - both legs at the SAME delta band (caller passes
    its own, typically further OTM/cheaper than the sold structures above -
    see CLAUDE_STRATEGY_STRANGLE_DELTA_MIN/MAX), no wings (long options
    already have bounded risk - the premium paid). Returns {"ce","pe"} (each
    the strikes_by_key meta shape plus "ltp"/"delta"), or None if either
    side can't be resolved."""
    ce = _select_by_delta(candidate_prices, strikes_by_key, ce_keys, spot, T, "CE", delta_min=delta_min, delta_max=delta_max, delta_target=delta_target)
    pe = _select_by_delta(candidate_prices, strikes_by_key, pe_keys, spot, T, "PE", delta_min=delta_min, delta_max=delta_max, delta_target=delta_target)
    if not ce or not pe:
        return None
    return {"ce": ce, "pe": pe}


def select_debit_vertical_strikes(
    option_type: str, candidate_prices: dict, strikes_by_key: dict, keys: list, spot: float, T: float,
) -> dict | None:
    """A near-the-money leg plus a further-OTM wing, same option type - the
    debit-side counterpart of select_credit_spread_strikes (caller BUYS
    "near" and SELLS "far", a net debit, instead of credit_spread's own
    SELL-near/BUY-far). Also reused as-is for a Ratio Spread's own strike
    selection - a ratio spread is the SAME two strikes, only the leg
    quantities differ (2x on the far leg instead of 1x), which is the
    caller's concern, not this function's. Returns {"near","far"} (each the
    strikes_by_key meta shape plus "ltp"/"delta" on "near"), or None if
    either can't be resolved."""
    near = _select_by_delta(candidate_prices, strikes_by_key, keys, spot, T, option_type)
    if not near:
        return None
    wing_direction = +1 if option_type == "CE" else -1
    far = _select_wing(candidate_prices, strikes_by_key, keys, near["strike"], wing_direction)
    if not far:
        return None
    return {"near": near, "far": far}


def select_butterfly_strikes(
    option_type: str, candidate_prices: dict, strikes_by_key: dict, keys: list, spot: float,
) -> dict | None:
    """Classic single-type 1-2-1 butterfly: the strike closest to spot
    (sold 2x by the caller) plus a wing IRON_CONDOR_WING_STRIKES_AWAY
    strikes out on either side (bought 1x each by the caller) - pure
    distance-from-spot for the middle strike (same convention
    select_atm_strike_pair already uses), no delta/Greeks needed since a
    butterfly's edge is structural (defined risk, high probability near the
    middle strike), not a delta target. Returns {"low","mid","high"} (each
    the strikes_by_key meta shape plus "ltp"), or None if a valid
    wing-mid-wing combination can't be resolved."""
    priced_keys = [k for k in keys if k in candidate_prices and k in strikes_by_key]
    strikes = sorted({strikes_by_key[k]["strike"] for k in priced_keys})
    if not strikes:
        return None
    mid_strike = min(strikes, key=lambda s: abs(s - spot))
    mid_key = next(k for k in priced_keys if strikes_by_key[k]["strike"] == mid_strike)
    mid = {**strikes_by_key[mid_key], "ltp": candidate_prices[mid_key]}
    low = _select_wing(candidate_prices, strikes_by_key, keys, mid_strike, -1)
    high = _select_wing(candidate_prices, strikes_by_key, keys, mid_strike, +1)
    if not low or not high:
        return None
    return {"low": low, "mid": mid, "high": high}


def select_credit_spread_strikes(
    direction: str, candidate_prices: dict, strikes_by_key: dict, ce_keys: list, pe_keys: list, spot: float, T: float,
    wing_strikes_away: int = IRON_CONDOR_WING_STRIKES_AWAY,
) -> dict | None:
    """One-sided version of select_iron_condor_strikes, for a directional
    credit spread instead of a market-neutral condor: LONG -> sell a PUT
    (bull put spread, profits if the underlying holds above the short
    strike), SHORT -> sell a CALL (bear call spread). Uses its own, higher
    short-leg delta band (CREDIT_SHORT_DELTA_*) than the Iron Condor's
    conservative IRON_CONDOR_SHORT_DELTA_* - this structure has an actual
    directional signal behind it, so it targets more premium per trade at
    the cost of a higher probability the short strike gets tested.
    wing_strikes_away defaults to the shared IRON_CONDOR_WING_STRIKES_AWAY,
    but the caller (vwap_credit_strategy) passes its own CREDIT_WING_STRIKES_
    AWAY instead (see config.py, 2026-08-24) - Credit's wing width is tuned
    independently of Iron Condor's since they have different loss-tolerance/
    credit trade-offs. Ties within the delta band are broken by LOWEST
    gamma, not closest-to-target-delta (see _select_by_delta's
    prefer_lowest_gamma) - this position is meant to be held overnight, so a
    strike whose delta moves less per point the underlying travels is worth
    more than one merely closer to the target delta. Returns
    {"short", "long"} (each the strikes_by_key meta shape, plus "ltp" and,
    for the short leg, "delta" at selection time), or None if a valid
    short-plus-wing combination can't be resolved."""
    option_type = "PE" if direction == "LONG" else "CE"
    keys = pe_keys if direction == "LONG" else ce_keys
    wing_direction = -1 if direction == "LONG" else +1

    short_leg = _select_by_delta(
        candidate_prices, strikes_by_key, keys, spot, T, option_type,
        delta_min=CREDIT_SHORT_DELTA_MIN, delta_max=CREDIT_SHORT_DELTA_MAX, delta_target=CREDIT_SHORT_DELTA_TARGET,
        prefer_lowest_gamma=True,
    )
    if not short_leg:
        return None

    long_leg = _select_wing(
        candidate_prices, strikes_by_key, keys, short_leg["strike"], wing_direction,
        wing_strikes_away=wing_strikes_away,
    )
    if not long_leg:
        return None

    return {"short": short_leg, "long": long_leg}


def select_strike_by_delta(
    kite, direction: str,
    delta_min: float = STRATEGY_DELTA_MIN, delta_max: float = STRATEGY_DELTA_MAX,
    delta_target: float = STRATEGY_DELTA_TARGET,
    min_days_to_expiry: int = OPTIONS_MIN_DAYS_TO_EXPIRY,
    premium_min: float | None = None, premium_max: float | None = None,
) -> dict | None:
    """direction is "LONG" (buy a CALL) or "SHORT" (buy a PUT). Returns
    {"tradingsymbol", "strike", "lot_size", "instrument_token", "delta",
    "ltp", "expiry", "expiry_type"} for the best-matching strike, or None if
    nothing in the current chain falls in the target delta band (and premium
    band, if given), or the underlying/expiry/quotes can't be resolved.
    expiry_type ("weekly"/"monthly") is surfaced so it's visible wherever the
    selected option is displayed, not just buried in the tradingsymbol.

    Among strikes that clear the delta band (and premium band), the one
    actually chosen is simply whichever's own delta sits closest to
    delta_target (0.35 by default, the default band's midpoint) - the single
    most delta-representative strike among whatever premium_min/max already
    let through. delta_min/max/target default to VWAP's own STRATEGY_DELTA_*;
    premium_min/max default to None (no filter) - see
    select_strike_from_prices for the full reasoning on both.

    min_days_to_expiry rolls the chain forward past a soon-to-expire
    contract, same as the straddle/iron condor entry functions - VWAP/ORB/
    SMC all buy through this one function, so they get the same rollover
    for free without each strategy needing its own expiry-day check."""
    option_meta = instruments.nearest_expiry_nifty_options(kite, min_days_to_expiry=min_days_to_expiry)
    if not option_meta["expiry"]:
        return None

    option_type = "CE" if direction == "LONG" else "PE"
    keys = option_meta["by_type"][option_type]
    if not keys:
        return None

    index_quote = market_data.get_cache()["equity_quotes"].get(NIFTY_INDEX_KEY)
    if not index_quote:
        return None
    S = index_quote["last_price"]

    T = _years_to_expiry(option_meta["expiry"])
    quotes = kite.quote(keys)
    candidate_prices = {key: q["last_price"] for key, q in quotes.items() if q.get("last_price")}

    result = select_strike_from_prices(
        direction, candidate_prices, option_meta["strikes_by_key"], S, T, delta_min, delta_max, delta_target,
        premium_min=premium_min, premium_max=premium_max,
    )
    if result is None:
        return None

    return {**result, "expiry": option_meta["expiry"], "expiry_type": option_meta["expiry_type"]}
