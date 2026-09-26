import datetime

from app.services import stock_watchlist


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


# --- _log_new_signals (dedup marker) ---

def test_log_new_signals_logs_once_then_dedups_same_signal(monkeypatch):
    logged = []
    markers = {}
    monkeypatch.setattr(stock_watchlist.state_store, "get_stock_watchlist_marker", lambda k: markers.get(k))
    monkeypatch.setattr(stock_watchlist.state_store, "set_stock_watchlist_marker", lambda k, v: markers.update({k: v}))
    monkeypatch.setattr(stock_watchlist.state_store, "log_stock_signal", lambda e: logged.append(e))

    signals = [{"date": "2026-07-07", "direction": "LONG", "entry_price": 100.0, "stop_loss": 95.0, "target": 110.0}]
    stock_watchlist._log_new_signals("RELIANCE", "golden_cross", signals, {"pe": 15.0, "pb": 2.0}, "2026-07-07")
    stock_watchlist._log_new_signals("RELIANCE", "golden_cross", signals, {"pe": 15.0, "pb": 2.0}, "2026-07-07")  # same signal again - must not re-log

    assert len(logged) == 1
    assert logged[0]["symbol"] == "RELIANCE"
    assert logged[0]["strategy"] == "golden_cross"
    assert logged[0]["direction"] == "LONG"
    assert logged[0]["pe"] == 15.0
    assert logged[0]["pb"] == 2.0


def test_log_new_signals_defaults_pe_pb_to_none_when_fundamentals_missing(monkeypatch):
    logged = []
    monkeypatch.setattr(stock_watchlist.state_store, "get_stock_watchlist_marker", lambda k: None)
    monkeypatch.setattr(stock_watchlist.state_store, "set_stock_watchlist_marker", lambda k, v: None)
    monkeypatch.setattr(stock_watchlist.state_store, "log_stock_signal", lambda e: logged.append(e))

    signals = [{"date": "2026-07-07", "direction": "LONG", "entry_price": 100.0, "stop_loss": 95.0, "target": 110.0}]
    stock_watchlist._log_new_signals("RELIANCE", "golden_cross", signals, {}, "2026-07-07")

    assert logged[0]["pe"] is None
    assert logged[0]["pb"] is None


def test_log_new_signals_does_nothing_when_no_signals(monkeypatch):
    logged = []
    monkeypatch.setattr(stock_watchlist.state_store, "log_stock_signal", lambda e: logged.append(e))
    stock_watchlist._log_new_signals("RELIANCE", "golden_cross", [], {"pe": 15.0, "pb": 2.0}, "2026-07-07")
    assert logged == []


def test_log_new_signals_skips_stale_signal_from_backfilled_history(monkeypatch):
    # detect_*'s own scan covers the FULL fetched lookback window, not just
    # the most recent day - if the latest signal found anywhere in that
    # window isn't actually from the latest candle scanned, it's backfill
    # noise (e.g. a setup from months ago), not a live actionable alert.
    logged = []
    monkeypatch.setattr(stock_watchlist.state_store, "get_stock_watchlist_marker", lambda k: None)
    monkeypatch.setattr(stock_watchlist.state_store, "log_stock_signal", lambda e: logged.append(e))

    signals = [{"date": "2026-03-04", "direction": "LONG", "entry_price": 100.0, "stop_loss": 95.0, "target": 110.0}]
    stock_watchlist._log_new_signals("URBANCO", "near_low_reversal", signals, {}, "2026-08-10")
    assert logged == []


# --- process_symbol ---

