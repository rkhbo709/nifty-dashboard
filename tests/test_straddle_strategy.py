from kiteconnect.exceptions import InputException

from app.services import straddle_strategy

OPTION_META = {
    "expiry": "2026-07-10", "expiry_type": "weekly",
    "by_type": {"CE": ["NFO:NIFTY_CE_24000"], "PE": ["NFO:NIFTY_PE_24000"]},
    "strikes_by_key": {
        "NFO:NIFTY_CE_24000": {
            "strike": 24000, "lot_size": 75, "tradingsymbol": "NIFTY_CE_24000", "instrument_token": 1,
        },
        "NFO:NIFTY_PE_24000": {
            "strike": 24000, "lot_size": 75, "tradingsymbol": "NIFTY_PE_24000", "instrument_token": 2,
        },
    },
}

CONDOR_OPTION_META = {
    "expiry": "2026-07-10", "expiry_type": "weekly",
    "by_type": {
        "CE": ["NFO:CE24500", "NFO:CE24600", "NFO:CE24700"],
        "PE": ["NFO:PE23300", "NFO:PE23400", "NFO:PE23500"],
    },
    "strikes_by_key": {
        "NFO:CE24500": {"strike": 24500, "lot_size": 75, "tradingsymbol": "CE24500", "instrument_token": 10},
        "NFO:CE24600": {"strike": 24600, "lot_size": 75, "tradingsymbol": "CE24600", "instrument_token": 11},
        "NFO:CE24700": {"strike": 24700, "lot_size": 75, "tradingsymbol": "CE24700", "instrument_token": 12},
        "NFO:PE23300": {"strike": 23300, "lot_size": 75, "tradingsymbol": "PE23300", "instrument_token": 20},
        "NFO:PE23400": {"strike": 23400, "lot_size": 75, "tradingsymbol": "PE23400", "instrument_token": 21},
        "NFO:PE23500": {"strike": 23500, "lot_size": 75, "tradingsymbol": "PE23500", "instrument_token": 22},
    },
}


def _mock_market_data(
    monkeypatch, ce_price=100.0, pe_price=90.0, spot=24010.0, option_quotes=None,
    condor_option_meta=None, condor_option_quotes=None,
):
    default_quotes = option_quotes if option_quotes is not None else {
        "NFO:NIFTY_CE_24000": {"last_price": ce_price},
        "NFO:NIFTY_PE_24000": {"last_price": pe_price},
    }
    monkeypatch.setattr(
        straddle_strategy.market_data, "get_cache", lambda: {
            "equity_quotes": {"NSE:NIFTY 50": {"last_price": spot}},
            "rolled_forward_option_quotes": default_quotes,
            "straddle_option_meta": condor_option_meta if condor_option_meta is not None else CONDOR_OPTION_META,
            "straddle_option_quotes": condor_option_quotes if condor_option_quotes is not None else default_quotes,
        },
    )


# --- current_straddle_cost ---

def test_current_straddle_cost_sums_sell_legs(monkeypatch):
    _mock_market_data(monkeypatch, option_quotes={
        "NFO:NIFTY_CE_24000": {"last_price": 50.0}, "NFO:NIFTY_PE_24000": {"last_price": 60.0},
    })
    position = {"structure": "straddle", "legs": [
        {"tradingsymbol": "NIFTY_CE_24000", "transaction_type": "SELL"},
        {"tradingsymbol": "NIFTY_PE_24000", "transaction_type": "SELL"},
    ]}
    assert straddle_strategy.current_straddle_cost(position) == 110.0


def test_current_straddle_cost_nets_buy_legs_for_iron_condor(monkeypatch):
    # Iron Condor reads straddle_option_quotes (the further-dated,
    # multi-day-hold chain), NOT rolled_forward_option_quotes.
    _mock_market_data(monkeypatch, condor_option_quotes={
        "NFO:CE24600": {"last_price": 40.0}, "NFO:PE23500": {"last_price": 35.0},
        "NFO:CE24700": {"last_price": 15.0}, "NFO:PE23400": {"last_price": 12.0},
    })
    position = {"structure": "iron_condor", "legs": [
        {"tradingsymbol": "CE24600", "transaction_type": "SELL"},
        {"tradingsymbol": "PE23500", "transaction_type": "SELL"},
        {"tradingsymbol": "CE24700", "transaction_type": "BUY"},
        {"tradingsymbol": "PE23400", "transaction_type": "BUY"},
    ]}
    # Cost to close = buy back the shorts (40+35) minus proceeds from
    # selling the longs (15+12) = 75 - 27 = 48.
    assert straddle_strategy.current_straddle_cost(position) == 48.0


def test_current_straddle_cost_iron_condor_falls_back_to_rolled_forward_quotes(monkeypatch):
    # A real Iron Condor already open when STRADDLE_MIN_DAYS_TO_EXPIRY
    # resolves to a different expiry than it was actually opened on (e.g.
    # its own days-to-expiry dropped below that threshold during its own
    # multi-day hold) must not go silently unmonitored - see
    # current_straddle_cost's own docstring.
    monkeypatch.setattr(
        straddle_strategy.market_data, "get_cache", lambda: {
            "straddle_option_quotes": {},  # this position's real legs aren't here anymore
            "rolled_forward_option_quotes": {
                "NFO:CE24600": {"last_price": 50.0}, "NFO:PE23500": {"last_price": 60.0},
            },
        },
    )
    position = {"structure": "iron_condor", "legs": [
        {"tradingsymbol": "CE24600", "transaction_type": "SELL"},
        {"tradingsymbol": "PE23500", "transaction_type": "SELL"},
    ]}
    assert straddle_strategy.current_straddle_cost(position) == 110.0


def test_current_straddle_cost_none_when_a_leg_quote_is_missing(monkeypatch):
    monkeypatch.setattr(
        straddle_strategy.market_data, "get_cache",
        lambda: {"rolled_forward_option_quotes": {"NFO:NIFTY_CE_24000": {"last_price": 50.0}}},
    )
    position = {"structure": "straddle", "legs": [
        {"tradingsymbol": "NIFTY_CE_24000", "transaction_type": "SELL"},
        {"tradingsymbol": "NIFTY_PE_24000", "transaction_type": "SELL"},
    ]}
    assert straddle_strategy.current_straddle_cost(position) is None


# --- _enter_straddle ---

def test_enter_straddle_sells_both_legs_and_stores_position(monkeypatch):
    _mock_market_data(monkeypatch, ce_price=100.0, pe_price=90.0, spot=24010.0)
    monkeypatch.setattr(straddle_strategy.instruments, "nearest_expiry_nifty_options", lambda k, **kwargs: OPTION_META)

    submitted = []
    stored = []
    logged = []
    monkeypatch.setattr(straddle_strategy.order_service, "preview", lambda order: submitted.append(order) or {"confirmation_token": "t"})
    monkeypatch.setattr(straddle_strategy.order_service, "place", lambda token, confirm: {"order_id": "X", "status": "placed"})
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_position", lambda p: stored.append(p))
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: logged.append(e))

    straddle_strategy._enter_straddle(kite=object())

    assert len(submitted) == 2
    assert submitted[0]["transaction_type"] == "SELL"
    assert submitted[0]["tradingsymbol"] == "NIFTY_CE_24000"
    assert submitted[0]["quantity"] == 75
    assert submitted[1]["transaction_type"] == "SELL"
    assert submitted[1]["tradingsymbol"] == "NIFTY_PE_24000"

    assert len(stored) == 1
    pos = stored[0]
    assert pos["structure"] == "straddle"
    assert pos["strike"] == 24000
    assert pos["entry_credit"] == 190.0
    assert len(pos["legs"]) == 2
    assert logged[-1]["event"] == "entry"


