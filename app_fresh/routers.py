from fastapi import FastAPI
import random

app = FastAPI()

# Stock Scanner API
@app.get("/api/stock-scanner/scan")
def scan_stocks():
    """Scan NIFTY 500 for entry opportunities"""
    # Mock data for now - replace with actual Kite integration
    candidates = [
        {
            "symbol": "RELIANCE",
            "current_price": 2850.50,
            "dma200": 2820.00,
            "volume": 2500000,
            "target": 3420.60,  # 20% above current
            "stop_loss": 2375.42  # Recent swing low
        },
        {
            "symbol": "HDFC",
            "current_price": 2650.25,
            "dma200": 2600.00,
            "volume": 1800000,
            "target": 3180.30,
            "stop_loss": 2275.21
        }
    ]
    return {"results": candidates, "count": len(candidates)}

# Options Scanner API
@app.get("/api/options-scanner/scan")
def scan_options():
    """Scan NIFTY and BANKNIFTY options"""
    return {
        "nifty": {
            "setup": "VWAP Support",
            "current_price": 23150.75,
            "vwap": 23145.50,
            "near_vwap": True,
            "previous_day": {"high": 23200, "low": 23050},
            "first_30min": {"high": 23180, "low": 23100},
            "swings": {"swing_high": 23250, "swing_low": 23000}
        },
        "banknifty": {
            "setup": "VWAP Support",
            "current_price": 50850.25,
            "vwap": 50840.00,
            "near_vwap": True,
            "previous_day": {"high": 50950, "low": 50700},
            "first_30min": {"high": 50900, "low": 50800},
            "swings": {"swing_high": 51000, "swing_low": 50600}
        }
    }
