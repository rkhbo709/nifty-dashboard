from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import kite_client, state_store
from app.config import STRADDLE_ROLL_LOSS_MULTIPLE, STRADDLE_STOPLOSS_MULTIPLE
from app.services import market_regime, straddle_backtest, straddle_strategy

router = APIRouter()


class EnableRequest(BaseModel):
    enabled: bool


@router.get("/api/straddle/status")
def get_status():
    settings = state_store.get_straddle_settings()
    position = state_store.get_straddle_position()
    day_state = state_store.get_straddle_day_state()

    current_cost = straddle_strategy.current_straddle_cost(position) if position else None

    # A read-only preview of what the regime filter would currently choose
    # (straddle / iron_condor / skip) - shown regardless of whether a
    # position is open or an entry has actually been attempted today, so
    # the Iron Condor logic is visible on the page at all times, not just
    # when it happens to be in use. Cached (market_regime.py) so polling
    # this endpoint doesn't repeatedly hit Kite's historical data API.
    current_regime = None
    preview_strikes = None
    if kite_client.is_authenticated():
        kite = kite_client.get_kite()
        current_regime = market_regime.get_cached_regime_preview(kite)
        # Strike preview is cheap (reads the already-warm market_data cache,
        # same as the real entry functions) so it's recomputed on every poll
        # rather than cached alongside the regime itself - a moving spot
        # price should update which strike this points at immediately.
        if current_regime["decision"] in ("straddle", "iron_condor"):
            preview_strikes = straddle_strategy.preview_strikes(kite, current_regime["decision"])

    return {
        "enabled": settings["enabled"],
        "position": position,
        "current_cost": current_cost,
        "entered_today": day_state.get("entered_today", False),
        "rolls_today": day_state.get("rolls_today", 0),
        "roll_loss_multiple": STRADDLE_ROLL_LOSS_MULTIPLE,
        "stoploss_multiple": STRADDLE_STOPLOSS_MULTIPLE,
        "current_regime": current_regime,
        "preview_strikes": preview_strikes,
    }


@router.post("/api/straddle/enable")
def set_enabled(req: EnableRequest):
    state_store.set_straddle_enabled(req.enabled)
    return {"enabled": req.enabled}


@router.get("/api/straddle/events")
def get_events(limit: int = 50):
    return state_store.get_straddle_events(limit=limit)


@router.get("/api/straddle/backtest")
def get_backtest(timeframe: str = "5m", days: int = 7):
    if not kite_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Kite not authenticated yet")
    try:
        return straddle_backtest.run_backtest(kite_client.get_kite(), timeframe, days)
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e))
