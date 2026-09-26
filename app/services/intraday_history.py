"""Background sampler that snapshots the NIFTY spot price, market breadth,
PCR, and the top Call/Put OI strikes, persisting one sample per completed
minute to Firestore (via state_store) so the Overview tab's intraday charts
have something to draw. Reconstructing a full day from Kite's historical API
on every page load was ruled out as too heavy (50+ rate-limited requests);
instead this builds up today's series live, one sample at a time, the same
durable-log pattern already used for strategy_signals/straddle_events -
losing the in-memory market_data cache on a Cloud Run scale-down (this app
runs min-instances=0) would otherwise erase the whole day's history, not
just the latest tick.

The NIFTY spot candle needs a real open/high/low/close, not just a single
point-in-time reading - so this ticks far more often than it persists (every
INTRADAY_SAMPLE_SECONDS, close to market_data's own refresh cadence),
accumulating the running high/low across several sub-minute ticks in
_update_nifty_spot_accumulator, and only does the heavier breadth/PCR/OI
computation (and the actual Firestore write) once a clock minute completes.
Breadth/PCR/OI themselves are still single point-in-time readings taken at
that completion moment - only the NIFTY candle benefits from accumulating
across ticks, since it's the only one rendered as a candlestick.
"""
import asyncio
import logging

from app import ist_time, kite_client, state_store
from app.config import INTRADAY_SAMPLE_SECONDS, NIFTY50_SYMBOLS, NIFTY50_WEIGHTS, NIFTY_INDEX_KEY
from app.index_constituents import NIFTY500_SYMBOLS
from app.services import breadth_calc, market_data, pcr_calc
from app.services.market_data import VIX_KEY

logger = logging.getLogger(__name__)

MARKET_OPEN_TIME = "09:15"
MARKET_CLOSE_TIME = "15:30"

# "YYYY-MM-DD HH:MM" of the minute currently being accumulated, and its
# running open/high/low/close so far - module-level since sub-minute ticks
# need to share state across calls. Reset (not finalized/persisted) whenever
# the date changes, so a stale prior-day accumulator can never leak into
# today's series if this process happens to stay warm across midnight.
_current_minute_key: str | None = None
_minute_ohlc: dict | None = None


def _seed_ohlc(index_level: float | None) -> dict:
    return {"open": index_level, "high": index_level, "low": index_level, "close": index_level}


def _update_nifty_spot_accumulator(now, index_level: float | None) -> dict | None:
    """Returns {"time": "HH:MM", **ohlc} for the just-completed minute the
    instant the clock rolls into a new one, else None (still accumulating
    the current, not-yet-finished minute)."""
    global _current_minute_key, _minute_ohlc

    minute_key = now.strftime("%Y-%m-%d %H:%M")
    if _current_minute_key is None or _current_minute_key.split(" ")[0] != now.strftime("%Y-%m-%d"):
        _current_minute_key = minute_key
        _minute_ohlc = _seed_ohlc(index_level)
        return None

    if minute_key == _current_minute_key:
        if index_level is not None:
            if _minute_ohlc["open"] is None:
                _minute_ohlc.update(_seed_ohlc(index_level))
            else:
                _minute_ohlc["high"] = max(_minute_ohlc["high"], index_level)
                _minute_ohlc["low"] = min(_minute_ohlc["low"], index_level)
            _minute_ohlc["close"] = index_level
        return None

    completed_time = _current_minute_key.split(" ")[1]
    completed_ohlc = _minute_ohlc
    _current_minute_key = minute_key
    _minute_ohlc = _seed_ohlc(index_level)
    return {"time": completed_time, **completed_ohlc}


def _max_oi(option_quotes: dict, option_meta: dict, keys: list[str]) -> dict | None:
    strikes_by_key = option_meta.get("strikes_by_key", {})
    best_key, best_oi = None, -1
    for key in keys:
        quote = option_quotes.get(key)
        if not quote:
            continue
        if quote["oi"] > best_oi:
            best_key, best_oi = key, quote["oi"]
    if best_key is None:
        return None
    return {"strike": strikes_by_key[best_key]["strike"], "oi": best_oi}


def _in_market_hours() -> bool:
    return ist_time.is_past_ist_time(MARKET_OPEN_TIME) and not ist_time.is_past_ist_time(MARKET_CLOSE_TIME)


