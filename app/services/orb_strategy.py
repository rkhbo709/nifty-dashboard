"""ORB (Opening Range Breakout) strategy: signal TIMING runs on the current
NIFTY future's candles, but what's actually bought/sold is a current-week
NIFTY OPTION selected by delta (app.services.options_selector) - a CALL for a
LONG signal, a PUT for a SHORT signal, always BUY-to-open (never writing/
selling naked options) - exactly the same execution model as
app.services.vwap_strategy. Once a position is open, EVERYTHING about its
exit (stop, target, trailing stop) runs on the OPTION'S OWN premium, not the
underlying future's price - see vwap_strategy's module docstring for why; the
mechanism itself (compute_premium_stop_loss, compute_swing_low_trailing_stop)
is reused here completely unchanged.

Pattern: the opening range is the future's own high/low over the first
ORB_RANGE_MINUTES of the day (09:15 onward). Once that range has finished
forming, a LONG signal fires the first time a candle's WHOLE range clears
above the range high (low > range_high, not just its close) AND it closes
green AND its volume is at least ORB_VOLUME_SURGE_MULTIPLIER times the
rolling average - a single, one-shot confirmation, deliberately lighter than
VWAP's filter stack (no EMA trend/slope requirement - the breakout itself is
meant to be the signal). SHORT mirrors below the range low. Only the FIRST
such breakout per direction fires - once price has already broken out, it
isn't a fresh break anymore, so no signal re-fires while a trend continues.

detect_orb_signals()/compute_opening_range() are pure functions - no Kite, no
I/O - so the pattern logic itself is fully unit-testable against constructed
candle sequences. Everything below that talks to Kite/Firestore/the order bot
mirrors vwap_strategy.py's own orchestration almost verbatim, with its own
Firestore-backed state (own enable flag, own positions, own event log) so it
never interacts with the VWAP strategy's.
"""
import asyncio
import datetime
import logging

from kiteconnect.exceptions import KiteException

from app import ist_time, kite_client, state_store
from app.config import (
    ORB_CLOSE_GRACE_PERIOD_SECONDS,
    ORB_ENTRY_WINDOW_END,
    ORB_EOD_SQUAREOFF_TIME,
    ORB_LOOP_SECONDS,
    ORB_LOTS_PER_TRADE,
    ORB_MAX_CLOSE_ATTEMPTS,
    ORB_MAX_STOPLOSS_POINTS,
    ORB_RANGE_MINUTES,
    ORB_STOPLOSS_BUFFER_POINTS,
    ORB_TARGET_RR_RATIO,
    ORB_TRAIL_TRIGGER_R,
    ORB_VOLUME_AVG_WINDOW,
    ORB_VOLUME_SURGE_MULTIPLIER,
    RISK_CONTROL_DAILY_LOSS_LIMIT_PCT,
    SIGNAL_MAX_STALENESS_MINUTES,
)
from app.services import indicators, instruments, market_bias, market_data, options_selector, order_service, risk_control
from app.services.order_fill import cancel_order_safe, order_filled, wait_for_entry_fill
from app.services.vwap_strategy import (
    KITE_INTERVAL_BY_TIMEFRAME,
    align_adx_to_candles,
    compute_premium_spike_ratio,
    compute_premium_stop_loss,
    compute_swing_low_trailing_stop,
    compute_volume_average_series,
    fetch_recent_candles,
    fetch_today_candles,
    is_signal_stale,
)

logger = logging.getLogger(__name__)


def compute_opening_range(candles: list[dict], range_minutes: int = ORB_RANGE_MINUTES) -> dict | None:
    """The high/low of every candle in the first range_minutes of the day
    (09:15 up to but not including 09:15 + range_minutes) - the breakout
    level this strategy actually trades off. Returns None if no candle falls
    in that window yet (too early in the day, or no candles at all)."""
    if not candles:
        return None

    open_time = candles[0]["date"].replace(hour=9, minute=15, second=0, microsecond=0)
    range_end = open_time + datetime.timedelta(minutes=range_minutes)
    in_range = [c for c in candles if open_time <= c["date"] < range_end]
    if not in_range:
        return None

    return {
        "high": max(c["high"] for c in in_range),
        "low": min(c["low"] for c in in_range),
        "range_end": range_end,
    }


def _in_entry_window(candle_date, start_hh_mm: str, end: str) -> bool:
    hh_mm = candle_date.strftime("%H:%M")
    return start_hh_mm <= hh_mm <= end


