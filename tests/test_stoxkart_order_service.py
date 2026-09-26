import time

import pytest

from app.services import stoxkart_order_service


FUTURE = {"token": "999", "symbol_description": "NIFTY26SEPFUT", "lot_size": 65, "expiry": "2026-09-29"}
OPTION_TOKEN = "46967"
OPTION_LOT_SIZE = 65


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    stoxkart_order_service._pending_confirmations.clear()
    monkeypatch.setattr(
        stoxkart_order_service.stoxkart_market_data,
        "get_cache",
        lambda: {"credit_option_quotes": {f"NFO:{OPTION_TOKEN}": {"last_price": 120.0}}},
    )
    monkeypatch.setattr(stoxkart_order_service.state_store, "get_stoxkart_dry_run", lambda: True)
    monkeypatch.setattr(stoxkart_order_service.state_store, "get_kill_switch_until", lambda: None)
    monkeypatch.setattr(stoxkart_order_service.state_store, "log_stoxkart_order", lambda order: "fake-log-id")
    monkeypatch.setattr(stoxkart_order_service.stoxkart_instruments, "current_nifty_future", lambda: FUTURE)
    monkeypatch.setattr(stoxkart_order_service.stoxkart_instruments, "nifty_option_lot_size", lambda token: None)
    yield


def make_option_order(**overrides):
    order = {
        "token": OPTION_TOKEN,
        "exchange": "NFO",
        "action": "SELL",
        "quantity": OPTION_LOT_SIZE,
        "order_type": "MARKET",
    }
    order.update(overrides)
    return order


# --- validate_order ---

def test_validate_order_rejects_non_nfo_exchange():
    with pytest.raises(stoxkart_order_service.OrderValidationError, match="only supports NFO"):
        stoxkart_order_service.validate_order(make_option_order(exchange="NSE"))


def test_validate_order_rejects_bad_action():
    with pytest.raises(stoxkart_order_service.OrderValidationError, match="action must be"):
        stoxkart_order_service.validate_order(make_option_order(action="HOLD"))


def test_validate_order_rejects_non_positive_quantity():
    with pytest.raises(stoxkart_order_service.OrderValidationError, match="positive"):
        stoxkart_order_service.validate_order(make_option_order(quantity=0))


def test_validate_order_rejects_limit_without_price():
    with pytest.raises(stoxkart_order_service.OrderValidationError, match="price is required"):
        stoxkart_order_service.validate_order(make_option_order(order_type="LIMIT"))


def test_validate_order_rejects_unknown_token(monkeypatch):
    monkeypatch.setattr(stoxkart_order_service.stoxkart_instruments, "nifty_option_lot_size", lambda token: None)
    with pytest.raises(stoxkart_order_service.OrderValidationError, match="not the current NIFTY future"):
        stoxkart_order_service.validate_order(make_option_order(token="does-not-exist"))


def test_validate_order_rejects_quantity_exceeding_max_lots(monkeypatch):
    monkeypatch.setattr(stoxkart_order_service.stoxkart_instruments, "nifty_option_lot_size", lambda token: OPTION_LOT_SIZE)
    monkeypatch.setattr(stoxkart_order_service, "STOXKART_MAX_LOTS_PER_TRADE", 1)
    with pytest.raises(stoxkart_order_service.OrderValidationError, match="exceeds max allowed"):
        stoxkart_order_service.validate_order(make_option_order(quantity=OPTION_LOT_SIZE * 2))


def test_validate_order_rejects_quantity_not_multiple_of_lot_size(monkeypatch):
    monkeypatch.setattr(stoxkart_order_service.stoxkart_instruments, "nifty_option_lot_size", lambda token: OPTION_LOT_SIZE)
    monkeypatch.setattr(stoxkart_order_service, "STOXKART_MAX_LOTS_PER_TRADE", 3)
    with pytest.raises(stoxkart_order_service.OrderValidationError, match="not a multiple"):
        stoxkart_order_service.validate_order(make_option_order(quantity=OPTION_LOT_SIZE + 1))


def test_validate_order_bands_market_sell_below_estimated_price(monkeypatch):
    monkeypatch.setattr(stoxkart_order_service.stoxkart_instruments, "nifty_option_lot_size", lambda token: OPTION_LOT_SIZE)
    validated = stoxkart_order_service.validate_order(make_option_order(action="SELL"))
    assert validated["order_type"] == "LIMIT"
    assert validated["price"] < 120.0
    assert validated["estimated_price"] == 120.0
    assert validated["product_type"] == "CARRYFORWARD"


def test_validate_order_bands_market_buy_above_estimated_price(monkeypatch):
    monkeypatch.setattr(stoxkart_order_service.stoxkart_instruments, "nifty_option_lot_size", lambda token: OPTION_LOT_SIZE)
    validated = stoxkart_order_service.validate_order(make_option_order(action="BUY"))
    assert validated["price"] > 120.0


def test_validate_order_uses_future_lot_size_when_token_matches_current_future(monkeypatch):
    monkeypatch.setattr(
        stoxkart_order_service.stoxkart_market_data,
        "get_cache",
        lambda: {"credit_option_quotes": {f"NFO:{FUTURE['token']}": {"last_price": 24000.0}}},
    )
    order = make_option_order(token=FUTURE["token"], quantity=FUTURE["lot_size"], action="BUY")
    validated = stoxkart_order_service.validate_order(order)
    assert validated["estimated_price"] == 24000.0  # resolved without raising - future lot size path taken


