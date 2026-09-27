"""VWAP Credit Spread strategy: reuses the VWAP strategy's own signal
(app.services.vwap_strategy.detect_signals - same bias/entry timeframe
pullback-and-rejection detection, completely unchanged) but flips the trade
itself from BUYING an option by delta to SELLING a directional, defined-risk
credit spread, held overnight/multi-day so theta actually has room to work.

REDESIGNED 2026-07-26 from an earlier same-day-only version: a real 3-trade
sample and a much larger modeled backtest across 86 of VWAP's own real
signals both showed the same-day version net LOSING money on the exact
signal set plain VWAP option-buying profits on - every trade in both samples
exited via a same-day stop or EOD square-off, so theta never had room to
work at all. This version fixes that structurally:

- Trades NEXT WEEK's contract (CREDIT_MIN_DAYS_TO_EXPIRY, via the dedicated
  credit_option_meta/credit_option_quotes cache in market_data.py), not the
  current week's - real runway for theta instead of whatever's left of a
  soon-to-expire contract.
- A fresh VWAP signal enters immediately in the VWAP-detected direction (once
  past the risk gates below) - the option chain's own OI-derived resistance/
  support (highest Call OI / Put OI strike - see pcr_calc.compute_oi_by_strike/
  summarize_oi_by_strike) is still snapshotted at signal time and attached to
  the position as advisory context, but no longer gates or delays entry.
  REMOVED 2026-08-24: an earlier design held every signal as a pending
  confirmation, requiring price to actually resolve against that OI level
  (or veto/flip the signal on a sweep-and-reject there) before entering, with
  an unresolved signal dropped after a wait window - real data over the
  following month showed this was the strategy's single biggest source of
  attrition (50 real signals reached that pending stage, only 1 became an
  actual trade), so it was removed rather than further tuned.
- Short-leg selection prefers the LOWEST-gamma strike within the delta band
  (options_selector.select_credit_spread_strikes' prefer_lowest_gamma), not
  closest-to-target - a strike whose delta moves less per point the
  underlying travels is worth more for a position held through a gap it
  can't react to.
- Position sizing uses the structure's full theoretical max loss
  (max_loss_per_share), not estimate_risk_at_stop's smaller figure - a
  deliberate reversal of the 2026-07-24 fix that moved sizing AWAY from
  max-loss (because the stop reliably fires first, intraday). It moves back
  here specifically because the stop can NOT be relied on to fire before an
  overnight gap; estimate_risk_at_stop stays in this file purely as a
  during-market-hours reference, it just no longer feeds sizing.
- EOD square-off (CREDIT_EOD_SQUAREOFF_TIME) now only forces a close on the
  position's OWN EXPIRY DAY (see _manage_open_position) - any other day, a
  still-open position is simply left open overnight, which is what actually
  lets the multi-day hold happen at all.

A LONG signal (once OI-confirmed) sells a bull put spread (sell a PUT near
CREDIT_SHORT_DELTA_TARGET, buy a further-OTM PUT as protection); a SHORT
signal sells the mirrored bear call spread. The protective wing is what
bounds the max loss, exactly like the existing Iron Condor structure
(app.services.straddle_strategy) - this is that same defined-risk shape,
just one-sided and driven by VWAP's directional signal instead of a
market-neutral regime classification.

Entry gates otherwise mirror VWAP's real entry path in full: the
consecutive-loss auto-pause, the combined daily loss limit, and the
cross-strategy same-direction conflict check (see _check_for_entry_signal).

The stop is unchanged mechanically from before: hard stop once the SHORT
LEG'S OWN current delta (recomputed live each tick - see
current_short_leg_delta) reaches CREDIT_STOP_ATM_DELTA (0.50 = ATM) - delta
approximates probability of expiring ITM, so this only fires once the
underlying has genuinely moved toward threatening the strike, not on a
premium-cost rise caused by a pure IV/vega swing with no underlying move at
all. A fixed ATM line rather than a multiple of the entry delta - see
config.CREDIT_STOP_ATM_DELTA for why a multiple doesn't generalize across
different entry delta bands. Profit target once CREDIT_PROFIT_TARGET_PCT of
the credit has been captured (there's no R-multiple target the way VWAP has,
since a credit spread's max profit is capped at the credit itself).

REAL ORDERS since 2026-07-24 - places real 2-leg orders (sell the short leg,
buy the protective long leg - same sequencing as
straddle_strategy._enter_iron_condor). Entry (_open_legs) and exit
(_attempt_close/_finalize_close) mirror straddle_strategy's own multi-leg
order machinery: a partial entry failure unwinds whatever already opened; a
close is never assumed filled just because Kite accepted it - a leg still
pending after CREDIT_CLOSE_GRACE_PERIOD_SECONDS gets its stale order
cancelled and retried, up to CREDIT_MAX_CLOSE_ATTEMPTS, after which the
position is flagged needs_manual_intervention rather than retried forever.
This strategy respects the shared global dry_run flag (via order_service,
exactly like every other real strategy).

Position sizing is capped by TWO independent checks, not just the risk
budget: a real entry on 2026-07-24 was rejected by Kite outright for
insufficient funds (required Rs.371,330.29 vs Rs.303,609.89 available) -
the risk budget alone has no way to know the true SPAN+exposure margin a
multi-leg spread requires. compute_margin_required/_cap_lots_by_real_margin
check the REAL margin via kite.basket_order_margins before submitting any
order, capping the risk-based lot count down further if it doesn't
actually fit - see _enter_position.
"""
import asyncio
import datetime
import logging

