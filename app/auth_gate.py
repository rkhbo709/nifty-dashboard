"""Password gate for the whole site. This is a single-user personal app with
a public Cloud Run URL that can place real orders, so every route (including
static files and the Kite login redirect) is protected by a shared password,
independent of the separate Kite Connect OAuth used for market data/orders.
"""
import hmac

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from app.config import (
    DASHBOARD_PASSWORD,
    SESSION_COOKIE_NAME,
    SESSION_MAX_AGE_SECONDS,
    SESSION_SECRET,
)

_serializer = URLSafeTimedSerializer(SESSION_SECRET, salt="dashboard-session")

# Routes reachable without a valid session cookie.
_PUBLIC_PATHS = {"/login-gate", "/health"}


def check_password(password: str) -> bool:
    return hmac.compare_digest(password, DASHBOARD_PASSWORD)


def make_session_cookie_value() -> str:
    return _serializer.dumps({"authed": True})


def _has_valid_session(request: Request) -> bool:
    cookie = request.cookies.get(SESSION_COOKIE_NAME)
    if not cookie:
        return False
    try:
        _serializer.loads(cookie, max_age=SESSION_MAX_AGE_SECONDS)
        return True
    except (BadSignature, SignatureExpired):
        return False


class PasswordGateMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.url.path in _PUBLIC_PATHS:
            return await call_next(request)

        if not _has_valid_session(request):
            return RedirectResponse(url="/login-gate")

        return await call_next(request)


def set_session_cookie(response: Response) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=make_session_cookie_value(),
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        secure=True,
        samesite="lax",
    )
