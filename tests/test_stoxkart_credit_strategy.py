import pytest

from app.services import stoxkart_credit_strategy as scs


def _mock_stoxkart_quotes(monkeypatch, option_quotes):
    monkeypatch.setattr(
        scs.stoxkart_market_data, "get_cache",
        lambda: {"credit_option_quotes": option_quotes, "credit_option_meta": {}},
    )


def _mock_index_quote(monkeypatch, last_price):
    monkeypatch.setattr(
        scs.market_data, "get_cache",
        lambda: {"equity_quotes": {scs.NIFTY_INDEX_KEY: {"last_price": last_price}}},
    )


# --- current_credit_spread_cost ---

def test_current_credit_spread_cost_is_short_ltp_minus_long_ltp(monkeypatch):
    _mock_stoxkart_quotes(monkeypatch, {"NFO:1": {"last_price": 20.0}, "NFO:2": {"last_price": 8.0}})
    position = {"short_token": "1", "long_token": "2"}
    assert scs.current_credit_spread_cost(position) == 12.0


def test_current_credit_spread_cost_none_when_either_quote_missing(monkeypatch):
    _mock_stoxkart_quotes(monkeypatch, {"NFO:2": {"last_price": 8.0}})
    position = {"short_token": "1", "long_token": "2"}
    assert scs.current_credit_spread_cost(position) is None


# --- _submit_order / _unwind_legs / _open_legs ---

def test_submit_order_returns_error_string_on_exception(monkeypatch):
    def fake_preview(order):
        raise RuntimeError("Stoxkart API error: bad request")

    monkeypatch.setattr(scs.stoxkart_order_service, "preview", fake_preview)
    result, error = scs._submit_order({"token": "1", "action": "SELL", "quantity": 65})
    assert result is None
    assert "bad request" in error


def test_open_legs_unwinds_on_second_leg_failure(monkeypatch):
    option_quotes = {"NFO:1": {"last_price": 20.0}, "NFO:2": {"last_price": 8.0}}
    calls = []

    def fake_submit(order):
        calls.append(order)
        if order["token"] == "2" and order["action"] == "BUY":
            return None, "insufficient funds"
        return {"order_id": f"ORD-{order['token']}"}, None

    monkeypatch.setattr(scs, "_submit_order", fake_submit)
    monkeypatch.setattr(scs, "_wait_for_entry_fill", lambda order_id: True)

    legs_spec = [
        {"token": "1", "action": "SELL", "quantity": 65},
        {"token": "2", "action": "BUY", "quantity": 65},
    ]
    result = scs._open_legs(legs_spec, option_quotes)

    assert "error" in result
    # short leg opened (call 1), then failed on the long leg (call 2), then
    # unwound the short leg with a reverse BUY (call 3).
    assert len(calls) == 3
    assert calls[0] == {"token": "1", "exchange": "NFO", "action": "SELL", "quantity": 65, "order_type": "MARKET", "product_type": "CARRYFORWARD"}
    assert calls[2]["action"] == "BUY" and calls[2]["token"] == "1"


def test_open_legs_returns_error_when_no_live_quote(monkeypatch):
    result = scs._open_legs([{"token": "999", "action": "SELL", "quantity": 65}], {})
    assert "error" in result
    assert "999" in result["error"]


def test_open_legs_success_computes_entry_credit(monkeypatch):
    option_quotes = {"NFO:1": {"last_price": 20.0}, "NFO:2": {"last_price": 8.0}}
    monkeypatch.setattr(scs, "_submit_order", lambda order: ({"order_id": "ORD"}, None))
    monkeypatch.setattr(scs, "_wait_for_entry_fill", lambda order_id: True)

    legs_spec = [
        {"token": "1", "action": "SELL", "quantity": 65},
        {"token": "2", "action": "BUY", "quantity": 65},
    ]
    result = scs._open_legs(legs_spec, option_quotes)

    assert result["entry_credit"] == 12.0
    assert len(result["legs"]) == 2
    assert result["legs"][0]["entry_price"] == 20.0


def test_open_legs_cancels_and_unwinds_when_fill_never_confirmed(monkeypatch):
    option_quotes = {"NFO:1": {"last_price": 20.0}}
    monkeypatch.setattr(scs, "_submit_order", lambda order: ({"order_id": "ORD-1"}, None))
    monkeypatch.setattr(scs, "_wait_for_entry_fill", lambda order_id: False)
    cancelled = []
    monkeypatch.setattr(scs, "_cancel_order_safe", lambda order_id: cancelled.append(order_id))

    result = scs._open_legs([{"token": "1", "action": "SELL", "quantity": 65}], option_quotes)

    assert "error" in result
    assert "never confirmed filled" in result["error"]
    assert cancelled == ["ORD-1"]


# --- _check_for_entry_signal gating ---

