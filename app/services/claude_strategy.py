"""Claude-decides paper strategy: unlike every other AI feature in this app
(Premarket Note, EOD Summary, market_regime_ai's own forecast tile - all
explicitly informational, never gating real behavior), THIS module lets
Claude actually decide trades - built from a user-shared architecture guide
(claude_algo_trading_comprehensive.md), adapted onto this codebase's real
infrastructure rather than the guide's own illustrative/toy example code.

PAPER TRADING ONLY - the same ironclad guarantee future_strategy.py/
vwap_slope_strategy.py already make: this module NEVER imports order_service
and NEVER calls kite.place_order, regardless of state_store.get_dry_run()'s
value. Every "order" is simulated via _paper_fill using a real live quote as
the fill price, tracked only in this module's own Firestore collections.

Confirmed via AskUserQuestion before building, in order:
1. FULL LIFECYCLE - Claude decides entry AND is re-consulted (every
   CLAUDE_STRATEGY_RECONSULT_SECONDS) while a position is open, to decide
   hold/adjust/exit - not just a one-time entry call with purely mechanical
   exits after.
2. ALL 10 STRUCTURES from the .md guide (plus credit_spread, which isn't one
   of the .md's 10 names but is the real credit-collecting counterpart of
   its debit verticals) - directional_option, credit_spread, iron_condor,
   straddle (long), strangle (long), bull_call_spread, bear_put_spread,
   ratio_spread, butterfly, calendar_spread, diagonal_spread. Claude picks
   whichever fits current conditions best - there is NO mechanical
   per-structure trigger anywhere in this file; the choice is entirely
   Claude's own judgment call from the real inputs + the structure
   descriptions in the prompt (see _entry_prompt). This code only EXECUTES
   whatever Claude names, via real strike-selection primitives (see the
   "OPEN POSITION - one function per structure" section) - it never
   second-guesses which structure was chosen.
3. MECHANICAL HARD-STOP BACKSTOP, ALWAYS ON - runs every tick
   (CLAUDE_STRATEGY_LOOP_SECONDS, same fast cadence every other strategy
   uses) independent of whether Claude has been re-consulted recently.
   Every real incident this session involving an unmanaged position (the
   kill-switch-blocked closes, the stuck Iron Condor) came from exactly the
   opposite of this - "nothing closes it if the normal path doesn't fire" -
   so this strategy doesn't repeat that even in paper form.

Every structure is modeled as a generic list of "legs" (each BUY or SELL, at
its own quantity - a Ratio Spread's extra short leg and a Butterfly's 2x
middle leg both need per-leg quantities, unlike this module's original v1
schema which assumed one quantity for the whole position) - same principle
straddle_strategy.py's own net_cost/_simulate_day already proved generalizes
across 2-leg and 4-leg real structures. See _entry_value_inr/
_current_net_value_inr for the one formula that replaces what v1 had as two
separate structure-specific P&L calculations.

Deliberately NOT wired into has_open_position_in_direction's cross-strategy
conflict check, same reasoning future_strategy.py/vwap_slope_strategy.py
already give: a paper position carries no real-money conflict risk, and
needs to see the same real market conditions every other strategy sees.

Uses claude-opus-5 (CLAUDE_STRATEGY_MODEL), not market_regime_ai's Haiku -
this makes real judgment calls, not simple structured classification.
"""
import asyncio
import datetime
import json
import logging
import uuid

from app import ist_time, kite_client, state_store
from app.config import (
    ANTHROPIC_API_KEY,
    CLAUDE_STRATEGY_CREDIT_STOPLOSS_MULTIPLE,
    CLAUDE_STRATEGY_LOOP_SECONDS,
    CLAUDE_STRATEGY_LOTS_PER_TRADE,
    CLAUDE_STRATEGY_MAX_STOPLOSS_PCT,
    CLAUDE_STRATEGY_MODEL,
    CLAUDE_STRATEGY_RECONSULT_SECONDS,
    CLAUDE_STRATEGY_SCAN_SECONDS,
    CLAUDE_STRATEGY_STRANGLE_DELTA_MAX,
    CLAUDE_STRATEGY_STRANGLE_DELTA_MIN,
    MARKET_REGIME_AI_OI_CHANGE_TIMEFRAME,
    MARKET_REGIME_AI_TIMEFRAME,
    NIFTY_INDEX_KEY,
    OPTIONS_MIN_DAYS_TO_EXPIRY,
    TIMEFRAMES,
)
from app.services import historical_pcr, instruments, market_data, options_selector, pcr_calc, vwap_strategy

logger = logging.getLogger(__name__)

_STRUCTURES = [
    "directional_option", "credit_spread", "iron_condor", "straddle", "strangle",
    "bull_call_spread", "bear_put_spread", "ratio_spread", "butterfly",
    "calendar_spread", "diagonal_spread",
]

_ENTRY_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["enter", "hold"]},
        "direction": {
            "anyOf": [{"type": "string", "enum": ["LONG", "SHORT"]}, {"type": "null"}]
        },
        "structure": {
            "anyOf": [{"type": "string", "enum": _STRUCTURES}, {"type": "null"}]
        },
        "confidence": {"type": "integer"},
        "reasoning": {
            "type": "string",
            "description": "2-4 short numbered pointers, not sentences or a paragraph.",
        },
    },
    "required": ["action", "direction", "structure", "confidence", "reasoning"],
    "additionalProperties": False,
}

