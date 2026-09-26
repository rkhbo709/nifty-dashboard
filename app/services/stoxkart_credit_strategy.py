"""Independent Credit Spread instance on the Stoxkart account, mirroring
app.services.vwap_credit_strategy's post-2026-08-24 design (immediate entry
on a non-stale signal, no OI-confirmation gate - see that module's own
docstring for why the gate was removed) - "independent" in the sense
decided 2026-09-01: same NIFTY signal, wholly separate execution.

- Signal detection is 100% Stoxkart-sourced as of 2026-09-06 -
  vwap_strategy.detect_signals fed by app.services.stoxkart_candles
  (OHLCV candles built from Stoxkart's own live quotes, since Stoxkart has
  no historical candle API of its own to fetch a real series from). This
  originally reused Kite's own candles instead (the signal is about the
  underlying market's own price action, identical regardless of which
  broker executes it, so reusing Kite's felt like free reuse rather than
  duplicated work) - but Kite's login lapsing repeatedly made that
  dependency the actual operational bottleneck: Stoxkart's own side would
  be healthy and authenticated while the whole strategy sat idle because
  Kite wasn't. Now only stoxkart_client needs to be authenticated - see
  _tick.
- Spot price for the Black-Scholes delta/IV math also moved off Kite's
  index quote onto Stoxkart's own NIFTY future last-price
  (stoxkart_market_data's cache) - a near-dated future trades close enough
  to spot for this math, and this was the last remaining Kite read in this
  file.
- Strike selection, pricing, sizing, and order placement are 100%
  Stoxkart-specific: app.services.stoxkart_instruments/stoxkart_market_data
  for the option chain/quotes, app.services.stoxkart_order_service for
  orders, its own Firestore state (state_store's stoxkart_credit_* section).
- decide_exit_reason and estimate_risk_at_stop are REUSED directly from
  vwap_credit_strategy - pure decision math, not broker-specific.
- risk_control.entries_paused() (the consecutive-loss auto-pause) is reused
  as-is too - genuinely account-wide by design (see that module's own
  docstring: "either one... pauses everyone").

Entry and exit fill verification (app.services.stoxkart_order_fill) is
built in from the start here - entries wait_for_entry_fill and
cancel_order_safe/unwind on a no-fill, exits retry across ticks with a
grace period up to CREDIT_MAX_CLOSE_ATTEMPTS before flagging
needs_manual_intervention, same shape as straddle_strategy's own
_attempt_close/_finalize_close. Worth noting: this makes the Stoxkart
entry path MORE verified than the Kite-side Credit Spread's own
_open_legs currently is - the original code review this session flagged
Credit/Straddle's Kite entries as still missing wait_for_entry_fill
(VWAP/ORB/SMC already have it, Credit/Straddle don't yet) - not a gap
carried over here, a real difference. See stoxkart_order_fill's own
docstring for why the order-book field names it depends on are still
UNVERIFIED against a real fill (no real order has been placed yet).

KNOWN GAPS, not oversights - flagged here rather than silently shipped:
1. No real-margin verification endpoint has been found/confirmed for
   Stoxkart (Kite's Credit Spread caps lots via kite.basket_order_margins;
   nothing equivalent is documented for Stoxkart). Position sizing here is
   simply CREDIT_LOTS_PER_TRADE lots, fixed - the real backstop is
   STOXKART_MAX_LOTS_PER_TRADE at the order-service layer, not a
   risk-based calculation this file can't actually verify against real
   available margin.
2. No Stoxkart-specific daily-loss-limit gate - risk_control.
   daily_loss_limit_hit(kite) is Kite-margin-specific and only combines
   Kite-side event collections; a Stoxkart equivalent would need its own
   margin source (/funds) and event collection, not yet built.
3. Real order placement (stoxkart_order_service.place with dry_run=False)
   has never been exercised against Stoxkart's actual /orders/normal
   endpoint - only dry_run has been tested end-to-end. The fill-
   verification wiring above is therefore itself unverified against a real
   fill too - it will run the first time a real (non-dry-run) order goes
   through, and should be checked by hand against the logged raw order-
   book entry the first time that happens (see stoxkart_order_fill).
4. Stoxkart-built candles carry NO overnight/prior-day history (reset fresh
   each day - see stoxkart_candles' own docstring) - signal quality in the
   first stretch after market open each day is weaker than Kite's version
   ever was, purely because there are fewer candles to compute VWAP/SMA/ADX
   over yet. This self-heals within the trading day as candles accumulate;
   not a bug, just a real, different characteristic from the Kite-sourced
   version.
"""
import asyncio
import datetime
import logging

