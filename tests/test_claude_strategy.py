import datetime

import anthropic

from app.services import claude_strategy


# --- shared fakes (mirrors test_market_regime_ai.py's own Anthropic mocking pattern) ---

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


def _leg(tradingsymbol, transaction_type, quantity, entry_price, strike=24500, option_type="CE", expiry="2026-08-11"):
    return {
        "tradingsymbol": tradingsymbol, "transaction_type": transaction_type, "quantity": quantity,
        "entry_price": entry_price, "strike": strike, "option_type": option_type, "expiry": expiry,
    }


_DIRECTIONAL_LEGS = [_leg("NIFTY24500CE", "BUY", 75, 100.0)]
_DIRECTIONAL_POSITION = {
    "structure": "directional_option", "direction": "LONG", "legs": _DIRECTIONAL_LEGS,
    "entry_value_inr": claude_strategy._entry_value_inr(_DIRECTIONAL_LEGS),
    "last_consulted_at": "2026-08-01T10:00:00+05:30", "decision_log": [], "adjustments_made": 0,
}

_CREDIT_LEGS = [
    _leg("NIFTY24400PE", "SELL", 75, 40.0, strike=24400, option_type="PE"),
    _leg("NIFTY24300PE", "BUY", 75, 10.0, strike=24300, option_type="PE"),
]
_CREDIT_POSITION = {
    "structure": "credit_spread", "direction": "LONG", "legs": _CREDIT_LEGS,
    "entry_value_inr": claude_strategy._entry_value_inr(_CREDIT_LEGS),
    "last_consulted_at": "2026-08-01T10:00:00+05:30", "decision_log": [], "adjustments_made": 0,
}

_BUTTERFLY_LEGS = [
    _leg("NIFTY24400CE", "BUY", 75, 20.0, strike=24400),
    _leg("NIFTY24500CE", "SELL", 150, 12.0, strike=24500),
    _leg("NIFTY24600CE", "BUY", 75, 6.0, strike=24600),
]


# --- _entry_value_inr / _current_net_value_inr (the unified formula) ---

def test_entry_value_inr_single_buy_leg_is_negative_debit():
    assert claude_strategy._entry_value_inr(_DIRECTIONAL_LEGS) == -7500.0  # -100 * 75


def test_entry_value_inr_credit_spread_is_positive_credit():
    assert claude_strategy._entry_value_inr(_CREDIT_LEGS) == 2250.0  # (40-10) * 75


def test_entry_value_inr_ratio_leg_quantities_applied_per_leg():
    # butterfly: buy 75 @20, sell 150 @12, buy 75 @6 -> -75*20 + 150*12 - 75*6 = -1500+1800-450 = -150
    assert claude_strategy._entry_value_inr(_BUTTERFLY_LEGS) == -150.0


def test_current_net_value_inr_reads_from_cache(monkeypatch):
    monkeypatch.setattr(
        claude_strategy.market_data, "get_cache",
        lambda: {"option_quotes": {"NFO:NIFTY24500CE": {"last_price": 130.0}}},
    )
    assert claude_strategy._current_net_value_inr(_DIRECTIONAL_LEGS) == -9750.0  # -130*75


def test_current_net_value_inr_none_when_quote_missing_and_no_kite(monkeypatch):
    monkeypatch.setattr(claude_strategy.market_data, "get_cache", lambda: {"option_quotes": {}})
    assert claude_strategy._current_net_value_inr(_DIRECTIONAL_LEGS, kite=None) is None


def test_current_net_value_inr_falls_back_to_live_quote_with_kite(monkeypatch):
    monkeypatch.setattr(claude_strategy.market_data, "get_cache", lambda: {"option_quotes": {}})

    class FakeKite:
        def quote(self, keys):
            return {"NFO:NIFTY24500CE": {"last_price": 90.0}}

    assert claude_strategy._current_net_value_inr(_DIRECTIONAL_LEGS, kite=FakeKite()) == -6750.0  # -90*75


