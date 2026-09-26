from fastapi import APIRouter
from pydantic import BaseModel, Field

from app import state_store
from app.config import CREDIT_STOP_ATM_DELTA, CREDIT_MAX_LOSS_POINTS
from app.services import stoxkart_credit_strategy

router = APIRouter()


class EnableRequest(BaseModel):
    enabled: bool


class MaxTradesPerDayRequest(BaseModel):
    max_trades_per_day: int = Field(ge=1, le=20)


@router.get("/api/stoxkart-credit/status")
def get_status():
    settings = state_store.get_stoxkart_credit_settings()
    position = state_store.get_stoxkart_credit_position()
    current_cost = stoxkart_credit_strategy.current_credit_spread_cost(position) if position else None
    current_delta = stoxkart_credit_strategy.current_short_leg_delta(position) if position else None

    return {
        "enabled": settings["enabled"],
        "position": position,
        "current_cost": current_cost,
        "current_delta": current_delta,
        "trades_today": state_store.get_stoxkart_credit_trades_today(),
        "max_trades_per_day": settings["max_trades_per_day"],
        "stop_atm_delta": CREDIT_STOP_ATM_DELTA,
        "max_loss_points": CREDIT_MAX_LOSS_POINTS,
    }


@router.post("/api/stoxkart-credit/enable")
def set_enabled(req: EnableRequest):
    state_store.set_stoxkart_credit_enabled(req.enabled)
    return {"enabled": req.enabled}


@router.post("/api/stoxkart-credit/max-trades-per-day")
def set_max_trades_per_day(req: MaxTradesPerDayRequest):
    state_store.set_stoxkart_credit_max_trades_per_day(req.max_trades_per_day)
    return {"max_trades_per_day": req.max_trades_per_day}


@router.get("/api/stoxkart-credit/events")
def get_events(limit: int = 50):
    return state_store.get_stoxkart_credit_events(limit=limit)
