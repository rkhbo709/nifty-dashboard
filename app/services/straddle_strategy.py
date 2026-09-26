"""Short-premium strategy: once per trading day, classifies the market
regime (app.services.market_regime - ADX for trend strength, India VIX's
own percentile as an IV Rank proxy) and, depending on the result, sells a
straddle, sells an Iron Condor instead, or skips the day entirely:

- Trending (ADX high) -> skip regardless of volatility - a trend risks
  losing more to the wrong side of a short-premium position than theta can
  make back.
- Range-bound (ADX low) and IV Rank moderate/high -> sell a straddle (both
  a CE and PE at the strike nearest to spot) - decent premium, confirmed
  range.
- Range-bound but IV Rank also low -> sell an Iron Condor instead (short
  strikes further OTM at a target delta, protected by long wings further out
  still) - premium is thin, so the defined-risk structure suits the reduced
  reward better than a naked straddle.

Completely separate from the VWAP strategy (app.services.vwap_strategy) -
own enable flag, own position state, own event log, own backtest
(app.services.straddle_backtest).

Both structures are modeled as a generic list of "legs" (each SELL or BUY),
so entry/exit/mark-to-market logic doesn't need to special-case 2 vs 4 legs:
- Straddle: [SELL CE, SELL PE] - loss on the side that moves against it is
  large/undefined, capped only by the mechanisms below.
- Iron Condor: [SELL CE, SELL PE, BUY CE (further OTM), BUY PE (further OTM)]
  - the long legs bound the max loss structurally, independent of the
  mechanisms below.

REDESIGNED 2026-08-09 for Iron Condor specifically (the 2-leg ATM Straddle
path below is unchanged - see why in each function's own docstring): a real
45-day backtest showed the old same-day, EOD-squareoff version netting only
+Rs536.25, with a 25-point intraday profit target never firing even once
(Iron Condor's real intraday range is too small to hit it) - the fix is
structural, not a threshold tweak:

- Trades STRADDLE_MIN_DAYS_TO_EXPIRY's further-dated contract (the dedicated
  straddle_option_meta/straddle_option_quotes cache in market_data.py), not
  the current week's - real theta runway, mirroring Credit Spread's own
  2026-07-26 redesign (vwap_credit_strategy.py).
- EOD square-off (STRADDLE_EOD_SQUAREOFF_TIME) now only forces a close on
  the position's OWN expiry day - see _eod_close_due - so it genuinely holds
  overnight/multi-day the rest of the time.
- Self-healing: once EITHER short leg's live delta drifts to
  IRON_CONDOR_ADJUST_DELTA (see _check_delta_adjustment), the whole
  structure is closed and re-entered fresh at current spot - both sides
  re-centered together, not just the tested one, so the position's net
  delta is actually rebalanced rather than left skewed. Real professional
  Iron Condor adjustment practice (WebSearch-confirmed, not invented), and
  capped at ONE adjustment per position. This REPLACES the old net-cost
  roll (STRADDLE_ROLL_LOSS_MULTIPLE) for Iron Condor - that trigger is a
  lagging signal (net cost across all 4 legs) where the delta trigger is a
  leading one (a single leg getting tested), and one full re-center is
  enough real defense for a structure whose long wings already bound the
  max loss structurally.
- Hard stop-loss unchanged: once the net cost to close every leg reaches
  STRADDLE_STOPLOSS_MULTIPLE times the credit collected (default 2.0x), the
  position is closed outright and NOT re-entered - the final backstop,
  fires regardless of whether the one-time adjustment has already run.

The 2-leg ATM Straddle path keeps its OLD same-day/EOD/net-cost-roll
behavior entirely unchanged - it's empirically dormant (regime
classification returned "iron_condor" on 100% of real trading days in two
separate backtests this session, never "straddle" once), so redesigning its
own adjustment logic wasn't a justified priority.

Only one position is ever open at a time (a roll/adjustment replaces it in
place, not alongside), and only one entry decision is made per calendar
day: the first tick each day classifies the regime and acts on it (or
skips); the next regime classification happens the following day.
"""
import asyncio
import datetime
import logging

from kiteconnect.exceptions import KiteException

