import datetime

from app.services import orb_strategy


def candle(minutes_after_open, high, low, close, volume=100000, open=None):
    """minutes_after_open is minutes after 09:15 (real market open) - both
    compute_opening_range and _in_entry_window need genuine times-of-day, not
    an arbitrary index, so every candle here is anchored to a real clock time
    5 minutes apart (matching the "5m" timeframe), starting at market open."""
    time = datetime.datetime(2026, 1, 5, 9, 15) + datetime.timedelta(minutes=minutes_after_open)
    return {"date": time, "open": close if open is None else open, "high": high, "low": low, "close": close, "volume": volume}


def _opening_range_candles():
    # Six 5-minute candles spanning 09:15-09:40 (the first 30 minutes) -
    # range high 24550, range low 24480.
    return [
        candle(0, high=24520, low=24480, close=24500),
        candle(5, high=24540, low=24495, close=24510),
        candle(10, high=24550, low=24500, close=24530),
        candle(15, high=24545, low=24505, close=24515),
        candle(20, high=24530, low=24490, close=24500),
        candle(25, high=24525, low=24485, close=24505),
    ]


def test_compute_opening_range_high_low():
    result = orb_strategy.compute_opening_range(_opening_range_candles())
    assert result["high"] == 24550
    assert result["low"] == 24480
    assert result["range_end"] == datetime.datetime(2026, 1, 5, 9, 45)


def test_compute_opening_range_none_when_no_candles():
    assert orb_strategy.compute_opening_range([]) is None


def test_compute_opening_range_none_when_none_fall_in_window():
    # A single candle already past the 30-minute window - can happen if the
    # live feed only starts mid-range for some reason.
    late_candle = candle(35, high=24560, low=24550, close=24555)
    assert orb_strategy.compute_opening_range([late_candle]) is None


def test_long_signal_fires_on_a_confirmed_breakout_above_range_high():
    candles = _opening_range_candles() + [
        # whole bar clears 24550, green (open < close), volume surge
        candle(30, high=24560, low=24555, close=24558, volume=200000, open=24555),
    ]
    signals = orb_strategy.detect_orb_signals(candles, volume_surge_multiplier=1.5)
    assert len(signals) == 1
    assert signals[0]["direction"] == "LONG"
    assert signals[0]["entry_price"] == 24558


def test_short_signal_fires_on_a_confirmed_breakdown_below_range_low():
    candles = _opening_range_candles() + [
        candle(30, high=24475, low=24460, close=24465, volume=200000, open=24478),  # whole bar clears 24480, red
    ]
    signals = orb_strategy.detect_orb_signals(candles, volume_surge_multiplier=1.5)
    assert len(signals) == 1
    assert signals[0]["direction"] == "SHORT"
    assert signals[0]["entry_price"] == 24465


def test_no_signal_when_volume_does_not_surge():
    candles = _opening_range_candles() + [
        # Same breakout shape as the passing LONG test, but low volume -
        # the average of the (100000-volume) opening-range candles is
        # 100000, so 1.5x that (150000) isn't cleared by 90000.
        candle(30, high=24560, low=24555, close=24558, volume=90000),
    ]
    signals = orb_strategy.detect_orb_signals(candles, volume_surge_multiplier=1.5)
    assert signals == []


def test_no_signal_when_candle_does_not_close_in_breakout_direction():
    # Low clears the range high (whole bar above it), but it's a red candle -
    # the "confirmation must close in the signal's own direction" filter.
    candles = _opening_range_candles() + [
        candle(30, high=24565, low=24555, close=24557, volume=200000, open=24562),
    ]
    signals = orb_strategy.detect_orb_signals(candles, volume_surge_multiplier=1.5)
    assert signals == []


def test_no_signal_when_whole_bar_does_not_clear_the_level():
    # Close is above range_high, but the candle's LOW dips back into the
    # range - not a full-bar clear, so this shouldn't confirm.
    candles = _opening_range_candles() + [
        candle(30, high=24560, low=24540, close=24558, volume=200000),
    ]
    signals = orb_strategy.detect_orb_signals(candles, volume_surge_multiplier=1.5)
    assert signals == []


