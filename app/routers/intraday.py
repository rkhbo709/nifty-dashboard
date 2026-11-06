from fastapi import APIRouter, HTTPException

from app import ist_time, kite_client, state_store
from app.services import intraday_history_simulate

router = APIRouter()


@router.get("/api/intraday-history")
def get_intraday_history():
    try:
        ist_date = ist_time.now_ist().date().isoformat()
        return {"date": ist_date, "samples": state_store.get_intraday_samples(ist_date)}
    except Exception as e:
        ist_date = ist_time.now_ist().date().isoformat()
        return {"date": ist_date, "samples": [], "error": str(e)}


@router.get("/api/intraday-history/simulate")
def simulate_intraday_history():
    """Preview-only: replays a real recent trading day's actual historical
    data through the same breadth/PCR/max-OI logic the live sampler uses, so
    the intraday charts can be previewed without waiting for a live session
    to actually accumulate samples. Does not touch Firestore."""
    if not kite_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Kite not authenticated yet")
    try:
        return intraday_history_simulate.simulate_recent_day(kite_client.get_kite())
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e))