# --- _check_hard_stop (unified, sign-of-entry-value driven) ---

def test_check_hard_stop_debit_triggers_past_pct(monkeypatch):
    # entry_value_inr = -7500 (debit 7500). MAX_STOPLOSS_PCT=0.30 default ->
    # stop once pnl_inr <= 0.30 * -7500 = -2250, i.e. current value <= -7500-(-2250)... verify via price.
    monkeypatch.setattr(
        claude_strategy.market_data, "get_cache",
        lambda: {"option_quotes": {"NFO:NIFTY24500CE": {"last_price": 65.0}}},  # down 35% from 100
    )
    breached, current_value = claude_strategy._check_hard_stop(_DIRECTIONAL_POSITION)
    assert breached is True
    assert current_value == -4875.0  # -65*75


def test_check_hard_stop_debit_not_triggered(monkeypatch):
    monkeypatch.setattr(
        claude_strategy.market_data, "get_cache",
        lambda: {"option_quotes": {"NFO:NIFTY24500CE": {"last_price": 90.0}}},  # only down 10%
    )
    breached, _ = claude_strategy._check_hard_stop(_DIRECTIONAL_POSITION)
    assert breached is False


def test_check_hard_stop_credit_triggers_past_multiple(monkeypatch):
    # entry_value_inr = 2250 (credit). CREDIT_STOPLOSS_MULTIPLE=2.0 -> stop
    # once loss reaches 100% of the credit (pnl_inr <= -2250).
    monkeypatch.setattr(
        claude_strategy.market_data, "get_cache",
        lambda: {"option_quotes": {
            "NFO:NIFTY24400PE": {"last_price": 70.0}, "NFO:NIFTY24300PE": {"last_price": 5.0},
        }},  # current value = (70-5)*75 = 4875; pnl = 2250-4875 = -2625 <= -2250
    )
    breached, current_value = claude_strategy._check_hard_stop(_CREDIT_POSITION)
    assert breached is True
    assert current_value == 4875.0


def test_check_hard_stop_credit_not_triggered(monkeypatch):
    monkeypatch.setattr(
        claude_strategy.market_data, "get_cache",
        lambda: {"option_quotes": {
            "NFO:NIFTY24400PE": {"last_price": 45.0}, "NFO:NIFTY24300PE": {"last_price": 10.0},
        }},  # current value = 35*75 = 2625; pnl = 2250-2625 = -375, well within bounds
    )
    breached, _ = claude_strategy._check_hard_stop(_CREDIT_POSITION)
    assert breached is False


def test_check_hard_stop_false_when_quote_missing(monkeypatch):
    monkeypatch.setattr(claude_strategy.market_data, "get_cache", lambda: {"option_quotes": {}})
    breached, current_value = claude_strategy._check_hard_stop(_DIRECTIONAL_POSITION)
    assert breached is False
    assert current_value is None


# --- _finalize_close (unified) ---

def test_finalize_close_computes_pnl_and_clears(monkeypatch):
    logged = []
    cleared = []
    monkeypatch.setattr(claude_strategy.state_store, "log_claude_strategy_event", lambda e: logged.append(e))
    monkeypatch.setattr(claude_strategy.state_store, "set_claude_strategy_position", lambda p: cleared.append(p))

    claude_strategy._finalize_close(_CREDIT_POSITION, 1500.0, "hard_stop")

    assert cleared == [None]
    assert logged[-1]["pnl_inr"] == 750.0  # 2250 entry credit - 1500 exit value


# --- _classify_entry / _classify_management (Claude call plumbing, unchanged shape) ---

