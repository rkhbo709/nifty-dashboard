import datetime

from app.services import future_strategy

FUTURE = {"tradingsymbol": "NIFTY26AUGFUT", "instrument_token": 999, "lot_size": 65}


def candle(minute, high, low, close, day=datetime.date(2026, 1, 5)):
    dt = datetime.datetime.combine(day, datetime.time(9, 15)) + datetime.timedelta(minutes=minute)
    return {"date": dt, "open": close, "high": high, "low": low, "close": close, "volume": 100}


# --- _current_future_price ---

def test_current_future_price_reads_live_quote(monkeypatch):
    monkeypatch.setattr(
        future_strategy.market_data, "get_cache",
        lambda: {"equity_quotes": {"NFO:NIFTY26AUGFUT": {"last_price": 24123.45}}},
    )
    assert future_strategy._current_future_price(FUTURE) == 24123.45


def test_current_future_price_none_when_absent(monkeypatch):
    monkeypatch.setattr(future_strategy.market_data, "get_cache", lambda: {"equity_quotes": {}})
    assert future_strategy._current_future_price(FUTURE) is None


# --- _paper_fill ---

def test_paper_fill_never_touches_a_real_order():
    result = future_strategy._paper_fill("BUY", 24100.0)
    assert result["order_id"].startswith("PAPER-")
    assert result["status"] == "paper_fill"
    assert result["price"] == 24100.0


# --- _finalize_close ---

def test_finalize_close_long_points_and_pnl(monkeypatch):
    logged = []
    cleared = []
    monkeypatch.setattr(future_strategy.state_store, "log_future_signal", lambda e: logged.append(e))
    monkeypatch.setattr(future_strategy.state_store, "close_future_position", lambda pid: cleared.append(pid))

    position = {"id": "p1", "direction": "LONG", "entry_price": 24100.0, "quantity": 65}
    future_strategy._finalize_close(position, exit_price=24150.0, reason="target")

    assert logged[0]["points"] == 50.0
    assert logged[0]["pnl_inr"] == 50.0 * 65
    assert cleared == ["p1"]


def test_finalize_close_short_points_and_pnl(monkeypatch):
    logged = []
    monkeypatch.setattr(future_strategy.state_store, "log_future_signal", lambda e: logged.append(e))
    monkeypatch.setattr(future_strategy.state_store, "close_future_position", lambda pid: None)

    # SHORT profits when price FALLS - entry 24100, exit 24050 -> +50 points.
    position = {"id": "p1", "direction": "SHORT", "entry_price": 24100.0, "quantity": 65}
    future_strategy._finalize_close(position, exit_price=24050.0, reason="target")

    assert logged[0]["points"] == 50.0
    assert logged[0]["pnl_inr"] == 50.0 * 65


# --- _is_trailing_active ---

def test_is_trailing_active_long(monkeypatch):
    monkeypatch.setattr(future_strategy.state_store, "update_future_position", lambda pid, u: None)
    position = {"id": "p1", "direction": "LONG", "entry_price": 24100.0, "stop_loss": 24075.0}  # 1R = 25
    assert future_strategy._is_trailing_active(position, price=24124.0) is False  # +24, not yet 1R
    assert future_strategy._is_trailing_active(position, price=24126.0) is True  # +26, past 1R


def test_is_trailing_active_short(monkeypatch):
    monkeypatch.setattr(future_strategy.state_store, "update_future_position", lambda pid, u: None)
    position = {"id": "p1", "direction": "SHORT", "entry_price": 24100.0, "stop_loss": 24125.0}  # 1R = 25
    assert future_strategy._is_trailing_active(position, price=24076.0) is False  # +24, not yet 1R
    assert future_strategy._is_trailing_active(position, price=24074.0) is True  # +26, past 1R


def test_is_trailing_active_already_active_stays_active(monkeypatch):
    position = {"id": "p1", "direction": "LONG", "entry_price": 24100.0, "stop_loss": 24075.0, "trailing_active": True}
    assert future_strategy._is_trailing_active(position, price=24000.0) is True  # even at a loss now


# --- _manage_open_positions ---

def test_manage_open_positions_long_hits_stop(monkeypatch):
    closed = []
    monkeypatch.setattr(future_strategy.state_store, "get_future_positions", lambda: [
        {"id": "p1", "direction": "LONG", "entry_price": 24100.0, "stop_loss": 24075.0, "target": 24150.0, "entry_time": "2026-01-05 09:20:00"},
    ])
    monkeypatch.setattr(future_strategy, "_current_future_price", lambda future: 24070.0)
    monkeypatch.setattr(future_strategy, "_finalize_close", lambda position, exit_price, reason: closed.append((exit_price, reason)))

    future_strategy._manage_open_positions(kite=object(), future=FUTURE, timeframe="1m")

    assert closed == [(24075.0, "stop_loss")]


