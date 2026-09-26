import datetime

import pytest

from app.services import straddle_backtest

DAY = datetime.date(2026, 1, 5)  # a Monday
EOD = datetime.time(15, 15)


def candle(hh, mm, close):
    return {"date": datetime.datetime.combine(DAY, datetime.time(hh, mm)), "close": close}


def opt_candle(hh, mm, price):
    return {"date": datetime.datetime.combine(DAY, datetime.time(hh, mm)), "high": price, "low": price, "close": price}


STRIKES_BY_KEY = {
    "NFO:CE24000": {"strike": 24000, "lot_size": 75, "tradingsymbol": "CE24000", "instrument_token": 1},
    "NFO:PE24000": {"strike": 24000, "lot_size": 75, "tradingsymbol": "PE24000", "instrument_token": 2},
    "NFO:CE24100": {"strike": 24100, "lot_size": 75, "tradingsymbol": "CE24100", "instrument_token": 3},
    "NFO:PE24100": {"strike": 24100, "lot_size": 75, "tradingsymbol": "PE24100", "instrument_token": 4},
}
CE_KEYS = ["NFO:CE24000", "NFO:CE24100"]
PE_KEYS = ["NFO:PE24000", "NFO:PE24100"]


# --- _simulate_day (generic, driven by a select_fn) ---

def test_simulate_day_squares_off_at_eod_with_straddle_select_fn():
    future_candles = [candle(9, 15, 24000), candle(9, 20, 24000), candle(15, 15, 24000)]
    price_lookups = {
        "NFO:CE24000": straddle_backtest._price_lookup(
            [opt_candle(9, 15, 50), opt_candle(9, 20, 50), opt_candle(15, 15, 50)]
        ),
        "NFO:PE24000": straddle_backtest._price_lookup(
            [opt_candle(9, 15, 45), opt_candle(9, 20, 45), opt_candle(15, 15, 45)]
        ),
    }
    select_fn = straddle_backtest._straddle_select_fn(["NFO:CE24000"], ["NFO:PE24000"], STRIKES_BY_KEY)

    legs = straddle_backtest._simulate_day(future_candles, price_lookups, select_fn, T=0.02, eod=EOD)

    assert len(legs) == 1
    assert legs[0]["entry_credit"] == 95
    assert legs[0]["exit_cost"] == 95
    assert legs[0]["points"] == 0
    assert legs[0]["reason"] == "eod_squareoff"


def test_simulate_day_stops_immediately_on_hard_stop_loss():
    future_candles = [candle(9, 15, 24000), candle(9, 20, 24000), candle(15, 15, 24000)]
    price_lookups = {
        "NFO:CE24000": straddle_backtest._price_lookup(
            [opt_candle(9, 15, 50), opt_candle(9, 20, 150), opt_candle(15, 15, 150)]
        ),
        "NFO:PE24000": straddle_backtest._price_lookup(
            [opt_candle(9, 15, 45), opt_candle(9, 20, 45), opt_candle(15, 15, 45)]
        ),
    }
    select_fn = straddle_backtest._straddle_select_fn(["NFO:CE24000"], ["NFO:PE24000"], STRIKES_BY_KEY)
    # entry_credit = 95; at 9:20, cost = 150+45 = 195 >= 190 (2.0x) -> hard stop.

    legs = straddle_backtest._simulate_day(future_candles, price_lookups, select_fn, T=0.02, eod=EOD)

    assert len(legs) == 1
    assert legs[0]["reason"] == "stop_loss"
    assert legs[0]["exit_cost"] == 195
    assert legs[0]["points"] == 95 - 195


