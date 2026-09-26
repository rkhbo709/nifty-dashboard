import pytest

from app.services import vwap_credit_strategy


def _mock_market_data(monkeypatch, option_quotes):
    monkeypatch.setattr(
        vwap_credit_strategy.market_data, "get_cache",
        lambda: {"credit_option_quotes": option_quotes},
    )


# --- current_credit_spread_cost ---

def test_current_credit_spread_cost_is_short_ltp_minus_long_ltp(monkeypatch):
    _mock_market_data(monkeypatch, {
        "NFO:NIFTY_PE_23500": {"last_price": 20.0}, "NFO:NIFTY_PE_23300": {"last_price": 8.0},
    })
    position = {"short_tradingsymbol": "NIFTY_PE_23500", "long_tradingsymbol": "NIFTY_PE_23300"}
    assert vwap_credit_strategy.current_credit_spread_cost(position) == 12.0


def test_current_credit_spread_cost_none_when_short_quote_missing(monkeypatch):
    _mock_market_data(monkeypatch, {"NFO:NIFTY_PE_23300": {"last_price": 8.0}})
    position = {"short_tradingsymbol": "NIFTY_PE_23500", "long_tradingsymbol": "NIFTY_PE_23300"}
    assert vwap_credit_strategy.current_credit_spread_cost(position) is None


def test_current_credit_spread_cost_none_when_long_quote_missing(monkeypatch):
    _mock_market_data(monkeypatch, {"NFO:NIFTY_PE_23500": {"last_price": 20.0}})
    position = {"short_tradingsymbol": "NIFTY_PE_23500", "long_tradingsymbol": "NIFTY_PE_23300"}
    assert vwap_credit_strategy.current_credit_spread_cost(position) is None


# --- decide_exit_reason ---
# entry_credit=10, cost=12 (mid-range, doesn't trigger profit target on its
# own) is the default "otherwise untriggered" backdrop for cases below that
# are only exercising the delta/eod logic. stop_atm_delta=0.50 throughout,
# matching the real default (CREDIT_STOP_ATM_DELTA) - a FIXED level, not a
# multiple of the entry delta (see the 2026-07-24 correction).

def test_decide_exit_reason_stop_loss_when_current_delta_reaches_atm():
    result = vwap_credit_strategy.decide_exit_reason(
        10.0, 12.0, 0.50, stop_atm_delta=0.50, profit_target_pct=0.6,
    )
    assert result == "stop_loss"


def test_decide_exit_reason_none_when_current_delta_below_atm():
    result = vwap_credit_strategy.decide_exit_reason(
        10.0, 12.0, 0.40, stop_atm_delta=0.50, profit_target_pct=0.6,
    )
    assert result is None


def test_decide_exit_reason_ignores_stop_when_current_delta_is_none():
    # Delta couldn't be recomputed this tick (e.g. IV inversion failed) -
    # the stop check is skipped rather than acting on a missing number.
    result = vwap_credit_strategy.decide_exit_reason(
        10.0, 12.0, None, stop_atm_delta=0.50, profit_target_pct=0.6,
    )
    assert result is None


def test_decide_exit_reason_profit_target_when_cost_decays_enough():
    # entry_credit=10, profit_target_pct=0.6 -> target once cost <= 4.0.
    result = vwap_credit_strategy.decide_exit_reason(
        10.0, 4.0, 0.30, stop_atm_delta=0.50, profit_target_pct=0.6,
    )
    assert result == "profit_target"


def test_decide_exit_reason_none_when_neither_threshold_hit_and_not_past_eod():
    result = vwap_credit_strategy.decide_exit_reason(
        10.0, 12.0, 0.30, stop_atm_delta=0.50, profit_target_pct=0.6,
    )
    assert result is None


def test_decide_exit_reason_eod_squareoff_when_past_eod_and_no_other_trigger():
    result = vwap_credit_strategy.decide_exit_reason(
        10.0, 12.0, 0.30, stop_atm_delta=0.50, profit_target_pct=0.6, past_eod_time=True,
    )
    assert result == "eod_squareoff"


def test_decide_exit_reason_stop_loss_takes_precedence_over_eod():
    result = vwap_credit_strategy.decide_exit_reason(
        10.0, 12.0, 0.50, stop_atm_delta=0.50, profit_target_pct=0.6, past_eod_time=True,
    )
    assert result == "stop_loss"


def test_decide_exit_reason_profit_target_takes_precedence_over_eod():
    result = vwap_credit_strategy.decide_exit_reason(
        10.0, 4.0, 0.30, stop_atm_delta=0.50, profit_target_pct=0.6, past_eod_time=True,
    )
    assert result == "profit_target"


def test_decide_exit_reason_stop_loss_when_points_cap_hit_even_if_delta_below_atm():
    # cost - entry_credit = 16 >= max_loss_points=15, but delta (0.30) is
    # nowhere near the 0.50 ATM stop - the points cap fires independently of
    # the delta stop (e.g. a pure IV/vega premium spike with no real
    # underlying move).
    result = vwap_credit_strategy.decide_exit_reason(
        10.0, 26.0, 0.30, stop_atm_delta=0.50, profit_target_pct=0.6, max_loss_points=15,
    )
    assert result == "stop_loss"


def test_decide_exit_reason_none_when_just_under_points_cap():
    result = vwap_credit_strategy.decide_exit_reason(
        10.0, 24.99, 0.30, stop_atm_delta=0.50, profit_target_pct=0.6, max_loss_points=15,
    )
    assert result is None