def test_classify_entry_parses_valid_response(monkeypatch):
    response = _FakeResponse('{"action": "enter", "direction": "LONG", "structure": "iron_condor", "confidence": 70, "reasoning": "1. Range-bound."}')
    monkeypatch.setattr(anthropic, "Anthropic", lambda api_key=None: _FakeAnthropicClient(_FakeMessages(response)))
    inputs = {"spot": 24000, "index_spot": 24000, "day_low": 23900, "day_high": 24100, "vwap": 23990, "sma20": 23980, "recent_volume": 1000, "volume_average": 900, "pcr": 1.0, "call_oi": 1, "put_oi": 1, "call_oi_change": 0, "put_oi_change": 0, "resistance_strike": 24100, "support_strike": 23900, "max_pain": 24000, "atm_greeks": None}
    result = claude_strategy._classify_entry(inputs)
    assert result["structure"] == "iron_condor"


def test_classify_entry_none_on_refusal(monkeypatch):
    response = _FakeResponse("", stop_reason="refusal")
    monkeypatch.setattr(anthropic, "Anthropic", lambda api_key=None: _FakeAnthropicClient(_FakeMessages(response)))
    inputs = {"spot": 24000, "index_spot": 24000, "day_low": 23900, "day_high": 24100, "vwap": 23990, "sma20": 23980, "recent_volume": 1000, "volume_average": 900, "pcr": 1.0, "call_oi": 1, "put_oi": 1, "call_oi_change": 0, "put_oi_change": 0, "resistance_strike": 24100, "support_strike": 23900, "max_pain": 24000, "atm_greeks": None}
    assert claude_strategy._classify_entry(inputs) is None


def test_classify_entry_none_on_exception(monkeypatch):
    monkeypatch.setattr(anthropic, "Anthropic", lambda api_key=None: _FakeAnthropicClient(_FakeMessages(raise_exc=RuntimeError("boom"))))
    inputs = {"spot": 24000, "index_spot": 24000, "day_low": 23900, "day_high": 24100, "vwap": 23990, "sma20": 23980, "recent_volume": 1000, "volume_average": 900, "pcr": 1.0, "call_oi": 1, "put_oi": 1, "call_oi_change": 0, "put_oi_change": 0, "resistance_strike": 24100, "support_strike": 23900, "max_pain": 24000, "atm_greeks": None}
    assert claude_strategy._classify_entry(inputs) is None


# --- _open_* structure resolution ---

class FakeKiteQuote:
    def __init__(self, quotes):
        self._quotes = quotes

    def quote(self, keys):
        return self._quotes


def _condor_meta():
    return {
        "expiry": "2026-08-11", "keys": ["NFO:CE24600", "NFO:CE24700", "NFO:PE23400", "NFO:PE23300"],
        "by_type": {"CE": ["NFO:CE24600", "NFO:CE24700"], "PE": ["NFO:PE23400", "NFO:PE23300"]},
        "strikes_by_key": {
            "NFO:CE24600": {"strike": 24600, "lot_size": 75, "tradingsymbol": "CE24600", "instrument_token": 1},
            "NFO:CE24700": {"strike": 24700, "lot_size": 75, "tradingsymbol": "CE24700", "instrument_token": 2},
            "NFO:PE23400": {"strike": 23400, "lot_size": 75, "tradingsymbol": "PE23400", "instrument_token": 3},
            "NFO:PE23300": {"strike": 23300, "lot_size": 75, "tradingsymbol": "PE23300", "instrument_token": 4},
        },
    }


def _mock_resolve_chain(monkeypatch, option_meta, prices, spot=24000.0):
    monkeypatch.setattr(claude_strategy.instruments, "nearest_expiry_nifty_options", lambda k, **kw: option_meta)
    monkeypatch.setattr(claude_strategy.market_data, "get_cache", lambda: {"equity_quotes": {claude_strategy.NIFTY_INDEX_KEY: {"last_price": spot}}})


def test_open_directional_option_builds_single_leg(monkeypatch):
    monkeypatch.setattr(
        claude_strategy.options_selector, "select_strike_by_delta",
        lambda kite, direction: {"tradingsymbol": "NIFTY24500CE", "strike": 24500, "lot_size": 75, "instrument_token": 5, "ltp": 120.0, "delta": 0.35, "expiry": "2026-08-11"},
    )
    result = claude_strategy._open_directional_option(kite=object(), direction="LONG")
    assert result["structure"] == "directional_option"
    assert len(result["legs"]) == 1
    assert result["entry_value_inr"] == -9000.0  # -120*75


