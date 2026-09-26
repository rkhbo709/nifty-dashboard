import datetime

from app.services import smc_strategy


def test_fetch_option_candles_today_returns_empty_before_market_open_without_calling_kite(monkeypatch):
    # Before 09:15 IST, market_open_today_ist() is still in the future
    # relative to now_ist() - Kite's historical_data rejects that from>to
    # range outright, and this ran unguarded on every tick all night (see
    # vwap_strategy's own copy of this fix for the full incident detail).
    monkeypatch.setattr(smc_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 7, 1, 0))

    class _FakeKite:
        def __init__(self):
            self.calls = 0

        def historical_data(self, token, from_dt, to_dt, interval):
            self.calls += 1
            return [{"date": "should not be reached"}]

    kite = _FakeKite()
    result = smc_strategy._fetch_option_candles_today(kite, 555, "5m")
    assert result == []
    assert kite.calls == 0


# --- compute_structure_stop_loss ---

def test_compute_structure_stop_loss_converts_underlying_distance_via_delta():
    # Structure level 24350, entry underlying 24400 -> 50 point distance.
    # delta 0.35 -> premium distance = 0.35 * 50 = 17.5, capped at 15.
    stop = smc_strategy.compute_structure_stop_loss(
        entry_premium=120.0, entry_delta=0.35, entry_underlying_price=24400.0,
        structure_level_price=24350.0, max_stoploss_points=15.0,
    )
    assert stop == 105.0  # 120 - 15 (capped)


def test_compute_structure_stop_loss_uses_uncapped_distance_when_smaller():
    # 24400 - 24380 = 20 point distance, delta 0.30 -> premium distance = 6,
    # well under the 15-point cap - uses the real (tighter) distance.
    stop = smc_strategy.compute_structure_stop_loss(
        entry_premium=100.0, entry_delta=0.30, entry_underlying_price=24400.0,
        structure_level_price=24380.0, max_stoploss_points=15.0,
    )
    assert stop == 94.0  # 100 - 6


def test_compute_structure_stop_loss_uses_absolute_delta_for_puts():
    # PE deltas are negative - the distance must still come out positive.
    stop = smc_strategy.compute_structure_stop_loss(
        entry_premium=100.0, entry_delta=-0.35, entry_underlying_price=24400.0,
        structure_level_price=24450.0, max_stoploss_points=15.0,
    )
    assert stop == 85.0  # 100 - min(0.35*50, 15) = 100 - 15 (capped)


# --- _previous_trading_day ---

def test_previous_trading_day_skips_weekend():
    # 2026-07-06 is a Monday - previous trading day should be Friday 07-03.
    monday = datetime.date(2026, 7, 6)
    assert smc_strategy._previous_trading_day(monday) == datetime.date(2026, 7, 3)


def test_previous_trading_day_simple_weekday():
    wednesday = datetime.date(2026, 7, 8)
    assert smc_strategy._previous_trading_day(wednesday) == datetime.date(2026, 7, 7)


# --- get_prior_day_high_low (caching) ---

def test_get_prior_day_high_low_caches_per_calendar_day(monkeypatch):
    smc_strategy._prior_day_cache.update({"date": None, "high": None, "low": None})
    monkeypatch.setattr(smc_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 7, 10, 0))

    calls = []

    def fake_fetch(kite, token, day, interval):
        calls.append(day)
        return [{"high": 24500, "low": 24300}, {"high": 24550, "low": 24350}]

    monkeypatch.setattr(smc_strategy.premium_exit, "fetch_day_candles", fake_fetch)

    future = {"instrument_token": 999}
    high1, low1 = smc_strategy.get_prior_day_high_low(object(), future)
    assert high1 == 24550
    assert low1 == 24300
    assert len(calls) == 1

    # Second call same day - should NOT re-fetch.
    high2, low2 = smc_strategy.get_prior_day_high_low(object(), future)
    assert (high2, low2) == (high1, low1)
    assert len(calls) == 1


# --- fetch_bias_candles ---

class _FakeKiteHistorical:
    def __init__(self, candles):
        self._candles = candles
        self.calls = []

    def historical_data(self, token, from_dt, to_dt, interval):
        self.calls.append({"token": token, "from_dt": from_dt, "to_dt": to_dt, "interval": interval})
        return self._candles