def detect_orb_signals(
    candles: list[dict],
    stoploss_buffer: float = ORB_STOPLOSS_BUFFER_POINTS,
    target_rr: float = ORB_TARGET_RR_RATIO,
    volume_surge_multiplier: float = ORB_VOLUME_SURGE_MULTIPLIER,
    volume_avg_window: int = ORB_VOLUME_AVG_WINDOW,
    entry_window_end: str = ORB_ENTRY_WINDOW_END,
    range_minutes: int = ORB_RANGE_MINUTES,
    max_stoploss_points: float = ORB_MAX_STOPLOSS_POINTS,
) -> list[dict]:
    """Returns every LONG/SHORT signal found across the whole candle
    sequence, in order - same {"date","direction","entry_price","stop_loss",
    "target","criteria"} shape as vwap_strategy.detect_signals, so both
    plug into the same chart/backtest machinery. stop_loss/target here are
    the underlying-based figures for chart display only (the range high/low
    minus/plus stoploss_buffer) - actual position exits run entirely on the
    option's own premium, computed fresh at entry time (see _enter_position)."""
    opening_range = compute_opening_range(candles, range_minutes)
    if opening_range is None:
        return []

    range_high, range_low, range_end = opening_range["high"], opening_range["low"], opening_range["range_end"]
    volume_averages = compute_volume_average_series(candles, window=volume_avg_window)
    range_end_hh_mm = range_end.strftime("%H:%M")

    signals = []
    prev_above_high = prev_below_low = False

    for candle, vol_avg in zip(candles, volume_averages):
        if candle["date"] < range_end:
            continue

        close = candle["close"]
        above_high = candle["low"] > range_high
        below_low = candle["high"] < range_low
        in_window = _in_entry_window(candle["date"], range_end_hh_mm, entry_window_end)
        volume_ok = vol_avg <= 0 or candle.get("volume", 0) >= volume_surge_multiplier * vol_avg
        green_candle = close > candle["open"]
        red_candle = close < candle["open"]

        if above_high and not prev_above_high and in_window and volume_ok and green_candle:
            stop_loss = range_high - stoploss_buffer
            risk = min(close - stop_loss, max_stoploss_points)
            signals.append({
                "date": candle["date"], "direction": "LONG", "entry_price": close,
                "stop_loss": close - risk, "target": close + target_rr * risk,
                "criteria": {
                    "range_breakout": True, "volume_surge": volume_ok,
                    "candle_color": green_candle, "entry_window": in_window,
                },
            })
        elif below_low and not prev_below_low and in_window and volume_ok and red_candle:
            stop_loss = range_low + stoploss_buffer
            risk = min(stop_loss - close, max_stoploss_points)
            signals.append({
                "date": candle["date"], "direction": "SHORT", "entry_price": close,
                "stop_loss": close + risk, "target": close - target_rr * risk,
                "criteria": {
                    "range_breakout": True, "volume_surge": volume_ok,
                    "candle_color": red_candle, "entry_window": in_window,
                },
            })

        prev_above_high = above_high
        prev_below_low = below_low

    return signals


def chart_payload(candles: list[dict]) -> dict:
    """JSON-serializable {candles, opening_range, signals, bollinger, rsi,
    macd} for a candle series - shared by the live "today" chart and the
    backtest's per-day chart. Mirrors vwap_strategy.chart_payload's shape,
    substituting the opening range for VWAP's own line series."""
    opening_range = compute_opening_range(candles) if candles else None
    signals = detect_orb_signals(candles) if candles else []
    bollinger = indicators.compute_bollinger_bands(candles) if candles else {"upper": [], "middle": [], "lower": []}
    rsi = indicators.compute_rsi(candles) if candles else []
    macd = indicators.compute_macd(candles) if candles else {"macd": [], "signal": [], "histogram": []}
    return {
        "candles": [{**c, "date": str(c["date"])} for c in candles],
        "opening_range": (
            {"high": opening_range["high"], "low": opening_range["low"], "range_end": str(opening_range["range_end"])}
            if opening_range else None
        ),
        "signals": [{**s, "date": str(s["date"])} for s in signals],
        "bollinger": bollinger,
        "rsi": rsi,
        "macd": macd,
    }


