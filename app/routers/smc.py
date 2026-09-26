from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import kite_client, state_store
from app.config import TIMEFRAMES, TREND_STRATEGY_MIN_ADX
from app.services import smc_backtest, smc_strategy

router = APIRouter()


class EnableRequest(BaseModel):
    enabled: bool


class TimeframeRequest(BaseModel):
    timeframe: Literal["3m", "5m", "15m", "30m", "1h"]


class MaxTradesPerDayRequest(BaseModel):
    max_trades_per_day: int = Field(ge=1, le=20)


@router.get("/api/smc/status")
def get_status():
    settings = state_store.get_smc_settings()
    return {
        "enabled": settings["enabled"],
        "bias_timeframe": settings["bias_timeframe"],
        "entry_timeframe": settings["entry_timeframe"],
        "positions": state_store.get_smc_positions(),
        "trades_today": state_store.get_smc_trades_today(),
        "max_trades_per_day": settings["max_trades_per_day"],
    }


@router.post("/api/smc/enable")
def set_enabled(req: EnableRequest):
    state_store.set_smc_enabled(req.enabled)
    return {"enabled": req.enabled}


@router.post("/api/smc/bias-timeframe")
def set_bias_timeframe(req: TimeframeRequest):
    state_store.set_smc_bias_timeframe(req.timeframe)
    return {"bias_timeframe": req.timeframe}


@router.post("/api/smc/entry-timeframe")
def set_entry_timeframe(req: TimeframeRequest):
    state_store.set_smc_entry_timeframe(req.timeframe)
    return {"entry_timeframe": req.timeframe}


@router.post("/api/smc/max-trades-per-day")
def set_max_trades_per_day(req: MaxTradesPerDayRequest):
    state_store.set_smc_max_trades_per_day(req.max_trades_per_day)
    return {"max_trades_per_day": req.max_trades_per_day}


@router.get("/api/smc/signals")
def get_signals(limit: int = 50):
    return state_store.get_smc_signals(limit=limit)


@router.get("/api/smc/chart")
def get_chart(view_timeframe: Literal["3m", "5m", "15m", "30m", "1h"] | None = None):
    if not kite_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Kite not authenticated yet")

    kite = kite_client.get_kite()
    index = smc_strategy._nifty_index_instrument(kite)
    if not index:
        raise HTTPException(status_code=502, detail="could not resolve the NIFTY index instrument")

    settings = state_store.get_smc_settings()
    # view_timeframe is display-only - see strategy.get_chart's own copy of
    # this comment for the full reasoning (doesn't touch the live
    # settings["entry_timeframe"] real signals/orders still fire on).
    entry_timeframe = view_timeframe or settings["entry_timeframe"]
    bias_candles = smc_strategy.fetch_bias_candles(kite, index, settings["bias_timeframe"])
    entry_candles = smc_strategy.fetch_today_candles(kite, index, entry_timeframe)
    prior_day_high, prior_day_low = smc_strategy.get_prior_day_high_low(kite, index)
    payload = smc_strategy.chart_payload(bias_candles, entry_candles, prior_day_high, prior_day_low)

    # bias_candles already spans SMC_BIAS_LOOKBACK_DAYS (see
    # fetch_bias_candles) - already the same continuous series the live ADX
    # entry gate checks, so no extra fetch needed here (unlike VWAP/ORB).
    payload["adx"] = smc_strategy.align_adx_to_candles(bias_candles, entry_candles)
    payload["adx_threshold"] = TREND_STRATEGY_MIN_ADX

    positions = state_store.get_smc_positions()
    payload["option"] = (
        smc_strategy.option_chart_payload(kite, positions[0], settings["entry_timeframe"]) if positions else None
    )
    return payload


@router.get("/api/smc/backtest")
def get_backtest(
    bias_timeframe: str = "15m",
    entry_timeframe: str = "5m",
    days: int = 7,
):
    if bias_timeframe not in TIMEFRAMES or entry_timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail="unknown timeframe")
    if not kite_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Kite not authenticated yet")

    try:
        return smc_backtest.run_backtest(kite_client.get_kite(), bias_timeframe, entry_timeframe, days)
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e))


@router.get("/api/smc/backtest/day")
def get_backtest_day(
    date: str, bias_timeframe: str = "15m", entry_timeframe: str = "5m", instrument_token: int | None = None,
):
    if bias_timeframe not in TIMEFRAMES or entry_timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail="unknown timeframe")
    if not kite_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Kite not authenticated yet")

    try:
        return smc_backtest.get_day_chart_data(
            kite_client.get_kite(), date, bias_timeframe, entry_timeframe, instrument_token
        )
    except (RuntimeError, ValueError) as e:
        raise HTTPException(status_code=502, detail=str(e))