from app import ist_time, kite_client, state_store
from app.config import (
    IRON_CONDOR_ADJUST_DELTA,
    IRON_CONDOR_LOTS_PER_TRADE,
    NIFTY_INDEX_KEY,
    OPTIONS_MIN_DAYS_TO_EXPIRY,
    RISK_FREE_RATE,
    STRADDLE_CLOSE_GRACE_PERIOD_SECONDS,
    STRADDLE_ENTRY_WINDOW_START,
    STRADDLE_EOD_SQUAREOFF_TIME,
    STRADDLE_LOOP_SECONDS,
    STRADDLE_LOTS_PER_TRADE,
    STRADDLE_MAX_CLOSE_ATTEMPTS,
    STRADDLE_ROLL_LOSS_MULTIPLE,
    STRADDLE_STOPLOSS_MULTIPLE,
)
from app.services import instruments, market_data, market_regime, options_pricing, options_selector, order_service, risk_control
from app.services.order_fill import cancel_order_safe as _cancel_order_safe, order_filled as _order_filled

logger = logging.getLogger(__name__)


def _submit_order(order: dict) -> tuple[dict | None, str | None]:
    """Returns (result, error) - error is None on success. Both our own
    pre-flight checks (OrderValidationError) AND a real rejection from Kite
    itself (KiteException - margin shortfall, a risk check, a network blip
    on the live place_order call) must be caught here: letting either escape
    would abort the whole tick mid-entry, BEFORE day_state["entered_today"]
    gets persisted in _check_for_entry() - so a single broker-side rejection
    would otherwise re-classify the regime and retry the same doomed entry
    every tick for the rest of the day instead of failing once and moving
    on. The error string flows into the entry_failed event (see
    _open_legs/_enter_straddle/_enter_iron_condor) so a failure is
    diagnosable directly from the dashboard's event log, not just Cloud
    Run's own logs."""
    try:
        preview = order_service.preview(order)
        return order_service.place(preview["confirmation_token"], confirm=True), None
    except (order_service.OrderValidationError, KiteException) as e:
        logger.exception("straddle strategy order failed: %s", order)
        return None, str(e)


def _unwind_legs(opened_legs: list[dict]) -> None:
    """Reverses every leg successfully opened so far - called when a later
    leg in the same entry fails, so a partial multi-leg position never sits
    open untracked."""
    for leg in opened_legs:
        reverse_txn = "BUY" if leg["transaction_type"] == "SELL" else "SELL"
        _submit_order({
            "tradingsymbol": leg["tradingsymbol"], "exchange": "NFO", "transaction_type": reverse_txn,
            "quantity": leg["quantity"], "order_type": "MARKET", "product": "NRML",
            "source": "strategy:straddle:unwind",
        })


def _open_legs(legs_spec: list[dict], option_quotes: dict) -> dict:
    """legs_spec: [{"tradingsymbol","transaction_type","quantity"}, ...].
    Submits each leg's entry order in sequence; if any leg lacks a quote or
    fails to place, unwinds every leg opened so far and returns
    {"error": "..."} - never leaves a partial position open untracked.
    Returns {"legs": [...], "entry_credit": float} on success - entry_credit
    is net across all legs (SELL proceeds minus BUY cost, so an Iron
    Condor's long wings correctly reduce the credit collected). The error
    string (missing quote, or _submit_order's own failure reason) flows
    straight into the caller's entry_failed event for dashboard-visible
    diagnosis."""
    opened = []
    for leg in legs_spec:
        quote = option_quotes.get(f"NFO:{leg['tradingsymbol']}")
        if not quote:
            _unwind_legs(opened)
            return {"error": f"no live quote cached for {leg['tradingsymbol']}"}

        result, error = _submit_order({
            "tradingsymbol": leg["tradingsymbol"], "exchange": "NFO",
            "transaction_type": leg["transaction_type"], "quantity": leg["quantity"],
            "order_type": "MARKET", "product": "NRML", "source": "strategy:straddle:entry",
        })
        if result is None:
            _unwind_legs(opened)
            return {"error": f"{leg['tradingsymbol']} {leg['transaction_type']}: {error}"}

        opened.append({**leg, "entry_price": quote["last_price"]})

    entry_credit = sum(
        leg["entry_price"] if leg["transaction_type"] == "SELL" else -leg["entry_price"]
        for leg in opened
    )
    return {"legs": opened, "entry_credit": entry_credit}