def test_decide_exit_reason_delta_stop_still_fires_independently_of_points_cap():
    # cost - entry_credit = 2, well under max_loss_points=15, but delta has
    # reached ATM - the delta stop isn't gated by the points cap either.
    result = vwap_credit_strategy.decide_exit_reason(
        10.0, 12.0, 0.50, stop_atm_delta=0.50, profit_target_pct=0.6, max_loss_points=15,
    )
    assert result == "stop_loss"


# --- current_short_leg_delta ---

def _mock_market_data_with_spot(monkeypatch, option_quotes, spot):
    monkeypatch.setattr(
        vwap_credit_strategy.market_data, "get_cache",
        lambda: {
            "credit_option_quotes": option_quotes,
            "equity_quotes": {vwap_credit_strategy.NIFTY_INDEX_KEY: {"last_price": spot}},
        },
    )


def test_current_short_leg_delta_recomputes_from_live_premium(monkeypatch):
    # OTM PUT (strike below spot) with a plausible time-value-only premium.
    _mock_market_data_with_spot(monkeypatch, {"NFO:NIFTY_PE_23600": {"last_price": 60.0}}, spot=23800.0)
    position = {
        "short_tradingsymbol": "NIFTY_PE_23600", "short_strike": 23600, "direction": "LONG",
        "expiry": "2026-07-30",
    }
    monkeypatch.setattr(vwap_credit_strategy.options_selector, "_years_to_expiry", lambda expiry: 7 / 365.0)

    result = vwap_credit_strategy.current_short_leg_delta(position)

    assert result is not None
    assert result < 0  # a PUT's delta is always negative


def test_current_short_leg_delta_none_when_short_quote_missing(monkeypatch):
    _mock_market_data_with_spot(monkeypatch, {}, spot=23500.0)
    position = {
        "short_tradingsymbol": "NIFTY_PE_23600", "short_strike": 23600, "direction": "LONG",
        "expiry": "2026-07-30",
    }
    assert vwap_credit_strategy.current_short_leg_delta(position) is None


# --- _finalize_close ---

def test_finalize_close_computes_points_and_pnl_clears_position_and_checks_risk(monkeypatch):
    logged = []
    cleared = []
    risk_checks = []
    monkeypatch.setattr(vwap_credit_strategy.state_store, "set_credit_position", lambda p: cleared.append(p))
    monkeypatch.setattr(vwap_credit_strategy.state_store, "log_credit_event", lambda e: logged.append(e))
    monkeypatch.setattr(vwap_credit_strategy.risk_control, "check_and_pause_on_losing_streak", lambda: risk_checks.append(1))

    position = {"entry_credit": 10.0, "quantity": 75}
    pending = {"reason": "profit_target", "exit_cost": 4.0, "legs": []}
    vwap_credit_strategy._finalize_close(position, pending)

    assert cleared == [None]
    event = logged[-1]
    assert event["event"] == "exit"
    assert event["reason"] == "profit_target"
    assert event["exit_cost"] == 4.0
    assert event["points"] == 6.0
    assert event["pnl_inr"] == 450.0
    assert risk_checks == [1]


# --- _attempt_close ---

class _FakeKite:
    def __init__(self, order_history=None):
        self._order_history = order_history or {}
        self.cancelled = []
        self.VARIETY_REGULAR = "regular"

    def order_history(self, order_id):
        return self._order_history.get(order_id, [])

    def cancel_order(self, variety, order_id):
        self.cancelled.append(order_id)


def _credit_position(**overrides):
    position = {
        "entry_credit": 16.75, "quantity": 65,
        "legs": [
            {"tradingsymbol": "NIFTY24100CE", "transaction_type": "SELL", "quantity": 65},
            {"tradingsymbol": "NIFTY24200CE", "transaction_type": "BUY", "quantity": 65},
        ],
    }
    position.update(overrides)
    return position


def test_attempt_close_first_call_submits_fresh_orders_and_stores_pending(monkeypatch):
    submitted = []
    monkeypatch.setattr(vwap_credit_strategy.order_service, "preview", lambda order: submitted.append(order) or {"confirmation_token": "t"})
    monkeypatch.setattr(vwap_credit_strategy.order_service, "place", lambda token, confirm: {"order_id": f"ord-{len(submitted)}", "status": "placed"})
    monkeypatch.setattr(vwap_credit_strategy.state_store, "log_credit_event", lambda e: None)
    updates = []
    monkeypatch.setattr(vwap_credit_strategy.state_store, "update_credit_position", lambda u: updates.append(u))
    finalized = []
    monkeypatch.setattr(vwap_credit_strategy, "_finalize_close", lambda pos, pending: finalized.append(pending))
    import datetime
    monkeypatch.setattr(vwap_credit_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 24, 15, 15, 0))

    position = _credit_position()
    vwap_credit_strategy._attempt_close(kite=_FakeKite(), position=position, reason="eod_squareoff", exit_cost=11.25)

    # Reversing SELL short -> BUY, BUY long -> SELL.
    assert [o["transaction_type"] for o in submitted] == ["BUY", "SELL"]
    assert finalized == []  # never finalizes on the same tick as a fresh submission
    assert len(updates) == 1
    assert updates[0]["close_attempt_count"] == 1
    assert len(updates[0]["pending_close"]["legs"]) == 2