def test_enter_straddle_skips_without_option_chain(monkeypatch):
    monkeypatch.setattr(straddle_strategy.instruments, "nearest_expiry_nifty_options", lambda k, **kwargs: {"expiry": None})
    logged = []
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: logged.append(e))

    straddle_strategy._enter_straddle(kite=object())
    assert logged[-1]["reason"] == "no_option_chain"


def test_enter_straddle_skips_without_atm_pair(monkeypatch):
    _mock_market_data(monkeypatch)
    lopsided_meta = {**OPTION_META, "by_type": {"CE": ["NFO:NIFTY_CE_24000"], "PE": []}}
    monkeypatch.setattr(straddle_strategy.instruments, "nearest_expiry_nifty_options", lambda k, **kwargs: lopsided_meta)
    logged = []
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: logged.append(e))

    straddle_strategy._enter_straddle(kite=object())
    assert logged[-1]["reason"] == "no_common_atm_strike"


def test_enter_straddle_unwinds_ce_leg_if_pe_leg_fails(monkeypatch):
    _mock_market_data(monkeypatch)
    monkeypatch.setattr(straddle_strategy.instruments, "nearest_expiry_nifty_options", lambda k, **kwargs: OPTION_META)

    submitted = []
    logged = []
    stored = []

    def fake_preview(order):
        if order["tradingsymbol"] == "NIFTY_PE_24000" and order["transaction_type"] == "SELL":
            raise straddle_strategy.order_service.OrderValidationError("boom")
        submitted.append(order)
        return {"confirmation_token": "t"}

    monkeypatch.setattr(straddle_strategy.order_service, "preview", fake_preview)
    monkeypatch.setattr(straddle_strategy.order_service, "place", lambda token, confirm: {"order_id": "X", "status": "placed"})
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_position", lambda p: stored.append(p))
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: logged.append(e))

    straddle_strategy._enter_straddle(kite=object())

    # CE sold, then bought back to unwind after the PE leg failed.
    assert submitted[0]["tradingsymbol"] == "NIFTY_CE_24000" and submitted[0]["transaction_type"] == "SELL"
    assert submitted[1]["tradingsymbol"] == "NIFTY_CE_24000" and submitted[1]["transaction_type"] == "BUY"
    assert stored == []
    assert logged[-1]["reason"] == "straddle_leg_order_failed"
    # The actual failure reason is captured for dashboard-visible diagnosis,
    # not just Cloud Run's own logs.
    assert "NIFTY_PE_24000" in logged[-1]["detail"]
    assert "boom" in logged[-1]["detail"]


def test_enter_straddle_unwinds_when_kite_itself_rejects_the_order(monkeypatch):
    # A real broker-side rejection (margin shortfall, a risk check) raises a
    # raw kiteconnect exception, not the app's own OrderValidationError -
    # _submit_order must catch this too, or the whole tick aborts before
    # day_state["entered_today"] is ever persisted (see _submit_order's
    # docstring) and the strategy retries the same doomed entry forever.
    _mock_market_data(monkeypatch)
    monkeypatch.setattr(straddle_strategy.instruments, "nearest_expiry_nifty_options", lambda k, **kwargs: OPTION_META)

    submitted = []
    logged = []
    stored = []

    def fake_preview(order):
        if order["tradingsymbol"] == "NIFTY_PE_24000" and order["transaction_type"] == "SELL":
            raise InputException("margin shortfall")
        submitted.append(order)
        return {"confirmation_token": "t"}

    monkeypatch.setattr(straddle_strategy.order_service, "preview", fake_preview)
    monkeypatch.setattr(straddle_strategy.order_service, "place", lambda token, confirm: {"order_id": "X", "status": "placed"})
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_position", lambda p: stored.append(p))
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: logged.append(e))

    straddle_strategy._enter_straddle(kite=object())

    assert submitted[0]["tradingsymbol"] == "NIFTY_CE_24000" and submitted[0]["transaction_type"] == "SELL"
    assert submitted[1]["tradingsymbol"] == "NIFTY_CE_24000" and submitted[1]["transaction_type"] == "BUY"
    assert stored == []
    assert logged[-1]["reason"] == "straddle_leg_order_failed"


# --- _enter_iron_condor ---

def test_enter_iron_condor_sells_strangle_and_buys_wings(monkeypatch):
    option_quotes = {
        "NFO:CE24500": {"last_price": 55.0}, "NFO:CE24600": {"last_price": 40.0}, "NFO:CE24700": {"last_price": 25.0},
        "NFO:PE23300": {"last_price": 20.0}, "NFO:PE23400": {"last_price": 30.0}, "NFO:PE23500": {"last_price": 45.0},
    }
    _mock_market_data(monkeypatch, spot=24000.0, condor_option_quotes=option_quotes)
    monkeypatch.setattr(
        straddle_strategy.options_selector, "select_iron_condor_strikes",
        lambda candidate_prices, strikes_by_key, ce_keys, pe_keys, spot, T: {
            "short_ce": CONDOR_OPTION_META["strikes_by_key"]["NFO:CE24600"],
            "short_pe": CONDOR_OPTION_META["strikes_by_key"]["NFO:PE23500"],
            "long_ce": CONDOR_OPTION_META["strikes_by_key"]["NFO:CE24700"],
            "long_pe": CONDOR_OPTION_META["strikes_by_key"]["NFO:PE23400"],
        },
    )

    submitted = []
    stored = []
    logged = []
    monkeypatch.setattr(straddle_strategy.order_service, "preview", lambda order: submitted.append(order) or {"confirmation_token": "t"})
    monkeypatch.setattr(straddle_strategy.order_service, "place", lambda token, confirm: {"order_id": "X", "status": "placed"})
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_position", lambda p: stored.append(p))
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: logged.append(e))

    straddle_strategy._enter_iron_condor(kite=object())

    assert len(submitted) == 4
    assert submitted[0] == {**submitted[0], "tradingsymbol": "CE24600", "transaction_type": "SELL"}
    assert submitted[1] == {**submitted[1], "tradingsymbol": "PE23500", "transaction_type": "SELL"}
    assert submitted[2] == {**submitted[2], "tradingsymbol": "CE24700", "transaction_type": "BUY"}
    assert submitted[3] == {**submitted[3], "tradingsymbol": "PE23400", "transaction_type": "BUY"}

    assert len(stored) == 1
    pos = stored[0]
    assert pos["structure"] == "iron_condor"
    assert pos["short_ce_strike"] == 24600
    assert pos["long_pe_strike"] == 23400
    # credit = (short CE 40 + short PE 45) - (long CE 25 + long PE 30) = 30
    assert pos["entry_credit"] == 30.0
    assert logged[-1]["event"] == "entry"