def test_open_directional_option_none_when_no_strike(monkeypatch):
    monkeypatch.setattr(claude_strategy.options_selector, "select_strike_by_delta", lambda kite, direction: None)
    assert claude_strategy._open_directional_option(kite=object(), direction="LONG") is None


def test_open_credit_spread_two_legs(monkeypatch):
    meta = _condor_meta()
    _mock_resolve_chain(monkeypatch, meta, {})
    kite = FakeKiteQuote({"NFO:PE23400": {"last_price": 40.0}, "NFO:PE23300": {"last_price": 10.0}})
    monkeypatch.setattr(
        claude_strategy.options_selector, "select_credit_spread_strikes",
        lambda direction, prices, strikes_by_key, ce, pe, spot, T: {
            "short": {**meta["strikes_by_key"]["NFO:PE23400"], "ltp": 40.0},
            "long": {**meta["strikes_by_key"]["NFO:PE23300"], "ltp": 10.0},
        },
    )
    result = claude_strategy._open_credit_spread(kite, direction="LONG")
    assert result["structure"] == "credit_spread"
    assert result["entry_value_inr"] == 2250.0


def test_open_iron_condor_four_legs(monkeypatch):
    meta = _condor_meta()
    _mock_resolve_chain(monkeypatch, meta, {})
    kite = FakeKiteQuote({})
    monkeypatch.setattr(
        claude_strategy.options_selector, "select_iron_condor_strikes",
        lambda prices, strikes_by_key, ce, pe, spot, T: {
            "short_ce": {**meta["strikes_by_key"]["NFO:CE24600"], "ltp": 40.0},
            "short_pe": {**meta["strikes_by_key"]["NFO:PE23400"], "ltp": 35.0},
            "long_ce": {**meta["strikes_by_key"]["NFO:CE24700"], "ltp": 15.0},
            "long_pe": {**meta["strikes_by_key"]["NFO:PE23300"], "ltp": 12.0},
        },
    )
    result = claude_strategy._open_iron_condor(kite, direction=None)
    assert result["structure"] == "iron_condor"
    assert len(result["legs"]) == 4
    assert result["direction"] is None


def test_open_straddle_buys_both_legs(monkeypatch):
    meta = _condor_meta()
    prices = {"NFO:CE24600": {"last_price": 50.0}, "NFO:PE23400": {"last_price": 45.0}}
    _mock_resolve_chain(monkeypatch, meta, prices, spot=24600.0)
    kite = FakeKiteQuote({"NFO:CE24600": {"last_price": 50.0}, "NFO:PE23400": {"last_price": 45.0}})
    monkeypatch.setattr(
        claude_strategy.options_selector, "select_atm_strike_pair",
        lambda option_meta, spot: (meta["strikes_by_key"]["NFO:CE24600"], meta["strikes_by_key"]["NFO:PE23400"]),
    )
    result = claude_strategy._open_straddle(kite)
    assert result["structure"] == "straddle"
    assert all(leg["transaction_type"] == "BUY" for leg in result["legs"])
    assert result["entry_value_inr"] < 0  # net debit, since both legs bought


def test_open_strangle_buys_both_otm_legs(monkeypatch):
    meta = _condor_meta()
    _mock_resolve_chain(monkeypatch, meta, {})
    kite = FakeKiteQuote({})
    monkeypatch.setattr(
        claude_strategy.options_selector, "select_strangle_strikes",
        lambda prices, strikes_by_key, ce, pe, spot, T, dmin, dmax, dtarget: {
            "ce": {**meta["strikes_by_key"]["NFO:CE24700"], "ltp": 15.0},
            "pe": {**meta["strikes_by_key"]["NFO:PE23300"], "ltp": 12.0},
        },
    )
    result = claude_strategy._open_strangle(kite)
    assert result["structure"] == "strangle"
    assert all(leg["transaction_type"] == "BUY" for leg in result["legs"])


