from fastapi import APIRouter

from app import state_store
from app.services import market_regime_ai

router = APIRouter()


@router.get("/api/market-regime-ai")
def get_market_regime_ai():
    return market_regime_ai.get_cached_market_regime()


@router.get("/api/market-regime-ai/events")
def get_market_regime_ai_events(limit: int = 100):
    return state_store.get_market_regime_ai_events(limit=limit)