def take_sample() -> None:
    cache = market_data.get_cache()
    equity_quotes = cache["equity_quotes"]

    index_quote = equity_quotes.get(NIFTY_INDEX_KEY)
    index_level = index_quote["last_price"] if index_quote else None

    now = ist_time.now_ist()
    completed = _update_nifty_spot_accumulator(now, index_level)
    if completed is None:
        return  # still accumulating the current minute - nothing to persist yet

    option_quotes = cache["option_quotes"]
    option_meta = cache["option_meta"]
    # Max Call/Put OI specifically wants the nearest *weekly* contract, not
    # whatever "nearest expiry overall" resolves to (the two usually
    # coincide, but not in expiry week or a stretch with no weekly listed) -
    # see instruments.nearest_weekly_expiry_nifty_options().
    weekly_option_quotes = cache["weekly_option_quotes"]
    weekly_option_meta = cache["weekly_option_meta"]

    price_pairs = {
        symbol: (quote["last_price"], quote["ohlc"]["close"])
        for symbol in NIFTY50_SYMBOLS
        if (quote := equity_quotes.get(f"NSE:{symbol}"))
    }
    if not price_pairs:
        return
    breadth = breadth_calc.compute(price_pairs, weights=NIFTY50_WEIGHTS, index_level=index_level)

    # NIFTY 500 breadth - same "vs. previous close" math, just a much wider
    # universe (from wide_equity_quotes, not the NIFTY 50-only equity_quotes)
    # and no weights (no per-stock index-contribution number for this one).
    wide_equity_quotes = cache["wide_equity_quotes"]
    n500_price_pairs = {
        symbol: (quote["last_price"], quote["ohlc"]["close"])
        for symbol in NIFTY500_SYMBOLS
        if (quote := wide_equity_quotes.get(f"NSE:{symbol}"))
    }
    n500_breadth = breadth_calc.compute(n500_price_pairs) if n500_price_pairs else None

    vix_quote = equity_quotes.get(VIX_KEY)
    vix_value = vix_quote["last_price"] if vix_quote else None

    pcr_value = total_call_oi = total_put_oi = None
    if option_meta.get("keys"):
        pcr_result = pcr_calc.compute(option_quotes, option_meta)
        pcr_value = pcr_result["pcr"]
        total_call_oi = pcr_result["call_oi"]
        total_put_oi = pcr_result["put_oi"]

    max_call = max_put = None
    if weekly_option_meta.get("keys"):
        max_call = _max_oi(weekly_option_quotes, weekly_option_meta, weekly_option_meta.get("by_type", {}).get("CE", []))
        max_put = _max_oi(weekly_option_quotes, weekly_option_meta, weekly_option_meta.get("by_type", {}).get("PE", []))

    state_store.log_intraday_sample(now.date().isoformat(), {
        "time": completed["time"],
        "nifty_spot_open": completed["open"],
        "nifty_spot_high": completed["high"],
        "nifty_spot_low": completed["low"],
        "nifty_spot_close": completed["close"],
        "advances": breadth["advances"],
        "declines": breadth["declines"],
        "unchanged": breadth["unchanged"],
        "n500_advances": n500_breadth["advances"] if n500_breadth else None,
        "n500_declines": n500_breadth["declines"] if n500_breadth else None,
        "n500_unchanged": n500_breadth["unchanged"] if n500_breadth else None,
        "vix": vix_value,
        "pcr": pcr_value,
        "total_call_oi": total_call_oi,
        "total_put_oi": total_put_oi,
        "weekly_expiry": weekly_option_meta.get("expiry"),
        "max_call_oi_strike": max_call["strike"] if max_call else None,
        "max_call_oi": max_call["oi"] if max_call else None,
        "max_put_oi_strike": max_put["strike"] if max_put else None,
        "max_put_oi": max_put["oi"] if max_put else None,
    })


async def sample_loop() -> None:
    while True:
        try:
            if kite_client.is_authenticated() and _in_market_hours():
                # take_sample() blocks on real Kite/Firestore calls - see
                # vwap_strategy.strategy_loop's comment.
                await asyncio.to_thread(take_sample)
        except Exception:
            logger.exception("intraday history sampling failed")
        await asyncio.sleep(INTRADAY_SAMPLE_SECONDS)