from app import ist_time, state_store, stoxkart_client
from app.config import (
    CREDIT_BIAS_TIMEFRAME,
    CREDIT_CLOSE_GRACE_PERIOD_SECONDS,
    CREDIT_ENTRY_TIMEFRAME,
    CREDIT_EOD_SQUAREOFF_TIME,
    CREDIT_LOOP_SECONDS,
    CREDIT_LOTS_PER_TRADE,
    CREDIT_MAX_CLOSE_ATTEMPTS,
    CREDIT_SIGNAL_MAX_STALENESS_MINUTES,
    RISK_FREE_RATE,
)
from app.services import options_pricing, options_selector, risk_control
from app.services import stoxkart_candles, stoxkart_instruments, stoxkart_market_data, stoxkart_order_service
from app.services import vwap_strategy
from app.services.stoxkart_order_fill import cancel_order_safe as _cancel_order_safe, order_filled as _order_filled, wait_for_entry_fill as _wait_for_entry_fill
from app.services.vwap_credit_strategy import decide_exit_reason, estimate_risk_at_stop

logger = logging.getLogger(__name__)


def current_credit_spread_cost(position: dict) -> float | None:
    """Net mark-to-market cost to close the spread right now, from
    Stoxkart's own quote cache - mirrors vwap_credit_strategy's own
    function, for Stoxkart's position shape (short_token/long_token instead
    of short_tradingsymbol/long_tradingsymbol)."""
    option_quotes = stoxkart_market_data.get_cache().get("credit_option_quotes", {})
    short_quote = option_quotes.get(f"NFO:{position['short_token']}")
    long_quote = option_quotes.get(f"NFO:{position['long_token']}")
    if not short_quote or not long_quote:
        return None
    return short_quote["last_price"] - long_quote["last_price"]


def current_short_leg_delta(position: dict) -> float | None:
    """Recomputes the short leg's current delta from its live Stoxkart
    premium, against Stoxkart's own NIFTY future last-price as the spot
    proxy (see module docstring - no Kite dependency left at all as of
    2026-09-06). None if either input is missing, same "skip this tick's
    stop check rather than act on a bad number" convention as the Kite-side
    version."""
    option_quotes = stoxkart_market_data.get_cache().get("credit_option_quotes", {})
    short_quote = option_quotes.get(f"NFO:{position['short_token']}")
    spot = stoxkart_market_data.get_cache().get("future_last_price")
    if not short_quote or spot is None:
        return None

    T = options_selector._years_to_expiry(position["expiry"])
    option_type = "PE" if position["direction"] == "LONG" else "CE"
    sigma = options_pricing.implied_volatility(
        short_quote["last_price"], spot, position["short_strike"], T, RISK_FREE_RATE, option_type,
    )
    if sigma is None:
        return None
    return options_pricing.bs_delta(spot, position["short_strike"], T, RISK_FREE_RATE, sigma, option_type)


def _submit_order(order: dict) -> tuple[dict | None, str | None]:
    """Returns (result, error) - error is None on success. Catches broadly
    (not just OrderValidationError) because a real Stoxkart API failure
    surfaces as RuntimeError (stoxkart_client's own error envelope) or a
    raw requests exception, not a typed exception the way KiteException is -
    same reasoning as vwap_credit_strategy._submit_order: letting either
    escape would abort the whole tick mid-entry/mid-close instead of
    failing this one leg and moving on."""
    try:
        preview = stoxkart_order_service.preview(order)
        return stoxkart_order_service.place(preview["confirmation_token"], confirm=True), None
    except Exception as e:
        logger.exception("stoxkart credit spread strategy order failed: %s", order)
        return None, str(e)


def _unwind_legs(opened_legs: list[dict]) -> None:
    """Reverses every leg successfully opened AND CONFIRMED FILLED so far -
    called when a later leg in the same entry fails to place or fill, so a
    partial spread never sits open untracked. Only ever called with legs
    that passed wait_for_entry_fill in _open_legs below - an unfilled leg is
    cancelled there directly instead, never reversed (there's nothing filled
    to reverse)."""
    for leg in opened_legs:
        reverse_action = "BUY" if leg["action"] == "SELL" else "SELL"
        _submit_order({
            "token": leg["token"], "exchange": "NFO", "action": reverse_action,
            "quantity": leg["quantity"], "order_type": "MARKET", "product_type": "CARRYFORWARD",
        })


