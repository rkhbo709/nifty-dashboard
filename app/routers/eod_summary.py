from fastapi import APIRouter

from app import state_store
from app.services import eod_summary

router = APIRouter()


@router.get("/api/eod-summary")
def get_eod_summary_endpoint():
    return eod_summary.get_cached_summary()


@router.post("/api/eod-summary/regenerate")
def regenerate_eod_summary():
    return eod_summary.force_regenerate()


@router.get("/api/eod-summary/history")
def get_eod_summary_history(limit: int = 30):
    return state_store.get_eod_summaries(limit=limit)
