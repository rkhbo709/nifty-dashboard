"""Future strategy: trades the NIFTY FUTURE directly (BUY for a LONG signal,
SELL/short for a SHORT signal) off the identical signal detection VWAP
itself uses (vwap_strategy.detect_signals) - same touch/reject/volume/
breakout rules, just fed FUTURE_STRATEGY_MAX_STOPLOSS_POINTS (25) instead of
the options strategy's own 15pt chart-only cap. Real backtest 2026-07-28
found that widening the future's stop from 15->25pts flips the same 59 real
signals from a clear net loss (27% win rate, -205.7 points) to a clear net
gain (44% win rate, +264.0 points) over a real 41-day window - this strategy
exists to validate that finding LIVE rather than only in backtest.

PAPER TRADING ONLY - this is the one deliberate exception to every other
strategy's pattern in this app. Every other strategy (VWAP/ORB/SMC/Straddle/
Credit) submits real orders through order_service, gated by the single
app-wide state_store.get_dry_run() flag. That flag is currently OFF (real
trading is live for all of them). Reusing the same flag here would mean an
idea that has only ever been backtested goes live for real the moment this
module is enabled - exactly the kind of dry-run/live mismatch that caused
the real 2026-07-28 Iron Condor incident (a position entered while dry_run
was on had its close executed for real after dry_run was flipped off,
creating an unintended real position from nothing). So _submit_order below
NEVER calls order_service/kite.place_order at all, regardless of
state_store.get_dry_run()'s value - every "order" is simulated using a real
live quote as the fill price, and only ever recorded in this module's own
Firestore collections (future_positions/future_signals). No real money can
move through this file, full stop, until that is deliberately changed.

Deliberately NOT wired into has_open_position_in_direction's cross-strategy
conflict check (state_store.py) - that check exists to stop several REAL-
money strategies from independently piling into the same move; a paper
position carries no such risk, and it needs to see the SAME signals every
other strategy sees, unfiltered by what a real strategy happens to be
holding, to be a clean comparison.
"""
import asyncio
import datetime
import logging
import uuid

from app import ist_time, kite_client, state_store
from app.config import (
    FUTURE_STRATEGY_EOD_SQUAREOFF_TIME,
    FUTURE_STRATEGY_LOOP_SECONDS,
    FUTURE_STRATEGY_LOTS_PER_TRADE,
    FUTURE_STRATEGY_MAX_STOPLOSS_POINTS,
    FUTURE_STRATEGY_TRAIL_TRIGGER_R,
    SIGNAL_MAX_STALENESS_MINUTES,
)
from app.services import instruments, market_data
from app.services.vwap_strategy import (
    compute_swing_high_trailing_stop,
    compute_swing_low_trailing_stop,
    detect_signals,
    fetch_today_candles,
    is_signal_stale,
)

logger = logging.getLogger(__name__)


def _current_future_price(future: dict) -> float | None:
    """Live quote from the shared market_data cache - the same batched call
    that already fetches this future's quote for the VWAP strategy (see
    market_data._refresh_once), no extra Kite call needed."""
    quote = market_data.get_cache()["equity_quotes"].get(f"NFO:{future['tradingsymbol']}")
    return quote["last_price"] if quote else None


def _paper_fill(transaction_type: str, price: float) -> dict:
    """Simulates a fill at the given live price - see this module's own
    docstring for why this never calls order_service/kite.place_order."""
    return {"order_id": f"PAPER-{uuid.uuid4().hex[:10]}", "status": "paper_fill", "transaction_type": transaction_type, "price": price}


def _finalize_close(position: dict, exit_price: float, reason: str) -> None:
    points = (
        exit_price - position["entry_price"] if position["direction"] == "LONG"
        else position["entry_price"] - exit_price
    )
    state_store.log_future_signal({
        "event": "exit", "reason": reason, "position": position,
        "exit_price": exit_price, "points": points,
        "pnl_inr": points * position["quantity"],
    })
    state_store.close_future_position(position["id"])


def _is_trailing_active(position: dict, price: float) -> bool:
    entry = position["entry_price"]
    initial_risk = (
        entry - position["stop_loss"] if position["direction"] == "LONG"
        else position["stop_loss"] - entry
    )
    if initial_risk <= 0:
        return False

    if position.get("trailing_active", False):
        return True

    unrealized = price - entry if position["direction"] == "LONG" else entry - price
    if unrealized >= FUTURE_STRATEGY_TRAIL_TRIGGER_R * initial_risk:
        state_store.update_future_position(position["id"], {"trailing_active": True})
        return True
    return False


