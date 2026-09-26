import datetime
import hashlib
import hmac

from app import stoxkart_client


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
    stoxkart_client._access_token = None
    stoxkart_client._request_token = None
    stoxkart_client._client_id = None
    stoxkart_client._loaded_for_date = None


# --- login_url ---

def test_login_url_includes_api_key(monkeypatch):
    monkeypatch.setattr(stoxkart_client, "STOXKART_API_KEY", "test-key")
    assert stoxkart_client.login_url() == f"{stoxkart_client.STOXKART_LOGIN_URL}?api_key=test-key"


# --- complete_login: signature ---

def test_complete_login_signature_keyed_by_apikey_plus_reqtoken_over_secret(monkeypatch):
    # Matches Stoxkart's own reference SDK: hmac.new(key=api_key+req_token,
    # msg=api_secret) - NOT the reverse (key=api_secret, msg=api_key+
    # req_token), which was the bug here before 2026-08-25.
    _reset_client()
    monkeypatch.setattr(stoxkart_client, "STOXKART_API_KEY", "test-key")
    monkeypatch.setattr(stoxkart_client, "STOXKART_API_SECRET", "test-secret")
    monkeypatch.setattr(stoxkart_client.ist_time, "now_ist", lambda: datetime.datetime(2026, 8, 1, 10, 0))
    monkeypatch.setattr(stoxkart_client.state_store, "save_stoxkart_token", lambda token, request_token, client_id, date: None)

    captured = {}

    def fake_post(url, json, headers, timeout):
        captured["json"] = json
        return _FakeResp({"status": "success", "data": {"access_token": "tok"}})

    monkeypatch.setattr(stoxkart_client.requests, "post", fake_post)

    stoxkart_client.complete_login("req-token-abc", "client-abc")

    expected_signature = hmac.new(
        b"test-keyreq-token-abc", b"test-secret", hashlib.sha256,
    ).hexdigest()
    assert captured["json"]["signature"] == expected_signature


# --- complete_login ---

def test_complete_login_stores_access_token(monkeypatch):
    _reset_client()
    monkeypatch.setattr(stoxkart_client, "STOXKART_API_KEY", "test-key")
    monkeypatch.setattr(stoxkart_client, "STOXKART_API_SECRET", "test-secret")
    monkeypatch.setattr(stoxkart_client.ist_time, "now_ist", lambda: datetime.datetime(2026, 8, 1, 10, 0))

    saved = []
    monkeypatch.setattr(
        stoxkart_client.state_store, "save_stoxkart_token",
        lambda token, request_token, client_id, date: saved.append((token, request_token, client_id, date)),
    )
    monkeypatch.setattr(
        stoxkart_client.requests, "post",
        lambda url, json, headers, timeout: _FakeResp({"status": "success", "data": {"access_token": "real-token-123"}}),
    )

    stoxkart_client.complete_login("req-token-abc", "client-abc")

    assert saved == [("real-token-123", "req-token-abc", "client-abc", "2026-08-01")]
    assert stoxkart_client.get_access_token() == "real-token-123"
    assert stoxkart_client.get_request_token() == "req-token-abc"
    assert stoxkart_client.get_client_id() == "client-abc"


def test_complete_login_falls_back_to_token_field(monkeypatch):
    _reset_client()
    monkeypatch.setattr(stoxkart_client, "STOXKART_API_KEY", "test-key")
    monkeypatch.setattr(stoxkart_client, "STOXKART_API_SECRET", "test-secret")
    monkeypatch.setattr(stoxkart_client.ist_time, "now_ist", lambda: datetime.datetime(2026, 8, 1, 10, 0))
    monkeypatch.setattr(stoxkart_client.state_store, "save_stoxkart_token", lambda token, request_token, client_id, date: None)
    monkeypatch.setattr(
        stoxkart_client.requests, "post",
        lambda url, json, headers, timeout: _FakeResp({"status": "success", "data": {"token": "fallback-token"}}),
    )

    stoxkart_client.complete_login("req-token-abc", "client-abc")

    assert stoxkart_client.get_access_token() == "fallback-token"


def test_complete_login_falls_back_to_request_token_field(monkeypatch):
    # Stoxkart's own reference SDK reads the /auth/token response's access
    # token from data["data"]["request_token"] - a third name, tried last.
    _reset_client()
    monkeypatch.setattr(stoxkart_client, "STOXKART_API_KEY", "test-key")
    monkeypatch.setattr(stoxkart_client, "STOXKART_API_SECRET", "test-secret")
    monkeypatch.setattr(stoxkart_client.ist_time, "now_ist", lambda: datetime.datetime(2026, 8, 1, 10, 0))
    monkeypatch.setattr(stoxkart_client.state_store, "save_stoxkart_token", lambda token, request_token, client_id, date: None)
    monkeypatch.setattr(
        stoxkart_client.requests, "post",
        lambda url, json, headers, timeout: _FakeResp({"status": "success", "data": {"request_token": "session-request-token"}}),
    )

    stoxkart_client.complete_login("req-token-abc", "client-abc")

    assert stoxkart_client.get_access_token() == "session-request-token"


