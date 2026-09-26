"""On-demand simulation of the intraday NIFTY spot/breadth/PCR/max-OI charts,
using a real recent trading day's actual historical data - intraday_history.py
only starts sampling live from whenever it's enabled, so there's no way to see
what a full day looks like until one has actually played out under it. This
replays the most recent day Kite has minute data for.

Preview only: unlike intraday_history.py's live sampler, this never writes
to Firestore (state_store) - it can't leak fake data into what the live
sampler will store once the market is actually open, and the response is
simply handed back to the caller to render in place.

Heavier than the live sampler by design: one historical_data call for the
NIFTY index itself, plus one per NIFTY50 stock (breadth) and one per
currently-listed option strike (PCR/max-OI), each rate-limited to Kite's ~3
req/sec cap - a full run is roughly 150 calls, ~30-50 seconds.
"""
import datetime
import logging
import time

from app import ist_time
from app.services import breadth_calc, instruments

logger = logging.getLogger(__name__)

RATE_LIMIT_SLEEP_SECONDS = 0.34
LOOKBACK_DAYS = 10
MARKET_OPEN = datetime.time(9, 15)
MARKET_CLOSE = datetime.time(15, 30)


def _find_recent_trading_day(kite, future_token: int) -> datetime.date | None:
    today = ist_time.now_ist().date()
    for offset in range(1, LOOKBACK_DAYS + 1):
        day = today - datetime.timedelta(days=offset)
        if day.weekday() >= 5:  # skip weekends; holidays just come back with <2 candles
            continue
        from_dt = datetime.datetime.combine(day, MARKET_OPEN)
        to_dt = datetime.datetime.combine(day, MARKET_CLOSE)
        try:
            candles = kite.historical_data(future_token, from_dt, to_dt, "minute")
        except Exception:
            logger.exception("historical_data probe failed for day %s", day)
            continue
        if len(candles) >= 2:
            return day
    return None


def _minute_map(candles: list[dict]) -> dict:
    return {c["date"].strftime("%H:%M"): c for c in candles}


