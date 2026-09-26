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

    return {
        "enabled": settings["enabled"],
        "position": position,
        "current_cost": current_cost,
        "current_delta": current_delta,
        "trades_today": state_store.get_credit_trades_today(),
        "max_trades_per_day": settings["max_trades_per_day"],
        "stop_atm_delta": CREDIT_STOP_ATM_DELTA,
        "profit_target_pct": CREDIT_PROFIT_TARGET_PCT,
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