def current_straddle_cost(position: dict) -> float | None:
    """Net mark-to-market cost to close every leg right now, from the same
    option quote cache market_data already refreshes on a loop (no extra
    Kite calls needed here): buying back a SELL leg costs its current price;
    selling a BUY leg (an Iron Condor's protective wings) returns its
    current price, so it's subtracted. None if any leg's quote isn't
    cached.

    Reads straddle_option_quotes for Iron Condor (STRADDLE_MIN_DAYS_TO_
    EXPIRY's further-dated chain, since it's held multi-day - see
    _enter_iron_condor), falling back to rolled_forward_option_quotes for
    any leg not found there - an Iron Condor already open when
    STRADDLE_MIN_DAYS_TO_EXPIRY itself changes (or simply as its own
    contract's days-to-expiry count drops below that threshold over the
    course of its own multi-day hold) would otherwise go silently
    unmonitored: cost never resolves, so _manage_straddle returns early
    every tick without ever reaching its stop-loss/adjustment/EOD checks.
    The 2-leg Straddle path reads rolled_forward_option_quotes only, same
    as before - it doesn't have this two-cache split to fall back across."""
    cache_keys = ("straddle_option_quotes", "rolled_forward_option_quotes") if position["structure"] == "iron_condor" else ("rolled_forward_option_quotes",)
    cache = market_data.get_cache()
    total = 0.0
    for leg in position["legs"]:
        quote = None
        for cache_key in cache_keys:
            quote = cache.get(cache_key, {}).get(f"NFO:{leg['tradingsymbol']}")
            if quote:
                break
        if not quote:
            return None
        total += quote["last_price"] if leg["transaction_type"] == "SELL" else -quote["last_price"]
    return total


def preview_strikes(kite, structure: str) -> dict | None:
    """Read-only: which strike(s) _enter_straddle/_enter_iron_condor would
    actually select right now for the given structure - same selection
    logic, but never touches orders or Firestore. Used by the status
    endpoint's regime preview so the dashboard can show which CE/PE the
    strategy would fire, not just which structure. Returns None if nothing
    resolvable right now (no option chain, no spot, no valid strike
    combination) - the same conditions that would make the real entry
    function log an entry_skipped event instead of opening a position."""
    if structure == "straddle":
        option_meta = instruments.nearest_expiry_nifty_options(kite, min_days_to_expiry=OPTIONS_MIN_DAYS_TO_EXPIRY)
        if not option_meta["expiry"]:
            return None

        index_quote = market_data.get_cache()["equity_quotes"].get(NIFTY_INDEX_KEY)
        if not index_quote:
            return None
        spot = index_quote["last_price"]

        pair = options_selector.select_atm_strike_pair(option_meta, spot)
        if pair is None:
            return None
        ce_meta, pe_meta = pair
        return {
            "structure": "straddle",
            "ce_tradingsymbol": ce_meta["tradingsymbol"], "ce_strike": ce_meta["strike"],
            "pe_tradingsymbol": pe_meta["tradingsymbol"], "pe_strike": pe_meta["strike"],
            "expiry": option_meta["expiry"], "expiry_type": option_meta["expiry_type"],
        }

    option_meta = market_data.get_cache().get("straddle_option_meta", {})
    if not option_meta.get("expiry"):
        return None

    index_quote = market_data.get_cache()["equity_quotes"].get(NIFTY_INDEX_KEY)
    if not index_quote:
        return None
    spot = index_quote["last_price"]

    T = options_selector._years_to_expiry(option_meta["expiry"])
    option_quotes = market_data.get_cache().get("straddle_option_quotes", {})
    ce_keys = option_meta["by_type"].get("CE", [])
    pe_keys = option_meta["by_type"].get("PE", [])
    candidate_prices = {
        key: q["last_price"]
        for key, q in option_quotes.items()
        if key in ce_keys or key in pe_keys
        if q.get("last_price")
    }
    strikes = options_selector.select_iron_condor_strikes(
        candidate_prices, option_meta["strikes_by_key"], ce_keys, pe_keys, spot, T,
    )
    if strikes is None:
        return None
    return {
        "structure": "iron_condor",
        "short_ce_tradingsymbol": strikes["short_ce"]["tradingsymbol"], "short_ce_strike": strikes["short_ce"]["strike"],
        "short_pe_tradingsymbol": strikes["short_pe"]["tradingsymbol"], "short_pe_strike": strikes["short_pe"]["strike"],
        "long_ce_tradingsymbol": strikes["long_ce"]["tradingsymbol"], "long_ce_strike": strikes["long_ce"]["strike"],
        "long_pe_tradingsymbol": strikes["long_pe"]["tradingsymbol"], "long_pe_strike": strikes["long_pe"]["strike"],
        "expiry": option_meta["expiry"], "expiry_type": option_meta["expiry_type"],
    }


