from fastapi import APIRouter, HTTPException

from app import kite_client
from app.config import NIFTY50_SYMBOLS, NIFTY50_WEIGHTS, NIFTY_INDEX_KEY, TIMEFRAMES
from app.index_constituents import NIFTY500_SYMBOLS, SECTOR_SYMBOLS
from app.services import breadth_calc, historical_breadth, market_data

router = APIRouter()


def _prev_close_pairs(symbols: list[str], quotes: dict) -> dict:
    return {
        symbol: (quote["last_price"], quote["ohlc"]["close"])
        for symbol in symbols
        if (quote := quotes.get(f"NSE:{symbol}"))
    }


@router.get("/api/breadth")
def get_breadth(timeframe: str = "1d"):
    if timeframe != "1d" and timeframe not in TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"unknown timeframe {timeframe!r}")

    cache = market_data.get_cache()
    equity_quotes = cache["equity_quotes"]
    index_quote = equity_quotes.get(NIFTY_INDEX_KEY)
    index_level = index_quote["last_price"] if index_quote else None

    if timeframe == "1d":
        price_pairs = _prev_close_pairs(NIFTY50_SYMBOLS, equity_quotes)
    else:
        if not kite_client.is_authenticated():
            raise HTTPException(status_code=409, detail="Kite not authenticated yet")
        reference_prices = historical_breadth.get_reference_prices(
            kite_client.get_kite(), timeframe, TIMEFRAMES[timeframe]
        )
        price_pairs = {
            symbol: (equity_quotes[f"NSE:{symbol}"]["last_price"], reference_prices[symbol])
            for symbol in NIFTY50_SYMBOLS
            if f"NSE:{symbol}" in equity_quotes and symbol in reference_prices
        }

    result = breadth_calc.compute(price_pairs, weights=NIFTY50_WEIGHTS, index_level=index_level)
    result["timeframe"] = timeframe
    result["updated_at"] = cache["updated_at"]
    return result


@router.get("/api/breadth/nifty500")
def get_nifty500_breadth():
    """NIFTY 500 breadth, vs. previous close only - no per-symbol historical
    lookback like /api/breadth's intraday timeframes, since that's ~500
    rate-limited historical_data calls (vs. 50) and would take minutes."""
    cache = market_data.get_cache()
    price_pairs = _prev_close_pairs(NIFTY500_SYMBOLS, cache["wide_equity_quotes"])
    result = breadth_calc.compute(price_pairs)
    result["updated_at"] = cache["updated_at"]
    return result


@router.get("/api/breadth/sectors")
def get_sector_breadth():
    """Per-sector breadth snapshot (advances/declines/ratio) across the ~12
    standard NSE sectoral indices, vs. previous close - a live snapshot only,
    not an intraday time series (see index_constituents.py for the member
    lists)."""
    cache = market_data.get_cache()
    quotes = cache["wide_equity_quotes"]
    sectors = []
    for name, symbols in SECTOR_SYMBOLS.items():
        price_pairs = _prev_close_pairs(symbols, quotes)
        result = breadth_calc.compute(price_pairs)
        sectors.append({"sector": name, **result})
    return {"sectors": sectors, "updated_at": cache["updated_at"]}