def _manage_open_positions(kite, future: dict, timeframe: str) -> None:
    positions = state_store.get_future_positions()
    if not positions:
        return

    price = _current_future_price(future)
    if price is None:
        return

    for position in positions:
        direction = position["direction"]
        trailing_active = _is_trailing_active(position, price)

        if direction == "LONG":
            hit_stop = price <= position["stop_loss"]
            hit_target = not trailing_active and price >= position["target"]
        else:
            hit_stop = price >= position["stop_loss"]
            hit_target = not trailing_active and price <= position["target"]

        hit_trail_stop = False
        if trailing_active:
            future_candles = fetch_today_candles(kite, future, timeframe)
            candles_since_entry = [c for c in future_candles if str(c["date"]) >= position["entry_time"]]
            prior_trailing_stop = position.get("trailing_stop", position["stop_loss"])
            if direction == "LONG":
                trailing_stop = compute_swing_low_trailing_stop(prior_trailing_stop, candles_since_entry)
                hit_trail_stop = price <= trailing_stop
            else:
                trailing_stop = compute_swing_high_trailing_stop(prior_trailing_stop, candles_since_entry)
                hit_trail_stop = price >= trailing_stop
            if trailing_stop != prior_trailing_stop:
                state_store.update_future_position(position["id"], {"trailing_stop": trailing_stop})

        if hit_stop:
            _finalize_close(position, position["stop_loss"], "stop_loss")
        elif hit_trail_stop:
            _finalize_close(position, position["trailing_stop"], "trail_stop")
        elif hit_target:
            _finalize_close(position, position["target"], "target")
        elif ist_time.is_past_ist_time(FUTURE_STRATEGY_EOD_SQUAREOFF_TIME):
            _finalize_close(position, price, "eod_squareoff")


def _enter_position(signal: dict, kite, future: dict) -> None:
    live_price = _current_future_price(future)
    entry_price = live_price if live_price is not None else signal["entry_price"]

    transaction_type = "BUY" if signal["direction"] == "LONG" else "SELL"
    quantity = FUTURE_STRATEGY_LOTS_PER_TRADE * future["lot_size"]
    order_result = _paper_fill(transaction_type, entry_price)

    log_entry = {
        "event": "entry",
        "signal": {**signal, "date": str(signal["date"])},
        "order_result": order_result,
        "future_tradingsymbol": future["tradingsymbol"],
    }

    state_store.add_future_position({
        "direction": signal["direction"],
        "stop_loss": signal["stop_loss"],
        "target": signal["target"],
        "entry_underlying_price": signal["entry_price"],
        "future_tradingsymbol": future["tradingsymbol"],
        "future_instrument_token": future["instrument_token"],
        "entry_price": entry_price,
        "quantity": quantity,
        "entry_time": str(signal["date"]),
        "entry_order_id": order_result["order_id"],
    })
    state_store.increment_future_trades_today()
    state_store.log_future_signal(log_entry)


def _check_for_entry_signal(kite, future: dict, bias_candles: list[dict], entry_candles: list[dict], max_trades_per_day: int) -> None:
    # Only one future position open at a time - a fresh signal while one is
    # already live is skipped rather than stacking a second concurrent
    # paper position in this strategy.
    if state_store.get_future_positions():
        return

    if state_store.get_future_trades_today() >= max_trades_per_day:
        return

    if len(bias_candles) < 2 or len(entry_candles) < 2:
        return

    signals = detect_signals(bias_candles, entry_candles, max_stoploss_points=FUTURE_STRATEGY_MAX_STOPLOSS_POINTS)
    if not signals:
        return

    latest = signals[-1]
    latest_date_str = str(latest["date"])
    if state_store.get_future_last_processed_signal_at() == latest_date_str:
        return

    state_store.set_future_last_processed_signal_at(latest_date_str)

    if is_signal_stale(latest["date"]):
        state_store.log_future_signal({
            "event": "entry_skipped",
            "reason": "signal_stale",
            "signal": {**latest, "date": str(latest["date"])},
            "detail": f"Signal is older than {SIGNAL_MAX_STALENESS_MINUTES} minutes - market has likely moved on",
        })
        return

    _enter_position(latest, kite, future)


def _tick() -> None:
    if not kite_client.is_authenticated():
        return

    kite = kite_client.get_kite()
    future = instruments.current_nifty_future(kite)
    if not future:
        return

    settings = state_store.get_future_settings()
    bias_candles = fetch_today_candles(kite, future, "5m")
    entry_candles = fetch_today_candles(kite, future, settings["timeframe"])

    # Position monitoring runs regardless of the enabled flag - disabling new
    # entries must never leave an already-open (paper) position unmonitored.
    _manage_open_positions(kite, future, settings["timeframe"])

    if settings["enabled"]:
        _check_for_entry_signal(kite, future, bias_candles, entry_candles, settings["max_trades_per_day"])


async def strategy_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(_tick)
        except Exception:
            logger.exception("future strategy tick failed")
        await asyncio.sleep(FUTURE_STRATEGY_LOOP_SECONDS)
