import datetime

import pytest

from app.services import stoxkart_candles


@pytest.fixture(autouse=True)
def clean_state():
    stoxkart_candles._state.clear()
    yield


def _at(hour, minute, second=0):
    return datetime.datetime(2026, 9, 6, hour, minute, second)


def test_get_candles_empty_when_nothing_fed():
    assert stoxkart_candles.get_candles("1m") == []


def test_unsupported_timeframe_raises(monkeypatch):
    monkeypatch.setattr(stoxkart_candles.ist_time, "now_ist", lambda: _at(9, 20))
    with pytest.raises(ValueError, match="unsupported timeframe"):
        stoxkart_candles.update("7m", 24000.0, 1000)


def test_first_tick_seeds_bucket_without_finalizing(monkeypatch):
    monkeypatch.setattr(stoxkart_candles.ist_time, "now_ist", lambda: _at(9, 20, 5))
    stoxkart_candles.update("1m", 24000.0, 1000)
    assert stoxkart_candles.get_candles("1m") == []


def test_ticks_within_same_bucket_update_high_low_close(monkeypatch):
    monkeypatch.setattr(stoxkart_candles.ist_time, "now_ist", lambda: _at(9, 20, 5))
    stoxkart_candles.update("1m", 24000.0, 1000)
    monkeypatch.setattr(stoxkart_candles.ist_time, "now_ist", lambda: _at(9, 20, 20))
    stoxkart_candles.update("1m", 24010.0, 1050)
    monkeypatch.setattr(stoxkart_candles.ist_time, "now_ist", lambda: _at(9, 20, 40))
    stoxkart_candles.update("1m", 23990.0, 1100)

    # Still within the 9:20 bucket - nothing finalized yet.
    assert stoxkart_candles.get_candles("1m") == []


def test_crossing_bucket_boundary_finalizes_completed_candle(monkeypatch):
    monkeypatch.setattr(stoxkart_candles.ist_time, "now_ist", lambda: _at(9, 20, 5))
    stoxkart_candles.update("1m", 24000.0, 1000)  # open
    monkeypatch.setattr(stoxkart_candles.ist_time, "now_ist", lambda: _at(9, 20, 20))
    stoxkart_candles.update("1m", 24010.0, 1050)  # high
    monkeypatch.setattr(stoxkart_candles.ist_time, "now_ist", lambda: _at(9, 20, 40))
    stoxkart_candles.update("1m", 23990.0, 1100)  # low
    monkeypatch.setattr(stoxkart_candles.ist_time, "now_ist", lambda: _at(9, 21, 2))
    stoxkart_candles.update("1m", 24005.0, 1200)  # rolls into 9:21 bucket, closes 9:20 at 23990

    candles = stoxkart_candles.get_candles("1m")
    assert len(candles) == 1
    c = candles[0]
    assert c["date"] == _at(9, 20, 0)
    assert c["open"] == 24000.0
    assert c["high"] == 24010.0
    assert c["low"] == 23990.0
    assert c["close"] == 23990.0
    assert c["volume"] == 200  # 1200 (cum at first 9:21 tick) - 1000 (cum at bucket start)


def test_multiple_boundary_crossings_accumulate_candles(monkeypatch):
    for h, m, s, price, vol in [
        (9, 20, 0, 24000.0, 1000),
        (9, 21, 0, 24010.0, 1100),
        (9, 22, 0, 24020.0, 1200),
    ]:
        monkeypatch.setattr(stoxkart_candles.ist_time, "now_ist", lambda h=h, m=m, s=s: _at(h, m, s))
        stoxkart_candles.update("1m", price, vol)

    candles = stoxkart_candles.get_candles("1m")
    assert len(candles) == 2
    assert candles[0]["close"] == 24000.0
    assert candles[1]["close"] == 24010.0


def test_5m_timeframe_buckets_by_five_minutes(monkeypatch):
    monkeypatch.setattr(stoxkart_candles.ist_time, "now_ist", lambda: _at(9, 17, 0))
    stoxkart_candles.update("5m", 24000.0, 1000)
    monkeypatch.setattr(stoxkart_candles.ist_time, "now_ist", lambda: _at(9, 19, 0))
    stoxkart_candles.update("5m", 24050.0, 1100)  # still in [9:15, 9:20) bucket
    monkeypatch.setattr(stoxkart_candles.ist_time, "now_ist", lambda: _at(9, 21, 0))
    stoxkart_candles.update("5m", 24030.0, 1200)  # rolls into [9:20, 9:25) bucket

    candles = stoxkart_candles.get_candles("5m")
    assert len(candles) == 1
    assert candles[0]["date"] == _at(9, 15, 0)
    assert candles[0]["high"] == 24050.0


def test_new_day_resets_state(monkeypatch):
    monkeypatch.setattr(stoxkart_candles.ist_time, "now_ist", lambda: _at(9, 20, 0))
    stoxkart_candles.update("1m", 24000.0, 1000)
    monkeypatch.setattr(stoxkart_candles.ist_time, "now_ist", lambda: _at(9, 21, 0))
    stoxkart_candles.update("1m", 24010.0, 1100)
    assert len(stoxkart_candles.get_candles("1m")) == 1

    next_day = datetime.datetime(2026, 9, 7, 9, 20, 0)
    monkeypatch.setattr(stoxkart_candles.ist_time, "now_ist", lambda: next_day)
    stoxkart_candles.update("1m", 25000.0, 50)

    assert stoxkart_candles.get_candles("1m") == []  # stale candle wiped, fresh day started


def test_volume_never_negative_if_cumulative_counter_resets(monkeypatch):
    monkeypatch.setattr(stoxkart_candles.ist_time, "now_ist", lambda: _at(9, 20, 0))
    stoxkart_candles.update("1m", 24000.0, 5000)
    monkeypatch.setattr(stoxkart_candles.ist_time, "now_ist", lambda: _at(9, 21, 0))
    stoxkart_candles.update("1m", 24010.0, 10)  # cumulative counter went backwards somehow

    candles = stoxkart_candles.get_candles("1m")
    assert candles[0]["volume"] == 0
