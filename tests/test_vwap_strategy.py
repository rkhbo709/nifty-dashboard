import datetime

import pytest

from app.services import vwap_strategy


class FakeKiteHistorical:
    def __init__(self, candles):
        self._candles = candles
        self.calls = 0
        self.from_dts = []

    def historical_data(self, token, from_dt, to_dt, interval):
        self.calls += 1
        self.from_dts.append(from_dt)
        return self._candles


def test_fetch_today_candles_caches_per_timeframe_within_ttl(monkeypatch):
    vwap_strategy._today_candles_cache.clear()
    monkeypatch.setattr(vwap_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 1, 5, 10, 0))
    kite = FakeKiteHistorical([{"date": datetime.datetime(2026, 1, 5, 9, 30)}])
    future = {"instrument_token": 123}

    vwap_strategy.fetch_today_candles(kite, future, "5m")
    vwap_strategy.fetch_today_candles(kite, future, "5m")  # same timeframe, within TTL - no new fetch
    assert kite.calls == 1

    vwap_strategy.fetch_today_candles(kite, future, "15m")  # different timeframe - a real fetch
    assert kite.calls == 2


def test_fetch_today_candles_refetches_after_ttl_expires(monkeypatch):
    vwap_strategy._today_candles_cache.clear()
    monkeypatch.setattr(vwap_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 1, 5, 10, 0))
    kite = FakeKiteHistorical([{"date": datetime.datetime(2026, 1, 5, 9, 30)}])
    future = {"instrument_token": 123}

    vwap_strategy.fetch_today_candles(kite, future, "5m")
    vwap_strategy._today_candles_cache[(123, "5m")]["fetched_at"] -= vwap_strategy.TODAY_CANDLES_CACHE_TTL_SECONDS + 1
    vwap_strategy.fetch_today_candles(kite, future, "5m")
    assert kite.calls == 2


def test_fetch_today_candles_returns_empty_before_market_open_without_calling_kite(monkeypatch):
    # Before 09:15 IST, market_open_today_ist() is still in the future
    # relative to now_ist() - Kite's historical_data rejects that from>to
    # range outright ("from date cannot be after to date"), and every
    # strategy's tick loop runs 24/7 with no market-hours gate of its own,
    # so this fired on every tick all night (confirmed live: 17,000+ times
    # over one 25-hour stretch). Short-circuiting avoids the doomed call.
    vwap_strategy._today_candles_cache.clear()
    monkeypatch.setattr(vwap_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 1, 5, 1, 0))
    kite = FakeKiteHistorical([{"date": datetime.datetime(2026, 1, 5, 9, 30)}])
    future = {"instrument_token": 123}

    result = vwap_strategy.fetch_today_candles(kite, future, "5m")
    assert result == []
    assert kite.calls == 0


def test_fetch_today_candles_does_not_collide_across_different_instruments(monkeypatch):
    # VWAP/ORB fetch the NIFTY future while SMC fetches the NIFTY index - the
    # cache key must include the instrument, not just the timeframe, or one
    # strategy would silently serve another's candles for a shared timeframe.
    vwap_strategy._today_candles_cache.clear()
    monkeypatch.setattr(vwap_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 1, 5, 10, 0))
    kite = FakeKiteHistorical([{"date": datetime.datetime(2026, 1, 5, 9, 30)}])

    vwap_strategy.fetch_today_candles(kite, {"instrument_token": 123}, "5m")
    vwap_strategy.fetch_today_candles(kite, {"instrument_token": 456}, "5m")  # different instrument, same timeframe
    assert kite.calls == 2


def test_fetch_recent_candles_spans_lookback_days_not_just_today(monkeypatch):
    # The ADX regime gate needs Wilder's smoothing to carry across the day
    # boundary (see config.TREND_ADX_LOOKBACK_DAYS) - so unlike
    # fetch_today_candles, this must NOT anchor from_dt at today's market
    # open; it should reach back `lookback_days` calendar days instead.
    vwap_strategy._today_candles_cache.clear()
    now = datetime.datetime(2026, 1, 15, 10, 0)
    monkeypatch.setattr(vwap_strategy.ist_time, "now_ist", lambda: now)
    kite = FakeKiteHistorical([{"date": now}])
    future = {"instrument_token": 123}

    vwap_strategy.fetch_recent_candles(kite, future, "5m", lookback_days=10)
    assert kite.from_dts[0] == now - datetime.timedelta(days=10)


def test_fetch_recent_candles_does_not_collide_with_fetch_today_candles(monkeypatch):
    # Same instrument/timeframe, but the two functions answer different
    # questions (today-only vs a rolling multi-day window) - each must
    # trigger its own real fetch rather than serving the other's cache entry.
    vwap_strategy._today_candles_cache.clear()
    monkeypatch.setattr(vwap_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 1, 5, 10, 0))
    kite = FakeKiteHistorical([{"date": datetime.datetime(2026, 1, 5, 9, 30)}])
    future = {"instrument_token": 123}

    vwap_strategy.fetch_today_candles(kite, future, "5m")
    vwap_strategy.fetch_recent_candles(kite, future, "5m")
    assert kite.calls == 2

    vwap_strategy.fetch_today_candles(kite, future, "5m")  # still within TTL - no new fetch
    vwap_strategy.fetch_recent_candles(kite, future, "5m")  # still within TTL - no new fetch
    assert kite.calls == 2


def test_fetch_option_candles_today_returns_empty_before_market_open_without_calling_kite(monkeypatch):
    monkeypatch.setattr(vwap_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 1, 5, 1, 0))
    kite = FakeKiteHistorical([{"date": datetime.datetime(2026, 1, 5, 9, 30)}])

    result = vwap_strategy._fetch_option_candles_today(kite, 555, "5m")
    assert result == []
    assert kite.calls == 0


def test_fetch_recent_candles_caches_within_ttl(monkeypatch):
    vwap_strategy._today_candles_cache.clear()
    monkeypatch.setattr(vwap_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 1, 5, 10, 0))
    kite = FakeKiteHistorical([{"date": datetime.datetime(2026, 1, 5, 9, 30)}])
    future = {"instrument_token": 123}

    vwap_strategy.fetch_recent_candles(kite, future, "5m", lookback_days=10)
    vwap_strategy.fetch_recent_candles(kite, future, "5m", lookback_days=10)
    assert kite.calls == 1

    vwap_strategy.fetch_recent_candles(kite, future, "5m", lookback_days=5)  # different lookback - a real fetch
    assert kite.calls == 2


def candle(date, high, low, close, volume=1, open=None):
    # `date` is a small integer index (0, 1, 2, ...) everywhere in this file
    # rather than a meaningful timestamp - turned into a real datetime,
    # comfortably inside the default entry-time window (09:30-15:15), one
    # minute apart, purely so _in_entry_window() (which needs an actual
    # time-of-day) doesn't choke on it. Nothing in this file asserts on the
    # resulting "date" value itself.
    time = datetime.datetime(2026, 1, 5, 9, 30) + datetime.timedelta(minutes=date)
    return {"date": time, "open": close if open is None else open, "high": high, "low": low, "close": close, "volume": volume}


def test_compute_vwap_series_weighted_by_volume():
    candles = [
        candle(0, high=110, low=90, close=100, volume=10),
        candle(1, high=120, low=100, close=110, volume=20),
    ]
    vwaps = vwap_strategy.compute_vwap_series(candles)
    assert vwaps[0] == pytest.approx(100.0)
    assert vwaps[1] == pytest.approx(106.667, abs=0.01)


def test_compute_vwap_series_falls_back_to_twap_when_volume_is_zero():
    # NSE index instruments (used by the backtest) report zero volume -
    # indices aren't directly traded. Without a fallback, VWAP would become
    # identical to each candle's own close (cum_vol always 0), making every
    # candle read as "equal" to VWAP forever and no crossover ever possible.
    candles = [
        candle(0, high=110, low=90, close=100, volume=0),
        candle(1, high=120, low=100, close=110, volume=0),
    ]
    vwaps = vwap_strategy.compute_vwap_series(candles)
    # Equal-weighted running average of typical price, not just each close.
    assert vwaps[0] == pytest.approx(100.0)
    assert vwaps[1] == pytest.approx(105.0)
    assert vwaps[1] != candles[1]["close"]


def bias_candle(i, close, volume=100, day=datetime.date(2026, 1, 5)):
    # 5-minute spacing starting at market open - mirrors the live/default
    # STRATEGY_BIAS_TIMEFRAME. high=low=close throughout unless a test
    # overrides it, so VWAP/SMA reduce to a plain average of closes.
    dt = datetime.datetime.combine(day, datetime.time(9, 15)) + datetime.timedelta(minutes=5 * i)
    return {"date": dt, "open": close, "high": close, "low": close, "close": close, "volume": volume}


def entry_candle(minute, high, low, close, open=None, volume=100, day=datetime.date(2026, 1, 5)):
    # 1-minute spacing starting at market open - mirrors the live/default
    # STRATEGY_ENTRY_TIMEFRAME. `minute` is an offset from 09:15, so it lines
    # up directly against bias_candle's 5-minute-indexed dates.
    dt = datetime.datetime.combine(day, datetime.time(9, 15)) + datetime.timedelta(minutes=minute)
    return {"date": dt, "open": close if open is None else open, "high": high, "low": low, "close": close, "volume": volume}


# --- align_adx_to_candles ---

def test_align_adx_to_candles_uses_most_recent_adx_candle_at_or_before(monkeypatch):
    # Isolates the LOOKUP mechanism from real ADX math (already covered by
    # indicators.compute_adx's own tests) via a distinguishable per-index
    # series - each adx_candles[i] "reads" as value i.
    monkeypatch.setattr(vwap_strategy.indicators, "compute_adx", lambda candles, period=14: list(range(len(candles))))
    adx_candles = [bias_candle(i, 100) for i in range(5)]  # 09:15, 09:20, ..., 09:35
    target_candles = [
        entry_candle(0, high=1, low=1, close=1),   # 09:15 - exactly at adx_candles[0]
        entry_candle(7, high=1, low=1, close=1),    # 09:22 - between [1](09:20) and [2](09:25) -> [1]
        entry_candle(30, high=1, low=1, close=1),   # 09:45 - after the last (09:35) -> [4]
    ]
    assert vwap_strategy.align_adx_to_candles(adx_candles, target_candles) == [0, 1, 4]


def test_align_adx_to_candles_returns_none_before_first_adx_candle(monkeypatch):
    monkeypatch.setattr(vwap_strategy.indicators, "compute_adx", lambda candles, period=14: [5.0] * len(candles))
    adx_candles = [bias_candle(1, 100)]  # 09:20
    target_candles = [entry_candle(0, high=1, low=1, close=1)]  # 09:15, before any adx data
    assert vwap_strategy.align_adx_to_candles(adx_candles, target_candles) == [None]


def test_align_adx_to_candles_returns_all_none_when_no_adx_candles():
    target_candles = [entry_candle(0, high=1, low=1, close=1), entry_candle(5, high=1, low=1, close=1)]
    assert vwap_strategy.align_adx_to_candles([], target_candles) == [None, None]


# --- compute_sma_series / compute_bias_series ---

def test_compute_sma_series_uses_available_history():
    candles = [candle(0, 1, 1, 100), candle(1, 1, 1, 200), candle(2, 1, 1, 300)]
    smas = vwap_strategy.compute_sma_series(candles, period=2)
    assert smas[0] == 100  # only 1 candle so far
    assert smas[1] == 150  # avg(100, 200)
    assert smas[2] == 250  # avg(200, 300) - period=2 drops the first


def test_compute_bias_series_long_when_above_both_vwap_and_sma():
    candles = [bias_candle(0, 100), bias_candle(1, 120)]
    # candle 1: vwap==sma==avg(100,120)==110 (equal volume, high=low=close),
    # close 120 > both -> LONG.
    assert vwap_strategy.compute_bias_series(candles) == [None, "LONG"]


def test_compute_bias_series_short_when_below_both_vwap_and_sma():
    candles = [bias_candle(0, 100), bias_candle(1, 80)]
    assert vwap_strategy.compute_bias_series(candles) == [None, "SHORT"]


def test_compute_bias_series_none_when_vwap_and_sma_disagree():
    # SMA only ever sees closes, so it reads close(100) as sitting just above
    # candle 0's close (90) -> SMA = 95. VWAP sees the whole candle (a big
    # high/low wick), so its typical price is dragged well above the close,
    # heavily weighted by volume -> VWAP ~= 133. close (100) ends up BELOW
    # VWAP but ABOVE SMA - the two disagree, so bias must be None even
    # though close is clearly "above something".
    day = datetime.date(2026, 1, 5)
    candles = [
        {"date": datetime.datetime.combine(day, datetime.time(9, 15)), "open": 90, "high": 90, "low": 90, "close": 90, "volume": 1},
        {"date": datetime.datetime.combine(day, datetime.time(9, 20)), "open": 100, "high": 200, "low": 100, "close": 100, "volume": 1000},
    ]
    biases = vwap_strategy.compute_bias_series(candles)
    assert biases[1] is None