def test_simulate_day_rolls_to_new_atm_strike_then_squares_off():
    future_candles = [
        candle(9, 15, 24000),
        candle(9, 20, 24000),
        candle(9, 25, 24090),  # big move - triggers the roll
        candle(9, 30, 24090),
        candle(15, 15, 24090),
    ]
    price_lookups = {
        "NFO:CE24000": straddle_backtest._price_lookup([
            opt_candle(9, 15, 50), opt_candle(9, 20, 50), opt_candle(9, 25, 70),
        ]),
        "NFO:PE24000": straddle_backtest._price_lookup([
            opt_candle(9, 15, 45), opt_candle(9, 20, 45), opt_candle(9, 25, 45),
        ]),
        "NFO:CE24100": straddle_backtest._price_lookup([
            opt_candle(9, 25, 30), opt_candle(9, 30, 32), opt_candle(15, 15, 35),
        ]),
        "NFO:PE24100": straddle_backtest._price_lookup([
            opt_candle(9, 25, 55), opt_candle(9, 30, 50), opt_candle(15, 15, 48),
        ]),
    }
    select_fn = straddle_backtest._straddle_select_fn(CE_KEYS, PE_KEYS, STRIKES_BY_KEY)
    # Leg 1: entry_credit(24000) = 50+45 = 95. At 9:25, cost = 70+45 = 115
    # >= 95*1.2 = 114 -> roll (not stop: 115 < 190).
    # Leg 2: new ATM at spot 24090 is 24100. New entry_credit = 30+55 = 85.
    # Neither stop (170) nor roll (102) is hit by 9:30 (cost=82); EOD at
    # 15:15 (cost=35+48=83).

    legs = straddle_backtest._simulate_day(future_candles, price_lookups, select_fn, T=0.02, eod=EOD)

    assert len(legs) == 2
    assert legs[0]["reason"] == "roll"
    assert legs[0]["entry_credit"] == 95
    assert legs[0]["exit_cost"] == 115

    assert legs[1]["reason"] == "eod_squareoff"
    assert legs[1]["entry_credit"] == 85
    assert legs[1]["exit_cost"] == 83


def test_simulate_day_iron_condor_nets_short_and_long_legs(monkeypatch):
    future_candles = [candle(9, 15, 24000), candle(9, 20, 24000), candle(15, 15, 24000)]
    price_lookups = {
        "NFO:CE24000": straddle_backtest._price_lookup(
            [opt_candle(9, 15, 40), opt_candle(9, 20, 40), opt_candle(15, 15, 30)]
        ),
        "NFO:PE24000": straddle_backtest._price_lookup(
            [opt_candle(9, 15, 35), opt_candle(9, 20, 35), opt_candle(15, 15, 25)]
        ),
        "NFO:CE24100": straddle_backtest._price_lookup(
            [opt_candle(9, 15, 15), opt_candle(9, 20, 15), opt_candle(15, 15, 10)]
        ),
        "NFO:PE24100": straddle_backtest._price_lookup(
            [opt_candle(9, 15, 12), opt_candle(9, 20, 12), opt_candle(15, 15, 8)]
        ),
    }
    monkeypatch.setattr(
        straddle_backtest.options_selector, "select_iron_condor_strikes",
        lambda candidate_prices, strikes_by_key, ce_keys, pe_keys, spot, T: {
            "short_ce": STRIKES_BY_KEY["NFO:CE24000"], "short_pe": STRIKES_BY_KEY["NFO:PE24000"],
            "long_ce": STRIKES_BY_KEY["NFO:CE24100"], "long_pe": STRIKES_BY_KEY["NFO:PE24100"],
        },
    )
    select_fn = straddle_backtest._iron_condor_select_fn(CE_KEYS, PE_KEYS, STRIKES_BY_KEY)

    legs = straddle_backtest._simulate_day(future_candles, price_lookups, select_fn, T=0.02, eod=EOD)

    assert len(legs) == 1
    # entry_credit = (40+35) - (15+12) = 48; exit_cost = (30+25) - (10+8) = 37
    assert legs[0]["entry_credit"] == 48
    assert legs[0]["exit_cost"] == 37
    assert legs[0]["points"] == 48 - 37
    assert legs[0]["reason"] == "eod_squareoff"