def test_attempt_close_within_grace_period_does_not_resubmit(monkeypatch):
    kite = _FakeKite(order_history={"ord-1": [{"status": "OPEN"}], "ord-2": [{"status": "OPEN"}]})
    submitted = []
    monkeypatch.setattr(vwap_credit_strategy.order_service, "preview", lambda order: submitted.append(order) or {"confirmation_token": "t"})
    monkeypatch.setattr(vwap_credit_strategy.order_service, "place", lambda token, confirm: {"order_id": "new", "status": "placed"})
    monkeypatch.setattr(vwap_credit_strategy.state_store, "log_credit_event", lambda e: None)
    updates = []
    monkeypatch.setattr(vwap_credit_strategy.state_store, "update_credit_position", lambda u: updates.append(u))
    finalized = []
    monkeypatch.setattr(vwap_credit_strategy, "_finalize_close", lambda pos, pending: finalized.append(pending))
    import datetime
    monkeypatch.setattr(vwap_credit_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 24, 15, 15, 20))

    position = _credit_position(close_attempt_count=1, pending_close={
        "reason": "eod_squareoff", "exit_cost": 11.25,
        "legs": [
            {"tradingsymbol": "NIFTY24100CE", "order_id": "ord-1", "error": None},
            {"tradingsymbol": "NIFTY24200CE", "order_id": "ord-2", "error": None},
        ],
        "attempted_at": "2026-07-24 15:15:00",  # 20s ago, grace period (45s) not elapsed
    })
    vwap_credit_strategy._attempt_close(kite=kite, position=position, reason="eod_squareoff", exit_cost=11.25)

    assert submitted == []
    assert kite.cancelled == []
    assert finalized == []
    assert updates == []


def test_attempt_close_finalizes_once_all_legs_confirmed_filled_within_grace_period(monkeypatch):
    kite = _FakeKite(order_history={"ord-1": [{"status": "COMPLETE"}], "ord-2": [{"status": "COMPLETE"}]})
    monkeypatch.setattr(vwap_credit_strategy.state_store, "log_credit_event", lambda e: None)
    finalized = []
    monkeypatch.setattr(vwap_credit_strategy, "_finalize_close", lambda pos, pending: finalized.append(pending))
    import datetime
    monkeypatch.setattr(vwap_credit_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 24, 15, 15, 20))

    pending_close = {
        "reason": "eod_squareoff", "exit_cost": 11.25,
        "legs": [
            {"tradingsymbol": "NIFTY24100CE", "order_id": "ord-1", "error": None},
            {"tradingsymbol": "NIFTY24200CE", "order_id": "ord-2", "error": None},
        ],
        "attempted_at": "2026-07-24 15:15:00",
    }
    position = _credit_position(close_attempt_count=1, pending_close=pending_close)
    vwap_credit_strategy._attempt_close(kite=kite, position=position, reason="eod_squareoff", exit_cost=11.25)

    assert finalized == [pending_close]


def test_attempt_close_after_grace_period_cancels_stale_and_retries_unfilled_legs_only(monkeypatch):
    # Short leg already filled from the prior attempt - must NEVER be
    # resubmitted (that would open a brand new position in that contract
    # instead of closing it). Long leg is still pending after the grace
    # period - its stale order gets cancelled and a fresh one submitted.
    kite = _FakeKite(order_history={"ord-1": [{"status": "COMPLETE"}], "ord-2": [{"status": "OPEN"}]})
    submitted = []
    monkeypatch.setattr(vwap_credit_strategy.order_service, "preview", lambda order: submitted.append(order) or {"confirmation_token": "t"})
    monkeypatch.setattr(vwap_credit_strategy.order_service, "place", lambda token, confirm: {"order_id": "ord-2-retry", "status": "placed"})
    monkeypatch.setattr(vwap_credit_strategy.state_store, "log_credit_event", lambda e: None)
    updates = []
    monkeypatch.setattr(vwap_credit_strategy.state_store, "update_credit_position", lambda u: updates.append(u))
    finalized = []
    monkeypatch.setattr(vwap_credit_strategy, "_finalize_close", lambda pos, pending: finalized.append(pending))
    import datetime
    monkeypatch.setattr(vwap_credit_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 24, 15, 16, 0))

    position = _credit_position(close_attempt_count=1, pending_close={
        "reason": "eod_squareoff", "exit_cost": 11.25,
        "legs": [
            {"tradingsymbol": "NIFTY24100CE", "order_id": "ord-1", "error": None},
            {"tradingsymbol": "NIFTY24200CE", "order_id": "ord-2", "error": None},
        ],
        "attempted_at": "2026-07-24 15:15:00",  # 60s ago, past the 45s grace period
    })
    vwap_credit_strategy._attempt_close(kite=kite, position=position, reason="eod_squareoff", exit_cost=11.25)

    assert kite.cancelled == ["ord-2"]
    assert len(submitted) == 1
    assert submitted[0]["tradingsymbol"] == "NIFTY24200CE"
    assert finalized == []
    assert updates[0]["close_attempt_count"] == 2
    new_legs = updates[0]["pending_close"]["legs"]
    assert {leg["tradingsymbol"]: leg["order_id"] for leg in new_legs} == {
        "NIFTY24100CE": "ord-1", "NIFTY24200CE": "ord-2-retry",
    }