def _open_legs(legs_spec: list[dict], option_quotes: dict) -> dict:
    """legs_spec: [{"token","action","quantity"}, ...] - short leg first,
    then the protective long leg. Each leg is placed, then
    wait_for_entry_fill'd before being trusted as "opened" - an order that
    doesn't fill in time is cancelled and treated as a failure (unwinding
    whatever prior legs DID fill), never silently recorded as a position
    that doesn't really exist at the broker (see module docstring re: the
    real 2026-07-22 smc_strategy incident this pattern exists to prevent).
    Returns {"legs": [...], "entry_credit": float} on success, {"error":
    "..."} otherwise."""
    opened = []
    for leg in legs_spec:
        quote = option_quotes.get(f"NFO:{leg['token']}")
        if not quote:
            _unwind_legs(opened)
            return {"error": f"no live quote cached for token {leg['token']}"}

        result, error = _submit_order({
            "token": leg["token"], "exchange": "NFO",
            "action": leg["action"], "quantity": leg["quantity"],
            "order_type": "MARKET", "product_type": "CARRYFORWARD",
        })
        if result is None:
            _unwind_legs(opened)
            return {"error": f"{leg['token']} {leg['action']}: {error}"}

        order_id = result.get("order_id")
        if not order_id or not _wait_for_entry_fill(order_id):
            if order_id:
                _cancel_order_safe(order_id)
            _unwind_legs(opened)
            return {"error": f"{leg['token']} {leg['action']}: order accepted but never confirmed filled"}

        opened.append({**leg, "entry_price": quote["last_price"], "order_id": order_id})

    entry_credit = sum(
        leg["entry_price"] if leg["action"] == "SELL" else -leg["entry_price"]
        for leg in opened
    )
    return {"legs": opened, "entry_credit": entry_credit}


def _finalize_close(position: dict, pending: dict) -> None:
    """Every leg confirmed filled - logs the real exit and clears the
    position. Mirrors straddle_strategy's own _finalize_close."""
    exit_cost = pending["exit_cost"]
    points = position["entry_credit"] - exit_cost
    pnl_inr = points * position["quantity"]
    state_store.set_stoxkart_credit_position(None)
    state_store.log_stoxkart_credit_event({
        "event": "exit", "reason": pending["reason"], "position": position,
        "exit_cost": exit_cost, "points": points, "pnl_inr": pnl_inr,
    })
    risk_control.check_and_pause_on_losing_streak()


def _attempt_close(position: dict, reason: str, exit_cost: float) -> None:
    """One step of closing a position - called both to START a close and,
    on every later tick while one is in flight, to check on/retry it.
    Directly mirrors vwap_credit_strategy._attempt_close (which itself
    mirrors straddle_strategy's): never assumes a submitted order has
    filled just because Stoxkart accepted it; a leg whose PRIOR attempt
    already filled is never resubmitted; a leg still pending after
    CREDIT_CLOSE_GRACE_PERIOD_SECONDS has its stale order cancelled and a
    fresh one submitted, up to CREDIT_MAX_CLOSE_ATTEMPTS total. Once that
    cap is hit, the position is flagged needs_manual_intervention and the
    strategy stops touching it entirely until a human clears it."""
    prior = position.get("pending_close")
    prior_legs_by_token = {leg["token"]: leg for leg in prior["legs"]} if prior else {}

    now = ist_time.now_ist()
    grace_elapsed = prior is not None and (
        now - datetime.datetime.fromisoformat(prior["attempted_at"])
    ).total_seconds() >= CREDIT_CLOSE_GRACE_PERIOD_SECONDS

    if prior is not None and not grace_elapsed:
        if all(leg["order_id"] and _order_filled(leg["order_id"]) for leg in prior["legs"]):
            _finalize_close(position, prior)
        return

    attempt_number = position.get("close_attempt_count", 0) + 1
    if prior is not None and attempt_number > CREDIT_MAX_CLOSE_ATTEMPTS:
        state_store.log_stoxkart_credit_event({
            "event": "close_failed_manual_intervention_required", "reason": reason, "position": position,
            "detail": (
                f"Close did not fill after {CREDIT_MAX_CLOSE_ATTEMPTS} attempts - stopped retrying "
                "automatically. Check the Stoxkart account directly and clear this position manually."
            ),
        })
        state_store.update_stoxkart_credit_position({"needs_manual_intervention": True})
        return

    new_legs = []
    all_confirmed_filled = True
    for leg in position["legs"]:
        prior_leg = prior_legs_by_token.get(leg["token"])
        if prior_leg and prior_leg["order_id"] and _order_filled(prior_leg["order_id"]):
            new_legs.append(prior_leg)  # already closed for real - never resubmit
            continue

        all_confirmed_filled = False
        if prior_leg and prior_leg["order_id"]:
            _cancel_order_safe(prior_leg["order_id"])  # stale/unfilled - clear it before retrying

        closing_action = "BUY" if leg["action"] == "SELL" else "SELL"
        result, error = _submit_order({
            "token": leg["token"], "exchange": "NFO", "action": closing_action,
            "quantity": leg["quantity"], "order_type": "MARKET", "product_type": "CARRYFORWARD",
        })
        new_legs.append({
            "token": leg["token"],
            "order_id": result.get("order_id") if result else None,
            "error": error,
        })

    state_store.log_stoxkart_credit_event({
        "event": "exit_attempted", "reason": reason, "position": position, "legs": new_legs,
        "attempt_number": attempt_number,
    })

    pending_now = {"reason": reason, "exit_cost": exit_cost, "legs": new_legs, "attempted_at": str(now)}
    if all_confirmed_filled:
        _finalize_close(position, pending_now)
        return

    state_store.update_stoxkart_credit_position({
        "close_attempt_count": attempt_number,
        "pending_close": pending_now,
    })


