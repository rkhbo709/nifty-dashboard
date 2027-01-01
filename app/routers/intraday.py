from fastapi import APIRouter, HTTPException

from app import ist_time, kite_client, state_store
from app.services import intraday_history_simulate, market_signals, multi_timeframe_signals

router = APIRouter()


@router.get("/api/intraday-history")
def get_intraday_history():
    try:
        ist_date = ist_time.now_ist().date().isoformat()
        return {"date": ist_date, "samples": state_store.get_intraday_samples(ist_date)}
    except Exception as e:
        ist_date = ist_time.now_ist().date().isoformat()
        return {"date": ist_date, "samples": [], "error": str(e)}


@router.get("/api/intraday-history/simulate")
def simulate_intraday_history():
    """Preview-only: replays a real recent trading day's actual historical
    data through the same breadth/PCR/max-OI logic the live sampler uses, so
    the intraday charts can be previewed without waiting for a live session
    to actually accumulate samples. Does not touch Firestore."""
    if not kite_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Kite not authenticated yet")
    try:
        return intraday_history_simulate.simulate_recent_day(kite_client.get_kite())
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e))


@router.get("/api/market-signals/entry-signals")
def get_entry_signals():
    """
    Get ORB (Opening Range Breakout) and Swing Breakout entry signals for intraday trading.

    Returns:
    {
        "market_open_high": float,
        "market_open_low": float,
        "opening_range_breakout": {
            "active": bool,  # True during 9:30-10:00 IST window
            "time_window": "9:30-10:00",
            "breakout_high": float or None,  # Opening range high
            "breakout_low": float or None,   # Opening range low
            "signal": "breakout_high" | "breakout_low" | None
        },
        "swing_breakout": {
            "todays_high": float or None,           # Absolute highest price today
            "todays_low": float or None,            # Absolute lowest price today
            "recent_swing_high": float or None,     # Most recent peak (retracement)
            "recent_swing_low": float or None,      # Most recent trough (retracement)
            "current_price": float,
            "signal": "above_recent_high" | "below_recent_low" |
                     "above_todays_high" | "below_todays_low" | None
        },
        "time_of_day": "morning" | "intraday",
        "timestamp": "ISO8601"
    }

    Signal Priority:
    - Recent swing levels (recent_swing_high/low) checked first for scalp opportunities
    - Falls back to today's absolute levels if recent levels not yet established

    Usage:
    1. Before firing intraday trades, check entry signals:
       - Bullish strategy (Buy Call, Bull Spread) → requires bullish signal
       - Bearish strategy (Buy Put, Bear Spread) → requires bearish signal

    2. Use validate_entry_signal() in backend before confirming trade:
       ```python
       from app.services.market_signals import validate_entry_signal, update_market_signals
       update_market_signals()  # Call periodically to update signals
       entry_signals = ... # from this endpoint
       if validate_entry_signal("bullish", entry_signals):
           # Safe to fire bullish trade
       ```
    """
    try:
        return market_signals.get_entry_signals()
    except Exception as e:
        return {
            "error": f"Failed to fetch entry signals: {str(e)}",
            "timestamp": ist_time.now_ist().isoformat()
        }


@router.get("/api/market-signals/multi-timeframe")
def get_multi_timeframe_signals():
    """
    Professional multi-timeframe entry system combining FVG detection,
    swing identification, and order flow confirmation.

    Returns:
    {
        "timeframe_signals": {
            "five_min": {
                "swing_high": float or None,
                "swing_low": float or None,
                "direction": "bullish" | "bearish" | "neutral",
                "strength": 0-100
            },
            "one_min": {
                "fvg_type": "bullish" | "bearish" | None,
                "fvg_high": float or None,
                "fvg_low": float or None,
                "formation_time": "ISO8601"
            }
        },
        "order_flow": {
            "buy_volume": int,
            "sell_volume": int,
            "oi_change_5min": int,
            "oi_change_pct": float,
            "bid_ask_spread": float,
            "liquidity_score": 0-100
        },
        "entry_signal": {
            "signal_type": "bullish_breakout" | "bearish_breakout" | "wait",
            "confidence": 0-100,
            "entry_price": float or None,
            "entry_premium": float or None,
            "stop_loss_price": float or None,
            "target_price": float or None,
            "time_to_entry": "Xs" or None,
            "fvg_context": str or None
        },
        "timestamp": "ISO8601"
    }

    Entry Signal Details:
    - Bullish Entry: 5-min price breaks above swing high + 1-min bullish FVG formed +
                     OI increasing > 5% + tight bid-ask spread
    - Bearish Entry: 5-min price breaks below swing low + 1-min bearish FVG formed +
                     OI increasing > 5% + tight bid-ask spread
    - Confidence: 0-100 score based on strength of all signals
    - FVG Context: Describes the fair value gap setup

    Position Management:
    - Entry: Market order at current LTP (entry_price)
    - Stop Loss: Opposite side of FVG (tight, non-discretionary)
    - Target 1: Previous swing high/low (quick profit)
    - Target 2: Extended target (50% position)
    """
    try:
        return multi_timeframe_signals.get_multi_timeframe_signals()
    except Exception as e:
        return {
            "error": f"Failed to fetch multi-timeframe signals: {str(e)}",
            "timestamp": ist_time.now_ist().isoformat()
        }
