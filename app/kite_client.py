"""Holds the process-local KiteConnect instance and keeps its access token in
sync with the daily token stored in Firestore (app.state_store).

Kite Connect access tokens are invalidated once a day (~6am IST); there is no
way to refresh this without the user completing the login redirect again, so
`is_authenticated()` reports whether today's token is present and callers
should surface a "Login with Zerodha" prompt when it isn't.
"""
import datetime

from kiteconnect import KiteConnect

from app import state_store
from app.config import KITE_API_KEY, KITE_API_SECRET

_kite: KiteConnect | None = None
_loaded_for_date: str | None = None


def _today() -> str:
    return datetime.date.today().isoformat()


def get_kite() -> KiteConnect:
    """Returns a KiteConnect instance, refreshed from Firestore if the
    in-memory copy is missing or stale (new day)."""
    global _kite, _loaded_for_date

    if _kite is None:
        _kite = KiteConnect(api_key=KITE_API_KEY)

    if _loaded_for_date != _today():
        token_doc = state_store.get_kite_token()
        if token_doc and token_doc.get("date") == _today():
            _kite.set_access_token(token_doc["access_token"])
            _loaded_for_date = _today()
        # else: leave token unset: is_authenticated() will report False and
        # the frontend will prompt for a fresh login.

    return _kite


def is_authenticated() -> bool:
    kite = get_kite()
    return bool(getattr(kite, "access_token", None)) and _loaded_for_date == _today()


def login_url() -> str:
    kite = KiteConnect(api_key=KITE_API_KEY)
    return kite.login_url()


def complete_login(request_token: str) -> None:
    """Exchanges a request_token (from the Kite redirect) for an access
    token, and persists it so it survives Cloud Run restarts."""
    global _kite, _loaded_for_date

    kite = KiteConnect(api_key=KITE_API_KEY)
    session = kite.generate_session(request_token, api_secret=KITE_API_SECRET)
    access_token = session["access_token"]

    state_store.save_kite_token(access_token, _today())

    kite.set_access_token(access_token)
    _kite = kite
    _loaded_for_date = _today()