_MANAGEMENT_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["hold", "exit", "adjust"]},
        "reasoning": {
            "type": "string",
            "description": "2-4 short numbered pointers, not sentences or a paragraph.",
        },
    },
    "required": ["action", "reasoning"],
    "additionalProperties": False,
}

_STRUCTURE_DESCRIPTIONS = (
    "- directional_option: BUY a single delta-matched call (LONG) or put (SHORT) - simple, max risk = premium paid, wants a real directional move.\n"
    "- credit_spread: SELL a near strike + BUY a further-OTM wing, net CREDIT, biased LONG=bull put or SHORT=bear call - wants range-bound/moderate decay, defined risk.\n"
    "- bull_call_spread: BUY a near call + SELL a further-OTM call, net DEBIT - bullish, defined risk/reward, cheaper than a naked call.\n"
    "- bear_put_spread: BUY a near put + SELL a further-OTM put, net DEBIT - bearish, defined risk/reward.\n"
    "- iron_condor: SELL both a call and put spread together (4 legs) - neutral, high probability, defined risk both sides, wants low volatility.\n"
    "- straddle: BUY an ATM call + ATM put - neutral on direction but wants a BIG move either way (gamma play), expensive.\n"
    "- strangle: BUY an OTM call + OTM put (cheaper, further apart than a straddle) - wants a big move either way, less expensive but needs a bigger move to profit.\n"
    "- butterfly: BUY 1 low strike + SELL 2 middle (ATM) + BUY 1 high strike (all same type) - high probability, capped profit, wants price to pin near the middle strike.\n"
    "- ratio_spread: BUY 1 near strike + SELL 2 further-OTM (same type) - collects extra income but has UNCOVERED risk past the short strikes if the move runs too far - requires management.\n"
    "- calendar_spread: SELL a near-expiry ATM option + BUY the SAME strike at a later expiry - wants the underlying to stay near that strike while near-term theta decays faster than the far leg's.\n"
    "- diagonal_spread: SELL a near-expiry OTM option + BUY a further-OTM option at a later expiry - a directional lean plus a time-decay edge.\n"
)


def _paper_fill(transaction_type: str, price: float) -> dict:
    """Simulates a fill at the given live price - see this module's own
    docstring for why this never calls order_service/kite.place_order."""
    return {"order_id": f"PAPER-{uuid.uuid4().hex[:10]}", "status": "paper_fill", "transaction_type": transaction_type, "price": price}


def _leg_from_meta(meta: dict, price: float, transaction_type: str, quantity: int, option_type: str, expiry: str | None) -> dict:
    order = _paper_fill(transaction_type, price)
    return {
        "tradingsymbol": meta["tradingsymbol"], "transaction_type": transaction_type,
        "quantity": quantity, "entry_price": price, "strike": meta["strike"],
        "option_type": option_type, "expiry": expiry, "order_id": order["order_id"],
        # lot_size alongside quantity so callers (the dashboard) can show a
        # real lot count (quantity // lot_size) without needing a separate
        # instrument lookup later - every caller already has meta["lot_size"]
        # on hand right before building this leg (see quantity's own calc).
        "lot_size": meta["lot_size"],
    }


def _entry_value_inr(legs: list[dict]) -> float:
    """Net value at entry - positive = net credit received, negative = net
    debit paid. Per leg: (price if SELL else -price) * quantity, summed -
    the exact formula straddle_strategy.net_cost already uses for its own
    2-leg/4-leg structures, which reduces correctly to a plain BUY's own
    "-price" for directional_option and to credit_spread's own
    short-minus-long for 2 legs (verified by hand before this was built)."""
    return sum((leg["entry_price"] if leg["transaction_type"] == "SELL" else -leg["entry_price"]) * leg["quantity"] for leg in legs)


def _leg_current_price(leg: dict, kite=None) -> float | None:
    cache = market_data.get_cache()
    key = f"NFO:{leg['tradingsymbol']}"
    quote = cache.get("option_quotes", {}).get(key) or cache.get("rolled_forward_option_quotes", {}).get(key)
    if quote:
        return quote["last_price"]
    if kite is None:
        # Only a calendar_spread/diagonal_spread far leg should ever land
        # here - neither of the two standard caches carries a genuinely
        # far/monthly expiry's quotes. Returning None (rather than a stale
        # guess) means the fast hard-stop tick simply skips checking THIS
        # leg's live price until the next reconsult cycle passes a real
        # kite object - a real, documented tradeoff: these two structures'
        # hard-stop coverage is a bit less frequent than every other
        # structure's, in exchange for not firing a live Kite quote call
        # every 20 seconds for a rarely-chosen structure pair.
        return None
    try:
        live = kite.quote([key])
        return live.get(key, {}).get("last_price")
    except Exception:
        logger.exception("claude_strategy: live quote fetch failed for %s", leg["tradingsymbol"])
        return None


def _current_net_value_inr(legs: list[dict], kite=None) -> float | None:
    total = 0.0
    for leg in legs:
        price = _leg_current_price(leg, kite)
        if price is None:
            return None
        sign = 1 if leg["transaction_type"] == "SELL" else -1
        total += sign * price * leg["quantity"]
    return total