# --- compute_slope_series ---

def test_compute_slope_series_point_change_over_lookback():
    assert vwap_strategy.compute_slope_series([10, 12, 15, 11], lookback=1) == [None, 2, 3, -4]
    assert vwap_strategy.compute_slope_series([10, 12, 15, 11], lookback=2) == [None, None, 5, -1]


# --- compute_bias_series (require_slope) ---

def test_compute_bias_series_require_slope_nulls_bias_when_lines_are_flat(monkeypatch):
    # Price closes above both lines throughout, but neither is actually
    # rising (both flat at 90) - require_slope should null the bias out
    # even though the plain "close above both" check alone would say LONG.
    candles = [bias_candle(0, 100), bias_candle(1, 100), bias_candle(2, 100), bias_candle(3, 100)]
    monkeypatch.setattr(vwap_strategy, "compute_vwap_series", lambda candles: [90, 90, 90, 90])
    monkeypatch.setattr(vwap_strategy, "compute_sma_series", lambda candles, period=vwap_strategy.STRATEGY_SMA_PERIOD: [90, 90, 90, 90])

    biases = vwap_strategy.compute_bias_series(candles, require_slope=True, slope_lookback_candles=1, slope_min_points=1.0)
    assert biases == [None, None, None, None]


def test_compute_bias_series_require_slope_confirms_when_lines_are_rising(monkeypatch):
    candles = [bias_candle(0, 100), bias_candle(1, 100), bias_candle(2, 100), bias_candle(3, 100)]
    monkeypatch.setattr(vwap_strategy, "compute_vwap_series", lambda candles: [90, 92, 95, 99])
    monkeypatch.setattr(vwap_strategy, "compute_sma_series", lambda candles, period=vwap_strategy.STRATEGY_SMA_PERIOD: [89, 91, 94, 98])

    biases = vwap_strategy.compute_bias_series(candles, require_slope=True, slope_lookback_candles=1, slope_min_points=1.0)
    # close (100) > both lines throughout; both lines rise by >= 1pt each
    # step from index 1 onward (index 0 has no lookback yet -> None).
    assert biases == [None, "LONG", "LONG", "LONG"]


def test_compute_bias_series_require_slope_needs_both_lines_sloping(monkeypatch):
    # VWAP is rising but SMA is flat - both must confirm, not just one.
    candles = [bias_candle(0, 100), bias_candle(1, 100), bias_candle(2, 100)]
    monkeypatch.setattr(vwap_strategy, "compute_vwap_series", lambda candles: [90, 95, 99])
    monkeypatch.setattr(vwap_strategy, "compute_sma_series", lambda candles, period=vwap_strategy.STRATEGY_SMA_PERIOD: [90, 90, 90])

    biases = vwap_strategy.compute_bias_series(candles, require_slope=True, slope_lookback_candles=1, slope_min_points=1.0)
    assert biases == [None, None, None]


# --- detect_signals ---

def test_detect_signals_long_rejection_and_breakout():
    bias_candles = [bias_candle(0, 100), bias_candle(1, 120)]  # LONG bias from minute 5 onward, vwap=sma=110
    entry_candles = [
        # Three low-volume warm-up candles (not just one) so the rolling
        # average has more history behind it than the volume-surge window
        # (STRATEGY_VOLUME_SURGE_WINDOW_CANDLES=3) - otherwise the trailing
        # window would just re-sum the exact same candles the average itself
        # is drawn from, which can never clear a >1x multiplier by definition.
        entry_candle(18, high=130, low=125, close=128, volume=50),  # warm-up: clear of the zone
        entry_candle(19, high=130, low=125, close=128, volume=50),  # warm-up: clear of the zone
        entry_candle(20, high=130, low=125, close=128, volume=50),  # warm-up: clear of the zone, sets a low volume average
        entry_candle(21, high=112, low=105, close=112, open=108, volume=500),  # touches zone (low<=110), rejects (green, closes>110), volume surge
        entry_candle(22, high=118, low=112, close=115, open=113, volume=100),  # breaks rejection high (112) -> fires
    ]
    signals = vwap_strategy.detect_signals(bias_candles, entry_candles, stoploss_buffer=3, target_rr=2, max_stoploss_points=1000, volume_surge_window_candles=3)
    assert len(signals) == 1
    s = signals[0]
    assert s["direction"] == "LONG"
    assert s["entry_price"] == 115
    assert s["stop_loss"] == 105 - 3  # rejection candle's own low, minus buffer
    assert s["target"] == 115 + 2 * (115 - (105 - 3))
    assert s["criteria"] == {
        "bias": True, "rejection_candle": True, "volume_surge": True, "breakout": True,
        "entry_window": True, "near_vwap": True, "strong_trend": False,
    }


def test_detect_signals_confirm_breakout_candles_waits_for_the_break_to_hold():
    bias_candles = [bias_candle(0, 100), bias_candle(1, 120)]  # LONG bias, vwap=sma=110
    entry_candles = [
        entry_candle(18, high=130, low=125, close=128, volume=50),
        entry_candle(19, high=130, low=125, close=128, volume=50),
        entry_candle(20, high=130, low=125, close=128, volume=50),
        entry_candle(21, high=112, low=105, close=112, open=108, volume=500),  # rejection, breakout_level=112
        entry_candle(22, high=118, low=112, close=115, open=113, volume=100),  # breaks 112 - only 1st hold, doesn't fire yet
        entry_candle(23, high=120, low=114, close=117, open=115, volume=100),  # still beyond 112 - 2nd hold, fires here
    ]
    signals = vwap_strategy.detect_signals(
        bias_candles, entry_candles, stoploss_buffer=3, target_rr=2, max_stoploss_points=1000,
        volume_surge_window_candles=3, confirm_breakout_candles=2,
    )
    assert len(signals) == 1
    assert signals[0]["entry_price"] == 117  # fires on the SECOND confirming candle, not the first


def test_detect_signals_confirm_breakout_candles_resets_count_if_break_fails_to_hold():
    bias_candles = [bias_candle(0, 100), bias_candle(1, 120)]  # LONG bias, vwap=sma=110
    entry_candles = [
        entry_candle(18, high=130, low=125, close=128, volume=50),
        entry_candle(19, high=130, low=125, close=128, volume=50),
        entry_candle(20, high=130, low=125, close=128, volume=50),
        entry_candle(21, high=112, low=105, close=112, open=108, volume=500),  # rejection, breakout_level=112
        entry_candle(22, high=118, low=112, close=115, open=113, volume=100),  # breaks 112 - 1st hold
        entry_candle(23, high=113, low=108, close=110, open=112, volume=100),  # reclaims back to 110 (<=112) - resets count, no fire
        entry_candle(24, high=118, low=110, close=114, open=111, volume=100),  # breaks 112 again - 1st hold (count restarted)
        entry_candle(25, high=120, low=113, close=116, open=114, volume=100),  # still beyond 112 - 2nd hold, fires here
    ]
    signals = vwap_strategy.detect_signals(
        bias_candles, entry_candles, stoploss_buffer=3, target_rr=2, max_stoploss_points=1000,
        volume_surge_window_candles=3, confirm_breakout_candles=2,
    )
    assert len(signals) == 1
    assert signals[0]["entry_price"] == 116


def test_detect_signals_short_rejection_and_breakout():
    bias_candles = [bias_candle(0, 100), bias_candle(1, 80)]  # SHORT bias, vwap=sma=90
    entry_candles = [
        entry_candle(18, high=75, low=70, close=72, volume=50),  # warm-up, clear of the zone
        entry_candle(19, high=75, low=70, close=72, volume=50),  # warm-up, clear of the zone
        entry_candle(20, high=75, low=70, close=72, volume=50),  # warm-up, clear of the zone
        entry_candle(21, high=95, low=88, close=88, open=92, volume=500),  # touches zone (high>=90), rejects (red, closes<90), volume surge
        entry_candle(22, high=88, low=82, close=85, open=87, volume=100),  # breaks rejection low (88) -> fires
    ]
    signals = vwap_strategy.detect_signals(bias_candles, entry_candles, stoploss_buffer=3, target_rr=2, max_stoploss_points=1000, volume_surge_window_candles=3)
    assert len(signals) == 1
    s = signals[0]
    assert s["direction"] == "SHORT"
    assert s["entry_price"] == 85
    assert s["stop_loss"] == 95 + 3  # rejection candle's own high, plus buffer
    assert s["target"] == 85 - 2 * ((95 + 3) - 85)


def test_detect_signals_long_dropped_when_breakout_too_far_from_vwap():
    # Same fixture as test_detect_signals_long_rejection_and_breakout (vwap=
    # sma=110, breakout confirms at 115 - a real 5-point distance from vwap),
    # but with max_vwap_distance_points tightened below that 5-point gap -
    # the breakout is dropped instead of firing. Also implicitly confirms
    # the strong-trend exception does NOT rescue this: only 2 bias candles
    # means ADX reads 0 (nowhere near strong_trend_adx), so there's no real
    # trend to justify letting it through.
    bias_candles = [bias_candle(0, 100), bias_candle(1, 120)]
    entry_candles = [
        entry_candle(18, high=130, low=125, close=128, volume=50),
        entry_candle(19, high=130, low=125, close=128, volume=50),
        entry_candle(20, high=130, low=125, close=128, volume=50),
        entry_candle(21, high=112, low=105, close=112, open=108, volume=500),
        entry_candle(22, high=118, low=112, close=115, open=113, volume=100),
    ]
    signals = vwap_strategy.detect_signals(
        bias_candles, entry_candles, stoploss_buffer=3, target_rr=2, max_stoploss_points=1000,
        max_vwap_distance_points=3,
    )
    assert signals == []


def test_detect_signals_long_fires_when_within_max_vwap_distance():
    # Same fixture, but with the default max_vwap_distance_points (25) -
    # comfortably covers the real 5-point gap, so the signal fires (this is
    # the same case test_detect_signals_long_rejection_and_breakout already
    # covers - restated here to sit next to the dropped case above).
    bias_candles = [bias_candle(0, 100), bias_candle(1, 120)]
    entry_candles = [
        entry_candle(18, high=130, low=125, close=128, volume=50),
        entry_candle(19, high=130, low=125, close=128, volume=50),
        entry_candle(20, high=130, low=125, close=128, volume=50),
        entry_candle(21, high=112, low=105, close=112, open=108, volume=500),
        entry_candle(22, high=118, low=112, close=115, open=113, volume=100),
    ]
    signals = vwap_strategy.detect_signals(bias_candles, entry_candles, stoploss_buffer=3, target_rr=2, max_stoploss_points=1000, volume_surge_window_candles=3)
    assert len(signals) == 1
    assert signals[0]["criteria"]["near_vwap"] is True


def test_detect_signals_short_dropped_when_breakout_too_far_from_vwap():
    # Same fixture as test_detect_signals_short_rejection_and_breakout (vwap=
    # sma=90, breakout confirms at 85 - a real 5-point distance from vwap),
    # with max_vwap_distance_points tightened below that gap.
    bias_candles = [bias_candle(0, 100), bias_candle(1, 80)]
    entry_candles = [
        entry_candle(18, high=75, low=70, close=72, volume=50),
        entry_candle(19, high=75, low=70, close=72, volume=50),
        entry_candle(20, high=75, low=70, close=72, volume=50),
        entry_candle(21, high=95, low=88, close=88, open=92, volume=500),
        entry_candle(22, high=88, low=82, close=85, open=87, volume=100),
    ]
    signals = vwap_strategy.detect_signals(
        bias_candles, entry_candles, stoploss_buffer=3, target_rr=2, max_stoploss_points=1000,
        max_vwap_distance_points=3,
    )
    assert signals == []


def test_detect_signals_long_fires_far_from_vwap_when_strong_trend():
    # A long, clean, noise-free uptrend (40 bias candles, each 50 points
    # higher than the last, no wicks) - real Wilder ADX needs ~28 candles to
    # seed at all, and a trend this clean reads as ADX=100 well before
    # candle 39. By then vwap (~24975) sits ~625+ points behind sma/price
    # (~25475+), far past the default max_vwap_distance_points (25) - this
    # confirms the strong-trend exception (config.STRATEGY_STRONG_TREND_ADX)
    # lets the breakout through anyway rather than dropping it.
    bias_candles = [bias_candle(i, 24000 + i * 50) for i in range(40)]
    entry_candles = [
        entry_candle(196, high=26000, low=25990, close=25995, volume=50),  # warm-up, clear of the zone
        entry_candle(198, high=26000, low=25990, close=25995, volume=50),  # warm-up, clear of the zone
        entry_candle(200, high=26000, low=25990, close=25995, volume=50),  # warm-up, clear of the zone
        entry_candle(205, high=25490, low=25470, close=25480, open=25472, volume=500),  # touches zone (sma~25475), rejects, volume surge
        entry_candle(210, high=25600, low=25485, close=25600, open=25490, volume=100),  # breaks rejection high -> fires, ~625pts from vwap
    ]
    signals = vwap_strategy.detect_signals(bias_candles, entry_candles, stoploss_buffer=3, target_rr=2, max_stoploss_points=1000, volume_surge_window_candles=3)
    assert len(signals) == 1
    s = signals[0]
    assert s["direction"] == "LONG"
    assert s["criteria"]["near_vwap"] is False
    assert s["criteria"]["strong_trend"] is True