def test_signal_only_fires_once_on_the_fresh_break_not_every_candle_after():
    candles = _opening_range_candles() + [
        candle(30, high=24560, low=24555, close=24558, volume=200000, open=24555),  # fresh break - fires
        candle(35, high=24575, low=24565, close=24570, volume=200000, open=24565),  # still above high - not fresh, no re-fire
    ]
    signals = orb_strategy.detect_orb_signals(candles, volume_surge_multiplier=1.5)
    assert len(signals) == 1
    assert signals[0]["date"] == candles[6]["date"]


def test_no_signal_outside_the_entry_window():
    candles = _opening_range_candles() + [
        candle(30, high=24560, low=24555, close=24558, volume=200000),
    ]
    signals = orb_strategy.detect_orb_signals(candles, volume_surge_multiplier=1.5, entry_window_end="09:45")
    assert signals == []


# --- _current_option_price ---

def test_current_option_price_reads_plain_option_quotes_cache(monkeypatch):
    position = {"option_tradingsymbol": "NIFTY_CE_24200"}
    monkeypatch.setattr(
        orb_strategy.market_data, "get_cache",
        lambda: {"option_quotes": {"NFO:NIFTY_CE_24200": {"last_price": 88.5}}},
    )
    assert orb_strategy._current_option_price(position) == 88.5


def test_current_option_price_falls_back_to_rolled_forward_quotes(monkeypatch):
    position = {"option_tradingsymbol": "NIFTY_CE_24200_NEXTWEEK"}
    monkeypatch.setattr(
        orb_strategy.market_data, "get_cache",
        lambda: {
            "option_quotes": {},
            "rolled_forward_option_quotes": {"NFO:NIFTY_CE_24200_NEXTWEEK": {"last_price": 91.0}},
        },
    )
    assert orb_strategy._current_option_price(position) == 91.0


def test_current_option_price_none_when_absent_from_both_caches(monkeypatch):
    position = {"option_tradingsymbol": "NIFTY_CE_99999"}
    monkeypatch.setattr(
        orb_strategy.market_data, "get_cache",
        lambda: {"option_quotes": {}, "rolled_forward_option_quotes": {}},
    )
    assert orb_strategy._current_option_price(position) is None


def test_finalize_close_logs_realized_points_and_pnl_and_clears_position(monkeypatch):
    logged = []
    cleared = []
    risk_checks = []
    monkeypatch.setattr(orb_strategy.state_store, "log_orb_signal", lambda e: logged.append(e))
    monkeypatch.setattr(orb_strategy.state_store, "close_orb_position", lambda position_id: cleared.append(position_id))
    monkeypatch.setattr(orb_strategy.risk_control, "check_and_pause_on_losing_streak", lambda: risk_checks.append(1))

    position = {
        "id": "pos1", "direction": "LONG", "option_tradingsymbol": "NIFTY26710CE24200",
        "quantity": 25, "stop_loss": 100.0, "entry_price": 120.0,
    }
    pending = {"reason": "target", "exit_price": 150.0, "order_id": "X"}
    orb_strategy._finalize_close(position, pending)

    assert cleared == ["pos1"]
    assert logged[-1]["exit_price"] == 150.0
    assert logged[-1]["points"] == 30.0  # 150 - 120
    assert logged[-1]["pnl_inr"] == 750.0  # 30 * 25 qty
    assert risk_checks == [1]


def test_attempt_close_first_call_submits_fresh_order_and_stores_pending(monkeypatch):
    submitted = []
    monkeypatch.setattr(orb_strategy.order_service, "preview", lambda order: submitted.append(order) or {"confirmation_token": "t"})
    monkeypatch.setattr(orb_strategy.order_service, "place", lambda token, confirm: {"order_id": "X", "status": "placed"})
    monkeypatch.setattr(orb_strategy.state_store, "log_orb_signal", lambda e: None)
    updates = []
    monkeypatch.setattr(orb_strategy.state_store, "update_orb_position", lambda pid, u: updates.append((pid, u)))

    position = {
        "id": "pos1", "direction": "LONG", "option_tradingsymbol": "NIFTY26710CE24200",
        "quantity": 25, "stop_loss": 100.0, "entry_price": 120.0,
    }
    orb_strategy._attempt_close(kite=object(), position=position, reason="target", exit_price=150.0)

    assert submitted[-1]["transaction_type"] == "SELL"
    assert submitted[-1]["tradingsymbol"] == "NIFTY26710CE24200"
    assert updates == [("pos1", {"close_attempt_count": 1, "pending_close": updates[0][1]["pending_close"]})]