def option_chart_payload(kite, position: dict, timeframe: str) -> dict:
    """The currently-held option's own candles for today, alongside its
    swing low/high so far - identical purpose to
    vwap_strategy.option_chart_payload, own copy since it lives in this
    strategy's own module (position shape is the same)."""
    if ist_time.before_market_open_today():
        return {"candles": [], "swing_low": None, "swing_high": None, "entry": None}

    interval = KITE_INTERVAL_BY_TIMEFRAME.get(timeframe, "5minute")
    candles = kite.historical_data(
        position["option_instrument_token"], ist_time.market_open_today_ist(), ist_time.now_ist(), interval
    )
    if not candles:
        return {"candles": [], "swing_low": None, "swing_high": None, "entry": None}

    return {
        "candles": [{**c, "date": str(c["date"])} for c in candles],
        "swing_low": min(c["low"] for c in candles),
        "swing_high": max(c["high"] for c in candles),
        "entry": {
            "date": position["entry_time"],
            "price": position["entry_price"],
            "direction": position["direction"],
        },
    }


def _current_option_price(position: dict) -> float | None:
    """Falls back to rolled_forward_option_quotes - the entry may have
    rolled to next week's contract near expiry (see
    options_selector.select_strike_by_delta's min_days_to_expiry), which
    the plain nearest-expiry cache wouldn't have quotes for."""
    cache = market_data.get_cache()
    key = f"NFO:{position['option_tradingsymbol']}"
    quote = cache["option_quotes"].get(key) or cache.get("rolled_forward_option_quotes", {}).get(key)
    return quote["last_price"] if quote else None


def _fetch_option_candles_today(kite, instrument_token: int, timeframe: str) -> list[dict]:
    if ist_time.before_market_open_today():
        return []

    interval = KITE_INTERVAL_BY_TIMEFRAME.get(timeframe, "5minute")
    return kite.historical_data(
        instrument_token, ist_time.market_open_today_ist(), ist_time.now_ist(), interval
    )


def _submit_order(order: dict) -> tuple[dict | None, str | None]:
    """Returns (result, error) - error is None on success. Both our own
    pre-flight checks (OrderValidationError) AND a real rejection from Kite
    itself (KiteException) must be caught here - letting either escape would
    abort the whole tick before it finishes, leaving the same signal to be
    retried indefinitely instead of failing once and moving on (see the
    identical reasoning in vwap_strategy._submit_order)."""
    try:
        preview = order_service.preview(order)
        return order_service.place(preview["confirmation_token"], confirm=True), None
    except (order_service.OrderValidationError, KiteException) as e:
        logger.exception("orb strategy order failed: %s", order)
        return None, str(e)


def _finalize_close(position: dict, pending: dict) -> None:
    """The pending close's order is confirmed FILLED - logs the real "exit"
    event (with realized points/pnl_inr, see app.services.pnl_report) and
    actually removes the position from tracking."""
    exit_price = pending["exit_price"]
    state_store.log_orb_signal({
        "event": "exit", "reason": pending["reason"], "position": position,
        "exit_price": exit_price,
        "points": exit_price - position["entry_price"],
        "pnl_inr": (exit_price - position["entry_price"]) * position["quantity"],
    })
    state_store.close_orb_position(position["id"])
    risk_control.check_and_pause_on_losing_streak()


def _attempt_close(kite, position: dict, reason: str, exit_price: float) -> None:
    """Same fill-verification/bounded-retry design as
    vwap_strategy._attempt_close (see its docstring for the full reasoning -
    identical here, just ORB's own config/state_store calls): never assumes
    a submitted closing order has filled just because Kite accepted it,
    waits ORB_CLOSE_GRACE_PERIOD_SECONDS, then cancels-and-retries up to
    ORB_MAX_CLOSE_ATTEMPTS times before flagging the position for manual
    intervention rather than silently dropping it from tracking while it
    may still be open for real."""
    prior = position.get("pending_close")
    now = ist_time.now_ist()
    grace_elapsed = prior is not None and (
        now - datetime.datetime.fromisoformat(prior["attempted_at"])
    ).total_seconds() >= ORB_CLOSE_GRACE_PERIOD_SECONDS

    if prior is not None and not grace_elapsed:
        if prior.get("order_id") and order_filled(kite, prior["order_id"]):
            _finalize_close(position, prior)
        return

    attempt_number = position.get("close_attempt_count", 0) + 1
    if prior is not None and attempt_number > ORB_MAX_CLOSE_ATTEMPTS:
        state_store.log_orb_signal({
            "event": "close_failed_manual_intervention_required", "reason": reason, "position": position,
            "detail": (
                f"Close did not fill after {ORB_MAX_CLOSE_ATTEMPTS} attempts - stopped retrying "
                "automatically. Check the broker account directly and clear this position manually."
            ),
        })
        state_store.update_orb_position(position["id"], {"needs_manual_intervention": True})
        return

    if prior is not None and prior.get("order_id") and order_filled(kite, prior["order_id"]):
        _finalize_close(position, prior)
        return

    if prior is not None and prior.get("order_id"):
        cancel_order_safe(kite, prior["order_id"])  # stale/unfilled - clear it before retrying

    result, error = _submit_order({
        "tradingsymbol": position["option_tradingsymbol"],
        "exchange": "NFO",
        "transaction_type": "SELL",
        "quantity": position["quantity"],
        "order_type": "MARKET",
        "product": "MIS",
        "source": f"strategy:orb:exit:{reason}",
    })
    pending_now = {
        "reason": reason, "exit_price": exit_price,
        "order_id": result.get("order_id") if result else None,
        "error": error, "attempted_at": str(now),
    }
    state_store.log_orb_signal({
        "event": "exit_attempted", "reason": reason, "position": position, "order_result": result, "detail": error,
        "attempt_number": attempt_number,
    })
    state_store.update_orb_position(position["id"], {
        "close_attempt_count": attempt_number,
        "pending_close": pending_now,
    })


