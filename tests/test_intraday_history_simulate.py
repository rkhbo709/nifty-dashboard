import datetime

import pytest

from app.services import intraday_history_simulate as sim

FUTURE_TOKEN = 999


class FakeKite:
    def __init__(self, candles_by_token_and_day):
        self.candles_by_token_and_day = candles_by_token_and_day
        self.calls = []

    def historical_data(self, token, from_dt, to_dt, interval, oi=False):
        self.calls.append((token, from_dt.date(), interval, oi))
        return self.candles_by_token_and_day.get((token, from_dt.date()), [])


def _candle(day, hh, mm, close, oi=None, open=None, high=None, low=None):
    c = {
        "date": datetime.datetime(day.year, day.month, day.day, hh, mm),
        "open": close if open is None else open,
        "high": close if high is None else high,
        "low": close if low is None else low,
        "close": close,
    }
    if oi is not None:
        c["oi"] = oi
    return c


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(sim.time, "sleep", lambda s: None)
    # A fixed "today" (Monday) so weekend-skipping in _find_recent_trading_day
    # is deterministic across test runs.
    monkeypatch.setattr(sim.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 6, 10, 0))
    yield


def test_find_recent_trading_day_skips_weekends():
    friday = datetime.date(2026, 7, 3)  # 3 calendar days before the fixed "today"
    kite = FakeKite({
        (FUTURE_TOKEN, friday): [_candle(friday, 9, 15, 100), _candle(friday, 9, 16, 101)],
    })
    day = sim._find_recent_trading_day(kite, FUTURE_TOKEN)
    assert day == friday
    # Saturday/Sunday should have been skipped without a historical_data call.
    assert all(call[1] != datetime.date(2026, 7, 4) for call in kite.calls)
    assert all(call[1] != datetime.date(2026, 7, 5) for call in kite.calls)


def test_find_recent_trading_day_returns_none_when_nothing_found():
    assert sim._find_recent_trading_day(FakeKite({}), FUTURE_TOKEN) is None


def test_simulate_recent_day_raises_without_future(monkeypatch):
    monkeypatch.setattr(sim.instruments, "current_nifty_future", lambda k: None)
    with pytest.raises(RuntimeError):
        sim.simulate_recent_day(FakeKite({}))


def test_simulate_recent_day_raises_when_no_trading_day_found(monkeypatch):
    monkeypatch.setattr(sim.instruments, "current_nifty_future", lambda k: {"instrument_token": FUTURE_TOKEN})
    with pytest.raises(RuntimeError):
        sim.simulate_recent_day(FakeKite({}))


def _option_meta(expiry):
    return {
        "expiry": expiry,
        "by_type": {
            "CE": ["NFO:NIFTY24700CE", "NFO:NIFTY24800CE"],
            "PE": ["NFO:NIFTY24600PE", "NFO:NIFTY24500PE"],
        },
        "strikes_by_key": {
            "NFO:NIFTY24700CE": {"strike": 24700, "instrument_token": 701},
            "NFO:NIFTY24800CE": {"strike": 24800, "instrument_token": 702},
            "NFO:NIFTY24600PE": {"strike": 24600, "instrument_token": 601},
            "NFO:NIFTY24500PE": {"strike": 24500, "instrument_token": 602},
        },
    }


