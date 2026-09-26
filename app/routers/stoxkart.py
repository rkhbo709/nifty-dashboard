from fastapi import APIRouter, HTTPException

from app import stoxkart_client
from app.services import stoxkart_account

router = APIRouter()


@router.get("/api/stoxkart/account")
def get_stoxkart_account():
    if not stoxkart_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Stoxkart not authenticated yet")
    return {
        "positions": stoxkart_account.get_positions(),
        "holdings": stoxkart_account.get_holdings(),
        "funds": stoxkart_account.get_funds(),
    }
