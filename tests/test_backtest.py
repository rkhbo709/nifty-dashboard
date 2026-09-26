import datetime

import pytest

from app.config import STRATEGY_MAX_TRADES_PER_DAY
from app.services import backtest, vwap_strategy

DAY = datetime.date(2026, 1, 5)  # a Monday


def candle(hh, mm, high, low, close, volume=1000, open=None):
    return {
        "date": datetime.datetime.combine(DAY, datetime.time(hh, mm)),
        "open": close if open is None else open,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }


# --- _price_lookup ---

def test_price_lookup_exact_match():
    option_candles = [candle(9, 15, 20, 18, 19), candle(9, 25, 22, 20, 21)]
    lookup = backtest._price_lookup(option_candles)
    assert lookup(option_candles[0]["date"]) == 19
    assert lookup(option_candles[1]["date"]) == 21


def test_price_lookup_falls_back_to_nearest_preceding_candle():
    option_candles = [candle(9, 15, 20, 18, 19), candle(9, 25, 22, 20, 21)]
    lookup = backtest._price_lookup(option_candles)
    missing_time = datetime.datetime.combine(DAY, datetime.time(9, 20))  # between the two candles
    assert lookup(missing_time) == 19


def test_price_lookup_returns_none_before_any_candle():
    option_candles = [candle(9, 15, 20, 18, 19)]
    lookup = backtest._price_lookup(option_candles)
    too_early = datetime.datetime.combine(DAY, datetime.time(9, 0))
    assert lookup(too_early) is None


# --- _strikes_within_window ---

def test_strikes_within_window_keeps_only_nearby_strikes():
    strikes_by_key = {
        "far_low": {"strike": 20000}, "near_low": {"strike": 23500},
        "in_range": {"strike": 24200}, "near_high": {"strike": 25200},
        "far_high": {"strike": 30000},
    }
    keys = list(strikes_by_key)
    result = backtest._strikes_within_window(keys, strikes_by_key, low=24000, high=24300)
    assert set(result) == {"near_low", "in_range", "near_high"}


def test_strikes_within_window_empty_input():
    assert backtest._strikes_within_window([], {}, low=24000, high=24300) == []


# --- _simulate_premium_exit ---
# A bought option (CE for LONG, PE for SHORT - always bought, never
# written) is always "long premium" once held, so this walks the OPTION'S
# OWN candles with no direction branching at all: stop below entry, target
# above, EMA trailing computed from the option's own closes.

def test_simulate_premium_exit_intrabar_stop_hit():
    option_candles = [
        candle(9, 35, high=105, low=88, close=95),  # low 88 <= stop 90 -> hits intrabar
        candle(9, 40, high=100, low=95, close=98),
    ]
    exit_info = backtest._simulate_premium_exit(100, 90, 200, option_candles)
    assert exit_info["exit_reason"] == "stop_loss"
    assert exit_info["exit_price"] == 90  # fills at the exact stop level, not the candle's own price
    assert exit_info["exit_time"] == option_candles[0]["date"]


def test_simulate_premium_exit_eod_squareoff():
    option_candles = [
        candle(9, 35, 105, 104, 105),
        candle(15, 15, 112, 111, 112),  # EOD trigger
        candle(15, 20, 120, 119, 120),  # should never be reached
    ]
    exit_info = backtest._simulate_premium_exit(50, 10, 200, option_candles)  # stop/target far away
    assert exit_info["exit_reason"] == "eod_squareoff"
    assert exit_info["exit_price"] == 112  # close-based fill
    assert exit_info["exit_time"] == option_candles[1]["date"]


def test_simulate_premium_exit_falls_back_to_last_candle_without_an_eod_candle():
    # entry 100, stop 10 (risk 90) is deliberately wide, and closes stay
    # within a couple of points either way - well short of the 1R (90)
    # needed to engage trailing, and the far-off target (200) never hits.
    option_candles = [candle(9, 35, 101, 99, 100), candle(9, 40, 102, 98, 99)]
    exit_info = backtest._simulate_premium_exit(100, 10, 200, option_candles)
    assert exit_info["exit_reason"] == "eod_squareoff"
    assert exit_info["exit_price"] == 99
    assert exit_info["exit_time"] == option_candles[-1]["date"]


