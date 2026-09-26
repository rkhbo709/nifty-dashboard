"""Pure calculation functions for the Nifty 50 Overview tab - pivot points,
max pain, and a VIX-based Fear/Greed gauge score. No Kite/Firestore
dependency (fed already-fetched quotes/OI data by the caller), matching the
existing depth of breadth_calc.py/pcr_calc.py.
"""


def compute_pivot_points(prev_high: float, prev_low: float, prev_close: float) -> dict:
    """Classic floor-trader pivot formula, from the PRIOR trading day's
    high/low/close. Central pivot is the "fair value" reference for the new
    session; R1/R2 and S1/S2 are the standard first/second resistance and
    support levels derived from it."""
    pivot = (prev_high + prev_low + prev_close) / 3
    r1 = 2 * pivot - prev_low
    r2 = pivot + (prev_high - prev_low)
    s1 = 2 * pivot - prev_high
    s2 = pivot - (prev_high - prev_low)
    return {"pivot": pivot, "r1": r1, "r2": r2, "s1": s1, "s2": s2}


def compute_cpr(prev_high: float, prev_low: float, prev_close: float) -> dict:
    """Central Pivot Range - same prior-day inputs as compute_pivot_points,
    plus a top/bottom band (TC/BC) around the same central pivot. Unlike a
    single pivot LINE, the CPR's WIDTH is itself a widely-used signal for
    Indian index trading: a narrow CPR suggests the prior session compressed
    into a tight range and today is more likely to break out/trend, while a
    wide CPR suggests today is more likely to stay range-bound - directly
    complementary to this app's own ADX trend gate (see
    config.TREND_STRATEGY_MIN_ADX), not a replacement for the classic
    R2/R1/pivot/S1/S2 levels above. bc/tc are swapped if bc ends up above tc
    (possible depending on where prev_close sits in the day's range) so tc
    is always the upper band."""
    pivot = (prev_high + prev_low + prev_close) / 3
    bc = (prev_high + prev_low) / 2
    tc = 2 * pivot - bc
    if bc > tc:
        bc, tc = tc, bc
    return {"pivot": pivot, "bc": bc, "tc": tc, "width": tc - bc}


def compute_max_pain(oi_by_strike: list[dict]) -> float | None:
    """oi_by_strike is the {strike, call_oi, put_oi} row shape
    pcr_calc.compute_oi_by_strike already returns. Max pain is the strike
    at which option WRITERS (sellers) collectively owe the least payout if
    NIFTY settled there at expiry - equivalently, the strike minimizing
    total intrinsic value paid out across every ITM call and put. Standard
    "max pain" definition; None if there's no OI data to work from."""
    if not oi_by_strike:
        return None

    strikes = [row["strike"] for row in oi_by_strike]
    best_strike = None
    best_payout = None
    for candidate in strikes:
        payout = 0.0
        for row in oi_by_strike:
            if row["strike"] <= candidate:
                payout += (candidate - row["strike"]) * row.get("call_oi", 0)
            if row["strike"] >= candidate:
                payout += (row["strike"] - candidate) * row.get("put_oi", 0)
        if best_payout is None or payout < best_payout:
            best_payout = payout
            best_strike = candidate
    return best_strike


def compute_fear_greed_score(vix: float) -> dict:
    """A simple linear VIX-to-0..100-"greed" mapping (lower VIX = more
    complacency/greed, higher VIX = more fear) - VIX<=10 reads as maximum
    greed (100), VIX>=30 as maximum fear (0), linear in between. There's no
    single universally standardized India-specific version of this index (unlike
    CNN's US Fear & Greed Index, which blends several inputs) - treat this as
    a rough directional read off VIX alone, not a precise benchmark."""
    if vix <= 10:
        score = 100.0
    elif vix >= 30:
        score = 0.0
    else:
        score = 100.0 - ((vix - 10) / 20) * 100.0

    if score >= 75:
        label = "Extreme Greed"
    elif score >= 55:
        label = "Greed"
    elif score >= 45:
        label = "Neutral"
    elif score >= 25:
        label = "Fear"
    else:
        label = "Extreme Fear"

    return {"score": round(score, 1), "label": label, "vix": vix}
