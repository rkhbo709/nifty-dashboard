from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app import dhan_client, kite_client, stoxkart_client
from app.auth_gate import check_password, set_session_cookie

router = APIRouter()


@router.get("/login-gate", response_class=HTMLResponse)
def login_gate_form():
    return """
    <html><body style="font-family:sans-serif;max-width:320px;margin:80px auto">
      <form method="post" action="/login-gate">
        <h3>Nifty Dashboard</h3>
        <input type="password" name="password" placeholder="Password"
               style="width:100%;padding:8px;font-size:16px" autofocus>
        <button type="submit" style="width:100%;padding:8px;margin-top:8px">Enter</button>
      </form>
    </body></html>
    """


@router.post("/login-gate")
async def login_gate_submit(request: Request):
    form = await request.form()
    if not check_password(form.get("password", "")):
        return RedirectResponse(url="/login-gate?error=1", status_code=303)
    response = RedirectResponse(url="/", status_code=303)
    set_session_cookie(response)
    return response


@router.get("/auth/status")
def auth_status():
    return {
        "kite_authenticated": kite_client.is_authenticated(),
        "stoxkart_authenticated": stoxkart_client.is_authenticated(),
        "dhan_authenticated": dhan_client.is_authenticated(),
    }


@router.get("/login")
def kite_login():
    return RedirectResponse(url=kite_client.login_url())


@router.get("/kite/callback")
def kite_callback(request_token: str, request: Request):
    try:
        kite_client.complete_login(request_token)
    except Exception as e:
        import logging
        error_msg = str(e)
        logging.error(f"Kite login failed: {error_msg}")
        # Return error details for debugging
        return {
            "error": "Kite authentication failed",
            "details": error_msg,
            "token_received": request_token[:10] + "...",
            "token_length": len(request_token)
        }
    return RedirectResponse(url="/")


@router.get("/stoxkart/login")
def stoxkart_login():
    return RedirectResponse(url=stoxkart_client.login_url())


@router.get("/kite/postback")
def kite_postback():
    """Zerodha postback for order updates (webhook). Just acknowledge."""
    return {"status": "ok"}


@router.get("/stoxkart/callback")
def stoxkart_callback(request_token: str, client_id: str):
    # 2026-09-01: the official docs' "auth_token" query param name was wrong -
    # a real callback (confirmed live) sends request_token, not auth_token.
    # client_id (also sent alongside it) turned out to be required too - see
    # stoxkart_client.complete_login's docstring.
    stoxkart_client.complete_login(request_token, client_id)
    return RedirectResponse(url="/")