def test_open_debit_vertical_bull_call(monkeypatch):
    meta = _condor_meta()
    _mock_resolve_chain(monkeypatch, meta, {})
    kite = FakeKiteQuote({})
    monkeypatch.setattr(
        claude_strategy.options_selector, "select_debit_vertical_strikes",
        lambda option_type, prices, strikes_by_key, keys, spot, T: {
            "near": {**meta["strikes_by_key"]["NFO:CE24600"], "ltp": 40.0},
            "far": {**meta["strikes_by_key"]["NFO:CE24700"], "ltp": 15.0},
        },
    )
    result = claude_strategy._open_debit_vertical(kite, "CE", "LONG")
    assert result["structure"] == "bull_call_spread"
    assert result["entry_value_inr"] < 0  # net debit (buy near, sell far, near > far normally)


def test_open_ratio_spread_double_quantity_short_leg(monkeypatch):
    meta = _condor_meta()
    _mock_resolve_chain(monkeypatch, meta, {})
    kite = FakeKiteQuote({})
    monkeypatch.setattr(
        claude_strategy.options_selector, "select_debit_vertical_strikes",
        lambda option_type, prices, strikes_by_key, keys, spot, T: {
            "near": {**meta["strikes_by_key"]["NFO:CE24600"], "ltp": 40.0, "lot_size": 75},
            "far": {**meta["strikes_by_key"]["NFO:CE24700"], "ltp": 15.0, "lot_size": 75},
        },
    )
    result = claude_strategy._open_ratio_spread(kite, "CE", "LONG")
    assert result["structure"] == "ratio_spread"
    near_leg = next(l for l in result["legs"] if l["transaction_type"] == "BUY")
    far_leg = next(l for l in result["legs"] if l["transaction_type"] == "SELL")
    assert far_leg["quantity"] == near_leg["quantity"] * 2


def test_open_butterfly_three_legs_middle_double_quantity(monkeypatch):
    meta = _condor_meta()
    _mock_resolve_chain(monkeypatch, meta, {})
    kite = FakeKiteQuote({})
    monkeypatch.setattr(
        claude_strategy.options_selector, "select_butterfly_strikes",
        lambda option_type, prices, strikes_by_key, keys, spot: {
            "low": {**meta["strikes_by_key"]["NFO:CE24600"], "ltp": 40.0, "lot_size": 75},
            "mid": {**meta["strikes_by_key"]["NFO:CE24700"], "ltp": 20.0, "lot_size": 75},
            "high": {"strike": 24800, "lot_size": 75, "tradingsymbol": "CE24800", "ltp": 8.0},
        },
    )
    result = claude_strategy._open_butterfly(kite)
    assert result["structure"] == "butterfly"
    assert len(result["legs"]) == 3
    mid_leg = next(l for l in result["legs"] if l["transaction_type"] == "SELL")
    assert mid_leg["quantity"] == 150  # 2x base


def test_open_calendar_spread_two_expiries(monkeypatch):
    near_meta = _condor_meta()
    far_meta = {**_condor_meta(), "expiry": "2026-08-18"}

    def fake_nearest(kite, min_days_to_expiry=0):
        return far_meta if min_days_to_expiry >= 7 else near_meta

    monkeypatch.setattr(claude_strategy.instruments, "nearest_expiry_nifty_options", fake_nearest)
    monkeypatch.setattr(claude_strategy.market_data, "get_cache", lambda: {"equity_quotes": {claude_strategy.NIFTY_INDEX_KEY: {"last_price": 24600.0}}})
    quotes = {
        "NFO:CE24600": {"last_price": 40.0}, "NFO:CE24700": {"last_price": 20.0},
        "NFO:PE23400": {"last_price": 30.0}, "NFO:PE23300": {"last_price": 15.0},
    }
    kite = FakeKiteQuote(quotes)
    monkeypatch.setattr(
        claude_strategy.options_selector, "_select_by_delta",
        lambda prices, strikes_by_key, keys, spot, T, option_type, **kw: {**near_meta["strikes_by_key"]["NFO:CE24600"], "ltp": 40.0},
    )
    result = claude_strategy._open_calendar_spread(kite)
    assert result["structure"] == "calendar_spread"
    assert result["legs"][0]["expiry"] == "2026-08-11"
    assert result["legs"][1]["expiry"] == "2026-08-18"
    assert result["legs"][0]["strike"] == result["legs"][1]["strike"]