def test_fetch_option_candles_today_returns_empty_before_market_open_without_calling_kite(monkeypatch):
    # Before 09:15 IST, market_open_today_ist() is still in the future
    # relative to now_ist() - Kite's historical_data rejects that from>to
    # range outright, and this ran unguarded on every tick all night (see
    # vwap_strategy's own copy of this fix for the full incident detail).
    monkeypatch.setattr(orb_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 7, 1, 0))

    class _FakeKite:
        def __init__(self):
            self.calls = 0

        def historical_data(self, token, from_dt, to_dt, interval):
            self.calls += 1
            return [{"date": "should not be reached"}]

    kite = _FakeKite()
    result = orb_strategy._fetch_option_candles_today(kite, 555, "5m")
    assert result == []
    assert kite.calls == 0


def test_attempt_close_within_grace_period_does_not_resubmit(monkeypatch):
    submitted = []
    monkeypatch.setattr(orb_strategy.order_service, "preview", lambda order: submitted.append(order) or {"confirmation_token": "t"})
    monkeypatch.setattr(orb_strategy.order_service, "place", lambda token, confirm: {"order_id": "new", "status": "placed"})
    monkeypatch.setattr(orb_strategy.state_store, "log_orb_signal", lambda e: None)
    updates = []
    monkeypatch.setattr(orb_strategy.state_store, "update_orb_position", lambda pid, u: updates.append((pid, u)))
    monkeypatch.setattr(orb_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 7, 15, 15, 20))

    class _FakeKite:
        def order_history(self, order_id):
            return [{"status": "OPEN"}]

        def cancel_order(self, variety, order_id):
            raise AssertionError("must not cancel within the grace period")

    position = {
        "id": "pos1", "direction": "LONG", "option_tradingsymbol": "NIFTY26710CE24200",
        "quantity": 25, "stop_loss": 100.0, "entry_price": 120.0,
        "close_attempt_count": 1,
        "pending_close": {"reason": "target", "exit_price": 150.0, "order_id": "X", "attempted_at": "2026-07-07 15:15:00"},
    }
    orb_strategy._attempt_close(kite=_FakeKite(), position=position, reason="target", exit_price=150.0)

    assert submitted == []
    assert updates == []


def test_attempt_close_flags_manual_intervention_after_max_attempts(monkeypatch):
    submitted = []
    monkeypatch.setattr(orb_strategy.order_service, "preview", lambda order: submitted.append(order) or {"confirmation_token": "t"})
    monkeypatch.setattr(orb_strategy.order_service, "place", lambda token, confirm: {"order_id": "new", "status": "placed"})
    logged = []
    monkeypatch.setattr(orb_strategy.state_store, "log_orb_signal", lambda e: logged.append(e))
    updates = []
    monkeypatch.setattr(orb_strategy.state_store, "update_orb_position", lambda pid, u: updates.append((pid, u)))
    monkeypatch.setattr(orb_strategy.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 7, 15, 16, 0))

    class _FakeKite:
        def order_history(self, order_id):
            return [{"status": "OPEN"}]

    position = {
        "id": "pos1", "direction": "LONG", "option_tradingsymbol": "NIFTY26710CE24200",
        "quantity": 25, "stop_loss": 100.0, "entry_price": 120.0,
        "close_attempt_count": orb_strategy.ORB_MAX_CLOSE_ATTEMPTS,
        "pending_close": {"reason": "target", "exit_price": 150.0, "order_id": "X", "attempted_at": "2026-07-07 15:15:00"},
    }
    orb_strategy._attempt_close(kite=_FakeKite(), position=position, reason="target", exit_price=150.0)

    assert submitted == []
    assert updates == [("pos1", {"needs_manual_intervention": True})]
    assert logged[-1]["event"] == "close_failed_manual_intervention_required"


def test_no_signal_before_opening_range_has_finished_forming():
    # A candle that would otherwise confirm a breakout, but arrives before
    # the 30-minute opening range window has even closed - nothing to break
    # out of yet.
    candles = _opening_range_candles()[:3] + [
        candle(15, high=24560, low=24555, close=24558, volume=200000),
    ]
    signals = orb_strategy.detect_orb_signals(candles, volume_surge_multiplier=1.5)
    assert signals == []


# --- _check_for_entry_signal ---