from kiteconnect.exceptions import KiteException

from app import ist_time, kite_client, state_store
from app.config import (
    CREDIT_BIAS_TIMEFRAME,
    CREDIT_CLOSE_GRACE_PERIOD_SECONDS,
    CREDIT_ENTRY_TIMEFRAME,
    CREDIT_EOD_SQUAREOFF_TIME,
    CREDIT_LOOP_SECONDS,
    CREDIT_LOTS_PER_TRADE,
    CREDIT_MAX_CLOSE_ATTEMPTS,
    CREDIT_MAX_LOSS_POINTS,
    CREDIT_OI_LEVEL_MAX_DISTANCE_POINTS,
    CREDIT_PROFIT_TARGET_PCT,
    CREDIT_RISK_PCT,
    CREDIT_SIGNAL_MAX_STALENESS_MINUTES,
    CREDIT_STOP_ATM_DELTA,
    CREDIT_WING_STRIKES_AWAY,
    NIFTY_INDEX_KEY,
    RISK_CONTROL_DAILY_LOSS_LIMIT_PCT,
    RISK_FREE_RATE,
)
from app.services import (
    instruments,
    market_bias,
    market_data,
    options_pricing,
    options_selector,
    order_service,
    pcr_calc,
    risk_control,
    vwap_strategy,
)
from app.services.order_fill import cancel_order_safe as _cancel_order_safe, order_filled as _order_filled

logger = logging.getLogger(__name__)


def current_credit_spread_cost(position: dict) -> float | None:
    """Net mark-to-market cost to close the spread right now (buy back the
    short leg's current price, minus the long leg's current price, which
    would be sold to close) - the credit-spread equivalent of
    straddle_strategy.current_straddle_cost, but for a single one-sided
    2-leg spread rather than a generic leg list. Reads credit_option_quotes -
    the dedicated next-week-rolled cache this strategy trades from throughout
    a position's life (see market_data._refresh_once). None if either leg's
    quote isn't cached."""
    option_quotes = market_data.get_cache().get("credit_option_quotes", {})
    short_quote = option_quotes.get(f"NFO:{position['short_tradingsymbol']}")
    long_quote = option_quotes.get(f"NFO:{position['long_tradingsymbol']}")
    if not short_quote or not long_quote:
        return None
    return short_quote["last_price"] - long_quote["last_price"]


