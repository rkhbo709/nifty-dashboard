from app.services import stoxkart_order_fill


def test_order_filled_true_when_status_complete(monkeypatch):
    monkeypatch.setattr(
        stoxkart_order_fill.stoxkart_client, "get",
        lambda path: [{"order_id": "ORD-1", "status": "COMPLETE"}],
    )
    assert stoxkart_order_fill.order_filled("ORD-1") is True


def test_order_filled_false_when_status_pending(monkeypatch):
    monkeypatch.setattr(
        stoxkart_order_fill.stoxkart_client, "get",
        lambda path: [{"order_id": "ORD-1", "status": "PENDING"}],
    )
    assert stoxkart_order_fill.order_filled("ORD-1") is False


def test_order_filled_false_when_order_not_in_book(monkeypatch):
    monkeypatch.setattr(stoxkart_order_fill.stoxkart_client, "get", lambda path: [])
    assert stoxkart_order_fill.order_filled("ORD-1") is False


def test_order_filled_false_when_book_fetch_raises(monkeypatch):
    def fake_get(path):
        raise RuntimeError("network error")

    monkeypatch.setattr(stoxkart_order_fill.stoxkart_client, "get", fake_get)
    assert stoxkart_order_fill.order_filled("ORD-1") is False


def test_order_filled_case_insensitive_status(monkeypatch):
    monkeypatch.setattr(
        stoxkart_order_fill.stoxkart_client, "get",
        lambda path: [{"order_id": "ORD-1", "status": "complete"}],
    )
    assert stoxkart_order_fill.order_filled("ORD-1") is True


def test_cancel_order_safe_calls_delete_with_variety_and_order_id(monkeypatch):
    captured = {}
    monkeypatch.setattr(stoxkart_order_fill.stoxkart_client, "delete", lambda path: captured.setdefault("path", path))
    stoxkart_order_fill.cancel_order_safe("ORD-1")
    assert captured["path"] == "/orders/normal/ORD-1"


def test_cancel_order_safe_swallows_exception(monkeypatch):
    def fake_delete(path):
        raise RuntimeError("already cancelled")

    monkeypatch.setattr(stoxkart_order_fill.stoxkart_client, "delete", fake_delete)
    stoxkart_order_fill.cancel_order_safe("ORD-1")  # must not raise


def test_wait_for_entry_fill_returns_true_as_soon_as_filled(monkeypatch):
    calls = []

    def fake_order_filled(order_id):
        calls.append(order_id)
        return len(calls) >= 2

    monkeypatch.setattr(stoxkart_order_fill, "order_filled", fake_order_filled)
    monkeypatch.setattr(stoxkart_order_fill.time, "sleep", lambda s: None)

    result = stoxkart_order_fill.wait_for_entry_fill("ORD-1", max_checks=5, check_interval_seconds=0)

    assert result is True
    assert len(calls) == 2


def test_wait_for_entry_fill_returns_false_after_max_checks(monkeypatch):
    monkeypatch.setattr(stoxkart_order_fill, "order_filled", lambda order_id: False)
    monkeypatch.setattr(stoxkart_order_fill.time, "sleep", lambda s: None)

    result = stoxkart_order_fill.wait_for_entry_fill("ORD-1", max_checks=3, check_interval_seconds=0)

    assert result is False