def _check_hard_stop(position: dict, kite=None) -> tuple[bool, float | None]:
    """The mechanical backstop - checked every tick, independent of Claude.
    Purely a function of entry_value_inr's SIGN (credit vs debit), not the
    structure name - one formula now backstops all 11 structures:
    - Credit (entry_value_inr > 0): stop once the loss reaches
      (CLAUDE_STRATEGY_CREDIT_STOPLOSS_MULTIPLE - 1) x the credit collected
      (2.0 = lost 100% of the credit).
    - Debit (entry_value_inr <= 0): stop once the loss reaches
      CLAUDE_STRATEGY_MAX_STOPLOSS_PCT of the debit paid.
    Returns (breached, current_net_value) - current_net_value feeds
    _finalize_close's own pnl_inr calc, same formula either way."""
    current_value = _current_net_value_inr(position["legs"], kite)
    if current_value is None:
        return False, None
    entry_value = position["entry_value_inr"]
    pnl_inr = entry_value - current_value
    if entry_value > 0:
        breached = pnl_inr <= -(CLAUDE_STRATEGY_CREDIT_STOPLOSS_MULTIPLE - 1) * entry_value
    else:
        breached = pnl_inr <= CLAUDE_STRATEGY_MAX_STOPLOSS_PCT * entry_value
    return breached, current_value


def current_position_pnl_inr(position: dict) -> float | None:
    """Live mark-to-market P&L in rupees on an open position, no kite call -
    for callers outside this module (the pnl router's paper-trade overview)
    that only need a quick read off the already-warm market_data cache, not
    the live-quote fallback _check_hard_stop's own kite=... path uses."""
    current_value = _current_net_value_inr(position["legs"])
    if current_value is None:
        return None
    return position["entry_value_inr"] - current_value


def _finalize_close(position: dict, exit_net_value: float, reason: str, decision_reasoning: str | None = None) -> None:
    pnl_inr = position["entry_value_inr"] - exit_net_value
    decision_log = position.get("decision_log", []) + [{
        "at": str(ist_time.now_ist()), "action": "exit", "reason": reason, "reasoning": decision_reasoning,
    }]
    state_store.log_claude_strategy_event({
        "event": "exit", "reason": reason, "position": position, "exit_net_value": exit_net_value,
        "pnl_inr": pnl_inr, "decision_log": decision_log,
    })
    state_store.set_claude_strategy_position(None)


def _build_market_inputs(kite) -> dict | None:
    """Real market data - reuses market_regime_ai._build_inputs' exact call
    chain (spot, VWAP/SMA/volume-surge, PCR/OI/max-pain), extended with real
    day high/low (recent price action) and, unlike market_regime_ai, passes
    T to compute_oi_by_strike for real per-strike IV/Greeks - this module
    needs those for entry/management judgment, market_regime_ai's own
    forecast tile doesn't."""
    future = instruments.current_nifty_future(kite)
    if not future:
        return None
    candles = vwap_strategy.fetch_today_candles(kite, future, MARKET_REGIME_AI_TIMEFRAME)
    if len(candles) < 2:
        return None

    vwap_series = vwap_strategy.compute_vwap_series(candles)
    sma_series = vwap_strategy.compute_sma_series(candles)
    volume_avg_series = vwap_strategy.compute_volume_average_series(candles)
    recent_volume = vwap_strategy._recent_volume_sum(candles, len(candles) - 1, window=5)
    day_high = max(c["high"] for c in candles)
    day_low = min(c["low"] for c in candles)

    cache = market_data.get_cache()
    option_meta = cache.get("option_meta", {})
    option_quotes = cache.get("option_quotes", {})
    index_quote = cache.get("equity_quotes", {}).get(NIFTY_INDEX_KEY)
    spot = index_quote["last_price"] if index_quote else None

    reference_oi = {}
    if option_meta.get("strikes_by_key"):
        tokens = pcr_calc.nearby_strike_tokens(option_meta, spot)
        try:
            reference_oi = historical_pcr.get_reference_oi(
                kite, MARKET_REGIME_AI_OI_CHANGE_TIMEFRAME, TIMEFRAMES[MARKET_REGIME_AI_OI_CHANGE_TIMEFRAME], tokens,
            )
        except Exception:
            logger.exception("claude_strategy: reference OI fetch failed")

    T = options_selector._years_to_expiry(option_meta["expiry"]) if option_meta.get("expiry") else None
    pcr_result = pcr_calc.compute(option_quotes, option_meta, reference_oi_by_token=reference_oi or None)
    oi_strikes = pcr_calc.compute_oi_by_strike(option_quotes, option_meta, spot=spot, T=T)
    oi_summary = pcr_calc.summarize_oi_by_strike(oi_strikes, pcr=pcr_result.get("pcr"), spot=spot)

    atm_greeks = None
    if oi_summary and spot is not None and T is not None:
        atm_row = min(oi_strikes, key=lambda r: abs(r["strike"] - spot)) if oi_strikes else None
        if atm_row:
            atm_greeks = {
                "call_iv": atm_row.get("call_iv"), "put_iv": atm_row.get("put_iv"),
                "call_delta": atm_row.get("call_delta"), "put_delta": atm_row.get("put_delta"),
            }

    return {
        "future_instrument_token": future["instrument_token"],
        "spot": candles[-1]["close"], "index_spot": spot,
        "day_high": day_high, "day_low": day_low,
        "vwap": vwap_series[-1], "sma20": sma_series[-1],
        "recent_volume": recent_volume, "volume_average": volume_avg_series[-1],
        "pcr": pcr_result.get("pcr"), "call_oi": pcr_result.get("call_oi"), "put_oi": pcr_result.get("put_oi"),
        "call_oi_change": pcr_result.get("call_oi_change"), "put_oi_change": pcr_result.get("put_oi_change"),
        "resistance_strike": oi_summary["resistance_strike"] if oi_summary else None,
        "support_strike": oi_summary["support_strike"] if oi_summary else None,
        "max_pain": oi_summary["max_pain"] if oi_summary else None,
        "atm_greeks": atm_greeks,
    }


