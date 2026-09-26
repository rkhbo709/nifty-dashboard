import datetime

from app.config import PCR_CHANGE_SIGNAL_THRESHOLD, RISK_FREE_RATE
from app.services import market_overview_calc, options_pricing


def compute(option_quotes: dict, option_meta: dict, reference_oi_by_token: dict | None = None) -> dict:
    """option_quotes is a kite.quote() response keyed by "NFO:<tradingsymbol>",
    each value having an "oi" (open interest) field. option_meta comes from
    instruments.nearest_expiry_nifty_options() and tells us which keys are
    calls vs puts (and, via strikes_by_key, each key's instrument_token).

    reference_oi_by_token, if given (instrument_token -> OI at some earlier
    point, from historical_pcr.get_reference_oi), adds call_oi_change,
    put_oi_change, pcr_reference, and pcr_change - so the PCR card can show
    not just the current snapshot but how it's moved over the selected
    timeframe, the same "current vs N-minutes-ago" pattern breadth_calc uses
    for market breadth."""
    ce_keys = set(option_meta.get("by_type", {}).get("CE", []))
    pe_keys = set(option_meta.get("by_type", {}).get("PE", []))

    call_oi = sum(q["oi"] for key, q in option_quotes.items() if key in ce_keys)
    put_oi = sum(q["oi"] for key, q in option_quotes.items() if key in pe_keys)

    pcr = put_oi / call_oi if call_oi else None

    result = {
        "expiry": option_meta.get("expiry"),
        "call_oi": call_oi,
        "put_oi": put_oi,
        "pcr": pcr,
    }

    if reference_oi_by_token is not None:
        strikes_by_key = option_meta.get("strikes_by_key", {})

        def _reference_total(keys):
            return sum(
                reference_oi_by_token.get(strikes_by_key[key]["instrument_token"], 0)
                for key in keys
                if key in strikes_by_key
            )

        call_oi_ref = _reference_total(ce_keys)
        put_oi_ref = _reference_total(pe_keys)
        pcr_ref = put_oi_ref / call_oi_ref if call_oi_ref else None

        result["call_oi_change"] = call_oi - call_oi_ref
        result["put_oi_change"] = put_oi - put_oi_ref
        result["pcr_reference"] = pcr_ref
        result["pcr_change"] = (pcr - pcr_ref) if (pcr is not None and pcr_ref is not None) else None

    return result


def classify_pcr_change_signal(pcr_change: float | None, threshold: float = PCR_CHANGE_SIGNAL_THRESHOLD) -> str | None:
    """BUY if PCR has risen by more than `threshold` over the window - more
    put OI building relative to calls, which reads as bullish under the same
    convention app.services.market_bias.classify_bias already uses for the
    ABSOLUTE PCR level (higher PCR = bullish). SELL if it's fallen by more
    than that. NEUTRAL for anything smaller - not a real directional shift,
    just noise. None if there's no reference data for this window at all."""
    if pcr_change is None:
        return None
    if pcr_change > threshold:
        return "BUY"
    if pcr_change < -threshold:
        return "SELL"
    return "NEUTRAL"


def generate_time_slots(interval_minutes: int, market_open: str = "09:15", market_close: str = "15:30") -> list[str]:
    """Every clock time from market_open up to and including market_close,
    spaced by interval_minutes - the "09:30, 10:00, 10:30, ..." row list
    /api/pcr/by-timeframe builds its table from, at whatever granularity
    (5/15/30 min, etc.) the caller picks. Always generates the FULL day's
    slots regardless of the actual current time - pcr_at_times is what
    skips any slot that hasn't happened yet, so this doesn't need to know
    "now" itself."""
    start = datetime.datetime.strptime(market_open, "%H:%M")
    end = datetime.datetime.strptime(market_close, "%H:%M")
    slots = []
    t = start
    while t <= end:
        slots.append(t.strftime("%H:%M"))
        t += datetime.timedelta(minutes=interval_minutes)
    return slots


