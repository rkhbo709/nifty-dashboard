from fastapi import APIRouter
from pydantic import BaseModel, Field

from app import state_store
from app.config import CREDIT_PROFIT_TARGET_PCT, CREDIT_STOP_ATM_DELTA
from app.services import vwap_credit_strategy

router = APIRouter()


class EnableRequest(BaseModel):
    enabled: bool


class MaxTradesPerDayRequest(BaseModel):
    max_trades_per_day: int = Field(ge=1, le=20)


@router.get("/api/credit/status")
def get_status():
    settings = state_store.get_credit_settings()
    position = state_store.get_credit_position()
    current_cost = vwap_credit_strategy.current_credit_spread_cost(position) if position else None
    current_delta = vwap_credit_strategy.current_short_leg_delta(position) if position else None

    # Calculate live risk metrics for display
    risk_display = {}
    if position and current_cost is not None:
        entry_credit = position.get("entry_credit", 0)
        current_pnl_points = entry_credit - current_cost
        max_loss_points = position.get("spread_width", 0) - entry_credit

        risk_display = {
            "entry_credit": entry_credit,
            "current_cost": current_cost,
            "current_pnl_points": current_pnl_points,
            "current_pnl_percentage": (current_pnl_points / entry_credit * 100) if entry_credit > 0 else 0,
            "max_loss_points": max_loss_points,
            "max_loss_percentage": (max_loss_points / entry_credit * 100) if entry_credit > 0 else 0,
            "quantity": position.get("quantity", 0),
            "current_pnl_rupees": current_pnl_points * position.get("quantity", 0),
            "max_loss_rupees": max_loss_points * position.get("quantity", 0),
            "stop_loss_points": CREDIT_MAX_LOSS_POINTS,
            "profit_target_points": entry_credit * CREDIT_PROFIT_TARGET_PCT,
        }

    return {
        "enabled": settings["enabled"],
        "position": position,
        "current_cost": current_cost,
        "current_delta": current_delta,
        "risk_metrics": risk_display,
        "trades_today": state_store.get_credit_trades_today(),
        "max_trades_per_day": settings["max_trades_per_day"],
        "stop_atm_delta": CREDIT_STOP_ATM_DELTA,
        "profit_target_pct": CREDIT_PROFIT_TARGET_PCT,
        "max_loss_points": CREDIT_MAX_LOSS_POINTS,
    }


@router.post("/api/credit/enable")
def set_enabled(req: EnableRequest):
    state_store.set_credit_enabled(req.enabled)
    return {"enabled": req.enabled}


@router.post("/api/credit/max-trades-per-day")
def set_max_trades_per_day(req: MaxTradesPerDayRequest):
    state_store.set_credit_max_trades_per_day(req.max_trades_per_day)
    return {"max_trades_per_day": req.max_trades_per_day}


@router.get("/api/credit/events")
def get_events(limit: int = 50):
    return state_store.get_credit_events(limit=limit)


@router.post("/api/credit/clear-position")
def clear_position():
    """Clear stale credit position from Firestore when it's already been closed at the broker."""
    state_store.set_credit_position(None)
    return {"message": "Credit position cleared. Strategy can now enter new trades."}