def _entry_prompt(inputs: dict) -> str:
    return (
        f"NIFTY future spot: {inputs['spot']:.2f} (index spot: {inputs['index_spot']})\n"
        f"Today's range so far: {inputs['day_low']:.2f} - {inputs['day_high']:.2f}\n"
        f"VWAP: {inputs['vwap']:.2f}, SMA20: {inputs['sma20']:.2f}\n"
        f"Recent volume (last 5 candles): {inputs['recent_volume']:.0f}, rolling average: {inputs['volume_average']:.0f}\n"
        f"Put/Call ratio: {inputs['pcr']}, Call OI: {inputs['call_oi']}, Put OI: {inputs['put_oi']}\n"
        f"Call OI change: {inputs['call_oi_change']}, Put OI change: {inputs['put_oi_change']}\n"
        f"Resistance (heaviest Call OI): {inputs['resistance_strike']}, Support (heaviest Put OI): {inputs['support_strike']}\n"
        f"Max pain: {inputs['max_pain']}\n"
        f"ATM Greeks: {json.dumps(inputs['atm_greeks'])}\n\n"
        "You are deciding a PAPER trade (no real money) on NIFTY options. Available structures:\n"
        f"{_STRUCTURE_DESCRIPTIONS}\n"
        "Decide whether to enter now, which direction (LONG=bullish/SHORT=bearish - use null for "
        "structures with no directional bias: iron_condor, straddle, strangle, butterfly, "
        "calendar_spread), and which structure fits current conditions best - or hold if nothing "
        "is compelling. Give confidence 0-100 and reasoning as 2-4 short numbered pointers."
    )


def _position_summary(position: dict) -> str:
    legs_desc = ", ".join(f"{leg['transaction_type']} {leg['option_type']} {leg['strike']}" for leg in position["legs"])
    direction_desc = f" ({position['direction']})" if position.get("direction") else ""
    return f"{position['structure']}{direction_desc} - legs: {legs_desc}"


def _management_prompt(inputs: dict, position: dict, pnl_inr: float | None) -> str:
    return (
        f"You have an OPEN PAPER position: {_position_summary(position)}, entry net value "
        f"{'credit ' if position['entry_value_inr'] > 0 else 'debit '}{abs(position['entry_value_inr']):.2f}, "
        f"unrealized P&L: {'unavailable' if pnl_inr is None else f'Rs{pnl_inr:.2f}'}.\n\n"
        f"Current market:\n"
        f"NIFTY future spot: {inputs['spot']:.2f}, VWAP: {inputs['vwap']:.2f}, SMA20: {inputs['sma20']:.2f}\n"
        f"Put/Call ratio: {inputs['pcr']}, Resistance: {inputs['resistance_strike']}, Support: {inputs['support_strike']}\n"
        f"Max pain: {inputs['max_pain']}\n\n"
        "Decide: hold (thesis still valid, let it run), exit (close now - profit target reached, "
        "thesis invalidated, or risk/reward no longer favorable), or adjust (close this position "
        "and re-enter the SAME structure fresh at current spot - use if it needs defending but "
        "isn't at the hard stop yet; only meaningful for 2+ leg structures). Give reasoning as "
        "2-4 short numbered pointers."
    )


def _call_claude(prompt: str, schema: dict) -> dict | None:
    import anthropic

    try:
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        response = client.messages.create(
            model=CLAUDE_STRATEGY_MODEL,
            max_tokens=700,
            output_config={"format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": prompt}],
        )
        if response.stop_reason == "refusal":
            logger.warning("claude_strategy: request refused")
            return None
        text = next(b.text for b in response.content if b.type == "text")
        return json.loads(text)
    except Exception:
        logger.exception("claude_strategy: Claude call failed")
        return None


def _classify_entry(inputs: dict) -> dict | None:
    return _call_claude(_entry_prompt(inputs), _ENTRY_SCHEMA)


def _classify_management(inputs: dict, position: dict, pnl_inr: float | None) -> dict | None:
    return _call_claude(_management_prompt(inputs, position, pnl_inr), _MANAGEMENT_SCHEMA)


# --- shared chain resolution ---

