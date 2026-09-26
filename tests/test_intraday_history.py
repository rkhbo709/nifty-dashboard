import datetime

import pytest

from app.services import intraday_history


@pytest.fixture(autouse=True)
def _reset_minute_accumulator():
    # _current_minute_key/_minute_ohlc are module-level (shared across
    # sub-minute ticks in production) - reset before every test so one
    # test's accumulator state can never leak into the next.
    intraday_history._current_minute_key = None
    intraday_history._minute_ohlc = None
    yield


def _equity_quote(price, prev_close):
    return {"last_price": price, "ohlc": {"close": prev_close}}


def _take_sample_across_two_ticks(monkeypatch, cache, minute=30):
    """Seeds the accumulator on one tick, then ticks again a minute later to
    finalize+persist it - the minimum needed for take_sample() to actually
    write anything now that a completed candle needs two clock minutes to
    observe the boundary (see module docstring)."""
    monkeypatch.setattr(intraday_history.market_data, "get_cache", lambda: cache)
    monkeypatch.setattr(intraday_history.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 6, 10, minute))
    intraday_history.take_sample()
    monkeypatch.setattr(intraday_history.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 6, 10, minute + 1))
    intraday_history.take_sample()


def _option_meta(expiry="2026-07-09"):
    return {
        "expiry": expiry,
        "keys": ["NFO:NIFTY24700CE", "NFO:NIFTY24800CE", "NFO:NIFTY24600PE", "NFO:NIFTY24500PE"],
        "by_type": {
            "CE": ["NFO:NIFTY24700CE", "NFO:NIFTY24800CE"],
            "PE": ["NFO:NIFTY24600PE", "NFO:NIFTY24500PE"],
        },
        "strikes_by_key": {
            "NFO:NIFTY24700CE": {"strike": 24700},
            "NFO:NIFTY24800CE": {"strike": 24800},
            "NFO:NIFTY24600PE": {"strike": 24600},
            "NFO:NIFTY24500PE": {"strike": 24500},
        },
    }


def test_max_oi_picks_highest_oi_key():
    option_quotes = {
        "NFO:NIFTY24700CE": {"oi": 1000},
        "NFO:NIFTY24800CE": {"oi": 5000},
    }
    meta = _option_meta()
    result = intraday_history._max_oi(option_quotes, meta, meta["by_type"]["CE"])
    assert result == {"strike": 24800, "oi": 5000}


def test_max_oi_returns_none_when_no_quotes_for_keys():
    assert intraday_history._max_oi({}, _option_meta(), ["NFO:NIFTY24700CE"]) is None


def test_in_market_hours(monkeypatch):
    monkeypatch.setattr(intraday_history.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 6, 11, 0))
    assert intraday_history._in_market_hours() is True

    monkeypatch.setattr(intraday_history.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 6, 8, 0))
    assert intraday_history._in_market_hours() is False

    monkeypatch.setattr(intraday_history.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 6, 15, 45))
    assert intraday_history._in_market_hours() is False