def pcr_at_times(
    samples: list[dict], target_times: list[str],
    current_pcr: float | None, current_call_oi: float | None = None, current_put_oi: float | None = None,
) -> list[dict]:
    """One row per clock time in target_times (e.g. "09:30", "10:00") - the
    PCR/OI reading from the nearest completed intraday sample AT OR BEFORE
    that time (samples is today's app.services.intraday_history series, one
    per completed minute, each carrying "time"/"pcr"/"total_call_oi"/
    "total_put_oi" - see intraday_history.take_sample), compared against the
    current live reading. samples need not be pre-sorted - sorted here by
    "time" to make the "nearest preceding" search correct regardless of
    fetch order. A target time later than the most recent sample (hasn't
    happened yet, or the market hasn't opened) is skipped entirely rather
    than shown as an empty row."""
    ordered = sorted(samples, key=lambda s: s["time"])
    if not ordered:
        return []
    latest_time = ordered[-1]["time"]

    rows = []
    for target in target_times:
        if target > latest_time:
            continue  # hasn't happened yet today - don't show a stale old sample as if it were this time
        candidates = [s for s in ordered if s["time"] <= target]
        if not candidates:
            continue
        sample = candidates[-1]
        pcr_then = sample.get("pcr")
        call_oi_then = sample.get("total_call_oi")
        put_oi_then = sample.get("total_put_oi")
        pcr_change = (current_pcr - pcr_then) if (current_pcr is not None and pcr_then is not None) else None
        call_oi_change = (
            (current_call_oi - call_oi_then) if (current_call_oi is not None and call_oi_then is not None) else None
        )
        put_oi_change = (
            (current_put_oi - put_oi_then) if (current_put_oi is not None and put_oi_then is not None) else None
        )
        rows.append({
            "time": target,
            "call_oi": call_oi_then,
            "put_oi": put_oi_then,
            "call_oi_change": call_oi_change,
            "put_oi_change": put_oi_change,
            "pcr": pcr_then,
            "pcr_now": current_pcr,
            "pcr_change": pcr_change,
            "signal": classify_pcr_change_signal(pcr_change),
        })
    return rows


def nearby_strike_tokens(option_meta: dict, spot: float | None, num_strikes: int = 10) -> list[int]:
    """Instrument tokens (both CE and PE) for the num_strikes strikes nearest
    to spot - the same narrowing compute_oi_by_strike itself applies before
    display, exposed separately so a caller needing to fetch something per-
    token IN ADVANCE (like reference OI for the "change" columns, an
    expensive rate-limited Kite historical call per token) isn't stuck
    paying for every strike in the whole chain (~100-200 tokens, which at
    Kite's ~3 req/sec cap took ~85s in practice) when only the ~20 nearest
    strikes will ever actually be shown. Returns every token if there's no
    spot to narrow around, or the chain is already small."""
    strikes_by_key = option_meta.get("strikes_by_key", {})
    if not strikes_by_key:
        return []
    if spot is None:
        return [meta["instrument_token"] for meta in strikes_by_key.values()]

    unique_strikes = {meta["strike"] for meta in strikes_by_key.values()}
    if len(unique_strikes) <= num_strikes * 2:
        return [meta["instrument_token"] for meta in strikes_by_key.values()]

    kept_strikes = set(sorted(unique_strikes, key=lambda s: abs(s - spot))[: num_strikes * 2])
    return [meta["instrument_token"] for meta in strikes_by_key.values() if meta["strike"] in kept_strikes]


def compute_most_active(option_quotes: dict, option_meta: dict, top_n: int = 5) -> dict:
    """Top top_n Calls and Puts by today's traded VOLUME, not open interest -
    a genuinely different read from compute_oi_by_strike: OI is the standing
    position count built up over time, volume is how much actually changed
    hands TODAY - "where the action is right now" versus "where accumulated
    interest already sits". Zero-volume contracts are dropped rather than
    padding the list with untraded strikes."""
    strikes_by_key = option_meta.get("strikes_by_key", {})
    ce_keys = option_meta.get("by_type", {}).get("CE", [])
    pe_keys = option_meta.get("by_type", {}).get("PE", [])

    def _top_rows(keys):
        rows = []
        for key in keys:
            quote = option_quotes.get(key)
            meta = strikes_by_key.get(key)
            if not quote or not meta:
                continue
            volume = quote.get("volume", 0)
            if not volume:
                continue
            rows.append({
                "tradingsymbol": meta["tradingsymbol"],
                "strike": meta["strike"],
                "volume": volume,
                "oi": quote.get("oi", 0),
                "ltp": quote.get("last_price"),
            })
        rows.sort(key=lambda r: r["volume"], reverse=True)
        return rows[:top_n]

    return {"calls": _top_rows(ce_keys), "puts": _top_rows(pe_keys)}


