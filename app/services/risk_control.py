"""Two account-wide auto-pauses on NEW entries, combined across all five
strategies (VWAP/ORB/SMC/Straddle/Credit) rather than tracked per-strategy -
either one, regardless of which strategy triggered it, pauses everyone:

1. RISK_CONTROL_CONSECUTIVE_LOSS_LIMIT consecutive losing trades.
2. Today's combined realized P&L breaching -RISK_CONTROL_DAILY_LOSS_LIMIT_PCT
   of available margin (see daily_loss_limit_hit) - the standard "stop for
   the day once you've lost about as much as a few max-risk trades would
   cost" rule (2-3x the per-trade risk budget, STRATEGY_RISK_PCT).

Both are deliberately lighter than the manual kill switch (app.routers.
orders / app.services.order_service._check_kill_switch): they only ever
block NEW entries, checked by each strategy's own entry-decision function
(_check_for_entry_signal / _check_for_entry) before it acts on a signal -
NEVER checked in the order-placement path itself, so an already-open
position can still be closed/EOD-squared-off normally. The kill switch's
full stop (blocking exits too) caused two real stuck-position incidents
this session when it was active while a Straddle/Iron Condor position
needed its close - these are designed specifically not to repeat that.

is_losing_streak() is a pure function (fed an already-normalized trade
list, most-recent-first) for easy unit testing; check_and_pause_on_losing_
streak() is the Firestore-touching wiring, called once right after any
strategy logs a real "exit" event.
"""
import logging
import time

from app import ist_time, state_store
from app.config import (
    RISK_CONTROL_CONSECUTIVE_LOSS_LIMIT,
    RISK_CONTROL_DAILY_LOSS_LIMIT_PCT,
    RISK_CONTROL_PAUSE_SECONDS,
)
from app.services import pnl_report

logger = logging.getLogger(__name__)

# Per-strategy event fetch limit for the "most recent trades combined"
# check - generous relative to RISK_CONTROL_CONSECUTIVE_LOSS_LIMIT since
# most fetched events are neither "exit" events nor closed trades at all
# (entries, skips, failures also live in the same collections).
RECENT_EVENTS_FETCH_LIMIT = 20

# Wider fetch for the daily-loss check - unlike the consecutive-loss check
# (only ever needs the last handful of trades), this needs EVERY trade that
# closed today, and a single manual reconciliation session can log dozens
# of trades in one sitting (see this session's own real reconciliations).
DAILY_TRADES_FETCH_LIMIT = 500

# The margins + 4-collection Firestore fetch this needs is real Kite/DB
# load if called on every tick of every strategy (every 20s x 4) - cached
# the same way market_regime.get_cached_adx_level caches its own
# similarly-expensive, similarly-frequently-checked read.
DAILY_LOSS_CHECK_TTL_SECONDS = 60
_daily_loss_cache: dict = {}


def is_losing_streak(trades: list[dict], limit: int = RISK_CONTROL_CONSECUTIVE_LOSS_LIMIT) -> bool:
    """trades already normalized (pnl_report.normalize_trade shape),
    most-recent-first. True only if there are at least `limit` trades AND
    every one of the most recent `limit` is a loss (pnl_inr <= 0) - a single
    win anywhere in that window breaks the streak."""
    if len(trades) < limit:
        return False
    return all(t["pnl_inr"] <= 0 for t in trades[:limit])


def _real_vwap_events(limit: int) -> list[dict]:
    """VWAP's own event log minus any paper-mode trade (see
    vwap_strategy._enter_position/pnl_report.is_paper_trade) - a paper loss
    isn't real money and must never trip a pause that blocks OTHER real
    strategies' entries."""
    return [e for e in state_store.get_strategy_signals(limit=limit) if not pnl_report.is_paper_trade(e)]


def _recent_trades_combined() -> list[dict]:
    trades = (
        pnl_report.normalize_trades(_real_vwap_events(RECENT_EVENTS_FETCH_LIMIT), "vwap")
        + pnl_report.normalize_trades(state_store.get_orb_signals(limit=RECENT_EVENTS_FETCH_LIMIT), "orb")
        + pnl_report.normalize_trades(state_store.get_smc_signals(limit=RECENT_EVENTS_FETCH_LIMIT), "smc")
        + pnl_report.normalize_trades(state_store.get_straddle_events(limit=RECENT_EVENTS_FETCH_LIMIT), "straddle")
        + pnl_report.normalize_trades(state_store.get_credit_events(limit=RECENT_EVENTS_FETCH_LIMIT), "credit")
    )
    trades.sort(key=lambda t: t["exit_time"], reverse=True)
    return trades


def entries_paused() -> bool:
    until = state_store.get_entries_paused_until()
    return bool(until and time.time() < until)


def check_and_pause_on_losing_streak() -> None:
    """Called right after any strategy logs a real exit event. Idempotent:
    does nothing if a pause is already active, so a 3rd/4th consecutive
    loss doesn't keep resetting the countdown."""
    if entries_paused():
        return
    if is_losing_streak(_recent_trades_combined()):
        state_store.set_entries_paused_until(time.time() + RISK_CONTROL_PAUSE_SECONDS)


def _todays_trades_combined() -> list[dict]:
    trades = (
        pnl_report.normalize_trades(_real_vwap_events(DAILY_TRADES_FETCH_LIMIT), "vwap")
        + pnl_report.normalize_trades(state_store.get_orb_signals(limit=DAILY_TRADES_FETCH_LIMIT), "orb")
        + pnl_report.normalize_trades(state_store.get_smc_signals(limit=DAILY_TRADES_FETCH_LIMIT), "smc")
        + pnl_report.normalize_trades(state_store.get_straddle_events(limit=DAILY_TRADES_FETCH_LIMIT), "straddle")
        + pnl_report.normalize_trades(state_store.get_credit_events(limit=DAILY_TRADES_FETCH_LIMIT), "credit")
    )
    today = ist_time.now_ist().date()
    return [t for t in trades if t["exit_time"].date() == today]


def _compute_daily_loss_limit_hit(kite) -> bool:
    try:
        margins = kite.margins("equity")
        available = margins.get("available", {}).get("live_balance", 0)
    except Exception:
        logger.exception("margins fetch failed - not pausing over a data gap")
        return False
    if available <= 0:
        return False
    todays_pnl = sum(t["pnl_inr"] for t in _todays_trades_combined())
    return todays_pnl <= -(available * RISK_CONTROL_DAILY_LOSS_LIMIT_PCT)


def daily_loss_limit_hit(kite) -> bool:
    """True once TODAY's combined REALIZED P&L (all four strategies, closed
    trades only - not live mark-to-market on whatever's still open, same
    "only count it once it's real" convention pnl_report already uses) has
    dropped below -RISK_CONTROL_DAILY_LOSS_LIMIT_PCT of available margin -
    see that config value's own comment for the reasoning. Cached for
    DAILY_LOSS_CHECK_TTL_SECONDS (see this module's own top comment) so
    this doesn't re-fetch margins + all four event collections on every
    tick of every strategy. Returns False (not paused) if margin data can't
    be resolved - a data gap should never silently block trading, the same
    convention vwap_strategy.compute_dynamic_lots' own fallback uses."""
    cached = _daily_loss_cache.get("result")
    if cached and time.time() - cached["fetched_at"] < DAILY_LOSS_CHECK_TTL_SECONDS:
        return cached["hit"]

    hit = _compute_daily_loss_limit_hit(kite)
    _daily_loss_cache["result"] = {"hit": hit, "fetched_at": time.time()}
    return hit
