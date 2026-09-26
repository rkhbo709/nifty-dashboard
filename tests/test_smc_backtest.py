import datetime

import pytest

from app.services import smc_backtest

DAY = datetime.date(2026, 1, 5)  # a Monday


def candle(hh, mm, high, low, close, day=DAY, volume=1000, open=None):
    return {
        "date": datetime.datetime.combine(day, datetime.time(hh, mm)),
        "open": close if open is None else open,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }


class FakeKite:
    """candles_by_token: {instrument_token: [candles]} - returned as-is
    regardless of the requested date range, since these tests care about
    what range/instrument was REQUESTED (asserted via a wrapped
    historical_data that records calls), not about simulating real
    date-filtered storage."""
    def __init__(self, candles_by_token):
        self.candles_by_token = candles_by_token
        self.calls = []

    def historical_data(self, token, from_dt, to_dt, interval):
        self.calls.append({"token": token, "from_dt": from_dt, "to_dt": to_dt, "interval": interval})
        return self.candles_by_token.get(token, [])


# --- _fetch_range_candles ---

def test_fetch_range_candles_spans_from_open_to_close():
    kite = FakeKite({111: [candle(9, 15, 100, 100, 100)]})
    from_day = DAY - datetime.timedelta(days=10)

    smc_backtest._fetch_range_candles(kite, 111, from_day, DAY, "15minute")

    assert kite.calls[0]["from_dt"] == datetime.datetime.combine(from_day, datetime.time(9, 15))
    assert kite.calls[0]["to_dt"] == datetime.datetime.combine(DAY, datetime.time(15, 30))
    assert kite.calls[0]["token"] == 111
    assert kite.calls[0]["interval"] == "15minute"


def test_fetch_range_candles_returns_empty_on_fetch_failure():
    class FailingKite:
        def historical_data(self, *a, **k):
            raise RuntimeError("kite down")

    result = smc_backtest._fetch_range_candles(FailingKite(), 111, DAY, DAY, "15minute")
    assert result == []


# --- _prior_day_high_low_from_range ---

def test_prior_day_high_low_from_range_slices_the_correct_day():
    prev_day = DAY - datetime.timedelta(days=1)
    bias_candles = [
        candle(9, 15, 100, 90, 95, day=prev_day),
        candle(9, 20, 110, 95, 105, day=prev_day),  # highest high / not the lowest low
        candle(9, 15, 200, 190, 195, day=DAY),  # today - must be excluded
    ]
    high, low = smc_backtest._prior_day_high_low_from_range(bias_candles, prev_day)
    assert high == 110
    assert low == 90


def test_prior_day_high_low_from_range_none_when_day_absent():
    bias_candles = [candle(9, 15, 200, 190, 195, day=DAY)]
    high, low = smc_backtest._prior_day_high_low_from_range(bias_candles, DAY - datetime.timedelta(days=1))
    assert high is None
    assert low is None


# --- run_backtest / get_day_chart_data: index instrument + range fetch wiring ---

def test_run_backtest_raises_without_index_instrument(monkeypatch):
    monkeypatch.setattr(smc_backtest, "_nifty_index_instrument", lambda kite: None)
    with pytest.raises(RuntimeError, match="could not resolve"):
        smc_backtest.run_backtest(FakeKite({}), "15m", "5m", days=5)


def test_run_backtest_fetches_bias_candles_over_the_full_lookback_window(monkeypatch):
    monkeypatch.setattr(smc_backtest, "_nifty_index_instrument", lambda kite: {"instrument_token": 999})
    monkeypatch.setattr(
        smc_backtest.instruments, "nearest_expiry_nifty_options",
        lambda kite, **kwargs: {"expiry": "2026-01-10", "expiry_type": "weekly", "by_type": {}, "strikes_by_key": {}},
    )
    monkeypatch.setattr(smc_backtest.time, "sleep", lambda seconds: None)

    range_calls = []

    def fake_fetch_range(kite, token, from_day, to_day, interval):
        range_calls.append({"token": token, "from_day": from_day, "to_day": to_day})
        return []  # < 3 candles - loop moves on without needing the rest of the pipeline mocked

    monkeypatch.setattr(smc_backtest, "_fetch_range_candles", fake_fetch_range)
    monkeypatch.setattr(smc_backtest, "_fetch_day_candles", lambda kite, token, day, interval: [])

    class FixedDate(datetime.date):
        @classmethod
        def today(cls):
            return DAY + datetime.timedelta(days=1)  # a Tuesday, so a 1-day lookback hits DAY exactly

    monkeypatch.setattr(smc_backtest.datetime, "date", FixedDate)

    smc_backtest.run_backtest(FakeKite({}), "15m", "5m", days=1)

    assert len(range_calls) == 1
    assert range_calls[0]["token"] == 999
    assert range_calls[0]["to_day"] == DAY
    assert range_calls[0]["from_day"] == DAY - datetime.timedelta(days=smc_backtest.SMC_BIAS_LOOKBACK_DAYS)


def test_get_day_chart_data_raises_without_index_instrument(monkeypatch):
    monkeypatch.setattr(smc_backtest, "_nifty_index_instrument", lambda kite: None)
    with pytest.raises(RuntimeError, match="could not resolve"):
        smc_backtest.get_day_chart_data(FakeKite({}), DAY.isoformat(), "15m", "5m")


def test_get_day_chart_data_fetches_bias_candles_over_the_full_lookback_window(monkeypatch):
    monkeypatch.setattr(smc_backtest, "_nifty_index_instrument", lambda kite: {"instrument_token": 999})

    range_calls = []

    def fake_fetch_range(kite, token, from_day, to_day, interval):
        range_calls.append({"token": token, "from_day": from_day, "to_day": to_day})
        return []

    monkeypatch.setattr(smc_backtest, "_fetch_range_candles", fake_fetch_range)
    monkeypatch.setattr(smc_backtest, "_fetch_day_candles", lambda kite, token, day, interval: [])

    smc_backtest.get_day_chart_data(FakeKite({}), DAY.isoformat(), "15m", "5m")

    assert len(range_calls) == 1
    assert range_calls[0]["token"] == 999
    assert range_calls[0]["to_day"] == DAY
    assert range_calls[0]["from_day"] == DAY - datetime.timedelta(days=smc_backtest.SMC_BIAS_LOOKBACK_DAYS)
