"""Market signal detection for intraday entry filters: ORB (Opening Range Breakout)
and Swing Breakout detection. These provide directional confirmation before firing
intraday trades.

ORB tracks the first 30 minutes (9:30-10:00 IST) to detect breakout direction.
Swing Breakout tracks TODAY's intraday swing (both absolute levels and recent swing peaks/troughs).
"""
import logging
from datetime import datetime, timedelta
from collections import deque

from app import ist_time, kite_client
from app.config import NIFTY_INDEX_KEY

logger = logging.getLogger(__name__)

# In-memory state tracking for ORB detection
_orb_state = {
    "date": None,  # Reset when date changes
    "opening_high": None,
    "opening_low": None,
    "opening_range_complete": False,  # True after 10:00 IST
}

# In-memory state tracking for today's intraday swing (both absolute and recent levels)
_intraday_swing_state = {
    "date": None,  # Reset when date changes
    "todays_high": None,  # Absolute highest price seen so far today
    "todays_low": None,   # Absolute lowest price seen so far today
    "recent_high": None,  # Most recent peak (retracement high) - last 30-60 min
    "recent_low": None,   # Most recent trough (retracement low) - last 30-60 min
    "last_direction": None,  # "up" or "down" - tracking recent swing direction
    "price_history": deque(maxlen=200),  # Keep last 200 prices for swing detection
}


def _reset_state_if_needed() -> None:
    """Reset state when date rolls over."""
    global _orb_state, _intraday_swing_state
    today_str = ist_time.now_ist().date().isoformat()

    if _orb_state["date"] != today_str:
        _orb_state = {
            "date": today_str,
            "opening_high": None,
            "opening_low": None,
            "opening_range_complete": False,
        }

    if _intraday_swing_state["date"] != today_str:
        _intraday_swing_state = {
            "date": today_str,
            "todays_high": None,
            "todays_low": None,
            "recent_high": None,
            "recent_low": None,
            "last_direction": None,
            "price_history": deque(maxlen=200),
        }


def _is_orb_window() -> bool:
    """Check if current time is within ORB detection window (9:30-10:00 IST)."""
    now = ist_time.now_ist()
    market_open = ist_time.market_open_today_ist()
    orb_start = market_open.replace(hour=9, minute=30)
    orb_end = market_open.replace(hour=10, minute=0)
    return orb_start <= now <= orb_end


def _is_after_orb_window() -> bool:
    """Check if current time is after ORB window (after 10:00 IST)."""
    now = ist_time.now_ist()
    market_open = ist_time.market_open_today_ist()
    orb_end = market_open.replace(hour=10, minute=0)
    return now > orb_end


def _get_nifty_quote() -> dict | None:
    """Get current NIFTY spot price and related info."""
    try:
        from app.services import market_data
        cache = market_data.get_cache()
        equity_quotes = cache.get("equity_quotes", {})
        return equity_quotes.get(NIFTY_INDEX_KEY)
    except Exception as e:
        logger.error(f"Failed to get NIFTY quote: {e}")
        return None


def _detect_recent_swing(current_price: float) -> tuple[float | None, float | None]:
    """
    Detect recent swing high and low by analyzing price history.
    Uses the concept of swing points: peaks and troughs in recent price action.

    Recent swing = last 30-60 minutes of price data (retracement levels)
    Returns: (recent_high, recent_low)
    """
    global _intraday_swing_state

    history = _intraday_swing_state["price_history"]

    # Need enough history to detect swings (at least 3-5 data points)
    if len(history) < 3:
        return None, None

    # Convert deque to list for easier indexing
    prices = list(history)
    n = len(prices)

    # Look for recent peaks (local highs) and troughs (local lows)
    # from the most recent prices, skipping the very last tick
    recent_high = None
    recent_low = None

    # Check last 5-10 prices for swing points (ignore most recent single tick)
    lookback_window = min(10, max(3, n - 1))
    window_prices = prices[-lookback_window:-1] if n > 1 else prices[:-1]

    if window_prices:
        recent_high = max(window_prices)
        recent_low = min(window_prices)

    return recent_high, recent_low


def _update_intraday_swing(current_price: float | None) -> None:
    """
    Update today's intraday swing levels:
    - todays_high/low: absolute levels since market open
    - recent_high/low: most recent peaks/troughs (retracement levels)
    """
    global _intraday_swing_state

    _reset_state_if_needed()

    if current_price is None:
        return

    # Add to history for swing detection
    _intraday_swing_state["price_history"].append(current_price)

    # Update absolute levels for the day
    if _intraday_swing_state["todays_high"] is None:
        _intraday_swing_state["todays_high"] = current_price
        _intraday_swing_state["todays_low"] = current_price
    else:
        _intraday_swing_state["todays_high"] = max(
            _intraday_swing_state["todays_high"], current_price
        )
        _intraday_swing_state["todays_low"] = min(
            _intraday_swing_state["todays_low"], current_price
        )

    # Update recent swing levels (peaks and troughs)
    recent_high, recent_low = _detect_recent_swing(current_price)
    _intraday_swing_state["recent_high"] = recent_high
    _intraday_swing_state["recent_low"] = recent_low


