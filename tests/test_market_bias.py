import datetime

import pytest

from app.services import market_bias


@pytest.fixture(autouse=True)
def clean_bias_series_cache():
    market_bias._bias_series_cache.clear()
    yield
    market_bias._bias_series_cache.clear()


def test_classify_bias_bullish():
    assert market_bias.classify_bias(pcr=1.2) == "bullish"


def test_classify_bias_bearish():
    assert market_bias.classify_bias(pcr=0.5) == "bearish"


def test_classify_bias_neutral_in_the_middle_band():
    assert market_bias.classify_bias(pcr=1.0) is None


def test_classify_bias_none_when_data_missing():
    assert market_bias.classify_bias(pcr=None) is None


def _equity_quote(price, prev_close):
    return {"last_price": price, "ohlc": {"close": prev_close}}


def test_get_live_bias_computes_from_cache(monkeypatch):
    from app.config import NIFTY50_SYMBOLS, NIFTY_INDEX_KEY

    equity_quotes = {NIFTY_INDEX_KEY: _equity_quote(24750, 24700)}
    for i, symbol in enumerate(NIFTY50_SYMBOLS):
        # Overwhelmingly more advances than declines -> bullish breadth.
        equity_quotes[f"NSE:{symbol}"] = _equity_quote(100, 90 if i < 45 else 110)

    option_meta = {
        "keys": ["NFO:CE1", "NFO:PE1"],
        "by_type": {"CE": ["NFO:CE1"], "PE": ["NFO:PE1"]},
        "strikes_by_key": {},
    }
    option_quotes = {"NFO:CE1": {"oi": 1000}, "NFO:PE1": {"oi": 1500}}  # pcr = 1.5
    cache = {"equity_quotes": equity_quotes, "option_quotes": option_quotes, "option_meta": option_meta}
    monkeypatch.setattr(market_bias.market_data, "get_cache", lambda: cache)

    result = market_bias.get_live_bias()
    assert result["pcr"] == 1.5
    assert result["ad_ratio"] == 45 / 5
    assert result["bias"] == "bullish"


def test_get_live_bias_ad_ratio_is_advisory_not_a_blocker(monkeypatch):
    # A/D reads overwhelmingly bearish (mostly declines), but PCR alone
    # still decides the gate - bias must still read "bullish" here, not
    # None. A/D is only returned for dashboard visibility now.
    from app.config import NIFTY50_SYMBOLS, NIFTY_INDEX_KEY

    equity_quotes = {NIFTY_INDEX_KEY: _equity_quote(24750, 24700)}
    for i, symbol in enumerate(NIFTY50_SYMBOLS):
        equity_quotes[f"NSE:{symbol}"] = _equity_quote(100, 110 if i < 45 else 90)  # mostly declines

    option_meta = {
        "keys": ["NFO:CE1", "NFO:PE1"],
        "by_type": {"CE": ["NFO:CE1"], "PE": ["NFO:PE1"]},
        "strikes_by_key": {},
    }
    option_quotes = {"NFO:CE1": {"oi": 1000}, "NFO:PE1": {"oi": 1500}}  # pcr = 1.5, bullish
    cache = {"equity_quotes": equity_quotes, "option_quotes": option_quotes, "option_meta": option_meta}
    monkeypatch.setattr(market_bias.market_data, "get_cache", lambda: cache)

    result = market_bias.get_live_bias()
    assert result["ad_ratio"] < 1.0  # bearish breadth
    assert result["bias"] == "bullish"  # PCR alone still wins


def test_get_live_bias_none_without_option_chain(monkeypatch):
    from app.config import NIFTY50_SYMBOLS, NIFTY_INDEX_KEY

    equity_quotes = {NIFTY_INDEX_KEY: _equity_quote(24750, 24700)}
    for symbol in NIFTY50_SYMBOLS:
        equity_quotes[f"NSE:{symbol}"] = _equity_quote(100, 90)

    cache = {"equity_quotes": equity_quotes, "option_quotes": {}, "option_meta": {"keys": []}}
    monkeypatch.setattr(market_bias.market_data, "get_cache", lambda: cache)

    result = market_bias.get_live_bias()
    assert result["pcr"] is None
    assert result["bias"] is None


def test_bias_at_exact_and_nearest_preceding():
    series = {"09:15": "bullish", "09:20": None, "09:30": "bearish"}
    t = lambda hh, mm: datetime.datetime(2026, 1, 5, hh, mm)
    assert market_bias.bias_at(series, t(9, 15)) == "bullish"
    assert market_bias.bias_at(series, t(9, 25)) is None  # nearest preceding = 09:20
    assert market_bias.bias_at(series, t(9, 40)) == "bearish"  # nearest preceding = 09:30
    assert market_bias.bias_at(series, t(9, 0)) is None  # nothing earlier at all


class FakeKite:
    def __init__(self, candles_by_token_and_day):
        self.candles_by_token_and_day = candles_by_token_and_day
        self.calls = 0

    def historical_data(self, token, from_dt, to_dt, interval, oi=False):
        self.calls += 1
        return self.candles_by_token_and_day.get((token, from_dt.date()), [])


def _candle(day, hh, mm, close, oi=None):
    c = {"date": datetime.datetime(day.year, day.month, day.day, hh, mm), "close": close}
    if oi is not None:
        c["oi"] = oi
    return c


def test_compute_historical_bias_series(monkeypatch):
    day = datetime.date(2026, 7, 3)
    monkeypatch.setattr(market_bias.time, "sleep", lambda s: None)
    monkeypatch.setattr(
        market_bias.instruments, "nearest_expiry_nifty_options",
        lambda k: {
            "by_type": {"CE": ["NFO:CE1"], "PE": ["NFO:PE1"]},
            "strikes_by_key": {
                "NFO:CE1": {"instrument_token": 701}, "NFO:PE1": {"instrument_token": 601},
            },
        },
    )

    candles = {
        (701, day): [_candle(day, 9, 15, 1, oi=1000), _candle(day, 9, 16, 1, oi=1000)],
        (601, day): [_candle(day, 9, 15, 1, oi=1500), _candle(day, 9, 16, 1, oi=1500)],  # pcr = 1.5, bullish
    }
    kite = FakeKite(candles)

    series = market_bias.compute_historical_bias_series(kite, day)
    assert series["09:15"] == "bullish"
    assert series["09:16"] == "bullish"


def test_compute_historical_bias_series_is_cached_per_day(monkeypatch):
    day = datetime.date(2026, 7, 3)
    monkeypatch.setattr(market_bias.time, "sleep", lambda s: None)
    monkeypatch.setattr(
        market_bias.instruments, "nearest_expiry_nifty_options",
        lambda k: {"by_type": {"CE": [], "PE": []}, "strikes_by_key": {}},
    )
    kite = FakeKite({})

    first = market_bias.compute_historical_bias_series(kite, day)
    calls_after_first = kite.calls
    second = market_bias.compute_historical_bias_series(kite, day)

    assert second is first  # same cached dict, not just equal
    assert kite.calls == calls_after_first  # no new historical_data calls on the second run
