"""Stock scanner for NIFTY 500 - identifies entry opportunities based on:
- Price within 5% of 200 DMA
- Volume > 1.5x of 20-day average
- Volume > 5-day moving average
- Tracks positions with 20% profit target and swing-low stop loss
"""
import logging
import datetime
import time
from typing import Optional

from app import ist_time, kite_client, state_store
from app.services import instruments

try:
    from app.config import NIFTY500_SYMBOLS
except ImportError:
    NIFTY500_SYMBOLS = []

logger = logging.getLogger(__name__)

_cache = {
    "scan_results": [],
    "positions": {},
    "last_scan": None,
}


def get_cache() -> dict:
    return _cache


def _get_nifty500_symbols(kite=None) -> list[str]:
    """Get NIFTY 500 constituent symbols from config or Zerodha."""
    if NIFTY500_SYMBOLS:
        return NIFTY500_SYMBOLS

    # Fetch from Zerodha if not in config
    if kite:
        try:
            instruments_list = kite.instruments("NSE")
            # Return first 500 NSE stocks (approximation of NIFTY 500)
            symbols = [i["tradingsymbol"] for i in instruments_list
                      if i.get("segment") == "NSE"]
            return symbols[:500]
        except Exception as e:
            logger.error(f"Failed to fetch symbols from Zerodha: {e}")

    return []


def _fetch_stock_data(kite, symbol: str, days: int = 50) -> dict:
    """Fetch daily OHLC + volume for a stock."""
    try:
        token = instruments.get_instrument_token(kite, f"NSE:{symbol}")
        if not token:
            return {}

        today = ist_time.now_ist().date()
        start_date = today - datetime.timedelta(days=days)

        candles = kite.historical_data(token, start_date, today, "day")
        if not candles:
            return {}

        return {
            "symbol": symbol,
            "candles": candles,
            "date": today.isoformat()
        }
    except Exception as e:
        logger.error(f"Failed to fetch data for {symbol}: {e}")
        return {}


def _calculate_dma(candles: list, period: int = 200) -> Optional[float]:
    """Calculate DMA from candles."""
    if len(candles) < period:
        return None
    closes = [c["close"] for c in candles[-period:]]
    return sum(closes) / len(closes)


def _calculate_volume_avg(candles: list, period: int = 20) -> Optional[float]:
    """Calculate average volume over period."""
    if len(candles) < period:
        return None
    volumes = [c["volume"] for c in candles[-period:]]
    return sum(volumes) / len(volumes)


def _calculate_volume_sma(candles: list, period: int = 5) -> Optional[float]:
    """Calculate volume SMA over period."""
    if len(candles) < period:
        return None
    volumes = [c["volume"] for c in candles[-period:]]
    return sum(volumes) / len(volumes)


def _get_swing_low(candles: list, days: int = 20) -> Optional[float]:
    """Get the highest low of the last N days (for stop loss)."""
    if len(candles) < days:
        return None
    lows = [c["low"] for c in candles[-days:]]
    return max(lows)