def test_detect_signals_no_signal_without_a_bias():
    # VWAP/SMA disagree (see test_compute_bias_series_none_when_vwap_and_sma_disagree
    # for the exact construction) - no bias ever forms, so even a
    # rejection-shaped entry candle can't fire anything.
    day = datetime.date(2026, 1, 5)
    bias_candles = [
        {"date": datetime.datetime.combine(day, datetime.time(9, 15)), "open": 90, "high": 90, "low": 90, "close": 90, "volume": 1},
        {"date": datetime.datetime.combine(day, datetime.time(9, 20)), "open": 100, "high": 200, "low": 100, "close": 100, "volume": 1000},
    ]
    entry_candles = [
        entry_candle(20, high=130, low=125, close=128, volume=50),
        entry_candle(21, high=112, low=105, close=112, open=108, volume=500),
        entry_candle(22, high=118, low=112, close=115, open=113, volume=100),
    ]
    assert vwap_strategy.detect_signals(bias_candles, entry_candles) == []


def test_detect_signals_touch_without_rejection_close_does_not_arm():
    bias_candles = [bias_candle(0, 100), bias_candle(1, 120)]  # LONG bias, zone at 110
    entry_candles = [
        entry_candle(20, high=130, low=125, close=128, volume=50),
        # Touches the zone (low 105) but CLOSES back inside/below it (109, red) - not a rejection.
        entry_candle(21, high=112, low=105, close=109, open=111, volume=500),
        entry_candle(22, high=118, low=112, close=115, open=113, volume=100),
    ]
    assert vwap_strategy.detect_signals(bias_candles, entry_candles) == []


def test_detect_signals_no_volume_surge_does_not_arm():
    bias_candles = [bias_candle(0, 100), bias_candle(1, 120)]
    entry_candles = [
        entry_candle(20, high=130, low=125, close=128, volume=500),  # high warm-up volume sets a high average
        # Otherwise a valid rejection candle, but even summed with its trailing window its volume doesn't clear the average.
        entry_candle(21, high=112, low=105, close=112, open=108, volume=100),
        entry_candle(22, high=118, low=112, close=115, open=113, volume=100),
    ]
    assert vwap_strategy.detect_signals(bias_candles, entry_candles) == []


def test_detect_signals_windowed_volume_rescues_setup_single_candle_would_block():
    # The rejection candle's OWN volume (100) alone never clears 1.2x the
    # rolling average (275) - the exact real-world case this window was
    # built for (2026-07-16 10:41: a correctly-shaped rejection candle with
    # a single quiet minute of volume). But summed with the two candles
    # right before it (volume_surge_window_candles=3), the trailing window
    # (100+800+100=1000) clears 1.2x the average x3 candles (990) - so the
    # setup arms where the old single-candle check would have dropped it.
    bias_candles = [bias_candle(0, 100), bias_candle(1, 120)]  # LONG bias, zone at 110
    entry_candles = [
        entry_candle(20, high=130, low=125, close=128, volume=100),  # warm-up, clear of zone
        entry_candle(21, high=131, low=126, close=129, volume=100),  # warm-up, clear of zone
        entry_candle(22, high=132, low=127, close=130, volume=800),  # volume surge just before the rejection candle, clear of zone
        entry_candle(23, high=113, low=105, close=112, open=108, volume=100),  # touches zone, rejects, but low volume alone
        entry_candle(24, high=120, low=110, close=118, volume=50),  # breaks rejection high (113) -> fires
    ]
    signals = vwap_strategy.detect_signals(bias_candles, entry_candles, volume_surge_window_candles=3)
    assert len(signals) == 1
    assert signals[0]["direction"] == "LONG"


def test_detect_signals_windowed_volume_still_requires_a_real_surge():
    # Flat, uniformly modest volume throughout (no surge anywhere, in any
    # single candle or window) must still fail to arm - the window widens
    # what counts as "enough volume" but doesn't remove the filter entirely.
    bias_candles = [bias_candle(0, 100), bias_candle(1, 120)]
    entry_candles = [
        entry_candle(20, high=130, low=125, close=128, volume=100),
        entry_candle(21, high=131, low=126, close=129, volume=100),
        entry_candle(22, high=112, low=105, close=112, open=108, volume=100),  # rejection candle, but no surge anywhere nearby
        entry_candle(23, high=118, low=112, close=115, open=113, volume=100),
    ]
    assert vwap_strategy.detect_signals(bias_candles, entry_candles) == []


def test_detect_signals_pending_rejection_abandoned_when_bias_flips():
    # Bias goes LONG then flips to SHORT before the breakout candle - the
    # pending LONG rejection must be dropped, not fired.
    bias_candles = [bias_candle(0, 100), bias_candle(1, 120), bias_candle(2, 80)]  # LONG then SHORT (minute 10)
    entry_candles = [
        entry_candle(6, high=130, low=125, close=128, volume=50),  # still LONG bias (before minute 10)
        entry_candle(7, high=112, low=105, close=112, open=108, volume=500),  # LONG rejection candle pending
        entry_candle(11, high=118, low=112, close=115, open=113, volume=100),  # after minute 10 - bias now SHORT, breakout ignored
    ]
    assert vwap_strategy.detect_signals(bias_candles, entry_candles) == []


def test_detect_signals_breakout_outside_entry_window_does_not_fire():
    bias_candles = [bias_candle(0, 100), bias_candle(1, 120)]
    entry_candles = [
        entry_candle(20, high=130, low=125, close=128, volume=50),
        entry_candle(21, high=112, low=105, close=112, open=108, volume=500),
        entry_candle(22, high=118, low=112, close=115, open=113, volume=100),
    ]
    # Window ends before the breakout candle's own time (09:15+22min=09:37).
    assert vwap_strategy.detect_signals(bias_candles, entry_candles, entry_window_end="09:36") == []


def test_detect_signals_stop_tightened_to_cap():
    bias_candles = [bias_candle(0, 100), bias_candle(1, 120)]
    entry_candles = [
        entry_candle(18, high=130, low=125, close=128, volume=50),
        entry_candle(19, high=130, low=125, close=128, volume=50),
        entry_candle(20, high=130, low=125, close=128, volume=50),
        entry_candle(21, high=112, low=50, close=112, open=108, volume=500),  # a very wide rejection low
        entry_candle(22, high=118, low=112, close=115, open=113, volume=100),
    ]
    signals = vwap_strategy.detect_signals(bias_candles, entry_candles, stoploss_buffer=3, max_stoploss_points=15, volume_surge_window_candles=3)
    assert len(signals) == 1
    assert signals[0]["stop_loss"] == 115 - 15  # tightened to the cap, not rejection low (50) - buffer


# --- compute_signal_funnel ---

def test_compute_signal_funnel_counts_a_confirmed_entry():
    # Same fixture as test_detect_signals_long_rejection_and_breakout - one
    # clean touch/reject/volume-surge/breakout, all the way through.
    bias_candles = [bias_candle(0, 100), bias_candle(1, 120)]
    entry_candles = [
        entry_candle(18, high=130, low=125, close=128, volume=50),
        entry_candle(19, high=130, low=125, close=128, volume=50),
        entry_candle(20, high=130, low=125, close=128, volume=50),
        entry_candle(21, high=112, low=105, close=112, open=108, volume=500),
        entry_candle(22, high=118, low=112, close=115, open=113, volume=100),
    ]
    counts = vwap_strategy.compute_signal_funnel(bias_candles, entry_candles, volume_surge_window_candles=3)
    assert counts == {
        "touches": 1, "rejects": 1, "volume_fails": 0, "pending_formed": 1,
        "dropped_bias_flip": 0, "dropped_distance": 0, "confirmed": 1,
    }


def test_compute_signal_funnel_counts_a_touch_without_reject():
    # Same fixture as test_detect_signals_touch_without_rejection_close_does_not_arm.
    bias_candles = [bias_candle(0, 100), bias_candle(1, 120)]
    entry_candles = [
        entry_candle(20, high=130, low=125, close=128, volume=50),
        entry_candle(21, high=112, low=105, close=109, open=111, volume=500),
        entry_candle(22, high=118, low=112, close=115, open=113, volume=100),
    ]
    counts = vwap_strategy.compute_signal_funnel(bias_candles, entry_candles)
    assert counts["touches"] == 1
    assert counts["rejects"] == 0
    assert counts["confirmed"] == 0


def test_compute_signal_funnel_counts_a_volume_fail():
    # Same fixture as test_detect_signals_no_volume_surge_does_not_arm.
    bias_candles = [bias_candle(0, 100), bias_candle(1, 120)]
    entry_candles = [
        entry_candle(20, high=130, low=125, close=128, volume=500),
        entry_candle(21, high=112, low=105, close=112, open=108, volume=100),
        entry_candle(22, high=118, low=112, close=115, open=113, volume=100),
    ]
    counts = vwap_strategy.compute_signal_funnel(bias_candles, entry_candles)
    assert counts["touches"] == 1
    assert counts["rejects"] == 1
    assert counts["volume_fails"] == 1
    assert counts["pending_formed"] == 0
    assert counts["confirmed"] == 0


def test_compute_signal_funnel_counts_dropped_for_bias_flip():
    # LONG bias (zone 110) through minute 9, flips to SHORT at minute 10 (see
    # test_detect_signals_pending_rejection_abandoned_when_bias_flips for the
    # same idea) - unlike that test, this one needs the rejection candle to
    # actually ARM (verified via pending_formed below), so it keeps the same
    # 3-warm-up-candle volume shape test_compute_signal_funnel_counts_a_confirmed_entry
    # uses, just timed to land before the minute-10 flip.
    # bias_candle(1) (LONG) takes effect at minute 5, bias_candle(2) (SHORT)
    # at minute 10 - warm-ups/rejection must land in [5, 10) for LONG to
    # actually be the active bias yet (before minute 5, bias is still None
    # from bias_candle(0)).
    bias_candles = [bias_candle(0, 100), bias_candle(1, 120), bias_candle(2, 80)]
    entry_candles = [
        entry_candle(6, high=130, low=125, close=128, volume=50),
        entry_candle(7, high=130, low=125, close=128, volume=50),
        entry_candle(8, high=130, low=125, close=128, volume=50),
        entry_candle(9, high=112, low=105, close=112, open=108, volume=500),  # touches/rejects/arms while still LONG
        entry_candle(11, high=118, low=112, close=115, open=113, volume=100),  # bias now SHORT - breakout ignored
    ]
    counts = vwap_strategy.compute_signal_funnel(bias_candles, entry_candles, volume_surge_window_candles=3)
    assert counts["pending_formed"] == 1
    assert counts["dropped_bias_flip"] == 1
    assert counts["confirmed"] == 0


def test_compute_signal_funnel_counts_dropped_for_distance():
    # Same fixture as test_detect_signals_long_dropped_when_breakout_too_far_from_vwap.
    bias_candles = [bias_candle(0, 100), bias_candle(1, 120)]
    entry_candles = [
        entry_candle(18, high=130, low=125, close=128, volume=50),
        entry_candle(19, high=130, low=125, close=128, volume=50),
        entry_candle(20, high=130, low=125, close=128, volume=50),
        entry_candle(21, high=112, low=105, close=112, open=108, volume=500),
        entry_candle(22, high=118, low=112, close=115, open=113, volume=100),
    ]
    counts = vwap_strategy.compute_signal_funnel(
        bias_candles, entry_candles, max_vwap_distance_points=3, volume_surge_window_candles=3,
    )
    assert counts["pending_formed"] == 1
    assert counts["dropped_distance"] == 1
    assert counts["confirmed"] == 0


def test_compute_signal_funnel_all_zero_without_a_bias():
    day = datetime.date(2026, 1, 5)
    bias_candles = [
        {"date": datetime.datetime.combine(day, datetime.time(9, 15)), "open": 90, "high": 90, "low": 90, "close": 90, "volume": 1},
        {"date": datetime.datetime.combine(day, datetime.time(9, 20)), "open": 100, "high": 200, "low": 100, "close": 100, "volume": 1000},
    ]
    entry_candles = [
        entry_candle(20, high=130, low=125, close=128, volume=50),
        entry_candle(21, high=112, low=105, close=112, open=108, volume=500),
    ]
    counts = vwap_strategy.compute_signal_funnel(bias_candles, entry_candles)
    assert all(v == 0 for v in counts.values())


# --- _apply_max_stoploss ---

def test_apply_max_stoploss_tightens_a_wide_long_stop():
    stop_loss, risk = vwap_strategy._apply_max_stoploss("LONG", entry_price=150, stop_loss=130, max_stoploss_points=10)
    assert stop_loss == 140
    assert risk == 10


