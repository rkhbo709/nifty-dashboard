from fastapi import APIRouter
from pydantic import BaseModel, Field

from app import state_store
from app.config import ORB_CREDIT_MAX_LOSS_POINTS, ORB_CREDIT_PROFIT_TARGET_PCT
from app.services import orb_credit_strategy

router = APIRouter()


class EnableRequest(BaseModel):
    enabled: bool


class MaxTradesPerDayRequest(BaseModel):
    max_trades_per_day: int = Field(ge=1, le=10)


@router.get("/api/orb-credit/status")
def get_status():
    from threading import Thread
    import queue

    result_queue = queue.Queue()

    def fetch_data():
        try:
            settings = state_store.get_orb_credit_settings()
            position = state_store.get_orb_credit_position()
            trades_today = state_store.get_orb_credit_trades_today()
            result_queue.put({"settings": settings, "position": position, "trades_today": trades_today, "error": None})
        except Exception as e:
            result_queue.put({"error": str(e)})

    thread = Thread(target=fetch_data, daemon=True)
    thread.start()
    thread.join(timeout=5)

    if thread.is_alive():
        return {
            "enabled": False,
            "position": None,
            "trades_today": 0,
            "max_trades_per_day": 3,
            "profit_target_pct": ORB_CREDIT_PROFIT_TARGET_PCT,
            "max_loss_points": ORB_CREDIT_MAX_LOSS_POINTS,
            "error": "Database connection timeout",
        }

    try:
        data = result_queue.get_nowait()
    except:
        data = {"error": "Unknown error"}

    if data.get("error"):
        return {
            "enabled": False,
            "position": None,
            "trades_today": 0,
            "max_trades_per_day": 3,
            "profit_target_pct": ORB_CREDIT_PROFIT_TARGET_PCT,
            "max_loss_points": ORB_CREDIT_MAX_LOSS_POINTS,
            "error": data["error"],
        }

    settings = data["settings"]
    position = data["position"]
    trades_today = data["trades_today"]

    return {
        "enabled": settings.get("enabled", False),
        "position": position,
        "trades_today": trades_today,
        "max_trades_per_day": settings.get("max_trades_per_day", 3),
        "profit_target_pct": ORB_CREDIT_PROFIT_TARGET_PCT,
        "max_loss_points": ORB_CREDIT_MAX_LOSS_POINTS,
    }


@router.post("/api/orb-credit/enable")
def set_enabled(req: EnableRequest):
    from threading import Thread
    import queue

    result_queue = queue.Queue()

    def set_data():
        try:
            state_store.set_orb_credit_enabled(req.enabled)
            result_queue.put({"error": None})
        except Exception as e:
            result_queue.put({"error": str(e)})

    thread = Thread(target=set_data, daemon=True)
    thread.start()
    thread.join(timeout=5)

    if thread.is_alive():
        return {"error": "Database timeout", "enabled": req.enabled}

    try:
        data = result_queue.get_nowait()
    except:
        data = {"error": "Unknown error"}

    if data.get("error"):
        return {"error": data["error"], "enabled": req.enabled}

    return {"enabled": req.enabled}


@router.post("/api/orb-credit/max-trades-per-day")
def set_max_trades_per_day(req: MaxTradesPerDayRequest):
    from threading import Thread
    import queue

    result_queue = queue.Queue()

    def set_data():
        try:
            state_store.set_orb_credit_max_trades_per_day(req.max_trades_per_day)
            result_queue.put({"error": None})
        except Exception as e:
            result_queue.put({"error": str(e)})

    thread = Thread(target=set_data, daemon=True)
    thread.start()
    thread.join(timeout=5)

    if thread.is_alive():
        return {"error": "Database timeout", "max_trades_per_day": req.max_trades_per_day}

    try:
        data = result_queue.get_nowait()
    except:
        data = {"error": "Unknown error"}

    if data.get("error"):
        return {"error": data["error"], "max_trades_per_day": req.max_trades_per_day}

    return {"max_trades_per_day": req.max_trades_per_day}


@router.get("/api/orb-credit/events")
def get_events(limit: int = 50):
    from threading import Thread
    import queue

    result_queue = queue.Queue()

    def fetch_events():
        try:
            events = state_store.get_orb_credit_events(limit=limit)
            result_queue.put({"events": events, "error": None})
        except Exception as e:
            result_queue.put({"error": str(e)})

    thread = Thread(target=fetch_events, daemon=True)
    thread.start()
    thread.join(timeout=5)

    if thread.is_alive():
        return []

    try:
        data = result_queue.get_nowait()
    except:
        return []

    if data.get("error"):
        return []

    return data.get("events", [])
