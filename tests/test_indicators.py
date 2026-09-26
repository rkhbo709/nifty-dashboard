import pytest

from app.services import indicators


def candle(close):
    return {"close": close}


def test_bollinger_bands_constant_series_has_zero_width():
    candles = [candle(100) for _ in range(5)]
    bb = indicators.compute_bollinger_bands(candles, period=3)
    assert bb["upper"] == bb["middle"] == bb["lower"] == [100.0] * 5


def test_bollinger_bands_widen_with_volatility():
    candles = [candle(c) for c in [100, 110, 90, 105, 95]]
    bb = indicators.compute_bollinger_bands(candles, period=5, num_std=2.0)
    last = -1
    assert bb["upper"][last] > bb["middle"][last] > bb["lower"][last]
    # Verified numerically: mean=100, population std=7.071..., so bands are
    # 100 +/- 2*7.071 = 114.14 / 85.86.
    assert bb["upper"][last] == pytest.approx(114.142, abs=0.01)
    assert bb["lower"][last] == pytest.approx(85.858, abs=0.01)


def test_rsi_seeds_50_before_enough_history():
    candles = [candle(c) for c in [44, 44.5, 45]]
    rsi = indicators.compute_rsi(candles, period=14)
    assert rsi == [50.0, 50.0, 50.0]


def test_rsi_approaches_100_on_pure_uptrend():
    closes = [44 + 0.5 * i for i in range(16)]
    candles = [candle(c) for c in closes]
    rsi = indicators.compute_rsi(candles, period=14)
    assert len(rsi) == 16
    assert rsi[-1] == 100.0  # no losses at all once the average is seeded


def test_rsi_approaches_0_on_pure_downtrend():
    closes = [51.5 - 0.5 * i for i in range(16)]
    candles = [candle(c) for c in closes]
    rsi = indicators.compute_rsi(candles, period=14)
    assert rsi[-1] == pytest.approx(0.0, abs=0.001)


def test_rsi_empty_candles():
    assert indicators.compute_rsi([]) == []


def test_macd_returns_matching_length_series():
    closes = [100, 102, 101, 105, 107, 106, 110]
    candles = [candle(c) for c in closes]
    macd = indicators.compute_macd(candles, fast=3, slow=6, signal=2)
    assert len(macd["macd"]) == len(closes)
    assert len(macd["signal"]) == len(closes)
    assert len(macd["histogram"]) == len(closes)
    assert macd["histogram"][-1] == pytest.approx(macd["macd"][-1] - macd["signal"][-1])


def test_macd_zero_on_flat_series():
    candles = [candle(100) for _ in range(10)]
    macd = indicators.compute_macd(candles, fast=3, slow=6, signal=2)
    assert all(v == 0 for v in macd["macd"])
    assert all(v == 0 for v in macd["signal"])
    assert all(v == 0 for v in macd["histogram"])


def _trend_candles(n=40):
    candles = []
    price = 100
    for _ in range(n):
        candles.append({"high": price + 2, "low": price - 1, "close": price + 1})
        price += 3
    return candles


def _zigzag_candles(n=40):
    candles = []
    price = 100
    for i in range(n):
        price += 2 if i % 2 == 0 else -2
        candles.append({"high": price + 0.5, "low": price - 0.5, "close": price})
    return candles


def test_adx_high_on_a_sustained_trend():
    adx = indicators.compute_adx(_trend_candles(), period=14)
    assert adx[-1] > 40  # a clean, uninterrupted uptrend should read strongly trending


def test_adx_low_on_a_whipsaw():
    adx = indicators.compute_adx(_zigzag_candles(), period=14)
    assert adx[-1] < 10  # alternating every candle - no real trend, +DM/-DM largely cancel


def test_adx_zero_before_enough_history():
    candles = _trend_candles(n=10)  # fewer than period=14
    adx = indicators.compute_adx(candles, period=14)
    assert all(v == 0.0 for v in adx)


def test_adx_matches_candle_count():
    candles = _trend_candles(n=30)
    adx = indicators.compute_adx(candles, period=14)
    assert len(adx) == len(candles)


def test_adx_handles_short_or_empty_input():
    assert indicators.compute_adx([]) == []
    assert indicators.compute_adx([{"high": 1, "low": 1, "close": 1}]) == [0.0]