def update_market_signals() -> None:
    """
    Call this periodically (e.g., on every market data refresh) to update
    ORB tracking and intraday swing levels.
    """
    _reset_state_if_needed()

    quote = _get_nifty_quote()
    if not quote or "last_price" not in quote:
        return

    current_price = quote["last_price"]

    # Update ORB if we're in the ORB window
    if _is_orb_window():
        if _orb_state["opening_high"] is None:
            _orb_state["opening_high"] = current_price
            _orb_state["opening_low"] = current_price
        else:
            _orb_state["opening_high"] = max(_orb_state["opening_high"], current_price)
            _orb_state["opening_low"] = min(_orb_state["opening_low"], current_price)
    elif _is_after_orb_window() and not _orb_state["opening_range_complete"]:
        _orb_state["opening_range_complete"] = True

    # Always update intraday swing (all day long)
    _update_intraday_swing(current_price)


def get_entry_signals() -> dict:
    """
    Returns market entry signals for intraday trading.

    Response structure:
    {
        "market_open_high": float or None,
        "market_open_low": float or None,
        "opening_range_breakout": {
            "active": bool,  # True if in/before ORB completion (9:30-10:00)
            "time_window": "9:30-10:00",
            "breakout_high": float or None,
            "breakout_low": float or None,
            "signal": "breakout_high" | "breakout_low" | None
        },
        "swing_breakout": {
            "todays_high": float or None,      # Absolute highest price today
            "todays_low": float or None,       # Absolute lowest price today
            "recent_swing_high": float or None,  # Most recent peak (retracement high)
            "recent_swing_low": float or None,   # Most recent trough (retracement low)
            "current_price": float,
            "signal": "above_recent_high" | "below_recent_low" |
                      "above_todays_high" | "below_todays_low" | None
        },
        "time_of_day": "morning" | "intraday",
        "timestamp": "ISO8601"
    }
    """
    _reset_state_if_needed()

    # Get current NIFTY price
    quote = _get_nifty_quote()
    if not quote:
        return {
            "error": "Unable to fetch market data",
            "timestamp": ist_time.now_ist().isoformat()
        }

    current_price = quote.get("last_price")
    market_open_high = quote.get("ohlc", {}).get("high")  # High of the day so far
    market_open_low = quote.get("ohlc", {}).get("low")    # Low of the day so far

    now = ist_time.now_ist()
    market_open = ist_time.market_open_today_ist()
    orb_end = market_open.replace(hour=10, minute=0)

    # Determine ORB signal (only if opening range is complete)
    orb_signal = None
    if _orb_state["opening_range_complete"] and _orb_state["opening_high"] and _orb_state["opening_low"]:
        if current_price > _orb_state["opening_high"]:
            orb_signal = "breakout_high"
        elif current_price < _orb_state["opening_low"]:
            orb_signal = "breakout_low"

    # Determine swing breakout signal (priority: recent swing > today's absolute)
    swing_signal = None
    if _intraday_swing_state["recent_high"] and _intraday_swing_state["recent_low"]:
        # Check recent swing levels first (more active intraday opportunities)
        if current_price > _intraday_swing_state["recent_high"]:
            swing_signal = "above_recent_high"
        elif current_price < _intraday_swing_state["recent_low"]:
            swing_signal = "below_recent_low"

    # Fallback to today's absolute levels if recent levels not yet established
    if swing_signal is None and _intraday_swing_state["todays_high"] and _intraday_swing_state["todays_low"]:
        if current_price > _intraday_swing_state["todays_high"]:
            swing_signal = "above_todays_high"
        elif current_price < _intraday_swing_state["todays_low"]:
            swing_signal = "below_todays_low"

    # Determine time of day
    time_of_day = "morning" if now < orb_end else "intraday"

    return {
        "market_open_high": market_open_high,
        "market_open_low": market_open_low,
        "opening_range_breakout": {
            "active": now <= orb_end,
            "time_window": "9:30-10:00",
            "breakout_high": _orb_state["opening_high"],
            "breakout_low": _orb_state["opening_low"],
            "signal": orb_signal,
        },
        "swing_breakout": {
            "todays_high": _intraday_swing_state["todays_high"],
            "todays_low": _intraday_swing_state["todays_low"],
            "recent_swing_high": _intraday_swing_state["recent_high"],
            "recent_swing_low": _intraday_swing_state["recent_low"],
            "current_price": current_price,
            "signal": swing_signal,
        },
        "time_of_day": time_of_day,
        "timestamp": now.isoformat()
    }


def validate_entry_signal(strategy_direction: str, entry_signals: dict) -> bool:
    """
    Validate if entry signals match the strategy direction.

    Args:
        strategy_direction: "bullish" or "bearish"
        entry_signals: dict from get_entry_signals()

    Returns:
        True if signal matches direction and should allow trade, False otherwise.

    Entry validation rules:
    - Bullish strategies (Buy Call, Bull Spread) → needs bullish signal
      (ORB breakout_high OR swing above_recent_high/above_todays_high)
    - Bearish strategies (Buy Put, Bear Spread) → needs bearish signal
      (ORB breakout_low OR swing below_recent_low/below_todays_low)
    """
    if strategy_direction not in ("bullish", "bearish"):
        return False

    orb_signal = entry_signals.get("opening_range_breakout", {}).get("signal")
    swing_signal = entry_signals.get("swing_breakout", {}).get("signal")

    if strategy_direction == "bullish":
        # Bullish strategies need bullish signals
        bullish_signals = (
            orb_signal == "breakout_high" or
            swing_signal in ("above_recent_high", "above_todays_high")
        )
        return bullish_signals

    elif strategy_direction == "bearish":
        # Bearish strategies need bearish signals
        bearish_signals = (
            orb_signal == "breakout_low" or
            swing_signal in ("below_recent_low", "below_todays_low")
        )
        return bearish_signals

    return False