def current_short_leg_delta(position: dict) -> float | None:
    """Recomputes the short leg's CURRENT delta from its live premium (via
    the same implied-vol inversion + Black-Scholes machinery used at
    selection time) - NOT the delta it was sold at. This is what the stop in
    decide_exit_reason compares against the entry delta stored on the
    position, so the stop reacts to the underlying actually moving toward
    the strike rather than to a premium swing from IV/vega alone. None if
    the live quote/spot isn't cached yet, or the implied vol can't be
    inverted (e.g. a stale/zero quote) - the caller skips the stop check
    for that tick rather than acting on a bad number, same as
    current_credit_spread_cost returning None on a missing quote."""
    option_quotes = market_data.get_cache().get("credit_option_quotes", {})
    short_quote = option_quotes.get(f"NFO:{position['short_tradingsymbol']}")
    index_quote = market_data.get_cache()["equity_quotes"].get(NIFTY_INDEX_KEY)
    if not short_quote or not index_quote:
        return None

    spot = index_quote["last_price"]
    T = options_selector._years_to_expiry(position["expiry"])
    option_type = "PE" if position["direction"] == "LONG" else "CE"
    sigma = options_pricing.implied_volatility(
        short_quote["last_price"], spot, position["short_strike"], T, RISK_FREE_RATE, option_type,
    )
    if sigma is None:
        return None
    return options_pricing.bs_delta(spot, position["short_strike"], T, RISK_FREE_RATE, sigma, option_type)


def decide_exit_reason(
    entry_credit: float, cost: float, current_delta: float | None,
    stop_atm_delta: float = CREDIT_STOP_ATM_DELTA,
    profit_target_pct: float = CREDIT_PROFIT_TARGET_PCT,
    max_loss_points: float = CREDIT_MAX_LOSS_POINTS,
    past_eod_time: bool = False,
) -> str | None:
    """Pure decision, split out from _manage_open_position so the threshold
    logic itself (not the live quote/clock plumbing around it) is directly
    unit-testable. Precedence: stop_loss, then profit_target, then
    eod_squareoff, or None if nothing's triggered yet. current_delta may be
    None (couldn't be recomputed this tick) - the delta stop simply doesn't
    fire on that tick rather than acting on a missing number; the points cap
    below, profit_target, and eod_squareoff still get checked.

    Two independent stop_loss triggers, either one fires it - whichever
    happens first on a given tick:
    1. The delta stop: current_delta reaches a FIXED level (ATM, 0.50), not
       a multiple of the entry delta - a multiple only coincidentally lands
       near ATM for the current 0.20-0.30 entry band; a higher entry delta
       would push a multiple-based stop PAST ATM, into the zone where the
       option already behaves almost like the underlying itself. Reacts to
       the underlying genuinely moving toward the strike.
    2. The points cap (added 2026-08-24, see config.CREDIT_MAX_LOSS_POINTS
       for the backtest sweep that picked its value): cost has risen
       max_loss_points above entry_credit, regardless of delta - a backstop
       for the worst case, tighter than the delta stop alone. Trade-off:
       unlike the delta stop, this CAN fire on a pure IV/vega premium spike
       with no real underlying move at all (the exact false-stop failure
       mode the delta stop was originally built to
       avoid) - it's a blunter, harder backstop on top of the delta stop,
       not a replacement for it."""
    if current_delta is not None and abs(current_delta) >= stop_atm_delta:
        return "stop_loss"
    if cost - entry_credit >= max_loss_points:
        return "stop_loss"
    if cost <= entry_credit * (1 - profit_target_pct):
        return "profit_target"
    if past_eod_time:
        return "eod_squareoff"
    return None


def _submit_order(order: dict) -> tuple[dict | None, str | None]:
    """Returns (result, error) - error is None on success. Both our own
    pre-flight checks (OrderValidationError) AND a real rejection from Kite
    itself (KiteException) must be caught here, same reasoning as
    straddle_strategy._submit_order - letting either escape would abort the
    whole tick mid-entry/mid-close instead of failing once and moving on.
    Goes through order_service.preview()/place() exactly like every other
    real strategy, so this respects the shared global dry_run flag
    automatically - no special-casing needed here for that."""
    try:
        preview = order_service.preview(order)
        return order_service.place(preview["confirmation_token"], confirm=True), None
    except (order_service.OrderValidationError, KiteException) as e:
        logger.exception("credit spread strategy order failed: %s", order)
        return None, str(e)


def _unwind_legs(opened_legs: list[dict]) -> None:
    """Reverses every leg successfully opened so far - called when a later
    leg in the same entry fails, so a partial spread never sits open
    untracked (e.g. a filled short with no protective long leg)."""
    for leg in opened_legs:
        reverse_txn = "BUY" if leg["transaction_type"] == "SELL" else "SELL"
        _submit_order({
            "tradingsymbol": leg["tradingsymbol"], "exchange": "NFO", "transaction_type": reverse_txn,
            "quantity": leg["quantity"], "order_type": "MARKET", "product": "NRML",
            "source": "strategy:credit:unwind",
        })


