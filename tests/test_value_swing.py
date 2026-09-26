import datetime

from app.services import value_swing


class FakeKite:
    def __init__(self, candles_by_token=None):
        self.candles_by_token = candles_by_token or {}

    def historical_data(self, token, from_dt, to_dt, interval):
        return self.candles_by_token.get(token, [])


def daily_candle(day_offset, close, high=None, low=None, open=None, volume=100, day=datetime.date(2026, 1, 5)):
    d = day + datetime.timedelta(days=day_offset)
    return {
        "date": d, "open": close if open is None else open,
        "high": close if high is None else high, "low": close if low is None else low,
        "close": close, "volume": volume,
    }


# --- _check_pending_outcomes ---

def test_check_pending_outcomes_long_target_hit(monkeypatch):
    logged = []
    monkeypatch.setattr(value_swing.state_store, "set_stock_signal_outcome", lambda doc_id, outcome: logged.append((doc_id, outcome)))
    signal_date = str(daily_candle(0, 100)["date"])
    pending = [{"id": "sig1", "symbol": "RELIANCE", "date": signal_date, "entry_price": 100, "stop_loss": 90, "target": 110}]
    candles = [daily_candle(0, 100), daily_candle(1, 105, high=112, low=104)]

    value_swing._check_pending_outcomes("RELIANCE", candles, pending)

    assert logged[0][0] == "sig1"
    assert logged[0][1]["outcome"] == "target_hit"
    assert logged[0][1]["points"] == 10  # 110 - 100


def test_check_pending_outcomes_long_stop_hit(monkeypatch):
    logged = []
    monkeypatch.setattr(value_swing.state_store, "set_stock_signal_outcome", lambda doc_id, outcome: logged.append((doc_id, outcome)))
    signal_date = str(daily_candle(0, 100)["date"])
    pending = [{"id": "sig1", "symbol": "RELIANCE", "date": signal_date, "entry_price": 100, "stop_loss": 90, "target": 110}]
    candles = [daily_candle(0, 100), daily_candle(1, 92, high=95, low=85)]

    value_swing._check_pending_outcomes("RELIANCE", candles, pending)

    assert logged[0][1]["outcome"] == "stop_hit"
    assert logged[0][1]["points"] == -10  # 90 - 100


def test_check_pending_outcomes_ignores_other_symbols(monkeypatch):
    logged = []
    monkeypatch.setattr(value_swing.state_store, "set_stock_signal_outcome", lambda doc_id, outcome: logged.append((doc_id, outcome)))
    pending = [{"id": "sig1", "symbol": "TCS", "date": str(daily_candle(0, 100)["date"]), "entry_price": 100, "stop_loss": 90, "target": 110}]
    candles = [daily_candle(0, 100), daily_candle(1, 92, high=95, low=85)]

    value_swing._check_pending_outcomes("RELIANCE", candles, pending)
    assert logged == []


# --- run_scan ---

def test_run_scan_skips_when_no_fundamentals(monkeypatch):
    monkeypatch.setattr(value_swing.fundamentals, "get_cached_fundamentals", lambda: {})
    screen_calls = []
    monkeypatch.setattr(value_swing.fundamentals, "screen_by_fundamentals", lambda *a, **k: screen_calls.append(1) or set())

    value_swing.run_scan(FakeKite())
    assert screen_calls == []  # never even tries to screen without fundamentals


def test_run_scan_logs_a_new_signal_for_a_screened_symbol(monkeypatch):
    monkeypatch.setattr(value_swing.fundamentals, "get_cached_fundamentals", lambda: {"RELIANCE": {"pe": 10, "pb": 1}})
    monkeypatch.setattr(value_swing.fundamentals, "screen_by_fundamentals", lambda *a, **k: {"RELIANCE"})
    monkeypatch.setattr(value_swing.instruments, "wide_universe_instrument_tokens", lambda kite: {"RELIANCE": 111})
    monkeypatch.setattr(value_swing.state_store, "get_pending_stock_signals", lambda: [])
    monkeypatch.setattr(value_swing, "_fetch_daily_candles", lambda kite, token: [daily_candle(0, 100), daily_candle(1, 105)])
    monkeypatch.setattr(
        value_swing.value_swing_detection, "detect_signals",
        lambda candles, **k: [{"date": candles[-1]["date"], "direction": "LONG", "entry_price": 105, "stop_loss": 95, "target": 120, "criteria": {}}],
    )
    monkeypatch.setattr(value_swing.state_store, "get_stock_watchlist_marker", lambda key: None)
    marker_calls = []
    monkeypatch.setattr(value_swing.state_store, "set_stock_watchlist_marker", lambda key, value: marker_calls.append((key, value)))
    logged = []
    monkeypatch.setattr(value_swing.state_store, "log_stock_signal", lambda event: logged.append(event))
    monkeypatch.setattr(value_swing, "_check_pending_outcomes", lambda *a, **k: None)
    monkeypatch.setattr(value_swing.time, "sleep", lambda s: None)

    value_swing.run_scan(FakeKite())

    assert len(logged) == 1
    assert logged[0]["symbol"] == "RELIANCE"
    assert logged[0]["strategy"] == "value_swing"
    assert logged[0]["pe"] == 10
    assert logged[0]["pb"] == 1
    assert marker_calls == [("RELIANCE:value_swing", str(daily_candle(1, 105)["date"]))]


