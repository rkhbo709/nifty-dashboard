"""Holds the process-local Stoxkart (Superr API) access token, kept in sync
with the token stored in Firestore (app.state_store) - mirrors
app.kite_client's own pattern for the existing Zerodha/Kite integration.

Phase 1 only: login + read-only account view (positions/holdings/funds via
app.services.stoxkart_account). No order placement wired in yet - mirroring
strategies onto a second real broker account is a separate, later change
that deserves its own design pass, per explicit user confirmation.

Stoxkart's Superr API docs don't specify a token lifetime the way Kite's
daily-invalidation-at-~6am-IST behavior is documented - this treats it the
same way regardless (persisted per-day, re-login prompted once today's
stored token is missing), since that's the safer assumption when the real
expiry behavior is unknown.

2026-08-25: reconciled against Stoxkart's own reference SDK (github.com/
StoxKart-Tech/superrapi-python/blob/main/superapi.py) - a real, if old
(dated 2023) and unverified against the live API, example of the intended
auth flow. It disagreed with what was guessed here in three ways, all fixed
below:
1. The HMAC signature had KEY and MESSAGE swapped - the reference computes
   hmac.new(key=api_key+request_token, msg=api_secret), not
   hmac.new(key=api_secret, msg=api_key+request_token). HMAC is not
   symmetric between the two, so the old version would never have produced
   a signature Stoxkart accepts.
2. The reference sends the ORIGINAL request_token (not just the final
   access_token) as its own header on every authenticated call after login,
   not only during the /auth/token exchange - now persisted alongside
   access_token and sent the same way.
3. The /auth/token response's access-token field is read by the reference
   as data["data"]["request_token"] - not "access_token" or "token" as
   guessed before. All three names are now tried, in that order, still
   raising loudly (with the full raw response) if none match, since this
   still isn't confirmed against a real login.

The reference SDK itself is worth treating with some skepticism - it has
its own bugs elsewhere (several order-placement methods are nested inside
the wrong function scope and are unreachable dead code, one references an
undefined `variety`) - but the auth/header portions read as coherent and
are the best available signal until a real login is attempted end-to-end.

2026-08-30: cross-checked against Stoxkart's OFFICIAL published docs
(developers.stoxkart.com/api-documentation/login), which take priority over
the unofficial reference SDK wherever they disagree. They CONFIRM the HMAC
direction above (key=api_key+req_token, message=api_secret - the docs' own
Go sample: `hmac.New(sha256.New, []byte(appKey+reqToken))` then
`.Write([]byte(secret))`) and the callback query param name (`auth_token`,
matching routers/stoxkart.py's stoxkart_callback). They do NOT specify the
/auth/token response's field name or the authenticated-request header
names, so those two items still rest on the reference SDK alone, unverified
until a real login happens end-to-end. Where the official docs DID disagree
with the reference SDK - the account-view endpoint paths - see
app.services.stoxkart_account, which now follows the official docs instead.
"""
import hashlib
import hmac
import logging

import requests

from app import ist_time, state_store
from app.config import STOXKART_API_KEY, STOXKART_API_SECRET

logger = logging.getLogger(__name__)

STOXKART_LOGIN_URL = "https://superrtrade.stoxkart.com/login"
STOXKART_API_BASE = "https://openapi.stoxkart.com"

_access_token: str | None = None
_request_token: str | None = None
_client_id: str | None = None
_loaded_for_date: str | None = None


def _today() -> str:
    return ist_time.now_ist().date().isoformat()


def _load_token() -> None:
    global _access_token, _request_token, _client_id, _loaded_for_date
    if _loaded_for_date == _today():
        return

    token_doc = state_store.get_stoxkart_token()
    if token_doc and token_doc.get("date") == _today():
        _access_token = token_doc["access_token"]
        _request_token = token_doc.get("request_token")
        _client_id = token_doc.get("client_id")
    else:
        _access_token = None
        _request_token = None
        _client_id = None
    _loaded_for_date = _today()


def is_authenticated() -> bool:
    _load_token()
    return bool(_access_token)


def get_request_token() -> str | None:
    _load_token()
    return _request_token