def test_process_symbol_logs_golden_death_and_near_low_signals(monkeypatch):
    candles = [daily_candle(0, 100), daily_candle(1, 105)]
    latest_date = candles[-1]["date"]

    monkeypatch.setattr(
        stock_watchlist.watchlist_detection, "detect_golden_death_cross_signals",
        lambda c: [
            {"date": latest_date, "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 120},
            {"date": latest_date, "direction": "SHORT", "entry_price": 100, "stop_loss": 110, "target": 80},
        ],
    )
    monkeypatch.setattr(
        stock_watchlist.watchlist_detection, "detect_near_low_reversal_signals",
        lambda c: [{"date": latest_date, "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 120}],
    )

    logged = []
    monkeypatch.setattr(stock_watchlist, "_log_new_signals", lambda symbol, strategy, signals, f, d: logged.append((symbol, strategy, signals, f, d)))
    outcome_calls = []
    monkeypatch.setattr(stock_watchlist, "_check_pending_outcomes", lambda symbol, c, pending: outcome_calls.append(symbol))

    stock_watchlist.process_symbol("RELIANCE", candles, pending_signals=[], fundamentals_row={"pe": 20.0, "pb": 3.0})

    strategies_logged = {s for _, s, _, _, _ in logged}
    assert strategies_logged == {"golden_cross", "death_cross", "near_low_reversal"}
    golden = next(sig for _, s, sig, _, _ in logged if s == "golden_cross")
    assert golden[0]["direction"] == "LONG"
    death = next(sig for _, s, sig, _, _ in logged if s == "death_cross")
    assert death[0]["direction"] == "SHORT"
    assert all(f == {"pe": 20.0, "pb": 3.0} for _, _, _, f, _ in logged)
    assert all(d == latest_date for _, _, _, _, d in logged)
    assert outcome_calls == ["RELIANCE"]


# --- _check_pending_outcomes ---

def _signal(symbol="RELIANCE", direction="LONG", entry_price=100.0, stop_loss=95.0, target=110.0, date="2026-01-05", doc_id="sig1"):
    return {
        "id": doc_id, "symbol": symbol, "direction": direction,
        "entry_price": entry_price, "stop_loss": stop_loss, "target": target, "date": date,
    }


def test_check_pending_outcomes_long_target_hit(monkeypatch):
    outcomes = []
    monkeypatch.setattr(stock_watchlist.state_store, "set_stock_signal_outcome", lambda doc_id, o: outcomes.append((doc_id, o)))

    signal = _signal(direction="LONG", entry_price=100.0, stop_loss=95.0, target=110.0, date=str(daily_candle(0, 100)["date"]))
    candles = [daily_candle(0, 100), daily_candle(1, 111, high=112, low=104)]
    stock_watchlist._check_pending_outcomes("RELIANCE", candles, [signal])

    assert len(outcomes) == 1
    doc_id, outcome = outcomes[0]
    assert doc_id == "sig1"
    assert outcome["outcome"] == "target_hit"
    assert outcome["exit_price"] == 110.0
    assert outcome["points"] == 10.0
    assert outcome["points_pct"] == 10.0


def test_check_pending_outcomes_long_stop_hit(monkeypatch):
    outcomes = []
    monkeypatch.setattr(stock_watchlist.state_store, "set_stock_signal_outcome", lambda doc_id, o: outcomes.append((doc_id, o)))

    signal = _signal(direction="LONG", entry_price=100.0, stop_loss=95.0, target=110.0, date=str(daily_candle(0, 100)["date"]))
    candles = [daily_candle(0, 100), daily_candle(1, 96, high=102, low=94)]
    stock_watchlist._check_pending_outcomes("RELIANCE", candles, [signal])

    assert outcomes[0][1]["outcome"] == "stop_hit"
    assert outcomes[0][1]["exit_price"] == 95.0
    assert outcomes[0][1]["points"] == -5.0


def test_check_pending_outcomes_short_target_and_stop(monkeypatch):
    outcomes = []
    monkeypatch.setattr(stock_watchlist.state_store, "set_stock_signal_outcome", lambda doc_id, o: outcomes.append((doc_id, o)))

    signal = _signal(direction="SHORT", entry_price=100.0, stop_loss=105.0, target=90.0, date=str(daily_candle(0, 100)["date"]))
    candles = [daily_candle(0, 100), daily_candle(1, 89, high=95, low=89)]
    stock_watchlist._check_pending_outcomes("RELIANCE", candles, [signal])

    assert outcomes[0][1]["outcome"] == "target_hit"
    assert outcomes[0][1]["points"] == 10.0  # entry 100 - exit 90


def test_check_pending_outcomes_tie_break_favors_stop(monkeypatch):
    # A single candle touching both levels must count as the stop hitting
    # first - the same conservative precedence the live strategies use.
    outcomes = []
    monkeypatch.setattr(stock_watchlist.state_store, "set_stock_signal_outcome", lambda doc_id, o: outcomes.append((doc_id, o)))

    signal = _signal(direction="LONG", entry_price=100.0, stop_loss=95.0, target=110.0, date=str(daily_candle(0, 100)["date"]))
    candles = [daily_candle(0, 100), daily_candle(1, 100, high=115, low=90)]
    stock_watchlist._check_pending_outcomes("RELIANCE", candles, [signal])

    assert outcomes[0][1]["outcome"] == "stop_hit"


def test_check_pending_outcomes_ignores_other_symbols(monkeypatch):
    outcomes = []
    monkeypatch.setattr(stock_watchlist.state_store, "set_stock_signal_outcome", lambda doc_id, o: outcomes.append((doc_id, o)))

    other_symbol_signal = _signal(symbol="TCS", direction="LONG", entry_price=100.0, stop_loss=95.0, target=110.0, date=str(daily_candle(0, 100)["date"]))
    candles = [daily_candle(0, 100), daily_candle(1, 111, high=112, low=104)]
    stock_watchlist._check_pending_outcomes("RELIANCE", candles, [other_symbol_signal])
    assert outcomes == []


# --- run_scan ---

def test_run_scan_processes_every_symbol_in_the_wide_universe(monkeypatch):
    monkeypatch.setattr(stock_watchlist.instruments, "wide_universe_instrument_tokens", lambda kite: {"RELIANCE": 111, "TCS": 222})
    monkeypatch.setattr(stock_watchlist.state_store, "get_pending_stock_signals", lambda: [])
    monkeypatch.setattr(stock_watchlist.fundamentals, "get_cached_fundamentals", lambda: {"RELIANCE": {"pe": 20.0, "pb": 3.0}})
    monkeypatch.setattr(stock_watchlist, "_fetch_daily_candles", lambda kite, token: [daily_candle(0, 100), daily_candle(1, 105)])
    monkeypatch.setattr(stock_watchlist.time, "sleep", lambda s: None)

    processed = []
    monkeypatch.setattr(stock_watchlist, "process_symbol", lambda symbol, candles, pending, f: processed.append((symbol, f)))

    stock_watchlist.run_scan(FakeKite())
    assert processed == [("RELIANCE", {"pe": 20.0, "pb": 3.0}), ("TCS", {})]


def test_run_scan_skips_symbol_with_too_few_candles(monkeypatch):
    monkeypatch.setattr(stock_watchlist.instruments, "wide_universe_instrument_tokens", lambda kite: {"RELIANCE": 111})
    monkeypatch.setattr(stock_watchlist.state_store, "get_pending_stock_signals", lambda: [])
    monkeypatch.setattr(stock_watchlist.fundamentals, "get_cached_fundamentals", lambda: {})
    monkeypatch.setattr(stock_watchlist, "_fetch_daily_candles", lambda kite, token: [daily_candle(0, 100)])
    monkeypatch.setattr(stock_watchlist.time, "sleep", lambda s: None)

    processed = []
    monkeypatch.setattr(stock_watchlist, "process_symbol", lambda symbol, candles, pending, f: processed.append(symbol))

    stock_watchlist.run_scan(FakeKite())
    assert processed == []


def test_run_scan_continues_after_one_symbol_raises(monkeypatch):
    # A failure on one stock (bad data, a transient Kite error) must not stop
    # the rest of this ~500-symbol scan from completing.
    monkeypatch.setattr(stock_watchlist.instruments, "wide_universe_instrument_tokens", lambda kite: {"RELIANCE": 111, "TCS": 222})
    monkeypatch.setattr(stock_watchlist.state_store, "get_pending_stock_signals", lambda: [])
    monkeypatch.setattr(stock_watchlist.fundamentals, "get_cached_fundamentals", lambda: {})
    monkeypatch.setattr(stock_watchlist, "_fetch_daily_candles", lambda kite, token: [daily_candle(0, 100), daily_candle(1, 105)])
    monkeypatch.setattr(stock_watchlist.time, "sleep", lambda s: None)

    processed = []

    def fake_process(symbol, candles, pending, f):
        if symbol == "RELIANCE":
            raise RuntimeError("boom")
        processed.append(symbol)

    monkeypatch.setattr(stock_watchlist, "process_symbol", fake_process)

    stock_watchlist.run_scan(FakeKite())
    assert processed == ["TCS"]


# --- _tick ---

def test_tick_skips_when_not_authenticated(monkeypatch):
    monkeypatch.setattr(stock_watchlist.kite_client, "is_authenticated", lambda: False)
    scan_calls = []
    monkeypatch.setattr(stock_watchlist, "run_scan", lambda kite: scan_calls.append(1))

    stock_watchlist._tick()
    assert scan_calls == []


def test_tick_skips_when_already_scanned_today(monkeypatch):
    monkeypatch.setattr(stock_watchlist.kite_client, "is_authenticated", lambda: True)
    today = stock_watchlist.ist_time.now_ist().date().isoformat()
    monkeypatch.setattr(stock_watchlist.state_store, "get_stock_watchlist_last_scan_date", lambda: today)
    scan_calls = []
    monkeypatch.setattr(stock_watchlist, "run_scan", lambda kite: scan_calls.append(1))

    stock_watchlist._tick()
    assert scan_calls == []


def test_tick_scans_and_marks_done_when_not_yet_scanned_today(monkeypatch):
    monkeypatch.setattr(stock_watchlist.kite_client, "is_authenticated", lambda: True)
    monkeypatch.setattr(stock_watchlist.state_store, "get_stock_watchlist_last_scan_date", lambda: "2020-01-01")
    monkeypatch.setattr(stock_watchlist.kite_client, "get_kite", lambda: FakeKite())
    scan_calls = []
    monkeypatch.setattr(stock_watchlist, "run_scan", lambda kite: scan_calls.append(1))
    marked = []
    monkeypatch.setattr(stock_watchlist.state_store, "set_stock_watchlist_last_scan_date", lambda date_str: marked.append(date_str))

    stock_watchlist._tick()
    assert scan_calls == [1]
    assert marked == [stock_watchlist.ist_time.now_ist().date().isoformat()]


def test_tick_marks_scan_done_even_if_run_scan_raises(monkeypatch):
    monkeypatch.setattr(stock_watchlist.kite_client, "is_authenticated", lambda: True)
    monkeypatch.setattr(stock_watchlist.state_store, "get_stock_watchlist_last_scan_date", lambda: "2020-01-01")
    monkeypatch.setattr(stock_watchlist.kite_client, "get_kite", lambda: FakeKite())

    def raising_scan(kite):
        raise RuntimeError("boom")

    monkeypatch.setattr(stock_watchlist, "run_scan", raising_scan)
    marked = []
    monkeypatch.setattr(stock_watchlist.state_store, "set_stock_watchlist_last_scan_date", lambda date_str: marked.append(date_str))

    try:
        stock_watchlist._tick()
    except RuntimeError:
        pass
    assert marked == [stock_watchlist.ist_time.now_ist().date().isoformat()]
