"""Position management API endpoints.

Endpoints:
- POST /api/positions/validate-entry - Check if entry allowed
- POST /api/positions/open - Open new position
- GET /api/positions/active - List active positions
- GET /api/positions/status - Get capacity status
- POST /api/positions/close - Close position
- GET /api/positions/history - Get closed positions
- PUT /api/positions/config - Update configuration
- GET /api/positions/summary - Get comprehensive summary
"""
import logging
from typing import Literal, Optional
from datetime import datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.position_manager import get_position_manager
from app.config.trading_config import PositionLimits

logger = logging.getLogger(__name__)

router = APIRouter()


class ValidateEntryRequest(BaseModel):
    """Validate if entry is allowed."""

    mode: Literal["swing", "intraday"]
    strike: int
    entry_premium: float


class OpenPositionRequest(BaseModel):
    """Open new position."""

    mode: Literal["swing", "intraday"]
    strike: int
    option_type: Literal["CE", "PE"]
    entry_premium: float = Field(gt=0)
    quantity: int = Field(ge=1, le=100)
    max_loss: float = Field(gt=0)
    target_premium: float = Field(gt=0)
    stop_loss_premium: float = Field(ge=0)


class ClosePositionRequest(BaseModel):
    """Close an active position."""

    position_id: str
    exit_premium: float = Field(gt=0)
    reason: str = "Manual"


class UpdateConfigRequest(BaseModel):
    """Update position limits configuration."""

    max_swing_positions: Optional[int] = None
    max_intraday_positions: Optional[int] = None
    max_total_positions: Optional[int] = None
    auto_close_on_sl: Optional[bool] = None
    auto_close_on_target: Optional[bool] = None
    position_timeout_hours: Optional[int] = None
    premium_min: Optional[float] = None
    premium_max: Optional[float] = None


@router.post("/api/positions/validate-entry")
def validate_entry(req: ValidateEntryRequest) -> dict:
    """Validate if entry is allowed based on position limits and premium range.

    Returns:
        {
            "allowed": bool,
            "reason": str,  # Empty if allowed
            "active_count": int,
            "mode_count": int,
            "max_allowed": int,
            "premium_valid": bool,
            "premium_range": [min, max]
        }
    """
    try:
        pm = get_position_manager()

        # Check limits
        allowed, reason = pm.can_fire_trade(req.mode)

        # Get current counts
        status = pm.get_position_status()
        mode_count = status[f"{req.mode}_active"]
        max_allowed = status[f"max_{req.mode}"]

        # Check premium range
        limits = pm.get_limits()
        premium_valid = limits["premium_min"] <= req.entry_premium <= limits["premium_max"]

        if not premium_valid:
            allowed = False
            reason = (
                f"Premium {req.entry_premium} outside range "
                f"[{limits['premium_min']}, {limits['premium_max']}]"
            )

        return {
            "allowed": allowed,
            "reason": reason,
            "active_count": status["active_count"],
            "mode_count": mode_count,
            "max_allowed": max_allowed,
            "premium_valid": premium_valid,
            "premium_range": [limits["premium_min"], limits["premium_max"]],
        }
    except Exception as e:
        logger.error(f"Entry validation failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/api/positions/open")
def open_position(req: OpenPositionRequest) -> dict:
    """Open a new position if limits allow.

    Returns:
        {
            "success": bool,
            "position_id": str,
            "position": Position dict,
            "reason": str  # If failed
        }
    """
    try:
        pm = get_position_manager()

        success, position, reason = pm.add_position(
            mode=req.mode,
            strike=req.strike,
            option_type=req.option_type,
            entry_premium=req.entry_premium,
            quantity=req.quantity,
            max_loss=req.max_loss,
            target_premium=req.target_premium,
            stop_loss_premium=req.stop_loss_premium,
        )

        if success:
            logger.info(f"Position opened: {position.id}")
            return {
                "success": True,
                "position_id": position.id,
                "position": position.to_dict(),
                "reason": "",
            }
        else:
            logger.warning(f"Position rejected: {reason}")
            return {
                "success": False,
                "position_id": None,
                "position": None,
                "reason": reason,
            }
    except Exception as e:
        logger.error(f"Position open failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/api/positions/active")
