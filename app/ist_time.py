"""IST (Asia/Kolkata) time helpers.

Cloud Run containers run in UTC by default, but NSE market hours, VWAP
session boundaries, and square-off times are all defined in IST wall-clock
time. Anything comparing "now" against market hours or building a
historical-data lookback window must go through here rather than calling
datetime.datetime.now() directly - a naive now() on the server is UTC, off by
5:30 from what Kite's candle timestamps and NSE's schedule actually mean.
"""
import datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
MARKET_OPEN_TIME = datetime.time(9, 15)


def now_ist() -> datetime.datetime:
    """Naive datetime representing the current IST wall-clock time - this is
    the form Kite Connect's APIs expect and return (they don't use
    timezone-aware datetimes)."""
    return datetime.datetime.now(IST).replace(tzinfo=None)


def market_open_today_ist() -> datetime.datetime:
    return datetime.datetime.combine(now_ist().date(), MARKET_OPEN_TIME)


def before_market_open_today() -> bool:
    """True during the pre-market window (00:00-09:15 IST) - callers about
    to request historical_data(token, market_open_today_ist(), now_ist(), ...)
    must check this first, since market_open_today_ist() is still in the
    future relative to now_ist() during that window and Kite rejects the
    resulting from>to range outright rather than just returning no data."""
    return now_ist() < market_open_today_ist()


def is_past_ist_time(hh_mm: str) -> bool:
    hour, minute = (int(part) for part in hh_mm.split(":"))
    return now_ist().time() >= datetime.time(hour, minute)