def test_enter_iron_condor_skips_without_valid_strikes(monkeypatch):
    _mock_market_data(monkeypatch, spot=24000.0, condor_option_quotes={})
    monkeypatch.setattr(
        straddle_strategy.options_selector, "select_iron_condor_strikes",
        lambda *a, **k: None,
    )
    logged = []
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: logged.append(e))

    straddle_strategy._enter_iron_condor(kite=object())
    assert logged[-1]["reason"] == "no_iron_condor_strikes"


def test_enter_iron_condor_skips_without_option_chain(monkeypatch):
    _mock_market_data(monkeypatch, condor_option_meta={"expiry": None})
    logged = []
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: logged.append(e))

    straddle_strategy._enter_iron_condor(kite=object())
    assert logged[-1]["reason"] == "no_option_chain"


# --- preview_strikes ---

def test_preview_strikes_straddle_returns_ce_pe_without_touching_orders_or_state(monkeypatch):
    _mock_market_data(monkeypatch, ce_price=100.0, pe_price=90.0, spot=24010.0)
    monkeypatch.setattr(straddle_strategy.instruments, "nearest_expiry_nifty_options", lambda k, **kwargs: OPTION_META)

    def fail_if_called(*args, **kwargs):
        raise AssertionError("preview_strikes must never touch orders or Firestore")

    monkeypatch.setattr(straddle_strategy.order_service, "preview", fail_if_called)
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_position", fail_if_called)
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", fail_if_called)

    result = straddle_strategy.preview_strikes(kite=object(), structure="straddle")

    assert result == {
        "structure": "straddle",
        "ce_tradingsymbol": "NIFTY_CE_24000", "ce_strike": 24000,
        "pe_tradingsymbol": "NIFTY_PE_24000", "pe_strike": 24000,
        "expiry": "2026-07-10", "expiry_type": "weekly",
    }


def test_preview_strikes_iron_condor_returns_all_four_legs(monkeypatch):
    option_quotes = {
        "NFO:CE24500": {"last_price": 55.0}, "NFO:CE24600": {"last_price": 40.0}, "NFO:CE24700": {"last_price": 25.0},
        "NFO:PE23300": {"last_price": 20.0}, "NFO:PE23400": {"last_price": 30.0}, "NFO:PE23500": {"last_price": 45.0},
    }
    _mock_market_data(monkeypatch, spot=24000.0, condor_option_quotes=option_quotes)
    monkeypatch.setattr(
        straddle_strategy.options_selector, "select_iron_condor_strikes",
        lambda candidate_prices, strikes_by_key, ce_keys, pe_keys, spot, T: {
            "short_ce": CONDOR_OPTION_META["strikes_by_key"]["NFO:CE24600"],
            "short_pe": CONDOR_OPTION_META["strikes_by_key"]["NFO:PE23500"],
            "long_ce": CONDOR_OPTION_META["strikes_by_key"]["NFO:CE24700"],
            "long_pe": CONDOR_OPTION_META["strikes_by_key"]["NFO:PE23400"],
        },
    )

    result = straddle_strategy.preview_strikes(kite=object(), structure="iron_condor")

    assert result == {
        "structure": "iron_condor",
        "short_ce_tradingsymbol": "CE24600", "short_ce_strike": 24600,
        "short_pe_tradingsymbol": "PE23500", "short_pe_strike": 23500,
        "long_ce_tradingsymbol": "CE24700", "long_ce_strike": 24700,
        "long_pe_tradingsymbol": "PE23400", "long_pe_strike": 23400,
        "expiry": "2026-07-10", "expiry_type": "weekly",
    }


def test_preview_strikes_returns_none_without_option_chain(monkeypatch):
    monkeypatch.setattr(straddle_strategy.instruments, "nearest_expiry_nifty_options", lambda k, **kwargs: {"expiry": None})
    assert straddle_strategy.preview_strikes(kite=object(), structure="straddle") is None


# --- _order_filled / _cancel_order_safe ---

class _FakeKite:
    def __init__(self, order_history=None, raise_on_history=False, raise_on_cancel=False):
        self._order_history = order_history or {}
        self._raise_on_history = raise_on_history
        self._raise_on_cancel = raise_on_cancel
        self.cancelled = []
        self.VARIETY_REGULAR = "regular"

    def order_history(self, order_id):
        if self._raise_on_history:
            raise RuntimeError("boom")
        return self._order_history.get(order_id, [])

    def cancel_order(self, variety, order_id):
        if self._raise_on_cancel:
            raise RuntimeError("boom")
        self.cancelled.append(order_id)


def test_order_filled_true_when_last_status_complete():
    kite = _FakeKite(order_history={"X": [{"status": "OPEN"}, {"status": "COMPLETE"}]})
    assert straddle_strategy._order_filled(kite, "X") is True


def test_order_filled_false_when_still_open():
    kite = _FakeKite(order_history={"X": [{"status": "OPEN"}]})
    assert straddle_strategy._order_filled(kite, "X") is False


def test_order_filled_false_on_empty_history():
    kite = _FakeKite(order_history={})
    assert straddle_strategy._order_filled(kite, "X") is False


def test_order_filled_false_on_exception():
    kite = _FakeKite(raise_on_history=True)
    assert straddle_strategy._order_filled(kite, "X") is False


def test_cancel_order_safe_swallows_exception():
    kite = _FakeKite(raise_on_cancel=True)
    straddle_strategy._cancel_order_safe(kite, "X")  # must not raise


# --- _finalize_close ---

def test_finalize_close_logs_realized_points_and_clears_position(monkeypatch):
    logged = []
    cleared = []
    risk_checks = []
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: logged.append(e))
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_position", lambda p: cleared.append(p))
    monkeypatch.setattr(straddle_strategy.risk_control, "check_and_pause_on_losing_streak", lambda: risk_checks.append(1))

    position = {"entry_credit": 50.0, "legs": [
        {"tradingsymbol": "NIFTY_CE_24000", "transaction_type": "SELL", "quantity": 75},
        {"tradingsymbol": "NIFTY_PE_24000", "transaction_type": "SELL", "quantity": 75},
    ]}
    pending = {"reason": "eod_squareoff", "exit_cost": 30.0, "legs": []}
    straddle_strategy._finalize_close(kite=object(), position=position, pending=pending)

    assert cleared == [None]
    assert logged[-1]["event"] == "exit"
    assert logged[-1]["exit_cost"] == 30.0
    assert logged[-1]["points"] == 20.0  # 50 credit collected - 30 cost to close
    assert logged[-1]["pnl_inr"] == 1500.0  # 20 * 75 qty
    assert risk_checks == [1]


def test_finalize_close_reenters_same_structure_on_roll(monkeypatch):
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: None)
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_position", lambda p: None)
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_day_state", lambda: {"date": "x", "entered_today": True, "rolls_today": 0})
    day_states = []
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_day_state", lambda s: day_states.append(s))
    entered = []
    monkeypatch.setattr(straddle_strategy, "_enter_structure", lambda kite, structure: entered.append(structure) or True)

    position = {"entry_credit": 50.0, "structure": "iron_condor", "legs": [
        {"tradingsymbol": "NIFTY_CE_24000", "transaction_type": "SELL", "quantity": 75},
    ]}
    pending = {"reason": "roll", "exit_cost": 60.0, "legs": []}
    straddle_strategy._finalize_close(kite=object(), position=position, pending=pending)

    assert entered == ["iron_condor"]
    assert day_states[-1]["rolls_today"] == 1


