from fastapi import APIRouter

from app import state_store
from app.services import premarket_note

router = APIRouter()


@router.get("/api/premarket-note")
def get_premarket_note_endpoint():
    return premarket_note.get_cached_note()


@router.post("/api/premarket-note/regenerate")
def regenerate_premarket_note():
    return premarket_note.force_regenerate()


@router.get("/api/premarket-note/history")
def get_premarket_note_history(limit: int = 30):
    return state_store.get_premarket_notes(limit=limit)