def get_active_positions(mode: Optional[str] = None) -> dict:
    """Get list of active positions.

    Args:
        mode: Optional filter "swing" or "intraday"

    Returns:
        {
            "active_positions": [Position dicts],
            "count": int
        }
    """
    try:
        pm = get_position_manager()
        positions = pm.get_active_positions(mode=mode)

        return {
            "active_positions": positions,
            "count": len(positions),
            "mode_filter": mode,
        }
    except Exception as e:
        logger.error(f"Get active positions failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/api/positions/status")
def get_position_status() -> dict:
    """Get current position counts and capacity status.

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
            "total_closed_positions": int
        }
    """
    try:
        pm = get_position_manager()
        return pm.get_position_status()
    except Exception as e:
        logger.error(f"Get position status failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/api/positions/close")
def close_position(req: ClosePositionRequest) -> dict:
    """Close an active position.

    Returns:
        {
            "success": bool,
            "position": Closed position dict,
            "pnl": float,
            "roi_pct": float,
            "reason": str  # Error message if failed
        }
    """
    try:
        pm = get_position_manager()

        success, position, reason = pm.close_position(
            position_id=req.position_id,
            exit_premium=req.exit_premium,
            reason=req.reason,
        )

        if success:
            roi_pct = (
                (position.pnl / (position.entry_premium * position.quantity * 100)) * 100
                if position.entry_premium > 0
                else 0
            )
            logger.info(f"Position closed: {req.position_id} - P&L ₹{position.pnl:.2f} ({roi_pct:.1f}%)")
            return {
                "success": True,
                "position": position.to_dict(),
                "pnl": position.pnl,
                "roi_pct": roi_pct,
                "reason": "",
            }
        else:
            logger.warning(f"Position close failed: {reason}")
            return {
                "success": False,
                "position": None,
                "pnl": None,
                "roi_pct": None,
                "reason": reason,
            }
    except Exception as e:
        logger.error(f"Position close failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/api/positions/history")