def test_simulate_recent_day_computes_samples(monkeypatch):
    friday = datetime.date(2026, 7, 3)

    monkeypatch.setattr(sim.instruments, "current_nifty_future", lambda k: {"instrument_token": FUTURE_TOKEN})
    monkeypatch.setattr(sim.instruments, "nifty_index_instrument_token", lambda k: 500)
    monkeypatch.setattr(
        sim.instruments, "nifty50_instrument_tokens",
        lambda k: {"RELIANCE": 101, "TCS": 102},
    )
    option_meta = _option_meta("2026-07-10")
    monkeypatch.setattr(sim.instruments, "nearest_expiry_nifty_options", lambda k: option_meta)
    monkeypatch.setattr(sim.instruments, "nearest_weekly_expiry_nifty_options", lambda k: option_meta)

    candles = {
        (FUTURE_TOKEN, friday): [_candle(friday, 9, 15, 100), _candle(friday, 9, 16, 101)],
        (500, friday): [
            _candle(friday, 9, 15, 24500, open=24490, high=24505, low=24485),
            _candle(friday, 9, 16, 24510, open=24500, high=24515, low=24498),
        ],
        (101, friday): [_candle(friday, 9, 15, 100), _candle(friday, 9, 16, 105)],  # advances
        (102, friday): [_candle(friday, 9, 15, 200), _candle(friday, 9, 16, 195)],  # declines
        (701, friday): [_candle(friday, 9, 15, 1000, oi=1000), _candle(friday, 9, 16, 1000, oi=1200)],
        (702, friday): [_candle(friday, 9, 15, 1000, oi=5000), _candle(friday, 9, 16, 1000, oi=5100)],
        (601, friday): [_candle(friday, 9, 15, 1000, oi=9000), _candle(friday, 9, 16, 1000, oi=8900)],
        (602, friday): [_candle(friday, 9, 15, 1000, oi=2000), _candle(friday, 9, 16, 1000, oi=2000)],
    }
    kite = FakeKite(candles)

    result = sim.simulate_recent_day(kite)

    assert result["date"] == friday.isoformat()
    samples = result["samples"]
    assert [s["time"] for s in samples] == ["09:15", "09:16"]

    first = samples[0]
    assert first["nifty_spot_open"] == 24490
    assert first["nifty_spot_high"] == 24505
    assert first["nifty_spot_low"] == 24485
    assert first["nifty_spot_close"] == 24500
    assert first["unchanged"] == 2  # first minute is its own reference close
    assert first["weekly_expiry"] == "2026-07-10"
    assert first["max_call_oi_strike"] == 24800
    assert first["max_call_oi"] == 5000
    assert first["max_put_oi_strike"] == 24600
    assert first["max_put_oi"] == 9000
    assert first["pcr"] == (9000 + 2000) / (1000 + 5000)
    assert first["total_call_oi"] == 1000 + 5000
    assert first["total_put_oi"] == 9000 + 2000

    second = samples[1]
    assert second["nifty_spot_close"] == 24510
    assert second["advances"] == 1  # RELIANCE 105 > 100 reference
    assert second["declines"] == 1  # TCS 195 < 200 reference
    assert second["max_call_oi_strike"] == 24800
    assert second["max_call_oi"] == 5100
    assert second["max_put_oi_strike"] == 24600
    assert second["max_put_oi"] == 8900
    assert second["total_call_oi"] == 1200 + 5100
    assert second["total_put_oi"] == 8900 + 2000


def test_simulate_recent_day_uses_weekly_chain_for_max_oi_not_nearest(monkeypatch):
    friday = datetime.date(2026, 7, 3)

    monkeypatch.setattr(sim.instruments, "current_nifty_future", lambda k: {"instrument_token": FUTURE_TOKEN})
    monkeypatch.setattr(sim.instruments, "nifty_index_instrument_token", lambda k: None)
    monkeypatch.setattr(sim.instruments, "nifty50_instrument_tokens", lambda k: {"RELIANCE": 101})

    nearest_meta = {
        "expiry": "2026-07-30",
        "by_type": {"CE": ["NFO:NEAR_CE"], "PE": ["NFO:NEAR_PE"]},
        "strikes_by_key": {
            "NFO:NEAR_CE": {"strike": 25000, "instrument_token": 801},
            "NFO:NEAR_PE": {"strike": 24000, "instrument_token": 802},
        },
    }
    weekly_meta = {
        "expiry": "2026-07-10",
        "by_type": {"CE": ["NFO:WEEK_CE"], "PE": ["NFO:WEEK_PE"]},
        "strikes_by_key": {
            "NFO:WEEK_CE": {"strike": 24800, "instrument_token": 901},
            "NFO:WEEK_PE": {"strike": 24600, "instrument_token": 902},
        },
    }
    monkeypatch.setattr(sim.instruments, "nearest_expiry_nifty_options", lambda k: nearest_meta)
    monkeypatch.setattr(sim.instruments, "nearest_weekly_expiry_nifty_options", lambda k: weekly_meta)

    candles = {
        (FUTURE_TOKEN, friday): [_candle(friday, 9, 15, 100), _candle(friday, 9, 16, 101)],
        (101, friday): [_candle(friday, 9, 15, 100)],
        (801, friday): [_candle(friday, 9, 15, 1, oi=111)],
        (802, friday): [_candle(friday, 9, 15, 1, oi=222)],
        (901, friday): [_candle(friday, 9, 15, 1, oi=5000)],
        (902, friday): [_candle(friday, 9, 15, 1, oi=9000)],
    }
    kite = FakeKite(candles)

    result = sim.simulate_recent_day(kite)
    sample = result["samples"][0]

    assert sample["weekly_expiry"] == "2026-07-10"
    assert sample["max_call_oi_strike"] == 24800
    assert sample["max_call_oi"] == 5000
    assert sample["max_put_oi_strike"] == 24600
    assert sample["max_put_oi"] == 9000
    # PCR still comes from the nearest-overall chain (111/222), unaffected.
    assert sample["pcr"] == 222 / 111
