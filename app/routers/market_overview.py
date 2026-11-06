from fastapi import APIRouter, HTTPException

from app import kite_client
from app.services import market_overview

router = APIRouter()


@router.get("/api/market-overview")
def get_market_overview():
    if not kite_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Kite not authenticated yet")
    try:
        return market_overview.build_overview(kite_client.get_kite())
    except Exception as e:
        return {"error": str(e), "tiles": []}
