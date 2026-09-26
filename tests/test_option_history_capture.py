import datetime

from app.services import option_history_capture


class FakeKite:
    def __init__(self, candles_by_token=None):
        self.candles_by_token = candles_by_token or {}

    def historical_data(self, token, from_dt, to_dt, interval):
        return self.candles_by_token.get(token, [])


def _entry_event(logged_at, tradingsymbol, instrument_token):
    return {
        "event": "entry", "logged_at": logged_at,
        "option": {"tradingsymbol": tradingsymbol, "instrument_token": instrument_token},
    }


# --- _traded_options_today ---

def test_traded_options_today_collects_across_all_three_strategies(monkeypatch):
    monkeypatch.setattr(
        option_history_capture.state_store, "get_strategy_signals",
        lambda limit: [_entry_event("2026-07-15T10:00:00", "NIFTY24500CE", 111)],
    )
    monkeypatch.setattr(
        option_history_capture.state_store, "get_orb_signals",
        lambda limit: [_entry_event("2026-07-15T11:00:00", "NIFTY24600CE", 222)],
    )
    monkeypatch.setattr(
        option_history_capture.state_store, "get_smc_signals",
        lambda limit: [_entry_event("2026-07-15T12:00:00", "NIFTY24400PE", 333)],
    )
    result = option_history_capture._traded_options_today("2026-07-15")
    assert {r["tradingsymbol"] for r in result} == {"NIFTY24500CE", "NIFTY24600CE", "NIFTY24400PE"}


def test_traded_options_today_ignores_other_dates(monkeypatch):
    monkeypatch.setattr(
        option_history_capture.state_store, "get_strategy_signals",
        lambda limit: [_entry_event("2026-07-14T10:00:00", "NIFTY24500CE", 111)],
    )
    monkeypatch.setattr(option_history_capture.state_store, "get_orb_signals", lambda limit: [])
    monkeypatch.setattr(option_history_capture.state_store, "get_smc_signals", lambda limit: [])
    assert option_history_capture._traded_options_today("2026-07-15") == []


def test_traded_options_today_ignores_non_entry_events(monkeypatch):
    monkeypatch.setattr(
        option_history_capture.state_store, "get_strategy_signals",
        lambda limit: [
            {"event": "entry_skipped", "logged_at": "2026-07-15T10:00:00", "option": {"tradingsymbol": "X", "instrument_token": 1}},
        ],
    )
    monkeypatch.setattr(option_history_capture.state_store, "get_orb_signals", lambda limit: [])
    monkeypatch.setattr(option_history_capture.state_store, "get_smc_signals", lambda limit: [])
    assert option_history_capture._traded_options_today("2026-07-15") == []


def test_traded_options_today_dedupes_same_tradingsymbol(monkeypatch):
    monkeypatch.setattr(
        option_history_capture.state_store, "get_strategy_signals",
        lambda limit: [
            _entry_event("2026-07-15T10:00:00", "NIFTY24500CE", 111),
            _entry_event("2026-07-15T13:00:00", "NIFTY24500CE", 111),
        ],
    )
    monkeypatch.setattr(option_history_capture.state_store, "get_orb_signals", lambda limit: [])
    monkeypatch.setattr(option_history_capture.state_store, "get_smc_signals", lambda limit: [])
    result = option_history_capture._traded_options_today("2026-07-15")
    assert len(result) == 1


# --- capture_option_day_candles ---

def test_capture_option_day_candles_saves_when_data_available(monkeypatch):
    candles = [{"date": datetime.datetime(2026, 7, 15, 9, 15), "open": 80, "high": 85, "low": 78, "close": 82, "volume": 100}]
    kite = FakeKite({111: candles})
    saved = []
    monkeypatch.setattr(option_history_capture.state_store, "save_option_day_candles", lambda ts, d, c: saved.append((ts, d, c)))

    option_history_capture.capture_option_day_candles(kite, "NIFTY24500CE", 111, datetime.date(2026, 7, 15))

    assert len(saved) == 1
    assert saved[0][0] == "NIFTY24500CE"
    assert saved[0][1] == "2026-07-15"


def test_capture_option_day_candles_skips_save_when_no_data(monkeypatch):
    kite = FakeKite({})
    saved = []
    monkeypatch.setattr(option_history_capture.state_store, "save_option_day_candles", lambda ts, d, c: saved.append(1))

    option_history_capture.capture_option_day_candles(kite, "NIFTY24500CE", 111, datetime.date(2026, 7, 15))
    assert saved == []


