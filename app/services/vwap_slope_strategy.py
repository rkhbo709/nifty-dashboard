"""VWAP-slope strategy: an A/B comparison sibling of the LIVE VWAP-options
strategy (app.services.vwap_strategy) - identical in every respect (same
delta-selected option, same premium-based stop/target/trailing via
compute_premium_stop_loss/compute_swing_low_trailing_stop, same dynamic
risk-based lot sizing via compute_dynamic_lots) EXCEPT signal detection
additionally requires VWAP AND SMA20 to both be sloping in the bias
direction (detect_signals(require_slope=True) - see
vwap_strategy.compute_bias_series's own docstring for the mechanism). Built
to test, LIVE (in parallel with the real strategy, on the same real
signals), whether that extra confluence filter actually improves results -
not just in backtest.

PAPER TRADING ONLY - same deliberate exception as app.services.
future_strategy, for the identical reason: this idea has only ever been
backtested, and reusing the single app-wide dry_run flag (currently OFF -
real trading is live for the real VWAP strategy this compares against)
would put it live for real the moment this module is enabled. _submit_order
below NEVER calls order_service/kite.place_order at all, regardless of
state_store.get_dry_run()'s value - every "order" is simulated using a real
live option quote (from options_selector.select_strike_by_delta's own
kite.quote() call - a read, not an order) as the fill price, recorded only
in this module's own Firestore collections (vwap_slope_positions/
vwap_slope_signals).

Deliberately NOT wired into has_open_position_in_direction's cross-strategy
conflict check, for the same reason future_strategy isn't: a paper position
carries no real-money conflict risk, and needs to see the exact same real
signals the live VWAP strategy sees, unfiltered by what any real strategy
happens to be holding, to be a clean comparison.
"""
import asyncio
import datetime
import logging
import uuid

from app import ist_time, kite_client, state_store
from app.config import (
    SIGNAL_MAX_STALENESS_MINUTES,
    STRATEGY_LOTS_PER_TRADE,
    STRATEGY_MAX_STOPLOSS_PCT,
    STRATEGY_PREMIUM_MAX,
    STRATEGY_TARGET_RR_RATIO,
    STRATEGY_TRAIL_TRIGGER_R,
    VWAP_SLOPE_STRATEGY_LOOP_SECONDS,
    VWAP_SLOPE_STRATEGY_SLOPE_LOOKBACK_CANDLES,
    VWAP_SLOPE_STRATEGY_SLOPE_MIN_POINTS,
)
from app.services import instruments, market_data, options_selector
from app.services.vwap_strategy import (
    KITE_INTERVAL_BY_TIMEFRAME,
    compute_confirmed_swing_low,
    compute_dynamic_lots,
    compute_premium_stop_loss,
    compute_swing_low_trailing_stop,
    detect_signals,
    fetch_today_candles,
    is_signal_stale,
)

logger = logging.getLogger(__name__)

MAX_LOTS_PER_TRADE = 3  # mirrors MAX_FUTURES_LOTS_PER_TRADE - same safety clamp, own constant so this file has no live-order-validation dependency


def _current_option_price(position: dict) -> float | None:
    cache = market_data.get_cache()
    key = f"NFO:{position['option_tradingsymbol']}"
    quote = cache["option_quotes"].get(key) or cache.get("rolled_forward_option_quotes", {}).get(key)
    return quote["last_price"] if quote else None


def _fetch_option_candles_today(kite, instrument_token: int, timeframe: str) -> list[dict]:
    if ist_time.before_market_open_today():
        return []
    interval = KITE_INTERVAL_BY_TIMEFRAME.get(timeframe, "5minute")
    return kite.historical_data(instrument_token, ist_time.market_open_today_ist(), ist_time.now_ist(), interval)


def _paper_fill(transaction_type: str, price: float) -> dict:
    """Simulates a fill at the given live price - see this module's own
    docstring for why this never calls order_service/kite.place_order."""
    return {"order_id": f"PAPER-{uuid.uuid4().hex[:10]}", "status": "paper_fill", "transaction_type": transaction_type, "price": price}


def _finalize_close(position: dict, exit_price: float, reason: str) -> None:
    points = exit_price - position["entry_price"]  # always BUY-to-open (CE or PE), so always long premium
    state_store.log_vwap_slope_signal({
        "event": "exit", "reason": reason, "position": position,
        "exit_price": exit_price, "points": points,
        "pnl_inr": points * position["quantity"],
    })
    state_store.close_vwap_slope_position(position["id"])


def _is_trailing_active(position: dict, price: float) -> bool:
    entry = position["entry_price"]
    initial_risk = entry - position["stop_loss"]
    if initial_risk <= 0:
        return False
    if position.get("trailing_active", False):
        return True
    unrealized = price - entry
    if unrealized >= STRATEGY_TRAIL_TRIGGER_R * initial_risk:
        state_store.update_vwap_slope_position(position["id"], {"trailing_active": True})
        return True
    return False