def test_fetch_bias_candles_requests_the_full_lookback_window(monkeypatch):
    smc_strategy._bias_candles_cache.clear()
    now = datetime.datetime(2026, 7, 9, 10, 0)
    monkeypatch.setattr(smc_strategy.ist_time, "now_ist", lambda: now)
    kite = _FakeKiteHistorical([{"date": now}])

    smc_strategy.fetch_bias_candles(kite, {"instrument_token": 111}, "15m", lookback_days=10)

    assert len(kite.calls) == 1
    assert kite.calls[0]["from_dt"] == now - datetime.timedelta(days=10)
    assert kite.calls[0]["to_dt"] == now


def test_fetch_bias_candles_caches_within_ttl(monkeypatch):
    smc_strategy._bias_candles_cache.clear()
    monkeypatch.setattr(smc_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 9, 10, 0))
    kite = _FakeKiteHistorical([{"date": "x"}])

    smc_strategy.fetch_bias_candles(kite, {"instrument_token": 111}, "15m")
    smc_strategy.fetch_bias_candles(kite, {"instrument_token": 111}, "15m")
    assert len(kite.calls) == 1


def test_fetch_bias_candles_does_not_collide_across_instruments_or_timeframes(monkeypatch):
    smc_strategy._bias_candles_cache.clear()
    monkeypatch.setattr(smc_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 9, 10, 0))
    kite = _FakeKiteHistorical([{"date": "x"}])

    smc_strategy.fetch_bias_candles(kite, {"instrument_token": 111}, "15m")
    smc_strategy.fetch_bias_candles(kite, {"instrument_token": 222}, "15m")  # different instrument
    smc_strategy.fetch_bias_candles(kite, {"instrument_token": 111}, "1h")  # different timeframe
    assert len(kite.calls) == 3


def test_fetch_bias_candles_refetches_after_ttl_expires(monkeypatch):
    smc_strategy._bias_candles_cache.clear()
    monkeypatch.setattr(smc_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 9, 10, 0))
    kite = _FakeKiteHistorical([{"date": "x"}])

    smc_strategy.fetch_bias_candles(kite, {"instrument_token": 111}, "15m")
    smc_strategy._bias_candles_cache[(111, "15m")]["fetched_at"] -= smc_strategy.BIAS_CANDLES_CACHE_TTL_SECONDS + 1
    smc_strategy.fetch_bias_candles(kite, {"instrument_token": 111}, "15m")
    assert len(kite.calls) == 2


# --- _nifty_index_instrument ---

def test_nifty_index_instrument_wraps_the_token(monkeypatch):
    monkeypatch.setattr(smc_strategy.instruments, "nifty_index_instrument_token", lambda kite: 256265)
    assert smc_strategy._nifty_index_instrument(object()) == {"instrument_token": 256265}


def test_nifty_index_instrument_none_when_token_unavailable(monkeypatch):
    monkeypatch.setattr(smc_strategy.instruments, "nifty_index_instrument_token", lambda kite: None)
    assert smc_strategy._nifty_index_instrument(object()) is None


# --- _current_option_price ---

def test_current_option_price_reads_plain_option_quotes_cache(monkeypatch):
    position = {"option_tradingsymbol": "NIFTY_CE_24200"}
    monkeypatch.setattr(
        smc_strategy.market_data, "get_cache",
        lambda: {"option_quotes": {"NFO:NIFTY_CE_24200": {"last_price": 88.5}}},
    )
    assert smc_strategy._current_option_price(position) == 88.5


def test_current_option_price_falls_back_to_rolled_forward_quotes(monkeypatch):
    position = {"option_tradingsymbol": "NIFTY_CE_24200_NEXTWEEK"}
    monkeypatch.setattr(
        smc_strategy.market_data, "get_cache",
        lambda: {
            "option_quotes": {},
            "rolled_forward_option_quotes": {"NFO:NIFTY_CE_24200_NEXTWEEK": {"last_price": 91.0}},
        },
    )
    assert smc_strategy._current_option_price(position) == 91.0


def test_current_option_price_none_when_absent_from_both_caches(monkeypatch):
    position = {"option_tradingsymbol": "NIFTY_CE_99999"}
    monkeypatch.setattr(
        smc_strategy.market_data, "get_cache",
        lambda: {"option_quotes": {}, "rolled_forward_option_quotes": {}},
    )
    assert smc_strategy._current_option_price(position) is None


# --- _enter_position / _close_position P&L logging ---

SELECTED_OPTION = {
    "tradingsymbol": "NIFTY26710CE24200", "strike": 24200, "lot_size": 25, "delta": 0.35, "ltp": 120.0,
    "expiry": "2026-07-10", "expiry_type": "weekly", "instrument_token": 999001,
}