def test_finalize_close_reenters_and_stamps_adjustments_made_on_delta_adjustment(monkeypatch):
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: None)
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_position", lambda p: None)
    day_state_writes = []
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_day_state", lambda s: day_state_writes.append(s))
    updates = []
    monkeypatch.setattr(straddle_strategy.state_store, "update_straddle_position", lambda u: updates.append(u))
    entered = []
    monkeypatch.setattr(straddle_strategy, "_enter_structure", lambda kite, structure: entered.append(structure) or True)

    position = {"entry_credit": 50.0, "structure": "iron_condor", "legs": [
        {"tradingsymbol": "NIFTY_CE_24000", "transaction_type": "SELL", "quantity": 75},
    ]}
    pending = {"reason": "delta_adjustment", "exit_cost": 55.0, "legs": []}
    straddle_strategy._finalize_close(kite=object(), position=position, pending=pending)

    assert entered == ["iron_condor"]
    assert updates == [{"adjustments_made": 1}]
    assert day_state_writes == []  # rolls_today must NOT be touched by a delta adjustment


def test_finalize_close_does_not_reenter_roll_when_entries_auto_paused(monkeypatch):
    # A roll re-enters the same structure - it must respect the same
    # auto-pause a fresh entry would, so a losing streak this very exit
    # triggers doesn't get bypassed by rolling straight into a new position.
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: None)
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_position", lambda p: None)
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_day_state", lambda: {"date": "x", "entered_today": True, "rolls_today": 0})
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_day_state", lambda s: None)
    monkeypatch.setattr(straddle_strategy.risk_control, "entries_paused", lambda: True)
    entered = []
    monkeypatch.setattr(straddle_strategy, "_enter_structure", lambda kite, structure: entered.append(structure) or True)

    position = {"entry_credit": 50.0, "structure": "iron_condor", "legs": [
        {"tradingsymbol": "NIFTY_CE_24000", "transaction_type": "SELL", "quantity": 75},
    ]}
    pending = {"reason": "roll", "exit_cost": 60.0, "legs": []}
    straddle_strategy._finalize_close(kite=object(), position=position, pending=pending)

    assert entered == []


def test_finalize_close_does_not_count_roll_when_reentry_fails(monkeypatch):
    # A roll's CLOSE can succeed while its RE-ENTRY fails (e.g. insufficient
    # margin, a real incident) - rolls_today must only count a genuinely
    # completed roll, not just a close that happened to be for reason="roll".
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: None)
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_position", lambda p: None)
    day_state_writes = []
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_day_state", lambda s: day_state_writes.append(s))
    monkeypatch.setattr(straddle_strategy, "_enter_structure", lambda kite, structure: False)

    position = {"entry_credit": 50.0, "structure": "iron_condor", "legs": [
        {"tradingsymbol": "NIFTY_CE_24000", "transaction_type": "SELL", "quantity": 75},
    ]}
    pending = {"reason": "roll", "exit_cost": 60.0, "legs": []}
    straddle_strategy._finalize_close(kite=object(), position=position, pending=pending)

    assert day_state_writes == []  # rolls_today must not be touched


def test_finalize_close_does_not_reenter_on_stop_loss(monkeypatch):
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: None)
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_position", lambda p: None)
    entered = []
    monkeypatch.setattr(straddle_strategy, "_enter_structure", lambda kite, structure: entered.append(structure))

    position = {"entry_credit": 50.0, "structure": "straddle", "legs": [
        {"tradingsymbol": "NIFTY_CE_24000", "transaction_type": "SELL", "quantity": 75},
    ]}
    pending = {"reason": "stop_loss", "exit_cost": 100.0, "legs": []}
    straddle_strategy._finalize_close(kite=object(), position=position, pending=pending)

    assert entered == []


# --- _attempt_close ---

def _straddle_position(**overrides):
    position = {
        "entry_credit": 50.0, "structure": "straddle",
        "legs": [
            {"tradingsymbol": "NIFTY_CE_24000", "transaction_type": "SELL", "quantity": 75},
            {"tradingsymbol": "NIFTY_PE_24000", "transaction_type": "SELL", "quantity": 75},
        ],
    }
    position.update(overrides)
    return position


def test_attempt_close_first_call_submits_fresh_orders_and_stores_pending(monkeypatch):
    submitted = []
    monkeypatch.setattr(straddle_strategy.order_service, "preview", lambda order: submitted.append(order) or {"confirmation_token": "t"})
    monkeypatch.setattr(straddle_strategy.order_service, "place", lambda token, confirm: {"order_id": f"ord-{len(submitted)}", "status": "placed"})
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: None)
    updates = []
    monkeypatch.setattr(straddle_strategy.state_store, "update_straddle_position", lambda u: updates.append(u))
    finalized = []
    monkeypatch.setattr(straddle_strategy, "_finalize_close", lambda kite, pos, pending: finalized.append(pending))
    import datetime
    monkeypatch.setattr(straddle_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 7, 15, 15, 0))

    position = _straddle_position()
    straddle_strategy._attempt_close(kite=_FakeKite(), position=position, reason="eod_squareoff", exit_cost=30.0)

    assert [o["transaction_type"] for o in submitted] == ["BUY", "BUY"]  # reversing two SELL legs
    assert finalized == []  # never finalizes on the same tick as a fresh submission
    assert len(updates) == 1
    assert updates[0]["close_attempt_count"] == 1
    assert len(updates[0]["pending_close"]["legs"]) == 2


def test_attempt_close_within_grace_period_does_not_resubmit(monkeypatch):
    kite = _FakeKite(order_history={"ord-1": [{"status": "OPEN"}], "ord-2": [{"status": "OPEN"}]})
    submitted = []
    monkeypatch.setattr(straddle_strategy.order_service, "preview", lambda order: submitted.append(order) or {"confirmation_token": "t"})
    monkeypatch.setattr(straddle_strategy.order_service, "place", lambda token, confirm: {"order_id": "new", "status": "placed"})
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: None)
    updates = []
    monkeypatch.setattr(straddle_strategy.state_store, "update_straddle_position", lambda u: updates.append(u))
    finalized = []
    monkeypatch.setattr(straddle_strategy, "_finalize_close", lambda kite, pos, pending: finalized.append(pending))
    import datetime
    monkeypatch.setattr(straddle_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 7, 15, 15, 20))

    position = _straddle_position(close_attempt_count=1, pending_close={
        "reason": "eod_squareoff", "exit_cost": 30.0,
        "legs": [
            {"tradingsymbol": "NIFTY_CE_24000", "order_id": "ord-1", "error": None},
            {"tradingsymbol": "NIFTY_PE_24000", "order_id": "ord-2", "error": None},
        ],
        "attempted_at": "2026-07-07 15:15:00",  # only 20s ago, grace period (45s) not elapsed
    })
    straddle_strategy._attempt_close(kite=kite, position=position, reason="eod_squareoff", exit_cost=30.0)

    assert submitted == []  # must not resubmit while still within the grace period
    assert kite.cancelled == []
    assert finalized == []
    assert updates == []