def get_client_id() -> str | None:
    _load_token()
    return _client_id


def get_access_token() -> str | None:
    _load_token()
    return _access_token


def login_url() -> str:
    return f"{STOXKART_LOGIN_URL}?api_key={STOXKART_API_KEY}"


def complete_login(request_token: str, client_id: str) -> None:
    """Exchanges the request_token (from Stoxkart's redirect callback) for a
    real access token. Signature is HMAC-SHA256 keyed by (api_key +
    request_token), over the message api_secret - matching Stoxkart's own
    reference SDK and confirmed 2026-09-01 against a real login (see module
    docstring).

    client_id also comes from the callback (Stoxkart appends it alongside
    request_token) and must be persisted too - confirmed 2026-09-01 that
    every authenticated GET (funds/positions/holdings) 401s with "Session is
    not present" using ONLY the documented headers (X-Access-Token/
    X-Platform/X-Api-Key); adding X-Client-Id: <client_id> is what actually
    made real data come back. Undocumented anywhere (official docs or the
    reference SDK) - found by testing directly against a real login."""
    global _access_token, _request_token, _client_id, _loaded_for_date

    signature = hmac.new(
        (STOXKART_API_KEY + request_token).encode(), STOXKART_API_SECRET.encode(), hashlib.sha256,
    ).hexdigest()
    response = requests.post(
        f"{STOXKART_API_BASE}/auth/token",
        json={"api_key": STOXKART_API_KEY, "signature": signature, "req_token": request_token},
        headers={"Content-Type": "application/json", "Accept-Type": "application/json"},
        timeout=15,
    )
    response.raise_for_status()
    body = response.json()
    if body.get("status") != "success":
        raise RuntimeError(f"Stoxkart token exchange failed: {body}")

    # Confirmed 2026-09-01 against a real login: the response's access token
    # lives at data.access_token, exactly the first guess here - "token"/
    # "request_token" stay as fallbacks in case that ever changes, not
    # because either was ever seen in practice.
    data = body.get("data") or {}
    access_token = data.get("access_token") or data.get("token") or data.get("request_token")
    if not access_token:
        raise RuntimeError(f"Stoxkart token exchange response had no recognizable access token field: {body}")

    state_store.save_stoxkart_token(access_token, request_token, client_id, _today())
    _access_token = access_token
    _request_token = request_token
    _client_id = client_id
    _loaded_for_date = _today()


def _auth_headers() -> dict:
    return {
        "Content-Type": "application/json",
        "Accept-Type": "application/json",
        "request_token": get_request_token() or "",
        "X-Access-Token": get_access_token() or "",
        "X-Client-Id": get_client_id() or "",
        "X-Platform": "api",
        "X-Api-Key": STOXKART_API_KEY,
    }


def get(path: str) -> dict | list:
    """GET against the Superr API with the real auth headers - shared by
    every read-only account-view call (positions/holdings/funds)."""
    response = requests.get(f"{STOXKART_API_BASE}{path}", headers=_auth_headers(), timeout=15)
    response.raise_for_status()
    body = response.json()
    if body.get("status") != "success":
        raise RuntimeError(f"Stoxkart API error for {path}: {body}")
    return body.get("data")


def post(path: str, json_body: dict) -> dict | list:
    """POST counterpart to get() - same auth headers, same success/error
    envelope - used for quotes (/quotes/ltp) and order placement
    (/orders/:variety)."""
    response = requests.post(f"{STOXKART_API_BASE}{path}", json=json_body, headers=_auth_headers(), timeout=15)
    response.raise_for_status()
    body = response.json()
    if body.get("status") != "success":
        raise RuntimeError(f"Stoxkart API error for {path}: {body}")
    return body.get("data")


def delete(path: str) -> dict | list:
    """DELETE counterpart to get()/post() - used for order cancellation
    (/orders/:variety/:order_id)."""
    response = requests.delete(f"{STOXKART_API_BASE}{path}", headers=_auth_headers(), timeout=15)
    response.raise_for_status()
    body = response.json()
    if body.get("status") != "success":
        raise RuntimeError(f"Stoxkart API error for {path}: {body}")
    return body.get("data")