def test_apply_max_stoploss_tightens_a_wide_short_stop():
    stop_loss, risk = vwap_strategy._apply_max_stoploss("SHORT", entry_price=150, stop_loss=170, max_stoploss_points=10)
    assert stop_loss == 160
    assert risk == 10


def test_apply_max_stoploss_leaves_an_already_narrow_stop_alone():
    stop_loss, risk = vwap_strategy._apply_max_stoploss("LONG", entry_price=150, stop_loss=145, max_stoploss_points=10)
    assert stop_loss == 145
    assert risk == 5


# --- compute_premium_stop_loss ---

def test_compute_premium_stop_loss_uses_buffered_swing_low_when_within_cap():
    stop = vwap_strategy.compute_premium_stop_loss(entry_premium=120, swing_low=112, max_stoploss_points=15, swing_buffer_points=2.5)
    assert stop == 109.5  # 2.5pts below the swing low (112) - still within the 15-point cap


def test_compute_premium_stop_loss_tightens_to_cap_when_swing_low_too_far():
    stop = vwap_strategy.compute_premium_stop_loss(entry_premium=120, swing_low=90, max_stoploss_points=15, swing_buffer_points=2.5)
    assert stop == 105  # buffered swing low (87.5) is >15 points away - tightened to the 15-point cap


def test_compute_premium_stop_loss_falls_back_to_cap_without_swing_data():
    stop = vwap_strategy.compute_premium_stop_loss(entry_premium=120, swing_low=None, max_stoploss_points=15, swing_buffer_points=2.5)
    assert stop == 105  # no swing-low data at all (e.g. first candle of the day) - buffer never applies


def test_compute_premium_stop_loss_buffer_defaults_to_config_value():
    # No swing_buffer_points passed - uses config.STRATEGY_PREMIUM_SWING_BUFFER_POINTS (2.5 by default).
    stop = vwap_strategy.compute_premium_stop_loss(entry_premium=120, swing_low=112, max_stoploss_points=15)
    assert stop == 109.5


def test_compute_premium_stop_loss_zero_buffer_sits_exactly_at_swing_low():
    stop = vwap_strategy.compute_premium_stop_loss(entry_premium=120, swing_low=112, max_stoploss_points=15, swing_buffer_points=0)
    assert stop == 112


# --- compute_premium_spike_ratio ---

def test_compute_premium_spike_ratio_detects_a_spike_above_trailing_average():
    # 4 candles closing ~50, then the entry-moment candle itself closes at
    # 75 - the trailing average is computed over everything EXCEPT that
    # final candle (which may already reflect the entry fill).
    candles = [
        entry_candle(0, high=50, low=48, close=50),
        entry_candle(1, high=51, low=49, close=50),
        entry_candle(2, high=50, low=48, close=50),
        entry_candle(3, high=51, low=49, close=50),
        entry_candle(4, high=75, low=55, close=75),  # entry-moment candle
    ]
    ratio = vwap_strategy.compute_premium_spike_ratio(candles, entry_premium=75, window_minutes=10)
    assert ratio == pytest.approx(1.5)  # 75 / 50


def test_compute_premium_spike_ratio_only_looks_back_window_minutes():
    candles = [
        entry_candle(0, high=100, low=100, close=100),  # outside a 3-minute window before minute 8
        entry_candle(5, high=40, low=40, close=40),
        entry_candle(6, high=40, low=40, close=40),
        entry_candle(7, high=40, low=40, close=40),
        entry_candle(8, high=60, low=60, close=60),  # entry-moment candle
    ]
    ratio = vwap_strategy.compute_premium_spike_ratio(candles, entry_premium=60, window_minutes=3)
    assert ratio == pytest.approx(1.5)  # 60 / 40 - the stale 100-close candle correctly excluded


def test_compute_premium_spike_ratio_none_with_fewer_than_two_candles():
    assert vwap_strategy.compute_premium_spike_ratio([], entry_premium=1) is None
    assert vwap_strategy.compute_premium_spike_ratio([entry_candle(0, high=1, low=1, close=1)], entry_premium=1) is None


def test_compute_premium_spike_ratio_none_when_no_candles_fall_inside_the_window():
    candles = [
        entry_candle(0, high=100, low=100, close=100),
        entry_candle(20, high=60, low=60, close=60),  # entry-moment candle, 20 minutes later
    ]
    ratio = vwap_strategy.compute_premium_spike_ratio(candles, entry_premium=60, window_minutes=5)
    assert ratio is None  # the only pre-entry candle is well outside the 5-minute window


def test_compute_volume_average_series_uses_available_history():
    candles = [candle(0, 1, 1, 1, volume=10), candle(1, 1, 1, 1, volume=20), candle(2, 1, 1, 1, volume=30)]
    averages = vwap_strategy.compute_volume_average_series(candles, window=2)
    assert averages[0] == 10  # only 1 candle so far - averages over just that one
    assert averages[1] == 15  # avg(10, 20)
    assert averages[2] == 25  # avg(20, 30) - window=2 drops the first


def test_compute_volume_average_series_shorter_window_tracks_a_declining_regime_faster():
    # NIFTY's real intraday volume genuinely declines through the morning
    # (confirmed directly against 2026-07-17 data: 09:15-09:30 averaged
    # ~33k/candle, 10:00-10:15 only ~9k/candle, while the rolling 20-candle
    # baseline at 10:00 was still ~17k - lagging ~2x above the actual
    # current level). 20 candles at a high volume followed by 20 at a much
    # lower one, checked 11 candles into the low regime: a window=20 average
    # still drags in 9 of the old high-volume candles, materially inflating
    # it above the new regime; window=5 has already fully rolled past them.
    candles = (
        [candle(i, 1, 1, 100, volume=50000) for i in range(20)]
        + [candle(20 + i, 1, 1, 100, volume=10000) for i in range(20)]
    )
    avg20 = vwap_strategy.compute_volume_average_series(candles, window=20)
    avg5 = vwap_strategy.compute_volume_average_series(candles, window=5)
    assert avg5[30] == pytest.approx(10000)  # fully into the new regime already
    assert avg20[30] == pytest.approx(28000)  # still diluted by 9 stale high-volume candles
    assert avg20[30] > avg5[30]


SELECTED_OPTION = {
    "tradingsymbol": "NIFTY26710CE24200", "strike": 24200, "lot_size": 25, "delta": 0.35, "ltp": 120.0,
    "expiry": "2026-07-10", "expiry_type": "weekly", "instrument_token": 999001,
}


def test_enter_position_buys_selected_option_and_stores_position(monkeypatch):
    submitted_orders = []
    stored_positions = []
    logged = []

    monkeypatch.setattr(vwap_strategy.options_selector, "select_strike_by_delta", lambda kite, direction, **kwargs: SELECTED_OPTION)
    monkeypatch.setattr(vwap_strategy.order_service, "preview", lambda order: submitted_orders.append(order) or {"confirmation_token": "tok"})
    monkeypatch.setattr(vwap_strategy.order_service, "place", lambda token, confirm: {"order_id": "ORD1", "status": "placed"})
    monkeypatch.setattr(vwap_strategy, "wait_for_entry_fill", lambda kite, order_id: True)
    monkeypatch.setattr(vwap_strategy.state_store, "add_strategy_position", lambda p: stored_positions.append(p) or "pos1")
    monkeypatch.setattr(vwap_strategy.state_store, "increment_trades_today", lambda: 1)
    monkeypatch.setattr(vwap_strategy.state_store, "log_strategy_signal", lambda e: logged.append(e))
    # No swing-low data available -> falls back to the STRATEGY_MAX_STOPLOSS_PCT cap.
    monkeypatch.setattr(vwap_strategy, "_fetch_option_candles_today", lambda kite, instrument_token, timeframe: [])

    signal = {
        "date": "2026-07-01 09:30:00", "direction": "LONG",
        "entry_price": 24150, "stop_loss": 24100, "target": 24250,
    }
    vwap_strategy._enter_position(signal, kite=object(), timeframe="5m")

    assert len(submitted_orders) == 1
    assert submitted_orders[0]["tradingsymbol"] == "NIFTY26710CE24200"
    assert submitted_orders[0]["transaction_type"] == "BUY"
    assert submitted_orders[0]["quantity"] == 25  # 1 lot (STRATEGY_LOTS_PER_TRADE) * lot_size 25

    assert len(stored_positions) == 1
    pos = stored_positions[0]
    assert pos["option_tradingsymbol"] == "NIFTY26710CE24200"
    assert pos["stop_loss"] == 96.0  # entry premium (120) * (1 - STRATEGY_MAX_STOPLOSS_PCT 0.20), no swing-low data
    assert pos["target"] == 156.0  # 120 + 1.5 * 24 (STRATEGY_TARGET_RR_RATIO * risk)
    assert pos["direction"] == "LONG"
    assert pos["entry_delta"] == 0.35
    assert pos["entry_price"] == 120.0  # the option's own entry premium
    assert pos["entry_underlying_price"] == 24150  # underlying reference/audit only now

    assert logged[-1]["event"] == "entry"


def test_enter_position_uses_confirmed_swing_low_when_within_cap(monkeypatch):
    submitted_orders = []
    stored_positions = []
    logged = []

    monkeypatch.setattr(vwap_strategy.options_selector, "select_strike_by_delta", lambda kite, direction, **kwargs: SELECTED_OPTION)
    monkeypatch.setattr(vwap_strategy.order_service, "preview", lambda order: submitted_orders.append(order) or {"confirmation_token": "tok"})
    monkeypatch.setattr(vwap_strategy.order_service, "place", lambda token, confirm: {"order_id": "ORD1", "status": "placed"})
    monkeypatch.setattr(vwap_strategy, "wait_for_entry_fill", lambda kite, order_id: True)
    monkeypatch.setattr(vwap_strategy.state_store, "add_strategy_position", lambda p: stored_positions.append(p) or "pos1")
    monkeypatch.setattr(vwap_strategy.state_store, "increment_trades_today", lambda: 1)
    monkeypatch.setattr(vwap_strategy.state_store, "log_strategy_signal", lambda e: logged.append(e))
    # Entry premium is 120 (SELECTED_OPTION's ltp) - a confirmed swing low of
    # 110 sits within the STRATEGY_MAX_STOPLOSS_PCT (0.20) cap of entry
    # (120 * 0.8 = 96), so the swing low itself governs the stop, not the cap.
    option_candles = [candle(0, 130, 120, 125), candle(1, 130, 110, 115), candle(2, 130, 118, 122)]
    monkeypatch.setattr(vwap_strategy, "_fetch_option_candles_today", lambda kite, instrument_token, timeframe: option_candles)

    signal = {
        "date": "2026-07-01 09:30:00", "direction": "LONG",
        "entry_price": 24150, "stop_loss": 24100, "target": 24250,
    }
    vwap_strategy._enter_position(signal, kite=object(), timeframe="5m")

    pos = stored_positions[0]
    assert pos["stop_loss"] == 107.5  # 2.5pts below the confirmed swing low (110), not the 96.0 cap
    assert pos["target"] == 138.75  # 120 + 1.5 * (120 - 107.5)


def test_enter_position_skips_when_no_strike_in_delta_band(monkeypatch):
    logged = []

    def fail_if_called(*args, **kwargs):
        raise AssertionError("should not place an order when no strike matches the delta band")

    monkeypatch.setattr(vwap_strategy.options_selector, "select_strike_by_delta", lambda kite, direction, **kwargs: None)
    monkeypatch.setattr(vwap_strategy.order_service, "preview", fail_if_called)
    monkeypatch.setattr(vwap_strategy.state_store, "add_strategy_position", fail_if_called)
    monkeypatch.setattr(vwap_strategy.state_store, "log_strategy_signal", lambda e: logged.append(e))

    signal = {"date": "2026-07-01 09:30:00", "direction": "LONG", "entry_price": 100, "stop_loss": 90}
    vwap_strategy._enter_position(signal, kite=object(), timeframe="5m")

    assert logged[-1]["event"] == "entry_skipped"


def test_enter_position_logs_the_real_error_when_kite_rejects_the_order(monkeypatch):
    # A real broker-side rejection (margin shortfall, a risk check, or - as
    # actually seen live - "market orders without market protection are not
    # allowed") must be caught (not left to abort the tick) AND its actual
    # text surfaced on the entry_failed event, not just a bare null
    # order_result - otherwise a failing signal is invisible from the
    # dashboard (see _submit_order's docstring).
    logged = []

    monkeypatch.setattr(vwap_strategy.options_selector, "select_strike_by_delta", lambda kite, direction, **kwargs: SELECTED_OPTION)
    monkeypatch.setattr(vwap_strategy.order_service, "preview", lambda order: (_ for _ in ()).throw(vwap_strategy.KiteException("market protection required")))
    monkeypatch.setattr(vwap_strategy.state_store, "log_strategy_signal", lambda e: logged.append(e))
    monkeypatch.setattr(vwap_strategy, "_fetch_option_candles_today", lambda kite, instrument_token, timeframe: [])

    signal = {
        "date": "2026-07-01 09:30:00", "direction": "LONG",
        "entry_price": 24150, "stop_loss": 24100, "target": 24250,
    }
    vwap_strategy._enter_position(signal, kite=object(), timeframe="5m")

    assert logged[-1]["event"] == "entry_failed"
    assert logged[-1]["order_result"] is None
    assert "market protection required" in logged[-1]["detail"]


