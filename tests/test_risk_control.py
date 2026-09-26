import datetime
import time

from app.services import risk_control


class _FakeKiteMargins:
    def __init__(self, live_balance):
        self.live_balance = live_balance

    def margins(self, segment):
        return {"available": {"live_balance": self.live_balance}}


def _trade(pnl_inr):
    return {"pnl_inr": pnl_inr}


# --- is_losing_streak ---

def test_is_losing_streak_true_when_most_recent_are_all_losses():
    trades = [_trade(-10), _trade(-5), _trade(100)]  # most-recent-first
    assert risk_control.is_losing_streak(trades, limit=2) is True


def test_is_losing_streak_false_when_a_recent_trade_won():
    trades = [_trade(-10), _trade(50), _trade(-5)]
    assert risk_control.is_losing_streak(trades, limit=2) is False


def test_is_losing_streak_false_when_fewer_trades_than_limit():
    trades = [_trade(-10)]
    assert risk_control.is_losing_streak(trades, limit=2) is False


def test_is_losing_streak_zero_pnl_counts_as_a_loss():
    # pnl_inr <= 0 - breakeven counts as a loss for this circuit breaker,
    # same convention pnl_report uses for win/loss classification.
    trades = [_trade(0), _trade(-1)]
    assert risk_control.is_losing_streak(trades, limit=2) is True


def test_is_losing_streak_respects_custom_limit():
    trades = [_trade(-10), _trade(-5), _trade(-1), _trade(100)]
    assert risk_control.is_losing_streak(trades, limit=3) is True
    assert risk_control.is_losing_streak(trades, limit=4) is False


# --- entries_paused ---

def test_entries_paused_false_when_never_set(monkeypatch):
    monkeypatch.setattr(risk_control.state_store, "get_entries_paused_until", lambda: None)
    assert risk_control.entries_paused() is False


def test_entries_paused_true_within_window(monkeypatch):
    monkeypatch.setattr(risk_control.state_store, "get_entries_paused_until", lambda: time.time() + 3600)
    assert risk_control.entries_paused() is True


def test_entries_paused_false_after_expiry(monkeypatch):
    monkeypatch.setattr(risk_control.state_store, "get_entries_paused_until", lambda: time.time() - 1)
    assert risk_control.entries_paused() is False


# --- check_and_pause_on_losing_streak ---