def test_simulate_day_returns_empty_without_enough_candles():
    select_fn = straddle_backtest._straddle_select_fn([], [], {})
    assert straddle_backtest._simulate_day([candle(9, 15, 24000)], {}, select_fn, T=0.02, eod=EOD) == []


def test_simulate_day_stops_when_nothing_tradeable():
    future_candles = [candle(9, 15, 24000), candle(9, 20, 24000)]
    select_fn = straddle_backtest._straddle_select_fn(["NFO:CE24000"], ["NFO:PE24000"], STRIKES_BY_KEY)
    legs = straddle_backtest._simulate_day(future_candles, {}, select_fn, T=0.02, eod=EOD)
    assert legs == []


# --- _classify_regime_for_day ---

class RegimeFakeKite:
    def __init__(self, candles_by_token):
        self.candles_by_token = candles_by_token

    def historical_data(self, token, from_dt, to_dt, interval):
        return self.candles_by_token.get(token, [])


def _daily_candle(days_ago, close):
    date = datetime.datetime.combine(DAY, datetime.time(15, 30)) - datetime.timedelta(days=days_ago)
    return {"date": date, "high": close + 1, "low": close - 1, "close": close}


def test_classify_regime_for_day_none_with_too_few_adx_candles():
    kite = RegimeFakeKite({1: [_daily_candle(1, 100)] * 5})
    result = straddle_backtest._classify_regime_for_day(kite, future_token=1, vix_token=2, day=DAY)
    assert result["decision"] is None


def test_classify_regime_for_day_skip_when_trending():
    trend_candles = [_daily_candle(i, 100 + (30 - i) * 5) for i in range(30, 0, -1)]
    kite = RegimeFakeKite({1: trend_candles})
    result = straddle_backtest._classify_regime_for_day(kite, future_token=1, vix_token=2, day=DAY)
    assert result["decision"] == "skip"


def test_classify_regime_for_day_none_without_vix_token():
    flat_candles = [_daily_candle(i, 100 + (i % 2)) for i in range(30, 0, -1)]
    kite = RegimeFakeKite({1: flat_candles})
    result = straddle_backtest._classify_regime_for_day(kite, future_token=1, vix_token=None, day=DAY)
    assert result["decision"] is None
    assert result["adx"] is not None


def test_classify_regime_for_day_straddle_when_iv_rank_high():
    flat_candles = [_daily_candle(i, 100 + (i % 2)) for i in range(30, 0, -1)]
    vix_candles = [_daily_candle(i, v) for i, v in enumerate([10, 12, 18], start=1)]
    kite = RegimeFakeKite({1: flat_candles, 2: vix_candles})
    result = straddle_backtest._classify_regime_for_day(kite, future_token=1, vix_token=2, day=DAY)
    assert result["decision"] == "straddle"


def test_classify_regime_for_day_iron_condor_when_iv_rank_low():
    flat_candles = [_daily_candle(i, 100 + (i % 2)) for i in range(30, 0, -1)]
    vix_candles = [_daily_candle(i, v) for i, v in enumerate([10, 18, 11], start=1)]
    kite = RegimeFakeKite({1: flat_candles, 2: vix_candles})
    result = straddle_backtest._classify_regime_for_day(kite, future_token=1, vix_token=2, day=DAY)
    assert result["decision"] == "iron_condor"


# --- run_backtest ---

class FakeKite:
    """candles_by_token_and_date: {instrument_token: {date: [candles]}} for
    intraday data; daily_candles_by_token: {instrument_token: [candles]} for
    the regime classifier's day-interval fetches."""
    def __init__(self, candles_by_token_and_date, daily_candles_by_token=None):
        self.candles_by_token_and_date = candles_by_token_and_date
        self.daily_candles_by_token = daily_candles_by_token or {}

    def historical_data(self, token, from_dt, to_dt, interval):
        if interval == "day":
            return self.daily_candles_by_token.get(token, [])
        return self.candles_by_token_and_date.get(token, {}).get(from_dt.date(), [])