def test_enter_position_does_not_store_a_position_when_order_never_fills(monkeypatch):
    # Real 2026-07-22 incident (in the sibling smc_strategy, same code
    # shape): Kite ACCEPTING an order only means it was placed, never that
    # it executed - an order can still get cancelled/rejected downstream
    # (e.g. a margin shortfall). Must never record a position for that, and
    # must clean up the stale order rather than leave it sitting live.
    logged = []
    cancelled = []
    stored_positions = []

    monkeypatch.setattr(vwap_strategy.options_selector, "select_strike_by_delta", lambda kite, direction, **kwargs: SELECTED_OPTION)
    monkeypatch.setattr(vwap_strategy.order_service, "preview", lambda order: {"confirmation_token": "tok"})
    monkeypatch.setattr(vwap_strategy.order_service, "place", lambda token, confirm: {"order_id": "ORD1", "status": "placed"})
    monkeypatch.setattr(vwap_strategy, "wait_for_entry_fill", lambda kite, order_id: False)
    monkeypatch.setattr(vwap_strategy, "cancel_order_safe", lambda kite, order_id: cancelled.append(order_id))
    monkeypatch.setattr(vwap_strategy.state_store, "add_strategy_position", lambda p: stored_positions.append(p) or "pos1")
    monkeypatch.setattr(vwap_strategy.state_store, "log_strategy_signal", lambda e: logged.append(e))
    monkeypatch.setattr(vwap_strategy, "_fetch_option_candles_today", lambda kite, instrument_token, timeframe: [])

    signal = {
        "date": "2026-07-01 09:30:00", "direction": "LONG",
        "entry_price": 24150, "stop_loss": 24100, "target": 24250,
    }
    vwap_strategy._enter_position(signal, kite=object(), timeframe="5m")

    assert stored_positions == []
    assert cancelled == ["ORD1"]
    assert logged[-1]["event"] == "entry_not_filled"


# --- compute_dynamic_lots ---

class _FakeKiteMargins:
    def __init__(self, live_balance):
        self.live_balance = live_balance

    def margins(self, segment):
        return {"available": {"live_balance": self.live_balance}}


def test_compute_dynamic_lots_sizes_to_the_risk_budget():
    # Rs.1,00,000 margin x 2% risk = Rs.2,000 risk budget. Risk/share = 5pts,
    # lot_size 65 -> risk/lot = Rs.325. 2000 / 325 = 6.15 -> 6 lots.
    lots = vwap_strategy.compute_dynamic_lots(
        _FakeKiteMargins(100_000), risk_per_share=5.0, lot_size=65, risk_pct=0.02,
    )
    assert lots == 6


def test_compute_dynamic_lots_returns_zero_when_margin_cant_cover_one_lot():
    # Rs.10,000 margin x 2% = Rs.200 risk budget, but risk/lot is Rs.325 -
    # can't afford even 1 lot at this risk budget.
    lots = vwap_strategy.compute_dynamic_lots(
        _FakeKiteMargins(10_000), risk_per_share=5.0, lot_size=65, risk_pct=0.02,
    )
    assert lots == 0


def test_compute_dynamic_lots_returns_none_when_margins_fetch_fails():
    class _BrokenKite:
        def margins(self, segment):
            raise Exception("boom")

    assert vwap_strategy.compute_dynamic_lots(_BrokenKite(), risk_per_share=5.0, lot_size=65) is None


def test_compute_dynamic_lots_returns_none_when_available_margin_is_zero():
    assert vwap_strategy.compute_dynamic_lots(_FakeKiteMargins(0), risk_per_share=5.0, lot_size=65) is None


def test_enter_position_clamps_lots_to_max_futures_lots_per_trade(monkeypatch):
    # Real 2026-07-28 incident: an unusually tight swing-based stop made
    # compute_dynamic_lots return more lots (e.g. 7) than order_service's
    # hard MAX_FUTURES_LOTS_PER_TRADE cap allows - the order was rejected
    # outright and the whole signal lost. Must clamp instead of losing it.
    submitted_orders = []
    stored_positions = []
    logged = []

    monkeypatch.setattr(vwap_strategy.options_selector, "select_strike_by_delta", lambda kite, direction, **kwargs: SELECTED_OPTION)
    monkeypatch.setattr(vwap_strategy.order_service, "preview", lambda order: submitted_orders.append(order) or {"confirmation_token": "tok"})
    monkeypatch.setattr(vwap_strategy.order_service, "place", lambda token, confirm: {"order_id": "ORD1", "status": "placed"})
    monkeypatch.setattr(vwap_strategy, "wait_for_entry_fill", lambda kite, order_id: True)
    monkeypatch.setattr(vwap_strategy.state_store, "add_strategy_position", lambda p: stored_positions.append(p) or "pos1")
    monkeypatch.setattr(vwap_strategy.state_store, "increment_trades_today", lambda: 1)
    monkeypatch.setattr(vwap_strategy.state_store, "log_strategy_signal", lambda e: logged.append(e))
    monkeypatch.setattr(vwap_strategy, "_fetch_option_candles_today", lambda kite, instrument_token, timeframe: [])
    monkeypatch.setattr(vwap_strategy, "compute_dynamic_lots", lambda kite, risk_per_share, lot_size, risk_pct=0.02: 7)

    signal = {
        "date": "2026-07-01 09:30:00", "direction": "LONG",
        "entry_price": 24150, "stop_loss": 24100, "target": 24250,
    }
    vwap_strategy._enter_position(signal, kite=object(), timeframe="5m")

    assert len(submitted_orders) == 1
    # SELECTED_OPTION's lot_size is 25 - 7 lots would be 175, clamped to
    # MAX_FUTURES_LOTS_PER_TRADE (3) * 25 = 75.
    assert submitted_orders[0]["quantity"] == 75
    assert logged[-1]["event"] == "entry"


def test_enter_position_skips_when_margin_cant_cover_even_one_lot(monkeypatch):
    logged = []
    stored_positions = []

    monkeypatch.setattr(vwap_strategy.options_selector, "select_strike_by_delta", lambda kite, direction, **kwargs: SELECTED_OPTION)
    monkeypatch.setattr(vwap_strategy, "_fetch_option_candles_today", lambda kite, instrument_token, timeframe: [])
    monkeypatch.setattr(vwap_strategy, "compute_dynamic_lots", lambda kite, risk_per_share, lot_size, risk_pct=0.02: 0)
    monkeypatch.setattr(vwap_strategy.state_store, "add_strategy_position", lambda p: stored_positions.append(p) or "pos1")
    monkeypatch.setattr(vwap_strategy.state_store, "log_strategy_signal", lambda e: logged.append(e))

    def fail_if_called(*a, **k):
        raise AssertionError("should not place an order when margin can't cover even 1 lot")
    monkeypatch.setattr(vwap_strategy.order_service, "preview", fail_if_called)

    signal = {
        "date": "2026-07-01 09:30:00", "direction": "LONG",
        "entry_price": 24150, "stop_loss": 24100, "target": 24250,
    }
    vwap_strategy._enter_position(signal, kite=object(), timeframe="5m")

    assert stored_positions == []
    assert logged[-1]["event"] == "entry_skipped"
    assert logged[-1]["reason"] == "insufficient_margin"


def test_attempt_close_first_call_always_sells_regardless_of_direction(monkeypatch):
    submitted = []
    updates = []
    monkeypatch.setattr(vwap_strategy.order_service, "preview", lambda order: submitted.append(order) or {"confirmation_token": "t"})
    monkeypatch.setattr(vwap_strategy.order_service, "place", lambda token, confirm: {"order_id": "X", "status": "placed"})
    monkeypatch.setattr(vwap_strategy.state_store, "log_strategy_signal", lambda e: None)
    monkeypatch.setattr(vwap_strategy.state_store, "update_strategy_position", lambda pid, u: updates.append((pid, u)))

    long_position = {
        "id": "pos1", "direction": "LONG", "option_tradingsymbol": "NIFTY26710CE24200",
        "quantity": 25, "stop_loss": 24100, "entry_price": 120.0,
    }
    vwap_strategy._attempt_close(kite=object(), position=long_position, reason="stop_loss", exit_price=105.0)
    assert submitted[-1]["transaction_type"] == "SELL"
    assert submitted[-1]["tradingsymbol"] == "NIFTY26710CE24200"

    short_position = {
        "id": "pos2", "direction": "SHORT", "option_tradingsymbol": "NIFTY26710PE23800",
        "quantity": 25, "stop_loss": 23900, "entry_price": 110.0,
    }
    vwap_strategy._attempt_close(kite=object(), position=short_position, reason="stop_loss", exit_price=95.0)
    assert submitted[-1]["transaction_type"] == "SELL"

    # Never assumes a fresh submission filled on the same tick - both land in
    # pending_close, not an immediate close.
    assert [pid for pid, _ in updates] == ["pos1", "pos2"]


def test_finalize_close_logs_realized_points_and_pnl_and_clears_position(monkeypatch):
    logged = []
    cleared = []
    risk_checks = []
    monkeypatch.setattr(vwap_strategy.state_store, "log_strategy_signal", lambda e: logged.append(e))
    monkeypatch.setattr(vwap_strategy.state_store, "close_strategy_position", lambda position_id: cleared.append(position_id))
    monkeypatch.setattr(vwap_strategy.risk_control, "check_and_pause_on_losing_streak", lambda: risk_checks.append(1))

    position = {
        "id": "pos1", "direction": "LONG", "option_tradingsymbol": "NIFTY26710CE24200",
        "quantity": 25, "stop_loss": 100.0, "entry_price": 120.0,
    }
    pending = {"reason": "target", "exit_price": 150.0, "order_id": "X"}
    vwap_strategy._finalize_close(position, pending)

    assert cleared == ["pos1"]
    assert logged[-1]["event"] == "exit"
    assert logged[-1]["exit_price"] == 150.0
    assert logged[-1]["points"] == 30.0  # 150 - 120
    assert logged[-1]["pnl_inr"] == 750.0  # 30 * 25 qty
    assert risk_checks == [1]  # every real exit re-checks the losing-streak circuit breaker


def test_attempt_close_finalizes_once_order_confirmed_filled(monkeypatch):
    logged = []
    cleared = []
    monkeypatch.setattr(vwap_strategy.state_store, "log_strategy_signal", lambda e: logged.append(e))
    monkeypatch.setattr(vwap_strategy.state_store, "close_strategy_position", lambda position_id: cleared.append(position_id))
    import datetime
    monkeypatch.setattr(vwap_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 7, 15, 16, 0))

    class _FakeKite:
        def order_history(self, order_id):
            return [{"status": "COMPLETE"}]

    position = {
        "id": "pos1", "direction": "LONG", "option_tradingsymbol": "NIFTY26710CE24200",
        "quantity": 25, "stop_loss": 100.0, "entry_price": 120.0,
        "close_attempt_count": 1,
        "pending_close": {
            "reason": "target", "exit_price": 150.0, "order_id": "X",
            "attempted_at": "2026-07-07 15:15:00",  # grace period long elapsed
        },
    }
    vwap_strategy._attempt_close(kite=_FakeKite(), position=position, reason="target", exit_price=150.0)

    assert cleared == ["pos1"]
    assert logged[-1]["points"] == 30.0


def test_attempt_close_within_grace_period_does_not_resubmit(monkeypatch):
    submitted = []
    monkeypatch.setattr(vwap_strategy.order_service, "preview", lambda order: submitted.append(order) or {"confirmation_token": "t"})
    monkeypatch.setattr(vwap_strategy.order_service, "place", lambda token, confirm: {"order_id": "new", "status": "placed"})
    monkeypatch.setattr(vwap_strategy.state_store, "log_strategy_signal", lambda e: None)
    updates = []
    monkeypatch.setattr(vwap_strategy.state_store, "update_strategy_position", lambda pid, u: updates.append((pid, u)))
    import datetime
    monkeypatch.setattr(vwap_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 7, 15, 15, 20))

    class _FakeKite:
        cancelled = []

        def order_history(self, order_id):
            return [{"status": "OPEN"}]

        def cancel_order(self, variety, order_id):
            self.cancelled.append(order_id)

    kite = _FakeKite()
    position = {
        "id": "pos1", "direction": "LONG", "option_tradingsymbol": "NIFTY26710CE24200",
        "quantity": 25, "stop_loss": 100.0, "entry_price": 120.0,
        "close_attempt_count": 1,
        "pending_close": {
            "reason": "target", "exit_price": 150.0, "order_id": "X",
            "attempted_at": "2026-07-07 15:15:00",  # only 20s ago, within the 45s grace period
        },
    }
    vwap_strategy._attempt_close(kite=kite, position=position, reason="target", exit_price=150.0)

    assert submitted == []
    assert kite.cancelled == []
    assert updates == []


