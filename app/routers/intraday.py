import logging
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import ist_time, kite_client, state_store
from app.services import intraday_history_simulate, market_signals, multi_timeframe_signals, strike_selector, instruments, market_data

logger = logging.getLogger(__name__)

router = APIRouter()


class StrikeSelectorRequest(BaseModel):
    """Request model for strike selector."""
    spot_price: float
    direction: str  # "bullish" or "bearish"
    expiry: str = "weekly"  # "weekly" or "monthly"
    quantity: int = 65


class FireTradeRequest(BaseModel):
    """Request model for firing a trade based on selected strike."""
    strike: float
    option_type: str  # "CE" or "PE"
    quantity: int = 65
    order_type: str = "MIS"  # "MIS" for intraday, "CNC" for delivery
    product: str = "MIS"  # Market/Intraday/Normal order
    price: float = 0  # 0 for market order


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


@router.get("/api/market-signals/multi-timeframe-with-strikes")
def get_multi_timeframe_with_strikes():
    """
    Get multi-timeframe entry signals with integrated strike selection.

    When a bullish or bearish signal fires, this endpoint automatically
    selects the best strike to trade using smart strike selection logic.

    Returns the complete analysis including:
    - Multi-timeframe signals (FVG, swings, order flow)
    - Entry signal (bullish/bearish/wait)
    - Strike selection (if signal != wait) with Greeks, liquidity, entry plan
    """
    try:
        return multi_timeframe_signals.get_entry_signal_with_strike_selection()
    except Exception as e:
        return {
            "error": f"Failed to fetch multi-timeframe signals with strikes: {str(e)}",
            "timestamp": ist_time.now_ist().isoformat()
        }


@router.post("/api/strike-selector/best-strike")
def select_best_strike(request: StrikeSelectorRequest):
    """
    Smart strike selection system for options entry.

    Finds the best option strike based on:
    1. ATM/OTM candidate strikes
    2. Premium filtering (70-120 rupees)
    3. Greeks-based ranking (delta, theta, gamma)
    4. Liquidity scoring (bid-ask spread, open interest)
    5. Position management (entry plan with SL/targets)

    Request:
    {
        "spot_price": 25330,
        "direction": "bullish",  # or "bearish"
        "expiry": "weekly",      # or "monthly"
        "quantity": 65
    }

    Returns:
    {
        "selected_strike": 25200,
        "option_type": "CE",
        "entry_premium": 95.5,
        "greeks": {
            "delta": 0.72,
            "gamma": 0.001,
            "theta": 0.08,
            "vega": -0.35,
            "iv": 0.20
        },
        "bid_ask_spread": 1.5,
        "liquidity_score": 92,
        "recommendation_strength": 85,
        "alternatives": [
            {
                "strike": 25300,
                "option_type": "CE",
                "premium": 45,
                "delta": 0.60,
                "recommendation_strength": 78,
                "reason": "strong theta + tight spread"
            }
        ],
        "entry_plan": {
            "market_order": "BUY 65 × 25200 CE @ ₹95.50",
            "quantity": 65,
            "estimated_cost": 6207,
            "entry_premium": 95.5,
            "max_loss_per_lot": 6500,
            "potential_profit": 1430,
            "risk_reward": "1:0.22",
            "stop_loss_delta": 0.50,
            "target_theta_fraction": 0.30
        },
        "reason": "strong theta 0.08 + ideal delta 0.72 + low gamma 0.001 + tight spread ₹1.5 + good OI 150K + ideal premium ₹95.5",
        "timestamp": "2025-01-02T10:30:00+05:30"
    }
    """
    if not kite_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Kite not authenticated")

    try:
        # Validate direction
        if request.direction not in ["bullish", "bearish"]:
            raise ValueError(f"Invalid direction: {request.direction}. Must be 'bullish' or 'bearish'")

        # Get option chain
        kite = kite_client.get_kite()
        option_meta = instruments.nearest_expiry_nifty_options(kite)

        if not option_meta.get("keys"):
            raise ValueError("No option chain available")

        # Get quotes for all options in the chain
        option_quotes = kite.quote(option_meta["keys"])

        # Select best strike
        current_time = ist_time.now_ist().isoformat()
        selected = strike_selector.select_best_strike(
            spot_price=request.spot_price,
            direction=request.direction,
            option_chain_data=option_meta,
            option_quotes=option_quotes,
            quantity=request.quantity,
            current_time=current_time,
        )

        if not selected:
            return {
                "error": f"No valid strikes found for {request.direction} signal at spot {request.spot_price}",
                "recommendation": "Wait for better premium/liquidity setup",
                "timestamp": current_time,
            }

        # Convert to dict for JSON response
        return {
            "selected_strike": selected.selected_strike,
            "option_type": selected.option_type,
            "entry_premium": selected.entry_premium,
            "greeks": selected.greeks,
            "bid_ask_spread": selected.bid_ask_spread,
            "liquidity_score": selected.liquidity_score,
            "recommendation_strength": selected.recommendation_strength,
            "alternatives": selected.alternatives,
            "entry_plan": selected.entry_plan,
            "reason": selected.reason,
            "timestamp": selected.timestamp,
        }

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Strike selection failed: {str(e)}"
        )


