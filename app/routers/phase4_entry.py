"""Phase 4 multi-timeframe entry system with position limit enforcement.

Endpoints:
- POST /api/phase4/auto-fire - Fire a trade if position limits allow
- GET /api/phase4/entry-signal - Get multi-timeframe entry signal with strike selection
- GET /api/phase4/position-status - Get current position capacity status
- GET /api/phase4/strategies-swing - Get swing strategy recommendation
- GET /api/phase4/strategies-intraday - Get intraday strategy recommendation
"""
import logging
from typing import Literal, Optional
from datetime import datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.position_manager import get_position_manager
from app.services import multi_timeframe_signals
from app import ist_time

logger = logging.getLogger(__name__)

router = APIRouter()


class AutoFireRequest(BaseModel):
    """Request to fire a trade (entry position)."""

    mode: Literal["swing", "intraday"]
    strike: int
    option_type: Literal["CE", "PE"]
    entry_premium: float = Field(gt=0)
    quantity: int = Field(ge=1, le=100)
    max_loss: float = Field(gt=0)
    target_premium: float = Field(gt=0)
    stop_loss_premium: float = Field(ge=0)


@router.post("/api/phase4/auto-fire")
async def auto_fire(request: AutoFireRequest) -> dict:
    """
    Fire a trade (entry) if position limits allow.
    Rejects if mode is at capacity.

    Returns:
        {
            "status": "fired" | "rejected" | "error",
            "reason": str,  # Only if rejected/error
            "order_id": str,  # Only if fired
            "position_id": str,  # Only if fired
            "active_positions": dict,  # Position status
            "entry_time": str  # ISO8601 timestamp
        }
    """
    try:
        pm = get_position_manager()

        # STEP 1: Check if position limit allows
        allowed, reason = pm.can_fire_trade(request.mode)
        if not allowed:
            status = pm.get_position_status()
            logger.warning(f"Trade rejected - {reason}")
            return {
                "status": "rejected",
                "reason": reason,
                "active_positions": status,
            }

        # STEP 2: Validate premium is in allowed range
        limits = pm.get_limits()
        if not (limits["premium_min"] <= request.entry_premium <= limits["premium_max"]):
            logger.warning(
                f"Trade rejected - Premium {request.entry_premium} outside range "
                f"[{limits['premium_min']}, {limits['premium_max']}]"
            )
            return {
                "status": "rejected",
                "reason": f"Premium {request.entry_premium} outside allowed range "
                f"[{limits['premium_min']}, {limits['premium_max']}]",
                "active_positions": pm.get_position_status(),
            }

        # STEP 3: Proceed with trade if limits allow
        # In production, this would place actual order with broker API
        # For now, simulate order placement
        try:
            # Simulate order placement (would be kite_client.place_order(...) in production)
            order_response = {
                "order_id": f"order_{ist_time.now_ist().timestamp()}",
                "status": "complete",
                "message": "Order placed successfully",
            }

            # STEP 4: Add position to manager on success
            success, position, error_msg = pm.add_position(
                mode=request.mode,
                strike=request.strike,
                option_type=request.option_type,
                entry_premium=request.entry_premium,
                quantity=request.quantity,
                max_loss=request.max_loss,
                target_premium=request.target_premium,
                stop_loss_premium=request.stop_loss_premium,
            )

            if success:
                logger.info(
                    f"Trade fired: {position.id} - {request.mode} "
                    f"{request.strike}{request.option_type} @ {request.entry_premium}"
                )
                return {
                    "status": "fired",
                    "reason": "",
                    "order_id": order_response["order_id"],
                    "position_id": position.id,
                    "active_positions": pm.get_position_status(),
                    "entry_time": ist_time.now_ist().isoformat(),
                }
            else:
                logger.warning(f"Position rejected - {error_msg}")
                return {
                    "status": "rejected",
                    "reason": f"Position rejected: {error_msg}",
                    "active_positions": pm.get_position_status(),
                }

        except Exception as e:
            logger.error(f"Order placement failed: {e}", exc_info=True)
            return {
                "status": "error",
                "reason": f"Order placement failed: {str(e)}",
                "active_positions": pm.get_position_status(),
            }

    except Exception as e:
        logger.error(f"Auto-fire failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/api/phase4/entry-signal")
async def get_entry_signal(quantity: int = 65) -> dict:
    """
    Get multi-timeframe entry signal with strike selection.

    Includes timeframe signals, order flow metrics, entry signal,
    and strike selection (if signal valid).

    Returns:
        {
            "timeframe_signals": {...},
            "order_flow": {...},
            "entry_signal": {...},
            "strike_selection": {...} or None,
            "position_limit": {
                "can_fire": bool,
                "reason": str,
                "active_count": int,
                "max_allowed": int
            },
            "timestamp": str
        }
    """
    try:
        pm = get_position_manager()

        # Get multi-timeframe signals with strike selection
        signals = multi_timeframe_signals.get_entry_signal_with_strike_selection(
            quantity=quantity
        )

        # Determine mode based on signal type
        signal_type = signals.get("entry_signal", {}).get("signal_type")
        mode = "intraday" if signal_type != "wait" else None

        # Check position limits for the detected signal
        position_limit = {
            "can_fire": True,
            "reason": "",
            "active_count": 0,
            "max_allowed": 0,
        }

        if mode:
            allowed, reason = pm.can_fire_trade(mode)
            status = pm.get_position_status()
            position_limit = {
                "can_fire": allowed,
                "reason": reason,
                "active_count": status[f"{mode}_active"],
                "max_allowed": status[f"max_{mode}"],
            }

            if not allowed:
                logger.info(f"Entry signal available but position limit reached: {reason}")

        # Add position limit info to response
        signals["position_limit"] = position_limit

        return signals

    except Exception as e:
        logger.error(f"Failed to get entry signal: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/api/phase4/position-status")