def test_run_scan_does_not_relog_the_same_signal_twice(monkeypatch):
    monkeypatch.setattr(value_swing.fundamentals, "get_cached_fundamentals", lambda: {"RELIANCE": {"pe": 10, "pb": 1}})
    monkeypatch.setattr(value_swing.fundamentals, "screen_by_fundamentals", lambda *a, **k: {"RELIANCE"})
    monkeypatch.setattr(value_swing.instruments, "wide_universe_instrument_tokens", lambda kite: {"RELIANCE": 111})
    monkeypatch.setattr(value_swing.state_store, "get_pending_stock_signals", lambda: [])
    signal_date = daily_candle(1, 105)["date"]
    monkeypatch.setattr(value_swing, "_fetch_daily_candles", lambda kite, token: [daily_candle(0, 100), daily_candle(1, 105)])
    monkeypatch.setattr(
        value_swing.value_swing_detection, "detect_signals",
        lambda candles, **k: [{"date": signal_date, "direction": "LONG", "entry_price": 105, "stop_loss": 95, "target": 120, "criteria": {}}],
    )
    # Marker already matches this exact signal's date - already logged.
    monkeypatch.setattr(value_swing.state_store, "get_stock_watchlist_marker", lambda key: str(signal_date))
    logged = []
    monkeypatch.setattr(value_swing.state_store, "log_stock_signal", lambda event: logged.append(event))
    monkeypatch.setattr(value_swing, "_check_pending_outcomes", lambda *a, **k: None)
    monkeypatch.setattr(value_swing.time, "sleep", lambda s: None)

    value_swing.run_scan(FakeKite())
    assert logged == []


def test_run_scan_skips_symbol_with_no_resolvable_token(monkeypatch):
    monkeypatch.setattr(value_swing.fundamentals, "get_cached_fundamentals", lambda: {"RELIANCE": {"pe": 10, "pb": 1}})
    monkeypatch.setattr(value_swing.fundamentals, "screen_by_fundamentals", lambda *a, **k: {"RELIANCE"})
    monkeypatch.setattr(value_swing.instruments, "wide_universe_instrument_tokens", lambda kite: {})
    monkeypatch.setattr(value_swing.state_store, "get_pending_stock_signals", lambda: [])
    fetch_calls = []
    monkeypatch.setattr(value_swing, "_fetch_daily_candles", lambda kite, token: fetch_calls.append(1) or [])

    value_swing.run_scan(FakeKite())
    assert fetch_calls == []


# --- _tick ---

def test_tick_skips_when_not_authenticated(monkeypatch):
    monkeypatch.setattr(value_swing.kite_client, "is_authenticated", lambda: False)
    scan_calls = []
    monkeypatch.setattr(value_swing, "run_scan", lambda kite: scan_calls.append(1))

    value_swing._tick()
    assert scan_calls == []


def test_tick_skips_when_already_scanned_today(monkeypatch):
    monkeypatch.setattr(value_swing.kite_client, "is_authenticated", lambda: True)
    today = value_swing.ist_time.now_ist().date().isoformat()
    monkeypatch.setattr(value_swing.state_store, "get_value_swing_last_scan_date", lambda: today)
    scan_calls = []
    monkeypatch.setattr(value_swing, "run_scan", lambda kite: scan_calls.append(1))

    value_swing._tick()
    assert scan_calls == []


def test_tick_scans_and_marks_done_when_not_yet_scanned_today(monkeypatch):
    monkeypatch.setattr(value_swing.kite_client, "is_authenticated", lambda: True)
    monkeypatch.setattr(value_swing.state_store, "get_value_swing_last_scan_date", lambda: "2020-01-01")
    monkeypatch.setattr(value_swing.kite_client, "get_kite", lambda: FakeKite())
    scan_calls = []
    monkeypatch.setattr(value_swing, "run_scan", lambda kite: scan_calls.append(1))
    marked = []
    monkeypatch.setattr(value_swing.state_store, "set_value_swing_last_scan_date", lambda date_str: marked.append(date_str))

    value_swing._tick()
    assert scan_calls == [1]
    assert marked == [value_swing.ist_time.now_ist().date().isoformat()]


def test_tick_marks_scan_done_even_if_run_scan_raises(monkeypatch):
    monkeypatch.setattr(value_swing.kite_client, "is_authenticated", lambda: True)
    monkeypatch.setattr(value_swing.state_store, "get_value_swing_last_scan_date", lambda: "2020-01-01")
    monkeypatch.setattr(value_swing.kite_client, "get_kite", lambda: FakeKite())

    def raising_scan(kite):
        raise RuntimeError("boom")

    monkeypatch.setattr(value_swing, "run_scan", raising_scan)
    marked = []
    monkeypatch.setattr(value_swing.state_store, "set_value_swing_last_scan_date", lambda date_str: marked.append(date_str))

    try:
        value_swing._tick()
    except RuntimeError:
        pass
    assert marked == [value_swing.ist_time.now_ist().date().isoformat()]
