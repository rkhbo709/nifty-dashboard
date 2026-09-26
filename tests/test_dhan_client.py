import base64
import json
import time

from app import dhan_client


class _FakeResp:
    def __init__(self, json_data, status_ok=True):
        self._json = json_data
        self._status_ok = status_ok

    def raise_for_status(self):
        if not self._status_ok:
            raise RuntimeError("http error")

    def json(self):
        return self._json


def _reset_client():
    dhan_client._access_token = None
    dhan_client._client_id = None
    dhan_client._loaded = False


def _make_jwt(exp):
    header = base64.urlsafe_b64encode(b'{"typ":"JWT"}').rstrip(b"=").decode()
    payload = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).rstrip(b"=").decode()
    return f"{header}.{payload}.signature"


# --- _decode_jwt_exp ---

def test_decode_jwt_exp_reads_real_exp_claim():
    token = _make_jwt(1234567890)
    assert dhan_client._decode_jwt_exp(token) == 1234567890


def test_decode_jwt_exp_returns_none_for_malformed_token():
    assert dhan_client._decode_jwt_exp("not-a-jwt") is None
    assert dhan_client._decode_jwt_exp("only.two") is None


# --- save_credentials ---

def test_save_credentials_stores_and_updates_in_memory(monkeypatch):
    _reset_client()
    saved = []
    monkeypatch.setattr(dhan_client.state_store, "save_dhan_token", lambda token, client_id: saved.append((token, client_id)))

    dhan_client.save_credentials("tok-123", "1100416599")

    assert saved == [("tok-123", "1100416599")]
    assert dhan_client.get_access_token() == "tok-123"
    assert dhan_client.get_client_id() == "1100416599"


# --- is_authenticated ---

def test_is_authenticated_false_when_no_stored_token(monkeypatch):
    _reset_client()
    monkeypatch.setattr(dhan_client.state_store, "get_dhan_token", lambda: None)
    assert dhan_client.is_authenticated() is False


def test_is_authenticated_true_when_token_not_expired(monkeypatch):
    _reset_client()
    token = _make_jwt(int(time.time()) + 3600)
    monkeypatch.setattr(dhan_client.state_store, "get_dhan_token", lambda: {"access_token": token, "client_id": "123"})
    assert dhan_client.is_authenticated() is True


def test_is_authenticated_false_when_token_expired(monkeypatch):
    _reset_client()
    token = _make_jwt(int(time.time()) - 3600)
    monkeypatch.setattr(dhan_client.state_store, "get_dhan_token", lambda: {"access_token": token, "client_id": "123"})
    assert dhan_client.is_authenticated() is False


def test_is_authenticated_true_when_exp_unparseable(monkeypatch):
    _reset_client()
    monkeypatch.setattr(dhan_client.state_store, "get_dhan_token", lambda: {"access_token": "not-a-jwt", "client_id": "123"})
    assert dhan_client.is_authenticated() is True


# --- get ---

def test_get_returns_parsed_json(monkeypatch):
    _reset_client()
    dhan_client._access_token = "tok"
    dhan_client._client_id = "123"
    dhan_client._loaded = True

    captured = {}

    def fake_get(url, headers, timeout):
        captured["url"] = url
        captured["headers"] = headers
        return _FakeResp([{"tradingSymbol": "NIFTY"}])

    monkeypatch.setattr(dhan_client.requests, "get", fake_get)

    result = dhan_client.get("/v2/positions")

    assert result == [{"tradingSymbol": "NIFTY"}]
    assert captured["url"] == f"{dhan_client.DHAN_API_BASE}/v2/positions"
    assert captured["headers"]["access-token"] == "tok"
    assert captured["headers"]["client-id"] == "123"


def test_get_raises_on_http_error(monkeypatch):
    monkeypatch.setattr(dhan_client.requests, "get", lambda url, headers, timeout: _FakeResp({}, status_ok=False))
    try:
        dhan_client.get("/v2/positions")
        assert False, "expected RuntimeError"
    except RuntimeError:
        pass
