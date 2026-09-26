"""Single choke point for order placement. Every order - dry-run or live -
passes through validate_order() then preview()/place(). Safety properties:

- Hard sanity limits (config.py) are enforced in validate_order(), before a
  confirmation token is even issued.
- preview() -> place() is a mandatory two-step flow: you cannot place an
  order without first previewing it and getting a short-lived, single-use
  confirmation token back.
- The dry_run flag is read fresh from Firestore on every place() call, never
  cached, because a stale "false" read is the dangerous direction.
"""
import datetime
import secrets
import time
import uuid

from app import kite_client, state_store
from app.config import (
    ALLOWED_ORDER_SYMBOLS,
    MAX_FUTURES_LOTS_PER_TRADE,
    MAX_ORDER_QTY,
    MAX_ORDER_VALUE_INR,
    NFO_MARKET_PROTECTION_PCT,
    NFO_TICK_SIZE,
    ORDER_CONFIRM_TOKEN_TTL_SECONDS,
)
from app.services import instruments, market_data

# token -> {"order": {...}, "expires_at": float}. In-memory only: confirmation
# tokens are meant to live seconds, and max-instances=1 means there's only
# ever one process holding them.
_pending_confirmations: dict[str, dict] = {}


class OrderValidationError(ValueError):
    pass


class KillSwitchActiveError(OrderValidationError):
    pass


def _check_kill_switch() -> None:
    """Checked at both preview() and place() - not just preview() - so a
    confirmation token minted a few seconds before activation still gets
    blocked at place() rather than sneaking an order through during the
    token's short TTL window."""
    until = state_store.get_kill_switch_until()
    if until and time.time() < until:
        until_str = datetime.datetime.fromtimestamp(until).strftime("%Y-%m-%d %H:%M:%S")
        raise KillSwitchActiveError(f"Kill switch active until {until_str} - all orders are blocked")


def _estimate_price(tradingsymbol: str, order_type: str, price: float | None, exchange: str) -> float:
    if order_type == "LIMIT" and price:
        return price
    cache = market_data.get_cache()
    key = f"{exchange}:{tradingsymbol}"
    # Equities/index/future share one cache; the current week's option chain
    # (fetched for PCR) lives in a separate one; the rolled-forward expiry
    # any strategy near expiry may be trading (see OPTIONS_MIN_DAYS_TO_EXPIRY)
    # lives in a third. Credit Spread and Iron Condor each trade from their
    # OWN dedicated further-out-expiry caches (market_data.py's
    # credit_option_quotes/straddle_option_quotes) whenever their target
    # expiry differs from both of the above - missing these two here meant
    # every real Credit/Straddle order on such a day failed at submission
    # with "no live price available" even though the strategy had already
    # picked a valid, quoted contract (found 2026-08-24, after Credit Spread
    # entries were silently failing this way for a month).
    quote = (
        cache["equity_quotes"].get(key)
        or cache.get("option_quotes", {}).get(key)
        or cache.get("rolled_forward_option_quotes", {}).get(key)
        or cache.get("credit_option_quotes", {}).get(key)
        or cache.get("straddle_option_quotes", {}).get(key)
    )
    if quote:
        return quote["last_price"]
    raise OrderValidationError(
        f"No live price available for {tradingsymbol} to estimate order value"
    )


def _round_to_tick(price: float, tick_size: float = NFO_TICK_SIZE) -> float:
    return round(round(price / tick_size) * tick_size, 2)


def _validate_nfo_order(order: dict) -> dict:
    """Accepts the current NIFTY future, or ANY currently-listed real NIFTY
    option contract at any expiry (see instruments.nifty_option_lot_size) -
    all bounded by the same lot-count ceiling.

    Previously only recognized the current week's contract, or a next-week
    contract rolled forward within OPTIONS_MIN_DAYS_TO_EXPIRY (=1) day of the
    current week's own expiry - too narrow for Credit Spread, which
    deliberately trades a further-out contract (CREDIT_MIN_DAYS_TO_EXPIRY=6).
    On any day the current week had more than 1 but fewer than 6 days left,
    Credit's own genuinely-selected next-week contract fell in the gap
    between those two thresholds and got rejected outright - a real, live
    bug (found and fixed 2026-07-31) that likely blocked most of Credit's
    real orders, not just an occasional edge case."""
    symbol = order["tradingsymbol"]
    quantity = order["quantity"]

    kite = kite_client.get_kite()
    future = instruments.current_nifty_future(kite)

    if future and symbol == future["tradingsymbol"]:
        lot_size = future["lot_size"]
    else:
        lot_size = instruments.nifty_option_lot_size(kite, symbol)
        if lot_size is None:
            raise OrderValidationError(
                f"{symbol} is not the current NIFTY future or a currently-listed NIFTY option contract"
            )

    max_qty = MAX_FUTURES_LOTS_PER_TRADE * lot_size
    if quantity > max_qty:
        raise OrderValidationError(
            f"quantity {quantity} exceeds max allowed {max_qty} "
            f"({MAX_FUTURES_LOTS_PER_TRADE} lots of {lot_size})"
        )
    if quantity % lot_size != 0:
        raise OrderValidationError(f"quantity {quantity} is not a multiple of the lot size {lot_size}")

    # No notional-value cap here (unlike equities) - a single lot's notional
    # value (future or option) is inherently large/variable; the lot-count
    # cap above is the actual safety limit for this instrument class.
    return {}