def test_enter_position_uses_structure_stop_loss(monkeypatch):
    stored_positions = []
    logged = []

    monkeypatch.setattr(smc_strategy.options_selector, "select_strike_by_delta", lambda kite, direction: SELECTED_OPTION)
    monkeypatch.setattr(smc_strategy.order_service, "preview", lambda order: {"confirmation_token": "tok"})
    monkeypatch.setattr(smc_strategy.order_service, "place", lambda token, confirm: {"order_id": "ORD1", "status": "placed"})
    monkeypatch.setattr(smc_strategy, "wait_for_entry_fill", lambda kite, order_id: True)
    monkeypatch.setattr(smc_strategy.state_store, "add_smc_position", lambda p: stored_positions.append(p) or "pos1")
    monkeypatch.setattr(smc_strategy.state_store, "increment_smc_trades_today", lambda: 1)
    monkeypatch.setattr(smc_strategy.state_store, "log_smc_signal", lambda e: logged.append(e))
    monkeypatch.setattr(smc_strategy, "_fetch_option_candles_today", lambda kite, token, tf: [])

    signal = {
        "date": "2026-07-07 11:15:00", "direction": "LONG",
        "entry_price": 24400.0, "stop_loss": 24380.0, "target": 24450.0,
        "structure_level": 24350.0,
    }
    smc_strategy._enter_position(signal, kite=object(), timeframe="5m")

    assert len(stored_positions) == 1
    pos = stored_positions[0]
    # delta 0.35 * (24400-24350)=50 -> 17.5, capped at SMC_MAX_STOPLOSS_POINTS (15)
    assert pos["stop_loss"] == 105.0  # 120 - 15
    assert pos["target"] == 120.0 + 1.5 * 15  # entry + RR * risk
    assert pos["structure_level"] == 24350.0
    assert logged[-1]["event"] == "entry"


def test_enter_position_does_not_store_a_position_when_order_never_fills(monkeypatch):
    # Real 2026-07-22 incident: this exact order got CANCELLED (a margin
    # rejection, Straddle already had capital locked up) and the strategy
    # recorded a position anyway, believing it held a short PE that never
    # existed in the account. Must never record a position for an order
    # that didn't actually fill, and must clean up the stale order.
    logged = []
    cancelled = []
    stored_positions = []

    monkeypatch.setattr(smc_strategy.options_selector, "select_strike_by_delta", lambda kite, direction: SELECTED_OPTION)
    monkeypatch.setattr(smc_strategy.order_service, "preview", lambda order: {"confirmation_token": "tok"})
    monkeypatch.setattr(smc_strategy.order_service, "place", lambda token, confirm: {"order_id": "ORD1", "status": "placed"})
    monkeypatch.setattr(smc_strategy, "wait_for_entry_fill", lambda kite, order_id: False)
    monkeypatch.setattr(smc_strategy, "cancel_order_safe", lambda kite, order_id: cancelled.append(order_id))
    monkeypatch.setattr(smc_strategy.state_store, "add_smc_position", lambda p: stored_positions.append(p) or "pos1")
    monkeypatch.setattr(smc_strategy.state_store, "log_smc_signal", lambda e: logged.append(e))

    signal = {
        "date": "2026-07-07 11:15:00", "direction": "LONG",
        "entry_price": 24400.0, "stop_loss": 24380.0, "target": 24450.0,
        "structure_level": 24350.0,
    }
    smc_strategy._enter_position(signal, kite=object(), timeframe="5m")

    assert stored_positions == []
    assert cancelled == ["ORD1"]
    assert logged[-1]["event"] == "entry_not_filled"


def test_finalize_close_logs_realized_points_and_pnl_and_clears_position(monkeypatch):
    logged = []
    cleared = []
    risk_checks = []
    monkeypatch.setattr(smc_strategy.state_store, "log_smc_signal", lambda e: logged.append(e))
    monkeypatch.setattr(smc_strategy.state_store, "close_smc_position", lambda position_id: cleared.append(position_id))
    monkeypatch.setattr(smc_strategy.risk_control, "check_and_pause_on_losing_streak", lambda: risk_checks.append(1))

    position = {
        "id": "pos1", "direction": "LONG", "option_tradingsymbol": "NIFTY26710CE24200",
        "quantity": 25, "stop_loss": 100.0, "entry_price": 120.0,
    }
    pending = {"reason": "target", "exit_price": 150.0, "order_id": "X"}
    smc_strategy._finalize_close(position, pending)

    assert cleared == ["pos1"]
    assert logged[-1]["exit_price"] == 150.0
    assert logged[-1]["points"] == 30.0
    assert logged[-1]["pnl_inr"] == 750.0
    assert risk_checks == [1]