def test_attempt_close_finalizes_once_all_legs_confirmed_filled_within_grace_period(monkeypatch):
    kite = _FakeKite(order_history={"ord-1": [{"status": "COMPLETE"}], "ord-2": [{"status": "COMPLETE"}]})
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: None)
    finalized = []
    monkeypatch.setattr(straddle_strategy, "_finalize_close", lambda kite, pos, pending: finalized.append(pending))
    import datetime
    monkeypatch.setattr(straddle_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 7, 15, 15, 20))

    pending_close = {
        "reason": "eod_squareoff", "exit_cost": 30.0,
        "legs": [
            {"tradingsymbol": "NIFTY_CE_24000", "order_id": "ord-1", "error": None},
            {"tradingsymbol": "NIFTY_PE_24000", "order_id": "ord-2", "error": None},
        ],
        "attempted_at": "2026-07-07 15:15:00",
    }
    position = _straddle_position(close_attempt_count=1, pending_close=pending_close)
    straddle_strategy._attempt_close(kite=kite, position=position, reason="eod_squareoff", exit_cost=30.0)

    assert finalized == [pending_close]


def test_attempt_close_after_grace_period_cancels_stale_and_retries_unfilled_legs_only(monkeypatch):
    # First leg already filled from the prior attempt - must NEVER be resubmitted (that would
    # open a brand new position in that contract instead of closing it). Second leg is still
    # pending after the grace period - its stale order gets cancelled and a fresh one submitted.
    kite = _FakeKite(order_history={"ord-1": [{"status": "COMPLETE"}], "ord-2": [{"status": "OPEN"}]})
    submitted = []
    monkeypatch.setattr(straddle_strategy.order_service, "preview", lambda order: submitted.append(order) or {"confirmation_token": "t"})
    monkeypatch.setattr(straddle_strategy.order_service, "place", lambda token, confirm: {"order_id": "ord-2-retry", "status": "placed"})
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: None)
    updates = []
    monkeypatch.setattr(straddle_strategy.state_store, "update_straddle_position", lambda u: updates.append(u))
    finalized = []
    monkeypatch.setattr(straddle_strategy, "_finalize_close", lambda kite, pos, pending: finalized.append(pending))
    import datetime
    monkeypatch.setattr(straddle_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 7, 15, 16, 0))

    position = _straddle_position(close_attempt_count=1, pending_close={
        "reason": "eod_squareoff", "exit_cost": 30.0,
        "legs": [
            {"tradingsymbol": "NIFTY_CE_24000", "order_id": "ord-1", "error": None},
            {"tradingsymbol": "NIFTY_PE_24000", "order_id": "ord-2", "error": None},
        ],
        "attempted_at": "2026-07-07 15:15:00",  # 60s ago, past the 45s grace period
    })
    straddle_strategy._attempt_close(kite=kite, position=position, reason="eod_squareoff", exit_cost=30.0)

    assert kite.cancelled == ["ord-2"]  # only the still-pending leg's stale order is cancelled
    assert len(submitted) == 1  # only the still-pending leg is resubmitted
    assert submitted[0]["tradingsymbol"] == "NIFTY_PE_24000"
    assert finalized == []
    assert updates[0]["close_attempt_count"] == 2
    new_legs = updates[0]["pending_close"]["legs"]
    assert {leg["tradingsymbol"]: leg["order_id"] for leg in new_legs} == {
        "NIFTY_CE_24000": "ord-1", "NIFTY_PE_24000": "ord-2-retry",
    }


def test_attempt_close_finalizes_when_retry_immediately_completes_every_leg(monkeypatch):
    # Both legs get freshly submitted on this retry (neither was previously filled) - since a
    # fresh submission is never assumed filled on the same tick, this must still land in
    # pending_close, not finalize immediately.
    kite = _FakeKite(order_history={"ord-1": [{"status": "OPEN"}], "ord-2": [{"status": "OPEN"}]})
    monkeypatch.setattr(straddle_strategy.order_service, "preview", lambda order: {"confirmation_token": "t"})
    monkeypatch.setattr(straddle_strategy.order_service, "place", lambda token, confirm: {"order_id": "new", "status": "placed"})
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: None)
    updates = []
    monkeypatch.setattr(straddle_strategy.state_store, "update_straddle_position", lambda u: updates.append(u))
    finalized = []
    monkeypatch.setattr(straddle_strategy, "_finalize_close", lambda kite, pos, pending: finalized.append(pending))
    import datetime
    monkeypatch.setattr(straddle_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 7, 15, 16, 0))

    position = _straddle_position(close_attempt_count=1, pending_close={
        "reason": "eod_squareoff", "exit_cost": 30.0,
        "legs": [
            {"tradingsymbol": "NIFTY_CE_24000", "order_id": "ord-1", "error": None},
            {"tradingsymbol": "NIFTY_PE_24000", "order_id": "ord-2", "error": None},
        ],
        "attempted_at": "2026-07-07 15:15:00",
    })
    straddle_strategy._attempt_close(kite=kite, position=position, reason="eod_squareoff", exit_cost=30.0)

    assert finalized == []
    assert updates[0]["close_attempt_count"] == 2


def test_attempt_close_flags_manual_intervention_after_max_attempts(monkeypatch):
    kite = _FakeKite(order_history={"ord-1": [{"status": "OPEN"}], "ord-2": [{"status": "OPEN"}]})
    submitted = []
    monkeypatch.setattr(straddle_strategy.order_service, "preview", lambda order: submitted.append(order) or {"confirmation_token": "t"})
    monkeypatch.setattr(straddle_strategy.order_service, "place", lambda token, confirm: {"order_id": "new", "status": "placed"})
    logged = []
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: logged.append(e))
    updates = []
    monkeypatch.setattr(straddle_strategy.state_store, "update_straddle_position", lambda u: updates.append(u))
    import datetime
    monkeypatch.setattr(straddle_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 7, 15, 16, 0))

    position = _straddle_position(
        close_attempt_count=straddle_strategy.STRADDLE_MAX_CLOSE_ATTEMPTS,
        pending_close={
            "reason": "eod_squareoff", "exit_cost": 30.0,
            "legs": [
                {"tradingsymbol": "NIFTY_CE_24000", "order_id": "ord-1", "error": None},
                {"tradingsymbol": "NIFTY_PE_24000", "order_id": "ord-2", "error": None},
            ],
            "attempted_at": "2026-07-07 15:15:00",
        },
    )
    straddle_strategy._attempt_close(kite=kite, position=position, reason="eod_squareoff", exit_cost=30.0)

    assert submitted == []  # must stop touching the position entirely, not keep retrying forever
    assert kite.cancelled == []
    assert updates == [{"needs_manual_intervention": True}]
    assert logged[-1]["event"] == "close_failed_manual_intervention_required"


# --- _max_short_leg_delta / _check_delta_adjustment / _eod_close_due ---

_CONDOR_POSITION = {
    "structure": "iron_condor", "expiry": "2026-07-10", "entry_credit": 30.0,
    "short_ce_strike": 24600, "short_pe_strike": 23500,
    "long_ce_strike": 24700, "long_pe_strike": 23400,
    "legs": [
        # Real Kite tradingsymbols are strike-then-type-suffixed (e.g.
        # "NIFTY2681124900CE") - _leg_option_type checks that real suffix,
        # so these need to match, unlike the file's other fixtures
        # (CONDOR_OPTION_META etc) which use an abbreviated prefix-style
        # name that's only ever looked up by dict key, never suffix-parsed.
        {"tradingsymbol": "NIFTY24600CE", "transaction_type": "SELL", "quantity": 75, "entry_price": 40.0},
        {"tradingsymbol": "NIFTY23500PE", "transaction_type": "SELL", "quantity": 75, "entry_price": 45.0},
        {"tradingsymbol": "NIFTY24700CE", "transaction_type": "BUY", "quantity": 75, "entry_price": 25.0},
        {"tradingsymbol": "NIFTY23400PE", "transaction_type": "BUY", "quantity": 75, "entry_price": 30.0},
    ],
}