def test_open_calendar_spread_none_when_only_one_real_expiry(monkeypatch):
    meta = _condor_meta()
    monkeypatch.setattr(claude_strategy.instruments, "nearest_expiry_nifty_options", lambda kite, min_days_to_expiry=0: meta)
    monkeypatch.setattr(claude_strategy.market_data, "get_cache", lambda: {"equity_quotes": {claude_strategy.NIFTY_INDEX_KEY: {"last_price": 24600.0}}})
    kite = FakeKiteQuote({})
    assert claude_strategy._open_calendar_spread(kite) is None


# --- _resolve_and_open dispatch ---

def test_resolve_and_open_dispatches_by_structure(monkeypatch):
    called = []
    monkeypatch.setattr(claude_strategy, "_open_iron_condor", lambda kite, direction: called.append(("iron_condor", direction)) or {"ok": True})
    result = claude_strategy._resolve_and_open(kite=object(), decision={"structure": "iron_condor", "direction": None})
    assert called == [("iron_condor", None)]
    assert result == {"ok": True}


def test_resolve_and_open_unknown_structure_returns_none():
    assert claude_strategy._resolve_and_open(kite=object(), decision={"structure": "not_a_real_structure", "direction": None}) is None


# --- _manage_open_position ---

def test_manage_open_position_hard_stop_closes_immediately(monkeypatch):
    monkeypatch.setattr(claude_strategy, "_check_hard_stop", lambda pos, kite=None: (True, 1500.0))
    closed = []
    monkeypatch.setattr(claude_strategy, "_finalize_close", lambda pos, val, reason, reasoning=None: closed.append(reason))
    called_claude = []
    monkeypatch.setattr(claude_strategy, "_classify_management", lambda *a, **k: called_claude.append(1))

    claude_strategy._manage_open_position(kite=object(), position=_CREDIT_POSITION)

    assert closed == ["hard_stop"]
    assert called_claude == []


def test_manage_open_position_does_not_reconsult_before_interval_elapsed(monkeypatch):
    monkeypatch.setattr(claude_strategy, "_check_hard_stop", lambda pos, kite=None: (False, 2000.0))
    monkeypatch.setattr(claude_strategy.ist_time, "now_ist", lambda: datetime.datetime.fromisoformat("2026-08-01T10:00:00+05:30") + datetime.timedelta(seconds=60))
    called = []
    monkeypatch.setattr(claude_strategy, "_build_market_inputs", lambda kite: called.append(1))

    claude_strategy._manage_open_position(kite=object(), position=_CREDIT_POSITION)

    assert called == []


def test_manage_open_position_reconsults_and_exits(monkeypatch):
    monkeypatch.setattr(claude_strategy, "_check_hard_stop", lambda pos, kite=None: (False, 1800.0))
    monkeypatch.setattr(claude_strategy.ist_time, "now_ist", lambda: datetime.datetime.fromisoformat("2026-08-01T10:00:00+05:30") + datetime.timedelta(seconds=700))
    monkeypatch.setattr(claude_strategy, "_build_market_inputs", lambda kite: {"spot": 24000})
    monkeypatch.setattr(claude_strategy, "_current_net_value_inr", lambda legs, kite=None: 1800.0)
    monkeypatch.setattr(claude_strategy, "_classify_management", lambda inputs, pos, pnl: {"action": "exit", "reasoning": "1. Done."})
    closed = []
    monkeypatch.setattr(claude_strategy, "_finalize_close", lambda pos, val, reason, reasoning=None: closed.append((reason, val)))

    claude_strategy._manage_open_position(kite=object(), position=_CREDIT_POSITION)

    assert closed == [("claude_exit", 1800.0)]