def test_simulate_premium_exit_returns_none_without_candles():
    assert backtest._simulate_premium_exit(100, 90, 200, []) is None


def test_simulate_premium_exit_intrabar_target_hit():
    # entry 100, stop 90 (risk 10) - target (105) sits well inside the 1R
    # (110) trailing threshold, so it can genuinely fire intrabar before
    # trailing ever gets a chance to engage and suppress it.
    option_candles = [
        candle(9, 35, high=106, low=99, close=102),  # high 106 >= target 105 -> hits; close only +2, no trailing
        candle(9, 40, high=110, low=105, close=108),
    ]
    exit_info = backtest._simulate_premium_exit(100, 90, 105, option_candles)
    assert exit_info["exit_reason"] == "target"
    assert exit_info["exit_price"] == 105  # fills at the exact target level
    assert exit_info["exit_time"] == option_candles[0]["date"]


def test_simulate_premium_exit_prefers_stop_when_both_technically_hit():
    # Contrived (stop above target doesn't normally happen) - verifies the
    # conservative tie-break: stop wins if both read true on the same candle.
    option_candles = [candle(9, 35, high=95, low=95, close=95)]  # low<=stop(100) AND high>=target(90)
    exit_info = backtest._simulate_premium_exit(100, 100, 90, option_candles)
    assert exit_info["exit_reason"] == "stop_loss"


def test_simulate_premium_exit_trail_stop_ratchets_to_confirmed_swing_low():
    # entry 100, stop 90 (1R = 10). Candle 0 already reaches 1R profit,
    # arming trailing. Candle 1's low (108) becomes a CONFIRMED swing low
    # once candle 2 closes higher (its low sits below both neighbors) -
    # ratcheting the trailing stop up to 108. Candle 3's low (95) breaks
    # back below that level - trail-stop exit, filling at the stop level.
    option_candles = [
        candle(9, 35, high=112, low=109, close=111),
        candle(9, 40, high=113, low=108, close=112),
        candle(9, 45, high=113, low=110, close=111),
        candle(9, 50, high=112, low=95, close=98),
    ]
    exit_info = backtest._simulate_premium_exit(100, 90, 200, option_candles)
    assert exit_info["exit_reason"] == "trail_stop"
    assert exit_info["exit_price"] == 108  # the ratcheted trailing-stop level, not the candle's own price
    assert exit_info["exit_time"] == option_candles[3]["date"]


def test_simulate_premium_exit_no_trail_stop_before_1r_profit():
    # Only +5 profit (risk is 10) - shouldn't engage trailing at all, falls
    # through to the last-candle EOD fallback.
    option_candles = [candle(9, 35, high=108, low=103, close=105)]
    exit_info = backtest._simulate_premium_exit(100, 90, 200, option_candles)
    assert exit_info["exit_reason"] == "eod_squareoff"


def test_simulate_premium_exit_fixed_target_stops_applying_once_trailing_active():
    # entry 100, stop 90 (1R = 10), target 115. Candle 0 reaches 1R profit -
    # trailing engages, so the fixed target no longer applies. Candle 1
    # touches (and clears) that target intrabar but must NOT exit there.
    # Candle 2's low (106) becomes a CONFIRMED swing low once candle 3
    # closes higher, ratcheting the trailing stop up to 106 - well past the
    # original target - and candle 4's low finally breaks back below it.
    option_candles = [
        candle(9, 35, high=112, low=109, close=111),
        candle(9, 40, high=120, low=110, close=118),  # touches target 115 intrabar - ignored, trailing active
        candle(9, 45, high=113, low=106, close=108),
        candle(9, 50, high=112, low=108, close=110),  # confirms candle 2's low (106) as a swing low
        candle(9, 55, high=111, low=100, close=102),  # breaks back below the ratcheted stop (106) - exits here
    ]
    exit_info = backtest._simulate_premium_exit(100, 90, 115, option_candles)
    assert exit_info["exit_reason"] == "trail_stop"
    assert exit_info["exit_time"] == option_candles[4]["date"]
    assert exit_info["exit_price"] == 106  # the ratcheted trailing-stop level, not the candle's own price


# --- _simulate_day ---