def get_position_history(limit: int = 100) -> dict:
    """Get closed positions history.

    Args:
        limit: Maximum number of closed positions to return

    Returns:
        {
            "closed_positions": [Position dicts],
            "count": int,
            "total_pnl": float
        }
    """
    try:
        pm = get_position_manager()
        positions = pm.get_closed_positions(limit=limit)
        total_pnl = sum(p.get("pnl", 0) for p in positions if p.get("pnl"))

        return {
            "closed_positions": positions,
            "count": len(positions),
            "total_pnl": total_pnl,
            "limit": limit,
        }
    except Exception as e:
        logger.error(f"Get position history failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.put("/api/positions/config")
def update_position_config(req: UpdateConfigRequest) -> dict:
    """Update position limits configuration at runtime.

    Returns:
        {
            "success": bool,
            "config": Current configuration dict,
            "reason": str  # Error message if validation failed
        }
    """
    try:
        pm = get_position_manager()
        current_limits = pm.get_limits()

        # Build updated config
        updated_config = {
            "max_swing_positions": req.max_swing_positions
            if req.max_swing_positions is not None
            else current_limits["max_swing_positions"],
            "max_intraday_positions": req.max_intraday_positions
            if req.max_intraday_positions is not None
            else current_limits["max_intraday_positions"],
            "max_total_positions": req.max_total_positions
            if req.max_total_positions is not None
            else current_limits["max_total_positions"],
            "auto_close_on_sl": req.auto_close_on_sl
            if req.auto_close_on_sl is not None
            else current_limits["auto_close_on_sl"],
            "auto_close_on_target": req.auto_close_on_target
            if req.auto_close_on_target is not None
            else current_limits["auto_close_on_target"],
            "position_timeout_hours": req.position_timeout_hours
            if req.position_timeout_hours is not None
            else current_limits["position_timeout_hours"],
            "premium_min": req.premium_min if req.premium_min is not None else current_limits["premium_min"],
            "premium_max": req.premium_max if req.premium_max is not None else current_limits["premium_max"],
        }

        # Validate
        new_limits = PositionLimits(**updated_config)
        valid, error_msg = new_limits.validate()

        if not valid:
            logger.warning(f"Config validation failed: {error_msg}")
            return {
                "success": False,
                "config": current_limits,
                "reason": error_msg,
            }

        # Apply
        pm.set_limits(new_limits)
        logger.info(f"Position config updated: {updated_config}")

        return {
            "success": True,
            "config": pm.get_limits(),
            "reason": "",
        }
    except Exception as e:
        logger.error(f"Config update failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/api/positions/config")
def get_position_config() -> dict:
    """Get current position limits configuration.

    Returns:
        Position limits configuration dictionary
    """
    try:
        pm = get_position_manager()
        return pm.get_limits()
    except Exception as e:
        logger.error(f"Get config failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/api/positions/update-prices")
def update_position_prices(prices: dict) -> dict:
    """Update current market prices for P&L tracking.

    Request body: {"position_id": current_premium, ...}

    Returns:
        {
            "updated_count": int,
            "auto_closed": [Closed position dicts]
        }
    """
    try:
        pm = get_position_manager()

        # Update prices
        for position_id, current_premium in prices.items():
            pm.update_position_premium(position_id, current_premium)

        # Check for auto-close
        auto_closed = pm.check_sl_targets(prices)

        return {
            "updated_count": len(prices),
            "auto_closed": auto_closed,
            "auto_closed_count": len(auto_closed),
        }
    except Exception as e:
        logger.error(f"Update prices failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/api/positions/summary")
def get_position_summary() -> dict:
    """Get comprehensive position summary.

    Returns:
        {
            "status": Position status,
            "active_positions": [Active Position dicts],
            "recent_closed": [Recent closed Position dicts]
        }
    """
    try:
        pm = get_position_manager()
        return pm.get_summary()
    except Exception as e:
        logger.error(f"Get summary failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/api/positions/daily-stats")
def get_daily_stats(date: Optional[str] = None) -> dict:
    """Get trading stats for a specific day.

    Args:
        date: Date string in YYYY-MM-DD format. Uses today if not provided.

    Returns:
        {
            "date": str,
            "total_trades": int,
            "winning_trades": int,
            "losing_trades": int,
            "total_pnl": float,
            "win_rate": float,
            "largest_win": float,
            "largest_loss": float
        }
    """
    try:
        pm = get_position_manager()
        stats = pm.get_daily_stats(date)
        return stats
    except Exception as e:
        logger.error(f"Get daily stats failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/api/positions/closed-history")
def get_closed_positions_history(limit: int = 50) -> dict:
    """Get closed positions from Firestore (durable history across restarts).

    Args:
        limit: Maximum number of positions to return

    Returns:
        {
            "closed_positions": [Position dicts with full history],
            "count": int,
            "total_pnl": float
        }
    """
    try:
        pm = get_position_manager()
        positions = pm.get_closed_positions_from_firestore(limit=limit)
        total_pnl = sum(p.get("pnl", 0) for p in positions if p.get("pnl"))

        return {
            "closed_positions": positions,
            "count": len(positions),
            "total_pnl": total_pnl,
            "limit": limit,
        }
    except Exception as e:
        logger.error(f"Get closed history failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/api/positions/monthly-summary")
def get_monthly_summary(year: int = None, month: int = None) -> dict:
    """Get monthly trading summary aggregated from daily stats.

    Args:
        year: Year (YYYY). Uses current year if not provided.
        month: Month (1-12). Uses current month if not provided.

    Returns:
        {
            "year_month": str (YYYY-MM),
            "total_trades": int,
            "winning_trades": int,
            "losing_trades": int,
            "total_pnl": float,
            "win_rate": float,
            "largest_win": float,
            "largest_loss": float,
            "daily_breakdown": [{date, stats}]
        }
    """
    try:
        from datetime import date as date_cls

        if year is None:
            year = date_cls.today().year
        if month is None:
            month = date_cls.today().month

        pm = get_position_manager()

        # This is a placeholder - aggregation would require querying all daily stats
        # for a month from Firestore and summing them. For now, return current summary
        month_str = f"{year}-{month:02d}"

        return {
            "year_month": month_str,
            "total_trades": 0,
            "winning_trades": 0,
            "losing_trades": 0,
            "total_pnl": 0,
            "win_rate": 0,
            "largest_win": 0,
            "largest_loss": 0,
            "daily_breakdown": [],
            "note": "Monthly aggregation feature coming soon",
        }
    except Exception as e:
        logger.error(f"Get monthly summary failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))