def test_check_and_pause_activates_on_losing_streak(monkeypatch):
    monkeypatch.setattr(risk_control.state_store, "get_entries_paused_until", lambda: None)
    monkeypatch.setattr(risk_control.state_store, "get_strategy_signals", lambda limit: [
        {"event": "exit", "reason": "stop_loss", "position": {"direction": "LONG"}, "logged_at": "2026-07-14T11:00:00", "points": -5, "pnl_inr": -50},
        {"event": "exit", "reason": "stop_loss", "position": {"direction": "LONG"}, "logged_at": "2026-07-14T10:00:00", "points": -3, "pnl_inr": -30},
    ])
    monkeypatch.setattr(risk_control.state_store, "get_orb_signals", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_smc_signals", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_straddle_events", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_credit_events", lambda limit: [])

    paused_calls = []
    monkeypatch.setattr(risk_control.state_store, "set_entries_paused_until", lambda until: paused_calls.append(until))

    risk_control.check_and_pause_on_losing_streak()
    assert len(paused_calls) == 1
    assert paused_calls[0] > time.time()


def test_check_and_pause_does_nothing_when_not_a_streak(monkeypatch):
    monkeypatch.setattr(risk_control.state_store, "get_entries_paused_until", lambda: None)
    monkeypatch.setattr(risk_control.state_store, "get_strategy_signals", lambda limit: [
        {"event": "exit", "reason": "target", "position": {"direction": "LONG"}, "logged_at": "2026-07-14T11:00:00", "points": 10, "pnl_inr": 100},
        {"event": "exit", "reason": "stop_loss", "position": {"direction": "LONG"}, "logged_at": "2026-07-14T10:00:00", "points": -3, "pnl_inr": -30},
    ])
    monkeypatch.setattr(risk_control.state_store, "get_orb_signals", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_smc_signals", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_straddle_events", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_credit_events", lambda limit: [])

    paused_calls = []
    monkeypatch.setattr(risk_control.state_store, "set_entries_paused_until", lambda until: paused_calls.append(until))

    risk_control.check_and_pause_on_losing_streak()
    assert paused_calls == []


def test_check_and_pause_is_idempotent_when_already_paused(monkeypatch):
    monkeypatch.setattr(risk_control.state_store, "get_entries_paused_until", lambda: time.time() + 3600)
    fetch_calls = []
    monkeypatch.setattr(risk_control.state_store, "get_strategy_signals", lambda limit: fetch_calls.append(1) or [])

    risk_control.check_and_pause_on_losing_streak()
    assert fetch_calls == []  # already paused - never even re-checks the streak


def test_check_and_pause_combines_across_strategies(monkeypatch):
    # 1 loss from VWAP + 1 loss from Straddle, VWAP's loss being the most
    # recent - combined, that's still a 2-trade losing streak even though
    # neither strategy alone has 2 losses.
    monkeypatch.setattr(risk_control.state_store, "get_entries_paused_until", lambda: None)
    monkeypatch.setattr(risk_control.state_store, "get_strategy_signals", lambda limit: [
        {"event": "exit", "reason": "stop_loss", "position": {"direction": "LONG"}, "logged_at": "2026-07-14T11:00:00", "points": -5, "pnl_inr": -50},
    ])
    monkeypatch.setattr(risk_control.state_store, "get_orb_signals", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_smc_signals", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_straddle_events", lambda limit: [
        {
            "event": "exit", "reason": "eod_squareoff", "position": {"structure": "iron_condor", "legs": [{"tradingsymbol": "X"}]},
            "logged_at": "2026-07-14T10:00:00", "exit_cost": 30, "points": -10, "pnl_inr": -650,
        },
    ])
    monkeypatch.setattr(risk_control.state_store, "get_credit_events", lambda limit: [])

    paused_calls = []
    monkeypatch.setattr(risk_control.state_store, "set_entries_paused_until", lambda until: paused_calls.append(until))

    risk_control.check_and_pause_on_losing_streak()
    assert len(paused_calls) == 1


# --- daily_loss_limit_hit ---

def _clear_daily_loss_cache(monkeypatch):
    monkeypatch.setattr(risk_control, "_daily_loss_cache", {})


def test_daily_loss_limit_hit_true_when_todays_combined_loss_breaches_pct(monkeypatch):
    _clear_daily_loss_cache(monkeypatch)
    monkeypatch.setattr(risk_control.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 23, 14, 0, 0))
    monkeypatch.setattr(risk_control, "RISK_CONTROL_DAILY_LOSS_LIMIT_PCT", 0.045)
    # Rs.1,00,000 margin x 4.5% = Rs.4,500 loss limit. Today's combined
    # realized loss is exactly Rs.5,000 - past the limit.
    monkeypatch.setattr(risk_control.state_store, "get_strategy_signals", lambda limit: [
        {"event": "exit", "reason": "stop_loss", "position": {"direction": "LONG"}, "logged_at": "2026-07-23T11:00:00", "points": -50, "pnl_inr": -3000},
    ])
    monkeypatch.setattr(risk_control.state_store, "get_orb_signals", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_smc_signals", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_straddle_events", lambda limit: [
        {
            "event": "exit", "reason": "eod_squareoff", "position": {"structure": "iron_condor", "legs": [{"tradingsymbol": "X"}]},
            "logged_at": "2026-07-23T13:00:00", "exit_cost": 30, "points": -10, "pnl_inr": -2000,
        },
    ])
    monkeypatch.setattr(risk_control.state_store, "get_credit_events", lambda limit: [])

    assert risk_control.daily_loss_limit_hit(_FakeKiteMargins(100_000)) is True


def test_daily_loss_limit_hit_false_when_within_budget(monkeypatch):
    _clear_daily_loss_cache(monkeypatch)
    monkeypatch.setattr(risk_control.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 23, 14, 0, 0))
    monkeypatch.setattr(risk_control, "RISK_CONTROL_DAILY_LOSS_LIMIT_PCT", 0.045)
    monkeypatch.setattr(risk_control.state_store, "get_strategy_signals", lambda limit: [
        {"event": "exit", "reason": "stop_loss", "position": {"direction": "LONG"}, "logged_at": "2026-07-23T11:00:00", "points": -5, "pnl_inr": -300},
    ])
    monkeypatch.setattr(risk_control.state_store, "get_orb_signals", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_smc_signals", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_straddle_events", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_credit_events", lambda limit: [])

    assert risk_control.daily_loss_limit_hit(_FakeKiteMargins(100_000)) is False


def test_daily_loss_limit_hit_ignores_losses_from_a_prior_day(monkeypatch):
    _clear_daily_loss_cache(monkeypatch)
    monkeypatch.setattr(risk_control.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 23, 10, 0, 0))
    monkeypatch.setattr(risk_control, "RISK_CONTROL_DAILY_LOSS_LIMIT_PCT", 0.045)
    # A huge loss, but logged YESTERDAY - must not count toward today's limit.
    monkeypatch.setattr(risk_control.state_store, "get_strategy_signals", lambda limit: [
        {"event": "exit", "reason": "stop_loss", "position": {"direction": "LONG"}, "logged_at": "2026-07-22T11:00:00", "points": -100, "pnl_inr": -10000},
    ])
    monkeypatch.setattr(risk_control.state_store, "get_orb_signals", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_smc_signals", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_straddle_events", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_credit_events", lambda limit: [])

    assert risk_control.daily_loss_limit_hit(_FakeKiteMargins(100_000)) is False


def test_daily_loss_limit_hit_false_when_margins_fetch_fails(monkeypatch):
    _clear_daily_loss_cache(monkeypatch)

    class _BrokenKite:
        def margins(self, segment):
            raise Exception("boom")

    assert risk_control.daily_loss_limit_hit(_BrokenKite()) is False


def test_daily_loss_limit_hit_uses_the_cache_within_ttl(monkeypatch):
    _clear_daily_loss_cache(monkeypatch)
    monkeypatch.setattr(risk_control.ist_time, "now_ist", lambda: datetime.datetime(2026, 7, 23, 14, 0, 0))
    calls = []
    monkeypatch.setattr(risk_control.state_store, "get_strategy_signals", lambda limit: calls.append(1) or [])
    monkeypatch.setattr(risk_control.state_store, "get_orb_signals", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_smc_signals", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_straddle_events", lambda limit: [])
    monkeypatch.setattr(risk_control.state_store, "get_credit_events", lambda limit: [])

    kite = _FakeKiteMargins(100_000)
    risk_control.daily_loss_limit_hit(kite)
    risk_control.daily_loss_limit_hit(kite)
    assert len(calls) == 1  # second call served from cache, no re-fetch
