from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import kite_client, state_store
from app.config import TIMEFRAMES, TREND_STRATEGY_MIN_ADX
from app.services import instruments, orb_backtest, orb_strategy

router = APIRouter()


class EnableRequest(BaseModel):
    enabled: bool


class TimeframeRequest(BaseModel):
    timeframe: Literal["3m", "5m", "15m", "30m", "1h"]


class MaxTradesPerDayRequest(BaseModel):
    max_trades_per_day: int = Field(ge=1, le=20)


@router.get("/api/orb/status")
def get_status():
    settings = state_store.get_orb_settings()
    return {
        "enabled": settings["enabled"],
        "timeframe": settings["timeframe"],
        "positions": state_store.get_orb_positions(),
        "trades_today": state_store.get_orb_trades_today(),
        "max_trades_per_day": settings["max_trades_per_day"],
    }


@router.post("/api/orb/enable")
def set_enabled(req: EnableRequest):
    state_store.set_orb_enabled(req.enabled)
    return {"enabled": req.enabled}


@router.post("/api/orb/timeframe")
def set_timeframe(req: TimeframeRequest):
    state_store.set_orb_timeframe(req.timeframe)
    return {"timeframe": req.timeframe}


@router.post("/api/orb/max-trades-per-day")
def set_max_trades_per_day(req: MaxTradesPerDayRequest):
    state_store.set_orb_max_trades_per_day(req.max_trades_per_day)
    return {"max_trades_per_day": req.max_trades_per_day}


@router.get("/api/orb/signals")
def get_signals(limit: int = 50):
    return state_store.get_orb_signals(limit=limit)


@router.get("/api/orb/chart")
def get_chart(view_timeframe: Literal["3m", "5m", "15m", "30m", "1h"] | None = None):
    if not kite_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Kite not authenticated yet")

    kite = kite_client.get_kite()
    future = instruments.current_nifty_future(kite)
    if not future:
        raise HTTPException(status_code=502, detail="could not resolve the current NIFTY future")

    settings = state_store.get_orb_settings()
    # view_timeframe is display-only - see strategy.get_chart's own copy of
    # this comment for the full reasoning (doesn't touch the live
    # settings["timeframe"] real signals/orders still fire on).
    display_timeframe = view_timeframe or settings["timeframe"]
    candles = orb_strategy.fetch_today_candles(kite, future, display_timeframe)
    payload = orb_strategy.chart_payload(candles)

    # Continuous multi-day ADX (same series the live entry gate actually
    # checks), aligned to the candles being charted - see
    # vwap_strategy.strategy_loop's own copy of this for the full reasoning.
    adx_candles = orb_strategy.fetch_recent_candles(kite, future, settings["timeframe"])
    payload["adx"] = orb_strategy.align_adx_to_candles(adx_candles, candles)
    payload["adx_threshold"] = TREND_STRATEGY_MIN_ADX

    # Multiple positions can be open at once; the option chart panel can only
    # show one at a time, so this shows the first (oldest) open position -
    # "positions" in the status response is the complete list.
    positions = state_store.get_orb_positions()
    payload["option"] = (
        orb_strategy.option_chart_payload(kite, positions[0], settings["timeframe"]) if positions else None
    )
    return payload


@router.get("/api/orb/backtest")
def get_backtest(
    timeframe: str = "5m",
    days: int = 7,
    volume_surge_multiplier: float | None = None,
    stoploss_buffer: float | None = None,
    target_rr: float | None = None,
):
    """volume_surge_multiplier/stoploss_buffer/target_rr all default to the
    live strategy's own configured settings (via orb_backtest.run_backtest's
    own defaults) when omitted, but can be overridden here to compare
    tunings against the same historical window."""
    if timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"unknown timeframe {timeframe!r}")
    if not kite_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Kite not authenticated yet")

    kwargs = {
        k: v for k, v in {
            "volume_surge_multiplier": volume_surge_multiplier,
            "stoploss_buffer": stoploss_buffer,
            "target_rr": target_rr,
        }.items() if v is not None
    }
    try:
        return orb_backtest.run_backtest(kite_client.get_kite(), timeframe, days, **kwargs)
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e))


@router.get("/api/orb/backtest/day")
def get_backtest_day(date: str, timeframe: str = "5m", instrument_token: int | None = None):
    if timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"unknown timeframe {timeframe!r}")
    if not kite_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Kite not authenticated yet")

    try:
        return orb_backtest.get_day_chart_data(kite_client.get_kite(), date, timeframe, instrument_token)
    except (RuntimeError, ValueError) as e:
        raise HTTPException(status_code=502, detail=str(e))
