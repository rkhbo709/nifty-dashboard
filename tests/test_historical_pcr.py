import datetime

import pytest

from app.services import historical_pcr


class FakeKite:
    def __init__(self, candles_by_token):
        self.candles_by_token = candles_by_token
        self.historical_data_calls = 0

    def historical_data(self, token, from_dt, to_dt, interval, oi=False):
        self.historical_data_calls += 1
        return self.candles_by_token.get(token, [])


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    historical_pcr._cache.clear()
    historical_pcr._locks.clear()
    monkeypatch.setattr(historical_pcr.time, "sleep", lambda seconds: None)
    yield


def make_candles(base_time, ois):
    return [
        {"date": base_time + datetime.timedelta(minutes=i), "oi": oi}
        for i, oi in enumerate(ois)
    ]


def test_fetches_and_returns_closest_candle_oi():
    now = datetime.datetime.now()
    kite = FakeKite({
        10: make_candles(now - datetime.timedelta(minutes=16), [480000, 490000, 500000]),
        11: make_candles(now - datetime.timedelta(minutes=16), [700000, 690000, 650000]),
    })

    oi = historical_pcr.get_reference_oi(kite, "15m", 15, [10, 11])

    assert set(oi.keys()) == {10, 11}
    assert kite.historical_data_calls == 2


def test_result_is_cached_within_ttl():
    now = datetime.datetime.now()
    kite = FakeKite({10: make_candles(now, [480000]), 11: make_candles(now, [700000])})

    historical_pcr.get_reference_oi(kite, "15m", 15, [10, 11])
    assert kite.historical_data_calls == 2

    historical_pcr.get_reference_oi(kite, "15m", 15, [10, 11])
    assert kite.historical_data_calls == 2


def test_cache_expires_after_ttl(monkeypatch):
    now = datetime.datetime.now()
    kite = FakeKite({10: make_candles(now, [480000]), 11: make_candles(now, [700000])})

    real_time = historical_pcr.time.time
    fake_now = [real_time()]
    monkeypatch.setattr(historical_pcr.time, "time", lambda: fake_now[0])

    historical_pcr.get_reference_oi(kite, "15m", 15, [10, 11])
    assert kite.historical_data_calls == 2

    fake_now[0] += historical_pcr.TTL_SECONDS + 1
    historical_pcr.get_reference_oi(kite, "15m", 15, [10, 11])
    assert kite.historical_data_calls == 4


def test_different_timeframes_cached_independently():
    now = datetime.datetime.now()
    kite = FakeKite({10: make_candles(now, [480000]), 11: make_candles(now, [700000])})

    historical_pcr.get_reference_oi(kite, "5m", 5, [10, 11])
    historical_pcr.get_reference_oi(kite, "15m", 15, [10, 11])
    assert kite.historical_data_calls == 4
