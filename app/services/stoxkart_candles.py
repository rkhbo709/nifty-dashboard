"""Builds NIFTY future OHLCV candles from Stoxkart's own live quotes, since
Stoxkart has no historical candle API at all - confirmed 2026-09-06 against
the official docs: only /scrip-master, /quotes, /quotes/ohlc (a current
snapshot, not a series), and /quotes/ltp exist, none return a time series.

This is what lets the mirrored Credit Spread strategy
(stoxkart_credit_strategy) detect its own signal without needing Kite
logged in at all. The original design (agreed 2026-09-01) reused Kite's
candles for signal detection specifically because Stoxkart had no candle
source of its own - Kite's login lapsing repeatedly in the days since made
that dependency the actual operational bottleneck (the Stoxkart side would
be healthy and authenticated while the whole strategy sat idle because Kite
wasn't), so this replaces it.

Same accumulate-until-the-clock-rolls-over-then-finalize pattern as
app.services.intraday_history's minute accumulator, generalized to
multiple timeframes (CREDIT_BIAS_TIMEFRAME="5m", CREDIT_ENTRY_TIMEFRAME=
"1m" by default) and tracking real volume - vwap_strategy.detect_signals'
volume_surge criterion needs it, not just price. Stoxkart's /quotes/ltp
returns a "volume" field that reads as TODAY's cumulative volume so far
(same convention Kite's own quote feed uses), so each candle's own volume
is the delta between the cumulative reading at the start and end of that
candle's bucket, not the raw field itself.

In-memory only, reset fresh each trading day (same posture as Kite's own
fetch_today_candles - "today's candles," nothing carried over across days).
A restart mid-day loses the day's accumulated candles the same way
market_data's cache does elsewhere in this app - that delays new signal
detection until enough candles rebuild, it doesn't corrupt anything: no
open position's own tracking depends on this, only NEW entry detection
does.

Known limitation, same one intraday_history's own minute accumulator has:
if ticks stop arriving for longer than one bucket's width (a stall,  a
restart), the bucket boundary in between is never backfilled - update()
only ever finalizes the ONE bucket immediately prior to the new tick's
bucket, not any skipped ones. Acceptable at this sampling cadence (ticks
every MARKET_DATA_REFRESH_SECONDS, far finer than the smallest 1-minute
bucket) for the same reason it's accepted there."""
import datetime
import logging

from app import ist_time

logger = logging.getLogger(__name__)

TIMEFRAME_MINUTES = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "1h": 60}

# timeframe -> {"date": date, "bucket_start": datetime | None, "current": dict | None,
#               "cum_volume_at_bucket_start": float | None, "candles": [...]}
_state: dict[str, dict] = {}


def _bucket_start(now: datetime.datetime, minutes: int) -> datetime.datetime:
    floored_minute = (now.minute // minutes) * minutes
    return now.replace(minute=floored_minute, second=0, microsecond=0)


def _fresh_state(today: datetime.date) -> dict:
    return {"date": today, "bucket_start": None, "current": None, "cum_volume_at_bucket_start": None, "candles": []}


def get_candles(timeframe: str) -> list[dict]:
    """Every FINALIZED candle built so far today for this timeframe - the
    in-progress bucket is never included, mirroring Kite's own
    historical_data (which never returns a still-forming candle either)."""
    st = _state.get(timeframe)
    return list(st["candles"]) if st else []


def update(timeframe: str, last_price: float, cum_volume: float) -> None:
    """Feed one live (last_price, today's cumulative volume so far) tick for
    this timeframe. Called once per sample tick, per timeframe the caller
    needs candles for - see stoxkart_market_data._refresh_once."""
    minutes = TIMEFRAME_MINUTES.get(timeframe)
    if minutes is None:
        raise ValueError(f"unsupported timeframe {timeframe!r}")

    now = ist_time.now_ist()
    today = now.date()
    st = _state.get(timeframe)
    if st is None or st["date"] != today:
        st = _fresh_state(today)
        _state[timeframe] = st

    bucket_start = _bucket_start(now, minutes)

    if st["bucket_start"] is None:
        # First tick of the day for this timeframe - seed the open bucket,
        # nothing completed yet to finalize.
        st["bucket_start"] = bucket_start
        st["current"] = {"open": last_price, "high": last_price, "low": last_price, "close": last_price}
        st["cum_volume_at_bucket_start"] = cum_volume
        return

    if bucket_start == st["bucket_start"]:
        cur = st["current"]
        cur["high"] = max(cur["high"], last_price)
        cur["low"] = min(cur["low"], last_price)
        cur["close"] = last_price
        return

    # Clock rolled into a new bucket - finalize the one that just completed.
    volume = max(cum_volume - st["cum_volume_at_bucket_start"], 0)
    st["candles"].append({"date": st["bucket_start"], **st["current"], "volume": volume})
    st["bucket_start"] = bucket_start
    st["current"] = {"open": last_price, "high": last_price, "low": last_price, "close": last_price}
    st["cum_volume_at_bucket_start"] = cum_volume
