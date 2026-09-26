from fastapi import APIRouter
from pydantic import BaseModel, Field

from app import state_store

router = APIRouter()


class EnableRequest(BaseModel):
    enabled: bool


class MaxTradesPerDayRequest(BaseModel):
    max_trades_per_day: int = Field(ge=1, le=20)


@router.get("/api/vwap-slope-strategy/status")
def get_status():
    settings = state_store.get_vwap_slope_settings()
    return {
        "enabled": settings["enabled"],
        "positions": state_store.get_vwap_slope_positions(),
        "trades_today": state_store.get_vwap_slope_trades_today(),
        "max_trades_per_day": settings["max_trades_per_day"],
    }


@router.post("/api/vwap-slope-strategy/enable")
def set_enabled(req: EnableRequest):
    state_store.set_vwap_slope_enabled(req.enabled)
    return {"enabled": req.enabled}


@router.post("/api/vwap-slope-strategy/max-trades-per-day")
def set_max_trades_per_day(req: MaxTradesPerDayRequest):
    state_store.set_vwap_slope_max_trades_per_day(req.max_trades_per_day)
    return {"max_trades_per_day": req.max_trades_per_day}


@router.get("/api/vwap-slope-strategy/signals")
def get_signals(limit: int = 50):
    return state_store.get_vwap_slope_signals(limit=limit)
