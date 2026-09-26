"""Classifies a market-wide directional bias from PCR: bullish when PCR
reads above STRATEGY_BULLISH_PCR_MIN, bearish when below
STRATEGY_BEARISH_PCR_MAX, neutral in between. Advisory only, in both the
live strategies (VWAP/ORB/SMC) and their backtests - it's recorded alongside
every signal/entry for reference, but never gates whether a trade happens.
Requiring PCR (or PCR+A/D together, an earlier design) to agree with a
signal's direction turned out to filter out most real trade opportunities,
cutting trade count far more than intended, so this is deliberately
non-blocking now.

get_live_bias() is free - it reads the already-refreshing market_data cache,
the same live quotes the rest of the dashboard uses. compute_historical_bias_
series() is the backtest equivalent and is NOT free: it reconstructs PCR
minute-by-minute for one historical day (one historical_data call per option
strike) since the backtest records the bias at the exact minute each signal
fired, not just once for the whole day. Every day it's asked about is
already-completed history (backtest never includes today), so its result
never changes - cached in-process forever (no TTL needed) so re-running a
backtest over overlapping days doesn't re-pay this cost every time.
"""
import datetime
import logging
import time

from app.config import (
    NIFTY50_SYMBOLS,
    STRATEGY_BEARISH_PCR_MAX,
    STRATEGY_BULLISH_PCR_MIN,
)
from app.services import breadth_calc, instruments, market_data, pcr_calc

logger = logging.getLogger(__name__)

RATE_LIMIT_SLEEP_SECONDS = 0.34  # keeps us under Kite's ~3 req/sec cap
MARKET_OPEN = datetime.time(9, 15)
MARKET_CLOSE = datetime.time(15, 30)

# day.isoformat() -> {"HH:MM": bias} - permanent (no TTL) since every day
# this is ever asked about is already-completed history that won't change.
_bias_series_cache: dict = {}


def classify_bias(pcr: float | None) -> str | None:
    if pcr is None:
        return None
    if pcr > STRATEGY_BULLISH_PCR_MIN:
        return "bullish"
    if pcr < STRATEGY_BEARISH_PCR_MAX:
        return "bearish"
    return None


def get_live_bias() -> dict:
    """{"bias", "pcr", "ad_ratio"} from the current live market_data cache -
    no extra Kite calls, since the strategy's own tick loop already keeps
    this cache warm for other reasons."""
    cache = market_data.get_cache()
    equity_quotes = cache["equity_quotes"]
    price_pairs = {
        symbol: (quote["last_price"], quote["ohlc"]["close"])
        for symbol in NIFTY50_SYMBOLS
        if (quote := equity_quotes.get(f"NSE:{symbol}"))
    }
    ad_ratio = breadth_calc.compute(price_pairs)["advance_decline_ratio"] if price_pairs else None

    option_meta = cache["option_meta"]
    pcr = None
    if option_meta.get("keys"):
        pcr = pcr_calc.compute(cache["option_quotes"], option_meta)["pcr"]

    return {"bias": classify_bias(pcr), "pcr": pcr, "ad_ratio": ad_ratio}


def _minute_map(candles: list[dict]) -> dict:
    return {c["date"].strftime("%H:%M"): c for c in candles}


def compute_historical_bias_series(kite, day: datetime.date) -> dict:
    """Returns {"HH:MM": "bullish"|"bearish"|None} for every minute of the
    given historical trading day, from PCR alone (see module docstring - A/D
    no longer gates the decision, so it's no longer worth fetching an entire
    NIFTY50 stock's-worth of minute candles just to compute it here; this
    dropped ~50 historical_data calls per backtest day). Cached forever per
    day (see _bias_series_cache) - a backtest re-run over an overlapping
    window shouldn't re-pay this."""
    cache_key = day.isoformat()
    if cache_key in _bias_series_cache:
        return _bias_series_cache[cache_key]

    from_dt = datetime.datetime.combine(day, MARKET_OPEN)
    to_dt = datetime.datetime.combine(day, MARKET_CLOSE)

    option_meta = instruments.nearest_expiry_nifty_options(kite)
    strikes_by_key = option_meta.get("strikes_by_key", {})
    option_minutes = {}
    for key, meta in strikes_by_key.items():
        try:
            candles = kite.historical_data(meta["instrument_token"], from_dt, to_dt, "minute", oi=True)
            if candles:
                option_minutes[key] = _minute_map(candles)
        except Exception:
            logger.exception("historical_data fetch failed for %s", key)
        time.sleep(RATE_LIMIT_SLEEP_SECONDS)

    ce_keys = option_meta.get("by_type", {}).get("CE", [])
    pe_keys = option_meta.get("by_type", {}).get("PE", [])

    all_minutes = sorted({minute for minutes in option_minutes.values() for minute in minutes})

    bias_by_minute = {}
    for minute in all_minutes:
        call_oi = {
            key: option_minutes[key][minute]["oi"]
            for key in ce_keys
            if key in option_minutes and minute in option_minutes[key]
        }
        put_oi = {
            key: option_minutes[key][minute]["oi"]
            for key in pe_keys
            if key in option_minutes and minute in option_minutes[key]
        }
        pcr = None
        if call_oi and put_oi:
            total_call_oi = sum(call_oi.values())
            total_put_oi = sum(put_oi.values())
            pcr = total_put_oi / total_call_oi if total_call_oi else None

        bias_by_minute[minute] = classify_bias(pcr)

    _bias_series_cache[cache_key] = bias_by_minute
    return bias_by_minute


def bias_at(bias_series: dict, candle_date) -> str | None:
    """Bias at (or the nearest preceding minute to) a given candle
    timestamp - mirrors backtest._price_lookup's nearest-preceding
    fallback, since a signal's exact minute might fall in a data gap."""
    hh_mm = candle_date.strftime("%H:%M")
    if hh_mm in bias_series:
        return bias_series[hh_mm]
    earlier = [m for m in bias_series if m <= hh_mm]
    return bias_series[max(earlier)] if earlier else None