def test_attempt_close_first_call_submits_fresh_order_and_stores_pending(monkeypatch):
    submitted = []
    monkeypatch.setattr(smc_strategy.order_service, "preview", lambda order: submitted.append(order) or {"confirmation_token": "t"})
    monkeypatch.setattr(smc_strategy.order_service, "place", lambda token, confirm: {"order_id": "X", "status": "placed"})
    monkeypatch.setattr(smc_strategy.state_store, "log_smc_signal", lambda e: None)
    updates = []
    monkeypatch.setattr(smc_strategy.state_store, "update_smc_position", lambda pid, u: updates.append((pid, u)))

    position = {
        "id": "pos1", "direction": "LONG", "option_tradingsymbol": "NIFTY26710CE24200",
        "quantity": 25, "stop_loss": 100.0, "entry_price": 120.0,
    }
    smc_strategy._attempt_close(kite=object(), position=position, reason="target", exit_price=150.0)

    assert submitted[-1]["transaction_type"] == "SELL"
    assert submitted[-1]["tradingsymbol"] == "NIFTY26710CE24200"
    assert updates[0][0] == "pos1"
    assert updates[0][1]["close_attempt_count"] == 1


def test_attempt_close_flags_manual_intervention_after_max_attempts(monkeypatch):
    submitted = []
    monkeypatch.setattr(smc_strategy.order_service, "preview", lambda order: submitted.append(order) or {"confirmation_token": "t"})
    monkeypatch.setattr(smc_strategy.order_service, "place", lambda token, confirm: {"order_id": "new", "status": "placed"})
    logged = []
    monkeypatch.setattr(smc_strategy.state_store, "log_smc_signal", lambda e: logged.append(e))
    updates = []
    monkeypatch.setattr(smc_strategy.state_store, "update_smc_position", lambda pid, u: updates.append((pid, u)))
    monkeypatch.setattr(smc_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 7, 15, 16, 0))

    class _FakeKite:
        def order_history(self, order_id):
            return [{"status": "OPEN"}]

    position = {
        "id": "pos1", "direction": "LONG", "option_tradingsymbol": "NIFTY26710CE24200",
        "quantity": 25, "stop_loss": 100.0, "entry_price": 120.0,
        "close_attempt_count": smc_strategy.SMC_MAX_CLOSE_ATTEMPTS,
        "pending_close": {"reason": "target", "exit_price": 150.0, "order_id": "X", "attempted_at": "2026-07-07 15:15:00"},
    }
    smc_strategy._attempt_close(kite=_FakeKite(), position=position, reason="target", exit_price=150.0)

    assert submitted == []
    assert updates == [("pos1", {"needs_manual_intervention": True})]
    assert logged[-1]["event"] == "close_failed_manual_intervention_required"


# --- _check_for_entry_signal ---

def test_check_for_entry_signal_skips_when_a_position_is_already_open(monkeypatch):
    monkeypatch.setattr(smc_strategy.state_store, "get_smc_positions", lambda: [{"id": "p1"}])
    detect_calls = []
    monkeypatch.setattr(smc_strategy.smc_detection, "detect_smc_signals", lambda *a, **k: detect_calls.append(1) or [])
    entered = []
    monkeypatch.setattr(smc_strategy, "_enter_position", lambda *a, **k: entered.append(1))

    smc_strategy._check_for_entry_signal(
        kite=object(), bias_candles=[{"date": "a"}, {"date": "b"}, {"date": "c"}],
        entry_candles=[{"date": "x"}], prior_day_high=100.0, prior_day_low=90.0, timeframe="5m",
        max_trades_per_day=5,
    )

    assert detect_calls == []
    assert entered == []


