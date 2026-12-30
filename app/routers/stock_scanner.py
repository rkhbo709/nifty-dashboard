from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services import stock_scanner

router = APIRouter()


class OpenPositionRequest(BaseModel):
    symbol: str
    entry_price: float
    quantity: int
    stop_loss: float
    target: float


class ClosePositionRequest(BaseModel):
    position_id: str
    exit_price: float


@router.get("/api/stock-scanner/scan")
def scan():
    """Scan NIFTY 500 for entry opportunities."""
    result = stock_scanner.scan_nifty500()
    return result


@router.get("/api/stock-scanner/results")
def get_results():
    """Get last scan results."""
    cache = stock_scanner.get_cache()
    return {
        "results": cache.get("scan_results", []),
        "last_scan": cache.get("last_scan"),
        "count": len(cache.get("scan_results", []))
    }


@router.post("/api/stock-scanner/position/open")
def open_position(req: OpenPositionRequest):
    """Open a new position."""
    position = stock_scanner.open_position(
        req.symbol, req.entry_price, req.quantity, req.stop_loss, req.target
    )
    return position


@router.post("/api/stock-scanner/position/close")
def close_position(req: ClosePositionRequest):
    """Close an open position."""
    position = stock_scanner.close_position(req.position_id, req.exit_price)
    if "error" in position:
        raise HTTPException(status_code=404, detail=position["error"])
    return position


@router.get("/api/stock-scanner/positions/open")
def get_open_positions():
    """Get all open positions."""
    return stock_scanner.get_open_positions()


@router.get("/api/stock-scanner/positions/all")
def get_all_positions():
    """Get all positions (open and closed)."""
    return stock_scanner.get_all_positions()
