from fastapi import APIRouter, HTTPException

from app import ist_time, kite_client, state_store
from app.config import NIFTY_INDEX_KEY, TIMEFRAMES
from app.services import historical_pcr, market_data, options_selector, pcr_calc

router = APIRouter()


@router.get("/api/pcr")
def get_pcr(timeframe: str = "1d"):
    if timeframe != "1d" and timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"unknown timeframe {timeframe!r}")

    cache = market_data.get_cache()
    option_meta = cache["option_meta"]

    reference_oi = None
    if timeframe != "1d":
        if not kite_client.is_authenticated():
            raise HTTPException(status_code=409, detail="Kite not authenticated yet")
        tokens = [meta["instrument_token"] for meta in option_meta.get("strikes_by_key", {}).values()]
        reference_oi = historical_pcr.get_reference_oi(
            kite_client.get_kite(), timeframe, TIMEFRAMES[timeframe], tokens
        )

    result = pcr_calc.compute(cache["option_quotes"], option_meta, reference_oi)
    result["timeframe"] = timeframe
    result["updated_at"] = cache["updated_at"]
    return result


@router.get("/api/oi-by-strike")
def get_oi_by_strike(timeframe: str = "1d"):
    if timeframe != "1d" and timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"unknown timeframe {timeframe!r}")

    cache = market_data.get_cache()
    option_meta = cache["option_meta"]
    index_quote = cache["equity_quotes"].get(NIFTY_INDEX_KEY)
    spot = index_quote["last_price"] if index_quote else None

    reference_oi = None
    if timeframe != "1d":
        if not kite_client.is_authenticated():
            raise HTTPException(status_code=409, detail="Kite not authenticated yet")
        # Only the strikes near spot ever get displayed (see
        # compute_oi_by_strike's own narrowing) - fetching reference OI for
        # the WHOLE chain (~100-200 strikes) instead of just those took ~85s
        # in practice against Kite's rate limit, for data that was then
        # thrown away unused.
        tokens = pcr_calc.nearby_strike_tokens(option_meta, spot)
        reference_oi = historical_pcr.get_reference_oi(
            kite_client.get_kite(), timeframe, TIMEFRAMES[timeframe], tokens
        )

    # Greeks need years-to-expiry alongside spot - only computable once
    # there's an actual expiry resolved (an empty chain has none).
    T = options_selector._years_to_expiry(option_meta["expiry"]) if option_meta.get("expiry") else None

    strikes = pcr_calc.compute_oi_by_strike(
        cache["option_quotes"], option_meta, spot=spot, reference_oi_by_token=reference_oi, T=T,
    )
    current_pcr = pcr_calc.compute(cache["option_quotes"], option_meta)["pcr"]
    return {
        "expiry": option_meta.get("expiry"),
        "spot": spot,
        "strikes": strikes,
        "summary": pcr_calc.summarize_oi_by_strike(strikes, pcr=current_pcr),
        "timeframe": timeframe,
        "updated_at": cache["updated_at"],
    }


@router.get("/api/pcr/by-timeframe")
def get_pcr_by_timeframe(interval: str = "30m"):
    """One row per clock time, spaced by `interval` (5m/15m/30m/etc - see
    TIMEFRAMES, the same set already used for the OI-by-strike/PCR lookback
    selectors elsewhere) from market open to now - the PCR/OI reading as of
    each of those times today, compared against the current live reading,
    so you can tell a fresh short-term shift from a sustained one. Reads
    today's already-persisted per-minute samples (see
    app.services.intraday_history) instead of hitting Kite's historical API
    - no extra Kite calls, and no ~85s-per-fetch latency the old relative-
    lookback version had."""
    if interval not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"unknown interval {interval!r}")

    try:
        cache = market_data.get_cache()
        option_meta = cache["option_meta"]

        current = pcr_calc.compute(cache["option_quotes"], option_meta)
        today_str = ist_time.now_ist().date().isoformat()
        samples = state_store.get_intraday_samples(today_str)
        target_times = pcr_calc.generate_time_slots(TIMEFRAMES[interval])

        rows = pcr_calc.pcr_at_times(
            samples, target_times,
            current_pcr=current["pcr"], current_call_oi=current["call_oi"], current_put_oi=current["put_oi"],
        )
        rows.sort(key=lambda r: r["time"], reverse=True)  # most recent time first

        return {"expiry": option_meta.get("expiry"), "interval": interval, "rows": rows, "updated_at": cache["updated_at"]}
    except Exception as e:
        cache = market_data.get_cache()
        return {"expiry": cache.get("option_meta", {}).get("expiry"), "interval": interval, "rows": [], "error": str(e), "updated_at": cache.get("updated_at")}


@router.get("/api/most-active-options")
def get_most_active_options():
    """Top 5 NIFTY index Calls and Puts by today's traded volume - scoped to
    the index only for now (not individual F&O stocks, which would need an
    entirely new option-chain-per-stock data pipeline)."""
    cache = market_data.get_cache()
    option_meta = cache["option_meta"]
    result = pcr_calc.compute_most_active(cache["option_quotes"], option_meta)
    return {"expiry": option_meta.get("expiry"), **result, "updated_at": cache["updated_at"]}
