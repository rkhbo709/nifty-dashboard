"""Watchlist technical signal detection - pure functions, no Kite/I-O,
operating on a symbol's own daily candles across the wide universe (NIFTY
500 + sectors, see app.services.stock_watchlist). Two independent signal
types, both grounded in well-established technical screens rather than
invented criteria:

1. Golden Cross / Death Cross - the 50-SMA crossing above (LONG) or below
   (SHORT) the 200-SMA, a standard trend-following signal (the same "50 SMA
   crossing 200 SMA" screen Trendlyne/Chartink/NSEGuide all publish). Only
   evaluated once both SMAs have a full real window behind them - see
   _sma_series_ready. 2026-08-10: a raw crossover alone can lag or
   false-signal on a choppy stock, so it's gated (not just annotated) by
   RSI, MACD, and volume all confirming the SAME direction - see
   app.config's own WATCHLIST_RSI_*/WATCHLIST_VOLUME_SURGE_MULTIPLIER
   comment block for the exact thresholds and reasoning.

2. Near-52-week-low reversal (LONG only) - price within near_low_pct of its
   own trailing lookback_days low, on a day that closes green above the
   prior close on a volume surge. A 52-week low used alone is a well-known
   unreliable signal (see e.g. Zacks' own "52-week lows" screen notes) - the
   volume-confirmed bounce is the actual trigger, the proximity to the low
   is just the context that makes the bounce worth flagging.

Both reuse vwap_strategy's own SMA/volume-average series helpers, the same
way value_swing_detection.py already does for its own single-SMA signal.
"""
from app.config import (
    WATCHLIST_CROSS_STOPLOSS_LOOKBACK_DAYS,
    WATCHLIST_NEAR_LOW_LOOKBACK_DAYS,
    WATCHLIST_NEAR_LOW_MIN_HISTORY_DAYS,
    WATCHLIST_NEAR_LOW_PCT,
    WATCHLIST_RSI_BEARISH_MAX,
    WATCHLIST_RSI_BULLISH_MIN,
    WATCHLIST_RSI_OVERBOUGHT,
    WATCHLIST_RSI_OVERSOLD,
    WATCHLIST_RSI_PERIOD,
    WATCHLIST_SMA_FAST_PERIOD,
    WATCHLIST_SMA_SLOW_PERIOD,
    WATCHLIST_STOPLOSS_BUFFER_PCT,
    WATCHLIST_TARGET_RR_RATIO,
    WATCHLIST_VOLUME_SURGE_MULTIPLIER,
)
from app.services.indicators import compute_macd, compute_rsi
from app.services.vwap_strategy import compute_sma_series, compute_volume_average_series