def test_take_sample_logs_breadth_pcr_and_max_oi(monkeypatch):
    from app.config import NIFTY50_SYMBOLS, NIFTY_INDEX_KEY
    from app.index_constituents import NIFTY500_SYMBOLS

    equity_quotes = {NIFTY_INDEX_KEY: _equity_quote(24750, 24700)}
    equity_quotes[intraday_history.VIX_KEY] = _equity_quote(13.45, 13.0)
    for i, symbol in enumerate(NIFTY50_SYMBOLS):
        # Alternate advances/declines so breadth_calc has something to count.
        equity_quotes[f"NSE:{symbol}"] = _equity_quote(100, 100 - 1 if i % 2 == 0 else 101)

    wide_equity_quotes = {}
    for i, symbol in enumerate(NIFTY500_SYMBOLS):
        # All advancing, so the n500 counts are trivially distinguishable
        # from the deliberately-mixed NIFTY 50 ones above.
        wide_equity_quotes[f"NSE:{symbol}"] = _equity_quote(100, 99)

    option_quotes = {
        "NFO:NIFTY24700CE": {"oi": 1000},
        "NFO:NIFTY24800CE": {"oi": 5000},
        "NFO:NIFTY24600PE": {"oi": 9000},
        "NFO:NIFTY24500PE": {"oi": 2000},
    }
    option_meta = _option_meta()
    # Same expiry for both - the common case (nearest overall == nearest weekly).
    cache = {
        "equity_quotes": equity_quotes,
        "wide_equity_quotes": wide_equity_quotes,
        "option_quotes": option_quotes,
        "option_meta": option_meta,
        "weekly_option_quotes": option_quotes,
        "weekly_option_meta": option_meta,
    }
    monkeypatch.setattr(intraday_history.market_data, "get_cache", lambda: cache)

    logged = {}

    def fake_log(ist_date, sample):
        logged["ist_date"] = ist_date
        logged["sample"] = sample

    monkeypatch.setattr(intraday_history.state_store, "log_intraday_sample", fake_log)

    # First tick seeds the 10:30 minute's accumulator (no write yet - see
    # module docstring); the second tick, once the clock rolls into 10:31,
    # is what finalizes and persists 10:30's completed candle.
    monkeypatch.setattr(intraday_history.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 6, 10, 30))
    intraday_history.take_sample()
    assert logged == {}

    monkeypatch.setattr(intraday_history.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 6, 10, 31))
    intraday_history.take_sample()

    assert logged["ist_date"] == "2026-07-06"
    sample = logged["sample"]
    assert sample["time"] == "10:30"
    assert sample["nifty_spot_open"] == 24750
    assert sample["nifty_spot_high"] == 24750
    assert sample["nifty_spot_low"] == 24750
    assert sample["nifty_spot_close"] == 24750
    assert sample["advances"] + sample["declines"] == len(NIFTY50_SYMBOLS)
    assert sample["n500_advances"] == len(NIFTY500_SYMBOLS)
    assert sample["n500_declines"] == 0
    assert sample["pcr"] == (9000 + 2000) / (1000 + 5000)
    assert sample["total_call_oi"] == 1000 + 5000
    assert sample["total_put_oi"] == 9000 + 2000
    assert sample["weekly_expiry"] == "2026-07-09"
    assert sample["max_call_oi_strike"] == 24800
    assert sample["max_call_oi"] == 5000
    assert sample["max_put_oi_strike"] == 24600
    assert sample["max_put_oi"] == 9000
    assert sample["vix"] == 13.45


def test_take_sample_accumulates_a_real_high_low_across_sub_minute_ticks(monkeypatch):
    from app.config import NIFTY50_SYMBOLS, NIFTY_INDEX_KEY

    def _cache_at(spot):
        equity_quotes = {NIFTY_INDEX_KEY: _equity_quote(spot, spot - 10)}
        for symbol in NIFTY50_SYMBOLS:
            equity_quotes[f"NSE:{symbol}"] = _equity_quote(100, 99)
        return {
            "equity_quotes": equity_quotes, "wide_equity_quotes": {}, "option_quotes": {}, "option_meta": {"keys": []},
            "weekly_option_quotes": {}, "weekly_option_meta": {"keys": []},
        }

    logged = {}
    monkeypatch.setattr(
        intraday_history.state_store, "log_intraday_sample",
        lambda ist_date, sample: logged.update(sample),
    )

    # Three sub-minute ticks within the same clock minute (10:30): opens at
    # 24700, dips to 24690, rallies to 24720, and is at 24710 by the time the
    # minute completes - open/high/low/close should reflect the whole path,
    # not just the last reading.
    for spot, minute in [(24700, 30), (24690, 30), (24720, 30), (24710, 31)]:
        monkeypatch.setattr(intraday_history.market_data, "get_cache", lambda spot=spot: _cache_at(spot))
        monkeypatch.setattr(intraday_history.ist_time, "now_ist", lambda minute=minute: datetime.datetime(2026, 7, 6, 10, minute))
        intraday_history.take_sample()

    assert logged["time"] == "10:30"
    assert logged["nifty_spot_open"] == 24700
    assert logged["nifty_spot_high"] == 24720
    assert logged["nifty_spot_low"] == 24690
    assert logged["nifty_spot_close"] == 24720  # last tick still inside the 10:30 minute


