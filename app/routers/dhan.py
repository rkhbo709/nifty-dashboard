from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import dhan_client
from app.services import dhan_account

router = APIRouter()


class DhanCredentials(BaseModel):
    access_token: str
    client_id: str


@router.post("/api/dhan/login")
def dhan_login(creds: DhanCredentials):
    dhan_client.save_credentials(creds.access_token, creds.client_id)
    return {"ok": True}


@router.get("/api/dhan/account")
def get_dhan_account():
    if not dhan_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Dhan not authenticated yet")
    return {
        "positions": dhan_account.get_positions(),
        "holdings": dhan_account.get_holdings(),
        "funds": dhan_account.get_funds(),
    }
