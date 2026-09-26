"""Generic option-premium exit simulation, shared by every strategy that buys
a single option by delta and manages its exit entirely in that option's own
premium terms (VWAP, ORB, and eventually SMC) - none of this references any
one strategy's signal-detection logic, only a pre-computed
(entry_premium, stop_loss_premium, target_premium) and that option's own
candle series. Originally lived in app.services.backtest (VWAP-only); pulled
out once a second/third concrete consumer needed the identical simulation.
"""
import datetime
import logging

logger = logging.getLogger(__name__)


def _eod_time(eod_squareoff_time: str) -> datetime.time:
    hour, minute = (int(part) for part in eod_squareoff_time.split(":"))
    return datetime.time(hour, minute)


def fetch_day_candles(kite, token: int, day: datetime.date, interval: str) -> list[dict]:
    from_dt = datetime.datetime.combine(day, datetime.time(9, 15))
    to_dt = datetime.datetime.combine(day, datetime.time(15, 30))
    try:
        return kite.historical_data(token, from_dt, to_dt, interval)
    except Exception:
        logger.exception("historical_data fetch failed for %s", day)
        return []


def price_lookup(option_candles: list[dict]):
    """Returns a callable mapping a future-candle timestamp to the selected
    option's close price at (or, failing an exact match, the nearest
    candle at or before) that same timestamp - both series come from the
    same exchange/interval/day so timestamps normally align exactly; the
    fallback only matters for an occasional data gap."""
    by_time = {c["date"]: c["close"] for c in option_candles}
    sorted_times = sorted(by_time)

    def lookup(target_time):
        if target_time in by_time:
            return by_time[target_time]
        earlier = [t for t in sorted_times if t <= target_time]
        return by_time[max(earlier)] if earlier else None

    return lookup


def simulate_premium_exit(
    entry_premium: float,
    stop_loss_premium: float,
    target_premium: float,
    option_candles_after_entry: list[dict],
    trail_trigger_r: float,
    eod_squareoff_time: str,
    compute_swing_low_trailing_stop,
) -> dict | None:
    """Walks forward through the OPTION'S OWN candles after entry - a bought
    option (always long premium, whether it's a CE or a PE) has one
    universal exit shape regardless of the underlying signal's direction, so
    there's no direction branching here at all. The stop triggers the instant
    a candle's low touches stop_loss_premium - intrabar, not waiting for that
    candle's close. Once unrealized premium profit reaches trail_trigger_r
    times the initial risk (entry - the initial stop) on ANY candle, trailing
    engages and STAYS engaged from then on (even if a later candle's profit
    dips back below that threshold), and the FIXED target stops applying from
    there - only the stop, the trailing stop, or EOD can close the trade.
    Once trailing, the stop ratchets up to the option's own most recent
    CONFIRMED swing low since entry (compute_swing_low_trailing_stop, passed
    in rather than imported, so this module has no dependency on any one
    strategy's module - only candles up to and including the current one are
    ever considered, so this stays free of look-ahead bias), and triggers
    intrabar the instant a candle's low touches it, same as the original
    stop. Before trailing engages, target triggers the instant a candle's
    high touches it - intrabar, same as the stop; if a single candle's range
    technically touches both, the stop wins (conservative tie-break). Else
    triggers at the close of the candle at/after the EOD square-off time,
    falling back to the day's last candle if the session ended without one.
    An intrabar stop/trailing-stop/target trigger fills at the exact level
    (the premium is known to have touched it); an EOD exit fills at that
    candle's close. Returns None if there are no candles to walk at all - the
    caller skips the trade rather than invent a P&L."""
    if not option_candles_after_entry:
        return None

    initial_risk = entry_premium - stop_loss_premium
    eod = _eod_time(eod_squareoff_time)
    trailing_active = False
    trailing_stop = stop_loss_premium

    for i, candle in enumerate(option_candles_after_entry):
        hit_stop = candle["low"] <= stop_loss_premium

        if not trailing_active and initial_risk > 0:
            unrealized = candle["close"] - entry_premium
            if unrealized >= trail_trigger_r * initial_risk:
                trailing_active = True

        hit_target = not trailing_active and candle["high"] >= target_premium

        hit_trail_stop = False
        if trailing_active:
            trailing_stop = compute_swing_low_trailing_stop(trailing_stop, option_candles_after_entry[:i + 1])
            hit_trail_stop = candle["low"] <= trailing_stop

        if hit_stop or hit_trail_stop or hit_target or candle["date"].time() >= eod:
            if hit_stop:
                exit_price, reason = stop_loss_premium, "stop_loss"
            elif hit_trail_stop:
                exit_price, reason = trailing_stop, "trail_stop"
            elif hit_target:
                exit_price, reason = target_premium, "target"
            else:
                exit_price, reason = candle["close"], "eod_squareoff"
            return {"exit_price": exit_price, "exit_time": candle["date"], "exit_reason": reason}

    last = option_candles_after_entry[-1]
    return {"exit_price": last["close"], "exit_time": last["date"], "exit_reason": "eod_squareoff"}


def _mirror_candles(candles: list[dict]) -> list[dict]:
    return [{"date": c["date"], "high": -c["low"], "low": -c["high"], "close": -c["close"]} for c in candles]


def simulate_future_exit(
    direction: str,
    entry_price: float,
    stop_loss: float,
    target: float,
    future_candles_after_entry: list[dict],
    trail_trigger_r: float,
    eod_squareoff_time: str,
    compute_swing_low_trailing_stop,
) -> dict | None:
    """Same exit shape as simulate_premium_exit (fixed stop -> trail-once-
    past trail_trigger_r*risk -> EOD), but on the FUTURE's own price series
    directly - for comparing "what if this strategy just bought/sold the
    future instead of an option" against the real options-based backtest,
    with none of an option's IV/theta drag. simulate_premium_exit assumes
    "always long premium" (true for options - a bought CE or PE is always
    long premium regardless of the signal's direction); a future position
    is NOT always long, so a SHORT signal is handled by mirroring the price
    series (negate high/low/close, swap high<->low) and negating entry/
    stop/target, which reduces a short position to the identical "always
    long" math simulate_premium_exit already implements (a swing LOW in the
    mirrored series is exactly a swing HIGH in the real one - the correct
    level for a short's trailing stop to ratchet down toward) - then negates
    the returned exit_price back to a real price. Returns None under the
    same condition simulate_premium_exit does (no candles to walk)."""
    if direction == "LONG":
        return simulate_premium_exit(
            entry_price, stop_loss, target, future_candles_after_entry,
            trail_trigger_r, eod_squareoff_time, compute_swing_low_trailing_stop,
        )

    mirrored_candles = _mirror_candles(future_candles_after_entry)
    result = simulate_premium_exit(
        -entry_price, -stop_loss, -target, mirrored_candles,
        trail_trigger_r, eod_squareoff_time, compute_swing_low_trailing_stop,
    )
    if result is None:
        return None
    return {**result, "exit_price": -result["exit_price"]}