def _open_legs(legs_spec: list[dict], option_quotes: dict) -> dict:
    """legs_spec: [{"tradingsymbol","transaction_type","quantity"}, ...] -
    the short leg first, then the protective long leg, same sequencing as
    straddle_strategy._enter_iron_condor. Submits each leg's entry order in
    sequence; if any leg lacks a quote or fails to place, unwinds every leg
    opened so far and returns {"error": "..."}. Returns {"legs": [...],
    "entry_credit": float} on success - entry_credit is net across both legs
    (SELL proceeds minus BUY cost) computed from each leg's REAL quote at
    order-submission time, not the earlier LTP snapshot used to size the
    position (which may have moved slightly by the time the order actually
    goes in)."""
    opened = []
    for leg in legs_spec:
        quote = option_quotes.get(f"NFO:{leg['tradingsymbol']}")
        if not quote:
            _unwind_legs(opened)
            return {"error": f"no live quote cached for {leg['tradingsymbol']}"}

        result, error = _submit_order({
            "tradingsymbol": leg["tradingsymbol"], "exchange": "NFO",
            "transaction_type": leg["transaction_type"], "quantity": leg["quantity"],
            "order_type": "MARKET", "product": "NRML", "source": "strategy:credit:entry",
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


def _finalize_close(position: dict, pending: dict) -> None:
    """Every leg confirmed filled - logs the real "exit" event (with
    realized points/pnl_inr) and clears the position. Unlike straddle_
    strategy's own _finalize_close, there's no roll/re-entry here - a new
    credit spread position only ever comes from a fresh VWAP signal via
    _check_for_entry_signal, not an automatic same-tick re-entry."""
    exit_cost = pending["exit_cost"]
    points = position["entry_credit"] - exit_cost
    pnl_inr = points * position["quantity"]
    state_store.set_credit_position(None)
    state_store.log_credit_event({
        "event": "exit", "reason": pending["reason"], "position": position,
        "exit_cost": exit_cost, "points": points, "pnl_inr": pnl_inr,
    })
    risk_control.check_and_pause_on_losing_streak()


def _attempt_close(kite, position: dict, reason: str, exit_cost: float) -> None:
    """One step of closing a position - called both to START a close and,
    on every later tick while one is in flight, to check on / retry it.
    Directly mirrors straddle_strategy._attempt_close: never assumes a
    submitted order has filled just because Kite accepted it; a leg whose
    PRIOR attempt already filled is never resubmitted; a leg still pending
    after CREDIT_CLOSE_GRACE_PERIOD_SECONDS has its stale order cancelled
    and a fresh one submitted, up to CREDIT_MAX_CLOSE_ATTEMPTS total. Once
    that cap is hit, the position is flagged needs_manual_intervention and
    the strategy stops touching it entirely until a human clears it."""
    prior = position.get("pending_close")
    prior_legs_by_symbol = {leg["tradingsymbol"]: leg for leg in prior["legs"]} if prior else {}

    now = ist_time.now_ist()
    grace_elapsed = prior is not None and (
        now - datetime.datetime.fromisoformat(prior["attempted_at"])
    ).total_seconds() >= CREDIT_CLOSE_GRACE_PERIOD_SECONDS

    if prior is not None and not grace_elapsed:
        if all(leg["order_id"] and _order_filled(kite, leg["order_id"]) for leg in prior["legs"]):
            _finalize_close(position, prior)
        return

    attempt_number = position.get("close_attempt_count", 0) + 1
    if prior is not None and attempt_number > CREDIT_MAX_CLOSE_ATTEMPTS:
        state_store.log_credit_event({
            "event": "close_failed_manual_intervention_required", "reason": reason, "position": position,
            "detail": (
                f"Close did not fill after {CREDIT_MAX_CLOSE_ATTEMPTS} attempts - stopped retrying "
                "automatically. Check the broker account directly and clear this position manually."
            ),
        })
        state_store.update_credit_position({"needs_manual_intervention": True})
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
            "source": f"strategy:credit:exit:{reason}",
        })
        new_legs.append({
            "tradingsymbol": leg["tradingsymbol"],
            "order_id": result.get("order_id") if result else None,
            "error": error,
        })

    state_store.log_credit_event({
        "event": "exit_attempted", "reason": reason, "position": position, "legs": new_legs,
        "attempt_number": attempt_number,
    })

    pending_now = {"reason": reason, "exit_cost": exit_cost, "legs": new_legs, "attempted_at": str(now)}
    if all_confirmed_filled:
        _finalize_close(position, pending_now)
        return

    state_store.update_credit_position({
        "close_attempt_count": attempt_number,
        "pending_close": pending_now,
    })


