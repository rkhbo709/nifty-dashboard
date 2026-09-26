"""SMC (Smart Money Concepts / ICT) strategy: signal TIMING runs on the
NIFTY 50 INDEX's own candles (not the future - options settle against the
index, so structure/entries are detected on the same instrument being
traded) across TWO timeframes (a BIAS timeframe for structure - liquidity
pools, BOS/CHoCH, the dealing range/premium-discount split - fetched over
SMC_BIAS_LOOKBACK_DAYS of history, not just today, since real structure
needs more than a few intraday candles to exist at all; and an ENTRY
timeframe for the actual order-block/FVG retest and confirmation candle,
today-only, see app.services.smc_detection), but what's actually
bought/sold is a current-week NIFTY OPTION selected by delta
(app.services.options_selector) - a CALL for a LONG signal, a PUT for a
SHORT signal, always BUY-to-open - the exact same execution model as
vwap_strategy/orb_strategy.

The one genuine difference from VWAP/ORB: the INITIAL stop-loss is derived
from the order block/FVG's own structure level (a real underlying price),
not a swing-low/flat cap - see compute_structure_stop_loss for how that
underlying distance gets converted into premium terms via the option's own
entry delta. Once that initial premium stop is set, everything downstream
(target, trailing via the option's own confirmed swing low once 1R profit
is reached, EOD square-off) is completely unchanged from VWAP/ORB.
"""
import asyncio
import datetime
import logging
import time

from kiteconnect.exceptions import KiteException

from app import ist_time, kite_client, state_store
from app.config import (
    RISK_CONTROL_DAILY_LOSS_LIMIT_PCT,
    SIGNAL_MAX_STALENESS_MINUTES,
    SMC_BIAS_LOOKBACK_DAYS,
    SMC_BIAS_TIMEFRAME,
    SMC_CLOSE_GRACE_PERIOD_SECONDS,
    SMC_ENTRY_TIMEFRAME,
    SMC_ENTRY_WINDOW_END,
    SMC_ENTRY_WINDOW_START,
    SMC_EOD_SQUAREOFF_TIME,
    SMC_EQUAL_LEVEL_TOLERANCE_PCT,
    SMC_LOOP_SECONDS,
    SMC_LOTS_PER_TRADE,
    SMC_MAX_CLOSE_ATTEMPTS,
    SMC_MAX_STOPLOSS_POINTS,
    SMC_RETEST_WINDOW_CANDLES,
    SMC_SWEEP_LOOKBACK_CANDLES,
    SMC_TARGET_RR_RATIO,
    SMC_TRAIL_TRIGGER_R,
)
from app.services import indicators, instruments, market_bias, market_data, options_selector, order_service, premium_exit, risk_control, smc_detection
from app.services.order_fill import cancel_order_safe, order_filled, wait_for_entry_fill
from app.services.vwap_strategy import (
    KITE_INTERVAL_BY_TIMEFRAME,
    align_adx_to_candles,
    compute_premium_spike_ratio,
    compute_swing_low_trailing_stop,
    fetch_today_candles,
    is_signal_stale,
)

logger = logging.getLogger(__name__)

# Yesterday's high/low (for the PDH/PDL liquidity pool) never changes
# intraday - cached per calendar day so the live loop (every
# SMC_LOOP_SECONDS) doesn't re-fetch it every tick.
_prior_day_cache: dict = {"date": None, "high": None, "low": None}


def _previous_trading_day(day: datetime.date) -> datetime.date:
    prev = day - datetime.timedelta(days=1)
    while prev.weekday() >= 5:  # skip weekends; a holiday just comes back with <2 candles
        prev -= datetime.timedelta(days=1)
    return prev


def get_prior_day_high_low(kite, instrument: dict) -> tuple[float | None, float | None]:
    today = ist_time.now_ist().date()
    if _prior_day_cache["date"] == today:
        return _prior_day_cache["high"], _prior_day_cache["low"]

    prev_day = _previous_trading_day(today)
    interval = KITE_INTERVAL_BY_TIMEFRAME.get(SMC_BIAS_TIMEFRAME, "15minute")
    candles = premium_exit.fetch_day_candles(kite, instrument["instrument_token"], prev_day, interval)

    high = max((c["high"] for c in candles), default=None)
    low = min((c["low"] for c in candles), default=None)
    _prior_day_cache.update({"date": today, "high": high, "low": low})
    return high, low


def compute_structure_stop_loss(
    entry_premium: float, entry_delta: float, entry_underlying_price: float,
    structure_level_price: float, max_stoploss_points: float,
) -> float:
    """The option's own stop, in premium terms, derived from the order
    block/FVG's far edge (a real underlying price level) rather than a
    swing low - converts that underlying distance into an equivalent
    premium distance using the option's own entry delta (a standard
    first-order approximation: premium move ~= delta x underlying move),
    then tightens to max_stoploss_points same as
    vwap_strategy.compute_premium_stop_loss. A bought option (CE or PE) is
    always long premium once held, so this is always entry minus a
    (positive) distance - no direction branching needed."""
    underlying_distance = abs(entry_underlying_price - structure_level_price)
    premium_distance = min(abs(entry_delta) * underlying_distance, max_stoploss_points)
    return entry_premium - premium_distance