async def get_position_status_endpoint() -> dict:
    """
    Get current position capacity status.

    Returns:
        {
            "active_count": int,
            "swing_active": int,
            "intraday_active": int,
            "max_swing": int,
            "max_intraday": int,
            "max_total": int,
            "can_open_swing": bool,
            "can_open_intraday": bool,
            "capacity_status": str,
            "total_pnl": float,
            "limits": dict
        }
    """
    try:
        pm = get_position_manager()
        status = pm.get_position_status()
        status["limits"] = pm.get_limits()
        return status
    except Exception as e:
        logger.error(f"Failed to get position status: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/api/phase4/strategies-swing")
async def get_swing_strategy() -> dict:
    """
    Get swing strategy recommendation with position limit check.

    Returns:
        {
            "available": bool,
            "reason": str,  # If not available
            "strategy": {...},  # If available
            "position_limit": {
                "can_fire": bool,
                "active": int,
                "max": int,
                "reason": str
            },
            "timestamp": str
        }
    """
    try:
        pm = get_position_manager()

        # Check if swing mode is available
        allowed, reason = pm.can_fire_trade("swing")
        status = pm.get_position_status()

        if not allowed:
            logger.info(f"Swing strategy unavailable - {reason}")
            return {
                "available": False,
                "reason": reason,
                "strategy": None,
                "position_limit": {
                    "can_fire": False,
                    "active": status["swing_active"],
                    "max": status["max_swing"],
                    "reason": reason,
                },
                "timestamp": ist_time.now_ist().isoformat(),
            }

        # Get multi-timeframe signals
        signals = multi_timeframe_signals.get_multi_timeframe_signals()

        # Filter for swing-relevant signals (typically lower frequency)
        strategy = {
            "type": "multi_timeframe_swing",
            "timeframe_signals": signals["timeframe_signals"],
            "order_flow": signals["order_flow"],
            "entry_signal": signals["entry_signal"],
            "recommendation": {
                "direction": signals["timeframe_signals"]["five_min"]["direction"],
                "confidence": signals["entry_signal"]["confidence"],
                "entry_premium": signals["entry_signal"]["entry_premium"],
                "target": signals["entry_signal"]["target_price"],
                "stop_loss": signals["entry_signal"]["stop_loss_price"],
            },
        }

        return {
            "available": True,
            "reason": "",
            "strategy": strategy,
            "position_limit": {
                "can_fire": True,
                "active": status["swing_active"],
                "max": status["max_swing"],
                "reason": "",
            },
            "timestamp": ist_time.now_ist().isoformat(),
        }

    except Exception as e:
        logger.error(f"Failed to get swing strategy: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/api/phase4/strategies-intraday")
async def get_intraday_strategies() -> dict:
    """
    Get intraday strategy recommendations with position limit check.

    Returns:
        {
            "available": bool,
            "reason": str,  # If not available
            "strategies": [...],  # If available
            "position_limit": {
                "can_fire": bool,
                "active": int,
                "max": int,
                "reason": str
            },
            "timestamp": str
        }
    """
    try:
        pm = get_position_manager()

        # Check if intraday mode is available
        allowed, reason = pm.can_fire_trade("intraday")
        status = pm.get_position_status()

        if not allowed:
            logger.info(f"Intraday strategies unavailable - {reason}")
            return {
                "available": False,
                "reason": reason,
                "strategies": [],
                "position_limit": {
                    "can_fire": False,
                    "active": status["intraday_active"],
                    "max": status["max_intraday"],
                    "reason": reason,
                },
                "timestamp": ist_time.now_ist().isoformat(),
            }

        # Get multi-timeframe signals with strike selection
        signals = multi_timeframe_signals.get_entry_signal_with_strike_selection()

        # Build strategy list
        strategies = []

        entry_signal = signals.get("entry_signal", {})
        if entry_signal.get("signal_type") != "wait":
            strategy = {
                "id": f"intraday_{ist_time.now_ist().timestamp()}",
                "type": "multi_timeframe_breakout",
                "signal_type": entry_signal.get("signal_type"),
                "confidence": entry_signal.get("confidence"),
                "timeframe_signals": signals["timeframe_signals"],
                "order_flow": signals["order_flow"],
                "entry_signal": entry_signal,
                "strike_selection": signals.get("strike_selection"),
            }
            strategies.append(strategy)

        return {
            "available": len(strategies) > 0,
            "reason": "" if strategies else "No valid intraday signals",
            "strategies": strategies,
            "position_limit": {
                "can_fire": True,
                "active": status["intraday_active"],
                "max": status["max_intraday"],
                "reason": "",
            },
            "timestamp": ist_time.now_ist().isoformat(),
        }

    except Exception as e:
        logger.error(f"Failed to get intraday strategies: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))