def test_attempt_close_flags_manual_intervention_after_max_attempts(monkeypatch):
    submitted = []
    monkeypatch.setattr(vwap_strategy.order_service, "preview", lambda order: submitted.append(order) or {"confirmation_token": "t"})
    monkeypatch.setattr(vwap_strategy.order_service, "place", lambda token, confirm: {"order_id": "new", "status": "placed"})
    logged = []
    monkeypatch.setattr(vwap_strategy.state_store, "log_strategy_signal", lambda e: logged.append(e))
    updates = []
    monkeypatch.setattr(vwap_strategy.state_store, "update_strategy_position", lambda pid, u: updates.append((pid, u)))
    import datetime
    monkeypatch.setattr(vwap_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 7, 15, 16, 0))

    class _FakeKite:
        def order_history(self, order_id):
            return [{"status": "OPEN"}]

        def cancel_order(self, variety, order_id):
            pass

    position = {
        "id": "pos1", "direction": "LONG", "option_tradingsymbol": "NIFTY26710CE24200",
        "quantity": 25, "stop_loss": 100.0, "entry_price": 120.0,
        "close_attempt_count": vwap_strategy.STRATEGY_MAX_CLOSE_ATTEMPTS,
        "pending_close": {
            "reason": "target", "exit_price": 150.0, "order_id": "X",
            "attempted_at": "2026-07-07 15:15:00",
        },
    }
    vwap_strategy._attempt_close(kite=_FakeKite(), position=position, reason="target", exit_price=150.0)

    assert submitted == []  # must stop touching the position entirely
    assert updates == [("pos1", {"needs_manual_intervention": True})]
    assert logged[-1]["event"] == "close_failed_manual_intervention_required"


# --- paper_mode (VWAP's own per-strategy paper toggle) ---

def test_enter_position_paper_mode_never_calls_order_service(monkeypatch):
    stored_positions = []
    logged = []

    def fail_if_called(*args, **kwargs):
        raise AssertionError("paper mode must never call order_service")

    monkeypatch.setattr(vwap_strategy.options_selector, "select_strike_by_delta", lambda kite, direction, **kwargs: SELECTED_OPTION)
    monkeypatch.setattr(vwap_strategy.order_service, "preview", fail_if_called)
    monkeypatch.setattr(vwap_strategy.order_service, "place", fail_if_called)
    monkeypatch.setattr(vwap_strategy, "wait_for_entry_fill", fail_if_called)
    monkeypatch.setattr(vwap_strategy.state_store, "add_strategy_position", lambda p: stored_positions.append(p) or "pos1")
    monkeypatch.setattr(vwap_strategy.state_store, "increment_trades_today", lambda: 1)
    monkeypatch.setattr(vwap_strategy.state_store, "log_strategy_signal", lambda e: logged.append(e))
    monkeypatch.setattr(vwap_strategy, "_fetch_option_candles_today", lambda kite, instrument_token, timeframe: [])

    signal = {
        "date": "2026-07-01 09:30:00", "direction": "LONG",
        "entry_price": 24150, "stop_loss": 24100, "target": 24250,
    }
    vwap_strategy._enter_position(signal, kite=object(), timeframe="5m", paper_mode=True)

    assert len(stored_positions) == 1
    pos = stored_positions[0]
    assert pos["paper_mode"] is True
    assert pos["entry_price"] == 120.0  # still priced off the option's real live premium
    assert logged[-1]["event"] == "entry"
    assert logged[-1]["order_result"]["status"] == "paper_fill"


def test_enter_position_real_mode_stamps_paper_mode_false(monkeypatch):
    stored_positions = []
    monkeypatch.setattr(vwap_strategy.options_selector, "select_strike_by_delta", lambda kite, direction, **kwargs: SELECTED_OPTION)
    monkeypatch.setattr(vwap_strategy.order_service, "preview", lambda order: {"confirmation_token": "t"})
    monkeypatch.setattr(vwap_strategy.order_service, "place", lambda token, confirm: {"order_id": "ORD1", "status": "placed"})
    monkeypatch.setattr(vwap_strategy, "wait_for_entry_fill", lambda kite, order_id: True)
    monkeypatch.setattr(vwap_strategy.state_store, "add_strategy_position", lambda p: stored_positions.append(p) or "pos1")
    monkeypatch.setattr(vwap_strategy.state_store, "increment_trades_today", lambda: 1)
    monkeypatch.setattr(vwap_strategy.state_store, "log_strategy_signal", lambda e: None)
    monkeypatch.setattr(vwap_strategy, "_fetch_option_candles_today", lambda kite, instrument_token, timeframe: [])

    signal = {
        "date": "2026-07-01 09:30:00", "direction": "LONG",
        "entry_price": 24150, "stop_loss": 24100, "target": 24250,
    }
    vwap_strategy._enter_position(signal, kite=object(), timeframe="5m", paper_mode=False)

    assert stored_positions[0]["paper_mode"] is False


def test_attempt_close_paper_position_finalizes_immediately_without_real_order(monkeypatch):
    def fail_if_called(*args, **kwargs):
        raise AssertionError("a paper position's close must never touch order_service")

    monkeypatch.setattr(vwap_strategy.order_service, "preview", fail_if_called)
    monkeypatch.setattr(vwap_strategy.order_service, "place", fail_if_called)
    logged = []
    cleared = []
    monkeypatch.setattr(vwap_strategy.state_store, "log_strategy_signal", lambda e: logged.append(e))
    monkeypatch.setattr(vwap_strategy.state_store, "close_strategy_position", lambda position_id: cleared.append(position_id))
    monkeypatch.setattr(vwap_strategy.risk_control, "check_and_pause_on_losing_streak", lambda: None)

    position = {
        "id": "pos1", "direction": "LONG", "option_tradingsymbol": "NIFTY26710CE24200",
        "quantity": 25, "stop_loss": 100.0, "entry_price": 120.0, "paper_mode": True,
    }
    vwap_strategy._attempt_close(kite=object(), position=position, reason="target", exit_price=150.0)

    assert cleared == ["pos1"]  # closed on the SAME call - no pending_close cross-tick wait
    assert logged[-1]["event"] == "exit"
    assert logged[-1]["exit_price"] == 150.0
    assert logged[-1]["points"] == 30.0


def test_attempt_close_real_position_unaffected_by_current_paper_setting(monkeypatch):
    # A position entered for real BEFORE paper mode was ever turned on has no
    # "paper_mode" key at all - must still go through the real close path
    # (position.get("paper_mode", False) defaults to False), regardless of
    # what the strategy's CURRENT paper-mode setting happens to be later -
    # the exact bug class (a shared flag read fresh at close time instead of
    # tied to the position's own entry state) behind the real 2026-07-28
    # Iron Condor incident.
    submitted = []
    monkeypatch.setattr(vwap_strategy.order_service, "preview", lambda order: submitted.append(order) or {"confirmation_token": "t"})
    monkeypatch.setattr(vwap_strategy.order_service, "place", lambda token, confirm: {"order_id": "X", "status": "placed"})
    monkeypatch.setattr(vwap_strategy.state_store, "log_strategy_signal", lambda e: None)
    monkeypatch.setattr(vwap_strategy.state_store, "update_strategy_position", lambda pid, u: None)

    legacy_position = {
        "id": "pos1", "direction": "LONG", "option_tradingsymbol": "NIFTY26710CE24200",
        "quantity": 25, "stop_loss": 100.0, "entry_price": 120.0,
    }
    vwap_strategy._attempt_close(kite=object(), position=legacy_position, reason="stop_loss", exit_price=105.0)

    assert len(submitted) == 1  # real order still submitted


def test_check_for_entry_signal_passes_paper_mode_through(monkeypatch):
    captured = {}
    monkeypatch.setattr(vwap_strategy.state_store, "get_strategy_positions", lambda: [])
    monkeypatch.setattr(vwap_strategy.state_store, "get_trades_today", lambda: 0)
    monkeypatch.setattr(vwap_strategy.state_store, "get_last_processed_signal_at", lambda: None)
    monkeypatch.setattr(vwap_strategy.state_store, "set_last_processed_signal_at", lambda v: None)
    monkeypatch.setattr(vwap_strategy, "is_signal_stale", lambda *a, **k: False)
    monkeypatch.setattr(vwap_strategy.risk_control, "entries_paused", lambda: False)
    monkeypatch.setattr(vwap_strategy.risk_control, "daily_loss_limit_hit", lambda kite: False)
    monkeypatch.setattr(vwap_strategy.market_bias, "get_live_bias", lambda: None)
    monkeypatch.setattr(
        vwap_strategy, "_enter_position",
        lambda signal, kite, timeframe, bias, paper_mode: captured.update({"paper_mode": paper_mode}),
    )

    bias_candles = [candle(0, 24200, 24000, 24150), candle(1, 24250, 24100, 24200)]
    entry_candles = [candle(0, 24200, 24000, 24150), candle(1, 24250, 24100, 24200)]
    monkeypatch.setattr(
        vwap_strategy, "detect_signals",
        lambda bc, ec, **k: [{"date": "2026-07-01 09:31:00", "direction": "LONG", "entry_price": 24150, "stop_loss": 24100, "target": 24250}],
    )

    vwap_strategy._check_for_entry_signal(
        kite=object(), bias_candles=bias_candles, entry_candles=entry_candles,
        entry_timeframe="1m", max_trades_per_day=5, paper_mode=True,
    )

    assert captured == {"paper_mode": True}


def test_is_trailing_active_false_before_1r_profit():
    position = {"direction": "LONG", "entry_price": 100, "stop_loss": 90}  # 1R = 10
    assert vwap_strategy._is_trailing_active(position, price=105) is False  # only +5 profit


def test_is_trailing_active_triggers_and_persists_once_profitable(monkeypatch):
    position = {"id": "p1", "direction": "LONG", "entry_price": 100, "stop_loss": 90}  # 1R = 10
    updates = []
    monkeypatch.setattr(vwap_strategy.state_store, "update_strategy_position", lambda pid, u: updates.append((pid, u)))

    assert vwap_strategy._is_trailing_active(position, price=115) is True  # +15 profit >= 1R
    assert updates == [("p1", {"trailing_active": True})]


def test_is_trailing_active_stays_active_via_persisted_flag_even_if_profit_dips(monkeypatch):
    # Position already marked trailing_active=True from an earlier tick;
    # price has since pulled back under 1R, but the sticky flag means it's
    # still reported active rather than un-arming.
    position = {
        "id": "p1", "direction": "LONG", "entry_price": 100,
        "stop_loss": 90, "trailing_active": True,
    }
    updates = []
    monkeypatch.setattr(vwap_strategy.state_store, "update_strategy_position", lambda pid, u: updates.append((pid, u)))

    assert vwap_strategy._is_trailing_active(position, price=103) is True  # only +3 profit now
    assert updates == []  # already active - no redundant Firestore write


def test_is_trailing_active_no_direction_branching_for_a_put(monkeypatch):
    # A bought PE (from a SHORT signal) is still "long premium" once held -
    # profit is simply current price minus entry, same as a bought CE.
    position = {"id": "p1", "direction": "SHORT", "entry_price": 100, "stop_loss": 90}  # 1R = 10
    monkeypatch.setattr(vwap_strategy.state_store, "update_strategy_position", lambda pid, u: None)
    assert vwap_strategy._is_trailing_active(position, price=115) is True  # +15 profit


def test_compute_confirmed_swing_low_none_when_no_pivot_confirmed():
    # Only 2 candles - a pivot needs a neighbor on both sides.
    candles = [candle(0, 100, 90, 95), candle(1, 100, 80, 95)]
    assert vwap_strategy.compute_confirmed_swing_low(candles) is None


def test_compute_confirmed_swing_low_returns_the_pivot():
    # Candle 1's low (85) sits below both neighbors - a confirmed swing low.
    candles = [candle(0, 100, 95, 98), candle(1, 100, 85, 90), candle(2, 100, 92, 95)]
    assert vwap_strategy.compute_confirmed_swing_low(candles) == 85


def test_compute_confirmed_swing_low_returns_the_most_recent_pivot():
    candles = [
        candle(0, 100, 95, 98),
        candle(1, 100, 85, 90),   # confirmed swing low (below both neighbors)
        candle(2, 100, 95, 98),
        candle(3, 100, 70, 90),   # a later, lower confirmed swing low
        candle(4, 100, 95, 98),
    ]
    assert vwap_strategy.compute_confirmed_swing_low(candles) == 70


def test_compute_swing_low_trailing_stop_no_confirmed_pivot_leaves_stop_unchanged():
    # Only 2 candles - a pivot needs a neighbor on both sides, so nothing is
    # confirmed yet regardless of how low candle 1's low sits.
    candles = [candle(0, 100, 90, 95), candle(1, 100, 80, 95)]
    assert vwap_strategy.compute_swing_low_trailing_stop(current_stop=70, candles=candles) == 70


