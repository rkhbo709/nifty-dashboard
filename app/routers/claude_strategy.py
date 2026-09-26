from fastapi import APIRouter
from pydantic import BaseModel, Field

from app import state_store
from app.services import claude_strategy

router = APIRouter()


class EnableRequest(BaseModel):
    enabled: bool


class MaxTradesPerDayRequest(BaseModel):
    max_trades_per_day: int = Field(ge=1, le=20)


@router.get("/api/claude-strategy/status")
def get_status():
    settings = state_store.get_claude_strategy_settings()
    position = state_store.get_claude_strategy_position()
    return {
        "enabled": settings["enabled"],
        "position": position,
        # Live mark-to-market on the open position, off the already-warm
        # market_data cache (no extra Kite call) - same helper the pnl
        # router's own paper-trade overview uses. None if no position is
        # open, or if a leg's quote isn't in cache yet (see
        # claude_strategy._leg_current_price's own documented tradeoff for
        # calendar/diagonal spreads' far-expiry leg).
        "pnl_inr": claude_strategy.current_position_pnl_inr(position) if position else None,
        "trades_today": state_store.get_claude_strategy_trades_today(),
        "max_trades_per_day": settings["max_trades_per_day"],
    }


@router.post("/api/claude-strategy/enable")
def set_enabled(req: EnableRequest):
    state_store.set_claude_strategy_enabled(req.enabled)
    return {"enabled": req.enabled}


@router.post("/api/claude-strategy/max-trades-per-day")
def set_max_trades_per_day(req: MaxTradesPerDayRequest):
    state_store.set_claude_strategy_max_trades_per_day(req.max_trades_per_day)
    return {"max_trades_per_day": req.max_trades_per_day}


@router.get("/api/claude-strategy/events")
def get_events(limit: int = 50):
    return state_store.get_claude_strategy_events(limit=limit)