def test_take_sample_uses_weekly_chain_for_max_oi_not_nearest(monkeypatch):
    """When the nearest expiry overall is a monthly contract (a stretch with
    no dedicated weekly listed, or expiry week itself with a different OI
    picture already fetched), max Call/Put OI must come from the weekly
    chain, not whatever "nearest expiry" resolved to."""
    from app.config import NIFTY50_SYMBOLS, NIFTY_INDEX_KEY

    equity_quotes = {NIFTY_INDEX_KEY: _equity_quote(24750, 24700)}
    for symbol in NIFTY50_SYMBOLS:
        equity_quotes[f"NSE:{symbol}"] = _equity_quote(100, 99)

    nearest_meta = _option_meta(expiry="2026-07-30")  # monthly
    nearest_quotes = {
        "NFO:NIFTY24700CE": {"oi": 111}, "NFO:NIFTY24800CE": {"oi": 222},
        "NFO:NIFTY24600PE": {"oi": 333}, "NFO:NIFTY24500PE": {"oi": 444},
    }
    weekly_meta = _option_meta(expiry="2026-07-09")  # actual nearest weekly
    weekly_quotes = {
        "NFO:NIFTY24700CE": {"oi": 1000}, "NFO:NIFTY24800CE": {"oi": 5000},
        "NFO:NIFTY24600PE": {"oi": 9000}, "NFO:NIFTY24500PE": {"oi": 2000},
    }
    cache = {
        "equity_quotes": equity_quotes,
        "wide_equity_quotes": {},
        "option_quotes": nearest_quotes,
        "option_meta": nearest_meta,
        "weekly_option_quotes": weekly_quotes,
        "weekly_option_meta": weekly_meta,
    }
    logged = {}
    monkeypatch.setattr(
        intraday_history.state_store, "log_intraday_sample",
        lambda ist_date, sample: logged.update(sample),
    )

    _take_sample_across_two_ticks(monkeypatch, cache)

    assert logged["weekly_expiry"] == "2026-07-09"
    assert logged["max_call_oi_strike"] == 24800
    assert logged["max_call_oi"] == 5000
    assert logged["max_put_oi_strike"] == 24600
    assert logged["max_put_oi"] == 9000
    # PCR still comes from the "nearest overall" chain, unaffected.
    assert logged["pcr"] == (333 + 444) / (111 + 222)


def test_take_sample_skips_when_no_equity_quotes(monkeypatch):
    cache = {
        "equity_quotes": {}, "wide_equity_quotes": {}, "option_quotes": {}, "option_meta": {},
        "weekly_option_quotes": {}, "weekly_option_meta": {},
    }
    monkeypatch.setattr(intraday_history.market_data, "get_cache", lambda: cache)

    calls = []
    monkeypatch.setattr(intraday_history.state_store, "log_intraday_sample", lambda *a: calls.append(a))

    intraday_history.take_sample()
    assert calls == []


def test_take_sample_handles_missing_option_chain(monkeypatch):
    from app.config import NIFTY50_SYMBOLS, NIFTY_INDEX_KEY

    equity_quotes = {NIFTY_INDEX_KEY: _equity_quote(24750, 24700)}
    for symbol in NIFTY50_SYMBOLS:
        equity_quotes[f"NSE:{symbol}"] = _equity_quote(100, 99)

    cache = {
        "equity_quotes": equity_quotes, "wide_equity_quotes": {}, "option_quotes": {}, "option_meta": {"keys": []},
        "weekly_option_quotes": {}, "weekly_option_meta": {"keys": []},
    }

    logged = {}
    monkeypatch.setattr(
        intraday_history.state_store, "log_intraday_sample",
        lambda ist_date, sample: logged.update(sample),
    )

    _take_sample_across_two_ticks(monkeypatch, cache)
    assert logged["nifty_spot_close"] == 24750
    assert logged["pcr"] is None
    assert logged["total_call_oi"] is None
    assert logged["total_put_oi"] is None
    assert logged["max_call_oi_strike"] is None
    assert logged["max_put_oi_strike"] is None
    assert logged["n500_advances"] is None
    assert logged["n500_declines"] is None