def test_compute_swing_low_trailing_stop_ratchets_up_to_confirmed_pivot():
    # Candle 1's low (85) sits below both neighbors - a confirmed swing low.
    candles = [candle(0, 100, 95, 98), candle(1, 100, 85, 90), candle(2, 100, 92, 95)]
    assert vwap_strategy.compute_swing_low_trailing_stop(current_stop=70, candles=candles) == 85


def test_compute_swing_low_trailing_stop_never_moves_down():
    # The confirmed pivot (85) sits below the already-higher current_stop
    # (90) - the ratchet only ever moves up, so current_stop wins.
    candles = [candle(0, 100, 95, 98), candle(1, 100, 85, 90), candle(2, 100, 92, 95)]
    assert vwap_strategy.compute_swing_low_trailing_stop(current_stop=90, candles=candles) == 90


def test_compute_confirmed_swing_high_none_when_no_pivot_confirmed():
    candles = [candle(0, 100, 90, 95), candle(1, 110, 90, 95)]
    assert vwap_strategy.compute_confirmed_swing_high(candles) is None


def test_compute_confirmed_swing_high_returns_the_pivot():
    # Candle 1's high (115) sits above both neighbors - a confirmed swing high.
    candles = [candle(0, 105, 95, 98), candle(1, 115, 100, 110), candle(2, 108, 95, 100)]
    assert vwap_strategy.compute_confirmed_swing_high(candles) == 115


def test_compute_swing_high_trailing_stop_ratchets_down_to_confirmed_pivot():
    candles = [candle(0, 105, 95, 98), candle(1, 115, 100, 110), candle(2, 108, 95, 100)]
    assert vwap_strategy.compute_swing_high_trailing_stop(current_stop=130, candles=candles) == 115


def test_compute_swing_high_trailing_stop_never_moves_up():
    # The confirmed pivot (115) sits above the already-lower current_stop
    # (110) - the ratchet only ever moves down, so current_stop wins.
    candles = [candle(0, 105, 95, 98), candle(1, 115, 100, 110), candle(2, 108, 95, 100)]
    assert vwap_strategy.compute_swing_high_trailing_stop(current_stop=110, candles=candles) == 110


# --- _current_option_price ---

def test_current_option_price_reads_plain_option_quotes_cache(monkeypatch):
    position = {"option_tradingsymbol": "NIFTY_CE_24200"}
    monkeypatch.setattr(
        vwap_strategy.market_data, "get_cache",
        lambda: {"option_quotes": {"NFO:NIFTY_CE_24200": {"last_price": 88.5}}},
    )
    assert vwap_strategy._current_option_price(position) == 88.5


def test_current_option_price_falls_back_to_rolled_forward_quotes(monkeypatch):
    # A position opened on a rolled-forward (next-week) contract near expiry
    # (see options_selector.select_strike_by_delta) won't have a quote in
    # the plain nearest-expiry cache at all.
    position = {"option_tradingsymbol": "NIFTY_CE_24200_NEXTWEEK"}
    monkeypatch.setattr(
        vwap_strategy.market_data, "get_cache",
        lambda: {
            "option_quotes": {},
            "rolled_forward_option_quotes": {"NFO:NIFTY_CE_24200_NEXTWEEK": {"last_price": 91.0}},
        },
    )
    assert vwap_strategy._current_option_price(position) == 91.0


def test_current_option_price_none_when_absent_from_both_caches(monkeypatch):
    position = {"option_tradingsymbol": "NIFTY_CE_99999"}
    monkeypatch.setattr(
        vwap_strategy.market_data, "get_cache",
        lambda: {"option_quotes": {}, "rolled_forward_option_quotes": {}},
    )
    assert vwap_strategy._current_option_price(position) is None


def test_manage_open_positions_closes_on_trail_stop(monkeypatch):
    position = {
        "id": "p1", "direction": "LONG", "stop_loss": 24000, "target": 24300,
        "option_tradingsymbol": "X", "option_instrument_token": 111, "quantity": 25,
        "entry_time": "2026-01-05 09:30:00",
    }
    monkeypatch.setattr(vwap_strategy.state_store, "get_strategy_positions", lambda: [position])
    monkeypatch.setattr(vwap_strategy, "_current_option_price", lambda pos: 24150)  # between stop and target
    monkeypatch.setattr(vwap_strategy, "_is_trailing_active", lambda pos, price: True)
    monkeypatch.setattr(vwap_strategy, "_fetch_option_candles_today", lambda kite, token, tf: [])
    # Ratcheted trailing stop (24200) sits above the current price (24150).
    monkeypatch.setattr(vwap_strategy, "compute_swing_low_trailing_stop", lambda current_stop, candles: 24200)
    monkeypatch.setattr(vwap_strategy.state_store, "update_strategy_position", lambda pid, u: None)
    closed = []
    monkeypatch.setattr(vwap_strategy, "_attempt_close", lambda kite, pos, reason, exit_price: closed.append(reason))

    vwap_strategy._manage_open_positions(kite=object(), timeframe="5m")
    assert closed == ["trail_stop"]


def test_manage_open_positions_prefers_stop_over_trail_stop(monkeypatch):
    position = {
        "id": "p1", "direction": "LONG", "stop_loss": 24000, "target": 24300,
        "option_tradingsymbol": "X", "option_instrument_token": 111, "quantity": 25,
        "entry_time": "2026-01-05 09:30:00",
    }
    monkeypatch.setattr(vwap_strategy.state_store, "get_strategy_positions", lambda: [position])
    monkeypatch.setattr(vwap_strategy, "_current_option_price", lambda pos: 23990)  # <= stop
    monkeypatch.setattr(vwap_strategy, "_is_trailing_active", lambda pos, price: True)
    monkeypatch.setattr(vwap_strategy, "_fetch_option_candles_today", lambda kite, token, tf: [])
    monkeypatch.setattr(vwap_strategy, "compute_swing_low_trailing_stop", lambda current_stop, candles: 24200)
    monkeypatch.setattr(vwap_strategy.state_store, "update_strategy_position", lambda pid, u: None)
    closed = []
    monkeypatch.setattr(vwap_strategy, "_attempt_close", lambda kite, pos, reason, exit_price: closed.append(reason))

    vwap_strategy._manage_open_positions(kite=object(), timeframe="5m")
    assert closed == ["stop_loss"]


def test_manage_open_positions_target_stops_applying_once_trailing_active(monkeypatch):
    # Price is at/above target, but trailing has already engaged - the
    # fixed target must not close the trade; only the (not-yet-triggered)
    # trailing stop, hard stop, or EOD can from here.
    position = {
        "id": "p1", "direction": "LONG", "stop_loss": 24000, "target": 24300,
        "option_tradingsymbol": "X", "option_instrument_token": 111, "quantity": 25,
        "entry_time": "2026-01-05 09:30:00",
    }
    monkeypatch.setattr(vwap_strategy.state_store, "get_strategy_positions", lambda: [position])
    monkeypatch.setattr(vwap_strategy, "_current_option_price", lambda pos: 24320)  # past target
    monkeypatch.setattr(vwap_strategy, "_is_trailing_active", lambda pos, price: True)
    monkeypatch.setattr(vwap_strategy, "_fetch_option_candles_today", lambda kite, token, tf: [])
    # Trailing stop hasn't ratcheted past the original stop yet - well below price.
    monkeypatch.setattr(vwap_strategy, "compute_swing_low_trailing_stop", lambda current_stop, candles: 24000)
    monkeypatch.setattr(vwap_strategy.state_store, "update_strategy_position", lambda pid, u: None)
    monkeypatch.setattr(vwap_strategy.ist_time, "is_past_ist_time", lambda t: False)
    closed = []
    monkeypatch.setattr(vwap_strategy, "_attempt_close", lambda kite, pos, reason, exit_price: closed.append(reason))

    vwap_strategy._manage_open_positions(kite=object(), timeframe="5m")
    assert closed == []  # still open - riding the trend past the original target


def test_manage_open_positions_closes_on_stop_hit(monkeypatch):
    position = {
        "id": "p1", "direction": "LONG", "stop_loss": 24000, "target": 24300,
        "option_tradingsymbol": "X", "quantity": 25, "entry_price": 24000,
    }
    monkeypatch.setattr(vwap_strategy.state_store, "get_strategy_positions", lambda: [position])
    monkeypatch.setattr(vwap_strategy, "_current_option_price", lambda pos: 23990)  # below stop
    closed = []
    monkeypatch.setattr(vwap_strategy, "_attempt_close", lambda kite, pos, reason, exit_price: closed.append(reason))

    vwap_strategy._manage_open_positions(kite=object(), timeframe="5m")
    assert closed == ["stop_loss"]


def test_manage_open_positions_closes_on_eod(monkeypatch):
    position = {
        "id": "p1", "direction": "LONG", "stop_loss": 24000, "target": 25000,
        "option_tradingsymbol": "X", "quantity": 25, "entry_price": 24000,
    }
    monkeypatch.setattr(vwap_strategy.state_store, "get_strategy_positions", lambda: [position])
    monkeypatch.setattr(vwap_strategy, "_current_option_price", lambda pos: 24500)  # between stop and target
    monkeypatch.setattr(vwap_strategy.ist_time, "is_past_ist_time", lambda t: True)
    closed = []
    monkeypatch.setattr(vwap_strategy, "_attempt_close", lambda kite, pos, reason, exit_price: closed.append(reason))

    vwap_strategy._manage_open_positions(kite=object(), timeframe="5m")
    assert closed == ["eod_squareoff"]


def test_manage_open_positions_closes_on_target_hit(monkeypatch):
    position = {
        "id": "p1", "direction": "LONG", "stop_loss": 24000, "target": 24300,
        "option_tradingsymbol": "X", "quantity": 25, "entry_price": 24000,
    }
    monkeypatch.setattr(vwap_strategy.state_store, "get_strategy_positions", lambda: [position])
    monkeypatch.setattr(vwap_strategy, "_current_option_price", lambda pos: 24310)  # >= target
    monkeypatch.setattr(vwap_strategy.ist_time, "is_past_ist_time", lambda t: False)
    closed = []
    monkeypatch.setattr(vwap_strategy, "_attempt_close", lambda kite, pos, reason, exit_price: closed.append(reason))

    vwap_strategy._manage_open_positions(kite=object(), timeframe="5m")
    assert closed == ["target"]


def test_manage_open_positions_prefers_stop_when_both_technically_hit(monkeypatch):
    # Contrived (stop above target doesn't normally happen), but verifies
    # the conservative tie-break: stop wins if both conditions somehow read
    # true from the same price sample.
    position = {
        "id": "p1", "direction": "LONG", "stop_loss": 24000, "target": 23000,
        "option_tradingsymbol": "X", "quantity": 25, "entry_price": 24000,
    }
    monkeypatch.setattr(vwap_strategy.state_store, "get_strategy_positions", lambda: [position])
    monkeypatch.setattr(vwap_strategy, "_current_option_price", lambda pos: 23990)  # <= stop AND >= target
    closed = []
    monkeypatch.setattr(vwap_strategy, "_attempt_close", lambda kite, pos, reason, exit_price: closed.append(reason))

    vwap_strategy._manage_open_positions(kite=object(), timeframe="5m")
    assert closed == ["stop_loss"]


def test_manage_open_positions_skips_a_position_with_no_current_quote(monkeypatch):
    position = {"id": "p1", "direction": "LONG", "stop_loss": 24000, "target": 24300, "option_tradingsymbol": "X", "quantity": 25}
    monkeypatch.setattr(vwap_strategy.state_store, "get_strategy_positions", lambda: [position])
    monkeypatch.setattr(vwap_strategy, "_current_option_price", lambda pos: None)
    closed = []
    monkeypatch.setattr(vwap_strategy, "_attempt_close", lambda kite, pos, reason, exit_price: closed.append(reason))

    vwap_strategy._manage_open_positions(kite=object(), timeframe="5m")
    assert closed == []


def test_manage_open_positions_does_nothing_when_no_position(monkeypatch):
    monkeypatch.setattr(vwap_strategy.state_store, "get_strategy_positions", lambda: [])
    closed = []
    monkeypatch.setattr(vwap_strategy, "_attempt_close", lambda kite, pos, reason, exit_price: closed.append(reason))
    vwap_strategy._manage_open_positions(kite=object(), timeframe="5m")
    assert closed == []


