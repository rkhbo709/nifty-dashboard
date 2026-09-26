import datetime

from app.services import watchlist_detection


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


# --- detect_golden_death_cross_signals ---
# fast_period=2, slow_period=3 on closes [10,10,10,10,20,20]:
#   fast SMA: 10,10,10,10,15,20   slow SMA: 10,10,10,10,13.33,16.67
# fast crosses above slow exactly at index 4 (golden cross), never crosses
# back down within this short series - hand-verified below. RSI/MACD are
# mocked directly (same posture test_claude_strategy.py already takes on
# implied_volatility/bs_delta) rather than hand-deriving real indicator math
# for a 6-candle synthetic series - only the gate logic is under test here,
# app.services.indicators has its own dedicated tests for the real math.

def _mock_rsi_macd(monkeypatch, rsi_values, histogram_values):
    monkeypatch.setattr(watchlist_detection, "compute_rsi", lambda candles, period: rsi_values)
    monkeypatch.setattr(watchlist_detection, "compute_macd", lambda candles: {"histogram": histogram_values})


def test_detect_golden_cross_fires_when_confirmed_by_rsi_macd_and_volume(monkeypatch):
    candles = [daily_candle(i, 10) for i in range(4)] + [daily_candle(4, 20, volume=1000), daily_candle(5, 20)]
    _mock_rsi_macd(monkeypatch, rsi_values=[50] * 4 + [60, 50], histogram_values=[0] * 4 + [1, 0])

    signals = watchlist_detection.detect_golden_death_cross_signals(
        candles, fast_period=2, slow_period=3, stoploss_lookback_days=10, stoploss_buffer_pct=0, target_rr=2,
    )
    assert len(signals) == 1
    s = signals[0]
    assert s["direction"] == "LONG"
    assert s["entry_price"] == 20
    assert s["stop_loss"] == 10  # swing low across the lookback window, 0% buffer
    assert s["target"] == 20 + 2 * (20 - 10)
    assert s["criteria"]["golden_cross"] is True
    assert s["criteria"]["rsi"] == 60
    assert s["criteria"]["volume_surge"] is True


def test_detect_death_cross_fires_when_confirmed_by_rsi_macd_and_volume(monkeypatch):
    candles = [daily_candle(i, 20) for i in range(4)] + [daily_candle(4, 10, volume=1000), daily_candle(5, 10)]
    _mock_rsi_macd(monkeypatch, rsi_values=[50] * 4 + [40, 50], histogram_values=[0] * 4 + [-1, 0])

    signals = watchlist_detection.detect_golden_death_cross_signals(
        candles, fast_period=2, slow_period=3, stoploss_lookback_days=10, stoploss_buffer_pct=0, target_rr=2,
    )
    assert len(signals) == 1
    s = signals[0]
    assert s["direction"] == "SHORT"
    assert s["entry_price"] == 10
    assert s["stop_loss"] == 20  # swing high across the lookback window, 0% buffer
    assert s["target"] == 10 - 2 * (20 - 10)
    assert s["criteria"]["death_cross"] is True


def test_detect_golden_cross_blocked_when_rsi_overbought(monkeypatch):
    candles = [daily_candle(i, 10) for i in range(4)] + [daily_candle(4, 20, volume=1000), daily_candle(5, 20)]
    _mock_rsi_macd(monkeypatch, rsi_values=[50] * 4 + [85, 50], histogram_values=[0] * 4 + [1, 0])  # RSI 85 > overbought(70)

    signals = watchlist_detection.detect_golden_death_cross_signals(
        candles, fast_period=2, slow_period=3, stoploss_lookback_days=10, stoploss_buffer_pct=0, target_rr=2,
    )
    assert signals == []


def test_detect_golden_cross_blocked_when_macd_not_confirming(monkeypatch):
    candles = [daily_candle(i, 10) for i in range(4)] + [daily_candle(4, 20, volume=1000), daily_candle(5, 20)]
    _mock_rsi_macd(monkeypatch, rsi_values=[50] * 4 + [60, 50], histogram_values=[0] * 4 + [-1, 0])  # histogram negative

    signals = watchlist_detection.detect_golden_death_cross_signals(
        candles, fast_period=2, slow_period=3, stoploss_lookback_days=10, stoploss_buffer_pct=0, target_rr=2,
    )
    assert signals == []


def test_detect_golden_cross_blocked_without_volume_surge(monkeypatch):
    candles = [daily_candle(i, 10) for i in range(4)] + [daily_candle(4, 20, volume=100), daily_candle(5, 20)]  # no surge - same as every other bar
    _mock_rsi_macd(monkeypatch, rsi_values=[50] * 4 + [60, 50], histogram_values=[0] * 4 + [1, 0])

    signals = watchlist_detection.detect_golden_death_cross_signals(
        candles, fast_period=2, slow_period=3, stoploss_lookback_days=10, stoploss_buffer_pct=0, target_rr=2,
    )
    assert signals == []


