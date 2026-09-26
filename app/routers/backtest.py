from fastapi import APIRouter, HTTPException

from app import kite_client
from app.config import (
    STRATEGY_MAX_VWAP_DISTANCE_POINTS,
    STRATEGY_PREMIUM_MAX,
    STRATEGY_STOPLOSS_BUFFER_POINTS,
    STRATEGY_STRONG_TREND_ADX,
    STRATEGY_TARGET_RR_RATIO,
    STRATEGY_VOLUME_AVG_WINDOW,
    STRATEGY_VOLUME_SURGE_MULTIPLIER,
    STRATEGY_VOLUME_SURGE_WINDOW_CANDLES,
    TIMEFRAMES,
)
from app.services import backtest

router = APIRouter()


@router.get("/api/backtest")
def get_backtest(
    bias_timeframe: str = "5m",
    entry_timeframe: str = "1m",
    days: int = 7,
    volume_surge_multiplier: float = STRATEGY_VOLUME_SURGE_MULTIPLIER,
    stoploss_buffer: float = STRATEGY_STOPLOSS_BUFFER_POINTS,
    target_rr: float = STRATEGY_TARGET_RR_RATIO,
    volume_surge_window_candles: int = STRATEGY_VOLUME_SURGE_WINDOW_CANDLES,
    strong_trend_adx: float = STRATEGY_STRONG_TREND_ADX,
    max_vwap_distance_points: float = STRATEGY_MAX_VWAP_DISTANCE_POINTS,
    volume_avg_window: int = STRATEGY_VOLUME_AVG_WINDOW,
    premium_max: float = STRATEGY_PREMIUM_MAX,
    require_slope: bool = False,
    slope_lookback_candles: int = 3,
    slope_min_points: float = 1.0,
):
    """All of these default to the live strategy's own configured settings,
    but can be overridden here to compare tunings against the same
    historical window - e.g. volume_surge_multiplier=0 to test with the
    volume filter off, a wider volume_surge_window_candles to test a longer
    volume-lull tolerance, a lower strong_trend_adx to test exempting more
    moderately-trending setups from the volume/distance checks, a shorter
    volume_avg_window to test a baseline that tracks NIFTY's declining
    intraday volume profile with less lag, or a higher premium_max to test
    whether the delta band's current pricing (e.g. on a monthly contract
    with more time value than a typical weekly) is being cut off by too
    tight a ceiling. This only affects this one backtest run, never the
    live strategy's actual configured behavior."""
    if bias_timeframe not in TIMEFRAMES or entry_timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail="unknown timeframe")
    if not kite_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Kite not authenticated yet")

    try:
        return backtest.run_backtest(
            kite_client.get_kite(), bias_timeframe, entry_timeframe, days,
            volume_surge_multiplier, stoploss_buffer, target_rr,
            volume_surge_window_candles, strong_trend_adx, max_vwap_distance_points,
            volume_avg_window, premium_max,
            require_slope=require_slope, slope_lookback_candles=slope_lookback_candles, slope_min_points=slope_min_points,
        )
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e))


@router.get("/api/backtest/signal-funnel")
def get_signal_funnel(
    bias_timeframe: str = "5m", entry_timeframe: str = "1m", days: int = 14,
    require_slope: bool = False, slope_lookback_candles: int = 3, slope_min_points: float = 1.0,
):
    if bias_timeframe not in TIMEFRAMES or entry_timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail="unknown timeframe")
    if not kite_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Kite not authenticated yet")

    try:
        return backtest.run_signal_funnel_report(
            kite_client.get_kite(), bias_timeframe, entry_timeframe, days,
            require_slope=require_slope, slope_lookback_candles=slope_lookback_candles, slope_min_points=slope_min_points,
        )
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e))


@router.get("/api/backtest/day")
def get_backtest_day(
    date: str, bias_timeframe: str = "5m", entry_timeframe: str = "1m", instrument_token: int | None = None,
):
    if bias_timeframe not in TIMEFRAMES or entry_timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail="unknown timeframe")
    if not kite_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Kite not authenticated yet")

    try:
        return backtest.get_day_chart_data(
            kite_client.get_kite(), date, bias_timeframe, entry_timeframe, instrument_token
        )
    except (RuntimeError, ValueError) as e:
        raise HTTPException(status_code=502, detail=str(e))
