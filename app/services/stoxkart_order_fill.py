"""Stoxkart counterpart to app.services.order_fill - same fill-verification
requirement, for the same reason: app.services.stoxkart_order_service bands
every NFO order into a LIMIT around the live price, which can sit pending
indefinitely on an illiquid leg, and Stoxkart accepting an order only means
accepting it, never that it executed. See order_fill.py's own docstring for
the two real Kite incidents (a close silently never verified, an entry
recorded despite a margin-rejected order) this exact pattern exists to
prevent - there's no reason Stoxkart orders are immune to either.

UNVERIFIED as of 2026-09-02: every Stoxkart order placed so far has been a
dry_run simulation (see stoxkart_order_service) - /reports/order-book, the
only documented per-order status source (there's no single-order lookup,
only the full book), has never returned a real entry to check field names
against. The guesses below (order id under "order_id", status under
"status", a filled value of "COMPLETE" - matching both Kite's own
convention and Stoxkart's order-placement response's own "order_id" key) are
UNCONFIRMED. order_filled() logs the raw matched entry whenever the status
isn't a recognized "filled" value, specifically so the first real order this
runs against leaves a trail to check by hand - the same "log the raw
response once, then fix based on what's actually there" approach that
already caught three real Stoxkart bugs this session (the HMAC direction,
the callback param name, the missing X-Client-Id header)."""
import logging
import time

from app import stoxkart_client

logger = logging.getLogger(__name__)

ENTRY_FILL_MAX_CHECKS = 5
ENTRY_FILL_CHECK_INTERVAL_SECONDS = 1.0

# Kite's own status values plus the two other common conventions brokers use
# for "this leg is done" - tried as a set rather than a single guess, same
# reasoning as complete_login's access-token field-name fallback chain.
_FILLED_STATUS_VALUES = {"COMPLETE", "FILLED", "EXECUTED"}


def _find_order(order_id: str) -> dict | None:
    try:
        book = stoxkart_client.get("/reports/order-book") or []
    except Exception:
        logger.exception("stoxkart order-book fetch failed while checking order %s", order_id)
        return None
    return next((entry for entry in book if entry.get("order_id") == order_id), None)


def order_filled(order_id: str) -> bool:
    entry = _find_order(order_id)
    if entry is None:
        return False
    status = str(entry.get("status", "")).upper()
    if status not in _FILLED_STATUS_VALUES:
        logger.info(
            "stoxkart order %s has status %r, not a recognized filled value - raw order-book entry: %s",
            order_id, status, entry,
        )
    return status in _FILLED_STATUS_VALUES


def cancel_order_safe(order_id: str, variety: str = "normal") -> None:
    try:
        stoxkart_client.delete(f"/orders/{variety}/{order_id}")
    except Exception:
        logger.exception("stoxkart cancel_order failed for order %s", order_id)


def wait_for_entry_fill(
    order_id: str, max_checks: int = ENTRY_FILL_MAX_CHECKS,
    check_interval_seconds: float = ENTRY_FILL_CHECK_INTERVAL_SECONDS,
) -> bool:
    """Same bounded-poll shape and reasoning as order_fill.wait_for_entry_fill
    - an entry with no fill has no ongoing obligation, so a short bounded
    wait (then giving up and letting the caller cancel/unwind) is correct,
    unlike the exit side's must-eventually-resolve retry state machine
    below. Callers MUST cancel_order_safe() themselves on a False return -
    this only checks, never cancels."""
    for _ in range(max_checks):
        if order_filled(order_id):
            return True
        time.sleep(check_interval_seconds)
    return order_filled(order_id)
