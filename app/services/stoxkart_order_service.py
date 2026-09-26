"""Single choke point for Stoxkart order placement - same safety shape as
app.services.order_service (validate -> preview -> place, kill switch
checked at both, mandatory two-step confirmation token, dry_run read fresh
every call), deliberately NOT sharing that file's code: order_service.py is
hard-wired to Kite end to end (kite_client.get_kite(), kite.place_order()'s
Kite-native param shape) - reusing it here would mean either duplicating it
anyway behind a broker branch, or refactoring the live Kite order path to
take a broker adapter, which risks the working real-money path for no
benefit to it. A parallel file, mirroring the same safety pattern, is the
lower-risk choice - see the 2026-09-01 plan this was built from.

Stoxkart's real order shape (developers.stoxkart.com/api-documentation/
orders, not yet confirmed against a REAL placed order - everything else in
this integration needed a live check to get right, this almost certainly
will too) differs from Kite's in field names, not just endpoint:
- Orders reference an instrument "token" (numeric, from
  app.services.stoxkart_instruments), not a tradingsymbol.
- "action" (BUY/SELL), not "transaction_type".
- "product_type" (DELIVERY/INTRADAY/CARRYFORWARD/BO), not "product"
  (MIS/NRML/CNC) - CARRYFORWARD is the multi-day-hold equivalent of Kite's
  NRML, which is what a Credit Spread position (held overnight) needs.
- POST /orders/:variety (variety is a path segment: normal/amo/bo, not a
  body field) to place; DELETE /orders/:variety/:order_id to cancel.

Scoped to NFO only (options/futures) - nothing in this app trades Stoxkart
equities, so there's no equity order path here the way order_service.py
has one for Kite.
"""
import secrets
import time
import uuid

from app import state_store
from app.config import (
    STOXKART_MAX_LOTS_PER_TRADE,
    STOXKART_NFO_MARKET_PROTECTION_PCT,
    STOXKART_NFO_TICK_SIZE,
    STOXKART_ORDER_CONFIRM_TOKEN_TTL_SECONDS,
)
from app.services import stoxkart_instruments, stoxkart_market_data
from app import stoxkart_client

_pending_confirmations: dict[str, dict] = {}


class OrderValidationError(ValueError):
    pass


class KillSwitchActiveError(OrderValidationError):
    pass


def _check_kill_switch() -> None:
    """Reuses the SAME global kill switch as the Kite order path
    (state_store.get_kill_switch_until()), deliberately - a single "stop
    everything" control is safer during an incident than two switches
    someone could forget to hit both of."""
    until = state_store.get_kill_switch_until()
    if until and time.time() < until:
        raise KillSwitchActiveError(f"Kill switch active until {until} - all orders are blocked")


def _round_to_tick(price: float, tick_size: float = STOXKART_NFO_TICK_SIZE) -> float:
    return round(round(price / tick_size) * tick_size, 2)


def _estimate_price(token: str, order_type: str, price: float | None) -> float:
    if order_type == "LIMIT" and price:
        return price
    cache = stoxkart_market_data.get_cache()
    quote = cache["credit_option_quotes"].get(f"NFO:{token}")
    if quote:
        return quote["last_price"]
    raise OrderValidationError(f"No live Stoxkart price available for token {token} to estimate order value")


def _lot_size_for_token(token: str) -> int | None:
    future = stoxkart_instruments.current_nifty_future()
    if future and token == future["token"]:
        return future["lot_size"]
    return stoxkart_instruments.nifty_option_lot_size(token)


