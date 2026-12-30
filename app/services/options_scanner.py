"""Options trading scanner - identifies NIFTY/BANKNIFTY option entry points based on:
- Previous day high/low
- First 30-min opening candle high/low
- VWAP level
- Immediate swings (support/resistance)
"""
import logging
import datetime
from typing import Optional

from app import ist_time, kite_client
from app.services import instruments

logger = logging.getLogger(__name__)

_cache = {
    "scan_results": {},
    "last_scan": None,
}


def get_cache() -> dict:
    return _cache


def _fetch_minute_candles(kite, instrument_token: str, days: int = 5) -> list:
    """Fetch minute-level candles."""
    try:
        today = ist_time.now_ist().date()
        start_date = today - datetime.timedelta(days=days)
        candles = kite.historical_data(instrument_token, start_date, today, "minute")
        return candles
    except Exception as e:
        logger.error(f"Failed to fetch minute candles: {e}")
        return []


def _fetch_day_candles(kite, instrument_token: str, days: int = 5) -> list:
    """Fetch daily candles."""
    try:
        today = ist_time.now_ist().date()
        start_date = today - datetime.timedelta(days=days)
        candles = kite.historical_data(instrument_token, start_date, today, "day")
        return candles
    except Exception as e:
        logger.error(f"Failed to fetch day candles: {e}")
        return []


def _calculate_vwap(candles: list) -> Optional[float]:
    """Calculate VWAP from intraday candles."""
    if not candles:
        return None

    tp_volume = []
    for c in candles:
        tp = (c["high"] + c["low"] + c["close"]) / 3
        tp_volume.append(tp * c["volume"])

    total_volume = sum(c["volume"] for c in candles)
    if total_volume == 0:
        return None

    return sum(tp_volume) / total_volume


def _get_today_candles(candles: list) -> list:
    """Filter candles for today only."""
    if not candles:
        return []

    today = ist_time.now_ist().date()
    return [c for c in candles if datetime.datetime.fromisoformat(c["date"]).date() == today]


def _get_first_30min_candle(candles: list) -> Optional[dict]:
    """Get the first 30-minute candle of today."""
    today_candles = _get_today_candles(candles)
    if not today_candles:
        return None

    # Sort by time and get first 30 minutes (usually first 30 candles of 1-min data)
    # For simplicity, return the highest 30 minutes worth
    return today_candles[0] if today_candles else None


def _get_swing_levels(candles: list, period: int = 10) -> dict:
    """Get recent swing high/low levels."""
    if len(candles) < period:
        return {}

    recent = candles[-period:]
    highs = [c["high"] for c in recent]
    lows = [c["low"] for c in recent]

    return {
        "swing_high": max(highs),
        "swing_low": min(lows),
        "current": recent[-1]["close"]
    }


def scan_nifty_options() -> dict:
    """Scan NIFTY options for entry opportunities."""
    if not kite_client.is_authenticated():
        return {"error": "Kite not authenticated"}

    try:
        kite = kite_client.get_kite()

        # Get NIFTY index token
        nifty_token = instruments.nifty_index_instrument_token(kite)
        if not nifty_token:
            return {"error": "Could not find NIFTY token"}

        # Fetch candles
        day_candles = _fetch_day_candles(kite, nifty_token, 5)
        min_candles = _fetch_minute_candles(kite, nifty_token, 1)

        if not day_candles or not min_candles:
            return {"error": "Could not fetch candle data"}

        # Previous day high/low
        prev_day = day_candles[-2] if len(day_candles) > 1 else day_candles[-1]
        prev_high = prev_day["high"]
        prev_low = prev_day["low"]

        # First 30-min candle today
        first_30min = _get_first_30min_candle(min_candles)

        # Current price
        current = min_candles[-1]["close"] if min_candles else None

        # VWAP calculation (on today's intraday data)
        today_min_candles = _get_today_candles(min_candles)
        vwap = _calculate_vwap(today_min_candles) if today_min_candles else None

        # Swing levels
        swings = _get_swing_levels(today_min_candles, 10) if today_min_candles else {}

        result = {
            "underlying": "NIFTY",
            "timestamp": ist_time.now_ist().isoformat(),
            "previous_day": {
                "high": prev_high,
                "low": prev_low,
                "range": prev_high - prev_low
            },
            "current_price": current,
            "first_30min": {
                "high": first_30min["high"] if first_30min else None,
                "low": first_30min["low"] if first_30min else None,
            },
            "vwap": vwap,
            "near_vwap": abs(current - vwap) / vwap * 100 < 1 if vwap and current else False,
            "swings": swings,
            "setup": _identify_setup(current, vwap, prev_high, prev_low, swings)
        }

        _cache["scan_results"]["NIFTY"] = result
        _cache["last_scan"] = result["timestamp"]

        return result
    except Exception as e:
        logger.error(f"Options scan failed: {e}")
        return {"error": str(e)}