@router.post("/api/strike-selector/fire-trade")
def fire_trade(request: FireTradeRequest):
    """
    Fire a trade (place order) for the selected strike.

    This endpoint places an actual market order for the selected option strike.
    Used after strike selection to execute the trade.

    Request:
    {
        "strike": 25200,
        "option_type": "CE",
        "quantity": 65,
        "order_type": "MIS",
        "product": "MIS",
        "price": 0
    }

    Returns:
    {
        "order_id": "12345",
        "status": "PENDING" | "COMPLETE" | "REJECTED",
        "message": "Order placed successfully",
        "trade_details": {
            "strike": 25200,
            "option_type": "CE",
            "quantity": 65,
            "entry_price": 95.5,
            "entry_timestamp": "2025-01-02T10:30:00+05:30"
        }
    }
    """
    if not kite_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Kite not authenticated")

    try:
        # Validate inputs
        if request.option_type not in ["CE", "PE"]:
            raise ValueError(f"Invalid option_type: {request.option_type}")

        if request.quantity <= 0:
            raise ValueError(f"Invalid quantity: {request.quantity}")

        # Get current NIFTY options chain
        kite = kite_client.get_kite()
        option_meta = instruments.nearest_expiry_nifty_options(kite)

        # Find the tradingsymbol for this strike
        strikes_by_key = option_meta.get("strikes_by_key", {})
        target_tradingsymbol = None

        for key, meta in strikes_by_key.items():
            if (meta.get("strike") == request.strike and
                request.option_type in key):
                target_tradingsymbol = meta.get("tradingsymbol")
                break

        if not target_tradingsymbol:
            raise ValueError(
                f"Strike {request.strike} {request.option_type} not found in current chain"
            )

        # Place the order via order service
        from app.services import order_service

        order_id = order_service.place_nfo_order(
            kite=kite,
            tradingsymbol=target_tradingsymbol,
            quantity=request.quantity,
            side="BUY",
            order_type=request.order_type,
            product=request.product,
            price=request.price if request.price > 0 else None,
        )

        if not order_id:
            return {
                "status": "FAILED",
                "message": "Failed to place order",
                "order_id": None,
            }

        # Get current LTP for entry price
        option_quotes = kite.quote([f"NFO:{target_tradingsymbol}"])
        entry_price = option_quotes.get(f"NFO:{target_tradingsymbol}", {}).get("last_price", 0)

        return {
            "order_id": order_id,
            "status": "PENDING",
            "message": "Order placed successfully",
            "trade_details": {
                "tradingsymbol": target_tradingsymbol,
                "strike": request.strike,
                "option_type": request.option_type,
                "quantity": request.quantity,
                "entry_price": entry_price,
                "entry_timestamp": ist_time.now_ist().isoformat(),
            }
        }

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.exception(f"Failed to fire trade: {e}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to fire trade: {str(e)}"
        )