def simulate_recent_day(kite) -> dict:
    """Returns {"date", "samples"} in the same shape as
    GET /api/intraday-history, but reconstructed from one real historical
    trading day instead of live-accumulated samples."""
    future = instruments.current_nifty_future(kite)
    if not future:
        raise RuntimeError("no current NIFTY future available")

    day = _find_recent_trading_day(kite, future["instrument_token"])
    if day is None:
        raise RuntimeError(f"no trading day with data found in the last {LOOKBACK_DAYS} calendar days")

    from_dt = datetime.datetime.combine(day, MARKET_OPEN)
    to_dt = datetime.datetime.combine(day, MARKET_CLOSE)

    nifty_spot_minutes = {}
    index_token = instruments.nifty_index_instrument_token(kite)
    if index_token:
        try:
            index_candles = kite.historical_data(index_token, from_dt, to_dt, "minute")
            nifty_spot_minutes = _minute_map(index_candles)
        except Exception:
            logger.exception("historical_data fetch failed for NIFTY 50 index")
        time.sleep(RATE_LIMIT_SLEEP_SECONDS)

    tokens = instruments.nifty50_instrument_tokens(kite)
    equity_minutes = {}
    for symbol, token in tokens.items():
        try:
            candles = kite.historical_data(token, from_dt, to_dt, "minute")
            if candles:
                equity_minutes[symbol] = _minute_map(candles)
        except Exception:
            logger.exception("historical_data fetch failed for %s", symbol)
        time.sleep(RATE_LIMIT_SLEEP_SECONDS)

    # PCR uses "nearest expiry overall"; max Call/Put OI specifically wants
    # the nearest *weekly* contract (see
    # instruments.nearest_weekly_expiry_nifty_options) - usually the same
    # contract as "nearest overall" (they coincide except in expiry week, or
    # a stretch with no weekly listed), so strikes common to both are only
    # fetched once.
    nearest_meta = instruments.nearest_expiry_nifty_options(kite)
    weekly_meta = instruments.nearest_weekly_expiry_nifty_options(kite)
    strikes_to_fetch = {**nearest_meta.get("strikes_by_key", {}), **weekly_meta.get("strikes_by_key", {})}

    option_minutes = {}
    for key, meta in strikes_to_fetch.items():
        try:
            candles = kite.historical_data(meta["instrument_token"], from_dt, to_dt, "minute", oi=True)
            if candles:
                option_minutes[key] = _minute_map(candles)
        except Exception:
            logger.exception("historical_data fetch failed for %s", key)
        time.sleep(RATE_LIMIT_SLEEP_SECONDS)

    nearest_ce_keys = nearest_meta.get("by_type", {}).get("CE", [])
    nearest_pe_keys = nearest_meta.get("by_type", {}).get("PE", [])
    weekly_ce_keys = weekly_meta.get("by_type", {}).get("CE", [])
    weekly_pe_keys = weekly_meta.get("by_type", {}).get("PE", [])
    weekly_strikes_by_key = weekly_meta.get("strikes_by_key", {})

    # Each symbol's first available minute close that day, as a stand-in for
    # "previous close" - fetching the actual prior-day close would double
    # the already-heavy call count this simulation makes; close enough for
    # a preview of chart behaviour.
    reference_close = {
        symbol: next(iter(minutes.values()))["close"]
        for symbol, minutes in equity_minutes.items()
        if minutes
    }

    all_minutes = sorted({minute for minutes in equity_minutes.values() for minute in minutes})

    def _oi_at(keys, minute):
        return {
            key: option_minutes[key][minute]["oi"]
            for key in keys
            if key in option_minutes and minute in option_minutes[key]
        }

    samples = []
    for minute in all_minutes:
        price_pairs = {
            symbol: (minutes[minute]["close"], reference_close[symbol])
            for symbol, minutes in equity_minutes.items()
            if minute in minutes
        }
        if not price_pairs:
            continue
        breadth = breadth_calc.compute(price_pairs)

        pcr = total_call_oi = total_put_oi = None
        nearest_call_oi = _oi_at(nearest_ce_keys, minute)
        nearest_put_oi = _oi_at(nearest_pe_keys, minute)
        if nearest_call_oi and nearest_put_oi:
            total_call_oi = sum(nearest_call_oi.values())
            total_put_oi = sum(nearest_put_oi.values())
            pcr = total_put_oi / total_call_oi if total_call_oi else None

        max_call_oi_strike = max_call_oi = max_put_oi_strike = max_put_oi = None
        weekly_call_oi = _oi_at(weekly_ce_keys, minute)
        weekly_put_oi = _oi_at(weekly_pe_keys, minute)
        if weekly_call_oi:
            best_call_key = max(weekly_call_oi, key=weekly_call_oi.get)
            max_call_oi_strike = weekly_strikes_by_key[best_call_key]["strike"]
            max_call_oi = weekly_call_oi[best_call_key]
        if weekly_put_oi:
            best_put_key = max(weekly_put_oi, key=weekly_put_oi.get)
            max_put_oi_strike = weekly_strikes_by_key[best_put_key]["strike"]
            max_put_oi = weekly_put_oi[best_put_key]

        # Unlike the live sampler's one-snapshot-a-minute doji, this replays
        # real minute candles from Kite's historical API - a genuine
        # open/high/low/close per minute, not just a close.
        nifty_spot_candle = nifty_spot_minutes.get(minute)

        samples.append({
            "time": minute,
            "nifty_spot_open": nifty_spot_candle["open"] if nifty_spot_candle else None,
            "nifty_spot_high": nifty_spot_candle["high"] if nifty_spot_candle else None,
            "nifty_spot_low": nifty_spot_candle["low"] if nifty_spot_candle else None,
            "nifty_spot_close": nifty_spot_candle["close"] if nifty_spot_candle else None,
            "advances": breadth["advances"],
            "declines": breadth["declines"],
            "unchanged": breadth["unchanged"],
            "pcr": pcr,
            "total_call_oi": total_call_oi,
            "total_put_oi": total_put_oi,
            "weekly_expiry": weekly_meta.get("expiry"),
            "max_call_oi_strike": max_call_oi_strike,
            "max_call_oi": max_call_oi,
            "max_put_oi_strike": max_put_oi_strike,
            "max_put_oi": max_put_oi,
        })

    return {"date": day.isoformat(), "samples": samples}