def test_manage_open_position_adjust_calls_adjust_position(monkeypatch):
    monkeypatch.setattr(claude_strategy, "_check_hard_stop", lambda pos, kite=None: (False, 1800.0))
    monkeypatch.setattr(claude_strategy.ist_time, "now_ist", lambda: datetime.datetime.fromisoformat("2026-08-01T10:00:00+05:30") + datetime.timedelta(seconds=700))
    monkeypatch.setattr(claude_strategy, "_build_market_inputs", lambda kite: {"spot": 24000})
    monkeypatch.setattr(claude_strategy, "_current_net_value_inr", lambda legs, kite=None: 1800.0)
    monkeypatch.setattr(claude_strategy, "_classify_management", lambda inputs, pos, pnl: {"action": "adjust", "reasoning": "1. Roll it."})
    adjusted = []
    monkeypatch.setattr(claude_strategy, "_adjust_position", lambda kite, pos, reasoning: adjusted.append(reasoning))

    claude_strategy._manage_open_position(kite=object(), position=_CREDIT_POSITION)

    assert adjusted == ["1. Roll it."]


def test_manage_open_position_hold_updates_last_consulted(monkeypatch):
    monkeypatch.setattr(claude_strategy, "_check_hard_stop", lambda pos, kite=None: (False, 1800.0))
    monkeypatch.setattr(claude_strategy.ist_time, "now_ist", lambda: datetime.datetime.fromisoformat("2026-08-01T10:00:00+05:30") + datetime.timedelta(seconds=700))
    monkeypatch.setattr(claude_strategy, "_build_market_inputs", lambda kite: {"spot": 24000})
    monkeypatch.setattr(claude_strategy, "_current_net_value_inr", lambda legs, kite=None: 1800.0)
    monkeypatch.setattr(claude_strategy, "_classify_management", lambda inputs, pos, pnl: {"action": "hold", "reasoning": "1. Still good."})
    updates = []
    monkeypatch.setattr(claude_strategy.state_store, "update_claude_strategy_position", lambda u: updates.append(u))
    monkeypatch.setattr(claude_strategy.state_store, "log_claude_strategy_event", lambda e: None)

    claude_strategy._manage_open_position(kite=object(), position=_DIRECTIONAL_POSITION)

    assert len(updates) == 1
    assert updates[0]["decision_log"][-1]["action"] == "hold"


# --- _check_for_entry ---

def test_check_for_entry_noop_when_disabled(monkeypatch):
    monkeypatch.setattr(claude_strategy.state_store, "get_claude_strategy_settings", lambda: {"enabled": False, "max_trades_per_day": 3})
    called = []
    monkeypatch.setattr(claude_strategy, "_build_market_inputs", lambda kite: called.append(1))
    claude_strategy._check_for_entry(kite=object())
    assert called == []


def test_check_for_entry_enters_on_neutral_structure_with_null_direction(monkeypatch):
    # Confirms the dispatch no longer requires a truthy direction (v1's own
    # bug - neutral structures like iron_condor/straddle have direction=None).
    monkeypatch.setattr(claude_strategy.state_store, "get_claude_strategy_settings", lambda: {"enabled": True, "max_trades_per_day": 3})
    monkeypatch.setattr(claude_strategy.state_store, "get_claude_strategy_position", lambda: None)
    monkeypatch.setattr(claude_strategy.state_store, "get_claude_strategy_trades_today", lambda: 0)
    monkeypatch.setattr(claude_strategy.state_store, "get_claude_strategy_last_scanned_at", lambda: None)
    monkeypatch.setattr(claude_strategy.state_store, "set_claude_strategy_last_scanned_at", lambda v: None)
    monkeypatch.setattr(claude_strategy, "_build_market_inputs", lambda kite: {"spot": 24000})
    monkeypatch.setattr(
        claude_strategy, "_classify_entry",
        lambda inputs: {"action": "enter", "direction": None, "structure": "iron_condor", "confidence": 65, "reasoning": "x"},
    )
    entered = []
    monkeypatch.setattr(claude_strategy, "_enter_position", lambda kite, decision, inputs: entered.append(decision))

    claude_strategy._check_for_entry(kite=object())

    assert len(entered) == 1
    assert entered[0]["structure"] == "iron_condor"


