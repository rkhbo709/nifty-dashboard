import datetime

from app.services import premium_exit, vwap_strategy


def _c(minute, low, high, close, day=datetime.date(2026, 1, 5)):
    dt = datetime.datetime.combine(day, datetime.time(9, 30)) + datetime.timedelta(minutes=minute)
    return {"date": dt, "high": high, "low": low, "close": close}


# --- simulate_future_exit ---

def test_simulate_future_exit_returns_none_with_no_candles():
    assert premium_exit.simulate_future_exit(
        "LONG", 100, 95, 110, [], trail_trigger_r=2.0,
        eod_squareoff_time="15:15", compute_swing_low_trailing_stop=vwap_strategy.compute_swing_low_trailing_stop,
    ) is None


def test_simulate_future_exit_long_hits_stop_loss():
    # LONG delegates straight to simulate_premium_exit - a candle whose low
    # touches the stop exits there immediately.
    candles = [_c(0, low=94, high=101, close=96)]
    result = premium_exit.simulate_future_exit(
        "LONG", 100, 95, 110, candles, trail_trigger_r=2.0,
        eod_squareoff_time="15:15", compute_swing_low_trailing_stop=vwap_strategy.compute_swing_low_trailing_stop,
    )
    assert result == {"exit_price": 95, "exit_time": candles[0]["date"], "exit_reason": "stop_loss"}


def test_simulate_future_exit_short_hits_stop_loss():
    # SHORT: stop sits ABOVE entry (105 > 100) - price rising against the
    # short should stop it out at the real stop level (105), not some
    # mirrored artifact.
    candles = [_c(0, low=99, high=106, close=102)]
    result = premium_exit.simulate_future_exit(
        "SHORT", 100, 105, 90, candles, trail_trigger_r=2.0,
        eod_squareoff_time="15:15", compute_swing_low_trailing_stop=vwap_strategy.compute_swing_low_trailing_stop,
    )
    assert result["exit_price"] == 105
    assert result["exit_reason"] == "stop_loss"


def test_simulate_future_exit_short_hits_target():
    # SHORT: target sits BELOW entry (90 < 100) - price falling far enough
    # (low touches 88, past target 90) should exit at the real target level.
    candles = [_c(0, low=88, high=99, close=95)]
    result = premium_exit.simulate_future_exit(
        "SHORT", 100, 105, 90, candles, trail_trigger_r=2.0,
        eod_squareoff_time="15:15", compute_swing_low_trailing_stop=vwap_strategy.compute_swing_low_trailing_stop,
    )
    assert result["exit_price"] == 90
    assert result["exit_reason"] == "target"


def test_simulate_future_exit_short_points_are_profit_when_price_falls():
    candles = [_c(0, low=88, high=99, close=95)]
    result = premium_exit.simulate_future_exit(
        "SHORT", 100, 105, 90, candles, trail_trigger_r=2.0,
        eod_squareoff_time="15:15", compute_swing_low_trailing_stop=vwap_strategy.compute_swing_low_trailing_stop,
    )
    points = 100 - result["exit_price"]  # SHORT: entry - exit
    assert points == 10
