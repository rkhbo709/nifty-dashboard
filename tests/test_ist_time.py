import datetime

from app import ist_time


def test_market_open_today_ist_is_915_on_todays_date(monkeypatch):
    monkeypatch.setattr(ist_time, "now_ist", lambda: datetime.datetime(2026, 1, 5, 11, 30))
    assert ist_time.market_open_today_ist() == datetime.datetime(2026, 1, 5, 9, 15)


def test_before_market_open_today_true_before_915(monkeypatch):
    monkeypatch.setattr(ist_time, "now_ist", lambda: datetime.datetime(2026, 1, 5, 1, 0))
    assert ist_time.before_market_open_today() is True


def test_before_market_open_today_false_after_915(monkeypatch):
    monkeypatch.setattr(ist_time, "now_ist", lambda: datetime.datetime(2026, 1, 5, 9, 16))
    assert ist_time.before_market_open_today() is False


def test_before_market_open_today_false_exactly_at_915(monkeypatch):
    monkeypatch.setattr(ist_time, "now_ist", lambda: datetime.datetime(2026, 1, 5, 9, 15))
    assert ist_time.before_market_open_today() is False