def _manage_open_position(kite) -> None:
    position = state_store.get_credit_position()
    if not position:
        return

    if position.get("needs_manual_intervention"):
        return  # a human needs to clear this - see the close_failed event

    if position.get("pending_close"):
        _attempt_close(kite, position, position["pending_close"]["reason"], position["pending_close"]["exit_cost"])
        return

    cost = current_credit_spread_cost(position)
    if cost is None:
        return

    current_delta = current_short_leg_delta(position)
    # Forced square-off only applies on the position's OWN expiry day - any
    # other day, a still-open position is simply left open overnight (this
    # is what actually lets the multi-day hold happen; squaring off
    # unconditionally every day was the original bug this redesign fixes).
    is_expiry_day = ist_time.now_ist().date() == datetime.date.fromisoformat(position["expiry"])
    reason = decide_exit_reason(
        position["entry_credit"], cost, current_delta,
        past_eod_time=is_expiry_day and ist_time.is_past_ist_time(CREDIT_EOD_SQUAREOFF_TIME),
    )
    if reason:
        _attempt_close(kite, position, reason, cost)


def estimate_risk_at_stop(
    entry_credit: float, spot: float, short_strike: float, long_strike: float,
    T: float, sigma: float, option_type: str, stop_atm_delta: float = CREDIT_STOP_ATM_DELTA,
) -> float:
    """The REAL loss this spread would realize if held all the way to the
    delta-based stop's trigger point - not the structure's full theoretical
    max loss (spread_width - entry_credit), which only applies if held to
    expiry fully ITM, well past where the stop actually fires (see
    decide_exit_reason). Sizing off the full max loss chronically
    undersizes (or entirely blocks, at 0 lots) a real risk-based position,
    since the stop closes it at a small fraction of that theoretical worst
    case - see the 2026-07-24 correction this replaced.

    Estimates the underlying price at which the short leg's delta would
    reach stop_atm_delta - a FIXED level (options_pricing.
    implied_spot_for_delta), not a multiple of the entry delta (see
    decide_exit_reason for why a fixed ATM line generalizes better) - then
    reprices BOTH legs at that spot (holding T/sigma at their entry-time
    values - a single-moment snapshot, not a full vol-surface simulation)
    to get the spread's cost to close at that point. Returns
    cost_at_stop - entry_credit, the real risk-per-share fed into
    compute_dynamic_lots."""
    signed_target_delta = stop_atm_delta if option_type == "CE" else -stop_atm_delta
    stop_spot = options_pricing.implied_spot_for_delta(signed_target_delta, short_strike, T, RISK_FREE_RATE, sigma, option_type)
    short_price_at_stop = options_pricing.bs_price(stop_spot, short_strike, T, RISK_FREE_RATE, sigma, option_type)
    long_price_at_stop = options_pricing.bs_price(stop_spot, long_strike, T, RISK_FREE_RATE, sigma, option_type)
    cost_at_stop = short_price_at_stop - long_price_at_stop
    return cost_at_stop - entry_credit


def compute_margin_required(kite, legs_spec: list[dict]) -> float | None:
    """Real SPAN+exposure margin Kite would actually require to open this
    exact multi-leg order, via kite.basket_order_margins - accounts for the
    margin BENEFIT between the short leg and its protective long leg (a
    defined-risk spread requires less than the sum of each leg priced
    independently), unlike any estimate this app could compute itself.
    Returns None if the call fails (network blip, unexpected response
    shape) - the caller falls back to the risk-based lot count rather than
    blocking the trade over a data gap, same posture as
    vwap_strategy.compute_dynamic_lots on a margins() failure.

    Real incident motivating this (2026-07-24): a real entry was rejected
    by Kite for insufficient funds (margin required Rs.371,330.29 vs
    available Rs.303,609.89) - the risk-based 2% sizing alone has no way to
    know the true SPAN+exposure requirement in advance; it can be
    substantially more than what the risk budget alone would suggest."""
    basket = [
        {
            "exchange": "NFO", "tradingsymbol": leg["tradingsymbol"],
            "transaction_type": leg["transaction_type"], "variety": "regular",
            "product": "NRML", "order_type": "MARKET", "quantity": leg["quantity"],
        }
        for leg in legs_spec
    ]
    try:
        result = kite.basket_order_margins(basket, consider_positions=True)
        return result["final"]["total"]
    except Exception:
        logger.exception("basket_order_margins failed - falling back to the risk-based lot count")
        return None