def _enter_straddle(kite) -> bool:
    """Sells a CE and PE at the strike nearest to current spot. Called both
    for the day's first entry and for a roll (re-centering). Returns
    whether a position was actually opened - callers that only re-enter as
    part of a roll (see _finalize_close) need to know this, since a roll's
    close succeeding is NOT the same as its re-entry succeeding."""
    option_meta = instruments.nearest_expiry_nifty_options(kite, min_days_to_expiry=OPTIONS_MIN_DAYS_TO_EXPIRY)
    if not option_meta["expiry"]:
        state_store.log_straddle_event({"event": "entry_skipped", "reason": "no_option_chain"})
        return False

    index_quote = market_data.get_cache()["equity_quotes"].get(NIFTY_INDEX_KEY)
    if not index_quote:
        state_store.log_straddle_event({"event": "entry_skipped", "reason": "no_index_quote"})
        return False
    spot = index_quote["last_price"]

    pair = options_selector.select_atm_strike_pair(option_meta, spot)
    if pair is None:
        state_store.log_straddle_event({"event": "entry_skipped", "reason": "no_common_atm_strike"})
        return False
    ce_meta, pe_meta = pair

    option_quotes = market_data.get_cache().get("rolled_forward_option_quotes", {})
    quantity = STRADDLE_LOTS_PER_TRADE * ce_meta["lot_size"]
    legs_spec = [
        {"tradingsymbol": ce_meta["tradingsymbol"], "transaction_type": "SELL", "quantity": quantity},
        {"tradingsymbol": pe_meta["tradingsymbol"], "transaction_type": "SELL", "quantity": quantity},
    ]

    opened = _open_legs(legs_spec, option_quotes)
    if "error" in opened:
        state_store.log_straddle_event({
            "event": "entry_failed", "reason": "straddle_leg_order_failed", "detail": opened["error"],
        })
        return False
    legs, entry_credit = opened["legs"], opened["entry_credit"]

    position = {
        "structure": "straddle",
        "strike": ce_meta["strike"],
        "expiry": option_meta["expiry"],
        "expiry_type": option_meta["expiry_type"],
        "legs": legs,
        "entry_credit": entry_credit,
        "entry_time": str(ist_time.now_ist()),
    }
    state_store.set_straddle_position(position)
    state_store.log_straddle_event({"event": "entry", "position": position})
    return True


