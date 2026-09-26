import datetime

from app.services import vwap_slope_strategy

SELECTED_OPTION = {
    "tradingsymbol": "NIFTY26710CE24200", "strike": 24200, "lot_size": 25, "delta": 0.35, "ltp": 120.0,
    "expiry": "2026-07-10", "expiry_type": "weekly", "instrument_token": 999001,
}


def candle(minute, high, low, close, day=datetime.date(2026, 1, 5)):
    dt = datetime.datetime.combine(day, datetime.time(9, 30)) + datetime.timedelta(minutes=minute)
    return {"date": dt, "open": close, "high": high, "low": low, "close": close, "volume": 100}


# --- _paper_fill ---

def test_paper_fill_never_touches_a_real_order():
    result = vwap_slope_strategy._paper_fill("BUY", 120.0)
    assert result["order_id"].startswith("PAPER-")
    assert result["status"] == "paper_fill"
    assert result["price"] == 120.0


# --- _current_option_price ---

def test_current_option_price_reads_plain_option_quotes_cache(monkeypatch):
    position = {"option_tradingsymbol": "NIFTY_CE_24200"}
    monkeypatch.setattr(
        vwap_slope_strategy.market_data, "get_cache",
        lambda: {"option_quotes": {"NFO:NIFTY_CE_24200": {"last_price": 88.5}}},
    )
    assert vwap_slope_strategy._current_option_price(position) == 88.5


def test_current_option_price_none_when_absent(monkeypatch):
    position = {"option_tradingsymbol": "NIFTY_CE_99999"}
    monkeypatch.setattr(
        vwap_slope_strategy.market_data, "get_cache",
        lambda: {"option_quotes": {}, "rolled_forward_option_quotes": {}},
    )
    assert vwap_slope_strategy._current_option_price(position) is None


# --- _finalize_close ---

def test_finalize_close_points_and_pnl(monkeypatch):
    logged = []
    cleared = []
    monkeypatch.setattr(vwap_slope_strategy.state_store, "log_vwap_slope_signal", lambda e: logged.append(e))
    monkeypatch.setattr(vwap_slope_strategy.state_store, "close_vwap_slope_position", lambda pid: cleared.append(pid))

    position = {"id": "p1", "entry_price": 100.0, "quantity": 25}
    vwap_slope_strategy._finalize_close(position, exit_price=115.0, reason="target")

    assert logged[0]["points"] == 15.0
    assert logged[0]["pnl_inr"] == 15.0 * 25
    assert cleared == ["p1"]


# --- _is_trailing_active ---

def test_is_trailing_active(monkeypatch):
    monkeypatch.setattr(vwap_slope_strategy.state_store, "update_vwap_slope_position", lambda pid, u: None)
    position = {"id": "p1", "entry_price": 100.0, "stop_loss": 90.0}  # 1R = 10
    assert vwap_slope_strategy._is_trailing_active(position, price=109.0) is False
    assert vwap_slope_strategy._is_trailing_active(position, price=111.0) is True


# --- _manage_open_positions ---

def test_manage_open_positions_hits_stop(monkeypatch):
    closed = []
    monkeypatch.setattr(vwap_slope_strategy.state_store, "get_vwap_slope_positions", lambda: [
        {"id": "p1", "entry_price": 100.0, "stop_loss": 90.0, "target": 130.0, "entry_time": "2026-01-05 09:35:00", "option_instrument_token": 1},
    ])
    monkeypatch.setattr(vwap_slope_strategy, "_current_option_price", lambda position: 89.0)
    monkeypatch.setattr(vwap_slope_strategy, "_finalize_close", lambda position, exit_price, reason: closed.append((exit_price, reason)))

    vwap_slope_strategy._manage_open_positions(kite=object(), timeframe="1m")

    assert closed == [(90.0, "stop_loss")]


def test_manage_open_positions_hits_target(monkeypatch):
    closed = []
    monkeypatch.setattr(vwap_slope_strategy.state_store, "get_vwap_slope_positions", lambda: [
        {"id": "p1", "entry_price": 100.0, "stop_loss": 90.0, "target": 105.0, "entry_time": "2026-01-05 09:35:00", "option_instrument_token": 1},
    ])
    # Only +5 profit, below the 1R (10) trailing trigger, so the fixed target still applies.
    monkeypatch.setattr(vwap_slope_strategy, "_current_option_price", lambda position: 105.0)
    monkeypatch.setattr(vwap_slope_strategy, "_finalize_close", lambda position, exit_price, reason: closed.append((exit_price, reason)))
    monkeypatch.setattr(vwap_slope_strategy.state_store, "update_vwap_slope_position", lambda pid, u: None)
    monkeypatch.setattr(vwap_slope_strategy.ist_time, "is_past_ist_time", lambda t: False)

    vwap_slope_strategy._manage_open_positions(kite=object(), timeframe="1m")

    assert closed == [(105.0, "target")]