def _is_trailing_active(position: dict, price: float) -> bool:
    entry = position["entry_price"]
    initial_risk = entry - position["stop_loss"]
    if initial_risk <= 0:
        return False

    if position.get("trailing_active", False):
        return True

    unrealized = price - entry
    if unrealized >= ORB_TRAIL_TRIGGER_R * initial_risk:
        state_store.update_orb_position(position["id"], {"trailing_active": True})
        return True
    return False


def _manage_open_positions(kite, timeframe: str) -> None:
    """Identical precedence/mechanism to vwap_strategy._manage_open_positions
    - stop first, then trailing stop, then target, then EOD square-off."""
    positions = state_store.get_orb_positions()
    if not positions:
        return

    for position in positions:
        if position.get("needs_manual_intervention"):
            continue  # a human needs to clear this - see the close_failed event

        if position.get("pending_close"):
            _attempt_close(kite, position, position["pending_close"]["reason"], position["pending_close"]["exit_price"])
            continue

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
                state_store.update_orb_position(position["id"], {"trailing_stop": trailing_stop})
            hit_trail_stop = price <= trailing_stop

        if hit_stop:
            _attempt_close(kite, position, "stop_loss", price)
        elif hit_trail_stop:
            _attempt_close(kite, position, "trail_stop", price)
        elif hit_target:
            _attempt_close(kite, position, "target", price)
        elif ist_time.is_past_ist_time(ORB_EOD_SQUAREOFF_TIME):
            _attempt_close(kite, position, "eod_squareoff", price)


def _enter_position(signal: dict, kite, timeframe: str, bias: dict | None = None) -> None:
    option = options_selector.select_strike_by_delta(kite, signal["direction"])
    if option is None:
        state_store.log_orb_signal({
            "event": "entry_skipped",
            "reason": "no_strike_in_delta_band",
            "signal": {**signal, "date": str(signal["date"])},
        })
        return

    quantity = ORB_LOTS_PER_TRADE * option["lot_size"]
    result, error = _submit_order({
        "tradingsymbol": option["tradingsymbol"],
        "exchange": "NFO",
        "transaction_type": "BUY",  # always BUY to open - CE for LONG, PE for SHORT
        "quantity": quantity,
        "order_type": "MARKET",
        "product": "MIS",
        "source": "strategy:orb:entry",
    })

    log_entry = {
        "event": "entry",
        "signal": {**signal, "date": str(signal["date"])},
        "option": option,
        "order_result": result,
        "bias": bias,  # advisory only - see _check_for_entry_signal, doesn't gate the trade
    }
    if result is None:
        state_store.log_orb_signal({**log_entry, "event": "entry_failed", "detail": error})
        return

    # Kite ACCEPTING the order (result is not None) only means it was
    # placed, never that it executed - see order_fill.wait_for_entry_fill's
    # docstring for the real 2026-07-22 incident (SMC) this guards against.
    # Never record a position for an order that didn't actually fill.
    order_id = result.get("order_id")
    if not order_id or not wait_for_entry_fill(kite, order_id):
        if order_id:
            cancel_order_safe(kite, order_id)
        state_store.log_orb_signal({
            **log_entry, "event": "entry_not_filled",
            "detail": "Order was accepted but did not fill in time - cancelled, no position recorded.",
        })
        return

    entry_premium = option["ltp"]
    option_candles_today = _fetch_option_candles_today(kite, option["instrument_token"], timeframe)
    swing_low = min((c["low"] for c in option_candles_today), default=None)
    stop_loss_premium = compute_premium_stop_loss(entry_premium, swing_low, ORB_MAX_STOPLOSS_POINTS)
    risk = entry_premium - stop_loss_premium
    target_premium = entry_premium + ORB_TARGET_RR_RATIO * risk
    # See vwap_strategy.compute_premium_spike_ratio's docstring - the
    # 2026-07-17 incident that motivated this was an ORB trade.
    log_entry["entry_premium_spike_ratio"] = compute_premium_spike_ratio(option_candles_today, entry_premium)

    state_store.add_orb_position({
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
        "entry_order_id": result.get("order_id"),
    })
    state_store.increment_orb_trades_today()
    state_store.log_orb_signal(log_entry)


