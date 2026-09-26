import datetime

import pytest

from app.services import stoxkart_instruments


def _opt(expiry_date: str, option_type: str, strike_rupees: float, token: str, lot_size: str = "65"):
    return {
        "exchange": "NFO",
        "symbol": "NIFTY",
        "instrument_type": "OPTIDX",
        "option_type": option_type,
        "expiry_date": expiry_date,
        "strike_price": str(int(strike_rupees * 100)),
        "lot_size": lot_size,
        "token": token,
        "symbol_description": f"NIFTY_{expiry_date}_{strike_rupees}_{option_type}",
    }


def _fut(expiry_date: str, token: str, lot_size: str = "65"):
    return {
        "exchange": "NFO",
        "symbol": "NIFTY",
        "instrument_type": "FUTIDX",
        "option_type": "XX",
        "expiry_date": expiry_date,
        "strike_price": "-1",
        "lot_size": lot_size,
        "token": token,
        "symbol_description": f"NIFTY_FUT_{expiry_date}",
    }


WEEKLY_1 = "09-07-2026"   # Thursday, not the month's last -> weekly
MONTHLY = "30-07-2026"    # last Thursday of July 2026 -> monthly


@pytest.fixture(autouse=True)
def clean_cache(monkeypatch):
    stoxkart_instruments._nfo_dump_cache = None
    stoxkart_instruments._nfo_dump_cache_date = None
    stoxkart_instruments._nifty_option_instruments_cache = None
    stoxkart_instruments._nifty_option_instruments_cache_date = None
    stoxkart_instruments._future_cache = None
    stoxkart_instruments._future_cache_date = None
    monkeypatch.setattr(stoxkart_instruments.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 5, 10, 0))
    yield


def _mock_dump(monkeypatch, dump):
    monkeypatch.setattr(stoxkart_instruments.stoxkart_client, "get", lambda path: dump)


def test_parse_expiry():
    assert stoxkart_instruments._parse_expiry("09-07-2026") == datetime.date(2026, 7, 9)


def test_is_monthly_expiry():
    assert stoxkart_instruments._is_monthly_expiry(datetime.date(2026, 7, 30)) is True
    assert stoxkart_instruments._is_monthly_expiry(datetime.date(2026, 7, 9)) is False


def test_nearest_expiry_picks_earliest_upcoming_and_parses_strike_from_paise(monkeypatch):
    _mock_dump(monkeypatch, [
        _opt(WEEKLY_1, "CE", 24700, "1"), _opt(WEEKLY_1, "PE", 24600, "2"),
        _opt(MONTHLY, "CE", 24700, "3"), _opt(MONTHLY, "PE", 24600, "4"),
        {**_opt(WEEKLY_1, "CE", 1, "999"), "symbol": "BANKNIFTY"},
    ])

    result = stoxkart_instruments.nearest_expiry_nifty_options()

    assert result["expiry"] == "2026-07-09"
    assert result["expiry_type"] == "weekly"
    assert set(result["keys"]) == {"NFO:1", "NFO:2"}
    assert result["all_expiries"] == ["2026-07-09", "2026-07-30"]
    assert result["strikes_by_key"]["NFO:1"]["strike"] == 24700.0
    assert result["strikes_by_key"]["NFO:1"]["lot_size"] == 65
    assert result["by_type"]["CE"] == ["NFO:1"]
    assert result["by_type"]["PE"] == ["NFO:2"]


def test_nearest_expiry_min_days_rolls_forward(monkeypatch):
    monkeypatch.setattr(stoxkart_instruments.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 8, 10, 0))
    _mock_dump(monkeypatch, [
        _opt(WEEKLY_1, "CE", 24700, "1"), _opt(WEEKLY_1, "PE", 24600, "2"),
        _opt(MONTHLY, "CE", 24700, "3"), _opt(MONTHLY, "PE", 24600, "4"),
    ])

    result = stoxkart_instruments.nearest_expiry_nifty_options(min_days_to_expiry=1)

    assert result["expiry"] == "2026-07-30"


def test_nearest_expiry_returns_empty_chain_when_no_instruments(monkeypatch):
    _mock_dump(monkeypatch, [])
    result = stoxkart_instruments.nearest_expiry_nifty_options()
    assert result["expiry"] is None
    assert result["keys"] == []


def test_current_nifty_future_picks_nearest_upcoming(monkeypatch):
    _mock_dump(monkeypatch, [
        _fut("30-07-2026", "10"),
        _fut("27-08-2026", "11"),
        _fut("30-06-2026", "12"),  # already expired relative to mocked "now"
    ])

    result = stoxkart_instruments.current_nifty_future()

    assert result == {
        "token": "10", "symbol_description": "NIFTY_FUT_30-07-2026",
        "lot_size": 65, "expiry": "2026-07-30",
    }


def test_current_nifty_future_none_when_no_upcoming(monkeypatch):
    _mock_dump(monkeypatch, [_fut("30-06-2026", "12")])
    assert stoxkart_instruments.current_nifty_future() is None


def test_nifty_option_lot_size_found_and_missing(monkeypatch):
    _mock_dump(monkeypatch, [_opt(WEEKLY_1, "CE", 24700, "1", lot_size="65")])
    assert stoxkart_instruments.nifty_option_lot_size("1") == 65
    assert stoxkart_instruments.nifty_option_lot_size("nonexistent") is None


def test_dump_cached_per_day(monkeypatch):
    calls = []

    def fake_get(path):
        calls.append(path)
        return [_opt(WEEKLY_1, "CE", 24700, "1")]

    monkeypatch.setattr(stoxkart_instruments.stoxkart_client, "get", fake_get)

    stoxkart_instruments.nearest_expiry_nifty_options()
    stoxkart_instruments.current_nifty_future()
    stoxkart_instruments.nifty_option_lot_size("1")

    assert calls == ["/scrip-master/nfo"]