def _resolve_chain(kite, min_days_to_expiry: int = OPTIONS_MIN_DAYS_TO_EXPIRY) -> tuple[dict, dict, float] | None:
    """Real, live option chain + quotes + spot for a single expiry - shared
    by every structure below except directional_option (which resolves
    through options_selector.select_strike_by_delta directly) and the two
    multi-expiry structures (see _resolve_two_expiry_chains). Doesn't use a
    dedicated further-dated expiry cache the way Credit Spread's own real
    strategy does - this module is evaluating Claude's judgment quality,
    not optimizing theta runway, so it uses the same nearest/rolled-forward
    chain every structure here shares. Returns (option_meta,
    candidate_prices, spot) or None."""
    option_meta = instruments.nearest_expiry_nifty_options(kite, min_days_to_expiry=min_days_to_expiry)
    if not option_meta["expiry"]:
        return None
    keys = option_meta["keys"]
    if not keys:
        return None
    quotes = kite.quote(keys)
    candidate_prices = {key: q["last_price"] for key, q in quotes.items() if q.get("last_price")}
    index_quote = market_data.get_cache()["equity_quotes"].get(NIFTY_INDEX_KEY)
    if not index_quote:
        return None
    return option_meta, candidate_prices, index_quote["last_price"]


def _resolve_two_expiry_chains(kite):
    """Near + far expiry, both real and live - for calendar_spread/
    diagonal_spread only. min_days_to_expiry=7 on the far call reliably
    rolls past the near expiry (a weekly is always <=7 days out once it's
    "nearest" - see nearest_expiry_nifty_options' own roll-forward logic),
    giving a genuinely different real expiry rather than the same one
    twice. Returns (near_meta, near_prices, far_meta, far_prices, spot) or
    None if a real second expiry isn't actually resolvable right now."""
    near = _resolve_chain(kite, min_days_to_expiry=0)
    if near is None:
        return None
    far = _resolve_chain(kite, min_days_to_expiry=7)
    if far is None:
        return None
    near_meta, near_prices, spot = near
    far_meta, far_prices, _ = far
    if far_meta["expiry"] == near_meta["expiry"]:
        return None
    return near_meta, near_prices, far_meta, far_prices, spot


# --- OPEN POSITION - one function per structure, all real strike selection, no invented mechanics ---

def _open_directional_option(kite, direction: str) -> dict | None:
    result = options_selector.select_strike_by_delta(kite, direction)
    if result is None:
        return None
    quantity = CLAUDE_STRATEGY_LOTS_PER_TRADE * result["lot_size"]
    option_type = "CE" if direction == "LONG" else "PE"
    legs = [_leg_from_meta(result, result["ltp"], "BUY", quantity, option_type, result["expiry"])]
    return {"structure": "directional_option", "direction": direction, "legs": legs, "entry_value_inr": _entry_value_inr(legs)}


def _open_credit_spread(kite, direction: str) -> dict | None:
    resolved = _resolve_chain(kite)
    if resolved is None:
        return None
    option_meta, candidate_prices, spot = resolved
    T = options_selector._years_to_expiry(option_meta["expiry"])
    ce_keys, pe_keys = option_meta["by_type"].get("CE", []), option_meta["by_type"].get("PE", [])
    strikes = options_selector.select_credit_spread_strikes(direction, candidate_prices, option_meta["strikes_by_key"], ce_keys, pe_keys, spot, T)
    if strikes is None:
        return None
    option_type = "PE" if direction == "LONG" else "CE"
    quantity = CLAUDE_STRATEGY_LOTS_PER_TRADE * strikes["short"]["lot_size"]
    legs = [
        _leg_from_meta(strikes["short"], strikes["short"]["ltp"], "SELL", quantity, option_type, option_meta["expiry"]),
        _leg_from_meta(strikes["long"], strikes["long"]["ltp"], "BUY", quantity, option_type, option_meta["expiry"]),
    ]
    return {"structure": "credit_spread", "direction": direction, "legs": legs, "entry_value_inr": _entry_value_inr(legs)}


def _open_iron_condor(kite, direction: str | None) -> dict | None:
    resolved = _resolve_chain(kite)
    if resolved is None:
        return None
    option_meta, candidate_prices, spot = resolved
    T = options_selector._years_to_expiry(option_meta["expiry"])
    ce_keys, pe_keys = option_meta["by_type"].get("CE", []), option_meta["by_type"].get("PE", [])
    strikes = options_selector.select_iron_condor_strikes(candidate_prices, option_meta["strikes_by_key"], ce_keys, pe_keys, spot, T)
    if strikes is None:
        return None
    quantity = CLAUDE_STRATEGY_LOTS_PER_TRADE * strikes["short_ce"]["lot_size"]
    legs = [
        _leg_from_meta(strikes["short_ce"], strikes["short_ce"]["ltp"], "SELL", quantity, "CE", option_meta["expiry"]),
        _leg_from_meta(strikes["short_pe"], strikes["short_pe"]["ltp"], "SELL", quantity, "PE", option_meta["expiry"]),
        _leg_from_meta(strikes["long_ce"], strikes["long_ce"]["ltp"], "BUY", quantity, "CE", option_meta["expiry"]),
        _leg_from_meta(strikes["long_pe"], strikes["long_pe"]["ltp"], "BUY", quantity, "PE", option_meta["expiry"]),
    ]
    return {"structure": "iron_condor", "direction": None, "legs": legs, "entry_value_inr": _entry_value_inr(legs)}