def _check_for_entry_signal(
    kite, candles: list[dict], timeframe: str, max_trades_per_day: int,
) -> None:
    # Only one ORB position open at a time - a fresh signal while one is
    # already live is skipped rather than stacking a second concurrent
    # position in this strategy.
    if state_store.get_orb_positions():
        return

    if state_store.get_orb_trades_today() >= max_trades_per_day:
        return

    if len(candles) < 2:
        return

    signals = detect_orb_signals(candles)
    if not signals:
        return

    latest = signals[-1]
    latest_date_str = str(latest["date"])
    if state_store.get_orb_last_processed_signal_at() == latest_date_str:
        return

    state_store.set_orb_last_processed_signal_at(latest_date_str)

    # Refuse a stale signal - see vwap_strategy._check_for_entry_signal /
    # config.SIGNAL_MAX_STALENESS_MINUTES for the real incident this guards
    # against.
    if is_signal_stale(latest["date"]):
        state_store.log_orb_signal({
            "event": "entry_skipped",
            "reason": "signal_stale",
            "signal": {**latest, "date": str(latest["date"])},
            "detail": f"Signal is older than {SIGNAL_MAX_STALENESS_MINUTES} minutes - market has likely moved on",
        })
        return

    # Auto risk control - see vwap_strategy._check_for_entry_signal for the
    # full reasoning (app.services.risk_control).
    if risk_control.entries_paused():
        state_store.log_orb_signal({
            "event": "entry_skipped",
            "reason": "auto_paused_consecutive_losses",
            "signal": {**latest, "date": str(latest["date"])},
            "detail": "New entries auto-paused after consecutive losing trades",
        })
        return

    # Combined daily loss limit - see app.services.risk_control.daily_loss_limit_hit.
    if risk_control.daily_loss_limit_hit(kite):
        state_store.log_orb_signal({
            "event": "entry_skipped",
            "reason": "daily_loss_limit_hit",
            "signal": {**latest, "date": str(latest["date"])},
            "detail": f"Today's combined realized loss has breached {RISK_CONTROL_DAILY_LOSS_LIMIT_PCT*100:.1f}% of available margin - no new entries until tomorrow.",
        })
        return

    # The live ADX regime gate was removed 2026-07-17 - see
    # vwap_strategy._check_for_entry_signal's comment for the full backtest
    # evidence (three independent tests, all net-negative for keeping it).

    # Cross-strategy direction conflict check removed 2026-08-09 - see
    # vwap_strategy._check_for_entry_signal's comment for the reasoning (it
    # was blocking far more real signals than the incident it guarded
    # against justified). This strategy's own single-position gate above
    # still stops it from stacking a second position.

    # Market-wide bias (PCR) is advisory only, not a gate - see
    # vwap_strategy._check_for_entry_signal for the full reasoning. Still
    # recorded alongside the entry for reference.
    bias = market_bias.get_live_bias()
    _enter_position(latest, kite, timeframe, bias)


def _tick() -> None:
    if not kite_client.is_authenticated():
        return

    kite = kite_client.get_kite()
    future = instruments.current_nifty_future(kite)
    if not future:
        return

    settings = state_store.get_orb_settings()
    candles = fetch_today_candles(kite, future, settings["timeframe"])

    # Position monitoring runs regardless of the enabled flag - disabling new
    # entries must never leave an already-open real position unmonitored.
    _manage_open_positions(kite, settings["timeframe"])

    if settings["enabled"]:
        _check_for_entry_signal(kite, candles, settings["timeframe"], settings["max_trades_per_day"])


async def strategy_loop() -> None:
    while True:
        try:
            # See vwap_strategy.strategy_loop's comment - _tick() blocks on
            # real Kite calls, so it must run off the event loop.
            await asyncio.to_thread(_tick)
        except Exception:
            logger.exception("orb strategy tick failed")
        await asyncio.sleep(ORB_LOOP_SECONDS)