def chart_payload(bias_candles: list[dict], entry_candles: list[dict], prior_day_high, prior_day_low) -> dict:
    """JSON-serializable payload for the live "today" chart - mirrors
    vwap_strategy.chart_payload/orb_strategy.chart_payload's shape (candles
    are the ENTRY timeframe's, since that's what a retest/confirmation
    actually happens on and what the frontend marks signals against;
    bollinger/rsi/macd computed off that same series)."""
    signals = (
        smc_detection.detect_smc_signals(
            bias_candles, entry_candles, prior_day_high, prior_day_low,
            SMC_EQUAL_LEVEL_TOLERANCE_PCT, SMC_SWEEP_LOOKBACK_CANDLES, SMC_RETEST_WINDOW_CANDLES,
            SMC_ENTRY_WINDOW_START, SMC_ENTRY_WINDOW_END, SMC_TARGET_RR_RATIO,
        )
        if bias_candles and entry_candles else []
    )
    bollinger = indicators.compute_bollinger_bands(entry_candles) if entry_candles else {"upper": [], "middle": [], "lower": []}
    rsi = indicators.compute_rsi(entry_candles) if entry_candles else []
    macd = indicators.compute_macd(entry_candles) if entry_candles else {"macd": [], "signal": [], "histogram": []}
    return {
        "candles": [{**c, "date": str(c["date"])} for c in entry_candles],
        "signals": [{**s, "date": str(s["date"])} for s in signals],
        "bollinger": bollinger,
        "rsi": rsi,
        "macd": macd,
    }


def option_chart_payload(kite, position: dict, timeframe: str) -> dict:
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
    try:
        preview = order_service.preview(order)
        return order_service.place(preview["confirmation_token"], confirm=True), None
    except (order_service.OrderValidationError, KiteException) as e:
        logger.exception("smc strategy order failed: %s", order)
        return None, str(e)


def _finalize_close(position: dict, pending: dict) -> None:
    """The pending close's order is confirmed FILLED - logs the real "exit"
    event (with realized points/pnl_inr, see app.services.pnl_report) and
    actually removes the position from tracking."""
    exit_price = pending["exit_price"]
    state_store.log_smc_signal({
        "event": "exit", "reason": pending["reason"], "position": position,
        "exit_price": exit_price,
        "points": exit_price - position["entry_price"],
        "pnl_inr": (exit_price - position["entry_price"]) * position["quantity"],
    })
    state_store.close_smc_position(position["id"])
    risk_control.check_and_pause_on_losing_streak()