def _pick_first_candidate(direction, candidate_prices, strikes_by_key, spot, T, **kwargs):
    """Stand-in for options_selector.select_strike_from_prices in
    orchestration tests below - the delta-band/premium-target math itself is
    covered by tests/test_options_selector.py; these tests only care about
    _simulate_day's own wiring (daily cap, concurrency, exit timing, skip
    conditions), so picking deterministically (first candidate, by whatever
    price it was given) keeps them independent of real Black-Scholes math."""
    if not candidate_prices:
        return None
    key, price = next(iter(candidate_prices.items()))
    return {
        "tradingsymbol": key.split(":")[1], "strike": 100, "lot_size": 25,
        "instrument_token": 1, "delta": 0.35, "ltp": price,
    }


def test_simulate_day_allows_concurrent_positions_from_different_signals(monkeypatch):
    # Positions are no longer capped at one at a time - a SHORT signal
    # arriving while an earlier LONG is still open must still be taken (and
    # simulated), not skipped, matching the live strategy's behavior.
    candles = [candle(h, m, 100, 100, 100) for h, m in
               [(9, 15), (9, 20), (9, 25), (9, 30), (9, 35), (9, 40)]]
    criteria = {"vwap_cross": True, "volume_surge": True, "ema_trend": True}
    signals = [
        {"date": candles[1]["date"], "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 200, "criteria": criteria},
        {"date": candles[3]["date"], "direction": "SHORT", "entry_price": 100, "stop_loss": 105, "target": 0, "criteria": criteria},
    ]
    monkeypatch.setattr(backtest.options_selector, "select_strike_from_prices", _pick_first_candidate)

    option_candles = [candle(h, m, 20, 18, 19) for h, m in
                       [(9, 15), (9, 20), (9, 25), (9, 30), (9, 35), (9, 40)]]
    lookup = backtest._price_lookup(option_candles)
    option_data = {
        "LONG": {"NFO:CE1": {"lookup": lookup, "candles": option_candles}},
        "SHORT": {"NFO:PE1": {"lookup": lookup, "candles": option_candles}},
    }

    trades = backtest._simulate_day(candles, signals, option_data, {}, "2026-07-10", DAY, target_rr=1.5)

    assert len(trades) == 2
    assert trades[0]["direction"] == "LONG"
    assert trades[1]["direction"] == "SHORT"


def test_simulate_day_stops_at_daily_cap(monkeypatch):
    # 30 candles, 5 minutes apart - the daily trade cap applies regardless of
    # how many positions are concurrently open (no longer capped at one).
    candles = [candle(9 + (15 + 5 * i) // 60, (15 + 5 * i) % 60, 100, 80, 95) for i in range(30)]
    signals = [
        {
            "date": candles[i]["date"], "direction": "LONG", "entry_price": 95, "stop_loss": 90, "target": 200,
            "criteria": {"vwap_cross": True, "volume_surge": True, "ema_trend": True},
        }
        for i in (1, 5, 9, 13, 17, 21)  # one more signal than the daily cap allows
    ]
    monkeypatch.setattr(backtest.options_selector, "select_strike_from_prices", _pick_first_candidate)

    option_candles = [candle(9 + (15 + 5 * i) // 60, (15 + 5 * i) % 60, 20, 18, 19) for i in range(30)]
    lookup = backtest._price_lookup(option_candles)
    option_data = {"LONG": {"NFO:CE1": {"lookup": lookup, "candles": option_candles}}}

    trades = backtest._simulate_day(candles, signals, option_data, {}, "2026-07-10", DAY, target_rr=1.5)
    assert len(trades) == STRATEGY_MAX_TRADES_PER_DAY


def test_simulate_day_no_candles_after_last_signal_is_skipped(monkeypatch):
    candles = [candle(9, 15, 100, 100, 100), candle(9, 20, 100, 100, 100)]
    signals = [{
        "date": candles[-1]["date"], "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 110,
        "criteria": {"vwap_cross": True, "volume_surge": True, "ema_trend": True},
    }]
    monkeypatch.setattr(backtest.options_selector, "select_strike_from_prices", _pick_first_candidate)

    option_candles = [candle(9, 15, 20, 18, 19), candle(9, 20, 20, 18, 19)]
    lookup = backtest._price_lookup(option_candles)
    option_data = {"LONG": {"NFO:CE1": {"lookup": lookup, "candles": option_candles}}}
    assert backtest._simulate_day(candles, signals, option_data, {}, "2026-07-10", DAY, target_rr=1.5) == []


def test_simulate_day_skips_signal_when_no_option_chain_fetched_for_direction():
    candles = [
        candle(9, 15, 100, 100, 100),
        candle(9, 20, 110, 110, 110),
        candle(9, 25, 90, 90, 90),
        candle(9, 30, 108, 108, 108),
    ]
    signals = [{
        "date": candles[3]["date"], "direction": "LONG", "entry_price": 108, "stop_loss": 87, "target": 150,
        "criteria": {"vwap_cross": True, "volume_surge": True, "ema_trend": True},
    }]

    # No CE chain was fetched at all for LONG - can't be priced.
    trades = backtest._simulate_day(candles, signals, {}, {}, "2026-07-10", DAY, target_rr=1.5)
    assert trades == []


def test_simulate_day_skips_signal_when_nothing_in_delta_band(monkeypatch):
    candles = [
        candle(9, 15, 100, 100, 100),
        candle(9, 20, 110, 110, 110),
        candle(9, 25, 90, 90, 90),
        candle(9, 30, 108, 108, 108),
    ]
    signals = [{
        "date": candles[3]["date"], "direction": "LONG", "entry_price": 108, "stop_loss": 87, "target": 150,
        "criteria": {"vwap_cross": True, "volume_surge": True, "ema_trend": True},
    }]
    monkeypatch.setattr(backtest.options_selector, "select_strike_from_prices", lambda *a, **k: None)

    option_candles = [candle(9, 30, 20, 18, 19)]
    lookup = backtest._price_lookup(option_candles)
    option_data = {"LONG": {"NFO:CE1": {"lookup": lookup, "candles": option_candles}}}
    trades = backtest._simulate_day(candles, signals, option_data, {}, "2026-07-10", DAY, target_rr=1.5)
    assert trades == []


def test_simulate_day_end_to_end_prices_from_option_series(monkeypatch):
    future_candles = [
        candle(9, 15, 100, 100, 100),
        candle(9, 20, 110, 110, 110),   # arms long
        candle(9, 25, 90, 90, 90),      # pullback, swing low 90
        candle(9, 30, 108, 108, 108, volume=5000),  # LONG signal fires here (timing only), on a volume surge
        candle(15, 15, 120, 119, 120),  # EOD square-off trigger time
    ]
    ce_candles = [
        candle(9, 15, 20, 18, 19),
        candle(9, 20, 22, 20, 21),
        candle(9, 25, 18, 16, 17),
        candle(9, 30, 25, 23, 24),   # option entry premium
        candle(15, 15, 30, 28, 29),  # option exit premium -> +5 pts
    ]
    ce_lookup = backtest._price_lookup(ce_candles)
    monkeypatch.setattr(backtest.options_selector, "select_strike_from_prices", _pick_first_candidate)

    signals = [{
        "date": future_candles[3]["date"], "direction": "LONG", "entry_price": 108, "stop_loss": 87, "target": 150,
        "criteria": {"vwap_cross": True, "volume_surge": True, "ema_trend": True},
    }]
    option_data = {"LONG": {"NFO:CE1": {"lookup": ce_lookup, "candles": ce_candles}}}

    trades = backtest._simulate_day(future_candles, signals, option_data, {}, "2026-07-10", DAY, target_rr=1.5)
    assert len(trades) == 1
    assert trades[0]["entry_price"] == 24
    assert trades[0]["exit_price"] == 29
    assert trades[0]["points"] == 5
    assert trades[0]["exit_reason"] == "eod_squareoff"
    assert trades[0]["trade_date"] == DAY.isoformat()
    assert trades[0]["date"] != trades[0]["trade_date"]
    assert trades[0]["option_tradingsymbol"] == "CE1"
    # Confirmed swing low up to entry (the 9:25 candle, low=16, both
    # neighbors higher) sits further from entry than the STRATEGY_MAX_
    # STOPLOSS_PCT (0.20) cap allows (24 * 0.8 = 19.2), so the stop is
    # tightened to that cap rather than using the swing low directly.
    assert trades[0]["stop_loss"] == pytest.approx(19.2)
    assert trades[0]["target"] == pytest.approx(31.2)  # 24 + 1.5 * (24 - 19.2)


class FakeKite:
    """candles_by_token_and_date: {instrument_token: {date: [candles]}}"""
    def __init__(self, candles_by_token_and_date):
        self.candles_by_token_and_date = candles_by_token_and_date
        self.calls = 0

    def historical_data(self, token, from_dt, to_dt, interval):
        self.calls += 1
        return self.candles_by_token_and_date.get(token, {}).get(from_dt.date(), [])


def test_run_backtest_aggregation_math(monkeypatch):
    # detect_signals' own pattern-matching (bias + rejection candle +
    # breakout) is thoroughly covered in tests/test_vwap_strategy.py against
    # constructed candle sequences - here it's monkeypatched to a canned
    # signal so this test can focus purely on run_backtest's own
    # orchestration (option re-selection, P&L aggregation, equity curve),
    # same principle as the _check_for_entry_signal tests in
    # test_vwap_strategy.py.
    FUTURE_TOKEN, CE_TOKEN = 111, 222
    # Kept on a realistic NIFTY point scale (not toy values like the other
    # tests in this file) - the strike-window pre-filter in run_backtest()
    # excludes candidate strikes far from the day's actual traded range, so
    # the future's price and the option's strike (24200) need to be in the
    # same ballpark for that filter to keep this test's one candidate.
    entry_candles = [
        candle(9, 15, 24200, 24200, 24200),
        candle(9, 20, 24210, 24210, 24210),
        candle(9, 25, 24190, 24190, 24190),
        candle(9, 30, 24208, 24208, 24208, volume=5000, open=24195),
        candle(15, 15, 24220, 24219, 24220),
    ]
    ce_candles = [
        candle(9, 15, 20, 18, 19),
        candle(9, 20, 22, 20, 21),
        candle(9, 25, 18, 16, 17),
        candle(9, 30, 25, 23, 24),
        candle(15, 15, 30, 28, 29),  # +5 pts
    ]
    # FakeKite keys by (token, date) only - both the bias fetch and entry
    # fetch return this same list, which is fine since detect_signals is
    # monkeypatched below and never actually pattern-matches against it;
    # only its dates/OHLC (the strike-window and option price lookups) feed
    # real orchestration code.
    kite = FakeKite({FUTURE_TOKEN: {DAY: entry_candles}, CE_TOKEN: {DAY: ce_candles}})

    monkeypatch.setattr(backtest.instruments, "current_nifty_future", lambda k: {"instrument_token": FUTURE_TOKEN})
    option_meta = {
        "expiry": "2026-07-10", "expiry_type": "weekly",
        "by_type": {"CE": ["NFO:NIFTY_CE"], "PE": []},
        "strikes_by_key": {
            "NFO:NIFTY_CE": {
                "strike": 24200, "lot_size": 25, "tradingsymbol": "NIFTY_CE", "instrument_token": CE_TOKEN,
            },
        },
    }
    monkeypatch.setattr(backtest.instruments, "nearest_expiry_nifty_options", lambda k, **kwargs: option_meta)
    monkeypatch.setattr(
        backtest, "detect_signals",
        lambda bias_candles, entry_candles, **kwargs: [
            {"date": entry_candles[3]["date"], "direction": "LONG", "entry_price": 24208, "stop_loss": 24190, "target": 24230, "criteria": {}},
        ],
    )
    monkeypatch.setattr(
        backtest.options_selector,
        "select_strike_from_prices",
        lambda direction, candidate_prices, strikes_by_key, spot, T, **kwargs: (
            {
                "tradingsymbol": "NIFTY_CE", "strike": 24200, "lot_size": 25, "instrument_token": CE_TOKEN,
                "delta": 0.35, "ltp": candidate_prices["NFO:NIFTY_CE"],
            }
            if direction == "LONG" and "NFO:NIFTY_CE" in candidate_prices else None
        ),
    )
    monkeypatch.setattr(backtest.time, "sleep", lambda seconds: None)
    # PCR is advisory only (see market_bias's module docstring) - this just
    # feeds a bias for the trade to record, it never filters the signal out.
    # compute_historical_bias_series itself (a heavy historical
    # reconstruction) is exercised separately in tests/test_market_bias.py.
    monkeypatch.setattr(backtest.market_bias, "compute_historical_bias_series", lambda k, day: {"09:30": "bullish"})

    class FixedDate(datetime.date):
        @classmethod
        def today(cls):
            return DAY + datetime.timedelta(days=1)  # a Tuesday, so a 1-day lookback hits DAY exactly

    monkeypatch.setattr(backtest.datetime, "date", FixedDate)

    result = backtest.run_backtest(kite, "5m", "1m", days=1)

    assert result["total_trades"] == 1
    assert result["wins"] == 1
    assert result["losses"] == 0
    assert result["win_rate"] == 100.0
    assert result["total_points"] == 5
    assert result["avg_win"] == 5
    assert result["avg_loss"] is None
    assert result["equity_curve"] == [5]
    assert result["trading_days_with_data"] == 1
    assert result["expiry"] == "2026-07-10"
    assert result["expiry_type"] == "weekly"
    assert result["trades"][0]["option_tradingsymbol"] == "NIFTY_CE"
    assert result["trades"][0]["option_instrument_token"] == CE_TOKEN
    assert result["trades"][0]["option_delta"] == 0.35
    assert result["trades"][0]["pcr_bias"] == "bullish"


def test_run_backtest_forwards_volume_window_and_adx_overrides_to_detect_signals(monkeypatch):
    # run_backtest is how tuning candidates (e.g. a wider volume window, or a
    # lower strong-trend ADX exemption - see vwap_strategy.detect_signals)
    # get compared against real historical data before touching the live
    # strategy's config - this locks in that the override values actually
    # reach detect_signals rather than silently falling back to defaults.
    FUTURE_TOKEN, CE_TOKEN = 111, 222
    entry_candles = [
        candle(9, 15, 24200, 24200, 24200),
        candle(9, 20, 24210, 24210, 24210),
        candle(9, 25, 24190, 24190, 24190),
        candle(9, 30, 24208, 24208, 24208, volume=5000, open=24195),
        candle(15, 15, 24220, 24219, 24220),
    ]
    ce_candles = [
        candle(9, 15, 20, 18, 19),
        candle(9, 20, 22, 20, 21),
        candle(9, 25, 18, 16, 17),
        candle(9, 30, 25, 23, 24),
        candle(15, 15, 30, 28, 29),
    ]
    kite = FakeKite({FUTURE_TOKEN: {DAY: entry_candles}, CE_TOKEN: {DAY: ce_candles}})

    monkeypatch.setattr(backtest.instruments, "current_nifty_future", lambda k: {"instrument_token": FUTURE_TOKEN})
    option_meta = {
        "expiry": "2026-07-10", "expiry_type": "weekly",
        "by_type": {"CE": ["NFO:NIFTY_CE"], "PE": []},
        "strikes_by_key": {
            "NFO:NIFTY_CE": {
                "strike": 24200, "lot_size": 25, "tradingsymbol": "NIFTY_CE", "instrument_token": CE_TOKEN,
            },
        },
    }
    monkeypatch.setattr(backtest.instruments, "nearest_expiry_nifty_options", lambda k, **kwargs: option_meta)

    received_kwargs = []

    def fake_detect_signals(bias_candles, entry_candles, **kwargs):
        received_kwargs.append(kwargs)
        return []

    monkeypatch.setattr(backtest, "detect_signals", fake_detect_signals)
    monkeypatch.setattr(backtest.time, "sleep", lambda seconds: None)

    class FixedDate(datetime.date):
        @classmethod
        def today(cls):
            return DAY + datetime.timedelta(days=1)

    monkeypatch.setattr(backtest.datetime, "date", FixedDate)

    backtest.run_backtest(
        kite, "5m", "1m", days=1,
        volume_surge_window_candles=5, strong_trend_adx=25.0, max_vwap_distance_points=40.0,
    )

    assert len(received_kwargs) == 1
    assert received_kwargs[0]["volume_surge_window_candles"] == 5
    assert received_kwargs[0]["strong_trend_adx"] == 25.0
    assert received_kwargs[0]["max_vwap_distance_points"] == 40.0


def test_run_backtest_does_not_filter_a_signal_the_bias_disagrees_with(monkeypatch):
    # Identical setup to test_run_backtest_aggregation_math, except the bias
    # at 09:30 is bearish while the canned signal is LONG - PCR is advisory
    # only (see market_bias's module docstring), so the trade still happens;
    # the disagreeing bias is just recorded on the trade for reference.
    FUTURE_TOKEN, CE_TOKEN = 111, 222
    entry_candles = [
        candle(9, 15, 24200, 24200, 24200),
        candle(9, 20, 24210, 24210, 24210),
        candle(9, 25, 24190, 24190, 24190),
        candle(9, 30, 24208, 24208, 24208, volume=5000, open=24195),
        candle(15, 15, 24220, 24219, 24220),
    ]
    ce_candles = [
        candle(9, 15, 20, 18, 19),
        candle(9, 20, 22, 20, 21),
        candle(9, 25, 18, 16, 17),
        candle(9, 30, 25, 23, 24),
        candle(15, 15, 30, 28, 29),
    ]
    kite = FakeKite({FUTURE_TOKEN: {DAY: entry_candles}, CE_TOKEN: {DAY: ce_candles}})

    monkeypatch.setattr(backtest.instruments, "current_nifty_future", lambda k: {"instrument_token": FUTURE_TOKEN})
    option_meta = {
        "expiry": "2026-07-10", "expiry_type": "weekly",
        "by_type": {"CE": ["NFO:NIFTY_CE"], "PE": []},
        "strikes_by_key": {
            "NFO:NIFTY_CE": {
                "strike": 24200, "lot_size": 25, "tradingsymbol": "NIFTY_CE", "instrument_token": CE_TOKEN,
            },
        },
    }
    monkeypatch.setattr(backtest.instruments, "nearest_expiry_nifty_options", lambda k, **kwargs: option_meta)
    monkeypatch.setattr(
        backtest, "detect_signals",
        lambda bias_candles, entry_candles, **kwargs: [
            {"date": entry_candles[3]["date"], "direction": "LONG", "entry_price": 24208, "stop_loss": 24190, "target": 24230, "criteria": {}},
        ],
    )
    monkeypatch.setattr(
        backtest.options_selector,
        "select_strike_from_prices",
        lambda direction, candidate_prices, strikes_by_key, spot, T, **kwargs: (
            {
                "tradingsymbol": "NIFTY_CE", "strike": 24200, "lot_size": 25, "instrument_token": CE_TOKEN,
                "delta": 0.35, "ltp": candidate_prices["NFO:NIFTY_CE"],
            }
            if direction == "LONG" and "NFO:NIFTY_CE" in candidate_prices else None
        ),
    )
    monkeypatch.setattr(backtest.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(backtest.market_bias, "compute_historical_bias_series", lambda k, day: {"09:30": "bearish"})

    class FixedDate(datetime.date):
        @classmethod
        def today(cls):
            return DAY + datetime.timedelta(days=1)

    monkeypatch.setattr(backtest.datetime, "date", FixedDate)

    result = backtest.run_backtest(kite, "5m", "1m", days=1)
    assert result["total_trades"] == 1
    assert result["trades"][0]["pcr_bias"] == "bearish"


def test_run_backtest_caps_days_at_max(monkeypatch):
    kite = FakeKite({})
    monkeypatch.setattr(backtest.instruments, "current_nifty_future", lambda k: {"instrument_token": 12345})
    monkeypatch.setattr(
        backtest.instruments, "nearest_expiry_nifty_options",
        lambda k, **kwargs: {
            "expiry": "2026-07-10", "expiry_type": "weekly",
            "by_type": {"CE": [], "PE": []}, "strikes_by_key": {},
        },
    )
    monkeypatch.setattr(backtest.time, "sleep", lambda seconds: None)

    result = backtest.run_backtest(kite, "5m", "1m", days=backtest.MAX_BACKTEST_DAYS + 30)
    assert result["days"] == backtest.MAX_BACKTEST_DAYS


def test_run_backtest_raises_without_future(monkeypatch):
    monkeypatch.setattr(backtest.instruments, "current_nifty_future", lambda k: None)
    with pytest.raises(RuntimeError, match="could not resolve"):
        backtest.run_backtest(FakeKite({}), "5m", "1m", days=5)


def test_run_backtest_raises_without_option_chain(monkeypatch):
    monkeypatch.setattr(backtest.instruments, "current_nifty_future", lambda k: {"instrument_token": 12345})
    monkeypatch.setattr(backtest.instruments, "nearest_expiry_nifty_options", lambda k, **kwargs: {"expiry": None})
    with pytest.raises(RuntimeError, match="could not resolve"):
        backtest.run_backtest(FakeKite({}), "5m", "1m", days=5)


def test_get_day_chart_data_shape(monkeypatch):
    day_candles = [
        candle(9, 15, 100, 100, 100),
        candle(9, 20, 110, 110, 110),
        candle(9, 25, 90, 90, 90),
        candle(9, 30, 108, 108, 108, volume=5000, open=95),
    ]
    kite = FakeKite({12345: {DAY: day_candles}})
    monkeypatch.setattr(backtest.instruments, "current_nifty_future", lambda k: {"instrument_token": 12345})
    # get_day_chart_data -> chart_payload -> vwap_strategy.detect_signals -
    # chart_payload lives in vwap_strategy.py, so the mock needs to go on
    # that module directly, not on backtest's own imported reference to it.
    monkeypatch.setattr(
        vwap_strategy, "detect_signals",
        lambda bias_candles, entry_candles, **kwargs: [
            {"date": entry_candles[3]["date"], "direction": "LONG", "entry_price": 108, "stop_loss": 90, "target": 120, "criteria": {}},
        ],
    )

    result = backtest.get_day_chart_data(kite, DAY.isoformat(), "5m", "1m")

    assert len(result["candles"]) == 4
    assert result["candles"][0]["date"] == str(day_candles[0]["date"])
    assert len(result["vwap"]) == 4
    assert len(result["sma"]) == 4
    assert len(result["signals"]) == 1
    assert result["signals"][0]["direction"] == "LONG"
    assert result["signals"][0]["date"] == str(day_candles[3]["date"])


def test_get_day_chart_data_includes_option_swing_low_high(monkeypatch):
    day_candles = [candle(9, 15, 100, 100, 100)]
    option_candles = [
        candle(9, 15, 20, 18, 19),
        candle(9, 20, 25, 22, 24),
        candle(9, 25, 21, 15, 16),  # lowest low across the day - swing low
        candle(9, 30, 30, 27, 29),  # highest high across the day - swing high
    ]
    kite = FakeKite({12345: {DAY: day_candles}, 999: {DAY: option_candles}})
    monkeypatch.setattr(backtest.instruments, "current_nifty_future", lambda k: {"instrument_token": 12345})

    result = backtest.get_day_chart_data(kite, DAY.isoformat(), "5m", "1m", option_instrument_token=999)

    assert result["option"]["swing_low"] == 15
    assert result["option"]["swing_high"] == 30
    assert len(result["option"]["candles"]) == 4


def test_get_day_chart_data_option_none_without_a_token(monkeypatch):
    day_candles = [candle(9, 15, 100, 100, 100)]
    kite = FakeKite({12345: {DAY: day_candles}})
    monkeypatch.setattr(backtest.instruments, "current_nifty_future", lambda k: {"instrument_token": 12345})

    result = backtest.get_day_chart_data(kite, DAY.isoformat(), "5m", "1m")
    assert result["option"] is None


def test_get_day_chart_data_empty_day(monkeypatch):
    kite = FakeKite({})  # no candles for any date
    monkeypatch.setattr(backtest.instruments, "current_nifty_future", lambda k: {"instrument_token": 12345})

    result = backtest.get_day_chart_data(kite, DAY.isoformat(), "5m", "1m")
    assert result == {
        "candles": [], "vwap": [], "sma": [], "signals": [], "option": None,
        "bollinger": {"upper": [], "middle": [], "lower": []},
        "rsi": [], "macd": {"macd": [], "signal": [], "histogram": []},
    }


def test_get_day_chart_data_raises_without_future(monkeypatch):
    monkeypatch.setattr(backtest.instruments, "current_nifty_future", lambda k: None)
    with pytest.raises(RuntimeError, match="could not resolve"):
        backtest.get_day_chart_data(FakeKite({}), DAY.isoformat(), "5m", "1m")