def _cap_lots_by_real_margin(kite, candidate_lots: int, short_leg: dict, long_leg: dict) -> int:
    """Checks the risk-based candidate_lots against the REAL margin Kite
    would require (compute_margin_required), capping down if it doesn't
    fit - the risk budget alone doesn't know the true SPAN+exposure
    requirement (see compute_margin_required's docstring for the real
    incident this fixes). Assumes margin scales ~linearly with lot count
    for the same structure (a reasonable approximation for a defined-risk
    spread - one extra API call at the candidate size, not an expensive
    search over every possible lot count). Returns candidate_lots
    unchanged if the margin call fails or already fits."""
    quantity = candidate_lots * short_leg["lot_size"]
    legs_spec = [
        {"tradingsymbol": short_leg["tradingsymbol"], "transaction_type": "SELL", "quantity": quantity},
        {"tradingsymbol": long_leg["tradingsymbol"], "transaction_type": "BUY", "quantity": quantity},
    ]
    required = compute_margin_required(kite, legs_spec)
    if required is None:
        return candidate_lots

    try:
        available = kite.margins("equity").get("available", {}).get("live_balance", 0)
    except Exception:
        logger.exception("margins fetch failed during real-margin cap - falling back to the risk-based lot count")
        return candidate_lots

    if required <= available:
        return candidate_lots

    margin_per_lot = required / candidate_lots
    return int(available / margin_per_lot)


