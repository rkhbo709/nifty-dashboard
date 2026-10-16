from fastapi import APIRouter
from pydantic import BaseModel, Field

from app import state_store
from app.config import CREDIT_PROFIT_TARGET_PCT, CREDIT_STOP_ATM_DELTA, CREDIT_MAX_LOSS_POINTS
from app.services import vwap_credit_strategy

router = APIRouter()


class EnableRequest(BaseModel):
    enabled: bool


class MaxTradesPerDayRequest(BaseModel):
    max_trades_per_day: int = Field(ge=1, le=20)


@router.get("/api/credit/status")
def get_status():
    from threading import Thread
    import queue

    # Use a timeout for Firestore calls since they can hang indefinitely
    result_queue = queue.Queue()

    def fetch_data():
        try:
            settings = state_store.get_credit_settings()
            position = state_store.get_credit_position()
            trades_today = state_store.get_credit_trades_today()
            result_queue.put({"settings": settings, "position": position, "trades_today": trades_today, "error": None})
        except Exception as e:
            result_queue.put({"error": str(e)})

    thread = Thread(target=fetch_data, daemon=True)
    thread.start()
    thread.join(timeout=5)

    if thread.is_alive():
        # Timeout occurred - return safe defaults
        return {
            "enabled": False,
            "position": None,
            "current_cost": None,
            "current_delta": None,
            "risk_metrics": {},
            "trades_today": 0,
            "max_trades_per_day": 5,
            "stop_atm_delta": CREDIT_STOP_ATM_DELTA,
            "profit_target_pct": CREDIT_PROFIT_TARGET_PCT,
            "max_loss_points": CREDIT_MAX_LOSS_POINTS,
            "error": "Database connection timeout - please refresh in a moment",
        }

    try:
        data = result_queue.get_nowait()
    except queue.Empty:
        data = {"error": "Unknown error"}

    if data.get("error"):
        return {
            "enabled": False,
            "position": None,
            "current_cost": None,
            "current_delta": None,
            "risk_metrics": {},
            "trades_today": 0,
            "max_trades_per_day": 5,
            "stop_atm_delta": CREDIT_STOP_ATM_DELTA,
            "profit_target_pct": CREDIT_PROFIT_TARGET_PCT,
            "max_loss_points": CREDIT_MAX_LOSS_POINTS,
            "error": f"Database error: {data['error']}",
        }

    settings = data["settings"]
    position = data["position"]
    trades_today = data["trades_today"]
    current_cost = vwap_credit_strategy.current_credit_spread_cost(position) if position else None
    current_delta = vwap_credit_strategy.current_short_leg_delta(position) if position else None

    risk_display = {}
    if position and current_cost is not None:
        entry_credit = position.get("entry_credit", 0)
        current_pnl_points = entry_credit - current_cost
        max_loss_points = position.get("spread_width", 0) - entry_credit

        risk_display = {
            "entry_credit": entry_credit,
            "current_cost": current_cost,
            "current_pnl_points": current_pnl_points,
            "current_pnl_percentage": (current_pnl_points / entry_credit * 100) if entry_credit > 0 else 0,
            "max_loss_points": max_loss_points,
            "max_loss_percentage": (max_loss_points / entry_credit * 100) if entry_credit > 0 else 0,
            "quantity": position.get("quantity", 0),
            "current_pnl_rupees": current_pnl_points * position.get("quantity", 0),
            "max_loss_rupees": max_loss_points * position.get("quantity", 0),
            "stop_loss_points": CREDIT_MAX_LOSS_POINTS,
            "profit_target_points": entry_credit * CREDIT_PROFIT_TARGET_PCT,
        }

    return {
        "enabled": settings["enabled"],
        "position": position,
        "current_cost": current_cost,
        "current_delta": current_delta,
        "risk_metrics": risk_display,
        "trades_today": trades_today,
        "max_trades_per_day": settings["max_trades_per_day"],
        "stop_atm_delta": CREDIT_STOP_ATM_DELTA,
        "profit_target_pct": CREDIT_PROFIT_TARGET_PCT,
        "max_loss_points": CREDIT_MAX_LOSS_POINTS,
    }


@router.post("/api/credit/enable")
def set_enabled(req: EnableRequest):
    from threading import Thread
    import queue

    result_queue = queue.Queue()

    def set_data():
        try:
            state_store.set_credit_enabled(req.enabled)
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


@router.post("/api/credit/max-trades-per-day")
def set_max_trades_per_day(req: MaxTradesPerDayRequest):
    from threading import Thread
    import queue

    result_queue = queue.Queue()

    def set_data():
        try:
            state_store.set_credit_max_trades_per_day(req.max_trades_per_day)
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


@router.get("/api/credit/events")
def get_events(limit: int = 50):
    from threading import Thread
    import queue

    result_queue = queue.Queue()

    def fetch_events():
        try:
            events = state_store.get_credit_events(limit=limit)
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


@router.post("/api/credit/clear-position")
def clear_position():
    """Clear stale credit position from Firestore when it's already been closed at the broker."""
    from threading import Thread
    import queue

    result_queue = queue.Queue()

    def clear_pos():
        try:
            state_store.set_credit_position(None)
            result_queue.put({"error": None})
        except Exception as e:
            result_queue.put({"error": str(e)})

    thread = Thread(target=clear_pos, daemon=True)
    thread.start()
    thread.join(timeout=5)

    if thread.is_alive():
        return {"error": "Database timeout"}

    try:
        data = result_queue.get_nowait()
    except:
        data = {"error": "Unknown error"}

    if data.get("error"):
        return {"error": data["error"]}

    return {"message": "Credit position cleared. Strategy can now enter new trades."}


class TestSignalRequest(BaseModel):
    direction: str = Field(description="LONG or SHORT")


@router.post("/api/credit/test-signal")
def test_signal(req: TestSignalRequest):
    """Test endpoint: injects a dummy VWAP signal and simulates entry.
    Safe to call - respects dry_run mode. Returns what would happen."""
    from threading import Thread
    import queue
    from datetime import datetime
    from app import ist_time, kite_client

    if req.direction not in ["LONG", "SHORT"]:
        return {"error": "direction must be LONG or SHORT"}

    result_queue = queue.Queue()

    def test_entry():
        try:
            # Create dummy signal
            dummy_signal = {
                "date": ist_time.now_ist(),
                "direction": req.direction,
            }

            # Check if Kite is authenticated
            if not kite_client.is_authenticated():
                result_queue.put({"error": "Kite not authenticated", "status": "blocked"})
                return

            kite = kite_client.get_kite()

            # Try entry with actual logic
            vwap_credit_strategy._enter_position(kite, req.direction, dummy_signal, bias=None)
            result_queue.put({"status": "entry_attempted", "direction": req.direction})
        except Exception as e:
            result_queue.put({"error": str(e), "status": "entry_failed"})

    thread = Thread(target=test_entry, daemon=True)
    thread.start()
    thread.join(timeout=10)

    if thread.is_alive():
        return {"error": "Timeout during entry test", "status": "timeout"}

    try:
        data = result_queue.get_nowait()
    except:
        data = {"error": "Unknown error", "status": "unknown"}

    return data