def _enter_iron_condor(kite) -> bool:
    """Sells a further-OTM CE/PE strangle, protected by long wings further
    OTM still. Called for the day's first entry, for a delta-triggered
    self-heal (see _check_delta_adjustment), and for the old net-cost roll
    (2-leg Straddle path only now - see _manage_straddle). Returns whether a
    position was actually opened - see _enter_straddle.

    Trades STRADDLE_MIN_DAYS_TO_EXPIRY's further-dated contract (via the
    dedicated straddle_option_meta/straddle_option_quotes cache in
    market_data.py), not the current week's - real theta runway for a
    position now held multi-day, same reasoning
    vwap_credit_strategy.py's own 2026-07-26 redesign already established
    for Credit Spread."""
    option_meta = market_data.get_cache().get("straddle_option_meta", {})
    if not option_meta.get("expiry"):
        state_store.log_straddle_event({"event": "entry_skipped", "reason": "no_option_chain"})
        return False

    index_quote = market_data.get_cache()["equity_quotes"].get(NIFTY_INDEX_KEY)
    if not index_quote:
        state_store.log_straddle_event({"event": "entry_skipped", "reason": "no_index_quote"})
        return False
    spot = index_quote["last_price"]
    T = options_selector._years_to_expiry(option_meta["expiry"])

    option_quotes = market_data.get_cache().get("straddle_option_quotes", {})
    ce_keys = option_meta["by_type"].get("CE", [])
    pe_keys = option_meta["by_type"].get("PE", [])
    candidate_prices = {
        key: q["last_price"]
        for key, q in option_quotes.items()
        if key in ce_keys or key in pe_keys
        if q.get("last_price")
    }

    strikes = options_selector.select_iron_condor_strikes(
        candidate_prices, option_meta["strikes_by_key"], ce_keys, pe_keys, spot, T,
    )
    if strikes is None:
        state_store.log_straddle_event({"event": "entry_skipped", "reason": "no_iron_condor_strikes"})
        return False

    quantity = IRON_CONDOR_LOTS_PER_TRADE * strikes["short_ce"]["lot_size"]
    legs_spec = [
        {"tradingsymbol": strikes["short_ce"]["tradingsymbol"], "transaction_type": "SELL", "quantity": quantity},
        {"tradingsymbol": strikes["short_pe"]["tradingsymbol"], "transaction_type": "SELL", "quantity": quantity},
        {"tradingsymbol": strikes["long_ce"]["tradingsymbol"], "transaction_type": "BUY", "quantity": quantity},
        {"tradingsymbol": strikes["long_pe"]["tradingsymbol"], "transaction_type": "BUY", "quantity": quantity},
    ]

    opened = _open_legs(legs_spec, option_quotes)
    if "error" in opened:
        state_store.log_straddle_event({
            "event": "entry_failed", "reason": "iron_condor_leg_order_failed", "detail": opened["error"],
        })
        return False
    legs, entry_credit = opened["legs"], opened["entry_credit"]

    position = {
        "structure": "iron_condor",
        "short_ce_strike": strikes["short_ce"]["strike"],
        "short_pe_strike": strikes["short_pe"]["strike"],
        "long_ce_strike": strikes["long_ce"]["strike"],
        "long_pe_strike": strikes["long_pe"]["strike"],
        "expiry": option_meta["expiry"],
        "expiry_type": option_meta["expiry_type"],
        "legs": legs,
        "entry_credit": entry_credit,
        "entry_time": str(ist_time.now_ist()),
    }
    state_store.set_straddle_position(position)
    state_store.log_straddle_event({"event": "entry", "position": position})
    return True


def _leg_option_type(leg: dict) -> str:
    return "CE" if leg["tradingsymbol"].endswith("CE") else "PE"


def _max_short_leg_delta(position: dict) -> float | None:
    """Recomputes both short legs' CURRENT delta from their live premium
    (same implied-vol-inversion + Black-Scholes pattern vwap_credit_
    strategy.current_short_leg_delta uses for Credit's own single short
    leg), returns whichever is larger in magnitude - the one closer to
    being tested. None if either leg's quote/spot isn't cached yet, so the
    caller skips the adjustment check for this tick rather than acting on a
    partial read. Falls back to rolled_forward_option_quotes same as
    current_straddle_cost - see that function's own docstring for why."""
    cache = market_data.get_cache()
    index_quote = cache["equity_quotes"].get(NIFTY_INDEX_KEY)
    if not index_quote:
        return None
    spot = index_quote["last_price"]
    T = options_selector._years_to_expiry(position["expiry"])

    deltas = []
    for leg in position["legs"]:
        if leg["transaction_type"] != "SELL":
            continue
        quote = cache.get("straddle_option_quotes", {}).get(f"NFO:{leg['tradingsymbol']}") or cache.get("rolled_forward_option_quotes", {}).get(f"NFO:{leg['tradingsymbol']}")
        if not quote:
            return None
        option_type = _leg_option_type(leg)
        strike = position["short_ce_strike"] if option_type == "CE" else position["short_pe_strike"]
        sigma = options_pricing.implied_volatility(quote["last_price"], spot, strike, T, RISK_FREE_RATE, option_type)
        if sigma is None:
            return None
        deltas.append(options_pricing.bs_delta(spot, strike, T, RISK_FREE_RATE, sigma, option_type))

    return max((abs(d) for d in deltas), default=None)