def test_check_for_entry_signal_skips_when_a_position_is_already_open(monkeypatch):
    monkeypatch.setattr(orb_strategy.state_store, "get_orb_positions", lambda: [{"id": "p1"}])
    detect_calls = []
    monkeypatch.setattr(orb_strategy, "detect_orb_signals", lambda *a, **k: detect_calls.append(1) or [])
    entered = []
    monkeypatch.setattr(orb_strategy, "_enter_position", lambda *a, **k: entered.append(1))

    orb_strategy._check_for_entry_signal(
        kite=object(), candles=[{"date": "x"}, {"date": "y"}], timeframe="5m", max_trades_per_day=5,
    )

    assert detect_calls == []
    assert entered == []


def test_check_for_entry_signal_enters_despite_bias_mismatch(monkeypatch):
    monkeypatch.setattr(orb_strategy.state_store, "get_orb_positions", lambda: [])
    monkeypatch.setattr(orb_strategy.state_store, "get_orb_trades_today", lambda: 0)
    monkeypatch.setattr(
        orb_strategy, "detect_orb_signals",
        lambda *a, **k: [{"date": "2026-07-08 10:00:00", "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 120, "criteria": {}}],
    )
    monkeypatch.setattr(orb_strategy.state_store, "get_orb_last_processed_signal_at", lambda: None)
    monkeypatch.setattr(orb_strategy.state_store, "set_orb_last_processed_signal_at", lambda v: None)
    monkeypatch.setattr(orb_strategy, "is_signal_stale", lambda *a, **k: False)
    monkeypatch.setattr(orb_strategy.market_bias, "get_live_bias", lambda: {"bias": "bearish", "pcr": 0.5})

    entered = []
    monkeypatch.setattr(orb_strategy, "_enter_position", lambda signal, kite, timeframe, bias=None: entered.append((signal["direction"], bias)))

    orb_strategy._check_for_entry_signal(
        kite=object(), candles=[{"date": "x"}, {"date": "y"}], timeframe="5m", max_trades_per_day=4,
    )

    assert len(entered) == 1
    direction, bias = entered[0]
    assert direction == "LONG"
    assert bias["bias"] == "bearish"




def test_check_for_entry_signal_skips_when_entries_auto_paused(monkeypatch):
    monkeypatch.setattr(orb_strategy.state_store, "get_orb_positions", lambda: [])
    monkeypatch.setattr(orb_strategy.state_store, "get_orb_trades_today", lambda: 0)
    monkeypatch.setattr(
        orb_strategy, "detect_orb_signals",
        lambda *a, **k: [{"date": "2026-07-09 10:00:00", "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 120, "criteria": {}}],
    )
    monkeypatch.setattr(orb_strategy.state_store, "get_orb_last_processed_signal_at", lambda: None)
    monkeypatch.setattr(orb_strategy.state_store, "set_orb_last_processed_signal_at", lambda v: None)
    monkeypatch.setattr(orb_strategy, "is_signal_stale", lambda *a, **k: False)
    monkeypatch.setattr(orb_strategy.risk_control, "entries_paused", lambda: True)

    logged = []
    monkeypatch.setattr(orb_strategy.state_store, "log_orb_signal", lambda entry: logged.append(entry))
    entered = []
    monkeypatch.setattr(orb_strategy, "_enter_position", lambda *a, **k: entered.append(1))

    orb_strategy._check_for_entry_signal(
        kite=object(), candles=[{"date": "x"}, {"date": "y"}], timeframe="5m", max_trades_per_day=4,
    )

    assert entered == []
    assert logged[0]["event"] == "entry_skipped"
    assert logged[0]["reason"] == "auto_paused_consecutive_losses"


def test_check_for_entry_signal_skips_a_stale_signal(monkeypatch):
    monkeypatch.setattr(orb_strategy.state_store, "get_orb_positions", lambda: [])
    monkeypatch.setattr(orb_strategy.state_store, "get_orb_trades_today", lambda: 0)
    monkeypatch.setattr(
        orb_strategy, "detect_orb_signals",
        lambda *a, **k: [{"date": "2026-07-09 10:00:00", "direction": "LONG", "entry_price": 100, "stop_loss": 90, "target": 120, "criteria": {}}],
    )
    monkeypatch.setattr(orb_strategy.state_store, "get_orb_last_processed_signal_at", lambda: None)
    monkeypatch.setattr(orb_strategy.state_store, "set_orb_last_processed_signal_at", lambda v: None)
    monkeypatch.setattr(orb_strategy, "is_signal_stale", lambda *a, **k: True)
    monkeypatch.setattr(orb_strategy.risk_control, "entries_paused", lambda: False)

    logged = []
    monkeypatch.setattr(orb_strategy.state_store, "log_orb_signal", lambda entry: logged.append(entry))
    entered = []
    monkeypatch.setattr(orb_strategy, "_enter_position", lambda *a, **k: entered.append(1))

    orb_strategy._check_for_entry_signal(
        kite=object(), candles=[{"date": "x"}, {"date": "y"}], timeframe="5m", max_trades_per_day=4,
    )

    assert entered == []
    assert logged[0]["event"] == "entry_skipped"
    assert logged[0]["reason"] == "signal_stale"


# --- _enter_position ---

ORB_SELECTED_OPTION = {
    "tradingsymbol": "NIFTY26710CE24200", "strike": 24200, "lot_size": 25, "delta": 0.35, "ltp": 120.0,
    "expiry": "2026-07-10", "expiry_type": "weekly", "instrument_token": 999001,
}


def test_enter_position_does_not_store_a_position_when_order_never_fills(monkeypatch):
    # Same real 2026-07-22 incident as vwap_strategy/smc_strategy's own
    # copy of this test - Kite ACCEPTING an order only means it was placed,
    # never that it executed. Must never record a position for an order
    # that didn't actually fill, and must clean up the stale order.
    logged = []
    cancelled = []
    stored_positions = []

    monkeypatch.setattr(orb_strategy.options_selector, "select_strike_by_delta", lambda kite, direction: ORB_SELECTED_OPTION)
    monkeypatch.setattr(orb_strategy.order_service, "preview", lambda order: {"confirmation_token": "tok"})
    monkeypatch.setattr(orb_strategy.order_service, "place", lambda token, confirm: {"order_id": "ORD1", "status": "placed"})
    monkeypatch.setattr(orb_strategy, "wait_for_entry_fill", lambda kite, order_id: False)
    monkeypatch.setattr(orb_strategy, "cancel_order_safe", lambda kite, order_id: cancelled.append(order_id))
    monkeypatch.setattr(orb_strategy.state_store, "add_orb_position", lambda p: stored_positions.append(p) or "pos1")
    monkeypatch.setattr(orb_strategy.state_store, "log_orb_signal", lambda e: logged.append(e))

    signal = {
        "date": "2026-07-01 09:30:00", "direction": "LONG",
        "entry_price": 24150, "stop_loss": 24100, "target": 24250,
    }
    orb_strategy._enter_position(signal, kite=object(), timeframe="5m")

    assert stored_positions == []
    assert cancelled == ["ORD1"]
    assert logged[-1]["event"] == "entry_not_filled"


def test_enter_position_stores_a_position_when_order_fills(monkeypatch):
    stored_positions = []
    logged = []

    monkeypatch.setattr(orb_strategy.options_selector, "select_strike_by_delta", lambda kite, direction: ORB_SELECTED_OPTION)
    monkeypatch.setattr(orb_strategy.order_service, "preview", lambda order: {"confirmation_token": "tok"})
    monkeypatch.setattr(orb_strategy.order_service, "place", lambda token, confirm: {"order_id": "ORD1", "status": "placed"})
    monkeypatch.setattr(orb_strategy, "wait_for_entry_fill", lambda kite, order_id: True)
    monkeypatch.setattr(orb_strategy.state_store, "add_orb_position", lambda p: stored_positions.append(p) or "pos1")
    monkeypatch.setattr(orb_strategy.state_store, "increment_orb_trades_today", lambda: 1)
    monkeypatch.setattr(orb_strategy.state_store, "log_orb_signal", lambda e: logged.append(e))
    monkeypatch.setattr(orb_strategy, "_fetch_option_candles_today", lambda kite, instrument_token, timeframe: [])

    signal = {
        "date": "2026-07-01 09:30:00", "direction": "LONG",
        "entry_price": 24150, "stop_loss": 24100, "target": 24250,
    }
    orb_strategy._enter_position(signal, kite=object(), timeframe="5m")

    assert len(stored_positions) == 1
    assert stored_positions[0]["option_tradingsymbol"] == "NIFTY26710CE24200"
    assert logged[-1]["event"] == "entry"