def test_attempt_close_flags_manual_intervention_after_max_attempts(monkeypatch):
    kite = _FakeKite(order_history={"ord-1": [{"status": "OPEN"}], "ord-2": [{"status": "OPEN"}]})
    monkeypatch.setattr(vwap_credit_strategy.order_service, "preview", lambda order: {"confirmation_token": "t"})
    monkeypatch.setattr(vwap_credit_strategy.order_service, "place", lambda token, confirm: {"order_id": "new", "status": "placed"})
    logged = []
    monkeypatch.setattr(vwap_credit_strategy.state_store, "log_credit_event", lambda e: logged.append(e))
    updates = []
    monkeypatch.setattr(vwap_credit_strategy.state_store, "update_credit_position", lambda u: updates.append(u))
    import datetime
    monkeypatch.setattr(vwap_credit_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 24, 15, 20, 0))

    position = _credit_position(close_attempt_count=vwap_credit_strategy.CREDIT_MAX_CLOSE_ATTEMPTS, pending_close={
        "reason": "eod_squareoff", "exit_cost": 11.25,
        "legs": [
            {"tradingsymbol": "NIFTY24100CE", "order_id": "ord-1", "error": None},
            {"tradingsymbol": "NIFTY24200CE", "order_id": "ord-2", "error": None},
        ],
        "attempted_at": "2026-07-24 15:15:00",
    })
    vwap_credit_strategy._attempt_close(kite=kite, position=position, reason="eod_squareoff", exit_cost=11.25)

    assert logged[-1]["event"] == "close_failed_manual_intervention_required"
    assert updates[-1] == {"needs_manual_intervention": True}


# --- _manage_open_position ---

def test_manage_open_position_skips_when_needs_manual_intervention(monkeypatch):
    monkeypatch.setattr(vwap_credit_strategy.state_store, "get_credit_position", lambda: {"needs_manual_intervention": True})
    attempts = []
    monkeypatch.setattr(vwap_credit_strategy, "_attempt_close", lambda *a, **k: attempts.append(1))
    vwap_credit_strategy._manage_open_position(kite=object())
    assert attempts == []


def test_manage_open_position_continues_a_pending_close(monkeypatch):
    position = {"pending_close": {"reason": "stop_loss", "exit_cost": 20.0}}
    monkeypatch.setattr(vwap_credit_strategy.state_store, "get_credit_position", lambda: position)
    attempts = []
    monkeypatch.setattr(vwap_credit_strategy, "_attempt_close", lambda kite, pos, reason, exit_cost: attempts.append((reason, exit_cost)))
    vwap_credit_strategy._manage_open_position(kite=object())
    assert attempts == [("stop_loss", 20.0)]


def test_manage_open_position_forces_eod_squareoff_only_on_expiry_day(monkeypatch):
    # cost=12.0/current_delta=0.30 don't trigger stop_loss or profit_target
    # on their own (see decide_exit_reason's defaults elsewhere in this
    # file) - only the EOD branch is under test here.
    position = {"expiry": "2026-07-23", "entry_credit": 10.0}
    monkeypatch.setattr(vwap_credit_strategy.state_store, "get_credit_position", lambda: position)
    monkeypatch.setattr(vwap_credit_strategy, "current_credit_spread_cost", lambda p: 12.0)
    monkeypatch.setattr(vwap_credit_strategy, "current_short_leg_delta", lambda p: 0.30)
    monkeypatch.setattr(vwap_credit_strategy.ist_time, "is_past_ist_time", lambda t: True)
    import datetime
    monkeypatch.setattr(vwap_credit_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 23, 15, 20, 0))
    attempts = []
    monkeypatch.setattr(vwap_credit_strategy, "_attempt_close", lambda kite, pos, reason, exit_cost: attempts.append(reason))

    vwap_credit_strategy._manage_open_position(kite=object())

    assert attempts == ["eod_squareoff"]


def test_manage_open_position_does_not_force_eod_squareoff_on_non_expiry_day(monkeypatch):
    # This is the core bug the overnight redesign fixes: the old code forced
    # a square-off every day past CREDIT_EOD_SQUAREOFF_TIME regardless of
    # expiry - here it's past that time, but the position's own expiry
    # (2026-07-30) isn't today (2026-07-23), so nothing should force a close.
    position = {"expiry": "2026-07-30", "entry_credit": 10.0}
    monkeypatch.setattr(vwap_credit_strategy.state_store, "get_credit_position", lambda: position)
    monkeypatch.setattr(vwap_credit_strategy, "current_credit_spread_cost", lambda p: 12.0)
    monkeypatch.setattr(vwap_credit_strategy, "current_short_leg_delta", lambda p: 0.30)
    monkeypatch.setattr(vwap_credit_strategy.ist_time, "is_past_ist_time", lambda t: True)
    import datetime
    monkeypatch.setattr(vwap_credit_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 23, 15, 20, 0))
    attempts = []
    monkeypatch.setattr(vwap_credit_strategy, "_attempt_close", lambda kite, pos, reason, exit_cost: attempts.append(reason))

    vwap_credit_strategy._manage_open_position(kite=object())

    assert attempts == []  # left open overnight, as intended


# --- estimate_risk_at_stop ---

def test_estimate_risk_at_stop_is_much_smaller_than_full_max_loss():
    # Real numbers from a 2026-07-23 signal: short CE 24100 sold for 46.35,
    # long CE 24200 wing for 29.60, spot 23850, T=7/365. Stop is fixed at
    # ATM (0.50) - not a multiple of the entry delta (0.244 here).
    entry_credit = 16.75
    spread_width = 100.0
    max_loss = spread_width - entry_credit  # 83.25 - the full theoretical worst case

    sigma = vwap_credit_strategy.options_pricing.implied_volatility(46.35, 23850.0, 24100.0, 7 / 365.0, vwap_credit_strategy.RISK_FREE_RATE, "CE")
    risk_at_stop = vwap_credit_strategy.estimate_risk_at_stop(
        entry_credit, 23850.0, 24100.0, 24200.0, 7 / 365.0, sigma, "CE", stop_atm_delta=0.50,
    )

    assert 0 < risk_at_stop < max_loss


