import datetime

import anthropic

from app.services import eod_summary


class _FakeTextBlock:
    def __init__(self, text):
        self.type = "text"
        self.text = text


class _FakeResponse:
    def __init__(self, text, stop_reason="end_turn"):
        self.stop_reason = stop_reason
        self.content = [_FakeTextBlock(text)]


class _FakeMessages:
    def __init__(self, response=None, raise_exc=None):
        self._response = response
        self._raise_exc = raise_exc

    def create(self, **kwargs):
        if self._raise_exc:
            raise self._raise_exc
        return self._response


class _FakeAnthropicClient:
    def __init__(self, messages):
        self.messages = messages


_INPUTS = {
    "date": "2026-07-29",
    "real_net_pnl_inr": 3770.0,
    "real_trade_count": 4,
    "real_trades": [],
    "paper_net_pnl_inr": 0.0,
    "paper_trade_count": 0,
    "paper_trades": [],
    "activity_by_strategy": {"vwap": {"entries": 0, "exits": 1, "entry_failed": 0, "entry_not_filled": 0, "skipped_by_reason": {"signal_stale": 1}}},
    "kill_switch_currently_active": False,
    "entries_currently_paused": False,
}


# --- _todays_events ---

def test_todays_events_filters_to_given_date():
    today = datetime.date(2026, 7, 29)
    events = [
        {"logged_at": "2026-07-29T10:00:00", "event": "entry"},
        {"logged_at": "2026-07-28T10:00:00", "event": "entry"},
        {"event": "entry"},  # no logged_at at all - excluded, not raised on
        {"logged_at": "not-a-date", "event": "entry"},  # malformed - excluded, not raised on
    ]
    result = eod_summary._todays_events(events, today)
    assert len(result) == 1
    assert result[0]["logged_at"] == "2026-07-29T10:00:00"


# --- _activity_breakdown ---

def test_activity_breakdown_counts_events_and_skip_reasons():
    events = [
        {"event": "entry"},
        {"event": "entry"},
        {"event": "exit"},
        {"event": "entry_failed"},
        {"event": "entry_not_filled"},
        {"event": "entry_skipped", "reason": "signal_stale"},
        {"event": "entry_skipped", "reason": "signal_stale"},
        {"event": "entry_skipped", "reason": "cross_strategy_direction_conflict"},
    ]
    result = eod_summary._activity_breakdown(events)
    assert result["entries"] == 2
    assert result["exits"] == 1
    assert result["entry_failed"] == 1
    assert result["entry_not_filled"] == 1
    assert result["skipped_by_reason"] == {"signal_stale": 2, "cross_strategy_direction_conflict": 1}


def test_activity_breakdown_empty_when_no_events():
    result = eod_summary._activity_breakdown([])
    assert result == {"entries": 0, "exits": 0, "entry_failed": 0, "entry_not_filled": 0, "skipped_by_reason": {}}


# --- _build_inputs ---

def _exit_event(logged_at, points, pnl_inr, paper_mode=None):
    position = {"direction": "LONG", "option_tradingsymbol": "X", "entry_price": 100.0, "entry_delta": 0.35}
    if paper_mode is not None:
        position["paper_mode"] = paper_mode
    return {
        "event": "exit", "reason": "target", "position": position,
        "logged_at": logged_at, "exit_price": 100.0 + points, "points": points, "pnl_inr": pnl_inr,
    }


def test_build_inputs_splits_vwap_real_and_paper_and_sums_pnl(monkeypatch):
    today_str = eod_summary.ist_time.now_ist().date().isoformat()
    real_exit = _exit_event(f"{today_str}T10:00:00", 10.0, 250.0, paper_mode=False)
    paper_exit = _exit_event(f"{today_str}T11:00:00", 5.0, 125.0, paper_mode=True)

    monkeypatch.setattr(eod_summary.state_store, "get_strategy_signals", lambda limit: [real_exit, paper_exit])
    monkeypatch.setattr(eod_summary.state_store, "get_orb_signals", lambda limit: [])
    monkeypatch.setattr(eod_summary.state_store, "get_smc_signals", lambda limit: [])
    monkeypatch.setattr(eod_summary.state_store, "get_straddle_events", lambda limit: [])
    monkeypatch.setattr(eod_summary.state_store, "get_credit_events", lambda limit: [])
    monkeypatch.setattr(eod_summary.state_store, "get_manual_trade_events", lambda limit: [])
    monkeypatch.setattr(eod_summary.state_store, "get_future_signals", lambda limit: [])
    monkeypatch.setattr(eod_summary.state_store, "get_vwap_slope_signals", lambda limit: [])
    monkeypatch.setattr(eod_summary.state_store, "get_kill_switch_until", lambda: None)
    monkeypatch.setattr(eod_summary.state_store, "get_entries_paused_until", lambda: None)

    result = eod_summary._build_inputs()

    assert result["real_trade_count"] == 1
    assert result["real_net_pnl_inr"] == 250.0
    assert result["paper_trade_count"] == 1
    assert result["paper_net_pnl_inr"] == 125.0
    assert result["activity_by_strategy"]["vwap"]["exits"] == 1  # real events only
    assert result["kill_switch_currently_active"] is False
    assert result["entries_currently_paused"] is False