def compute_oi_by_strike(
    option_quotes: dict,
    option_meta: dict,
    spot: float | None = None,
    num_strikes: int = 10,
    reference_oi_by_token: dict | None = None,
    T: float | None = None,
    r: float = RISK_FREE_RATE,
) -> list[dict]:
    """Per-strike Open Interest snapshot - {strike, call_oi, put_oi} for every
    strike in the current expiry with a quote on at least one side, sorted by
    strike ascending. The classic option-chain "OI wall" view, distinct from
    a single strike tracked over time (see intraday_history.py's max-OI
    sampling). A full chain is ~40-100 strikes - too many to usefully show in
    one bar list - so when `spot` is given this narrows to the `num_strikes`
    strikes nearest to it on each side; without a spot, every strike with any
    OI data is returned.

    reference_oi_by_token, if given (same shape as compute()'s own reference
    - instrument_token -> OI at some earlier point), adds call_oi_change/
    put_oi_change per row.

    T (years to expiry), if given alongside `spot`, additionally inverts each
    option's own implied volatility from its live price and adds
    call_iv/call_delta/call_gamma/call_theta/call_vega (and the put_
    equivalents) per row - see options_pricing.compute_greeks. Left out
    entirely (not just None) when T isn't supplied, since computing Greeks
    without a real spot/expiry wouldn't mean anything."""
    strikes_by_key = option_meta.get("strikes_by_key", {})
    ce_keys = set(option_meta.get("by_type", {}).get("CE", []))
    pe_keys = set(option_meta.get("by_type", {}).get("PE", []))

    by_strike: dict[float, dict] = {}
    for key, quote in option_quotes.items():
        meta = strikes_by_key.get(key)
        if not meta:
            continue
        option_type = "CE" if key in ce_keys else "PE" if key in pe_keys else None
        if option_type is None:
            continue
        prefix = "call" if option_type == "CE" else "put"

        strike = meta["strike"]
        row = by_strike.setdefault(strike, {"strike": strike, "call_oi": 0, "put_oi": 0})
        oi = quote.get("oi", 0)
        row[f"{prefix}_oi"] = oi

        if reference_oi_by_token is not None:
            reference_oi = reference_oi_by_token.get(meta["instrument_token"], 0)
            row[f"{prefix}_oi_change"] = oi - reference_oi

        price = quote.get("last_price")
        if spot is not None and T is not None and price:
            greeks = options_pricing.compute_greeks(price, spot, strike, T, r, option_type)
            if greeks:
                row[f"{prefix}_iv"] = greeks["iv"]
                row[f"{prefix}_delta"] = greeks["delta"]
                row[f"{prefix}_gamma"] = greeks["gamma"]
                row[f"{prefix}_theta"] = greeks["theta"]
                row[f"{prefix}_vega"] = greeks["vega"]

    rows = list(by_strike.values())
    if spot is not None and len(rows) > num_strikes * 2:
        rows.sort(key=lambda r: abs(r["strike"] - spot))
        rows = rows[: num_strikes * 2]

    rows.sort(key=lambda r: r["strike"])
    return rows


def summarize_oi_by_strike(
    strikes: list[dict], pcr: float | None = None,
    spot: float | None = None, max_distance_points: float | None = None,
) -> dict | None:
    """Plain-language read of an OI-by-strike snapshot (the rows
    compute_oi_by_strike already returns) - the standard option-chain
    interpretation: the strike with the single highest Call OI is read as
    the nearest strong resistance (call writers are positioned expecting
    price to stay below it), the strike with the highest Put OI as the
    nearest strong support (put writers expect price to hold above it), and
    max pain (see market_overview_calc.compute_max_pain) as the level
    option writers collectively benefit most from at expiry. None if there
    are no strikes to summarize at all.

    spot/max_distance_points, if BOTH given, change the pick from "the single
    highest-OI strike, full stop" to "the highest-OI strike that's also
    within max_distance_points of spot" - walking down the OI ranking until
    one qualifies, rather than a hard cutoff that could return nothing. Real
    incident motivating this (vwap_credit_strategy's OI-level entry gate,
    2026-07-27): the single highest-OI strike can sit far enough from spot
    (a real case had it 235 points away, more than the day's entire range)
    that a bounded wait for price to reach it never resolves - the level is
    real, just not one that's realistically in play for a same-day
    confirmation. Left as plain single-max (the original behavior, exactly)
    when spot/max_distance_points aren't given - the PCR dashboard's own
    reading of this stays unchanged."""
    if not strikes:
        return None

    def _pick(oi_key):
        ranked = sorted(strikes, key=lambda r: r.get(oi_key, 0), reverse=True)
        if spot is not None and max_distance_points is not None:
            for row in ranked:
                if abs(row["strike"] - spot) <= max_distance_points:
                    return row
        return ranked[0]

    resistance_row = _pick("call_oi")
    support_row = _pick("put_oi")
    max_pain = market_overview_calc.compute_max_pain(strikes)

    return {
        "resistance_strike": resistance_row["strike"],
        "resistance_call_oi": resistance_row.get("call_oi", 0),
        "support_strike": support_row["strike"],
        "support_put_oi": support_row.get("put_oi", 0),
        "max_pain": max_pain,
        "pcr": pcr,
    }
