import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import kite_client, state_store
from app.config import TREND_STRATEGY_MIN_ADX
from app.services import instruments, vwap_strategy, market_data

router = APIRouter()


class EnableRequest(BaseModel):
    enabled: bool


class TimeframeRequest(BaseModel):
    timeframe: Literal["1m", "3m", "5m", "15m", "30m", "1h"]


class MaxTradesPerDayRequest(BaseModel):
    max_trades_per_day: int = Field(ge=1, le=20)


@router.get("/api/strategy/status")
def get_status():
    from threading import Thread
    import queue

    result_queue = queue.Queue()

    def fetch_status():
        try:
            settings = state_store.get_strategy_settings()
            positions = state_store.get_strategy_positions()
            trades = state_store.get_trades_today()
            result_queue.put({"settings": settings, "positions": positions, "trades": trades, "error": None})
        except Exception as e:
            result_queue.put({"error": str(e)})

    thread = Thread(target=fetch_status, daemon=True)
    thread.start()
    thread.join(timeout=5)

    if thread.is_alive():
        return {
            "enabled": False, "paper_mode": False, "bias_timeframe": "5m",
            "entry_timeframe": "1m", "positions": [], "trades_today": 0,
            "max_trades_per_day": 5, "error": "Database timeout"
        }

    try:
        data = result_queue.get_nowait()
    except:
        return {"enabled": False, "error": "Unknown error"}

    if data.get("error"):
        return {"enabled": False, "error": data["error"]}

    settings = data["settings"]
    return {
        "enabled": settings["enabled"],
        "paper_mode": settings["paper_mode"],
        "bias_timeframe": settings["bias_timeframe"],
        "entry_timeframe": settings["entry_timeframe"],
        "positions": data["positions"],
        "trades_today": data["trades"],
        "max_trades_per_day": settings["max_trades_per_day"],
    }


@router.post("/api/strategy/enable")
def set_enabled(req: EnableRequest):
    state_store.set_strategy_enabled(req.enabled)
    return {"enabled": req.enabled}


@router.post("/api/strategy/paper-mode")
def set_paper_mode(req: EnableRequest):
    """Toggles VWAP's own paper-trading mode - independent of the shared
    app-wide dry_run flag every other real strategy (ORB/SMC/Straddle/
    Credit) still uses. Only affects NEW entries from now on - each
    position stamps its own paper_mode at entry time (see
    vwap_strategy._enter_position), so this never changes how an
    already-open position's close is handled."""
    state_store.set_strategy_paper_mode(req.enabled)
    return {"paper_mode": req.enabled}


@router.post("/api/strategy/bias-timeframe")
def set_bias_timeframe(req: TimeframeRequest):
    state_store.set_strategy_bias_timeframe(req.timeframe)
    return {"bias_timeframe": req.timeframe}


@router.post("/api/strategy/entry-timeframe")
def set_entry_timeframe(req: TimeframeRequest):
    state_store.set_strategy_entry_timeframe(req.timeframe)
    return {"entry_timeframe": req.timeframe}


@router.post("/api/strategy/max-trades-per-day")
def set_max_trades_per_day(req: MaxTradesPerDayRequest):
    state_store.set_strategy_max_trades_per_day(req.max_trades_per_day)
    return {"max_trades_per_day": req.max_trades_per_day}


@router.get("/api/strategy/signals")
def get_signals(limit: int = 50):
    from threading import Thread
    import queue

    result_queue = queue.Queue()

    def fetch_signals():
        try:
            signals = state_store.get_strategy_signals(limit=limit)
            result_queue.put({"signals": signals, "error": None})
        except Exception as e:
            result_queue.put({"error": str(e)})

    thread = Thread(target=fetch_signals, daemon=True)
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

    return data.get("signals", [])


