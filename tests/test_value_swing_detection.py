import datetime

from app.services import value_swing_detection


def daily_candle(day_offset, close, high=None, low=None, open=None, volume=100):
    day = datetime.date(2026, 1, 5) + datetime.timedelta(days=day_offset)
    return {
        "date": day,
        "open": close if open is None else open,
        "high": close if high is None else high,
        "low": close if low is None else low,
        "close": close,
        "volume": volume,
    }


def _rising_trend(n, start=100, step=1):
    """n days of a steadily rising close, high=low=close - a clean rising
    SMA baseline other candles get appended to."""
    return [daily_candle(i, start + i * step) for i in range(n)]


def test_detect_signals_long_rejection_and_breakout():
    # A short, steadily rising baseline (closes 100,101,102,103) so
    # SMA(period=3) is unambiguously rising and sits below the rejection
    # candle's close (105 > sma~103.3), then a pullback candle that touches
    # down to the SMA and rejects, then a breakout candle.
    trend = _rising_trend(4, start=100, step=1)
    candles = trend + [
        daily_candle(4, close=105, high=106, low=100, open=101, volume=500),  # touches down toward SMA, rejects (green, closes above SMA), volume surge
        daily_candle(5, close=110, high=112, low=105, open=106, volume=100),  # breaks candle 4's high (106)
    ]
    signals = value_swing_detection.detect_signals(candles, sma_period=3, sma_slope_lookback=1, stoploss_buffer_pct=0, target_rr=2)
    assert len(signals) == 1
    s = signals[0]
    assert s["direction"] == "LONG"
    assert s["entry_price"] == 110
    assert s["stop_loss"] == 100  # rejection candle's own low, 0% buffer
    assert s["target"] == 110 + 2 * (110 - 100)
    assert s["criteria"] == {"trend": True, "rejection_candle": True, "volume_surge": True, "breakout": True}


def test_detect_signals_no_signal_when_trend_not_rising():
    # Flat closes - SMA never "rises" per sma_slope_lookback, so no bias ever forms.
    candles = [daily_candle(i, close=100) for i in range(6)]
    assert value_swing_detection.detect_signals(candles, sma_period=3, sma_slope_lookback=2) == []


def test_detect_signals_touch_without_rejection_close_does_not_arm():
    trend = _rising_trend(4, start=100, step=2)
    candles = trend + [
        # Touches down but closes back BELOW the SMA (not a rejection).
        daily_candle(4, close=103, high=106, low=100, open=105, volume=500),
        daily_candle(5, close=110, high=112, low=103, open=104, volume=100),
    ]
    assert value_swing_detection.detect_signals(candles, sma_period=3, sma_slope_lookback=1) == []


def test_detect_signals_no_volume_surge_does_not_arm():
    trend = _rising_trend(4, start=100, step=2)
    candles = trend + [
        daily_candle(4, close=105, high=106, low=100, open=101, volume=100),  # no surge vs its own rolling average
        daily_candle(5, close=110, high=112, low=105, open=106, volume=100),
    ]
    assert value_swing_detection.detect_signals(candles, sma_period=3, sma_slope_lookback=1) == []


def test_detect_signals_pending_abandoned_when_trend_breaks_down():
    trend = _rising_trend(4, start=100, step=2)
    candles = trend + [
        daily_candle(4, close=105, high=106, low=100, open=101, volume=500),  # rejection candle pending
        daily_candle(5, close=50, high=52, low=48, open=51, volume=100),      # trend collapses - close well below SMA
        daily_candle(6, close=110, high=112, low=105, open=106, volume=100),  # would have broken out, but bias is gone
    ]
    assert value_swing_detection.detect_signals(candles, sma_period=3, sma_slope_lookback=1) == []


def test_detect_signals_stop_tightened_by_buffer_pct():
    trend = _rising_trend(4, start=100, step=1)
    candles = trend + [
        daily_candle(4, close=105, high=106, low=100, open=101, volume=500),
        daily_candle(5, close=110, high=112, low=105, open=106, volume=100),
    ]
    signals = value_swing_detection.detect_signals(candles, sma_period=3, sma_slope_lookback=1, stoploss_buffer_pct=10)
    assert len(signals) == 1
    assert signals[0]["stop_loss"] == 100 * 0.9  # rejection low (100) tightened by 10%