def _check_delta_adjustment(kite, position: dict, cost: float) -> bool:
    """Self-healing: once EITHER short leg's live delta drifts to
    IRON_CONDOR_ADJUST_DELTA, closes the WHOLE structure and re-enters fresh
    at current spot - both sides re-centered, not just the tested one
    (rolling only the tested side resets its delta but leaves the untested
    side wherever it drifted to, skewing the position's net delta rather
    than rebalancing it - see config.IRON_CONDOR_ADJUST_DELTA's own comment).
    This is real professional Iron Condor management (WebSearch-confirmed
    against real options-trading education sources, not invented): adjust
    once a short leg's delta drifts meaningfully past its entry band
    (IRON_CONDOR_SHORT_DELTA_MIN/MAX = 0.25-0.35), not continuous
    delta-hedging with futures - the same research flags that as
    impractical for retail (real transaction costs, needs multiple
    adjustments a day near expiry). Capped at ONE adjustment per position
    (adjustments_made) - starts the real close via the same retry-safe
    _attempt_close path "roll" already uses, only for Iron Condor (the 2-leg
    Straddle path is untouched, still uses the old net-cost roll - see
    _manage_straddle). Only called once the caller has already confirmed
    cost is BELOW the hard stop-loss threshold - a position already past
    that closes outright instead, no adjustment attempt. Returns whether an
    adjustment was actually STARTED this tick (caller skips its own
    remaining checks if so, since the position may have just been mutated
    to a pending_close state)."""
    if position.get("adjustments_made", 0) >= 1:
        return False

    delta = _max_short_leg_delta(position)
    if delta is None or delta < IRON_CONDOR_ADJUST_DELTA:
        return False

    _attempt_close(kite, position, "delta_adjustment", cost)
    return True


def _enter_structure(kite, structure: str) -> bool:
    if structure == "straddle":
        return _enter_straddle(kite)
    return _enter_iron_condor(kite)


def _finalize_close(kite, position: dict, pending: dict) -> None:
    """Every leg confirmed filled - logs the real "exit" event (with
    realized points/pnl_inr, see app.services.pnl_report) and actually
    clears the position. A "roll" only re-enters the same structure once
    the close is CONFIRMED, not just attempted - re-entering before knowing
    the old position actually closed risks two positions being open at
    once. rolls_today is only incremented if that re-entry actually
    succeeds (_enter_structure's return value) - a roll whose close
    completes but whose re-entry then fails (e.g. insufficient margin) is a
    real trade that ended flat, not a completed roll, and must not be
    counted as one on the dashboard."""
    exit_cost = pending["exit_cost"]
    points = position["entry_credit"] - exit_cost
    state_store.log_straddle_event({
        "event": "exit", "reason": pending["reason"], "position": position,
        "exit_cost": exit_cost,
        "points": points,
        "pnl_inr": points * position["legs"][0]["quantity"],
    })
    state_store.set_straddle_position(None)
    risk_control.check_and_pause_on_losing_streak()

    # A roll or delta_adjustment re-enters the same structure - respects
    # both auto-pauses exactly like a fresh entry would (see
    # vwap_strategy._check_for_entry_signal / app.services.risk_control), so
    # a losing streak or daily-loss breach this exit itself just triggered
    # doesn't get bypassed by rolling straight into a new position.
    if (
        pending["reason"] in ("roll", "delta_adjustment")
        and not risk_control.entries_paused()
        and not risk_control.daily_loss_limit_hit(kite)
    ):
        reentered = _enter_structure(kite, position["structure"])
        if reentered:
            if pending["reason"] == "roll":
                day_state = state_store.get_straddle_day_state()
                day_state["rolls_today"] = day_state.get("rolls_today", 0) + 1
                state_store.set_straddle_day_state(day_state)
            else:
                # The delta-triggered self-heal is capped at ONE use for the
                # position's whole lifetime, not per-day like rolls_today -
                # stamped on the freshly re-entered position itself so it
                # carries forward even though this is technically a new
                # Firestore document.
                state_store.update_straddle_position({"adjustments_made": 1})


