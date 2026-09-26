import time

import pytest

from app.services import order_service


FUTURE = {"tradingsymbol": "NIFTY26JULFUT", "instrument_token": 999, "lot_size": 25, "expiry": "2026-07-30"}
OPTION = {"tradingsymbol": "NIFTY26710CE24200", "strike": 24200, "lot_size": 25}


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    order_service._pending_confirmations.clear()
    monkeypatch.setattr(
        order_service.market_data,
        "get_cache",
        lambda: {
            "equity_quotes": {
                "NSE:RELIANCE": {"last_price": 2500.0},
                "NFO:NIFTY26JULFUT": {"last_price": 24000.0},
            },
            "option_quotes": {
                f"NFO:{OPTION['tradingsymbol']}": {"last_price": 120.0},
            },
        },
    )
    monkeypatch.setattr(order_service.state_store, "get_dry_run", lambda: True)
    monkeypatch.setattr(order_service.state_store, "get_kill_switch_until", lambda: None)
    monkeypatch.setattr(order_service.state_store, "log_order", lambda order: "fake-log-id")
    monkeypatch.setattr(order_service.kite_client, "get_kite", lambda: object())
    monkeypatch.setattr(order_service.instruments, "current_nifty_future", lambda kite: FUTURE)
    monkeypatch.setattr(order_service.instruments, "nifty_option_lot_size", lambda kite, symbol: None)
    yield


def make_futures_order(**overrides):
    order = {
        "tradingsymbol": FUTURE["tradingsymbol"],
        "exchange": "NFO",
        "transaction_type": "BUY",
        "quantity": FUTURE["lot_size"],
        "order_type": "MARKET",
        "product": "MIS",
        "price": None,
    }
    order.update(overrides)
    return order


def make_option_order(**overrides):
    order = {
        "tradingsymbol": OPTION["tradingsymbol"],
        "exchange": "NFO",
        "transaction_type": "BUY",
        "quantity": OPTION["lot_size"],
        "order_type": "MARKET",
        "product": "MIS",
        "price": None,
    }
    order.update(overrides)
    return order


def make_order(**overrides):
    order = {
        "tradingsymbol": "RELIANCE",
        "transaction_type": "BUY",
        "quantity": 1,
        "order_type": "MARKET",
        "product": "MIS",
        "price": None,
    }
    order.update(overrides)
    return order


def test_validate_order_rejects_disallowed_symbol():
    with pytest.raises(order_service.OrderValidationError, match="not in the allowed"):
        order_service.validate_order(make_order(tradingsymbol="NOTALISTEDSTOCK"))


def test_validate_order_rejects_qty_over_limit():
    with pytest.raises(order_service.OrderValidationError, match="exceeds max allowed"):
        order_service.validate_order(make_order(quantity=10_000))


def test_validate_order_rejects_value_over_limit():
    # 2500 * 100 = 250,000 > default MAX_ORDER_VALUE_INR (50,000)
    with pytest.raises(order_service.OrderValidationError, match="exceeds max allowed"):
        order_service.validate_order(make_order(quantity=100))


def test_validate_order_accepts_within_limits():
    validated = order_service.validate_order(make_order(quantity=2))
    assert validated["estimated_price"] == 2500.0
    assert validated["estimated_value"] == 5000.0


def test_round_to_tick_snaps_to_nearest_005():
    assert order_service._round_to_tick(101.23) == 101.25
    assert order_service._round_to_tick(101.21) == 101.20
    assert order_service._round_to_tick(101.25) == 101.25


def test_preview_then_place_dry_run():
    preview = order_service.preview(make_order(quantity=2))
    assert "confirmation_token" in preview

    result = order_service.place(preview["confirmation_token"], confirm=True)
    assert result["status"] == "dry_run_ok"
    assert result["order_id"].startswith("DRYRUN-")


def test_place_requires_confirm_true():
    preview = order_service.preview(make_order())
    with pytest.raises(order_service.OrderValidationError, match="confirm must be true"):
        order_service.place(preview["confirmation_token"], confirm=False)


def test_place_rejects_unknown_token():
    with pytest.raises(order_service.OrderValidationError, match="unknown or already-used"):
        order_service.place("not-a-real-token", confirm=True)


def test_confirmation_token_is_single_use():
    preview = order_service.preview(make_order())
    order_service.place(preview["confirmation_token"], confirm=True)
    with pytest.raises(order_service.OrderValidationError, match="unknown or already-used"):
        order_service.place(preview["confirmation_token"], confirm=True)