def test_capture_option_day_candles_handles_kite_error_gracefully(monkeypatch):
    class RaisingKite:
        def historical_data(self, token, from_dt, to_dt, interval):
            raise RuntimeError("kite error")

    saved = []
    monkeypatch.setattr(option_history_capture.state_store, "save_option_day_candles", lambda ts, d, c: saved.append(1))

    option_history_capture.capture_option_day_candles(RaisingKite(), "NIFTY24500CE", 111, datetime.date(2026, 7, 15))
    assert saved == []


# --- run_capture ---

def test_run_capture_captures_every_traded_option(monkeypatch):
    monkeypatch.setattr(option_history_capture.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 15, 16, 0))
    monkeypatch.setattr(
        option_history_capture, "_traded_options_today",
        lambda today_str: [{"tradingsymbol": "NIFTY24500CE", "instrument_token": 111}, {"tradingsymbol": "NIFTY24400PE", "instrument_token": 222}],
    )
    captured = []
    monkeypatch.setattr(
        option_history_capture, "capture_option_day_candles",
        lambda kite, ts, token, day: captured.append((ts, token, day)),
    )
    option_history_capture.run_capture(kite=object())
    assert len(captured) == 2


# --- _tick ---

def test_tick_skips_when_not_authenticated(monkeypatch):
    monkeypatch.setattr(option_history_capture.kite_client, "is_authenticated", lambda: False)
    calls = []
    monkeypatch.setattr(option_history_capture, "run_capture", lambda kite: calls.append(1))
    option_history_capture._tick()
    assert calls == []


def test_tick_skips_before_capture_time(monkeypatch):
    monkeypatch.setattr(option_history_capture.kite_client, "is_authenticated", lambda: True)
    monkeypatch.setattr(option_history_capture.ist_time, "is_past_ist_time", lambda hhmm: False)
    calls = []
    monkeypatch.setattr(option_history_capture, "run_capture", lambda kite: calls.append(1))
    option_history_capture._tick()
    assert calls == []


def test_tick_skips_when_already_captured_today(monkeypatch):
    monkeypatch.setattr(option_history_capture.kite_client, "is_authenticated", lambda: True)
    monkeypatch.setattr(option_history_capture.ist_time, "is_past_ist_time", lambda hhmm: True)
    today = option_history_capture.ist_time.now_ist().date().isoformat()
    monkeypatch.setattr(option_history_capture.state_store, "get_option_history_last_capture_date", lambda: today)
    calls = []
    monkeypatch.setattr(option_history_capture, "run_capture", lambda kite: calls.append(1))
    option_history_capture._tick()
    assert calls == []


def test_tick_captures_and_marks_done_when_not_yet_captured_today(monkeypatch):
    monkeypatch.setattr(option_history_capture.kite_client, "is_authenticated", lambda: True)
    monkeypatch.setattr(option_history_capture.ist_time, "is_past_ist_time", lambda hhmm: True)
    monkeypatch.setattr(option_history_capture.state_store, "get_option_history_last_capture_date", lambda: "2020-01-01")
    monkeypatch.setattr(option_history_capture.kite_client, "get_kite", lambda: FakeKite())
    calls = []
    monkeypatch.setattr(option_history_capture, "run_capture", lambda kite: calls.append(1))
    marked = []
    monkeypatch.setattr(option_history_capture.state_store, "set_option_history_last_capture_date", lambda date_str: marked.append(date_str))

    option_history_capture._tick()
    assert calls == [1]
    assert marked == [option_history_capture.ist_time.now_ist().date().isoformat()]


def test_tick_marks_captured_even_if_run_capture_raises(monkeypatch):
    monkeypatch.setattr(option_history_capture.kite_client, "is_authenticated", lambda: True)
    monkeypatch.setattr(option_history_capture.ist_time, "is_past_ist_time", lambda hhmm: True)
    monkeypatch.setattr(option_history_capture.state_store, "get_option_history_last_capture_date", lambda: "2020-01-01")
    monkeypatch.setattr(option_history_capture.kite_client, "get_kite", lambda: FakeKite())

    def raising_capture(kite):
        raise RuntimeError("boom")

    monkeypatch.setattr(option_history_capture, "run_capture", raising_capture)
    marked = []
    monkeypatch.setattr(option_history_capture.state_store, "set_option_history_last_capture_date", lambda date_str: marked.append(date_str))

    try:
        option_history_capture._tick()
    except RuntimeError:
        pass
    assert marked == [option_history_capture.ist_time.now_ist().date().isoformat()]