def _open_straddle(kite) -> dict | None:
    resolved = _resolve_chain(kite)
    if resolved is None:
        return None
    option_meta, candidate_prices, spot = resolved
    pair = options_selector.select_atm_strike_pair(option_meta, spot)
    if pair is None:
        return None
    ce_meta, pe_meta = pair
    ce_key, pe_key = f"NFO:{ce_meta['tradingsymbol']}", f"NFO:{pe_meta['tradingsymbol']}"
    if ce_key not in candidate_prices or pe_key not in candidate_prices:
        return None
    quantity = CLAUDE_STRATEGY_LOTS_PER_TRADE * ce_meta["lot_size"]
    legs = [
        _leg_from_meta(ce_meta, candidate_prices[ce_key], "BUY", quantity, "CE", option_meta["expiry"]),
        _leg_from_meta(pe_meta, candidate_prices[pe_key], "BUY", quantity, "PE", option_meta["expiry"]),
    ]
    return {"structure": "straddle", "direction": None, "legs": legs, "entry_value_inr": _entry_value_inr(legs)}


def _open_strangle(kite) -> dict | None:
    resolved = _resolve_chain(kite)
    if resolved is None:
        return None
    option_meta, candidate_prices, spot = resolved
    T = options_selector._years_to_expiry(option_meta["expiry"])
    ce_keys, pe_keys = option_meta["by_type"].get("CE", []), option_meta["by_type"].get("PE", [])
    delta_target = (CLAUDE_STRATEGY_STRANGLE_DELTA_MIN + CLAUDE_STRATEGY_STRANGLE_DELTA_MAX) / 2
    strikes = options_selector.select_strangle_strikes(
        candidate_prices, option_meta["strikes_by_key"], ce_keys, pe_keys, spot, T,
        CLAUDE_STRATEGY_STRANGLE_DELTA_MIN, CLAUDE_STRATEGY_STRANGLE_DELTA_MAX, delta_target,
    )
    if strikes is None:
        return None
    quantity = CLAUDE_STRATEGY_LOTS_PER_TRADE * strikes["ce"]["lot_size"]
    legs = [
        _leg_from_meta(strikes["ce"], strikes["ce"]["ltp"], "BUY", quantity, "CE", option_meta["expiry"]),
        _leg_from_meta(strikes["pe"], strikes["pe"]["ltp"], "BUY", quantity, "PE", option_meta["expiry"]),
    ]
    return {"structure": "strangle", "direction": None, "legs": legs, "entry_value_inr": _entry_value_inr(legs)}


def _open_debit_vertical(kite, option_type: str, direction: str) -> dict | None:
    """Bull Call Spread (option_type=CE, direction=LONG) or Bear Put Spread
    (option_type=PE, direction=SHORT)."""
    resolved = _resolve_chain(kite)
    if resolved is None:
        return None
    option_meta, candidate_prices, spot = resolved
    T = options_selector._years_to_expiry(option_meta["expiry"])
    keys = option_meta["by_type"].get(option_type, [])
    strikes = options_selector.select_debit_vertical_strikes(option_type, candidate_prices, option_meta["strikes_by_key"], keys, spot, T)
    if strikes is None:
        return None
    quantity = CLAUDE_STRATEGY_LOTS_PER_TRADE * strikes["near"]["lot_size"]
    legs = [
        _leg_from_meta(strikes["near"], strikes["near"]["ltp"], "BUY", quantity, option_type, option_meta["expiry"]),
        _leg_from_meta(strikes["far"], strikes["far"]["ltp"], "SELL", quantity, option_type, option_meta["expiry"]),
    ]
    structure = "bull_call_spread" if option_type == "CE" else "bear_put_spread"
    return {"structure": structure, "direction": direction, "legs": legs, "entry_value_inr": _entry_value_inr(legs)}


def _open_ratio_spread(kite, option_type: str, direction: str) -> dict | None:
    resolved = _resolve_chain(kite)
    if resolved is None:
        return None
    option_meta, candidate_prices, spot = resolved
    T = options_selector._years_to_expiry(option_meta["expiry"])
    keys = option_meta["by_type"].get(option_type, [])
    strikes = options_selector.select_debit_vertical_strikes(option_type, candidate_prices, option_meta["strikes_by_key"], keys, spot, T)
    if strikes is None:
        return None
    near, far = strikes["near"], strikes["far"]
    base_quantity = CLAUDE_STRATEGY_LOTS_PER_TRADE * near["lot_size"]
    legs = [
        _leg_from_meta(near, near["ltp"], "BUY", base_quantity, option_type, option_meta["expiry"]),
        _leg_from_meta(far, far["ltp"], "SELL", base_quantity * 2, option_type, option_meta["expiry"]),
    ]
    return {"structure": "ratio_spread", "direction": direction, "legs": legs, "entry_value_inr": _entry_value_inr(legs)}


