"""Holds the process-local Dhan access token/client ID, kept in sync with the
token stored in Firestore (app.state_store) - mirrors app.kite_client's and
app.stoxkart_client's own pattern for the existing broker integrations.

Phase 1 only: login + read-only account view (positions/holdings/funds via
app.services.dhan_account). No order placement wired in yet - mirroring
strategies onto a second real broker account is a separate, later change.

Unlike Kite/Stoxkart, Dhan's real v2 API doesn't need an OAuth-style
request_token/callback exchange for this use case: the access token is
generated directly from Dhan's own web console and used as-is, so "login"
here is just saving whatever token/client ID the user pastes in (see
save_credentials). The JWT access token carries its own real `exp` (Unix
timestamp) claim, decoded below to give a precise is_authenticated() instead
of Stoxkart's own guessed "treat it as daily" fallback.
"""
import base64
import binascii
import json
import time

import requests

from app import state_store

DHAN_API_BASE = "https://api.dhan.co"

_access_token: str | None = None
_client_id: str | None = None
_loaded: bool = False


def _decode_jwt_exp(token: str) -> int | None:
    """Reads the `exp` claim straight out of the JWT's own payload segment -
    no signature verification needed, since this is our own token being
    inspected locally, not one being trusted from an untrusted caller.
    Returns None (rather than raising) if the token can't be parsed, so a
    malformed/unexpected token degrades to "can't tell" instead of crashing
    is_authenticated()."""
    try:
        payload_b64 = token.split(".")[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64))
        return payload.get("exp")
    except (IndexError, ValueError, binascii.Error, UnicodeDecodeError):
        return None


def _load_token() -> None:
    global _access_token, _client_id, _loaded
    if _loaded:
        return
    token_doc = state_store.get_dhan_token()
    _access_token = token_doc.get("access_token") if token_doc else None
    _client_id = token_doc.get("client_id") if token_doc else None
    _loaded = True


def is_authenticated() -> bool:
    _load_token()
    if not _access_token or not _client_id:
        return False
    exp = _decode_jwt_exp(_access_token)
    if exp is None:
        return True  # can't tell - same "safer to assume valid" posture as stoxkart_client
    return time.time() < exp


def get_access_token() -> str | None:
    _load_token()
    return _access_token


def get_client_id() -> str | None:
    _load_token()
    return _client_id


def save_credentials(access_token: str, client_id: str) -> None:
    global _access_token, _client_id, _loaded
    state_store.save_dhan_token(access_token, client_id)
    _access_token, _client_id, _loaded = access_token, client_id, True


def _auth_headers() -> dict:
    return {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "access-token": get_access_token() or "",
        "client-id": get_client_id() or "",
    }


def get(path: str) -> dict | list:
    """GET against the Dhan v2 API with the real auth headers - shared by
    every read-only account-view call (positions/holdings/funds). Dhan's v2
    responses aren't wrapped in a {"status", "data"} envelope the way
    Stoxkart's are - the parsed JSON body IS the payload."""
    response = requests.get(f"{DHAN_API_BASE}{path}", headers=_auth_headers(), timeout=15)
    response.raise_for_status()
    return response.json()