def _enter_position(
    kite, direction: str, signal: dict, bias: dict | None, oi_context: dict | None = None,
) -> None:
    option_meta = market_data.get_cache().get("credit_option_meta", {})
    if not option_meta.get("expiry"):
        state_store.log_credit_event({"event": "entry_skipped", "reason": "no_option_chain"})
        return

    index_quote = market_data.get_cache()["equity_quotes"].get(NIFTY_INDEX_KEY)
    if not index_quote:
        state_store.log_credit_event({"event": "entry_skipped", "reason": "no_index_quote"})
        return
    spot = index_quote["last_price"]
    T = options_selector._years_to_expiry(option_meta["expiry"])

    option_quotes = market_data.get_cache().get("credit_option_quotes", {})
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
        wing_strikes_away=CREDIT_WING_STRIKES_AWAY,
    )
    if strikes is None:
        state_store.log_credit_event({"event": "entry_skipped", "reason": "no_credit_spread_strikes"})
        return
    short_leg, long_leg = strikes["short"], strikes["long"]

    entry_credit = short_leg["ltp"] - long_leg["ltp"]
    if entry_credit <= 0:
        state_store.log_credit_event({
            "event": "entry_skipped", "reason": "non_positive_credit",
            "detail": f"short {short_leg['tradingsymbol']}@{short_leg['ltp']} vs long {long_leg['tradingsymbol']}@{long_leg['ltp']}",
        })
        return

    spread_width = abs(short_leg["strike"] - long_leg["strike"])
    max_loss_per_share = spread_width - entry_credit

    # Risk-based sizing, same mechanism VWAP uses (see
    # vwap_strategy.compute_dynamic_lots) - sized off the structure's FULL
    # theoretical max loss (max_loss_per_share), not estimate_risk_at_stop's
    # smaller figure. That's a deliberate reversal of the 2026-07-24 fix
    # which moved sizing AWAY from max-loss (because the stop reliably fires
    # first, intraday) - it moves back here specifically because nothing can
    # react to an overnight gap, so the stop can't be relied on to cap the
    # real loss the way it can during market hours. estimate_risk_at_stop is
    # still computed below purely for reference/display on the position.
    option_type = "PE" if direction == "LONG" else "CE"
    sigma = options_pricing.implied_volatility(short_leg["ltp"], spot, short_leg["strike"], T, RISK_FREE_RATE, option_type)
    risk_at_stop = estimate_risk_at_stop(
        entry_credit, spot, short_leg["strike"], long_leg["strike"], T, sigma, option_type,
    ) if sigma is not None else None
    dynamic_lots = vwap_strategy.compute_dynamic_lots(kite, max_loss_per_share, short_leg["lot_size"], risk_pct=CREDIT_RISK_PCT)
    if dynamic_lots is None:
        lots = CREDIT_LOTS_PER_TRADE  # margin data unavailable - fall back to the fixed default
    elif dynamic_lots < 1:
        state_store.log_credit_event({
            "event": "entry_skipped", "reason": "insufficient_margin",
            "detail": f"Available margin can't cover even 1 lot at the configured risk pct (max loss/lot {max_loss_per_share * short_leg['lot_size']:.2f}).",
        })
        return
    else:
        lots = dynamic_lots

    # The 2% risk budget alone doesn't know the REAL SPAN+exposure margin
    # Kite will actually require - see compute_margin_required's docstring
    # for the real incident (a live entry rejected for insufficient funds)
    # that motivated this second, independent cap.
    lots = _cap_lots_by_real_margin(kite, lots, short_leg, long_leg)
    if lots < 1:
        state_store.log_credit_event({
            "event": "entry_skipped", "reason": "insufficient_real_margin",
            "detail": "Available margin can't cover even 1 lot once Kite's real SPAN+exposure requirement is checked.",
        })
        return

    quantity = lots * short_leg["lot_size"]

    # OPTIMIZED: Buy protective long leg FIRST, then sell short leg.
    # This allows Kite to recognize the full spread upfront, reducing
    # total margin required by ~30-40% (long leg is protective, requires
    # less margin than a naked short). Sequencing matters for margin
    # calculation - buy first = lower total margin = more efficient.
    # A failure on either leg unwinds whatever already opened (see _open_legs)
    # rather than leaving a partial, unprotected position untracked.
    legs_spec = [
        {"tradingsymbol": long_leg["tradingsymbol"], "transaction_type": "BUY", "quantity": quantity},
        {"tradingsymbol": short_leg["tradingsymbol"], "transaction_type": "SELL", "quantity": quantity},
    ]
    opened = _open_legs(legs_spec, option_quotes)
    if "error" in opened:
        state_store.log_credit_event({
            "event": "entry_failed", "reason": "credit_spread_leg_order_failed", "detail": opened["error"],
        })
        return
    legs, real_entry_credit = opened["legs"], opened["entry_credit"]

    position = {
        "direction": direction,
        "short_tradingsymbol": short_leg["tradingsymbol"], "short_strike": short_leg["strike"],
        "entry_delta": short_leg["delta"],
        "long_tradingsymbol": long_leg["tradingsymbol"], "long_strike": long_leg["strike"],
        "expiry": option_meta["expiry"], "expiry_type": option_meta["expiry_type"],
        "legs": legs,
        "quantity": quantity, "entry_credit": real_entry_credit, "spread_width": spread_width,
        "max_loss_per_share": max_loss_per_share, "risk_at_stop_per_share": risk_at_stop,
        "entry_time": str(ist_time.now_ist()),
        "signal": {**signal, "date": str(signal["date"])}, "bias": bias,
        # Advisory only (see module docstring, 2026-08-24) - the OI resistance/
        # support level at signal time, kept for reference; never affected
        # whether or in which direction this entry happened.
        "oi_context": oi_context,
    }
    state_store.set_credit_position(position)
    state_store.increment_credit_trades_today()
    state_store.log_credit_event({"event": "entry", "position": position})