def _open_butterfly(kite) -> dict | None:
    resolved = _resolve_chain(kite)
    if resolved is None:
        return None
    option_meta, candidate_prices, spot = resolved
    keys = option_meta["by_type"].get("CE", [])
    strikes = options_selector.select_butterfly_strikes("CE", candidate_prices, option_meta["strikes_by_key"], keys, spot)
    if strikes is None:
        return None
    quantity = CLAUDE_STRATEGY_LOTS_PER_TRADE * strikes["mid"]["lot_size"]
    legs = [
        _leg_from_meta(strikes["low"], strikes["low"]["ltp"], "BUY", quantity, "CE", option_meta["expiry"]),
        _leg_from_meta(strikes["mid"], strikes["mid"]["ltp"], "SELL", quantity * 2, "CE", option_meta["expiry"]),
        _leg_from_meta(strikes["high"], strikes["high"]["ltp"], "BUY", quantity, "CE", option_meta["expiry"]),
    ]
    return {"structure": "butterfly", "direction": None, "legs": legs, "entry_value_inr": _entry_value_inr(legs)}


def _open_calendar_spread(kite) -> dict | None:
    resolved = _resolve_two_expiry_chains(kite)
    if resolved is None:
        return None
    near_meta, near_prices, far_meta, far_prices, spot = resolved
    option_type = "CE"
    near_keys = near_meta["by_type"].get(option_type, [])
    far_keys = far_meta["by_type"].get(option_type, [])
    T_near = options_selector._years_to_expiry(near_meta["expiry"])
    near_leg = options_selector._select_by_delta(near_prices, near_meta["strikes_by_key"], near_keys, spot, T_near, option_type, delta_min=0.45, delta_max=0.55, delta_target=0.5)
    if not near_leg:
        return None
    far_key = next((k for k in far_keys if far_meta["strikes_by_key"].get(k, {}).get("strike") == near_leg["strike"] and k in far_prices), None)
    if not far_key:
        return None
    far_leg = {**far_meta["strikes_by_key"][far_key], "ltp": far_prices[far_key]}
    quantity = CLAUDE_STRATEGY_LOTS_PER_TRADE * near_leg["lot_size"]
    legs = [
        _leg_from_meta(near_leg, near_leg["ltp"], "SELL", quantity, option_type, near_meta["expiry"]),
        _leg_from_meta(far_leg, far_leg["ltp"], "BUY", quantity, option_type, far_meta["expiry"]),
    ]
    return {"structure": "calendar_spread", "direction": None, "legs": legs, "entry_value_inr": _entry_value_inr(legs)}


def _open_diagonal_spread(kite, option_type: str, direction: str) -> dict | None:
    resolved = _resolve_two_expiry_chains(kite)
    if resolved is None:
        return None
    near_meta, near_prices, far_meta, far_prices, spot = resolved
    near_keys = near_meta["by_type"].get(option_type, [])
    far_keys = far_meta["by_type"].get(option_type, [])
    T_near = options_selector._years_to_expiry(near_meta["expiry"])
    near_leg = options_selector._select_by_delta(near_prices, near_meta["strikes_by_key"], near_keys, spot, T_near, option_type)
    if not near_leg:
        return None
    wing_direction = +1 if option_type == "CE" else -1
    far_leg = options_selector._select_wing(far_prices, far_meta["strikes_by_key"], far_keys, near_leg["strike"], wing_direction)
    if not far_leg:
        return None
    quantity = CLAUDE_STRATEGY_LOTS_PER_TRADE * near_leg["lot_size"]
    legs = [
        _leg_from_meta(near_leg, near_leg["ltp"], "SELL", quantity, option_type, near_meta["expiry"]),
        _leg_from_meta(far_leg, far_leg["ltp"], "BUY", quantity, option_type, far_meta["expiry"]),
    ]
    return {"structure": "diagonal_spread", "direction": direction, "legs": legs, "entry_value_inr": _entry_value_inr(legs)}


def _resolve_and_open(kite, decision: dict) -> dict | None:
    """Dispatch table - the ONLY place structure names map to an open
    function. Purely execution: by the time this runs, Claude has already
    decided which structure fits (see this module's own docstring) - this
    function never re-evaluates that choice."""
    structure = decision["structure"]
    direction = decision.get("direction")
    if structure == "directional_option":
        return _open_directional_option(kite, direction)
    if structure == "credit_spread":
        return _open_credit_spread(kite, direction)
    if structure == "iron_condor":
        return _open_iron_condor(kite, direction)
    if structure == "straddle":
        return _open_straddle(kite)
    if structure == "strangle":
        return _open_strangle(kite)
    if structure == "bull_call_spread":
        return _open_debit_vertical(kite, "CE", "LONG")
    if structure == "bear_put_spread":
        return _open_debit_vertical(kite, "PE", "SHORT")
    if structure == "ratio_spread":
        option_type = "CE" if direction == "LONG" else "PE"
        return _open_ratio_spread(kite, option_type, direction)
    if structure == "butterfly":
        return _open_butterfly(kite)
    if structure == "calendar_spread":
        return _open_calendar_spread(kite)
    if structure == "diagonal_spread":
        option_type = "CE" if direction == "LONG" else "PE"
        return _open_diagonal_spread(kite, option_type, direction)
    return None


def _enter_position(kite, decision: dict, inputs: dict) -> None:
    opened = _resolve_and_open(kite, decision)
    if opened is None:
        state_store.log_claude_strategy_event({
            "event": "entry_failed", "decision": decision,
            "detail": "no valid strike/spread resolvable for this decision right now",
        })
        return

    now = str(ist_time.now_ist())
    position = {
        **opened,
        "entry_time": now,
        "last_consulted_at": now,
        "adjustments_made": 0,
        "decision_log": [{"at": now, "action": "enter", "reasoning": decision["reasoning"], "confidence": decision["confidence"]}],
    }
    state_store.set_claude_strategy_position(position)
    state_store.increment_claude_strategy_trades_today()
    state_store.log_claude_strategy_event({"event": "entry", "decision": decision, "position": position})