def test_max_short_leg_delta_returns_larger_magnitude_of_the_two_short_legs(monkeypatch):
    _mock_market_data(monkeypatch, spot=24650.0, condor_option_quotes={
        "NFO:NIFTY24600CE": {"last_price": 70.0}, "NFO:NIFTY23500PE": {"last_price": 10.0},
    })
    monkeypatch.setattr(straddle_strategy.options_selector, "_years_to_expiry", lambda expiry_str, **kwargs: 7 / 365)

    # Mock the delta computation itself (real Black-Scholes numerics from
    # made-up prices are too brittle to assert an exact magnitude against -
    # same posture test_vwap_credit_strategy.py's own current_short_leg_delta
    # tests already take) - CE (ITM, spot past its strike) should dominate
    # PE (far OTM) regardless of the exact numbers.
    monkeypatch.setattr(
        straddle_strategy.options_pricing, "implied_volatility",
        lambda price, spot, strike, T, r, option_type: 0.15,
    )
    monkeypatch.setattr(
        straddle_strategy.options_pricing, "bs_delta",
        lambda spot, strike, T, r, sigma, option_type: 0.62 if option_type == "CE" else -0.08,
    )

    delta = straddle_strategy._max_short_leg_delta(_CONDOR_POSITION)
    assert delta == 0.62


def test_max_short_leg_delta_none_when_a_short_legs_quote_is_missing(monkeypatch):
    _mock_market_data(monkeypatch, spot=24650.0, condor_option_quotes={"NFO:NIFTY24600CE": {"last_price": 70.0}})
    assert straddle_strategy._max_short_leg_delta(_CONDOR_POSITION) is None


def test_max_short_leg_delta_none_without_index_quote(monkeypatch):
    monkeypatch.setattr(straddle_strategy.market_data, "get_cache", lambda: {"equity_quotes": {}})
    assert straddle_strategy._max_short_leg_delta(_CONDOR_POSITION) is None


def test_check_delta_adjustment_starts_close_when_delta_past_threshold(monkeypatch):
    monkeypatch.setattr(straddle_strategy, "_max_short_leg_delta", lambda pos: 0.5)
    closed = []
    monkeypatch.setattr(straddle_strategy, "_attempt_close", lambda kite, pos, reason, exit_cost: closed.append((reason, exit_cost)))

    result = straddle_strategy._check_delta_adjustment(kite=object(), position=_CONDOR_POSITION, cost=50.0)

    assert result is True
    assert closed == [("delta_adjustment", 50.0)]


def test_check_delta_adjustment_false_when_delta_under_threshold(monkeypatch):
    monkeypatch.setattr(straddle_strategy, "_max_short_leg_delta", lambda pos: 0.3)
    closed = []
    monkeypatch.setattr(straddle_strategy, "_attempt_close", lambda kite, pos, reason, exit_cost: closed.append(reason))

    result = straddle_strategy._check_delta_adjustment(kite=object(), position=_CONDOR_POSITION, cost=50.0)

    assert result is False
    assert closed == []


def test_check_delta_adjustment_false_when_already_used(monkeypatch):
    monkeypatch.setattr(straddle_strategy, "_max_short_leg_delta", lambda pos: 0.5)
    closed = []
    monkeypatch.setattr(straddle_strategy, "_attempt_close", lambda kite, pos, reason, exit_cost: closed.append(reason))

    position = {**_CONDOR_POSITION, "adjustments_made": 1}
    result = straddle_strategy._check_delta_adjustment(kite=object(), position=position, cost=50.0)

    assert result is False
    assert closed == []


def test_check_delta_adjustment_false_when_delta_unresolvable(monkeypatch):
    monkeypatch.setattr(straddle_strategy, "_max_short_leg_delta", lambda pos: None)
    closed = []
    monkeypatch.setattr(straddle_strategy, "_attempt_close", lambda kite, pos, reason, exit_cost: closed.append(reason))

    result = straddle_strategy._check_delta_adjustment(kite=object(), position=_CONDOR_POSITION, cost=50.0)

    assert result is False
    assert closed == []


def test_eod_close_due_false_before_eod_time(monkeypatch):
    monkeypatch.setattr(straddle_strategy.ist_time, "is_past_ist_time", lambda t: False)
    assert straddle_strategy._eod_close_due({"structure": "iron_condor", "expiry": "2026-07-10"}) is False


def test_eod_close_due_iron_condor_only_on_own_expiry_day(monkeypatch):
    monkeypatch.setattr(straddle_strategy.ist_time, "is_past_ist_time", lambda t: True)
    monkeypatch.setattr(straddle_strategy.ist_time, "now_ist", lambda: __import__("datetime").datetime(2026, 7, 10, 15, 20))
    assert straddle_strategy._eod_close_due({"structure": "iron_condor", "expiry": "2026-07-10"}) is True
    assert straddle_strategy._eod_close_due({"structure": "iron_condor", "expiry": "2026-07-17"}) is False


def test_eod_close_due_straddle_every_day_unchanged(monkeypatch):
    monkeypatch.setattr(straddle_strategy.ist_time, "is_past_ist_time", lambda t: True)
    monkeypatch.setattr(straddle_strategy.ist_time, "now_ist", lambda: __import__("datetime").datetime(2026, 7, 10, 15, 20))
    assert straddle_strategy._eod_close_due({"structure": "straddle", "expiry": "2026-07-17"}) is True


# --- _manage_straddle ---

def test_manage_straddle_hard_stops_when_cost_reaches_stoploss_multiple(monkeypatch):
    position = {"legs": [], "entry_credit": 100.0, "structure": "straddle"}
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: position)
    monkeypatch.setattr(straddle_strategy, "current_straddle_cost", lambda pos: 200.0)  # 2.0x credit
    closed = []
    monkeypatch.setattr(straddle_strategy, "_attempt_close", lambda kite, pos, reason, exit_cost: closed.append(reason))

    straddle_strategy._manage_straddle(kite=object())
    assert closed == ["stop_loss"]


def test_manage_straddle_rolls_via_attempt_close(monkeypatch):
    # Net-cost roll still applies to the (unchanged) 2-leg Straddle path.
    position = {"legs": [], "entry_credit": 100.0, "structure": "straddle"}
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: position)
    monkeypatch.setattr(straddle_strategy, "current_straddle_cost", lambda pos: 125.0)  # past 1.2x roll
    closed = []
    monkeypatch.setattr(straddle_strategy, "_attempt_close", lambda kite, pos, reason, exit_cost: closed.append(reason))

    straddle_strategy._manage_straddle(kite=object())
    assert closed == ["roll"]


