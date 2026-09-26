from app.services import stoxkart_account


def test_get_positions_returns_list(monkeypatch):
    monkeypatch.setattr(stoxkart_account.stoxkart_client, "get", lambda path: [{"token": "1"}] if path == "/portfolio/positions" else None)
    assert stoxkart_account.get_positions() == [{"token": "1"}]


def test_get_positions_defaults_to_empty_list_when_none(monkeypatch):
    monkeypatch.setattr(stoxkart_account.stoxkart_client, "get", lambda path: None)
    assert stoxkart_account.get_positions() == []


def test_get_holdings_returns_list(monkeypatch):
    monkeypatch.setattr(stoxkart_account.stoxkart_client, "get", lambda path: [{"symbol": "X"}] if path == "/portfolio/holdings" else None)
    assert stoxkart_account.get_holdings() == [{"symbol": "X"}]


def test_get_funds_returns_dict(monkeypatch):
    monkeypatch.setattr(stoxkart_account.stoxkart_client, "get", lambda path: {"net": "100"} if path == "/funds" else None)
    assert stoxkart_account.get_funds() == {"net": "100"}


def test_get_funds_defaults_to_empty_dict_when_none(monkeypatch):
    monkeypatch.setattr(stoxkart_account.stoxkart_client, "get", lambda path: None)
    assert stoxkart_account.get_funds() == {}
