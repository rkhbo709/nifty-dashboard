from fastapi import APIRouter

from app import state_store
from app.services import market_data
from app.services.stock_watchlist import WATCHLIST_STRATEGIES

router = APIRouter()


def _current_price(symbol: str) -> float | None:
    """Live price for a watchlist/value-swing symbol, reusing the
    already-warm quote caches (no new Kite calls) - wide_equity_quotes
    covers the full NIFTY 500 + sectors universe both this tab and
    value_swing scan."""
    cache = market_data.get_cache()
    key = f"NSE:{symbol}"
    quote = cache["equity_quotes"].get(key) or cache["wide_equity_quotes"].get(key)
    return quote["last_price"] if quote else None


def _with_current_price(signals: list[dict]) -> list[dict]:
    return [{**s, "current_price": _current_price(s["symbol"])} for s in signals]


@router.get("/api/stock-watchlist/signals")
def get_signals(limit: int = 100):
    """Golden Cross/Death Cross/near-low-reversal technical signals only -
    value_swing has its own tab and its own endpoint below, since it's a
    daily-bar, fundamentals-screened scan tagged with its own strategy name
    over the same wide universe, not one of this module's own three.
    "stats" are real totals across the FULL history (see
    state_store.get_stock_signal_stats), not derived from this endpoint's
    own limit()-capped "signals" list - the tab's summary tiles must never
    silently pin at whatever page size this happens to fetch."""
    signals = state_store.get_stock_signals(limit=limit * 2)
    filtered = [s for s in signals if s.get("strategy") in WATCHLIST_STRATEGIES]
    return {
        "signals": _with_current_price(filtered[:limit]),
        "stats": state_store.get_stock_signal_stats(WATCHLIST_STRATEGIES),
    }


@router.get("/api/value-swing/signals")
def get_value_swing_signals(limit: int = 100):
    signals = state_store.get_stock_signals(limit=limit * 4)
    filtered = [s for s in signals if s.get("strategy") == "value_swing"]
    return {"signals": _with_current_price(filtered[:limit])}