def _attempt_close(kite, position: dict, reason: str, exit_cost: float) -> None:
    """One step of closing a position - called both to START a close and,
    on every later tick while one is in flight, to check on / retry it.
    Never assumes a submitted order has filled just because Kite accepted
    it: a leg whose PRIOR attempt already filled is never resubmitted
    (doing so would open a brand new position in that contract instead of
    closing it - exactly what caused the real incident this guards
    against); a leg still pending after STRADDLE_CLOSE_GRACE_PERIOD_SECONDS
    has its stale order cancelled and a fresh one submitted, up to
    STRADDLE_MAX_CLOSE_ATTEMPTS total - not an unbounded retry loop. Once
    that cap is hit, the position is flagged needs_manual_intervention and
    the strategy stops touching it entirely until a human clears it."""
    prior = position.get("pending_close")
    prior_legs_by_symbol = {leg["tradingsymbol"]: leg for leg in prior["legs"]} if prior else {}

    now = ist_time.now_ist()
    grace_elapsed = prior is not None and (
        now - datetime.datetime.fromisoformat(prior["attempted_at"])
    ).total_seconds() >= STRADDLE_CLOSE_GRACE_PERIOD_SECONDS

    if prior is not None and not grace_elapsed:
        # Still within this attempt's grace period - only check whether
        # everything has since filled (a genuine fill can be confirmed
        # early, no need to wait out the full grace period), never
        # resubmit anything yet.
        if all(leg["order_id"] and _order_filled(kite, leg["order_id"]) for leg in prior["legs"]):
            _finalize_close(kite, position, prior)
        return

    attempt_number = position.get("close_attempt_count", 0) + 1
    if prior is not None and attempt_number > STRADDLE_MAX_CLOSE_ATTEMPTS:
        state_store.log_straddle_event({
            "event": "close_failed_manual_intervention_required", "reason": reason, "position": position,
            "detail": (
                f"Close did not fill after {STRADDLE_MAX_CLOSE_ATTEMPTS} attempts - stopped retrying "
                "automatically. Check the broker account directly and clear this position manually."
            ),
        })
        state_store.update_straddle_position({"needs_manual_intervention": True})
        return

    new_legs = []
    all_confirmed_filled = True
    for leg in position["legs"]:
        prior_leg = prior_legs_by_symbol.get(leg["tradingsymbol"])
        if prior_leg and prior_leg["order_id"] and _order_filled(kite, prior_leg["order_id"]):
            new_legs.append(prior_leg)  # already closed for real - never resubmit
            continue

        all_confirmed_filled = False
        if prior_leg and prior_leg["order_id"]:
            _cancel_order_safe(kite, prior_leg["order_id"])  # stale/unfilled - clear it before retrying

        closing_txn = "BUY" if leg["transaction_type"] == "SELL" else "SELL"
        result, error = _submit_order({
            "tradingsymbol": leg["tradingsymbol"], "exchange": "NFO", "transaction_type": closing_txn,
            "quantity": leg["quantity"], "order_type": "MARKET", "product": "NRML",
            "source": f"strategy:straddle:exit:{reason}",
        })
        new_legs.append({
            "tradingsymbol": leg["tradingsymbol"],
            "order_id": result.get("order_id") if result else None,
            "error": error,
        })

    state_store.log_straddle_event({
        "event": "exit_attempted", "reason": reason, "position": position, "legs": new_legs,
        "attempt_number": attempt_number,
    })

    pending_now = {"reason": reason, "exit_cost": exit_cost, "legs": new_legs, "attempted_at": str(now)}
    if all_confirmed_filled:
        _finalize_close(kite, position, pending_now)
        return

    state_store.update_straddle_position({
        "close_attempt_count": attempt_number,
        "pending_close": pending_now,
    })


def _manage_straddle(kite) -> None:
    """Runs unconditionally whenever a position is open, regardless of the
    enabled flag - disabling new entries must never leave an already-open
    real position unmonitored."""
    position = state_store.get_straddle_position()
    if not position:
        return

    if position.get("needs_manual_intervention"):
        return  # a human needs to clear this - see the close_failed event

    pending = position.get("pending_close")
    if pending:
        _attempt_close(kite, position, pending["reason"], pending["exit_cost"])
        return

    cost = current_straddle_cost(position)
    if cost is None:
        return

    entry_credit = position["entry_credit"]
    is_iron_condor = position["structure"] == "iron_condor"

    # Hard stop-loss takes priority over the delta-triggered self-heal - if
    # the net cost has already blown past the real backstop, one more
    # adjustment attempt doesn't make sense; the position needs to close
    # outright, not be given another chance.
    if cost >= entry_credit * STRADDLE_STOPLOSS_MULTIPLE:
        _attempt_close(kite, position, "stop_loss", cost)
    elif is_iron_condor and _check_delta_adjustment(kite, position, cost):
        return
    elif not is_iron_condor and cost >= entry_credit * STRADDLE_ROLL_LOSS_MULTIPLE:
        # Net-cost roll retired for Iron Condor - the delta-triggered
        # self-heal above replaces it there (see _check_delta_adjustment).
        # Still applies unchanged to the 2-leg Straddle path.
        _attempt_close(kite, position, "roll", cost)
    elif _eod_close_due(position):
        _attempt_close(kite, position, "eod_squareoff", cost)