def _attempt_close(kite, position: dict, reason: str, exit_price: float) -> None:
    """Same fill-verification/bounded-retry design as
    vwap_strategy._attempt_close (see its docstring for the full reasoning -
    identical here, just SMC's own config/state_store calls): never assumes
    a submitted closing order has filled just because Kite accepted it,
    waits SMC_CLOSE_GRACE_PERIOD_SECONDS, then cancels-and-retries up to
    SMC_MAX_CLOSE_ATTEMPTS times before flagging the position for manual
    intervention rather than silently dropping it from tracking while it
    may still be open for real."""
    prior = position.get("pending_close")
    now = ist_time.now_ist()
    grace_elapsed = prior is not None and (
        now - datetime.datetime.fromisoformat(prior["attempted_at"])
    ).total_seconds() >= SMC_CLOSE_GRACE_PERIOD_SECONDS

    if prior is not None and not grace_elapsed:
        if prior.get("order_id") and order_filled(kite, prior["order_id"]):
            _finalize_close(position, prior)
        return

    attempt_number = position.get("close_attempt_count", 0) + 1
    if prior is not None and attempt_number > SMC_MAX_CLOSE_ATTEMPTS:
        state_store.log_smc_signal({
            "event": "close_failed_manual_intervention_required", "reason": reason, "position": position,
            "detail": (
                f"Close did not fill after {SMC_MAX_CLOSE_ATTEMPTS} attempts - stopped retrying "
                "automatically. Check the broker account directly and clear this position manually."
            ),
        })
        state_store.update_smc_position(position["id"], {"needs_manual_intervention": True})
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
        "source": f"strategy:smc:exit:{reason}",
    })
    pending_now = {
        "reason": reason, "exit_price": exit_price,
        "order_id": result.get("order_id") if result else None,
        "error": error, "attempted_at": str(now),
    }
    state_store.log_smc_signal({
        "event": "exit_attempted", "reason": reason, "position": position, "order_result": result, "detail": error,
        "attempt_number": attempt_number,
    })
    state_store.update_smc_position(position["id"], {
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
    if unrealized >= SMC_TRAIL_TRIGGER_R * initial_risk:
        state_store.update_smc_position(position["id"], {"trailing_active": True})
        return True
    return False


def _manage_open_positions(kite, timeframe: str) -> None:
    positions = state_store.get_smc_positions()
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
                state_store.update_smc_position(position["id"], {"trailing_stop": trailing_stop})
            hit_trail_stop = price <= trailing_stop

        if hit_stop:
            _attempt_close(kite, position, "stop_loss", price)
        elif hit_trail_stop:
            _attempt_close(kite, position, "trail_stop", price)
        elif hit_target:
            _attempt_close(kite, position, "target", price)
        elif ist_time.is_past_ist_time(SMC_EOD_SQUAREOFF_TIME):
            _attempt_close(kite, position, "eod_squareoff", price)


def _enter_position(signal: dict, kite, timeframe: str, bias: dict | None = None) -> None:
    option = options_selector.select_strike_by_delta(kite, signal["direction"])
    if option is None:
        state_store.log_smc_signal({
            "event": "entry_skipped",
            "reason": "no_strike_in_delta_band",
            "signal": {**signal, "date": str(signal["date"])},
        })
        return

    quantity = SMC_LOTS_PER_TRADE * option["lot_size"]
    result, error = _submit_order({
        "tradingsymbol": option["tradingsymbol"],
        "exchange": "NFO",
        "transaction_type": "BUY",  # always BUY to open - CE for LONG, PE for SHORT
        "quantity": quantity,
        "order_type": "MARKET",
        "product": "MIS",
        "source": "strategy:smc:entry",
    })

    log_entry = {
        "event": "entry",
        "signal": {**signal, "date": str(signal["date"])},
        "option": option,
        "order_result": result,
        "bias": bias,  # advisory only - see _check_for_entry_signal, doesn't gate the trade
    }
    if result is None:
        state_store.log_smc_signal({**log_entry, "event": "entry_failed", "detail": error})
        return

    # Kite ACCEPTING the order (result is not None) only means it was
    # placed, never that it executed - the real 2026-07-22 incident this
    # guards against: this exact order got CANCELLED (a margin rejection,
    # Straddle already had capital locked up) and the strategy recorded a
    # position anyway, believing it held a short PE that never actually
    # existed in the account. Never record a position for an order that
    # didn't actually fill - see order_fill.wait_for_entry_fill's docstring.
    order_id = result.get("order_id")
    if not order_id or not wait_for_entry_fill(kite, order_id):
        if order_id:
            cancel_order_safe(kite, order_id)
        state_store.log_smc_signal({
            **log_entry, "event": "entry_not_filled",
            "detail": "Order was accepted but did not fill in time - cancelled, no position recorded.",
        })
        return

    entry_premium = option["ltp"]
    stop_loss_premium = compute_structure_stop_loss(
        entry_premium, option["delta"], signal["entry_price"], signal["structure_level"], SMC_MAX_STOPLOSS_POINTS,
    )
    risk = entry_premium - stop_loss_premium
    target_premium = entry_premium + SMC_TARGET_RR_RATIO * risk
    # See vwap_strategy.compute_premium_spike_ratio's docstring - the
    # 2026-07-17 incident that motivated this was an ORB trade, but the
    # same "bought at the peak of the option's own short-lived spike"
    # failure mode could just as easily hit SMC.
    option_candles_today = _fetch_option_candles_today(kite, option["instrument_token"], timeframe)
    log_entry["entry_premium_spike_ratio"] = compute_premium_spike_ratio(option_candles_today, entry_premium)

    state_store.add_smc_position({
        "direction": signal["direction"],
        "stop_loss": stop_loss_premium,
        "target": target_premium,
        "entry_underlying_price": signal["entry_price"],
        "structure_level": signal["structure_level"],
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
    state_store.increment_smc_trades_today()
    state_store.log_smc_signal(log_entry)


def _check_for_entry_signal(
    kite, bias_candles: list[dict], entry_candles: list[dict],
    prior_day_high: float | None, prior_day_low: float | None, timeframe: str,
    max_trades_per_day: int,
) -> None:
    # Only one SMC position open at a time - a fresh signal while one is
    # already live is skipped rather than stacking a second concurrent
    # position in this strategy.
    if state_store.get_smc_positions():
        return

    if state_store.get_smc_trades_today() >= max_trades_per_day:
        return

    if len(bias_candles) < 3 or not entry_candles:
        return

    signals = smc_detection.detect_smc_signals(
        bias_candles, entry_candles, prior_day_high, prior_day_low,
        SMC_EQUAL_LEVEL_TOLERANCE_PCT, SMC_SWEEP_LOOKBACK_CANDLES, SMC_RETEST_WINDOW_CANDLES,
        SMC_ENTRY_WINDOW_START, SMC_ENTRY_WINDOW_END, SMC_TARGET_RR_RATIO,
    )
    if not signals:
        return

    latest = signals[-1]
    latest_date_str = str(latest["date"])
    if state_store.get_smc_last_processed_signal_at() == latest_date_str:
        return

    state_store.set_smc_last_processed_signal_at(latest_date_str)

    # Refuse a stale signal - see vwap_strategy._check_for_entry_signal /
    # config.SIGNAL_MAX_STALENESS_MINUTES for the real 2026-07-20 incident
    # this guards against (this exact strategy entered on a 3-hour-old
    # signal once the auto-pause below lifted).
    if is_signal_stale(latest["date"]):
        state_store.log_smc_signal({
            "event": "entry_skipped",
            "reason": "signal_stale",
            "signal": {**latest, "date": str(latest["date"])},
            "detail": f"Signal is older than {SIGNAL_MAX_STALENESS_MINUTES} minutes - market has likely moved on",
        })
        return

    # Auto risk control - see vwap_strategy._check_for_entry_signal for the
    # full reasoning (app.services.risk_control).
    if risk_control.entries_paused():
        state_store.log_smc_signal({
            "event": "entry_skipped",
            "reason": "auto_paused_consecutive_losses",
            "signal": {**latest, "date": str(latest["date"])},
            "detail": "New entries auto-paused after consecutive losing trades",
        })
        return

    # Combined daily loss limit - see app.services.risk_control.daily_loss_limit_hit.
    if risk_control.daily_loss_limit_hit(kite):
        state_store.log_smc_signal({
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


# Bias-timeframe history for structure detection - a longer window than
# fetch_today_candles (see SMC_BIAS_LOOKBACK_DAYS), so its own cache, keyed
# on (instrument_token, timeframe) like fetch_today_candles. smc_detection's
# swing/pool/BOS/CHoCH/dealing-range functions are all index-relative and
# don't assume the series starts at today's market open, so spanning
# multiple days here needs no change on that side - only the entry
# timeframe's candles (still today-only) are ever actually rendered as the
# chart's visible series (see chart_payload).
BIAS_CANDLES_CACHE_TTL_SECONDS = 10
_bias_candles_cache: dict = {}  # (instrument_token, timeframe) -> {"candles": [...], "fetched_at": float}


def fetch_bias_candles(kite, instrument: dict, timeframe: str, lookback_days: int = SMC_BIAS_LOOKBACK_DAYS) -> list[dict]:
    cache_key = (instrument["instrument_token"], timeframe)
    cached = _bias_candles_cache.get(cache_key)
    if cached and time.time() - cached["fetched_at"] < BIAS_CANDLES_CACHE_TTL_SECONDS:
        return cached["candles"]

    interval = KITE_INTERVAL_BY_TIMEFRAME.get(timeframe, "15minute")
    now = ist_time.now_ist()
    from_dt = now - datetime.timedelta(days=lookback_days)
    candles = kite.historical_data(instrument["instrument_token"], from_dt, now, interval)
    _bias_candles_cache[cache_key] = {"candles": candles, "fetched_at": time.time()}
    return candles


def _nifty_index_instrument(kite) -> dict | None:
    token = instruments.nifty_index_instrument_token(kite)
    return {"instrument_token": token} if token else None


def _tick() -> None:
    if not kite_client.is_authenticated():
        return

    kite = kite_client.get_kite()
    index = _nifty_index_instrument(kite)
    if not index:
        return

    settings = state_store.get_smc_settings()
    bias_candles = fetch_bias_candles(kite, index, settings["bias_timeframe"])
    entry_candles = fetch_today_candles(kite, index, settings["entry_timeframe"])

    # Position monitoring runs regardless of the enabled flag - disabling new
    # entries must never leave an already-open real position unmonitored.
    _manage_open_positions(kite, settings["entry_timeframe"])

    if settings["enabled"]:
        prior_day_high, prior_day_low = get_prior_day_high_low(kite, index)
        _check_for_entry_signal(
            kite, bias_candles, entry_candles, prior_day_high, prior_day_low, settings["entry_timeframe"],
            settings["max_trades_per_day"],
        )


async def strategy_loop() -> None:
    while True:
        try:
            # See vwap_strategy.strategy_loop's comment - _tick() blocks on
            # real Kite calls (now a heavier one too, since fetch_bias_candles
            # fetches SMC_BIAS_LOOKBACK_DAYS of history, not just today), so
            # it must run off the event loop.
            await asyncio.to_thread(_tick)
        except Exception:
            logger.exception("smc strategy tick failed")
        await asyncio.sleep(SMC_LOOP_SECONDS)