def _validate_equity_order(order: dict) -> dict:
    symbol = order["tradingsymbol"]
    quantity = order["quantity"]

    if symbol not in ALLOWED_ORDER_SYMBOLS:
        raise OrderValidationError(f"{symbol} is not in the allowed symbol list")
    if quantity > MAX_ORDER_QTY:
        raise OrderValidationError(f"quantity {quantity} exceeds max allowed {MAX_ORDER_QTY}")

    return {}


def validate_order(order: dict) -> dict:
    symbol = order["tradingsymbol"]
    quantity = order["quantity"]
    order_type = order.get("order_type", "MARKET")
    price = order.get("price")
    exchange = order.get("exchange", "NSE")

    if order.get("transaction_type") not in ("BUY", "SELL"):
        raise OrderValidationError("transaction_type must be BUY or SELL")
    if quantity <= 0:
        raise OrderValidationError("quantity must be positive")
    if order_type == "LIMIT" and not price:
        raise OrderValidationError("price is required for LIMIT orders")

    if exchange == "NFO":
        _validate_nfo_order(order)
    else:
        _validate_equity_order(order)

    estimated_price = _estimate_price(symbol, order_type, price, exchange)
    estimated_value = estimated_price * quantity

    if exchange != "NFO" and estimated_value > MAX_ORDER_VALUE_INR:
        raise OrderValidationError(
            f"estimated order value Rs.{estimated_value:.2f} exceeds max allowed "
            f"Rs.{MAX_ORDER_VALUE_INR:.2f}"
        )

    # Kite rejects a plain MARKET order on NFO outright (see
    # NFO_MARKET_PROTECTION_PCT) - transparently place a LIMIT order banded
    # around the live price instead, at every call site, rather than
    # requiring every strategy to know about this. BUY bids slightly above
    # the live price, SELL offers slightly below it, so the order is still
    # near-certain to fill immediately at close to the live price.
    if exchange == "NFO" and order_type == "MARKET":
        band = estimated_price * NFO_MARKET_PROTECTION_PCT
        raw_price = estimated_price + band if order["transaction_type"] == "BUY" else estimated_price - band
        order_type = "LIMIT"
        price = _round_to_tick(raw_price)

    return {
        **order,
        "exchange": exchange,
        "order_type": order_type,
        "price": price,
        "estimated_price": estimated_price,
        "estimated_value": estimated_value,
    }


def preview(order: dict) -> dict:
    _check_kill_switch()
    validated = validate_order(order)
    token = secrets.token_urlsafe(24)
    _pending_confirmations[token] = {
        "order": validated,
        "expires_at": time.time() + ORDER_CONFIRM_TOKEN_TTL_SECONDS,
    }
    return {"confirmation_token": token, **validated}


def place(confirmation_token: str, confirm: bool) -> dict:
    _check_kill_switch()
    if not confirm:
        raise OrderValidationError("confirm must be true to place an order")

    pending = _pending_confirmations.pop(confirmation_token, None)
    if pending is None:
        raise OrderValidationError("unknown or already-used confirmation token")
    if time.time() > pending["expires_at"]:
        raise OrderValidationError("confirmation token expired, request a new preview")

    order = pending["order"]
    dry_run = state_store.get_dry_run()

    if dry_run:
        result = {"order_id": f"DRYRUN-{uuid.uuid4().hex[:10]}", "status": "dry_run_ok"}
    else:
        kite = kite_client.get_kite()
        real_order_id = kite.place_order(
            variety=kite.VARIETY_REGULAR,
            exchange=order.get("exchange", "NSE"),
            tradingsymbol=order["tradingsymbol"],
            transaction_type=order["transaction_type"],
            quantity=order["quantity"],
            order_type=order.get("order_type", "MARKET"),
            product=order.get("product", "MIS"),
            price=order.get("price"),
        )
        result = {"order_id": real_order_id, "status": "placed"}

    state_store.log_order({
        "mode": "dry" if dry_run else "live",
        "order": order,
        "result": result,
    })
    return result