def test_run_backtest_skips_days_with_trending_regime(monkeypatch):
    FUTURE_TOKEN, VIX_TOKEN = 999, 888
    future_candles = [candle(9, 15, 24000), candle(9, 20, 24000), candle(15, 15, 24000)]
    trend_daily = [_daily_candle(i, 100 + (30 - i) * 5) for i in range(30, 0, -1)]

    kite = FakeKite(
        {FUTURE_TOKEN: {DAY: future_candles}},
        daily_candles_by_token={FUTURE_TOKEN: trend_daily},
    )
    monkeypatch.setattr(straddle_backtest.instruments, "current_nifty_future", lambda k: {"instrument_token": FUTURE_TOKEN})
    monkeypatch.setattr(straddle_backtest.instruments, "vix_instrument_token", lambda k: VIX_TOKEN)
    option_meta = {
        "expiry": "2026-07-10", "expiry_type": "weekly",
        "by_type": {"CE": ["NFO:CE24000"], "PE": ["NFO:PE24000"]},
        "strikes_by_key": {
            "NFO:CE24000": {"strike": 24000, "lot_size": 75, "tradingsymbol": "CE24000", "instrument_token": 1},
            "NFO:PE24000": {"strike": 24000, "lot_size": 75, "tradingsymbol": "PE24000", "instrument_token": 2},
        },
    }
    monkeypatch.setattr(straddle_backtest.instruments, "nearest_expiry_nifty_options", lambda k, **kwargs: option_meta)
    monkeypatch.setattr(straddle_backtest.time, "sleep", lambda seconds: None)

    class FixedDate(datetime.date):
        @classmethod
        def today(cls):
            return DAY + datetime.timedelta(days=1)

    monkeypatch.setattr(straddle_backtest.datetime, "date", FixedDate)

    result = straddle_backtest.run_backtest(kite, "5m", days=1)

    assert result["trading_days_with_data"] == 1
    assert result["skipped_days"] == 1
    assert result["total_trades"] == 0


def test_run_backtest_raises_without_future(monkeypatch):
    monkeypatch.setattr(straddle_backtest.instruments, "current_nifty_future", lambda k: None)
    with pytest.raises(RuntimeError, match="could not resolve"):
        straddle_backtest.run_backtest(FakeKite({}), "5m", days=5)


def test_run_backtest_raises_without_option_chain(monkeypatch):
    monkeypatch.setattr(straddle_backtest.instruments, "current_nifty_future", lambda k: {"instrument_token": 1})
    monkeypatch.setattr(straddle_backtest.instruments, "nearest_expiry_nifty_options", lambda k, **kwargs: {"expiry": None})
    with pytest.raises(RuntimeError, match="could not resolve"):
        straddle_backtest.run_backtest(FakeKite({}), "5m", days=5)


def test_run_backtest_caps_days_at_max(monkeypatch):
    monkeypatch.setattr(straddle_backtest.instruments, "current_nifty_future", lambda k: {"instrument_token": 1})
    monkeypatch.setattr(
        straddle_backtest.instruments, "nearest_expiry_nifty_options",
        lambda k, **kwargs: {"expiry": "2026-07-10", "expiry_type": "weekly", "by_type": {"CE": [], "PE": []}, "strikes_by_key": {}},
    )
    monkeypatch.setattr(straddle_backtest.instruments, "vix_instrument_token", lambda k: None)
    monkeypatch.setattr(straddle_backtest.time, "sleep", lambda seconds: None)

    result = straddle_backtest.run_backtest(FakeKite({}), "5m", days=straddle_backtest.MAX_BACKTEST_DAYS + 30)
    assert result["days"] == straddle_backtest.MAX_BACKTEST_DAYS