def _manage_open_position() -> None:
    position = state_store.get_stoxkart_credit_position()
    if not position:
        return

    if position.get("needs_manual_intervention"):
        return  # a human needs to clear this - see the close_failed event

    if position.get("pending_close"):
        _attempt_close(position, position["pending_close"]["reason"], position["pending_close"]["exit_cost"])
        return

    cost = current_credit_spread_cost(position)
    if cost is None:
        return

    current_delta = current_short_leg_delta(position)
    is_expiry_day = ist_time.now_ist().date() == datetime.date.fromisoformat(position["expiry"])
    reason = decide_exit_reason(
        position["entry_credit"], cost, current_delta,
        past_eod_time=is_expiry_day and ist_time.is_past_ist_time(CREDIT_EOD_SQUAREOFF_TIME),
    )
    if reason:
        _attempt_close(position, reason, cost)


def _enter_position(direction: str, signal: dict) -> None:
    option_meta = stoxkart_market_data.get_cache().get("credit_option_meta", {})
    if not option_meta.get("expiry"):
        state_store.log_stoxkart_credit_event({"event": "entry_skipped", "reason": "no_option_chain"})
        return

    index_quote = market_data.get_cache()["equity_quotes"].get(NIFTY_INDEX_KEY)
    if not index_quote:
        state_store.log_stoxkart_credit_event({"event": "entry_skipped", "reason": "no_index_quote"})
        return
    spot = index_quote["last_price"]
    T = options_selector._years_to_expiry(option_meta["expiry"])

    option_quotes = stoxkart_market_data.get_cache().get("credit_option_quotes", {})
    ce_keys = option_meta["by_type"].get("CE", [])
    pe_keys = option_meta["by_type"].get("PE", [])
    candidate_prices = {
        key: q["last_price"]
        for key, q in option_quotes.items()
        if key in ce_keys or key in pe_keys
        if q.get("last_price")
    }

    strikes = options_selector.select_credit_spread_strikes(
        direction, candidate_prices, option_meta["strikes_by_key"], ce_keys, pe_keys, spot, T,
    )
    if strikes is None:
        state_store.log_stoxkart_credit_event({"event": "entry_skipped", "reason": "no_credit_spread_strikes"})
        return
    short_leg, long_leg = strikes["short"], strikes["long"]

    entry_credit = short_leg["ltp"] - long_leg["ltp"]
    if entry_credit <= 0:
        state_store.log_stoxkart_credit_event({
            "event": "entry_skipped", "reason": "non_positive_credit",
            "detail": f"short {short_leg['token']}@{short_leg['ltp']} vs long {long_leg['token']}@{long_leg['ltp']}",
        })
        return

    spread_width = abs(short_leg["strike"] - long_leg["strike"])
    max_loss_per_share = spread_width - entry_credit

    option_type = "PE" if direction == "LONG" else "CE"
    sigma = options_pricing.implied_volatility(short_leg["ltp"], spot, short_leg["strike"], T, RISK_FREE_RATE, option_type)
    risk_at_stop = estimate_risk_at_stop(
        entry_credit, spot, short_leg["strike"], long_leg["strike"], T, sigma, option_type,
    ) if sigma is not None else None

    # Fixed lot size, not risk-based - see module docstring KNOWN GAPS #1.
    # STOXKART_MAX_LOTS_PER_TRADE at the order-service layer is the real cap.
    quantity = CREDIT_LOTS_PER_TRADE * short_leg["lot_size"]

    legs_spec = [
        {"token": short_leg["token"], "action": "SELL", "quantity": quantity},
        {"token": long_leg["token"], "action": "BUY", "quantity": quantity},
    ]
    opened = _open_legs(legs_spec, option_quotes)
    if "error" in opened:
        state_store.log_stoxkart_credit_event({
            "event": "entry_failed", "reason": "credit_spread_leg_order_failed", "detail": opened["error"],
        })
        return
    legs, real_entry_credit = opened["legs"], opened["entry_credit"]

    position = {
        "direction": direction,
        "short_token": short_leg["token"], "short_strike": short_leg["strike"],
        "entry_delta": short_leg["delta"],
        "long_token": long_leg["token"], "long_strike": long_leg["strike"],
        "expiry": option_meta["expiry"], "expiry_type": option_meta["expiry_type"],
        "legs": legs,
        "quantity": quantity, "entry_credit": real_entry_credit, "spread_width": spread_width,
        "max_loss_per_share": max_loss_per_share, "risk_at_stop_per_share": risk_at_stop,
        "entry_time": str(ist_time.now_ist()),
        "signal": {**signal, "date": str(signal["date"])},
    }
    state_store.set_stoxkart_credit_position(position)
    state_store.increment_stoxkart_credit_trades_today()
    state_store.log_stoxkart_credit_event({"event": "entry", "position": position})