def detect_golden_death_cross_signals(
    daily_candles: list[dict],
    fast_period: int = WATCHLIST_SMA_FAST_PERIOD,
    slow_period: int = WATCHLIST_SMA_SLOW_PERIOD,
    stoploss_lookback_days: int = WATCHLIST_CROSS_STOPLOSS_LOOKBACK_DAYS,
    stoploss_buffer_pct: float = WATCHLIST_STOPLOSS_BUFFER_PCT,
    target_rr: float = WATCHLIST_TARGET_RR_RATIO,
    rsi_period: int = WATCHLIST_RSI_PERIOD,
    rsi_overbought: float = WATCHLIST_RSI_OVERBOUGHT,
    rsi_oversold: float = WATCHLIST_RSI_OVERSOLD,
    rsi_bullish_min: float = WATCHLIST_RSI_BULLISH_MIN,
    rsi_bearish_max: float = WATCHLIST_RSI_BEARISH_MAX,
    volume_surge_multiplier: float = WATCHLIST_VOLUME_SURGE_MULTIPLIER,
) -> list[dict]:
    """Returns every golden-cross (LONG) or death-cross (SHORT) signal found
    across daily_candles, in the same {"date","direction","entry_price",
    "stop_loss","target","criteria"} shape vwap_strategy.detect_signals/
    value_swing_detection.detect_signals use, so it plugs into the same
    signal-logging/outcome-tracking machinery.

    A raw SMA crossover is only logged as a signal once RSI, MACD, and
    volume all confirm the SAME direction - a real gate, not just
    annotation, so a crossover with no confirming momentum/volume behind it
    is simply never returned. Golden cross needs rsi_bullish_min <= RSI <=
    rsi_overbought (real upward momentum, not already extended), a positive
    MACD histogram (MACD line above its own signal line), and a volume
    surge on the cross day itself. Death cross mirrors this with
    rsi_oversold <= RSI <= rsi_bearish_max and a negative MACD histogram."""
    fast = compute_sma_series(daily_candles, period=fast_period)
    slow = compute_sma_series(daily_candles, period=slow_period)
    rsi = compute_rsi(daily_candles, period=rsi_period)
    macd = compute_macd(daily_candles)
    volume_averages = compute_volume_average_series(daily_candles)

    signals = []
    for i in range(slow_period, len(daily_candles)):
        candle = daily_candles[i]
        close = candle["close"]
        golden = fast[i - 1] <= slow[i - 1] and fast[i] > slow[i]
        death = fast[i - 1] >= slow[i - 1] and fast[i] < slow[i]
        if not (golden or death):
            continue

        vol_avg = volume_averages[i]
        volume_ok = vol_avg <= 0 or candle.get("volume", 0) >= volume_surge_multiplier * vol_avg
        macd_histogram = macd["histogram"][i]
        window = daily_candles[max(0, i - stoploss_lookback_days):i + 1]

        if golden:
            rsi_ok = rsi_bullish_min <= rsi[i] <= rsi_overbought
            macd_ok = macd_histogram > 0
            if not (rsi_ok and macd_ok and volume_ok):
                continue
            stop_loss = min(c["low"] for c in window) * (1 - stoploss_buffer_pct / 100)
            risk = close - stop_loss
            if risk <= 0:
                continue
            signals.append({
                "date": candle["date"],
                "direction": "LONG",
                "entry_price": close,
                "stop_loss": stop_loss,
                "target": close + target_rr * risk,
                "criteria": {
                    "golden_cross": True, "fast_sma": fast[i], "slow_sma": slow[i],
                    "rsi": rsi[i], "macd_histogram": macd_histogram, "volume_surge": volume_ok,
                },
            })
        else:
            rsi_ok = rsi_oversold <= rsi[i] <= rsi_bearish_max
            macd_ok = macd_histogram < 0
            if not (rsi_ok and macd_ok and volume_ok):
                continue
            stop_loss = max(c["high"] for c in window) * (1 + stoploss_buffer_pct / 100)
            risk = stop_loss - close
            if risk <= 0:
                continue
            signals.append({
                "date": candle["date"],
                "direction": "SHORT",
                "entry_price": close,
                "stop_loss": stop_loss,
                "target": close - target_rr * risk,
                "criteria": {
                    "death_cross": True, "fast_sma": fast[i], "slow_sma": slow[i],
                    "rsi": rsi[i], "macd_histogram": macd_histogram, "volume_surge": volume_ok,
                },
            })

    return signals


def detect_near_low_reversal_signals(
    daily_candles: list[dict],
    lookback_days: int = WATCHLIST_NEAR_LOW_LOOKBACK_DAYS,
    near_low_pct: float = WATCHLIST_NEAR_LOW_PCT,
    min_history_days: int = WATCHLIST_NEAR_LOW_MIN_HISTORY_DAYS,
    volume_surge_multiplier: float = WATCHLIST_VOLUME_SURGE_MULTIPLIER,
    stoploss_buffer_pct: float = WATCHLIST_STOPLOSS_BUFFER_PCT,
    target_rr: float = WATCHLIST_TARGET_RR_RATIO,
) -> list[dict]:
    """Returns every near-low reversal (LONG-only) signal found across
    daily_candles, same shape as detect_golden_death_cross_signals above."""
    volume_averages = compute_volume_average_series(daily_candles)

    signals = []
    for i, candle in enumerate(daily_candles):
        if i < min_history_days:
            continue

        window = daily_candles[max(0, i - lookback_days + 1):i + 1]
        period_low = min(c["low"] for c in window)
        close = candle["close"]

        near_low = candle["low"] <= period_low * (1 + near_low_pct / 100)
        bullish_reversal = close > candle["open"] and close > daily_candles[i - 1]["close"]
        vol_avg = volume_averages[i]
        volume_ok = vol_avg <= 0 or candle.get("volume", 0) >= volume_surge_multiplier * vol_avg
        if not (near_low and bullish_reversal and volume_ok):
            continue

        stop_loss = candle["low"] * (1 - stoploss_buffer_pct / 100)
        risk = close - stop_loss
        if risk <= 0:
            continue

        signals.append({
            "date": candle["date"],
            "direction": "LONG",
            "entry_price": close,
            "stop_loss": stop_loss,
            "target": close + target_rr * risk,
            "criteria": {"near_period_low": True, "period_low": period_low, "volume_surge": volume_ok},
        })

    return signals