def validate_order(order: dict) -> dict:
    token = order["token"]
    quantity = order["quantity"]
    order_type = order.get("order_type", "MARKET")
    price = order.get("price")
    product_type = order.get("product_type", "CARRYFORWARD")

    if order.get("exchange") != "NFO":
        raise OrderValidationError("stoxkart_order_service only supports NFO orders")
    if order.get("action") not in ("BUY", "SELL"):
        raise OrderValidationError("action must be BUY or SELL")
    if quantity <= 0:
        raise OrderValidationError("quantity must be positive")
    if order_type == "LIMIT" and not price:
        raise OrderValidationError("price is required for LIMIT orders")

    lot_size = _lot_size_for_token(token)
    if lot_size is None:
        raise OrderValidationError(f"{token} is not the current NIFTY future or a currently-listed NIFTY option contract")

    max_qty = STOXKART_MAX_LOTS_PER_TRADE * lot_size
    if quantity > max_qty:
        raise OrderValidationError(
            f"quantity {quantity} exceeds max allowed {max_qty} ({STOXKART_MAX_LOTS_PER_TRADE} lots of {lot_size})"
        )
    if quantity % lot_size != 0:
        raise OrderValidationError(f"quantity {quantity} is not a multiple of the lot size {lot_size}")

    estimated_price = _estimate_price(token, order_type, price)
    estimated_value = estimated_price * quantity

    # Same "Kite rejects a plain MARKET order on NFO" reasoning as
    # order_service.validate_order - unverified for Stoxkart specifically
    # (see module docstring), applied defensively on the same assumption
    # until a real order proves or disproves it.
    if order_type == "MARKET":
        band = estimated_price * STOXKART_NFO_MARKET_PROTECTION_PCT
        raw_price = estimated_price + band if order["action"] == "BUY" else estimated_price - band
        order_type = "LIMIT"
        price = _round_to_tick(raw_price)

    return {
        **order,
        "exchange": "NFO",
        "order_type": order_type,
        "product_type": product_type,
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
        "expires_at": time.time() + STOXKART_ORDER_CONFIRM_TOKEN_TTL_SECONDS,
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
    dry_run = state_store.get_stoxkart_dry_run()

    if dry_run:
        result = {"order_id": f"DRYRUN-{uuid.uuid4().hex[:10]}", "status": "dry_run_ok"}
    else:
        # Confirmed live 2026-09-10 against a real (rejected-for-a-different-
        # reason) request: the short field set alone gets "Invalid
        # parameters" - Stoxkart's real /orders/normal wants every field the
        # reference SDK's placeOrder() sends (disclose_quantity, trigger_
        # price, square_off, stop_loss, trailing_stop_loss, validity,
        # validity_date, tag), even when not applicable to a plain market/
        # limit order, AND wants quantity/price/trigger_price as STRINGS,
        # not numbers - every other numeric-looking field this API returns
        # (lot_size, strike_price, tick_size) is also a string, so this
        # matches that same convention on the way in, not just out. Getting
        # this far in body-shape validation surfaced a SEPARATE real
        # blocker next: "invalid ip" - order placement needs the server's
        # outbound IP explicitly whitelisted on Stoxkart's side, which
        # login/quotes apparently don't require. Still unconfirmed: the
        # exact accepted "validity" value (guessed "DAY") and whether this
        # body shape is fully correct once past the IP block - only a real
        # accepted order proves that.
        response = stoxkart_client.post("/orders/normal", {
            "action": order["action"],
            "exchange": "NFO",
            "token": order["token"],
            "order_type": order["order_type"],
            "product_type": order["product_type"],
            "quantity": str(order["quantity"]),
            "disclose_quantity": "0",
            "price": str(order["price"]),
            "trigger_price": "0",
            "square_off": "0",
            "stop_loss": "0",
            "trailing_stop_loss": "0",
            "validity": "DAY",
            "validity_date": "",
            "tag": "",
        })
        result = {"order_id": response.get("order_id"), "status": "placed"}

    state_store.log_stoxkart_order({
        "mode": "dry" if dry_run else "live",
        "order": order,
        "result": result,
    })
    return result


def cancel_order(order_id: str, variety: str = "normal") -> dict:
    return stoxkart_client.delete(f"/orders/{variety}/{order_id}")