def test_manage_open_positions_short_hits_stop(monkeypatch):
    closed = []
    monkeypatch.setattr(future_strategy.state_store, "get_future_positions", lambda: [
        {"id": "p1", "direction": "SHORT", "entry_price": 24100.0, "stop_loss": 24125.0, "target": 24050.0, "entry_time": "2026-01-05 09:20:00"},
    ])
    monkeypatch.setattr(future_strategy, "_current_future_price", lambda future: 24130.0)
    monkeypatch.setattr(future_strategy, "_finalize_close", lambda position, exit_price, reason: closed.append((exit_price, reason)))

    future_strategy._manage_open_positions(kite=object(), future=FUTURE, timeframe="1m")

    assert closed == [(24125.0, "stop_loss")]


def test_manage_open_positions_short_hits_target(monkeypatch):
    # Target (24090) sits CLOSER than the trailing-trigger threshold (1R =
    # 25pts away at 24075) - risk=25, so a price of 24090 is only 10pts of
    # profit, not yet enough to engage trailing, letting the fixed target
    # actually govern the exit (matches every other strategy's own real
    # trail_trigger_r=1.0 < target_rr=1.5 relationship - target only ever
    # fires before trailing on a SHORT/LONG-in-profit-but-under-1R move).
    closed = []
    monkeypatch.setattr(future_strategy.state_store, "get_future_positions", lambda: [
        {"id": "p1", "direction": "SHORT", "entry_price": 24100.0, "stop_loss": 24125.0, "target": 24090.0, "entry_time": "2026-01-05 09:20:00"},
    ])
    monkeypatch.setattr(future_strategy, "_current_future_price", lambda future: 24090.0)
    monkeypatch.setattr(future_strategy, "_finalize_close", lambda position, exit_price, reason: closed.append((exit_price, reason)))
    monkeypatch.setattr(future_strategy.state_store, "update_future_position", lambda pid, u: None)
    monkeypatch.setattr(future_strategy.ist_time, "is_past_ist_time", lambda t: False)

    future_strategy._manage_open_positions(kite=object(), future=FUTURE, timeframe="1m")

    assert closed == [(24090.0, "target")]


def test_manage_open_positions_eod_squareoff(monkeypatch):
    closed = []
    monkeypatch.setattr(future_strategy.state_store, "get_future_positions", lambda: [
        {"id": "p1", "direction": "LONG", "entry_price": 24100.0, "stop_loss": 24075.0, "target": 24200.0, "entry_time": "2026-01-05 09:20:00"},
    ])
    monkeypatch.setattr(future_strategy, "_current_future_price", lambda future: 24110.0)
    monkeypatch.setattr(future_strategy, "_finalize_close", lambda position, exit_price, reason: closed.append((exit_price, reason)))
    monkeypatch.setattr(future_strategy.ist_time, "is_past_ist_time", lambda t: True)

    future_strategy._manage_open_positions(kite=object(), future=FUTURE, timeframe="1m")

    assert closed == [(24110.0, "eod_squareoff")]


def test_manage_open_positions_no_positions_is_noop(monkeypatch):
    monkeypatch.setattr(future_strategy.state_store, "get_future_positions", lambda: [])
    future_strategy._manage_open_positions(kite=object(), future=FUTURE, timeframe="1m")  # no error


# --- _enter_position ---

def test_enter_position_stores_paper_position(monkeypatch):
    stored = []
    logged = []
    monkeypatch.setattr(future_strategy, "_current_future_price", lambda future: 24101.5)
    monkeypatch.setattr(future_strategy.state_store, "add_future_position", lambda p: stored.append(p) or "pos1")
    monkeypatch.setattr(future_strategy.state_store, "increment_future_trades_today", lambda: 1)
    monkeypatch.setattr(future_strategy.state_store, "log_future_signal", lambda e: logged.append(e))

    signal = {
        "date": datetime.datetime(2026, 1, 5, 9, 30), "direction": "LONG",
        "entry_price": 24100.0, "stop_loss": 24075.0, "target": 24150.0,
    }
    future_strategy._enter_position(signal, kite=object(), future=FUTURE)

    assert len(stored) == 1
    pos = stored[0]
    assert pos["direction"] == "LONG"
    assert pos["entry_price"] == 24101.5  # live quote, not the stale signal snapshot
    assert pos["stop_loss"] == 24075.0
    assert pos["target"] == 24150.0
    assert pos["quantity"] == future_strategy.FUTURE_STRATEGY_LOTS_PER_TRADE * FUTURE["lot_size"]
    assert pos["entry_order_id"].startswith("PAPER-")
    assert logged[0]["event"] == "entry"