# --- _classify ---

def test_classify_parses_valid_response(monkeypatch):
    response = _FakeResponse(
        '{"summary": ["1. Net +3770 today."], "why_orders_fired_or_not": ["1. VWAP had 1 stale-signal skip."], '
        '"improvements": ["1. Investigate signal staleness."]}',
    )
    monkeypatch.setattr(anthropic, "Anthropic", lambda api_key=None: _FakeAnthropicClient(_FakeMessages(response)))

    result = eod_summary._classify(_INPUTS)

    assert result["summary"] == ["1. Net +3770 today."]
    assert result["why_orders_fired_or_not"] == ["1. VWAP had 1 stale-signal skip."]
    assert result["improvements"] == ["1. Investigate signal staleness."]


def test_classify_none_on_refusal(monkeypatch):
    response = _FakeResponse("", stop_reason="refusal")
    monkeypatch.setattr(anthropic, "Anthropic", lambda api_key=None: _FakeAnthropicClient(_FakeMessages(response)))
    assert eod_summary._classify(_INPUTS) is None


def test_classify_none_on_exception(monkeypatch):
    monkeypatch.setattr(anthropic, "Anthropic", lambda api_key=None: _FakeAnthropicClient(_FakeMessages(raise_exc=RuntimeError("boom"))))
    assert eod_summary._classify(_INPUTS) is None


# --- _tick / _generate / force_regenerate ---

_EMPTY_CACHE = {
    "date": None, "summary": None, "why_orders_fired_or_not": None,
    "improvements": None, "inputs": None, "generated_at": None,
}


def test_tick_noop_when_no_api_key(monkeypatch):
    monkeypatch.setattr(eod_summary, "ANTHROPIC_API_KEY", None)
    eod_summary._cache.update(_EMPTY_CACHE)
    eod_summary._tick()
    assert eod_summary._cache["date"] is None


def test_tick_noop_before_generate_time(monkeypatch):
    monkeypatch.setattr(eod_summary, "ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(eod_summary.ist_time, "is_past_ist_time", lambda hh_mm: False)
    eod_summary._cache.update(_EMPTY_CACHE)
    eod_summary._tick()
    assert eod_summary._cache["date"] is None


def test_tick_noop_when_already_generated_today(monkeypatch):
    monkeypatch.setattr(eod_summary, "ANTHROPIC_API_KEY", "sk-test")
    today = eod_summary.ist_time.now_ist().date().isoformat()
    eod_summary._cache.update({**_EMPTY_CACHE, "date": today})
    called = []
    monkeypatch.setattr(eod_summary, "_generate", lambda d: called.append(d))
    eod_summary._tick()
    assert called == []


def test_tick_generates_when_past_time_and_not_yet_today(monkeypatch):
    monkeypatch.setattr(eod_summary, "ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(eod_summary.ist_time, "is_past_ist_time", lambda hh_mm: True)
    eod_summary._cache.update(_EMPTY_CACHE)
    called = []
    monkeypatch.setattr(eod_summary, "_generate", lambda d: called.append(d))
    eod_summary._tick()
    assert len(called) == 1


def test_generate_updates_cache_and_logs_on_success(monkeypatch):
    monkeypatch.setattr(eod_summary, "_build_inputs", lambda: _INPUTS)
    monkeypatch.setattr(
        eod_summary, "_classify",
        lambda inputs: {"summary": ["1. Net +3770."], "why_orders_fired_or_not": ["1. Fine."], "improvements": ["1. Keep going."]},
    )
    logged = []
    monkeypatch.setattr(eod_summary.state_store, "log_eod_summary", lambda s: logged.append(s))
    eod_summary._cache.update(_EMPTY_CACHE)

    result = eod_summary._generate("2026-07-29")

    assert result["date"] == "2026-07-29"
    assert result["summary"] == ["1. Net +3770."]
    assert result["generated_at"] is not None
    assert len(logged) == 1


def test_generate_leaves_cache_unchanged_on_classify_failure(monkeypatch):
    monkeypatch.setattr(eod_summary, "_build_inputs", lambda: _INPUTS)
    monkeypatch.setattr(eod_summary, "_classify", lambda inputs: None)
    eod_summary._cache.update({**_EMPTY_CACHE, "date": "2026-07-28", "summary": ["stale"]})

    result = eod_summary._generate("2026-07-29")

    assert result["date"] == "2026-07-28"
    assert result["summary"] == ["stale"]


def test_force_regenerate_always_calls_generate(monkeypatch):
    called = []
    monkeypatch.setattr(eod_summary, "_generate", lambda d: called.append(d) or {"date": d})
    eod_summary.force_regenerate()
    assert len(called) == 1


def test_get_cached_summary_returns_cache_dict():
    assert eod_summary.get_cached_summary() is eod_summary._cache