def test_complete_login_raises_on_failed_status(monkeypatch):
    monkeypatch.setattr(stoxkart_client, "STOXKART_API_KEY", "test-key")
    monkeypatch.setattr(stoxkart_client, "STOXKART_API_SECRET", "test-secret")
    monkeypatch.setattr(
        stoxkart_client.requests, "post",
        lambda url, json, headers, timeout: _FakeResp({"status": "failed", "message": "Incorrect Client ID or Password"}),
    )

    try:
        stoxkart_client.complete_login("req-token-abc", "client-abc")
        assert False, "expected RuntimeError"
    except RuntimeError as e:
        assert "token exchange failed" in str(e)


def test_complete_login_raises_when_no_recognizable_token_field(monkeypatch):
    monkeypatch.setattr(stoxkart_client, "STOXKART_API_KEY", "test-key")
    monkeypatch.setattr(stoxkart_client, "STOXKART_API_SECRET", "test-secret")
    monkeypatch.setattr(
        stoxkart_client.requests, "post",
        lambda url, json, headers, timeout: _FakeResp({"status": "success", "data": {"something_else": "x"}}),
    )

    try:
        stoxkart_client.complete_login("req-token-abc", "client-abc")
        assert False, "expected RuntimeError"
    except RuntimeError as e:
        assert "no recognizable access token field" in str(e)


# --- is_authenticated / _load_token ---

def test_is_authenticated_false_when_no_stored_token(monkeypatch):
    _reset_client()
    monkeypatch.setattr(stoxkart_client.ist_time, "now_ist", lambda: datetime.datetime(2026, 8, 1, 10, 0))
    monkeypatch.setattr(stoxkart_client.state_store, "get_stoxkart_token", lambda: None)
    assert stoxkart_client.is_authenticated() is False


def test_is_authenticated_true_when_stored_token_matches_today(monkeypatch):
    _reset_client()
    monkeypatch.setattr(stoxkart_client.ist_time, "now_ist", lambda: datetime.datetime(2026, 8, 1, 10, 0))
    monkeypatch.setattr(stoxkart_client.state_store, "get_stoxkart_token", lambda: {"access_token": "tok", "date": "2026-08-01"})
    assert stoxkart_client.is_authenticated() is True


def test_is_authenticated_false_when_stored_token_is_stale(monkeypatch):
    _reset_client()
    monkeypatch.setattr(stoxkart_client.ist_time, "now_ist", lambda: datetime.datetime(2026, 8, 1, 10, 0))
    monkeypatch.setattr(stoxkart_client.state_store, "get_stoxkart_token", lambda: {"access_token": "tok", "date": "2026-07-31"})
    assert stoxkart_client.is_authenticated() is False


# --- get ---

def test_get_returns_data_on_success(monkeypatch):
    _reset_client()
    stoxkart_client._access_token = "tok"
    stoxkart_client._client_id = "client-abc"
    stoxkart_client._loaded_for_date = "2026-08-01"
    monkeypatch.setattr(stoxkart_client.ist_time, "now_ist", lambda: datetime.datetime(2026, 8, 1, 10, 0))

    captured = {}

    def fake_get(url, headers, timeout):
        captured["url"] = url
        captured["headers"] = headers
        return _FakeResp({"status": "success", "data": [{"symbol": "NIFTY"}]})

    monkeypatch.setattr(stoxkart_client.requests, "get", fake_get)

    result = stoxkart_client.get("/portfolio/positions")

    assert result == [{"symbol": "NIFTY"}]
    assert captured["url"] == f"{stoxkart_client.STOXKART_API_BASE}/portfolio/positions"
    assert captured["headers"]["X-Access-Token"] == "tok"
    assert captured["headers"]["X-Client-Id"] == "client-abc"


def test_get_raises_on_api_error_status(monkeypatch):
    monkeypatch.setattr(
        stoxkart_client.requests, "get",
        lambda url, headers, timeout: _FakeResp({"status": "failed", "message": "bad request"}),
    )
    try:
        stoxkart_client.get("/funds")
        assert False, "expected RuntimeError"
    except RuntimeError as e:
        assert "Stoxkart API error" in str(e)