def test_enter_position_falls_back_to_signal_price_when_no_live_quote(monkeypatch):
    stored = []
    monkeypatch.setattr(future_strategy, "_current_future_price", lambda future: None)
    monkeypatch.setattr(future_strategy.state_store, "add_future_position", lambda p: stored.append(p) or "pos1")
    monkeypatch.setattr(future_strategy.state_store, "increment_future_trades_today", lambda: 1)
    monkeypatch.setattr(future_strategy.state_store, "log_future_signal", lambda e: None)

    signal = {
        "date": datetime.datetime(2026, 1, 5, 9, 30), "direction": "SHORT",
        "entry_price": 24100.0, "stop_loss": 24125.0, "target": 24050.0,
    }
    future_strategy._enter_position(signal, kite=object(), future=FUTURE)

    assert stored[0]["entry_price"] == 24100.0


# --- _check_for_entry_signal ---

_BIAS_CANDLES = [candle(0, 100, 100, 100), candle(5, 100, 100, 100)]
_ENTRY_CANDLES = [candle(0, 100, 100, 100), candle(1, 100, 100, 100)]


def test_check_for_entry_signal_skips_when_position_already_open(monkeypatch):
    monkeypatch.setattr(future_strategy.state_store, "get_future_positions", lambda: [{"id": "p1"}])
    entered = []
    monkeypatch.setattr(future_strategy, "_enter_position", lambda *a, **k: entered.append(1))

    future_strategy._check_for_entry_signal(kite=object(), future=FUTURE, bias_candles=_BIAS_CANDLES, entry_candles=_ENTRY_CANDLES, max_trades_per_day=2)

    assert entered == []


def test_check_for_entry_signal_skips_when_max_trades_reached(monkeypatch):
    monkeypatch.setattr(future_strategy.state_store, "get_future_positions", lambda: [])
    monkeypatch.setattr(future_strategy.state_store, "get_future_trades_today", lambda: 2)
    entered = []
    monkeypatch.setattr(future_strategy, "_enter_position", lambda *a, **k: entered.append(1))

    future_strategy._check_for_entry_signal(kite=object(), future=FUTURE, bias_candles=_BIAS_CANDLES, entry_candles=_ENTRY_CANDLES, max_trades_per_day=2)

    assert entered == []


def test_check_for_entry_signal_enters_on_a_real_signal(monkeypatch):
    monkeypatch.setattr(future_strategy.state_store, "get_future_positions", lambda: [])
    monkeypatch.setattr(future_strategy.state_store, "get_future_trades_today", lambda: 0)
    monkeypatch.setattr(future_strategy.state_store, "get_future_last_processed_signal_at", lambda: None)
    monkeypatch.setattr(future_strategy.state_store, "set_future_last_processed_signal_at", lambda v: None)
    monkeypatch.setattr(future_strategy, "is_signal_stale", lambda date: False)

    fake_signal = {"date": datetime.datetime(2026, 1, 5, 9, 30), "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 115}
    monkeypatch.setattr(future_strategy, "detect_signals", lambda bias, entry, max_stoploss_points: [fake_signal])

    entered = []
    monkeypatch.setattr(future_strategy, "_enter_position", lambda signal, kite, future: entered.append(signal))

    future_strategy._check_for_entry_signal(kite=object(), future=FUTURE, bias_candles=_BIAS_CANDLES, entry_candles=_ENTRY_CANDLES, max_trades_per_day=2)

    assert entered == [fake_signal]


def test_check_for_entry_signal_skips_a_stale_signal(monkeypatch):
    monkeypatch.setattr(future_strategy.state_store, "get_future_positions", lambda: [])
    monkeypatch.setattr(future_strategy.state_store, "get_future_trades_today", lambda: 0)
    monkeypatch.setattr(future_strategy.state_store, "get_future_last_processed_signal_at", lambda: None)
    monkeypatch.setattr(future_strategy.state_store, "set_future_last_processed_signal_at", lambda v: None)
    monkeypatch.setattr(future_strategy, "is_signal_stale", lambda date: True)
    logged = []
    monkeypatch.setattr(future_strategy.state_store, "log_future_signal", lambda e: logged.append(e))

    fake_signal = {"date": datetime.datetime(2026, 1, 5, 9, 30), "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 115}
    monkeypatch.setattr(future_strategy, "detect_signals", lambda bias, entry, max_stoploss_points: [fake_signal])

    entered = []
    monkeypatch.setattr(future_strategy, "_enter_position", lambda *a, **k: entered.append(1))

    future_strategy._check_for_entry_signal(kite=object(), future=FUTURE, bias_candles=_BIAS_CANDLES, entry_candles=_ENTRY_CANDLES, max_trades_per_day=2)

    assert entered == []
    assert logged[0]["reason"] == "signal_stale"