def test_check_for_entry_signal_skips_when_position_already_open(monkeypatch):
    monkeypatch.setattr(scs.state_store, "get_stoxkart_credit_position", lambda: {"some": "position"})
    called = []
    monkeypatch.setattr(scs.vwap_strategy, "detect_signals", lambda *a: called.append(1))
    scs._check_for_entry_signal([{"a": 1}, {"a": 2}], [{"a": 1}, {"a": 2}], max_trades_per_day=2)
    assert called == []


def test_check_for_entry_signal_skips_when_daily_trade_cap_hit(monkeypatch):
    monkeypatch.setattr(scs.state_store, "get_stoxkart_credit_position", lambda: None)
    monkeypatch.setattr(scs.state_store, "get_stoxkart_credit_trades_today", lambda: 2)
    called = []
    monkeypatch.setattr(scs.vwap_strategy, "detect_signals", lambda *a: called.append(1))
    scs._check_for_entry_signal([{"a": 1}, {"a": 2}], [{"a": 1}, {"a": 2}], max_trades_per_day=2)
    assert called == []


def test_check_for_entry_signal_skips_when_stale(monkeypatch):
    monkeypatch.setattr(scs.state_store, "get_stoxkart_credit_position", lambda: None)
    monkeypatch.setattr(scs.state_store, "get_stoxkart_credit_trades_today", lambda: 0)
    monkeypatch.setattr(scs.state_store, "get_stoxkart_credit_last_processed_signal_at", lambda: None)
    monkeypatch.setattr(scs.state_store, "set_stoxkart_credit_last_processed_signal_at", lambda v: None)
    monkeypatch.setattr(scs.vwap_strategy, "detect_signals", lambda *a: [{"date": "2026-01-01 10:00:00", "direction": "LONG"}])
    monkeypatch.setattr(scs.vwap_strategy, "is_signal_stale", lambda date, max_age_minutes: True)
    logged = []
    monkeypatch.setattr(scs.state_store, "log_stoxkart_credit_event", lambda e: logged.append(e))
    entered = []
    monkeypatch.setattr(scs, "_enter_position", lambda direction, signal: entered.append(direction))

    scs._check_for_entry_signal([{"a": 1}, {"a": 2}], [{"a": 1}, {"a": 2}], max_trades_per_day=2)

    assert entered == []
    assert logged[0]["reason"] == "signal_stale"


def test_check_for_entry_signal_skips_when_entries_paused(monkeypatch):
    monkeypatch.setattr(scs.state_store, "get_stoxkart_credit_position", lambda: None)
    monkeypatch.setattr(scs.state_store, "get_stoxkart_credit_trades_today", lambda: 0)
    monkeypatch.setattr(scs.state_store, "get_stoxkart_credit_last_processed_signal_at", lambda: None)
    monkeypatch.setattr(scs.state_store, "set_stoxkart_credit_last_processed_signal_at", lambda v: None)
    monkeypatch.setattr(scs.vwap_strategy, "detect_signals", lambda *a: [{"date": "2026-01-01 10:00:00", "direction": "LONG"}])
    monkeypatch.setattr(scs.vwap_strategy, "is_signal_stale", lambda date, max_age_minutes: False)
    monkeypatch.setattr(scs.risk_control, "entries_paused", lambda: True)
    logged = []
    monkeypatch.setattr(scs.state_store, "log_stoxkart_credit_event", lambda e: logged.append(e))
    entered = []
    monkeypatch.setattr(scs, "_enter_position", lambda direction, signal: entered.append(direction))

    scs._check_for_entry_signal([{"a": 1}, {"a": 2}], [{"a": 1}, {"a": 2}], max_trades_per_day=2)

    assert entered == []
    assert logged[0]["reason"] == "auto_paused_consecutive_losses"


def test_check_for_entry_signal_enters_when_all_gates_pass(monkeypatch):
    monkeypatch.setattr(scs.state_store, "get_stoxkart_credit_position", lambda: None)
    monkeypatch.setattr(scs.state_store, "get_stoxkart_credit_trades_today", lambda: 0)
    monkeypatch.setattr(scs.state_store, "get_stoxkart_credit_last_processed_signal_at", lambda: None)
    monkeypatch.setattr(scs.state_store, "set_stoxkart_credit_last_processed_signal_at", lambda v: None)
    monkeypatch.setattr(scs.vwap_strategy, "detect_signals", lambda *a: [{"date": "2026-01-01 10:00:00", "direction": "LONG"}])
    monkeypatch.setattr(scs.vwap_strategy, "is_signal_stale", lambda date, max_age_minutes: False)
    monkeypatch.setattr(scs.risk_control, "entries_paused", lambda: False)
    entered = []
    monkeypatch.setattr(scs, "_enter_position", lambda direction, signal: entered.append(direction))

    scs._check_for_entry_signal([{"a": 1}, {"a": 2}], [{"a": 1}, {"a": 2}], max_trades_per_day=2)

    assert entered == ["LONG"]