def test_detect_cross_signals_none_when_flat(monkeypatch):
    candles = [daily_candle(i, 100) for i in range(6)]
    _mock_rsi_macd(monkeypatch, rsi_values=[60] * 6, histogram_values=[1] * 6)
    assert watchlist_detection.detect_golden_death_cross_signals(candles, fast_period=2, slow_period=3) == []


def test_detect_cross_signals_none_before_slow_period_warms_up(monkeypatch):
    # Only 2 real candles behind a slow_period=3 SMA - never evaluated, even
    # though compute_sma_series would happily return a partial-window
    # average for them (that's the exact spurious-cross case being guarded
    # against).
    candles = [daily_candle(0, 10), daily_candle(1, 20)]
    _mock_rsi_macd(monkeypatch, rsi_values=[60, 60], histogram_values=[1, 1])
    assert watchlist_detection.detect_golden_death_cross_signals(candles, fast_period=1, slow_period=3) == []


def test_detect_golden_cross_stop_tightened_by_buffer_pct(monkeypatch):
    candles = [daily_candle(i, 10) for i in range(4)] + [daily_candle(4, 20, volume=1000), daily_candle(5, 20)]
    _mock_rsi_macd(monkeypatch, rsi_values=[50] * 4 + [60, 50], histogram_values=[0] * 4 + [1, 0])
    signals = watchlist_detection.detect_golden_death_cross_signals(
        candles, fast_period=2, slow_period=3, stoploss_lookback_days=10, stoploss_buffer_pct=10, target_rr=2,
    )
    assert signals[0]["stop_loss"] == 10 * 0.9


# --- detect_near_low_reversal_signals ---

def test_detect_near_low_reversal_fires_on_volume_confirmed_bounce():
    candles = [
        daily_candle(0, 100, low=100),
        daily_candle(1, 100, low=100),
        daily_candle(2, 90, low=88, high=91, open=91),  # sets the period low (88)
        daily_candle(3, 92, low=89, high=93, open=89, volume=300),  # bounce: near the low, closes green above prior close, volume surge
    ]
    signals = watchlist_detection.detect_near_low_reversal_signals(
        candles, lookback_days=5, near_low_pct=5, min_history_days=3, volume_surge_multiplier=1.5,
        stoploss_buffer_pct=0, target_rr=2,
    )
    assert len(signals) == 1
    s = signals[0]
    assert s["direction"] == "LONG"
    assert s["entry_price"] == 92
    assert s["stop_loss"] == 89  # today's own low, 0% buffer
    assert s["target"] == 92 + 2 * (92 - 89)
    assert s["criteria"]["period_low"] == 88


def test_detect_near_low_reversal_none_when_not_near_the_low():
    candles = [
        daily_candle(0, 100, low=100),
        daily_candle(1, 100, low=100),
        daily_candle(2, 50, low=48, high=51, open=51),  # a much lower period low
        daily_candle(3, 92, low=89, high=93, open=89, volume=300),  # not within 5% of 48
    ]
    signals = watchlist_detection.detect_near_low_reversal_signals(
        candles, lookback_days=5, near_low_pct=5, min_history_days=3, volume_surge_multiplier=1.5,
    )
    assert signals == []


def test_detect_near_low_reversal_none_without_bullish_close():
    candles = [
        daily_candle(0, 100, low=100),
        daily_candle(1, 100, low=100),
        daily_candle(2, 90, low=88, high=91, open=91),
        daily_candle(3, 89, low=89, high=93, open=92, volume=300),  # closes red (89 < open 92)
    ]
    signals = watchlist_detection.detect_near_low_reversal_signals(
        candles, lookback_days=5, near_low_pct=5, min_history_days=3, volume_surge_multiplier=1.5,
    )
    assert signals == []


def test_detect_near_low_reversal_none_without_volume_surge():
    candles = [
        daily_candle(0, 100, low=100),
        daily_candle(1, 100, low=100),
        daily_candle(2, 90, low=88, high=91, open=91),
        daily_candle(3, 92, low=89, high=93, open=89, volume=100),  # no surge vs its own rolling average
    ]
    signals = watchlist_detection.detect_near_low_reversal_signals(
        candles, lookback_days=5, near_low_pct=5, min_history_days=3, volume_surge_multiplier=1.5,
    )
    assert signals == []


def test_detect_near_low_reversal_none_before_min_history_days():
    candles = [
        daily_candle(0, 100, low=100),
        daily_candle(1, 90, low=88, high=91, open=91),
        daily_candle(2, 92, low=89, high=93, open=89, volume=300),
    ]
    signals = watchlist_detection.detect_near_low_reversal_signals(
        candles, lookback_days=5, near_low_pct=5, min_history_days=5, volume_surge_multiplier=1.5,
    )
    assert signals == []