def _manage_open_positions(kite, timeframe: str) -> None:
    positions = state_store.get_vwap_slope_positions()
    if not positions:
        return

    for position in positions:
        price = _current_option_price(position)
        if price is None:
            continue

        hit_stop = price <= position["stop_loss"]
        trailing_active = _is_trailing_active(position, price)
        hit_target = not trailing_active and price >= position["target"]

        hit_trail_stop = False
        if trailing_active:
            option_candles = _fetch_option_candles_today(kite, position["option_instrument_token"], timeframe)
            candles_since_entry = [c for c in option_candles if str(c["date"]) >= position["entry_time"]]
            prior_trailing_stop = position.get("trailing_stop", position["stop_loss"])
            trailing_stop = compute_swing_low_trailing_stop(prior_trailing_stop, candles_since_entry)
            if trailing_stop != prior_trailing_stop:
                state_store.update_vwap_slope_position(position["id"], {"trailing_stop": trailing_stop})
            hit_trail_stop = price <= trailing_stop

        if hit_stop:
            _finalize_close(position, position["stop_loss"], "stop_loss")
        elif hit_trail_stop:
            _finalize_close(position, position["trailing_stop"], "trail_stop")
        elif hit_target:
            _finalize_close(position, position["target"], "target")
        elif ist_time.is_past_ist_time("15:15"):
            _finalize_close(position, price, "eod_squareoff")


def _enter_position(signal: dict, kite, timeframe: str) -> None:
    option = options_selector.select_strike_by_delta(kite, signal["direction"], premium_max=STRATEGY_PREMIUM_MAX)
    if option is None:
        state_store.log_vwap_slope_signal({
            "event": "entry_skipped",
            "reason": "no_strike_in_delta_band",
            "signal": {**signal, "date": str(signal["date"])},
        })
        return

    entry_premium = option["ltp"]
    option_candles_today = _fetch_option_candles_today(kite, option["instrument_token"], timeframe)
    swing_low = compute_confirmed_swing_low(option_candles_today)
    if swing_low is None:
        swing_low = min((c["low"] for c in option_candles_today), default=None)
    max_stoploss_points = entry_premium * STRATEGY_MAX_STOPLOSS_PCT
    stop_loss_premium = compute_premium_stop_loss(entry_premium, swing_low, max_stoploss_points)
    risk = entry_premium - stop_loss_premium
    target_premium = entry_premium + STRATEGY_TARGET_RR_RATIO * risk

    dynamic_lots = compute_dynamic_lots(kite, risk, option["lot_size"])
    if dynamic_lots is None:
        lots = STRATEGY_LOTS_PER_TRADE
    elif dynamic_lots < 1:
        state_store.log_vwap_slope_signal({
            "event": "entry_skipped",
            "reason": "insufficient_margin",
            "signal": {**signal, "date": str(signal["date"])},
            "option": option,
        })
        return
    else:
        lots = min(dynamic_lots, MAX_LOTS_PER_TRADE)

    quantity = lots * option["lot_size"]
    order_result = _paper_fill("BUY", entry_premium)

    state_store.add_vwap_slope_position({
        "direction": signal["direction"],
        "stop_loss": stop_loss_premium,
        "target": target_premium,
        "entry_underlying_price": signal["entry_price"],
        "option_tradingsymbol": option["tradingsymbol"],
        "option_instrument_token": option["instrument_token"],
        "option_strike": option["strike"],
        "option_expiry": option["expiry"],
        "option_expiry_type": option["expiry_type"],
        "entry_delta": option["delta"],
        "entry_price": entry_premium,
        "quantity": quantity,
        "entry_time": str(signal["date"]),
        "entry_order_id": order_result["order_id"],
    })
    state_store.increment_vwap_slope_trades_today()
    state_store.log_vwap_slope_signal({
        "event": "entry",
        "signal": {**signal, "date": str(signal["date"])},
        "option": option,
        "order_result": order_result,
    })


def _check_for_entry_signal(kite, bias_candles: list[dict], entry_candles: list[dict], timeframe: str, max_trades_per_day: int) -> None:
    if state_store.get_vwap_slope_trades_today() >= max_trades_per_day:
        return

    if len(bias_candles) < 2 or len(entry_candles) < 2:
        return

    signals = detect_signals(
        bias_candles, entry_candles,
        require_slope=True,
        slope_lookback_candles=VWAP_SLOPE_STRATEGY_SLOPE_LOOKBACK_CANDLES,
        slope_min_points=VWAP_SLOPE_STRATEGY_SLOPE_MIN_POINTS,
    )
    if not signals:
        return

    latest = signals[-1]
    latest_date_str = str(latest["date"])
    if state_store.get_vwap_slope_last_processed_signal_at() == latest_date_str:
        return

    state_store.set_vwap_slope_last_processed_signal_at(latest_date_str)

    if is_signal_stale(latest["date"]):
        state_store.log_vwap_slope_signal({
            "event": "entry_skipped",
            "reason": "signal_stale",
            "signal": {**latest, "date": str(latest["date"])},
            "detail": f"Signal is older than {SIGNAL_MAX_STALENESS_MINUTES} minutes - market has likely moved on",
        })
        return

    _enter_position(latest, kite, timeframe)


def _tick() -> None:
    if not kite_client.is_authenticated():
        return

    kite = kite_client.get_kite()
    future = instruments.current_nifty_future(kite)
    if not future:
        return

    settings = state_store.get_vwap_slope_settings()
    timeframe = "1m"
    bias_candles = fetch_today_candles(kite, future, "5m")
    entry_candles = fetch_today_candles(kite, future, timeframe)

    # Position monitoring runs regardless of the enabled flag - disabling new
    # entries must never leave an already-open (paper) position unmonitored.
    _manage_open_positions(kite, timeframe)

    if settings["enabled"]:
        _check_for_entry_signal(kite, bias_candles, entry_candles, timeframe, settings["max_trades_per_day"])


async def strategy_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(_tick)
        except Exception:
            logger.exception("vwap-slope strategy tick failed")
        await asyncio.sleep(VWAP_SLOPE_STRATEGY_LOOP_SECONDS)