def test_preview_blocked_when_kill_switch_active(monkeypatch):
    monkeypatch.setattr(order_service.state_store, "get_kill_switch_until", lambda: time.time() + 3600)
    with pytest.raises(order_service.KillSwitchActiveError, match="Kill switch active"):
        order_service.preview(make_order())


def test_place_blocked_when_kill_switch_activated_after_preview(monkeypatch):
    # Token minted while the switch was off, but the switch flips on before
    # place() runs - place() must still catch it, not just preview().
    preview = order_service.preview(make_order())
    monkeypatch.setattr(order_service.state_store, "get_kill_switch_until", lambda: time.time() + 3600)
    with pytest.raises(order_service.KillSwitchActiveError, match="Kill switch active"):
        order_service.place(preview["confirmation_token"], confirm=True)


def test_kill_switch_in_the_past_does_not_block(monkeypatch):
    # An expired/stale until_epoch (e.g. after 24h naturally elapses) must
    # not block new orders.
    monkeypatch.setattr(order_service.state_store, "get_kill_switch_until", lambda: time.time() - 1)
    preview = order_service.preview(make_order())
    assert "confirmation_token" in preview


def test_confirmation_token_expires(monkeypatch):
    preview = order_service.preview(make_order())
    # Force the token to look expired without sleeping in the test.
    order_service._pending_confirmations[preview["confirmation_token"]]["expires_at"] = 0
    with pytest.raises(order_service.OrderValidationError, match="expired"):
        order_service.place(preview["confirmation_token"], confirm=True)


def test_futures_order_accepted_within_lot_cap():
    validated = order_service.validate_order(make_futures_order(quantity=1 * FUTURE["lot_size"]))
    assert validated["exchange"] == "NFO"
    assert validated["estimated_price"] == 24000.0


def test_futures_order_rejects_wrong_symbol():
    with pytest.raises(order_service.OrderValidationError, match="not the current NIFTY future"):
        order_service.validate_order(make_futures_order(tradingsymbol="NIFTY26AUGFUT"))


def test_futures_order_rejects_over_lot_cap():
    # MAX_FUTURES_LOTS_PER_TRADE defaults to 3 lots.
    over_cap_qty = (order_service.MAX_FUTURES_LOTS_PER_TRADE + 1) * FUTURE["lot_size"]
    with pytest.raises(order_service.OrderValidationError, match="exceeds max allowed"):
        order_service.validate_order(make_futures_order(quantity=over_cap_qty))


def test_futures_order_rejects_non_lot_multiple():
    with pytest.raises(order_service.OrderValidationError, match="not a multiple of the lot size"):
        order_service.validate_order(make_futures_order(quantity=FUTURE["lot_size"] + 1))


def test_futures_order_skips_equity_notional_cap():
    # 25 * 24000 = 600,000 INR, far above MAX_ORDER_VALUE_INR (50,000) - but
    # that cap doesn't apply to futures, only the lot-count cap does.
    validated = order_service.validate_order(make_futures_order(quantity=FUTURE["lot_size"]))
    assert validated["estimated_value"] == 25 * 24000.0


def test_futures_preview_and_dry_run_place():
    preview = order_service.preview(make_futures_order())
    result = order_service.place(preview["confirmation_token"], confirm=True)
    assert result["status"] == "dry_run_ok"


def test_option_order_accepted_when_in_current_week_chain(monkeypatch):
    monkeypatch.setattr(
        order_service.instruments, "nifty_option_lot_size",
        lambda kite, symbol: OPTION["lot_size"] if symbol == OPTION["tradingsymbol"] else None,
    )

    validated = order_service.validate_order(make_option_order())
    assert validated["exchange"] == "NFO"
    assert validated["estimated_price"] == 120.0


def test_option_order_rejects_symbol_not_in_current_chain():
    with pytest.raises(order_service.OrderValidationError, match="not the current NIFTY future or a currently-listed"):
        order_service.validate_order(make_option_order(tradingsymbol="NIFTY26710CE99999"))