def test_manage_open_positions_eod_squareoff(monkeypatch):
    closed = []
    monkeypatch.setattr(vwap_slope_strategy.state_store, "get_vwap_slope_positions", lambda: [
        {"id": "p1", "entry_price": 100.0, "stop_loss": 90.0, "target": 130.0, "entry_time": "2026-01-05 09:35:00", "option_instrument_token": 1},
    ])
    monkeypatch.setattr(vwap_slope_strategy, "_current_option_price", lambda position: 103.0)
    monkeypatch.setattr(vwap_slope_strategy, "_finalize_close", lambda position, exit_price, reason: closed.append((exit_price, reason)))
    monkeypatch.setattr(vwap_slope_strategy.ist_time, "is_past_ist_time", lambda t: True)

    vwap_slope_strategy._manage_open_positions(kite=object(), timeframe="1m")

    assert closed == [(103.0, "eod_squareoff")]


def test_manage_open_positions_no_positions_is_noop(monkeypatch):
    monkeypatch.setattr(vwap_slope_strategy.state_store, "get_vwap_slope_positions", lambda: [])
    vwap_slope_strategy._manage_open_positions(kite=object(), timeframe="1m")  # no error


# --- _enter_position ---

def test_enter_position_stores_paper_position(monkeypatch):
    stored = []
    logged = []
    monkeypatch.setattr(vwap_slope_strategy.options_selector, "select_strike_by_delta", lambda kite, direction, **kwargs: SELECTED_OPTION)
    monkeypatch.setattr(vwap_slope_strategy, "_fetch_option_candles_today", lambda kite, instrument_token, timeframe: [])
    monkeypatch.setattr(vwap_slope_strategy, "compute_dynamic_lots", lambda kite, risk, lot_size: 2)
    monkeypatch.setattr(vwap_slope_strategy.state_store, "add_vwap_slope_position", lambda p: stored.append(p) or "pos1")
    monkeypatch.setattr(vwap_slope_strategy.state_store, "increment_vwap_slope_trades_today", lambda: 1)
    monkeypatch.setattr(vwap_slope_strategy.state_store, "log_vwap_slope_signal", lambda e: logged.append(e))

    signal = {"date": datetime.datetime(2026, 1, 5, 9, 30), "direction": "LONG", "entry_price": 24150, "stop_loss": 24100, "target": 24250}
    vwap_slope_strategy._enter_position(signal, kite=object(), timeframe="1m")

    assert len(stored) == 1
    pos = stored[0]
    assert pos["direction"] == "LONG"
    assert pos["entry_price"] == 120.0
    assert pos["stop_loss"] == 96.0  # 120 * (1 - 0.20), no swing-low data
    assert pos["target"] == 156.0  # 120 + 1.5 * 24
    assert pos["quantity"] == 2 * 25  # dynamic_lots(2) * lot_size(25)
    assert pos["entry_order_id"].startswith("PAPER-")
    assert logged[0]["event"] == "entry"


def test_enter_position_clamps_lots_to_max(monkeypatch):
    stored = []
    monkeypatch.setattr(vwap_slope_strategy.options_selector, "select_strike_by_delta", lambda kite, direction, **kwargs: SELECTED_OPTION)
    monkeypatch.setattr(vwap_slope_strategy, "_fetch_option_candles_today", lambda kite, instrument_token, timeframe: [])
    monkeypatch.setattr(vwap_slope_strategy, "compute_dynamic_lots", lambda kite, risk, lot_size: 7)
    monkeypatch.setattr(vwap_slope_strategy.state_store, "add_vwap_slope_position", lambda p: stored.append(p) or "pos1")
    monkeypatch.setattr(vwap_slope_strategy.state_store, "increment_vwap_slope_trades_today", lambda: 1)
    monkeypatch.setattr(vwap_slope_strategy.state_store, "log_vwap_slope_signal", lambda e: None)

    signal = {"date": datetime.datetime(2026, 1, 5, 9, 30), "direction": "LONG", "entry_price": 24150, "stop_loss": 24100, "target": 24250}
    vwap_slope_strategy._enter_position(signal, kite=object(), timeframe="1m")

    assert stored[0]["quantity"] == vwap_slope_strategy.MAX_LOTS_PER_TRADE * 25