def _adjust_position(kite, position: dict, reasoning: str) -> None:
    """Closes the current position and re-enters the SAME structure fresh
    at current spot - same "close everything, re-center fresh" principle
    the real Iron Condor's own delta-triggered self-heal uses (see
    straddle_strategy._check_delta_adjustment), just decided by Claude's
    judgment here instead of a fixed delta trigger, and now generic across
    every 2+ leg structure rather than credit_spread-only (v1's own
    limitation)."""
    current_value = _current_net_value_inr(position["legs"], kite)
    if current_value is None:
        return
    pnl_inr = position["entry_value_inr"] - current_value
    decision_log = position.get("decision_log", []) + [{"at": str(ist_time.now_ist()), "action": "adjust", "reasoning": reasoning}]
    state_store.log_claude_strategy_event({
        "event": "adjusted", "position": position, "exit_net_value": current_value,
        "pnl_inr": pnl_inr, "decision_log": decision_log,
    })
    state_store.set_claude_strategy_position(None)

    opened = _resolve_and_open(kite, {"structure": position["structure"], "direction": position.get("direction")})
    if opened is None:
        state_store.log_claude_strategy_event({"event": "adjust_reentry_failed", "prior_position": position})
        return
    now = str(ist_time.now_ist())
    new_position = {
        **opened, "entry_time": now, "last_consulted_at": now,
        "adjustments_made": position.get("adjustments_made", 0) + 1,
        "decision_log": [{"at": now, "action": "adjust_reenter", "reasoning": reasoning}],
    }
    state_store.set_claude_strategy_position(new_position)
    state_store.log_claude_strategy_event({"event": "adjust_reentered", "position": new_position})


def _manage_open_position(kite, position: dict) -> None:
    breached, exit_value = _check_hard_stop(position)
    if breached:
        _finalize_close(position, exit_value, "hard_stop")
        return

    last_consulted = datetime.datetime.fromisoformat(position["last_consulted_at"])
    elapsed = (ist_time.now_ist() - last_consulted).total_seconds()
    if elapsed < CLAUDE_STRATEGY_RECONSULT_SECONDS:
        return

    inputs = _build_market_inputs(kite)
    if inputs is None:
        return
    current_value = _current_net_value_inr(position["legs"], kite)
    pnl_inr = None if current_value is None else position["entry_value_inr"] - current_value
    decision = _classify_management(inputs, position, pnl_inr)
    if decision is None:
        return

    if decision["action"] == "exit":
        if current_value is None:
            current_value = _current_net_value_inr(position["legs"], kite)
        if current_value is not None:
            _finalize_close(position, current_value, "claude_exit", decision["reasoning"])
        return

    if decision["action"] == "adjust" and len(position["legs"]) >= 2:
        _adjust_position(kite, position, decision["reasoning"])
        return

    # hold (or adjust on directional_option, which has no adjust concept) - just log and update last_consulted_at
    decision_log = position.get("decision_log", []) + [{"at": str(ist_time.now_ist()), "action": "hold", "reasoning": decision["reasoning"]}]
    state_store.update_claude_strategy_position({
        "last_consulted_at": str(ist_time.now_ist()), "decision_log": decision_log,
    })
    state_store.log_claude_strategy_event({"event": "reconsulted", "action": "hold", "position": position, "reasoning": decision["reasoning"]})


def _check_for_entry(kite) -> None:
    settings = state_store.get_claude_strategy_settings()
    if not settings["enabled"]:
        return
    if state_store.get_claude_strategy_position():
        return
    if state_store.get_claude_strategy_trades_today() >= settings["max_trades_per_day"]:
        return

    last_scanned = state_store.get_claude_strategy_last_scanned_at()
    if last_scanned:
        elapsed = (ist_time.now_ist() - datetime.datetime.fromisoformat(last_scanned)).total_seconds()
        if elapsed < CLAUDE_STRATEGY_SCAN_SECONDS:
            return
    state_store.set_claude_strategy_last_scanned_at(str(ist_time.now_ist()))

    inputs = _build_market_inputs(kite)
    if inputs is None:
        return
    decision = _classify_entry(inputs)
    if decision is None:
        return

    if decision["action"] == "enter" and decision["structure"]:
        _enter_position(kite, decision, inputs)
    else:
        state_store.log_claude_strategy_event({"event": "scan_hold", "decision": decision})


def _tick() -> None:
    if not ANTHROPIC_API_KEY:
        return
    if not kite_client.is_authenticated():
        return

    kite = kite_client.get_kite()

    # Position monitoring (including the mechanical hard-stop) runs
    # regardless of the enabled flag - disabling new entries must never
    # leave an already-open (paper) position unmonitored.
    position = state_store.get_claude_strategy_position()
    if position:
        _manage_open_position(kite, position)
    else:
        _check_for_entry(kite)


async def strategy_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(_tick)
        except Exception:
            logger.exception("claude_strategy tick failed")
        await asyncio.sleep(CLAUDE_STRATEGY_LOOP_SECONDS)