def _check_for_entry_signal(bias_candles: list[dict], entry_candles: list[dict], max_trades_per_day: int) -> None:
    if state_store.get_stoxkart_credit_position():
        return
    if state_store.get_stoxkart_credit_trades_today() >= max_trades_per_day:
        return
    if len(bias_candles) < 2 or len(entry_candles) < 2:
        return

    signals = vwap_strategy.detect_signals(bias_candles, entry_candles)
    if not signals:
        return

    latest = signals[-1]
    latest_date_str = str(latest["date"])
    if state_store.get_stoxkart_credit_last_processed_signal_at() == latest_date_str:
        return
    state_store.set_stoxkart_credit_last_processed_signal_at(latest_date_str)

    if vwap_strategy.is_signal_stale(latest["date"], max_age_minutes=CREDIT_SIGNAL_MAX_STALENESS_MINUTES):
        state_store.log_stoxkart_credit_event({
            "event": "entry_skipped", "reason": "signal_stale",
            "signal": {**latest, "date": str(latest["date"])},
        })
        return

    # Genuinely account-wide by design (see risk_control's own docstring) -
    # reused as-is. No Stoxkart-specific daily-loss-limit gate yet - see
    # module docstring KNOWN GAPS #3.
    if risk_control.entries_paused():
        state_store.log_stoxkart_credit_event({
            "event": "entry_skipped", "reason": "auto_paused_consecutive_losses",
            "signal": {**latest, "date": str(latest["date"])},
            "detail": "New entries auto-paused after consecutive losing trades",
        })
        return

    _enter_position(latest["direction"], latest)


def _tick() -> None:
    # Both brokers must be authenticated - Kite for the signal (candles),
    # Stoxkart for everything execution-side.
    if not kite_client.is_authenticated() or not stoxkart_client.is_authenticated():
        return

    kite = kite_client.get_kite()
    future = instruments.current_nifty_future(kite)
    if not future:
        return

    settings = state_store.get_stoxkart_credit_settings()
    bias_candles = vwap_strategy.fetch_today_candles(kite, future, CREDIT_BIAS_TIMEFRAME)
    entry_candles = vwap_strategy.fetch_today_candles(kite, future, CREDIT_ENTRY_TIMEFRAME)

    # Position monitoring runs regardless of the enabled flag, same
    # principle as every other strategy - disabling new entries must never
    # leave an open real position unmonitored.
    _manage_open_position()

    if settings["enabled"]:
        _check_for_entry_signal(bias_candles, entry_candles, settings["max_trades_per_day"])


async def strategy_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(_tick)
        except Exception:
            logger.exception("stoxkart credit spread strategy tick failed")
        await asyncio.sleep(CREDIT_LOOP_SECONDS)