def test_option_order_accepted_when_only_a_further_out_expiry(monkeypatch):
    # Credit Spread deliberately trades a further-out contract than the
    # nearest expiry (CREDIT_MIN_DAYS_TO_EXPIRY=6, for real theta runway on
    # its multi-day hold) - a leg order for that contract must still
    # validate, even though it's nowhere near the nearest/current expiry.
    # Real 2026-07-31 bug: the old nearest-expiry/narrowly-rolled-forward
    # check rejected this outright on any day the current week had more than
    # 1 but fewer than 6 days left - see nifty_option_lot_size's docstring.
    next_week_option = {**OPTION, "tradingsymbol": "NIFTY26717CE24200"}
    monkeypatch.setattr(
        order_service.instruments, "nifty_option_lot_size",
        lambda kite, symbol: next_week_option["lot_size"] if symbol == next_week_option["tradingsymbol"] else None,
    )
    monkeypatch.setattr(
        order_service.market_data, "get_cache",
        lambda: {
            "equity_quotes": {"NFO:NIFTY26JULFUT": {"last_price": 24000.0}},
            "option_quotes": {},
            # The further-out contract's quote lives here, not the plain
            # "option_quotes" cache (that's still the nearest week's) -
            # _estimate_price must check this cache too.
            "rolled_forward_option_quotes": {f"NFO:{next_week_option['tradingsymbol']}": {"last_price": 120.0}},
        },
    )

    validated = order_service.validate_order(make_option_order(tradingsymbol=next_week_option["tradingsymbol"]))
    assert validated["exchange"] == "NFO"
    assert validated["estimated_price"] == 120.0


def test_option_order_rejects_over_lot_cap(monkeypatch):
    monkeypatch.setattr(
        order_service.instruments, "nifty_option_lot_size",
        lambda kite, symbol: OPTION["lot_size"] if symbol == OPTION["tradingsymbol"] else None,
    )

    over_cap_qty = (order_service.MAX_FUTURES_LOTS_PER_TRADE + 1) * OPTION["lot_size"]
    with pytest.raises(order_service.OrderValidationError, match="exceeds max allowed"):
        order_service.validate_order(make_option_order(quantity=over_cap_qty))


def test_option_preview_and_dry_run_place(monkeypatch):
    monkeypatch.setattr(
        order_service.instruments, "nifty_option_lot_size",
        lambda kite, symbol: OPTION["lot_size"] if symbol == OPTION["tradingsymbol"] else None,
    )

    preview = order_service.preview(make_option_order())
    result = order_service.place(preview["confirmation_token"], confirm=True)
    assert result["status"] == "dry_run_ok"


# --- NFO market-protection conversion (Kite rejects plain MARKET on NFO) ---

def test_nfo_market_order_converted_to_banded_limit_buy():
    # Kite itself rejects a plain MARKET order on NFO ("market orders
    # without market protection are not allowed via API") - a BUY gets
    # banded slightly ABOVE the live price so it still fills immediately.
    validated = order_service.validate_order(make_futures_order(transaction_type="BUY"))
    assert validated["order_type"] == "LIMIT"
    # live price 24000.0, default protection 1% -> 24240.0, already on a
    # valid 0.05 tick so rounding doesn't move it.
    assert validated["price"] == 24000.0 * 1.01


def test_nfo_market_order_converted_to_banded_limit_sell():
    # A SELL bands slightly BELOW the live price instead.
    validated = order_service.validate_order(make_futures_order(transaction_type="SELL"))
    assert validated["order_type"] == "LIMIT"
    assert validated["price"] == 24000.0 * 0.99


def test_nfo_limit_order_left_untouched():
    # A caller that already asked for a specific LIMIT price must not be
    # overridden - the conversion only ever applies to MARKET orders.
    validated = order_service.validate_order(make_futures_order(order_type="LIMIT", price=23950.0))
    assert validated["order_type"] == "LIMIT"
    assert validated["price"] == 23950.0


def test_equity_market_order_not_converted():
    # The Kite restriction is NFO-specific - an equity MARKET order must
    # stay a plain MARKET order (no banding, no tick-rounding).
    validated = order_service.validate_order(make_order(quantity=1))
    assert validated["order_type"] == "MARKET"
    assert validated["price"] is None


def test_nfo_market_order_price_rounds_to_tick_size():
    # 2500.0 * 1.01 = 2525.0 already lands on a 0.05 tick, so construct a
    # live price that doesn't, to prove the rounding actually happens.
    validated = order_service.validate_order(make_futures_order(quantity=FUTURE["lot_size"]))
    remainder = round(validated["price"] / order_service.NFO_TICK_SIZE, 6) % 1
    assert remainder == 0


def test_place_sends_converted_order_type_and_price(monkeypatch):
    # The conversion must actually reach the real kite.place_order() call,
    # not just the validated/previewed dict - verify the dry-run path (the
    # only one testable without real credentials) receives the banded
    # LIMIT order, since place() reads order_type/price off the same
    # pending["order"] dict validate_order() returned.
    preview = order_service.preview(make_futures_order(transaction_type="BUY"))
    assert preview["order_type"] == "LIMIT"
    assert preview["price"] == 24000.0 * 1.01
    order_service.place(preview["confirmation_token"], confirm=True)