def test_check_for_entry_signal_enters_despite_bias_mismatch(monkeypatch):
    monkeypatch.setattr(smc_strategy.state_store, "get_smc_positions", lambda: [])
    monkeypatch.setattr(smc_strategy.state_store, "get_smc_trades_today", lambda: 0)
    monkeypatch.setattr(
        smc_strategy.smc_detection, "detect_smc_signals",
        lambda *a, **k: [{"date": "2026-07-08 10:00:00", "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 120, "structure_level": 95, "criteria": {}}],
    )
    monkeypatch.setattr(smc_strategy.state_store, "get_smc_last_processed_signal_at", lambda: None)
    monkeypatch.setattr(smc_strategy.state_store, "set_smc_last_processed_signal_at", lambda v: None)
    monkeypatch.setattr(smc_strategy, "is_signal_stale", lambda *a, **k: False)
    monkeypatch.setattr(smc_strategy.market_bias, "get_live_bias", lambda: {"bias": "bearish", "pcr": 0.5})

    entered = []
    monkeypatch.setattr(smc_strategy, "_enter_position", lambda signal, kite, timeframe, bias=None: entered.append((signal["direction"], bias)))

    smc_strategy._check_for_entry_signal(
        kite=object(), bias_candles=[{"date": "a"}, {"date": "b"}, {"date": "c"}],
        entry_candles=[{"date": "x"}], prior_day_high=100.0, prior_day_low=90.0, timeframe="5m",
        max_trades_per_day=4,
    )

    assert len(entered) == 1
    direction, bias = entered[0]
    assert direction == "LONG"
    assert bias["bias"] == "bearish"




def test_check_for_entry_signal_skips_when_entries_auto_paused(monkeypatch):
    monkeypatch.setattr(smc_strategy.state_store, "get_smc_positions", lambda: [])
    monkeypatch.setattr(smc_strategy.state_store, "get_smc_trades_today", lambda: 0)
    monkeypatch.setattr(
        smc_strategy.smc_detection, "detect_smc_signals",
        lambda *a, **k: [{"date": "2026-07-09 10:00:00", "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 120, "structure_level": 95, "criteria": {}}],
    )
    monkeypatch.setattr(smc_strategy.state_store, "get_smc_last_processed_signal_at", lambda: None)
    monkeypatch.setattr(smc_strategy.state_store, "set_smc_last_processed_signal_at", lambda v: None)
    monkeypatch.setattr(smc_strategy, "is_signal_stale", lambda *a, **k: False)
    monkeypatch.setattr(smc_strategy.risk_control, "entries_paused", lambda: True)

    logged = []
    monkeypatch.setattr(smc_strategy.state_store, "log_smc_signal", lambda entry: logged.append(entry))
    entered = []
    monkeypatch.setattr(smc_strategy, "_enter_position", lambda *a, **k: entered.append(1))

    smc_strategy._check_for_entry_signal(
        kite=object(), bias_candles=[{"date": "a"}, {"date": "b"}, {"date": "c"}],
        entry_candles=[{"date": "x"}], prior_day_high=100.0, prior_day_low=90.0, timeframe="5m",
        max_trades_per_day=4,
    )

    assert entered == []
    assert logged[0]["event"] == "entry_skipped"
    assert logged[0]["reason"] == "auto_paused_consecutive_losses"


def test_check_for_entry_signal_skips_a_stale_signal(monkeypatch):
    monkeypatch.setattr(smc_strategy.state_store, "get_smc_positions", lambda: [])
    monkeypatch.setattr(smc_strategy.state_store, "get_smc_trades_today", lambda: 0)
    monkeypatch.setattr(
        smc_strategy.smc_detection, "detect_smc_signals",
        lambda *a, **k: [{"date": "2026-07-09 10:00:00", "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 120, "structure_level": 95, "criteria": {}}],
    )
    monkeypatch.setattr(smc_strategy.state_store, "get_smc_last_processed_signal_at", lambda: None)
    monkeypatch.setattr(smc_strategy.state_store, "set_smc_last_processed_signal_at", lambda v: None)
    monkeypatch.setattr(smc_strategy, "is_signal_stale", lambda *a, **k: True)
    monkeypatch.setattr(smc_strategy.risk_control, "entries_paused", lambda: False)

    logged = []
    monkeypatch.setattr(smc_strategy.state_store, "log_smc_signal", lambda entry: logged.append(entry))
    entered = []
    monkeypatch.setattr(smc_strategy, "_enter_position", lambda *a, **k: entered.append(1))

    smc_strategy._check_for_entry_signal(
        kite=object(), bias_candles=[{"date": "a"}, {"date": "b"}, {"date": "c"}],
        entry_candles=[{"date": "x"}], prior_day_high=100.0, prior_day_low=90.0, timeframe="5m",
        max_trades_per_day=4,
    )

    assert entered == []
    assert logged[0]["event"] == "entry_skipped"
    assert logged[0]["reason"] == "signal_stale"