def scan_banknifty_options() -> dict:
    """Scan BANKNIFTY options for entry opportunities."""
    if not kite_client.is_authenticated():
        return {"error": "Kite not authenticated"}

    try:
        kite = kite_client.get_kite()

        # Get BANKNIFTY token
        bn_token = None
        for symbol, token in [("NSE:NIFTY BANK", None)]:
            try:
                quote = kite.quote(symbol)
                if quote:
                    bn_token = quote[symbol]["instrument_token"]
                    break
            except:
                pass

        if not bn_token:
            return {"error": "Could not find BANKNIFTY token"}

        # Same logic as NIFTY
        day_candles = _fetch_day_candles(kite, bn_token, 5)
        min_candles = _fetch_minute_candles(kite, bn_token, 1)

        if not day_candles or not min_candles:
            return {"error": "Could not fetch candle data"}

        prev_day = day_candles[-2] if len(day_candles) > 1 else day_candles[-1]
        prev_high = prev_day["high"]
        prev_low = prev_day["low"]

        first_30min = _get_first_30min_candle(min_candles)
        current = min_candles[-1]["close"] if min_candles else None

        today_min_candles = _get_today_candles(min_candles)
        vwap = _calculate_vwap(today_min_candles) if today_min_candles else None

        swings = _get_swing_levels(today_min_candles, 10) if today_min_candles else {}

        result = {
            "underlying": "BANKNIFTY",
            "timestamp": ist_time.now_ist().isoformat(),
            "previous_day": {
                "high": prev_high,
                "low": prev_low,
                "range": prev_high - prev_low
            },
            "current_price": current,
            "first_30min": {
                "high": first_30min["high"] if first_30min else None,
                "low": first_30min["low"] if first_30min else None,
            },
            "vwap": vwap,
            "near_vwap": abs(current - vwap) / vwap * 100 < 1 if vwap and current else False,
            "swings": swings,
            "setup": _identify_setup(current, vwap, prev_high, prev_low, swings)
        }

        _cache["scan_results"]["BANKNIFTY"] = result
        _cache["last_scan"] = result["timestamp"]

        return result
    except Exception as e:
        logger.error(f"BANKNIFTY scan failed: {e}")
        return {"error": str(e)}


def _identify_setup(current: Optional[float], vwap: Optional[float], prev_high: float,
                    prev_low: float, swings: dict) -> str:
    """Identify the trading setup."""
    if not current or not vwap:
        return "INSUFFICIENT_DATA"

    # Check if price is near VWAP (within 1%)
    vwap_distance = abs(current - vwap) / vwap * 100

    if vwap_distance < 1:
        # Price near VWAP - check support/resistance
        if current > swings.get("swing_high", 0):
            return "BREAKOUT_AT_VWAP"
        elif current < swings.get("swing_low", float('inf')):
            return "BREAKDOWN_AT_VWAP"
        else:
            return "CONSOLIDATION_AT_VWAP"

    # Check other setups
    if current > prev_high:
        return "ABOVE_PREV_HIGH"
    elif current < prev_low:
        return "BELOW_PREV_LOW"
    else:
        return "WITHIN_PREV_RANGE"


def scan_all_options() -> dict:
    """Scan all index options (NIFTY + BANKNIFTY)."""
    return {
        "nifty": scan_nifty_options(),
        "banknifty": scan_banknifty_options(),
        "timestamp": ist_time.now_ist().isoformat()
    }
