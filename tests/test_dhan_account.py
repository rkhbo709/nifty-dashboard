from app.services import dhan_account


def test_get_positions_returns_list(monkeypatch):
    monkeypatch.setattr(dhan_account.dhan_client, "get", lambda path: [{"tradingSymbol": "NIFTY"}] if path == "/v2/positions" else None)
    assert dhan_account.get_positions() == [{"tradingSymbol": "NIFTY"}]


def test_get_positions_defaults_to_empty_list_when_none(monkeypatch):
    monkeypatch.setattr(dhan_account.dhan_client, "get", lambda path: None)
    assert dhan_account.get_positions() == []


def test_get_holdings_returns_list(monkeypatch):
    monkeypatch.setattr(dhan_account.dhan_client, "get", lambda path: [{"tradingSymbol": "HDFC"}] if path == "/v2/holdings" else None)
    assert dhan_account.get_holdings() == [{"tradingSymbol": "HDFC"}]


def test_get_funds_returns_dict(monkeypatch):
    monkeypatch.setattr(dhan_account.dhan_client, "get", lambda path: {"sodLimit": 1000} if path == "/v2/fundlimit" else None)
    assert dhan_account.get_funds() == {"sodLimit": 1000}


def test_get_funds_defaults_to_empty_dict_when_none(monkeypatch):
    monkeypatch.setattr(dhan_account.dhan_client, "get", lambda path: None)
    assert dhan_account.get_funds() == {}
