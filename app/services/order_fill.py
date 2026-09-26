"""Shared helpers for verifying a placed order actually FILLED before a
position is treated as closed.

Every strategy that closes a real position (vwap_strategy, orb_strategy,
smc_strategy, straddle_strategy) buys/sells NFO options, which
app.services.order_service transparently converts from a requested MARKET
order into a LIMIT order banded around the live price (see
NFO_MARKET_PROTECTION_PCT there). A LIMIT order can sit pending/unfilled
indefinitely if it doesn't cross the spread - especially for an illiquid
far-OTM leg. kite.place_order() (and therefore order_service.place())
returning successfully only means Kite ACCEPTED the order, never that it
executed.

A real incident: straddle_strategy assumed "order placed" meant "position
closed" and, since the closing orders never actually filled, kept
re-evaluating the position as still open and blindly resubmitting a fresh
close every tick - about 25 times over 10 minutes. These two functions are
the fill-verification primitive that fix requires, reused by every
strategy's own attempt_close/finalize_close retry state machine so a
position is never marked closed - and never silently abandoned - based on
placement alone.

A second, real 2026-07-22 incident showed the same gap on the OPENING side:
smc_strategy._enter_position recorded a position as soon as Kite ACCEPTED
the entry order, never checking whether it actually filled - the order was
CANCELLED (a margin rejection, Straddle already had capital locked up), so
the strategy believed it held a real short PE that didn't exist in the
account at all. wait_for_entry_fill below is that same fill-verification
requirement applied to entries - VWAP/ORB/SMC's own _enter_position calls
it right after placing, before ever calling add_*_position."""
import logging
import time

logger = logging.getLogger(__name__)

ENTRY_FILL_MAX_CHECKS = 5
ENTRY_FILL_CHECK_INTERVAL_SECONDS = 1.0


def order_filled(kite, order_id: str) -> bool:
    try:
        history = kite.order_history(order_id)
        return bool(history) and history[-1].get("status") == "COMPLETE"
    except Exception:
        logger.exception("order_history check failed for order %s", order_id)
        return False


def cancel_order_safe(kite, order_id: str) -> None:
    try:
        kite.cancel_order(variety=kite.VARIETY_REGULAR, order_id=order_id)
    except Exception:
        logger.exception("cancel_order failed for order %s", order_id)


def wait_for_entry_fill(
    kite, order_id: str, max_checks: int = ENTRY_FILL_MAX_CHECKS,
    check_interval_seconds: float = ENTRY_FILL_CHECK_INTERVAL_SECONDS,
) -> bool:
    """Bounded, blocking poll for a just-placed ENTRY order to fill -
    deliberately a different shape from the exit side's cross-tick
    pending_close retry state machine. An exit MUST eventually resolve (a
    real held position can't just be abandoned), which is why that side
    retries indefinitely across ticks up to a manual-intervention cutoff. An
    entry has no such obligation: if it doesn't fill, the correct outcome is
    simply "this signal's trade didn't happen" - the strategy looks for the
    next signal on a later tick regardless. That makes a short bounded wait
    safe and far simpler than replicating the full pending-state machine for
    something with no ongoing obligation to complete. order_service bands
    NFO orders as a tight LIMIT around the live price (see this module's own
    top docstring) - for a liquid strike in the delta band this actually
    trades in, a real fill lands within a second or two if it's going to
    happen at all; ENTRY_FILL_MAX_CHECKS x ENTRY_FILL_CHECK_INTERVAL_SECONDS
    gives it a few seconds of margin before giving up. Callers MUST
    cancel_order_safe() the order themselves if this returns False - it only
    checks, it never cancels, since only the caller knows whether it's
    already holding a reference to retry with."""
    for _ in range(max_checks):
        if order_filled(kite, order_id):
            return True
        time.sleep(check_interval_seconds)
    return order_filled(kite, order_id)
