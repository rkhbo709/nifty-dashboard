"""Reference OI (open interest) for intraday PCR timeframes (3m/5m/15m/30m/1h
ago), pulled from Kite's historical candle API with oi=True - mirrors
historical_breadth.py's reference-price pattern, so PCR/OI "change over this
window" is available immediately after a restart rather than depending on
snapshots accumulated since the app started.

Kite's historical API is rate-limited to ~3 requests/second, so fetching
every strike in the current expiry sequentially takes a while (a full weekly
chain is often 40-100 contracts). Results are cached per (timeframe,
contracts) for TTL_SECONDS, with a lock per timeframe so concurrent requests
don't each trigger their own fetch.
"""
import datetime
import logging
import threading
import time

from app import ist_time

logger = logging.getLogger(__name__)

TTL_SECONDS = 60
RATE_LIMIT_SLEEP_SECONDS = 0.34  # keeps us under Kite's ~3 req/sec cap

_cache: dict = {}  # (timeframe, tokens tuple) -> {"oi": {token: oi}, "fetched_at": float}
_locks: dict = {}
_locks_guard = threading.Lock()


def _lock_for(timeframe: str) -> threading.Lock:
    with _locks_guard:
        if timeframe not in _locks:
            _locks[timeframe] = threading.Lock()
        return _locks[timeframe]


def _fetch_reference_oi(kite, tokens: list[int], minutes: int) -> dict:
    now = ist_time.now_ist()
    from_dt = now - datetime.timedelta(minutes=minutes + 5)
    target = now - datetime.timedelta(minutes=minutes)

    oi_by_token = {}
    for token in tokens:
        try:
            candles = kite.historical_data(token, from_dt, now, "minute", oi=True)
            if candles:
                closest = min(candles, key=lambda c: abs(c["date"].replace(tzinfo=None) - target))
                oi_by_token[token] = closest.get("oi", 0)
        except Exception:
            logger.exception("historical_data (oi) fetch failed for token %s", token)
        time.sleep(RATE_LIMIT_SLEEP_SECONDS)

    return oi_by_token


def get_reference_oi(kite, timeframe: str, minutes: int, tokens: list[int]) -> dict:
    cache_key = (timeframe, tuple(sorted(tokens)))
    cached = _cache.get(cache_key)
    if cached and time.time() - cached["fetched_at"] < TTL_SECONDS:
        return cached["oi"]

    with _lock_for(timeframe):
        # Re-check after acquiring the lock - another thread may have just
        # finished fetching while we were waiting.
        cached = _cache.get(cache_key)
        if cached and time.time() - cached["fetched_at"] < TTL_SECONDS:
            return cached["oi"]

        oi_by_token = _fetch_reference_oi(kite, tokens, minutes)
        _cache[cache_key] = {"oi": oi_by_token, "fetched_at": time.time()}
        return oi_by_token
