from fastapi import APIRouter
from pydantic import BaseModel, Field

from app import state_store

router = APIRouter()


class EnableRequest(BaseModel):
    enabled: bool


class MaxTradesPerDayRequest(BaseModel):
    max_trades_per_day: int = Field(ge=1, le=20)


@router.get("/api/future-strategy/status")
def get_status():
    settings = state_store.get_future_settings()
    return {
        "enabled": settings["enabled"],
        "timeframe": settings["timeframe"],
        "positions": state_store.get_future_positions(),
        "trades_today": state_store.get_future_trades_today(),
        "max_trades_per_day": settings["max_trades_per_day"],
    }


@router.post("/api/future-strategy/enable")
def set_enabled(req: EnableRequest):
    state_store.set_future_enabled(req.enabled)
    return {"enabled": req.enabled}


@router.post("/api/future-strategy/max-trades-per-day")
def set_max_trades_per_day(req: MaxTradesPerDayRequest):
    state_store.set_future_max_trades_per_day(req.max_trades_per_day)
    return {"max_trades_per_day": req.max_trades_per_day}


@router.get("/api/future-strategy/signals")
def get_signals(limit: int = 50):
    return state_store.get_future_signals(limit=limit)