def _check_entry_criteria(symbol: str, candles: list) -> dict:
    """Check if stock meets entry criteria."""
    if len(candles) < 200:
        return {"symbol": symbol, "qualifies": False, "reason": "Insufficient data"}

    current = candles[-1]
    current_price = current["close"]

    # 200 DMA
    dma200 = _calculate_dma(candles, 200)
    if dma200 is None:
        return {"symbol": symbol, "qualifies": False, "reason": "Cannot calculate 200 DMA"}

    # Check if within 5% of 200 DMA
    dma_lower = dma200 * 0.95
    dma_upper = dma200 * 1.05
    if not (dma_lower <= current_price <= dma_upper):
        return {
            "symbol": symbol, "qualifies": False,
            "reason": f"Price {current_price} outside 5% of DMA {dma200:.2f}"
        }

    # Volume checks
    vol_avg_20 = _calculate_volume_avg(candles, 20)
    vol_sma_5 = _calculate_volume_sma(candles, 5)
    current_volume = current["volume"]

    if vol_avg_20 is None or vol_sma_5 is None:
        return {"symbol": symbol, "qualifies": False, "reason": "Insufficient volume data"}

    # Check if volume > 1.5x 20-day average
    if current_volume < vol_avg_20 * 1.5:
        return {
            "symbol": symbol, "qualifies": False,
            "reason": f"Volume {current_volume} < 1.5x avg {vol_avg_20*1.5:.0f}"
        }

    # Check if volume > 5-day SMA
    if current_volume < vol_sma_5:
        return {
            "symbol": symbol, "qualifies": False,
            "reason": f"Volume {current_volume} < 5-day SMA {vol_sma_5:.0f}"
        }

    # Swing low for stop loss
    swing_low = _get_swing_low(candles, 20)
    if swing_low is None:
        return {"symbol": symbol, "qualifies": False, "reason": "Cannot calculate swing low"}

    return {
        "symbol": symbol,
        "qualifies": True,
        "current_price": current_price,
        "dma200": dma200,
        "dma_range": f"{dma_lower:.2f}-{dma_upper:.2f}",
        "volume": current_volume,
        "vol_avg_20": vol_avg_20,
        "vol_sma_5": vol_sma_5,
        "swing_low": swing_low,
        "stop_loss": swing_low,
        "target": current_price * 1.20,
        "date": ist_time.now_ist().isoformat()
    }


def scan_nifty500() -> dict:
    """Scan NIFTY 500 for entry opportunities."""
    if not kite_client.is_authenticated():
        return {"error": "Kite not authenticated", "results": []}

    try:
        kite = kite_client.get_kite()
        symbols = _get_nifty500_symbols(kite)

        if not symbols:
            return {"error": "NIFTY 500 symbols not available", "results": []}

        qualified = []
        total = len(symbols)

        for i, symbol in enumerate(symbols):
            if i % 50 == 0:
                logger.info(f"Scanning {i}/{total}")

            data = _fetch_stock_data(kite, symbol)
            if not data or not data.get("candles"):
                continue

            criteria = _check_entry_criteria(symbol, data["candles"])
            if criteria.get("qualifies"):
                qualified.append(criteria)

        _cache["scan_results"] = qualified
        _cache["last_scan"] = ist_time.now_ist().isoformat()

        logger.info(f"Scan complete: {len(qualified)} stocks qualified out of {total}")
        return {
            "total": total,
            "qualified": len(qualified),
            "results": qualified,
            "timestamp": _cache["last_scan"]
        }
    except Exception as e:
        logger.error(f"Scan failed: {e}")
        return {"error": str(e), "results": []}


def open_position(symbol: str, entry_price: float, quantity: int, stop_loss: float, target: float) -> dict:
    """Open a new position."""
    position_id = f"{symbol}_{int(time.time())}"
    position = {
        "id": position_id,
        "symbol": symbol,
        "entry_price": entry_price,
        "quantity": quantity,
        "stop_loss": stop_loss,
        "target": target,
        "entry_time": ist_time.now_ist().isoformat(),
        "status": "open",
        "current_price": entry_price,
        "pnl": 0,
        "pnl_pct": 0
    }
    _cache["positions"][position_id] = position
    return position


def close_position(position_id: str, exit_price: float) -> dict:
    """Close an open position."""
    if position_id not in _cache["positions"]:
        return {"error": "Position not found"}

    pos = _cache["positions"][position_id]
    pnl = (exit_price - pos["entry_price"]) * pos["quantity"]
    pnl_pct = ((exit_price - pos["entry_price"]) / pos["entry_price"]) * 100

    pos["exit_price"] = exit_price
    pos["exit_time"] = ist_time.now_ist().isoformat()
    pos["status"] = "closed"
    pos["pnl"] = pnl
    pos["pnl_pct"] = pnl_pct

    return pos


def get_open_positions() -> list:
    """Get all open positions."""
    return [p for p in _cache["positions"].values() if p["status"] == "open"]


def get_all_positions() -> list:
    """Get all positions (open and closed)."""
    return list(_cache["positions"].values())