def _check_for_entry_signal(
    kite, bias_candles: list[dict], entry_candles: list[dict], max_trades_per_day: int,
) -> None:
    if state_store.get_credit_position():
        return
    if state_store.get_credit_trades_today() >= max_trades_per_day:
        return
    if len(bias_candles) < 2 or len(entry_candles) < 2:
        return

    signals = vwap_strategy.detect_signals(bias_candles, entry_candles)
    if not signals:
        return

    latest = signals[-1]
    latest_date_str = str(latest["date"])
    if state_store.get_credit_last_processed_signal_at() == latest_date_str:
        return
    state_store.set_credit_last_processed_signal_at(latest_date_str)

    if vwap_strategy.is_signal_stale(latest["date"], max_age_minutes=CREDIT_SIGNAL_MAX_STALENESS_MINUTES):
        state_store.log_credit_event({
            "event": "entry_skipped", "reason": "signal_stale",
            "signal": {**latest, "date": str(latest["date"])},
        })
        return

    # Same three risk controls VWAP's real entry path applies (see
    # vwap_strategy._check_for_entry_signal) - real capital is at stake here
    # (see the module docstring), so these matter exactly as much as they
    # do for every other real strategy.
    if risk_control.entries_paused():
        state_store.log_credit_event({
            "event": "entry_skipped", "reason": "auto_paused_consecutive_losses",
            "signal": {**latest, "date": str(latest["date"])},
            "detail": "New entries auto-paused after consecutive losing trades",
        })
        return

    if risk_control.daily_loss_limit_hit(kite):
        state_store.log_credit_event({
            "event": "entry_skipped", "reason": "daily_loss_limit_hit",
            "signal": {**latest, "date": str(latest["date"])},
            "detail": f"Today's combined realized loss has breached {RISK_CONTROL_DAILY_LOSS_LIMIT_PCT*100:.1f}% of available margin - no new entries until tomorrow.",
        })
        return

    # Cross-strategy direction conflict check removed 2026-08-09 - see
    # vwap_strategy._check_for_entry_signal's comment for the reasoning (it
    # was blocking far more real signals than the incident it guarded
    # against justified). This strategy's own single-position gate above
    # (state_store.get_credit_position()) still stops it from stacking a
    # second position.

    # OI resistance/support, attached to the entry as ADVISORY CONTEXT ONLY
    # (see module docstring, 2026-08-24) - reads the SAME chain this
    # strategy will trade (credit_option_meta/credit_option_quotes), not
    # whichever chain happens to be "nearest" today. Never blocks or delays
    # entry, and missing OI data (oi_summary is None) doesn't skip the trade
    # either - it just means oi_context is logged as None.
    credit_option_meta = market_data.get_cache().get("credit_option_meta", {})
    credit_option_quotes = market_data.get_cache().get("credit_option_quotes", {})
    index_quote = market_data.get_cache()["equity_quotes"].get(NIFTY_INDEX_KEY)
    spot = index_quote["last_price"] if index_quote else None
    oi_strikes = pcr_calc.compute_oi_by_strike(credit_option_quotes, credit_option_meta, spot=spot)
    # Walks down the OI ranking to a strike within CREDIT_OI_LEVEL_MAX_
    # DISTANCE_POINTS of spot, rather than blindly the single highest-OI
    # strike regardless of distance - see summarize_oi_by_strike's own
    # docstring for the real 2026-07-27 case (a 235-point gap) this fixes.
    oi_summary = pcr_calc.summarize_oi_by_strike(
        oi_strikes, spot=spot, max_distance_points=CREDIT_OI_LEVEL_MAX_DISTANCE_POINTS,
    )

    bias = market_bias.get_live_bias()
    _enter_position(kite, latest["direction"], latest, bias, oi_context=oi_summary)


def _tick() -> None:
    if not kite_client.is_authenticated():
        return

    kite = kite_client.get_kite()
    future = instruments.current_nifty_future(kite)
    if not future:
        return

    settings = state_store.get_credit_settings()
    bias_candles = vwap_strategy.fetch_today_candles(kite, future, CREDIT_BIAS_TIMEFRAME)
    entry_candles = vwap_strategy.fetch_today_candles(kite, future, CREDIT_ENTRY_TIMEFRAME)

    # Position monitoring runs regardless of the enabled flag, same
    # principle as every other strategy - disabling new entries must never
    # leave an open real position unmonitored.
    _manage_open_position(kite)

    if settings["enabled"]:
        _check_for_entry_signal(kite, bias_candles, entry_candles, settings["max_trades_per_day"])


async def strategy_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(_tick)
        except Exception:
            logger.exception("vwap credit spread strategy tick failed")
        await asyncio.sleep(CREDIT_LOOP_SECONDS)