def test_manage_straddle_does_not_net_cost_roll_iron_condor(monkeypatch):
    # Net-cost roll is retired for Iron Condor - the delta-triggered
    # self-heal replaces it. Past the old 1.2x roll threshold but nothing
    # else due, so nothing should fire.
    position = {"legs": [], "entry_credit": 100.0, "structure": "iron_condor"}
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: position)
    monkeypatch.setattr(straddle_strategy, "current_straddle_cost", lambda pos: 125.0)
    monkeypatch.setattr(straddle_strategy, "_max_short_leg_delta", lambda pos: 0.2)  # not tested
    monkeypatch.setattr(straddle_strategy.ist_time, "is_past_ist_time", lambda t: False)
    closed = []
    monkeypatch.setattr(straddle_strategy, "_attempt_close", lambda kite, pos, reason, exit_cost: closed.append(reason))

    straddle_strategy._manage_straddle(kite=object())
    assert closed == []


def test_manage_straddle_delta_adjustment_triggers_on_tested_leg(monkeypatch):
    position = {"legs": [], "entry_credit": 100.0, "structure": "iron_condor"}
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: position)
    monkeypatch.setattr(straddle_strategy, "current_straddle_cost", lambda pos: 105.0)  # not near stop_loss
    monkeypatch.setattr(straddle_strategy, "_max_short_leg_delta", lambda pos: 0.5)  # past IRON_CONDOR_ADJUST_DELTA=0.45
    closed = []
    monkeypatch.setattr(straddle_strategy, "_attempt_close", lambda kite, pos, reason, exit_cost: closed.append(reason))

    straddle_strategy._manage_straddle(kite=object())
    assert closed == ["delta_adjustment"]


def test_manage_straddle_no_delta_adjustment_when_already_used(monkeypatch):
    position = {"legs": [], "entry_credit": 100.0, "structure": "iron_condor", "adjustments_made": 1}
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: position)
    monkeypatch.setattr(straddle_strategy, "current_straddle_cost", lambda pos: 105.0)
    monkeypatch.setattr(straddle_strategy, "_max_short_leg_delta", lambda pos: 0.5)
    monkeypatch.setattr(straddle_strategy.ist_time, "is_past_ist_time", lambda t: False)
    closed = []
    monkeypatch.setattr(straddle_strategy, "_attempt_close", lambda kite, pos, reason, exit_cost: closed.append(reason))

    straddle_strategy._manage_straddle(kite=object())
    assert closed == []  # already used its one adjustment - no second one, and nothing else due


def test_manage_straddle_stop_loss_takes_priority_over_delta_adjustment(monkeypatch):
    position = {"legs": [], "entry_credit": 100.0, "structure": "iron_condor"}
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: position)
    monkeypatch.setattr(straddle_strategy, "current_straddle_cost", lambda pos: 200.0)  # 2.0x - real stop_loss
    monkeypatch.setattr(straddle_strategy, "_max_short_leg_delta", lambda pos: 0.5)  # also past adjust delta
    closed = []
    monkeypatch.setattr(straddle_strategy, "_attempt_close", lambda kite, pos, reason, exit_cost: closed.append(reason))

    straddle_strategy._manage_straddle(kite=object())
    assert closed == ["stop_loss"]


def test_manage_straddle_squares_off_at_eod(monkeypatch):
    position = {"legs": [], "entry_credit": 100.0, "structure": "straddle"}
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: position)
    monkeypatch.setattr(straddle_strategy, "current_straddle_cost", lambda pos: 105.0)  # under roll threshold
    monkeypatch.setattr(straddle_strategy.ist_time, "is_past_ist_time", lambda t: True)
    closed = []
    monkeypatch.setattr(straddle_strategy, "_attempt_close", lambda kite, pos, reason, exit_cost: closed.append(reason))

    straddle_strategy._manage_straddle(kite=object())
    assert closed == ["eod_squareoff"]


def test_manage_straddle_does_nothing_without_position(monkeypatch):
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: None)
    closed = []
    monkeypatch.setattr(straddle_strategy, "_attempt_close", lambda kite, pos, reason, exit_cost: closed.append(reason))
    straddle_strategy._manage_straddle(kite=object())
    assert closed == []


def test_manage_straddle_does_nothing_without_cost_data(monkeypatch):
    position = {"legs": [], "entry_credit": 100.0, "structure": "straddle"}
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: position)
    monkeypatch.setattr(straddle_strategy, "current_straddle_cost", lambda pos: None)
    closed = []
    monkeypatch.setattr(straddle_strategy, "_attempt_close", lambda kite, pos, reason, exit_cost: closed.append(reason))
    straddle_strategy._manage_straddle(kite=object())
    assert closed == []


def test_manage_straddle_skips_entirely_when_needs_manual_intervention(monkeypatch):
    position = {"legs": [], "entry_credit": 100.0, "structure": "straddle", "needs_manual_intervention": True}
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: position)
    cost_calls = []
    monkeypatch.setattr(straddle_strategy, "current_straddle_cost", lambda pos: cost_calls.append(pos) or 200.0)
    closed = []
    monkeypatch.setattr(straddle_strategy, "_attempt_close", lambda kite, pos, reason, exit_cost: closed.append(reason))

    straddle_strategy._manage_straddle(kite=object())
    assert closed == []
    assert cost_calls == []  # must not even evaluate stop-loss/roll thresholds


def test_manage_straddle_resumes_pending_close_instead_of_reevaluating_thresholds(monkeypatch):
    pending_close = {"reason": "stop_loss", "exit_cost": 200.0, "legs": [], "attempted_at": "2026-07-07 15:15:00"}
    position = {
        "legs": [], "entry_credit": 100.0, "structure": "straddle",
        "pending_close": pending_close, "close_attempt_count": 1,
    }
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: position)
    cost_calls = []
    monkeypatch.setattr(straddle_strategy, "current_straddle_cost", lambda pos: cost_calls.append(pos) or 50.0)
    attempts = []
    monkeypatch.setattr(straddle_strategy, "_attempt_close", lambda kite, pos, reason, exit_cost: attempts.append((reason, exit_cost)))

    straddle_strategy._manage_straddle(kite=object())
    assert attempts == [("stop_loss", 200.0)]
    assert cost_calls == []  # a close already in flight must not be re-evaluated against fresh cost


# --- _check_for_entry ---

def test_check_for_entry_skips_when_regime_data_unavailable(monkeypatch):
    monkeypatch.setattr(
        straddle_strategy.state_store, "get_straddle_day_state",
        lambda: {"date": "2026-07-10", "entered_today": False, "rolls_today": 0},
    )
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: None)
    monkeypatch.setattr(straddle_strategy.ist_time, "is_past_ist_time", lambda hhmm: hhmm != straddle_strategy.STRADDLE_EOD_SQUAREOFF_TIME)
    monkeypatch.setattr(straddle_strategy.market_regime, "classify_regime", lambda k, **kwargs: {"decision": None, "reason": "no_adx_data"})
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: None)
    saved_states = []
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_day_state", lambda s: saved_states.append(s))
    entered = []
    monkeypatch.setattr(straddle_strategy, "_enter_structure", lambda kite, structure: entered.append(structure))

    straddle_strategy._check_for_entry(kite=object())

    assert entered == []
    assert saved_states == []  # not marked entered - retry on a later tick