def test_enter_position_skips_when_no_strike_in_delta_band(monkeypatch):
    logged = []
    monkeypatch.setattr(vwap_slope_strategy.options_selector, "select_strike_by_delta", lambda kite, direction, **kwargs: None)
    monkeypatch.setattr(vwap_slope_strategy.state_store, "log_vwap_slope_signal", lambda e: logged.append(e))

    signal = {"date": datetime.datetime(2026, 1, 5, 9, 30), "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 115}
    vwap_slope_strategy._enter_position(signal, kite=object(), timeframe="1m")

    assert logged[-1]["reason"] == "no_strike_in_delta_band"


def test_enter_position_skips_when_margin_cant_cover_one_lot(monkeypatch):
    logged = []
    stored = []
    monkeypatch.setattr(vwap_slope_strategy.options_selector, "select_strike_by_delta", lambda kite, direction, **kwargs: SELECTED_OPTION)
    monkeypatch.setattr(vwap_slope_strategy, "_fetch_option_candles_today", lambda kite, instrument_token, timeframe: [])
    monkeypatch.setattr(vwap_slope_strategy, "compute_dynamic_lots", lambda kite, risk, lot_size: 0)
    monkeypatch.setattr(vwap_slope_strategy.state_store, "add_vwap_slope_position", lambda p: stored.append(p))
    monkeypatch.setattr(vwap_slope_strategy.state_store, "log_vwap_slope_signal", lambda e: logged.append(e))

    signal = {"date": datetime.datetime(2026, 1, 5, 9, 30), "direction": "LONG", "entry_price": 24150, "stop_loss": 24100, "target": 24250}
    vwap_slope_strategy._enter_position(signal, kite=object(), timeframe="1m")

    assert stored == []
    assert logged[-1]["reason"] == "insufficient_margin"


# --- _check_for_entry_signal ---

_BIAS_CANDLES = [candle(0, 100, 100, 100), candle(5, 100, 100, 100)]
_ENTRY_CANDLES = [candle(0, 100, 100, 100), candle(1, 100, 100, 100)]


def test_check_for_entry_signal_skips_when_max_trades_reached(monkeypatch):
    monkeypatch.setattr(vwap_slope_strategy.state_store, "get_vwap_slope_trades_today", lambda: 2)
    entered = []
    monkeypatch.setattr(vwap_slope_strategy, "_enter_position", lambda *a, **k: entered.append(1))

    vwap_slope_strategy._check_for_entry_signal(kite=object(), bias_candles=_BIAS_CANDLES, entry_candles=_ENTRY_CANDLES, timeframe="1m", max_trades_per_day=2)

    assert entered == []


def test_check_for_entry_signal_passes_require_slope_true(monkeypatch):
    monkeypatch.setattr(vwap_slope_strategy.state_store, "get_vwap_slope_trades_today", lambda: 0)
    monkeypatch.setattr(vwap_slope_strategy.state_store, "get_vwap_slope_last_processed_signal_at", lambda: None)
    monkeypatch.setattr(vwap_slope_strategy.state_store, "set_vwap_slope_last_processed_signal_at", lambda v: None)
    monkeypatch.setattr(vwap_slope_strategy, "is_signal_stale", lambda date: False)

    captured_kwargs = {}

    def fake_detect_signals(bias, entry, **kwargs):
        captured_kwargs.update(kwargs)
        return [{"date": datetime.datetime(2026, 1, 5, 9, 30), "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 115}]

    monkeypatch.setattr(vwap_slope_strategy, "detect_signals", fake_detect_signals)
    entered = []
    monkeypatch.setattr(vwap_slope_strategy, "_enter_position", lambda signal, kite, timeframe: entered.append(signal))

    vwap_slope_strategy._check_for_entry_signal(kite=object(), bias_candles=_BIAS_CANDLES, entry_candles=_ENTRY_CANDLES, timeframe="1m", max_trades_per_day=2)

    assert captured_kwargs["require_slope"] is True
    assert len(entered) == 1


def test_check_for_entry_signal_skips_a_stale_signal(monkeypatch):
    monkeypatch.setattr(vwap_slope_strategy.state_store, "get_vwap_slope_trades_today", lambda: 0)
    monkeypatch.setattr(vwap_slope_strategy.state_store, "get_vwap_slope_last_processed_signal_at", lambda: None)
    monkeypatch.setattr(vwap_slope_strategy.state_store, "set_vwap_slope_last_processed_signal_at", lambda v: None)
    monkeypatch.setattr(vwap_slope_strategy, "is_signal_stale", lambda date: True)
    logged = []
    monkeypatch.setattr(vwap_slope_strategy.state_store, "log_vwap_slope_signal", lambda e: logged.append(e))
    monkeypatch.setattr(vwap_slope_strategy, "detect_signals", lambda bias, entry, **kwargs: [
        {"date": datetime.datetime(2026, 1, 5, 9, 30), "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 115}
    ])
    entered = []
    monkeypatch.setattr(vwap_slope_strategy, "_enter_position", lambda *a, **k: entered.append(1))

    vwap_slope_strategy._check_for_entry_signal(kite=object(), bias_candles=_BIAS_CANDLES, entry_candles=_ENTRY_CANDLES, timeframe="1m", max_trades_per_day=2)

    assert entered == []
    assert logged[0]["reason"] == "signal_stale"