def _eod_close_due(position: dict) -> bool:
    """Iron Condor is now held multi-day (STRADDLE_MIN_DAYS_TO_EXPIRY) - EOD
    square-off only force-closes it on the position's OWN expiry day, same
    reasoning Credit Spread's own decide_exit_reason(past_eod_time=...)
    already uses. The 2-leg Straddle path is unchanged - still closes every
    day, since it wasn't part of this redesign (see the module docstring's
    scope note)."""
    if not ist_time.is_past_ist_time(STRADDLE_EOD_SQUAREOFF_TIME):
        return False
    if position["structure"] == "iron_condor":
        return position["expiry"] == ist_time.now_ist().date().isoformat()
    return True


def _check_for_entry(kite) -> None:
    """One regime decision per calendar day - the first tick each day
    classifies the regime and acts on it (or skips); rolls (in
    _manage_straddle) re-center the SAME structure without re-classifying,
    and a stop-loss or EOD close ends the day without re-entering
    (get_straddle_day_state() only resets at the next date)."""
    day_state = state_store.get_straddle_day_state()
    if day_state["entered_today"]:
        return
    if state_store.get_straddle_position():
        return

    # Only fire inside market hours - unlike VWAP (gated per-candle via
    # detect_signals()'s own entry window), nothing previously stopped this
    # single daily regime check from firing (and placing a real order) at
    # any hour. Doesn't touch entered_today, so the first tick once the
    # market actually opens still gets to make today's one entry decision.
    if not ist_time.is_past_ist_time(STRADDLE_ENTRY_WINDOW_START) or ist_time.is_past_ist_time(STRADDLE_EOD_SQUAREOFF_TIME):
        return

    # Auto risk control - see vwap_strategy._check_for_entry_signal for the
    # full reasoning (app.services.risk_control). Doesn't touch
    # entered_today, so today's one entry decision is retried on a later
    # tick once the pause lifts rather than being consumed by it.
    if risk_control.entries_paused():
        state_store.log_straddle_event({
            "event": "entry_skipped", "reason": "auto_paused_consecutive_losses",
        })
        return

    # Combined daily loss limit - see app.services.risk_control.daily_loss_limit_hit.
    if risk_control.daily_loss_limit_hit(kite):
        state_store.log_straddle_event({
            "event": "entry_skipped", "reason": "daily_loss_limit_hit",
        })
        return

    regime = market_regime.classify_regime(kite)
    if regime["decision"] is None:
        # A data-availability gap (ADX/VIX historical fetch failed), not a
        # considered decision - retry on a later tick rather than consuming
        # today's one entry attempt.
        state_store.log_straddle_event({"event": "entry_skipped", "reason": regime["reason"]})
        return

    state_store.log_straddle_event({"event": "regime_classified", **regime})

    if regime["decision"] != "skip":
        _enter_structure(kite, regime["decision"])
    else:
        state_store.log_straddle_event({"event": "entry_skipped", "reason": "trending_regime", "adx": regime["adx"]})

    day_state["entered_today"] = True
    state_store.set_straddle_day_state(day_state)


def _tick() -> None:
    if not kite_client.is_authenticated():
        return

    kite = kite_client.get_kite()
    _manage_straddle(kite)

    settings = state_store.get_straddle_settings()
    if settings["enabled"]:
        _check_for_entry(kite)


async def straddle_loop() -> None:
    while True:
        try:
            # See vwap_strategy.strategy_loop's comment - _tick() blocks on
            # real Kite calls, so it must run off the event loop.
            await asyncio.to_thread(_tick)
        except Exception:
            logger.exception("straddle strategy tick failed")
        await asyncio.sleep(STRADDLE_LOOP_SECONDS)