def test_manage_open_positions_handles_several_concurrent_positions_independently(monkeypatch):
    # A LONG that's hit its stop and a SHORT (a bought PE, so still just
    # "long premium") that hasn't hit anything yet, open at the same time -
    # each must be evaluated (and closed, or not) on its own.
    long_position = {
        "id": "p1", "direction": "LONG", "stop_loss": 24000, "target": 24300,
        "option_tradingsymbol": "X", "quantity": 25, "entry_price": 24000,
    }
    short_position = {
        "id": "p2", "direction": "SHORT", "stop_loss": 20, "target": 23700,
        "option_tradingsymbol": "Y", "quantity": 25, "entry_price": 20,
    }
    prices = {"X": 23990, "Y": 50}  # X <= its stop; Y nowhere near either of its levels
    monkeypatch.setattr(vwap_strategy.state_store, "get_strategy_positions", lambda: [long_position, short_position])
    monkeypatch.setattr(vwap_strategy, "_current_option_price", lambda pos: prices[pos["option_tradingsymbol"]])
    monkeypatch.setattr(vwap_strategy.ist_time, "is_past_ist_time", lambda t: False)
    closed = []
    monkeypatch.setattr(vwap_strategy, "_attempt_close", lambda kite, pos, reason, exit_price: closed.append((pos["id"], reason)))

    vwap_strategy._manage_open_positions(kite=object(), timeframe="5m")
    assert closed == [("p1", "stop_loss")]


def test_manage_open_positions_resumes_pending_close_instead_of_reevaluating_stop_target(monkeypatch):
    position = {
        "id": "p1", "direction": "LONG", "stop_loss": 24000, "target": 24300,
        "option_tradingsymbol": "X", "quantity": 25, "entry_price": 24000,
        "pending_close": {"reason": "stop_loss", "exit_price": 23990.0, "order_id": "X"},
        "close_attempt_count": 1,
    }
    monkeypatch.setattr(vwap_strategy.state_store, "get_strategy_positions", lambda: [position])
    price_calls = []
    monkeypatch.setattr(vwap_strategy, "_current_option_price", lambda pos: price_calls.append(pos) or 24500)  # would be "target" if re-evaluated
    attempts = []
    monkeypatch.setattr(vwap_strategy, "_attempt_close", lambda kite, pos, reason, exit_price: attempts.append((reason, exit_price)))

    vwap_strategy._manage_open_positions(kite=object(), timeframe="5m")
    assert attempts == [("stop_loss", 23990.0)]
    assert price_calls == []  # a close already in flight must not be re-evaluated against a fresh price


def test_manage_open_positions_skips_entirely_when_needs_manual_intervention(monkeypatch):
    position = {
        "id": "p1", "direction": "LONG", "stop_loss": 24000, "target": 24300,
        "option_tradingsymbol": "X", "quantity": 25, "entry_price": 24000,
        "needs_manual_intervention": True,
    }
    monkeypatch.setattr(vwap_strategy.state_store, "get_strategy_positions", lambda: [position])
    price_calls = []
    monkeypatch.setattr(vwap_strategy, "_current_option_price", lambda pos: price_calls.append(pos) or 23990)
    closed = []
    monkeypatch.setattr(vwap_strategy, "_attempt_close", lambda kite, pos, reason, exit_price: closed.append(reason))

    vwap_strategy._manage_open_positions(kite=object(), timeframe="5m")
    assert closed == []
    assert price_calls == []  # must not even evaluate stop/target thresholds


class _FakeKiteHistorical:
    def __init__(self, candles):
        self.candles = candles
        self.calls = 0

    def historical_data(self, token, from_dt, to_dt, interval):
        self.calls += 1
        return self.candles


def test_option_chart_payload_computes_swing_low_high_and_entry(monkeypatch):
    monkeypatch.setattr(vwap_strategy.ist_time, "market_open_today_ist", lambda: "2026-07-01 09:15:00")
    monkeypatch.setattr(vwap_strategy.ist_time, "now_ist", lambda: "2026-07-01 10:00:00")

    candles = [
        {"date": "2026-07-01 09:15:00", "open": 100, "high": 110, "low": 95, "close": 105, "volume": 10},
        {"date": "2026-07-01 09:20:00", "open": 105, "high": 130, "low": 100, "close": 120, "volume": 10},
        {"date": "2026-07-01 09:25:00", "open": 120, "high": 125, "low": 80, "close": 90, "volume": 10},
    ]
    kite = _FakeKiteHistorical(candles)
    position = {
        "option_instrument_token": 555, "entry_time": "2026-07-01 09:15:00",
        "entry_price": 105.0, "direction": "LONG",
    }

    result = vwap_strategy.option_chart_payload(kite, position, "5m")

    assert len(result["candles"]) == 3
    assert result["swing_low"] == 80
    assert result["swing_high"] == 130
    assert result["entry"] == {"date": "2026-07-01 09:15:00", "price": 105.0, "direction": "LONG"}


def test_option_chart_payload_returns_empty_before_market_open_without_calling_kite(monkeypatch):
    monkeypatch.setattr(vwap_strategy.ist_time, "market_open_today_ist", lambda: "2026-07-01 09:15:00")
    monkeypatch.setattr(vwap_strategy.ist_time, "now_ist", lambda: "2026-07-01 01:00:00")

    kite = _FakeKiteHistorical([{"date": "2026-07-01 09:15:00"}])
    position = {"option_instrument_token": 555, "entry_time": "x", "entry_price": 1.0, "direction": "LONG"}

    result = vwap_strategy.option_chart_payload(kite, position, "5m")
    assert result == {"candles": [], "swing_low": None, "swing_high": None, "entry": None}
    assert kite.calls == 0


def test_option_chart_payload_handles_no_candles_yet(monkeypatch):
    monkeypatch.setattr(vwap_strategy.ist_time, "market_open_today_ist", lambda: "2026-07-01 09:15:00")
    monkeypatch.setattr(vwap_strategy.ist_time, "now_ist", lambda: "2026-07-01 09:16:00")

    kite = _FakeKiteHistorical([])
    position = {"option_instrument_token": 555, "entry_time": "x", "entry_price": 1.0, "direction": "LONG"}

    result = vwap_strategy.option_chart_payload(kite, position, "5m")
    assert result == {"candles": [], "swing_low": None, "swing_high": None, "entry": None}


# --- _check_for_entry_signal ---

def test_check_for_entry_signal_skips_when_a_position_is_already_open(monkeypatch):
    # Only one VWAP position open at a time now - a fresh signal must not
    # fire a second concurrent entry while one is still live.
    monkeypatch.setattr(vwap_strategy.state_store, "get_strategy_positions", lambda: [{"id": "p1"}])
    detect_calls = []
    monkeypatch.setattr(vwap_strategy, "detect_signals", lambda *a, **k: detect_calls.append(1) or [])
    entered = []
    monkeypatch.setattr(vwap_strategy, "_enter_position", lambda *a, **k: entered.append(1))

    vwap_strategy._check_for_entry_signal(
        kite=object(), bias_candles=[{"date": "x"}, {"date": "y"}], entry_candles=[{"date": "x2"}, {"date": "y2"}], entry_timeframe="5m", max_trades_per_day=5,
    )

    assert detect_calls == []
    assert entered == []


def test_check_for_entry_signal_enters_despite_bias_mismatch(monkeypatch):
    # PCR bias is advisory only now - a signal must still fire even when the
    # live bias reading disagrees with its direction (still passed through
    # to _enter_position for logging, just no longer a gate).
    monkeypatch.setattr(vwap_strategy.state_store, "get_strategy_positions", lambda: [])
    monkeypatch.setattr(vwap_strategy.state_store, "get_trades_today", lambda: 0)
    monkeypatch.setattr(
        vwap_strategy, "detect_signals",
        lambda *a, **k: [{"date": "2026-07-08 10:00:00", "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 120, "criteria": {}}],
    )
    monkeypatch.setattr(vwap_strategy.state_store, "get_last_processed_signal_at", lambda: None)
    monkeypatch.setattr(vwap_strategy.state_store, "set_last_processed_signal_at", lambda v: None)
    monkeypatch.setattr(vwap_strategy, "is_signal_stale", lambda *a, **k: False)
    monkeypatch.setattr(vwap_strategy.market_bias, "get_live_bias", lambda: {"bias": "bearish", "pcr": 0.5, "ad_ratio": 0.8})

    entered = []
    monkeypatch.setattr(
        vwap_strategy, "_enter_position",
        lambda signal, kite, timeframe, bias=None, paper_mode=False: entered.append((signal["direction"], bias)),
    )

    vwap_strategy._check_for_entry_signal(
        kite=object(), bias_candles=[{"date": "x"}, {"date": "y"}], entry_candles=[{"date": "x2"}, {"date": "y2"}], entry_timeframe="5m", max_trades_per_day=5,
    )

    assert len(entered) == 1
    direction, bias = entered[0]
    assert direction == "LONG"
    assert bias["bias"] == "bearish"  # mismatched bias still passed through, just not blocking


def test_check_for_entry_signal_skips_when_entries_auto_paused(monkeypatch):
    monkeypatch.setattr(vwap_strategy.state_store, "get_strategy_positions", lambda: [])
    monkeypatch.setattr(vwap_strategy.state_store, "get_trades_today", lambda: 0)
    monkeypatch.setattr(
        vwap_strategy, "detect_signals",
        lambda *a, **k: [{"date": "2026-07-09 10:00:00", "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 120, "criteria": {}}],
    )
    monkeypatch.setattr(vwap_strategy.state_store, "get_last_processed_signal_at", lambda: None)
    monkeypatch.setattr(vwap_strategy.state_store, "set_last_processed_signal_at", lambda v: None)
    monkeypatch.setattr(vwap_strategy, "is_signal_stale", lambda *a, **k: False)
    monkeypatch.setattr(vwap_strategy.risk_control, "entries_paused", lambda: True)

    logged = []
    monkeypatch.setattr(vwap_strategy.state_store, "log_strategy_signal", lambda entry: logged.append(entry))
    entered = []
    monkeypatch.setattr(vwap_strategy, "_enter_position", lambda *a, **k: entered.append(1))

    vwap_strategy._check_for_entry_signal(
        kite=object(), bias_candles=[{"date": "x"}, {"date": "y"}], entry_candles=[{"date": "x2"}, {"date": "y2"}], entry_timeframe="5m", max_trades_per_day=5,
    )

    assert entered == []
    assert logged[0]["event"] == "entry_skipped"
    assert logged[0]["reason"] == "auto_paused_consecutive_losses"


def test_check_for_entry_signal_skips_a_stale_signal(monkeypatch):
    # Real 2026-07-20 incident: a signal blocked by the auto-pause got acted
    # on hours later once the pause lifted, into a market that had already
    # moved on - is_signal_stale must reject it before the pause check even
    # runs (checked here via risk_control.entries_paused staying False, so
    # a "signal_stale" skip - not "auto_paused_consecutive_losses" - is what
    # must be logged).
    monkeypatch.setattr(vwap_strategy.state_store, "get_strategy_positions", lambda: [])
    monkeypatch.setattr(vwap_strategy.state_store, "get_trades_today", lambda: 0)
    monkeypatch.setattr(
        vwap_strategy, "detect_signals",
        lambda *a, **k: [{"date": "2026-07-09 10:00:00", "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 120, "criteria": {}}],
    )
    monkeypatch.setattr(vwap_strategy.state_store, "get_last_processed_signal_at", lambda: None)
    monkeypatch.setattr(vwap_strategy.state_store, "set_last_processed_signal_at", lambda v: None)
    monkeypatch.setattr(vwap_strategy, "is_signal_stale", lambda *a, **k: True)
    monkeypatch.setattr(vwap_strategy.risk_control, "entries_paused", lambda: False)

    logged = []
    monkeypatch.setattr(vwap_strategy.state_store, "log_strategy_signal", lambda entry: logged.append(entry))
    entered = []
    monkeypatch.setattr(vwap_strategy, "_enter_position", lambda *a, **k: entered.append(1))

    vwap_strategy._check_for_entry_signal(
        kite=object(), bias_candles=[{"date": "x"}, {"date": "y"}], entry_candles=[{"date": "x2"}, {"date": "y2"}], entry_timeframe="5m", max_trades_per_day=5,
    )

    assert entered == []
    assert logged[0]["event"] == "entry_skipped"
    assert logged[0]["reason"] == "signal_stale"


def test_is_signal_stale_false_when_within_window(monkeypatch):
    monkeypatch.setattr(vwap_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 20, 10, 5, 0))
    assert vwap_strategy.is_signal_stale(datetime.datetime(2026, 7, 20, 10, 0, 0), max_age_minutes=10) is False


def test_is_signal_stale_true_once_past_max_age(monkeypatch):
    monkeypatch.setattr(vwap_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 20, 10, 11, 0))
    assert vwap_strategy.is_signal_stale(datetime.datetime(2026, 7, 20, 10, 0, 0), max_age_minutes=10) is True


def test_is_signal_stale_strips_a_fixed_tz_offset_before_comparing(monkeypatch):
    # Real signal dates carry a fixed IST offset (as Kite candle dates do);
    # now_ist() is naive IST - must not raise on the type mismatch.
    monkeypatch.setattr(vwap_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 20, 10, 5, 0))
    tz_aware_signal_date = datetime.datetime(2026, 7, 20, 10, 0, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=5, minutes=30)))
    assert vwap_strategy.is_signal_stale(tz_aware_signal_date, max_age_minutes=10) is False