def test_check_for_entry_logs_scan_hold_when_claude_says_hold(monkeypatch):
    monkeypatch.setattr(claude_strategy.state_store, "get_claude_strategy_settings", lambda: {"enabled": True, "max_trades_per_day": 3})
    monkeypatch.setattr(claude_strategy.state_store, "get_claude_strategy_position", lambda: None)
    monkeypatch.setattr(claude_strategy.state_store, "get_claude_strategy_trades_today", lambda: 0)
    monkeypatch.setattr(claude_strategy.state_store, "get_claude_strategy_last_scanned_at", lambda: None)
    monkeypatch.setattr(claude_strategy.state_store, "set_claude_strategy_last_scanned_at", lambda v: None)
    monkeypatch.setattr(claude_strategy, "_build_market_inputs", lambda kite: {"spot": 24000})
    monkeypatch.setattr(
        claude_strategy, "_classify_entry",
        lambda inputs: {"action": "hold", "direction": None, "structure": None, "confidence": 40, "reasoning": "x"},
    )
    logged = []
    monkeypatch.setattr(claude_strategy.state_store, "log_claude_strategy_event", lambda e: logged.append(e))
    entered = []
    monkeypatch.setattr(claude_strategy, "_enter_position", lambda kite, decision, inputs: entered.append(1))

    claude_strategy._check_for_entry(kite=object())

    assert entered == []
    assert logged[-1]["event"] == "scan_hold"


# --- _tick ---

def test_tick_noop_when_no_api_key(monkeypatch):
    monkeypatch.setattr(claude_strategy, "ANTHROPIC_API_KEY", None)
    called = []
    monkeypatch.setattr(claude_strategy.kite_client, "is_authenticated", lambda: called.append(1))
    claude_strategy._tick()
    assert called == []


def test_tick_manages_open_position_when_present(monkeypatch):
    monkeypatch.setattr(claude_strategy, "ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(claude_strategy.kite_client, "is_authenticated", lambda: True)
    monkeypatch.setattr(claude_strategy.kite_client, "get_kite", lambda: object())
    monkeypatch.setattr(claude_strategy.state_store, "get_claude_strategy_position", lambda: _CREDIT_POSITION)
    managed = []
    monkeypatch.setattr(claude_strategy, "_manage_open_position", lambda kite, pos: managed.append(pos))
    entry_checked = []
    monkeypatch.setattr(claude_strategy, "_check_for_entry", lambda kite: entry_checked.append(1))

    claude_strategy._tick()

    assert managed == [_CREDIT_POSITION]
    assert entry_checked == []


def test_tick_checks_for_entry_when_flat(monkeypatch):
    monkeypatch.setattr(claude_strategy, "ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(claude_strategy.kite_client, "is_authenticated", lambda: True)
    monkeypatch.setattr(claude_strategy.kite_client, "get_kite", lambda: object())
    monkeypatch.setattr(claude_strategy.state_store, "get_claude_strategy_position", lambda: None)
    managed = []
    monkeypatch.setattr(claude_strategy, "_manage_open_position", lambda kite, pos: managed.append(pos))
    entry_checked = []
    monkeypatch.setattr(claude_strategy, "_check_for_entry", lambda kite: entry_checked.append(1))

    claude_strategy._tick()

    assert managed == []
    assert entry_checked == [1]
