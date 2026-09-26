"""Value-swing technical signal detection - pure functions, no Kite/I-O,
operating on a symbol's own daily candles (already filtered to symbols that
passed the fundamental screen, see app.services.fundamentals). LONG-only:
value investing is inherently long-side, unlike VWAP/ORB/SMC there is no
SHORT case here.

Pattern - the same rejection-candle/breakout state machine
vwap_strategy.detect_signals uses intraday, just on daily bars with a single
SMA as the trend line instead of a VWAP+SMA zone (there's no meaningful
intraday VWAP concept across a multi-day swing horizon):

1. Bias: close above a RISING SMA(sma_period) - "rising" means the SMA's own
   value now is higher than it was sma_slope_lookback trading days ago, not
   just that price sits above a flat/declining line.
2. Entry: while bias holds, a "rejection candle" is one whose LOW touches
   back down to the SMA but which CLOSES back above it, green, on
   volume_surge_multiplier times its own rolling average volume. The signal
   fires the day a later candle's close breaks that rejection candle's own
   high. A pending rejection is abandoned if the bias breaks down (close no
   longer above a rising SMA) before the breakout confirms.

stop_loss is the rejection candle's own low, tightened by
stoploss_buffer_pct (a PERCENTAGE, not points - stocks span a huge range of
price scales, unlike NIFTY's own option premium). target is entry +
target_rr times that same risk.
"""
from app.config import (
    VALUE_SWING_SMA_PERIOD,
    VALUE_SWING_SMA_SLOPE_LOOKBACK,
    VALUE_SWING_STOPLOSS_BUFFER_PCT,
    VALUE_SWING_TARGET_RR_RATIO,
    VALUE_SWING_VOLUME_SURGE_MULTIPLIER,
)
from app.services.vwap_strategy import compute_sma_series, compute_volume_average_series


def detect_signals(
    daily_candles: list[dict],
    sma_period: int = VALUE_SWING_SMA_PERIOD,
    sma_slope_lookback: int = VALUE_SWING_SMA_SLOPE_LOOKBACK,
    volume_surge_multiplier: float = VALUE_SWING_VOLUME_SURGE_MULTIPLIER,
    stoploss_buffer_pct: float = VALUE_SWING_STOPLOSS_BUFFER_PCT,
    target_rr: float = VALUE_SWING_TARGET_RR_RATIO,
) -> list[dict]:
    """Returns every LONG signal found across daily_candles, in the same
    {"date","direction","entry_price","stop_loss","target","criteria"}
    shape vwap_strategy.detect_signals/orb_strategy.detect_orb_signals use,
    so it plugs into the same signal-logging/outcome-tracking machinery."""
    smas = compute_sma_series(daily_candles, period=sma_period)
    volume_averages = compute_volume_average_series(daily_candles)

    signals = []
    pending = None  # {"breakout_level", "stop_level", "volume_ok"}

    for i, candle in enumerate(daily_candles):
        sma = smas[i]
        close = candle["close"]
        rising = i >= sma_slope_lookback and sma > smas[i - sma_slope_lookback]
        bias_ok = close > sma and rising

        if pending is not None and not bias_ok:
            pending = None  # trend broke down before the breakout confirmed

        if pending is not None:
            if close > pending["breakout_level"]:
                risk = close - pending["stop_level"]
                signals.append({
                    "date": candle["date"],
                    "direction": "LONG",
                    "entry_price": close,
                    "stop_loss": pending["stop_level"],
                    "target": close + target_rr * risk,
                    "criteria": {
                        "trend": True, "rejection_candle": True,
                        "volume_surge": pending["volume_ok"], "breakout": True,
                    },
                })
                pending = None
            continue

        if not bias_ok:
            continue

        vol_avg = volume_averages[i]
        volume_ok = vol_avg <= 0 or candle.get("volume", 0) >= volume_surge_multiplier * vol_avg
        touched = candle["low"] <= sma
        rejects = candle["close"] > sma and candle["close"] > candle["open"]
        if touched and rejects and volume_ok:
            pending = {
                "breakout_level": candle["high"],
                "stop_level": candle["low"] * (1 - stoploss_buffer_pct / 100),
                "volume_ok": volume_ok,
            }

    return signals
