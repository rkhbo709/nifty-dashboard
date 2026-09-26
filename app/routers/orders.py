import time
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import state_store
from app.services import order_service, risk_control

KILL_SWITCH_DURATION_SECONDS = 24 * 60 * 60

router = APIRouter()


class OrderRequest(BaseModel):
    tradingsymbol: str
    transaction_type: Literal["BUY", "SELL"]
    quantity: int
    order_type: Literal["MARKET", "LIMIT"] = "MARKET"
    product: Literal["MIS", "CNC", "NRML"] = "MIS"
    price: Optional[float] = None


class PlaceRequest(BaseModel):
    confirmation_token: str
    confirm: bool


class DryRunRequest(BaseModel):
    dry_run: bool


@router.post("/api/orders/preview")
def preview_order(order: OrderRequest):
    try:
        return order_service.preview(order.model_dump())
    except order_service.OrderValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/api/orders/place")
def place_order(req: PlaceRequest):
    try:
        return order_service.place(req.confirmation_token, req.confirm)
    except order_service.OrderValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/api/orders/log")
def order_log(limit: int = 100):
    return state_store.get_order_log(limit=limit)


@router.get("/api/settings/dry-run")
def get_dry_run():
    return {"dry_run": state_store.get_dry_run()}


@router.post("/api/settings/dry-run")
def set_dry_run(req: DryRunRequest):
    state_store.set_dry_run(req.dry_run)
    return {"dry_run": req.dry_run}


def _kill_switch_status() -> dict:
    until = state_store.get_kill_switch_until()
    active = bool(until and time.time() < until)
    return {"active": active, "until_epoch": until if active else None}


@router.get("/api/kill-switch/status")
def kill_switch_status():
    return _kill_switch_status()


@router.post("/api/kill-switch/activate")
def activate_kill_switch():
    """Blocks every order - new entries AND closing an already-open
    position - for 24h. There is deliberately no automatic exception for
    exits: this is a full stop, not a "pause new trades" toggle. Positions
    opened before activation can still be closed manually via the Zerodha
    app if needed."""
    until = time.time() + KILL_SWITCH_DURATION_SECONDS
    state_store.set_kill_switch_until(until)
    return _kill_switch_status()


@router.post("/api/kill-switch/deactivate")
def deactivate_kill_switch():
    state_store.set_kill_switch_until(None)
    return _kill_switch_status()


def _entries_paused_status() -> dict:
    until = state_store.get_entries_paused_until()
    active = bool(until and time.time() < until)
    return {"active": active, "until_epoch": until if active else None}


@router.get("/api/risk-control/status")
def risk_control_status():
    """The auto-pause (see app.services.risk_control) - separate from the
    kill switch above: blocks NEW entries only after 2+ consecutive losing
    trades combined across all four strategies, never an already-open
    position's own close."""
    return _entries_paused_status()


@router.post("/api/risk-control/deactivate")
def deactivate_risk_control():
    state_store.set_entries_paused_until(None)
    return _entries_paused_status()