def test_validate_order_raises_when_no_live_quote(monkeypatch):
    monkeypatch.setattr(stoxkart_order_service.stoxkart_instruments, "nifty_option_lot_size", lambda token: OPTION_LOT_SIZE)
    monkeypatch.setattr(stoxkart_order_service.stoxkart_market_data, "get_cache", lambda: {"credit_option_quotes": {}})
    with pytest.raises(stoxkart_order_service.OrderValidationError, match="No live Stoxkart price"):
        stoxkart_order_service.validate_order(make_option_order())


# --- preview / place ---

def test_preview_returns_confirmation_token(monkeypatch):
    monkeypatch.setattr(stoxkart_order_service.stoxkart_instruments, "nifty_option_lot_size", lambda token: OPTION_LOT_SIZE)
    result = stoxkart_order_service.preview(make_option_order())
    assert "confirmation_token" in result
    assert result["confirmation_token"] in stoxkart_order_service._pending_confirmations


def test_preview_blocked_by_kill_switch(monkeypatch):
    monkeypatch.setattr(stoxkart_order_service.state_store, "get_kill_switch_until", lambda: time.time() + 100)
    with pytest.raises(stoxkart_order_service.KillSwitchActiveError):
        stoxkart_order_service.preview(make_option_order())


def test_place_requires_confirm_true(monkeypatch):
    monkeypatch.setattr(stoxkart_order_service.stoxkart_instruments, "nifty_option_lot_size", lambda token: OPTION_LOT_SIZE)
    preview = stoxkart_order_service.preview(make_option_order())
    with pytest.raises(stoxkart_order_service.OrderValidationError, match="confirm must be true"):
        stoxkart_order_service.place(preview["confirmation_token"], confirm=False)


def test_place_rejects_unknown_token():
    with pytest.raises(stoxkart_order_service.OrderValidationError, match="unknown or already-used"):
        stoxkart_order_service.place("nonexistent-token", confirm=True)


def test_place_rejects_expired_token(monkeypatch):
    monkeypatch.setattr(stoxkart_order_service.stoxkart_instruments, "nifty_option_lot_size", lambda token: OPTION_LOT_SIZE)
    preview = stoxkart_order_service.preview(make_option_order())
    stoxkart_order_service._pending_confirmations[preview["confirmation_token"]]["expires_at"] = time.time() - 1
    with pytest.raises(stoxkart_order_service.OrderValidationError, match="expired"):
        stoxkart_order_service.place(preview["confirmation_token"], confirm=True)


def test_place_dry_run_never_calls_real_api(monkeypatch):
    monkeypatch.setattr(stoxkart_order_service.stoxkart_instruments, "nifty_option_lot_size", lambda token: OPTION_LOT_SIZE)
    called = []
    monkeypatch.setattr(stoxkart_order_service.stoxkart_client, "post", lambda path, body: called.append((path, body)))

    preview = stoxkart_order_service.preview(make_option_order())
    result = stoxkart_order_service.place(preview["confirmation_token"], confirm=True)

    assert called == []
    assert result["status"] == "dry_run_ok"
    assert result["order_id"].startswith("DRYRUN-")


def test_place_live_calls_real_order_endpoint(monkeypatch):
    monkeypatch.setattr(stoxkart_order_service.stoxkart_instruments, "nifty_option_lot_size", lambda token: OPTION_LOT_SIZE)
    monkeypatch.setattr(stoxkart_order_service.state_store, "get_stoxkart_dry_run", lambda: False)
    captured = {}

    def fake_post(path, body):
        captured["path"] = path
        captured["body"] = body
        return {"order_id": "NXDAG00003H1", "message": "Order Submitted"}

    monkeypatch.setattr(stoxkart_order_service.stoxkart_client, "post", fake_post)

    preview = stoxkart_order_service.preview(make_option_order(action="SELL"))
    result = stoxkart_order_service.place(preview["confirmation_token"], confirm=True)

    assert captured["path"] == "/orders/normal"
    assert captured["body"]["action"] == "SELL"
    assert captured["body"]["token"] == OPTION_TOKEN
    assert captured["body"]["exchange"] == "NFO"
    assert captured["body"]["product_type"] == "CARRYFORWARD"
    # Confirmed live 2026-09-10: quantity/price must be strings, and every
    # field the reference SDK's placeOrder() sends must be present even
    # when not applicable - see place()'s own comment.
    assert captured["body"]["quantity"] == str(OPTION_LOT_SIZE)
    assert isinstance(captured["body"]["price"], str)
    assert captured["body"]["disclose_quantity"] == "0"
    assert captured["body"]["trigger_price"] == "0"
    assert captured["body"]["square_off"] == "0"
    assert captured["body"]["stop_loss"] == "0"
    assert captured["body"]["trailing_stop_loss"] == "0"
    assert captured["body"]["validity"] == "DAY"
    assert result == {"order_id": "NXDAG00003H1", "status": "placed"}


def test_place_blocked_by_kill_switch_even_with_valid_token(monkeypatch):
    monkeypatch.setattr(stoxkart_order_service.stoxkart_instruments, "nifty_option_lot_size", lambda token: OPTION_LOT_SIZE)
    preview = stoxkart_order_service.preview(make_option_order())
    monkeypatch.setattr(stoxkart_order_service.state_store, "get_kill_switch_until", lambda: time.time() + 100)
    with pytest.raises(stoxkart_order_service.KillSwitchActiveError):
        stoxkart_order_service.place(preview["confirmation_token"], confirm=True)


# --- cancel_order ---

def test_cancel_order_calls_delete_with_variety_and_order_id(monkeypatch):
    captured = {}
    monkeypatch.setattr(stoxkart_order_service.stoxkart_client, "delete", lambda path: captured.setdefault("path", path))
    stoxkart_order_service.cancel_order("NXDAG00003H1")
    assert captured["path"] == "/orders/normal/NXDAG00003H1"