def test_check_for_entry_skips_when_entries_auto_paused(monkeypatch):
    monkeypatch.setattr(
        straddle_strategy.state_store, "get_straddle_day_state",
        lambda: {"date": "2026-07-10", "entered_today": False, "rolls_today": 0},
    )
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: None)
    monkeypatch.setattr(straddle_strategy.ist_time, "is_past_ist_time", lambda hhmm: hhmm != straddle_strategy.STRADDLE_EOD_SQUAREOFF_TIME)
    monkeypatch.setattr(straddle_strategy.risk_control, "entries_paused", lambda: True)
    logged = []
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: logged.append(e))
    saved_states = []
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_day_state", lambda s: saved_states.append(dict(s)))
    entered = []
    monkeypatch.setattr(straddle_strategy, "_enter_structure", lambda kite, structure: entered.append(structure))

    straddle_strategy._check_for_entry(kite=object())

    assert entered == []
    assert saved_states == []  # not marked entered - retry on a later tick once the pause lifts
    assert logged[-1]["event"] == "entry_skipped"
    assert logged[-1]["reason"] == "auto_paused_consecutive_losses"


def test_check_for_entry_marks_day_done_and_skips_on_trending_regime(monkeypatch):
    monkeypatch.setattr(
        straddle_strategy.state_store, "get_straddle_day_state",
        lambda: {"date": "2026-07-10", "entered_today": False, "rolls_today": 0},
    )
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: None)
    monkeypatch.setattr(straddle_strategy.ist_time, "is_past_ist_time", lambda hhmm: hhmm != straddle_strategy.STRADDLE_EOD_SQUAREOFF_TIME)
    monkeypatch.setattr(
        straddle_strategy.market_regime, "classify_regime",
        lambda k, **kwargs: {"decision": "skip", "reason": "trending", "adx": 30.0, "vix": None, "iv_rank": None},
    )
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: None)
    saved_states = []
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_day_state", lambda s: saved_states.append(dict(s)))
    entered = []
    monkeypatch.setattr(straddle_strategy, "_enter_structure", lambda kite, structure: entered.append(structure))

    straddle_strategy._check_for_entry(kite=object())

    assert entered == []
    assert saved_states[-1]["entered_today"] is True


def test_check_for_entry_enters_straddle_when_regime_says_so(monkeypatch):
    monkeypatch.setattr(
        straddle_strategy.state_store, "get_straddle_day_state",
        lambda: {"date": "2026-07-10", "entered_today": False, "rolls_today": 0},
    )
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: None)
    monkeypatch.setattr(straddle_strategy.ist_time, "is_past_ist_time", lambda hhmm: hhmm != straddle_strategy.STRADDLE_EOD_SQUAREOFF_TIME)
    monkeypatch.setattr(
        straddle_strategy.market_regime, "classify_regime",
        lambda k, **kwargs: {"decision": "straddle", "reason": "range_bound_decent_premium", "adx": 15.0, "vix": 14.0, "iv_rank": 55.0},
    )
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: None)
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_day_state", lambda s: None)
    entered = []
    monkeypatch.setattr(straddle_strategy, "_enter_structure", lambda kite, structure: entered.append(structure))

    straddle_strategy._check_for_entry(kite=object())
    assert entered == ["straddle"]


def test_check_for_entry_enters_iron_condor_when_regime_says_so(monkeypatch):
    monkeypatch.setattr(
        straddle_strategy.state_store, "get_straddle_day_state",
        lambda: {"date": "2026-07-10", "entered_today": False, "rolls_today": 0},
    )
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: None)
    monkeypatch.setattr(straddle_strategy.ist_time, "is_past_ist_time", lambda hhmm: hhmm != straddle_strategy.STRADDLE_EOD_SQUAREOFF_TIME)
    monkeypatch.setattr(
        straddle_strategy.market_regime, "classify_regime",
        lambda k, **kwargs: {"decision": "iron_condor", "reason": "range_bound_thin_premium", "adx": 15.0, "vix": 11.0, "iv_rank": 20.0},
    )
    monkeypatch.setattr(straddle_strategy.state_store, "log_straddle_event", lambda e: None)
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_day_state", lambda s: None)
    entered = []
    monkeypatch.setattr(straddle_strategy, "_enter_structure", lambda kite, structure: entered.append(structure))

    straddle_strategy._check_for_entry(kite=object())
    assert entered == ["iron_condor"]


def test_check_for_entry_skips_if_already_entered_today(monkeypatch):
    monkeypatch.setattr(
        straddle_strategy.state_store, "get_straddle_day_state",
        lambda: {"date": "2026-07-10", "entered_today": True, "rolls_today": 0},
    )
    entered = []
    monkeypatch.setattr(straddle_strategy, "_enter_structure", lambda kite, structure: entered.append(structure))

    straddle_strategy._check_for_entry(kite=object())
    assert entered == []


def test_check_for_entry_skips_if_position_already_open(monkeypatch):
    monkeypatch.setattr(
        straddle_strategy.state_store, "get_straddle_day_state",
        lambda: {"date": "2026-07-10", "entered_today": False, "rolls_today": 0},
    )
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: {"strike": 24000})
    entered = []
    monkeypatch.setattr(straddle_strategy, "_enter_structure", lambda kite, structure: entered.append(structure))

    straddle_strategy._check_for_entry(kite=object())
    assert entered == []


def test_check_for_entry_skips_before_market_open(monkeypatch):
    # A tick before 09:15 (e.g. right after a Cloud Run/VM cold start at
    # 3am) must not attempt a real entry, and must NOT consume entered_today
    # - the first tick once the market actually opens should still get
    # today's one entry decision.
    monkeypatch.setattr(
        straddle_strategy.state_store, "get_straddle_day_state",
        lambda: {"date": "2026-07-10", "entered_today": False, "rolls_today": 0},
    )
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: None)
    monkeypatch.setattr(straddle_strategy.ist_time, "is_past_ist_time", lambda hhmm: False)  # before 09:15 too
    entered = []
    monkeypatch.setattr(straddle_strategy, "_enter_structure", lambda kite, structure: entered.append(structure))
    saved_states = []
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_day_state", lambda s: saved_states.append(s))

    straddle_strategy._check_for_entry(kite=object())
    assert entered == []
    assert saved_states == []


def test_check_for_entry_skips_after_eod_squareoff_time(monkeypatch):
    # A tick after the EOD squareoff time (e.g. late evening, well after
    # market close) must not attempt a real entry either - this is exactly
    # the scenario that produced a real "could not be converted to an AMO"
    # rejection from Kite before this gate existed.
    monkeypatch.setattr(
        straddle_strategy.state_store, "get_straddle_day_state",
        lambda: {"date": "2026-07-10", "entered_today": False, "rolls_today": 0},
    )
    monkeypatch.setattr(straddle_strategy.state_store, "get_straddle_position", lambda: None)
    monkeypatch.setattr(straddle_strategy.ist_time, "is_past_ist_time", lambda hhmm: True)  # past EOD too
    entered = []
    monkeypatch.setattr(straddle_strategy, "_enter_structure", lambda kite, structure: entered.append(structure))
    saved_states = []
    monkeypatch.setattr(straddle_strategy.state_store, "set_straddle_day_state", lambda s: saved_states.append(s))

    straddle_strategy._check_for_entry(kite=object())
    assert entered == []
    assert saved_states == []