@router.get("/api/strategy/chart")
def get_chart(view_timeframe: Literal["1m", "3m", "5m", "15m", "30m", "1h"] | None = None):
    if not kite_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Kite not authenticated yet")

    kite = kite_client.get_kite()
    future = instruments.current_nifty_future(kite)
    if not future:
        raise HTTPException(status_code=502, detail="could not resolve the current NIFTY future")

    settings = state_store.get_strategy_settings()
    # view_timeframe is display-only - it re-renders the chart's candle
    # series at a different granularity WITHOUT touching the live strategy's
    # actual entry_timeframe (settings["entry_timeframe"]), which is what
    # real signals/orders still fire on. VWAP/SMA stay computed from the
    # live bias_timeframe either way - they're session-level indicators, not
    # something a view choice should re-scale.
    entry_timeframe = view_timeframe or settings["entry_timeframe"]
    bias_candles = vwap_strategy.fetch_today_candles(kite, future, settings["bias_timeframe"])
    entry_candles = vwap_strategy.fetch_today_candles(kite, future, entry_timeframe)
    payload = vwap_strategy.chart_payload(bias_candles, entry_candles)

    # Continuous multi-day ADX (same series the live entry gate actually
    # checks - see config.TREND_ADX_LOOKBACK_DAYS), aligned to the entry
    # candles being charted so the ADX pane matches what a real chart
    # (Zerodha etc.) would show, not a today-only figure.
    adx_candles = vwap_strategy.fetch_recent_candles(kite, future, settings["bias_timeframe"])
    payload["adx"] = vwap_strategy.align_adx_to_candles(adx_candles, entry_candles)
    payload["adx_threshold"] = TREND_STRATEGY_MIN_ADX

    # Multiple positions can be open at once now; the option chart panel can
    # only show one at a time, so this shows the first (oldest) open
    # position - "positions" in the status response is the complete list.
    positions = state_store.get_strategy_positions()
    payload["option"] = (
        vwap_strategy.option_chart_payload(kite, positions[0], settings["entry_timeframe"]) if positions else None
    )
    return payload


@router.get("/api/strategy/option-chain-debug")
def get_option_chain_debug():
    """Diagnostic: shows every upcoming NIFTY option expiry Kite's data
    actually has, and which one gets picked as "nearest" - so you can see
    directly whether a nearer weekly contract genuinely isn't available yet
    (not a bug) versus one being skipped incorrectly (a real bug)."""
    if not kite_client.is_authenticated():
        raise HTTPException(status_code=409, detail="Kite not authenticated yet")

    option_meta = instruments.nearest_expiry_nifty_options(kite_client.get_kite())
    return {
        "today": datetime.date.today().isoformat(),
        "selected_expiry": option_meta["expiry"],
        "selected_expiry_type": option_meta["expiry_type"],
        "all_upcoming_expiries": option_meta["all_expiries"],
    }


@router.get("/api/test/simple")
def test_simple():
    """Simplest possible test endpoint."""
    return {"status": "ok"}


@router.get("/api/test/auth")
def get_auth_status():
    """Check if Kite is authenticated."""
    return {
        "authenticated": kite_client.is_authenticated(),
        "help": "If false, click 'Login with Zerodha' on the dashboard to authenticate"
    }


@router.get("/api/test/option-data")
def test_option_api():
    """Test if we can actually fetch option data from Zerodha."""
    if not kite_client.is_authenticated():
        return {"error": "Not authenticated with Zerodha yet", "authenticated": False}

    try:
        kite = kite_client.get_kite()

        # Try to fetch fresh option data using the same method as market_overview
        market_data.refresh_option_data_once(kite)

        cache = market_data.get_cache()
        option_meta = cache.get("option_meta", {})
        option_quotes = cache.get("option_quotes", {})

        return {
            "authenticated": True,
            "option_meta": {
                "expiry": option_meta.get("expiry"),
                "expiry_type": option_meta.get("expiry_type"),
                "num_strikes": len(option_meta.get("strikes_by_key", {}))
            },
            "option_quotes_count": len(option_quotes),
            "status": f"✅ Fetched {len(option_quotes)} option quotes"
        }
    except Exception as e:
        import traceback
        return {
            "authenticated": True,
            "error": f"Failed to fetch option data: {str(e)}",
            "traceback": traceback.format_exc(),
            "status": "❌ Option fetch failed"
        }
