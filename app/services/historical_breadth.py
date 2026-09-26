"""Reference prices for intraday breadth timeframes (3m/5m/15m/30m/1h ago),
pulled from Kite's historical candle API rather than an in-memory buffer, so
they're available immediately after a restart/redeploy - not just once the
app has been running long enough to have accumulated that much history.

Kite's historical API is rate-limited to ~3 requests/second, so fetching all
50 symbols sequentially takes ~15-20s. Results are cached per-timeframe for
TTL_SECONDS, with a lock per timeframe so concurrent requests (multiple
polls/tabs hitting a cold cache at once) don't each trigger their own fetch -
the first caller fetches, the rest wait on the lock and then read the fresh
result.
"""
import datetime
import logging
import threading
import time

from app import ist_time
from app.services import instruments

logger = logging.getLogger(__name__)

TTL_SECONDS = 60
RATE_LIMIT_SLEEP_SECONDS = 0.34  # keeps us under Kite's ~3 req/sec cap

_cache: dict = {}  # timeframe -> {"prices": {symbol: price}, "fetched_at": float}
_locks: dict = {}
_locks_guard = threading.Lock()


def _lock_for(timeframe: str) -> threading.Lock:
    with _locks_guard:
        if timeframe not in _locks:
            _locks[timeframe] = threading.Lock()
        return _locks[timeframe]


def _fetch_reference_prices(kite, minutes: int) -> dict:
    tokens = instruments.nifty50_instrument_tokens(kite)
    # Kite's candle timestamps are IST wall-clock; the server (Cloud Run)
    # runs in UTC, so this must go through ist_time rather than a bare
    # datetime.datetime.now() - otherwise "closest candle to now" would be
    # comparing against a timestamp off by 5:30.
    now = ist_time.now_ist()
    from_dt = now - datetime.timedelta(minutes=minutes + 5)
    target = now - datetime.timedelta(minutes=minutes)

    prices = {}
    for symbol, token in tokens.items():
        try:
            candles = kite.historical_data(token, from_dt, now, "minute")
            if candles:
                closest = min(candles, key=lambda c: abs(c["date"].replace(tzinfo=None) - target))
                prices[symbol] = closest["close"]
        except Exception:
            logger.exception("historical_data fetch failed for %s", symbol)
        time.sleep(RATE_LIMIT_SLEEP_SECONDS)

    return prices


def get_reference_prices(kite, timeframe: str, minutes: int) -> dict:
    cached = _cache.get(timeframe)
    if cached and time.time() - cached["fetched_at"] < TTL_SECONDS:
        return cached["prices"]

    with _lock_for(timeframe):
        # Re-check after acquiring the lock - another thread may have just
        # finished fetching while we were waiting.
        cached = _cache.get(timeframe)
        if cached and time.time() - cached["fetched_at"] < TTL_SECONDS:
            return cached["prices"]

        prices = _fetch_reference_prices(kite, minutes)
        _cache[timeframe] = {"prices": prices, "fetched_at": time.time()}
        return prices
