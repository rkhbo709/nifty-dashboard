import datetime

import pytest

from app.services import market_overview


@pytest.fixture(autouse=True)
def _clean_prior_day_cache():
    market_overview._prior_day_cache.update({"date": None, "high": None, "low": None})
    yield
    market_overview._prior_day_cache.update({"date": None, "high": None, "low": None})


def _equity_quote(price, prev_close, high=None, low=None):
    ohlc = {"close": prev_close}
    if high is not None:
        ohlc["high"] = high
    if low is not None:
        ohlc["low"] = low
    return {"last_price": price, "ohlc": ohlc}


def _fake_cache(monkeypatch, **overrides):
    from app.config import NIFTY50_SYMBOLS, NIFTY_INDEX_KEY
    from app.services.market_data import SENSEX_KEY, VIX_KEY

    equity_quotes = {
        NIFTY_INDEX_KEY: _equity_quote(24380, 24300, high=24400, low=24250),
        SENSEX_KEY: _equity_quote(80100, 79900),
        VIX_KEY: _equity_quote(13.5, 14.0),
    }
    for i, symbol in enumerate(NIFTY50_SYMBOLS):
        equity_quotes[f"NSE:{symbol}"] = _equity_quote(100, 90 if i < 30 else 110)  # mostly advances

    option_meta = {
        "expiry": "2026-07-10",
        "strikes_by_key": {
            "NFO:CE1": {"strike": 24300, "lot_size": 75, "tradingsymbol": "CE1", "instrument_token": 1},
            "NFO:PE1": {"strike": 24300, "lot_size": 75, "tradingsymbol": "PE1", "instrument_token": 2},
            "NFO:CE2": {"strike": 24400, "lot_size": 75, "tradingsymbol": "CE2", "instrument_token": 3},
            "NFO:PE2": {"strike": 24400, "lot_size": 75, "tradingsymbol": "PE2", "instrument_token": 4},
        },
        "by_type": {"CE": ["NFO:CE1", "NFO:CE2"], "PE": ["NFO:PE1", "NFO:PE2"]},
    }
    option_quotes = {
        "NFO:CE1": {"last_price": 80.0, "oi": 5000},
        "NFO:PE1": {"last_price": 60.0, "oi": 4000},
        "NFO:CE2": {"last_price": 40.0, "oi": 3000},
        "NFO:PE2": {"last_price": 100.0, "oi": 2000},
    }

    cache = {
        "equity_quotes": equity_quotes,
        "wide_equity_quotes": {},
        "option_meta": option_meta,
        "option_quotes": option_quotes,
        "commodity_quotes": {"MCX:GOLD26AUGFUT": _equity_quote(72000, 71500), "MCX:CRUDEOIL26JULFUT": _equity_quote(6500, 6450)},
        "updated_at": 12345,
    }
    cache.update(overrides)
    monkeypatch.setattr(market_overview.market_data, "get_cache", lambda: cache)
    return cache


def test_build_overview_produces_all_sections(monkeypatch):
    _fake_cache(monkeypatch)
    monkeypatch.setattr(market_overview.instruments, "nifty_index_instrument_token", lambda kite: 999)
    mcx_tradingsymbols = {"GOLD": "GOLD26AUGFUT", "CRUDEOIL": "CRUDEOIL26JULFUT"}
    monkeypatch.setattr(
        market_overview.instruments, "current_mcx_future",
        lambda kite, name: {"tradingsymbol": mcx_tradingsymbols[name], "instrument_token": 1},
    )
    monkeypatch.setattr(
        market_overview.premium_exit, "fetch_day_candles",
        lambda kite, token, day, interval: [{"high": 24280, "low": 24150, "close": 24300}],
    )
    monkeypatch.setattr(market_overview.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 8, 10, 0))

    result = market_overview.build_overview(kite=object())

    assert result["nifty"]["last_price"] == 24380
    assert result["nifty"]["day_range"] == 24400 - 24250

    assert result["sentiment"] is not None
    assert result["sentiment"]["advances"] > 0

    assert result["sensex"]["last_price"] == 80100

    assert result["fear_greed"]["vix"] == 13.5

    assert result["commodities"]["GOLD"]["last_price"] == 72000
    assert result["commodities"]["CRUDEOIL"]["last_price"] == 6500

    assert result["pivot_points"] is not None
    assert result["pivot_points"]["pivot"] == (24280 + 24150 + 24300) / 3

    assert result["cpr"] is not None
    assert result["cpr"]["pivot"] == (24280 + 24150 + 24300) / 3
    assert result["cpr"]["tc"] >= result["cpr"]["bc"]

    assert result["prior_day"] == {"high": 24280, "low": 24150, "close": 24300}

    assert result["option_chain"] is not None
    assert result["option_chain"]["atm_strike"] == 24400  # nearest to spot 24380
    assert result["option_chain"]["max_pain"] is not None
    assert len(result["option_chain"]["top_oi_strikes"]) <= 3

    assert result["trend"] in ("Uptrend", "Downtrend")
    assert result["updated_at"] == 12345


def test_build_overview_handles_missing_sensex_and_commodities_gracefully(monkeypatch):
    _fake_cache(monkeypatch, commodity_quotes={})
    monkeypatch.setattr(market_overview.instruments, "nifty_index_instrument_token", lambda kite: None)
    monkeypatch.setattr(market_overview.instruments, "current_mcx_future", lambda kite, name: None)

    result = market_overview.build_overview(kite=object())

    assert result["sensex"] is not None  # sensex quote WAS present in the fake cache
    assert result["commodities"]["GOLD"] is None
    assert result["commodities"]["CRUDEOIL"] is None
    assert result["pivot_points"] is None  # no index token resolved -> no prior-day OHLC
    assert result["cpr"] is None
    assert result["prior_day"] is None


def test_build_overview_sensex_none_when_quote_missing(monkeypatch):
    cache = _fake_cache(monkeypatch)
    from app.services.market_data import SENSEX_KEY
    del cache["equity_quotes"][SENSEX_KEY]
    monkeypatch.setattr(market_overview.market_data, "get_cache", lambda: cache)
    monkeypatch.setattr(market_overview.instruments, "nifty_index_instrument_token", lambda kite: None)
    monkeypatch.setattr(market_overview.instruments, "current_mcx_future", lambda kite, name: None)

    result = market_overview.build_overview(kite=object())
    assert result["sensex"] is None
