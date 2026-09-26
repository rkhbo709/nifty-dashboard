import datetime

import pytest

from app.services import historical_breadth


class FakeKite:
    def __init__(self, candles_by_token):
        self.candles_by_token = candles_by_token
        self.historical_data_calls = 0

    def historical_data(self, token, from_dt, to_dt, interval):
        self.historical_data_calls += 1
        return self.candles_by_token.get(token, [])


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    historical_breadth._cache.clear()
    historical_breadth._locks.clear()
    monkeypatch.setattr(historical_breadth.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(
        historical_breadth.instruments,
        "nifty50_instrument_tokens",
        lambda kite: {"RELIANCE": 101, "TCS": 102},
    )
    yield


def make_candles(base_time, prices):
    return [
        {"date": base_time + datetime.timedelta(minutes=i), "close": price}
        for i, price in enumerate(prices)
    ]


def test_fetches_and_returns_closest_candle():
    now = datetime.datetime.now()
    kite = FakeKite({
        101: make_candles(now - datetime.timedelta(minutes=16), [2490.0, 2492.0, 2495.0]),
        102: make_candles(now - datetime.timedelta(minutes=16), [3450.0, 3448.0, 3440.0]),
    })

    prices = historical_breadth.get_reference_prices(kite, "15m", 15)

    assert set(prices.keys()) == {"RELIANCE", "TCS"}
    assert kite.historical_data_calls == 2


def test_result_is_cached_within_ttl():
    now = datetime.datetime.now()
    kite = FakeKite({
        101: make_candles(now, [2490.0]),
        102: make_candles(now, [3450.0]),
    })

    historical_breadth.get_reference_prices(kite, "15m", 15)
    assert kite.historical_data_calls == 2

    # Second call within TTL should hit the cache, not fetch again.
    historical_breadth.get_reference_prices(kite, "15m", 15)
    assert kite.historical_data_calls == 2


def test_cache_expires_after_ttl(monkeypatch):
    now = datetime.datetime.now()
    kite = FakeKite({
        101: make_candles(now, [2490.0]),
        102: make_candles(now, [3450.0]),
    })

    real_time = historical_breadth.time.time
    fake_now = [real_time()]
    monkeypatch.setattr(historical_breadth.time, "time", lambda: fake_now[0])

    historical_breadth.get_reference_prices(kite, "15m", 15)
    assert kite.historical_data_calls == 2

    fake_now[0] += historical_breadth.TTL_SECONDS + 1
    historical_breadth.get_reference_prices(kite, "15m", 15)
    assert kite.historical_data_calls == 4


def test_different_timeframes_cached_independently():
    now = datetime.datetime.now()
    kite = FakeKite({
        101: make_candles(now, [2490.0]),
        102: make_candles(now, [3450.0]),
    })

    historical_breadth.get_reference_prices(kite, "5m", 5)
    historical_breadth.get_reference_prices(kite, "15m", 15)
    assert kite.historical_data_calls == 4