def test_estimate_risk_at_stop_matches_the_actual_stop_trigger_delta():
    # The implied spot found for the stop should, when priced back through
    # bs_delta, reproduce the exact target delta - confirms the inversion
    # is self-consistent, not just plausible-looking.
    from app.services import options_pricing

    sigma = 0.10
    T = 7 / 365.0
    stop_atm_delta = 0.50
    stop_spot = options_pricing.implied_spot_for_delta(stop_atm_delta, 24000.0, T, vwap_credit_strategy.RISK_FREE_RATE, sigma, "CE")
    check_delta = options_pricing.bs_delta(stop_spot, 24000.0, T, vwap_credit_strategy.RISK_FREE_RATE, sigma, "CE")
    assert check_delta == pytest.approx(stop_atm_delta, abs=1e-4)


# --- _check_for_entry_signal risk-control gates (parity with VWAP's real entry path) ---

def _mock_entry_signal_prereqs(monkeypatch):
    monkeypatch.setattr(vwap_credit_strategy.state_store, "get_credit_position", lambda: None)
    monkeypatch.setattr(vwap_credit_strategy.state_store, "get_credit_trades_today", lambda: 0)
    monkeypatch.setattr(
        vwap_credit_strategy.vwap_strategy, "detect_signals",
        lambda *a, **k: [{"date": "2026-07-23 10:00:00", "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 120, "criteria": {}}],
    )
    monkeypatch.setattr(vwap_credit_strategy.state_store, "get_credit_last_processed_signal_at", lambda: None)
    monkeypatch.setattr(vwap_credit_strategy.state_store, "set_credit_last_processed_signal_at", lambda v: None)
    monkeypatch.setattr(vwap_credit_strategy.vwap_strategy, "is_signal_stale", lambda *a, **k: False)


def test_check_for_entry_signal_skips_when_entries_auto_paused(monkeypatch):
    _mock_entry_signal_prereqs(monkeypatch)
    monkeypatch.setattr(vwap_credit_strategy.risk_control, "entries_paused", lambda: True)

    logged = []
    monkeypatch.setattr(vwap_credit_strategy.state_store, "log_credit_event", lambda e: logged.append(e))
    entered = []
    monkeypatch.setattr(vwap_credit_strategy, "_enter_position", lambda *a, **k: entered.append(1))

    vwap_credit_strategy._check_for_entry_signal(kite=object(), bias_candles=[{"date": "x"}, {"date": "y"}], entry_candles=[{"date": "x2"}, {"date": "y2"}], max_trades_per_day=5)

    assert entered == []
    assert logged[0]["event"] == "entry_skipped"
    assert logged[0]["reason"] == "auto_paused_consecutive_losses"


def test_check_for_entry_signal_skips_when_daily_loss_limit_hit(monkeypatch):
    _mock_entry_signal_prereqs(monkeypatch)
    monkeypatch.setattr(vwap_credit_strategy.risk_control, "entries_paused", lambda: False)
    monkeypatch.setattr(vwap_credit_strategy.risk_control, "daily_loss_limit_hit", lambda kite: True)

    logged = []
    monkeypatch.setattr(vwap_credit_strategy.state_store, "log_credit_event", lambda e: logged.append(e))
    entered = []
    monkeypatch.setattr(vwap_credit_strategy, "_enter_position", lambda *a, **k: entered.append(1))

    vwap_credit_strategy._check_for_entry_signal(kite=object(), bias_candles=[{"date": "x"}, {"date": "y"}], entry_candles=[{"date": "x2"}, {"date": "y2"}], max_trades_per_day=5)

    assert entered == []
    assert logged[0]["event"] == "entry_skipped"
    assert logged[0]["reason"] == "daily_loss_limit_hit"


def test_check_for_entry_signal_enters_immediately_with_oi_as_advisory_context(monkeypatch):
    # 2026-08-24: OI-level confirmation no longer gates entry - a signal that
    # clears the risk checks above enters right away, in the VWAP-detected
    # direction, with the OI resistance/support attached only as advisory
    # context (never used to delay, block, or flip the trade).
    _mock_entry_signal_prereqs(monkeypatch)
    monkeypatch.setattr(vwap_credit_strategy.risk_control, "entries_paused", lambda: False)
    monkeypatch.setattr(vwap_credit_strategy.risk_control, "daily_loss_limit_hit", lambda kite: False)
    monkeypatch.setattr(
        vwap_credit_strategy.market_data, "get_cache",
        lambda: {
            "credit_option_meta": {}, "credit_option_quotes": {},
            "equity_quotes": {vwap_credit_strategy.NIFTY_INDEX_KEY: {"last_price": 24200.0}},
        },
    )
    monkeypatch.setattr(vwap_credit_strategy.pcr_calc, "compute_oi_by_strike", lambda *a, **k: {})
    monkeypatch.setattr(
        vwap_credit_strategy.pcr_calc, "summarize_oi_by_strike",
        lambda *a, **k: {"resistance_strike": 24300, "support_strike": 24100},
    )
    monkeypatch.setattr(vwap_credit_strategy.market_bias, "get_live_bias", lambda: {"pcr": 1.1})
    entered = []
    monkeypatch.setattr(
        vwap_credit_strategy, "_enter_position",
        lambda kite, direction, signal, bias, oi_context=None: entered.append((direction, bias, oi_context)),
    )

    vwap_credit_strategy._check_for_entry_signal(
        kite=object(), bias_candles=[{"date": "x"}, {"date": "y"}],
        entry_candles=[{"date": "x2"}, {"date": "y2"}], max_trades_per_day=5,
    )

    assert entered == [("LONG", {"pcr": 1.1}, {"resistance_strike": 24300, "support_strike": 24100})]


def test_check_for_entry_signal_enters_even_when_no_oi_data_available(monkeypatch):
    # Missing OI data used to skip the trade outright (reason=no_oi_data) -
    # now it's advisory only, so entry still happens with oi_context=None.
    _mock_entry_signal_prereqs(monkeypatch)
    monkeypatch.setattr(vwap_credit_strategy.risk_control, "entries_paused", lambda: False)
    monkeypatch.setattr(vwap_credit_strategy.risk_control, "daily_loss_limit_hit", lambda kite: False)
    monkeypatch.setattr(
        vwap_credit_strategy.market_data, "get_cache",
        lambda: {
            "credit_option_meta": {}, "credit_option_quotes": {},
            "equity_quotes": {vwap_credit_strategy.NIFTY_INDEX_KEY: {"last_price": 24200.0}},
        },
    )
    monkeypatch.setattr(vwap_credit_strategy.pcr_calc, "compute_oi_by_strike", lambda *a, **k: {})
    monkeypatch.setattr(vwap_credit_strategy.pcr_calc, "summarize_oi_by_strike", lambda *a, **k: None)
    monkeypatch.setattr(vwap_credit_strategy.market_bias, "get_live_bias", lambda: {"pcr": 1.1})
    entered = []
    monkeypatch.setattr(
        vwap_credit_strategy, "_enter_position",
        lambda kite, direction, signal, bias, oi_context=None: entered.append((direction, oi_context)),
    )

    vwap_credit_strategy._check_for_entry_signal(
        kite=object(), bias_candles=[{"date": "x"}, {"date": "y"}],
        entry_candles=[{"date": "x2"}, {"date": "y2"}], max_trades_per_day=5,
    )

    assert entered == [("LONG", None)]


# --- compute_margin_required / _cap_lots_by_real_margin ---

class _FakeKiteBasketMargins:
    def __init__(self, total, raise_on_call=False):
        self._total = total
        self._raise_on_call = raise_on_call
        self.calls = []

    def basket_order_margins(self, basket, consider_positions=True):
        if self._raise_on_call:
            raise RuntimeError("boom")
        self.calls.append(basket)
        return {"final": {"total": self._total}}

    def margins(self, segment):
        return {"available": {"live_balance": 100_000.0}}


def test_compute_margin_required_returns_the_final_total(monkeypatch):
    kite = _FakeKiteBasketMargins(total=371_330.29)
    legs_spec = [
        {"tradingsymbol": "NIFTY23550PE", "transaction_type": "SELL", "quantity": 260},
        {"tradingsymbol": "NIFTY23450PE", "transaction_type": "BUY", "quantity": 260},
    ]
    result = vwap_credit_strategy.compute_margin_required(kite, legs_spec)
    assert result == 371_330.29
    assert kite.calls[0][0]["tradingsymbol"] == "NIFTY23550PE"
    assert kite.calls[0][0]["transaction_type"] == "SELL"
    assert kite.calls[0][0]["product"] == "NRML"


def test_compute_margin_required_returns_none_on_failure():
    kite = _FakeKiteBasketMargins(total=0, raise_on_call=True)
    result = vwap_credit_strategy.compute_margin_required(kite, [
        {"tradingsymbol": "NIFTY23550PE", "transaction_type": "SELL", "quantity": 65},
    ])
    assert result is None


def test_cap_lots_by_real_margin_unchanged_when_it_already_fits(monkeypatch):
    kite = _FakeKiteBasketMargins(total=50_000.0)  # well within the 100,000 available
    lots = vwap_credit_strategy._cap_lots_by_real_margin(kite, 4, SHORT_LEG_FOR_MARGIN, LONG_LEG_FOR_MARGIN)
    assert lots == 4


def test_cap_lots_by_real_margin_reduces_when_it_does_not_fit(monkeypatch):
    # Real incident numbers: candidate sizing wanted more than available margin allows.
    kite = _FakeKiteBasketMargins(total=371_330.29)  # margin required for the candidate lot count
    monkeypatch.setattr(kite, "margins", lambda segment: {"available": {"live_balance": 303_609.89}})
    lots = vwap_credit_strategy._cap_lots_by_real_margin(kite, 4, SHORT_LEG_FOR_MARGIN, LONG_LEG_FOR_MARGIN)
    # margin_per_lot = 371330.29 / 4 = 92832.57 -> floor(303609.89 / 92832.57) = 3
    assert lots == 3


def test_cap_lots_by_real_margin_falls_back_when_margin_call_fails():
    kite = _FakeKiteBasketMargins(total=0, raise_on_call=True)
    lots = vwap_credit_strategy._cap_lots_by_real_margin(kite, 4, SHORT_LEG_FOR_MARGIN, LONG_LEG_FOR_MARGIN)
    assert lots == 4  # unchanged - can't block the trade over a data gap


def test_cap_lots_by_real_margin_falls_back_when_margins_fetch_fails(monkeypatch):
    kite = _FakeKiteBasketMargins(total=50_000.0)

    def broken_margins(segment):
        raise RuntimeError("boom")
    monkeypatch.setattr(kite, "margins", broken_margins)

    lots = vwap_credit_strategy._cap_lots_by_real_margin(kite, 4, SHORT_LEG_FOR_MARGIN, LONG_LEG_FOR_MARGIN)
    assert lots == 4


SHORT_LEG_FOR_MARGIN = {"tradingsymbol": "NIFTY23550PE", "lot_size": 65}
LONG_LEG_FOR_MARGIN = {"tradingsymbol": "NIFTY23450PE", "lot_size": 65}


# --- _enter_position: real order placement + risk-based sizing (parity with VWAP's real entry path) ---

SHORT_LEG = {"tradingsymbol": "NIFTY23800PE", "strike": 23800.0, "lot_size": 65, "instrument_token": 1, "ltp": 46.35, "delta": -0.244}
LONG_LEG = {"tradingsymbol": "NIFTY23700PE", "strike": 23700.0, "lot_size": 65, "instrument_token": 2, "ltp": 29.60}
OPTION_META = {"expiry": "2026-07-30", "expiry_type": "monthly", "by_type": {"CE": [], "PE": []}, "strikes_by_key": {}}


def _mock_enter_position_prereqs(monkeypatch, dynamic_lots_return):
    monkeypatch.setattr(
        vwap_credit_strategy.market_data, "get_cache",
        lambda: {
            "equity_quotes": {vwap_credit_strategy.NIFTY_INDEX_KEY: {"last_price": 23850.0}},
            "credit_option_meta": OPTION_META,
            "credit_option_quotes": {
                "NFO:NIFTY23800PE": {"last_price": 46.35}, "NFO:NIFTY23700PE": {"last_price": 29.60},
            },
        },
    )
    monkeypatch.setattr(vwap_credit_strategy.options_selector, "_years_to_expiry", lambda expiry: 7 / 365.0)
    monkeypatch.setattr(
        vwap_credit_strategy.options_selector, "select_credit_spread_strikes",
        lambda *a, **k: {"short": SHORT_LEG, "long": LONG_LEG},
    )
    monkeypatch.setattr(vwap_credit_strategy.vwap_strategy, "compute_dynamic_lots", lambda kite, risk, lot_size, risk_pct=None: dynamic_lots_return)
    monkeypatch.setattr(vwap_credit_strategy.order_service, "preview", lambda order: {"confirmation_token": "t"})
    monkeypatch.setattr(vwap_credit_strategy.order_service, "place", lambda token, confirm: {"order_id": "X", "status": "placed"})


def test_enter_position_places_real_orders_sell_short_then_buy_long(monkeypatch):
    _mock_enter_position_prereqs(monkeypatch, dynamic_lots_return=5)
    submitted = []
    monkeypatch.setattr(
        vwap_credit_strategy.order_service, "preview",
        lambda order: submitted.append(order) or {"confirmation_token": "t"},
    )
    stored = []
    monkeypatch.setattr(vwap_credit_strategy.state_store, "set_credit_position", lambda p: stored.append(p))
    monkeypatch.setattr(vwap_credit_strategy.state_store, "increment_credit_trades_today", lambda: 1)
    monkeypatch.setattr(vwap_credit_strategy.state_store, "log_credit_event", lambda e: None)

    vwap_credit_strategy._enter_position(kite=object(), direction="SHORT", signal={"date": "2026-07-23 10:00:00"}, bias=None)

    assert len(submitted) == 2
    assert submitted[0]["tradingsymbol"] == "NIFTY23800PE" and submitted[0]["transaction_type"] == "SELL"
    assert submitted[1]["tradingsymbol"] == "NIFTY23700PE" and submitted[1]["transaction_type"] == "BUY"
    assert stored[0]["quantity"] == 5 * 65
    assert stored[0]["entry_credit"] == pytest.approx(16.75)  # real fill prices: 46.35 - 29.60
    assert len(stored[0]["legs"]) == 2


def test_enter_position_sizes_off_full_max_loss_not_risk_at_stop(monkeypatch):
    # SHORT_LEG/LONG_LEG strikes 23800PE/23700PE -> spread_width=100,
    # entry_credit=16.75 -> max_loss_per_share=83.25. This must be what's
    # passed to compute_dynamic_lots for sizing - NOT estimate_risk_at_
    # stop's much smaller figure (see test_estimate_risk_at_stop_is_much_
    # smaller_than_full_max_loss), since nothing can react to an overnight
    # gap the way the stop reacts during market hours. direction="LONG" here
    # (not "SHORT" like the sibling test above) so option_type resolves to
    # "PE", matching the fixture's actual PE legs - needed for the sigma
    # inversion behind risk_at_stop_per_share to succeed.
    _mock_enter_position_prereqs(monkeypatch, dynamic_lots_return=5)
    captured_risk = []
    monkeypatch.setattr(
        vwap_credit_strategy.vwap_strategy, "compute_dynamic_lots",
        lambda kite, risk, lot_size, risk_pct=None: captured_risk.append(risk) or 5,
    )
    stored = []
    monkeypatch.setattr(vwap_credit_strategy.state_store, "set_credit_position", lambda p: stored.append(p))
    monkeypatch.setattr(vwap_credit_strategy.state_store, "increment_credit_trades_today", lambda: 1)
    monkeypatch.setattr(vwap_credit_strategy.state_store, "log_credit_event", lambda e: None)

    vwap_credit_strategy._enter_position(kite=object(), direction="LONG", signal={"date": "2026-07-23 10:00:00"}, bias=None)

    assert captured_risk == [pytest.approx(83.25)]
    assert stored[0]["max_loss_per_share"] == pytest.approx(83.25)
    assert stored[0]["risk_at_stop_per_share"] is not None
    assert stored[0]["risk_at_stop_per_share"] < stored[0]["max_loss_per_share"]  # kept only for reference


def test_enter_position_caps_lots_when_real_margin_does_not_fit(monkeypatch):
    # Risk-based sizing wants 5 lots, but the real SPAN+exposure margin
    # only actually covers 3 - the real number placed must reflect the
    # margin cap, not the uncapped risk-based figure.
    _mock_enter_position_prereqs(monkeypatch, dynamic_lots_return=5)
    kite = _FakeKiteBasketMargins(total=162_500.0)  # 32,500/lot at 5 lots
    monkeypatch.setattr(kite, "margins", lambda segment: {"available": {"live_balance": 100_000.0}})
    submitted = []
    monkeypatch.setattr(
        vwap_credit_strategy.order_service, "preview",
        lambda order: submitted.append(order) or {"confirmation_token": "t"},
    )
    stored = []
    monkeypatch.setattr(vwap_credit_strategy.state_store, "set_credit_position", lambda p: stored.append(p))
    monkeypatch.setattr(vwap_credit_strategy.state_store, "increment_credit_trades_today", lambda: 1)
    monkeypatch.setattr(vwap_credit_strategy.state_store, "log_credit_event", lambda e: None)

    vwap_credit_strategy._enter_position(kite=kite, direction="SHORT", signal={"date": "2026-07-23 10:00:00"}, bias=None)

    # floor(100,000 / 32,500) = 3
    assert stored[0]["quantity"] == 3 * 65
    assert submitted[0]["quantity"] == 3 * 65


def test_enter_position_skips_when_real_margin_cant_cover_even_one_lot(monkeypatch):
    _mock_enter_position_prereqs(monkeypatch, dynamic_lots_return=5)
    kite = _FakeKiteBasketMargins(total=1_000_000.0)  # 200,000/lot - way more than available
    monkeypatch.setattr(kite, "margins", lambda segment: {"available": {"live_balance": 100_000.0}})
    stored = []
    monkeypatch.setattr(vwap_credit_strategy.state_store, "set_credit_position", lambda p: stored.append(p))
    logged = []
    monkeypatch.setattr(vwap_credit_strategy.state_store, "log_credit_event", lambda e: logged.append(e))

    vwap_credit_strategy._enter_position(kite=kite, direction="SHORT", signal={"date": "2026-07-23 10:00:00"}, bias=None)

    assert stored == []
    assert logged[0]["event"] == "entry_skipped"
    assert logged[0]["reason"] == "insufficient_real_margin"


def test_enter_position_falls_back_to_default_lots_when_margin_unavailable(monkeypatch):
    _mock_enter_position_prereqs(monkeypatch, dynamic_lots_return=None)
    stored = []
    monkeypatch.setattr(vwap_credit_strategy.state_store, "set_credit_position", lambda p: stored.append(p))
    monkeypatch.setattr(vwap_credit_strategy.state_store, "increment_credit_trades_today", lambda: 1)
    monkeypatch.setattr(vwap_credit_strategy.state_store, "log_credit_event", lambda e: None)

    vwap_credit_strategy._enter_position(kite=object(), direction="SHORT", signal={"date": "2026-07-23 10:00:00"}, bias=None)

    assert stored[0]["quantity"] == vwap_credit_strategy.CREDIT_LOTS_PER_TRADE * 65


def test_enter_position_skips_when_margin_cant_cover_even_one_lot(monkeypatch):
    _mock_enter_position_prereqs(monkeypatch, dynamic_lots_return=0)
    stored = []
    monkeypatch.setattr(vwap_credit_strategy.state_store, "set_credit_position", lambda p: stored.append(p))
    logged = []
    monkeypatch.setattr(vwap_credit_strategy.state_store, "log_credit_event", lambda e: logged.append(e))

    vwap_credit_strategy._enter_position(kite=object(), direction="SHORT", signal={"date": "2026-07-23 10:00:00"}, bias=None)

    assert stored == []
    assert logged[0]["event"] == "entry_skipped"
    assert logged[0]["reason"] == "insufficient_margin"


def test_enter_position_unwinds_short_leg_if_long_leg_fails(monkeypatch):
    _mock_enter_position_prereqs(monkeypatch, dynamic_lots_return=5)
    submitted = []

    def fake_preview(order):
        if order["tradingsymbol"] == "NIFTY23700PE" and order["transaction_type"] == "BUY":
            raise vwap_credit_strategy.order_service.OrderValidationError("boom")
        submitted.append(order)
        return {"confirmation_token": "t"}

    monkeypatch.setattr(vwap_credit_strategy.order_service, "preview", fake_preview)
    stored = []
    monkeypatch.setattr(vwap_credit_strategy.state_store, "set_credit_position", lambda p: stored.append(p))
    logged = []
    monkeypatch.setattr(vwap_credit_strategy.state_store, "log_credit_event", lambda e: logged.append(e))

    vwap_credit_strategy._enter_position(kite=object(), direction="SHORT", signal={"date": "2026-07-23 10:00:00"}, bias=None)

    # Short leg sold, then bought back to unwind after the long leg failed.
    assert submitted[0]["tradingsymbol"] == "NIFTY23800PE" and submitted[0]["transaction_type"] == "SELL"
    assert submitted[1]["tradingsymbol"] == "NIFTY23800PE" and submitted[1]["transaction_type"] == "BUY"
    assert stored == []
    assert logged[-1]["event"] == "entry_failed"
    assert logged[-1]["reason"] == "credit_spread_leg_order_failed"
    assert "NIFTY23700PE" in logged[-1]["detail"]
    assert "boom" in logged[-1]["detail"]