def test_check_for_entry_signal_does_not_reprocess_same_signal_twice(monkeypatch):
    monkeypatch.setattr(scs.state_store, "get_stoxkart_credit_position", lambda: None)
    monkeypatch.setattr(scs.state_store, "get_stoxkart_credit_trades_today", lambda: 0)
    monkeypatch.setattr(scs.state_store, "get_stoxkart_credit_last_processed_signal_at", lambda: "2026-01-01 10:00:00")
    monkeypatch.setattr(scs.vwap_strategy, "detect_signals", lambda *a: [{"date": "2026-01-01 10:00:00", "direction": "LONG"}])
    entered = []
    monkeypatch.setattr(scs, "_enter_position", lambda direction, signal: entered.append(direction))

    scs._check_for_entry_signal([{"a": 1}, {"a": 2}], [{"a": 1}, {"a": 2}], max_trades_per_day=2)

    assert entered == []


# --- _finalize_close ---

def test_finalize_close_clears_position_and_logs_exit(monkeypatch):
    cleared = []
    monkeypatch.setattr(scs.state_store, "set_stoxkart_credit_position", lambda p: cleared.append(p))
    logged = []
    monkeypatch.setattr(scs.state_store, "log_stoxkart_credit_event", lambda e: logged.append(e))
    paused = []
    monkeypatch.setattr(scs.risk_control, "check_and_pause_on_losing_streak", lambda: paused.append(1))

    position = {"entry_credit": 12.0, "quantity": 65}
    pending = {"reason": "profit_target", "exit_cost": 4.0}
    scs._finalize_close(position, pending)

    assert cleared == [None]
    assert logged[0]["event"] == "exit"
    assert logged[0]["points"] == 8.0
    assert logged[0]["pnl_inr"] == 8.0 * 65
    assert paused == [1]


# --- _attempt_close ---

def test_attempt_close_fresh_start_records_pending_when_not_yet_filled(monkeypatch):
    monkeypatch.setattr(scs, "_submit_order", lambda order: ({"order_id": f"ORD-{order['token']}"}, None))
    monkeypatch.setattr(scs, "_order_filled", lambda order_id: False)
    updates = []
    monkeypatch.setattr(scs.state_store, "update_stoxkart_credit_position", lambda u: updates.append(u))
    logged = []
    monkeypatch.setattr(scs.state_store, "log_stoxkart_credit_event", lambda e: logged.append(e))

    position = {
        "legs": [{"token": "1", "action": "SELL", "quantity": 65}],
        "entry_credit": 12.0, "quantity": 65,
    }
    scs._attempt_close(position, "profit_target", exit_cost=4.0)

    assert logged[0]["event"] == "exit_attempted"
    assert updates[0]["close_attempt_count"] == 1
    assert updates[0]["pending_close"]["legs"][0]["order_id"] == "ORD-1"


def test_attempt_close_within_grace_period_finalizes_once_all_filled(monkeypatch):
    monkeypatch.setattr(scs, "_order_filled", lambda order_id: True)
    monkeypatch.setattr(scs.ist_time, "now_ist", lambda: scs.datetime.datetime(2026, 1, 1, 10, 0, 10))
    finalized = []
    monkeypatch.setattr(scs, "_finalize_close", lambda position, pending: finalized.append(pending))

    position = {
        "legs": [{"token": "1", "action": "SELL", "quantity": 65}],
        "entry_credit": 12.0, "quantity": 65,
        "pending_close": {
            "reason": "profit_target", "exit_cost": 4.0,
            "legs": [{"token": "1", "order_id": "ORD-1", "error": None}],
            "attempted_at": "2026-01-01 10:00:00",
        },
    }
    scs._attempt_close(position, "profit_target", exit_cost=4.0)

    assert len(finalized) == 1


def test_attempt_close_flags_manual_intervention_after_max_attempts(monkeypatch):
    monkeypatch.setattr(scs, "_order_filled", lambda order_id: False)
    monkeypatch.setattr(scs, "_cancel_order_safe", lambda order_id: None)
    monkeypatch.setattr(scs.ist_time, "now_ist", lambda: scs.datetime.datetime(2026, 1, 1, 11, 0, 0))
    logged = []
    monkeypatch.setattr(scs.state_store, "log_stoxkart_credit_event", lambda e: logged.append(e))
    updates = []
    monkeypatch.setattr(scs.state_store, "update_stoxkart_credit_position", lambda u: updates.append(u))

    position = {
        "legs": [{"token": "1", "action": "SELL", "quantity": 65}],
        "entry_credit": 12.0, "quantity": 65,
        "close_attempt_count": scs.CREDIT_MAX_CLOSE_ATTEMPTS,
        "pending_close": {
            "reason": "profit_target", "exit_cost": 4.0,
            "legs": [{"token": "1", "order_id": "ORD-1", "error": None}],
            "attempted_at": "2026-01-01 10:00:00",  # long past grace period
        },
    }
    scs._attempt_close(position, "profit_target", exit_cost=4.0)

    assert logged[0]["event"] == "close_failed_manual_intervention_required"
    assert updates == [{"needs_manual_intervention": True}]
